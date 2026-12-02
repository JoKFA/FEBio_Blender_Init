"""What Blender's own Save, Save As and Save Copy write into a .blend so that the file can be reopened on its own (spec section 7),
and what reopening does with it.

Per bound Blender Scene the file holds three custom properties and nothing else of the binding:

- `asrp_ref`: UTF-8 JSON `{format, binding_id, store_id, revision, store_hint, session_id, state_id, selection}`. The store hint
  and the selection's results hint are Blender relative paths (`//` and a path from the .blend's own folder, `..` allowed) or
  null when no relative path exists (another drive). No machine path, no participant row and no geometry is written.
- `asrp_document_id`: a UUIDv4 shared by every bound Scene of a file (a Save As or a Save Copy to another file gets a new one).
- `asrp_first_save_owner`: the resolved path of the file an unnamed document was first saved to; Save As and Save Copy clear it.

The save handlers do the work in the target file's terms: `save_pre` snapshots, recomputes the hints from the target's own
folder, gives the document its id, blanks the Physics setup rows (they are rebuilt from the store on load), blanks every absolute
path of the attach records and of the Advanced result list (a result is found again through the relative hint, an Advanced one
through its modifier's own relative path) and saves the cache modifiers of the add-on's objects disabled; `save_post` and
`save_post_fail` put memory back (a Save Copy and a failed save restore everything; a Save and a Save As keep their new identity
and restore the rows, the records and the visible caches). When `save_pre` itself fails, the file is still written, without rows
and with its caches disabled (each step guarded); a failure never blocks the user's save.

A document that was never saved cannot be told from its Save Copy in `save_pre` (ruling 76): the first write holds what a copy
needs (a new document id, no first-save owner). When `save_post` sees a real first save it puts the document's own id and the
owner into memory and saves once more (guarded against re-entry); the first write stays behind as `.blend1`.

Reopening (`on_load`) resolves each hint, asks the core for the view of the revision (`scene.inspect` verifies the store's id,
the revision and its closure), rebuilds the Physics setup from that view and attaches the saved selection through
`cache_binding.attach`, the one attach check. A modifier is enabled only by that attach; whatever cannot be proven leaves the
cache off, the mesh at rest and a line in the File reference panel that says why. Nothing is created or exported to hide a gap.

The last section is test machinery: a barrier that stops the process at a named stage of Blender's own save, armed only by the
environment of a test (ASRP_TEST_BARRIER, ASRP_TEST_BARRIER_PIPE).
"""

import json
import ntpath
import os
import subprocess
import sys
import traceback
import uuid
from pathlib import Path

import bpy
from bpy.app.handlers import persistent

from . import asset, attach_panel, cache_binding, edit_fields, scene_view

REF_FORMAT = "asrp-blend-ref/1"
PROP_REF, PROP_DOC, PROP_OWNER = "asrp_ref", "asrp_document_id", "asrp_first_save_owner"
REF_KEYS = frozenset(("format", "binding_id", "store_id", "revision", "store_hint", "session_id", "state_id", "selection"))
SELECTION_KEYS = frozenset(("results_hint", "results_sha256", "subject_kind", "subject_id", "revision", "object_id", "surface_id",
                            "layer", "absolute_frame"))
HIGHLIGHT_KEY = asset.HIGHLIGHT_SOURCE_KEY  # the highlight object's own custom property
ABSENT = object()

_PROBLEMS: dict = {}  # scene.session_uid -> why this Scene's saved reference was not restored (memory only, never saved)
_REFUSED: dict = {}  # scene.session_uid -> "missing" | "unverified": this load refused the Scene because of its store (Locate, case a)
_KEEP_SELECTION: dict = {}  # scene.session_uid -> its attach record (`asrp_attached`) right after the load that could not show the saved
# selection: a save writes that selection again only while the record is still that (any attach ends it)


# --- paths --------------------------------------------------------------------------------------------------------------


def real(path) -> str:
    return os.path.realpath(os.fspath(path))


def same_file(a, b) -> bool:
    return bool(a) and bool(b) and os.path.normcase(real(a)) == os.path.normcase(real(b))


def relative_hint(folder, path) -> str | None:
    """`//` and the path from `folder` to `path`, or None when there is none (another drive) or nothing to point at."""
    if not path:
        return None
    try:
        rel = os.path.relpath(real(path), real(folder))
    except ValueError:
        return None
    return "//" + rel.replace("\\", "/")


def resolve_hint(hint, folder) -> str | None:
    """The path a hint leads to from `folder`, or None for anything that is not a Blender relative path."""
    if not isinstance(hint, str) or not hint.startswith("//"):
        return None
    rest = hint[2:]
    if not rest or ntpath.splitdrive(rest)[0] or rest.startswith(("/", "\\")):
        return None
    return os.path.normpath(os.path.join(real(folder), rest.replace("/", os.sep)))


def is_uuid4(text) -> bool:
    try:
        return isinstance(text, str) and len(text) == 36 and text == text.lower() and uuid.UUID(text).version == 4
    except ValueError:
        return False


# --- the reference ------------------------------------------------------------------------------------------------------


def parse_ref(scene) -> dict | None:
    """The valid `asrp_ref` of a Scene, or None when it has none or it is not exactly what spec section 7 says."""
    raw = scene.get(PROP_REF)
    if not isinstance(raw, str):
        return None
    try:
        ref = cache_binding.strict_loads(raw.encode("utf-8"), PROP_REF)
    except ValueError:
        return None
    if not isinstance(ref, dict) or set(ref) != REF_KEYS or ref["format"] != REF_FORMAT or not is_uuid4(ref["binding_id"]):
        return None
    if ref["session_id"] is not None or ref["state_id"] is not None:  # spec section 7: both are null in a file
        return None
    if not isinstance(ref["store_id"], str) or not ref["store_id"] or not cache_binding.is_hex64(ref["revision"]):
        return None
    if ref["store_hint"] is not None and not isinstance(ref["store_hint"], str):
        return None
    sel = ref["selection"]
    if sel is not None and (not isinstance(sel, dict) or set(sel) != SELECTION_KEYS or not cache_binding.is_hex64(sel["results_sha256"])
                            or type(sel["absolute_frame"]) is not int
                            or not all(isinstance(sel[k], str) and sel[k] for k in
                                       ("subject_kind", "subject_id", "object_id", "surface_id", "layer"))
                            or not cache_binding.is_hex64(sel["revision"])
                            or (sel["results_hint"] is not None and not isinstance(sel["results_hint"], str))):
        return None
    return ref


def live_binding(scene):
    """(binding, store folder) of a Scene whose open scene this session knows, else None."""
    try:
        return asset.open_binding(scene), asset.open_store(scene)
    except ValueError:
        return None


def dumps_ref(ref: dict) -> str:
    return json.dumps(ref, ensure_ascii=False, separators=(",", ":"))


def live_selection(scene, folder, frame: int):
    """The selection of the attached result as the file records it, or None. A package preview is its own mesh and is not
    part of the Scene's binding."""
    sel = attach_panel.attached_selection(scene)
    if sel is None or sel.get("subject_kind") == "legacy_bundle" or not isinstance(sel.get("results"), str):
        return None
    try:
        return {"results_hint": relative_hint(folder, sel["results"]), "results_sha256": sel["results_sha256"],
                "subject_kind": sel["subject_kind"], "subject_id": sel["subject_id"], "revision": sel["revision"],
                "object_id": sel["object_id"], "surface_id": sel["surface_id"], "layer": sel["layer"], "absolute_frame": int(frame)}
    except (KeyError, TypeError, ValueError):
        return None


def carried_selection(old: dict, source_folder, folder):
    """The selection of a reference read from a file whose result is not shown now, with its hint made for `folder`."""
    sel = old["selection"]
    if sel is None:
        return None
    where = resolve_hint(sel["results_hint"], source_folder) if source_folder else None
    return {**sel, "results_hint": relative_hint(folder, where) if where else (sel["results_hint"] if same_file(source_folder, folder) else None)}


def keeps_selection(scene) -> bool:
    """The Scene's saved selection could not be shown by this load and nothing has replaced it: its attach record is still what the
    load left, or names a package (a package plays on its own preview mesh and is not the Scene's selection, rulings 42, 59)."""
    if scene.session_uid not in _KEEP_SELECTION:
        return False
    record = scene.asrp_attached
    if record == _KEEP_SELECTION[scene.session_uid]:
        return True
    try:
        data = json.loads(record) if record else None
    except ValueError:
        return False
    return isinstance(data, dict) and data.get("subject_kind") == "legacy_bundle"


def make_ref(scene, target_folder, source_folder, binding_id: str):
    """The reference of one Scene as it is written into a file in `target_folder`: from the live binding when this session has
    it, else the reference that was read from the file (its hints made again for the target)."""
    live, old = live_binding(scene), parse_ref(scene)
    if live is not None:
        binding, store = live
        selection = live_selection(scene, target_folder, scene.frame_current)
        if selection is None and old is not None and keeps_selection(scene) and old["revision"] == binding["revision"]:
            selection = carried_selection(old, source_folder, target_folder)  # shown nowhere now, but still the file's own
        return {"format": REF_FORMAT, "binding_id": binding_id, "store_id": binding["store_id"], "revision": binding["revision"],
                "store_hint": relative_hint(target_folder, store), "session_id": None, "state_id": None, "selection": selection}
    if old is None:
        return None
    store = resolve_hint(old["store_hint"], source_folder) if source_folder else None
    hint = relative_hint(target_folder, store) if store else (old["store_hint"] if same_file(source_folder, target_folder) else None)
    return {**old, "binding_id": binding_id, "store_hint": hint, "selection": carried_selection(old, source_folder, target_folder)}


# --- saving -------------------------------------------------------------------------------------------------------------


class Snapshot:
    """What `save_pre` changes, so that `save_post` / `save_post_fail` can put it back."""

    def __init__(self):
        self.props: dict = {}  # scene name -> {property: value or ABSENT}
        self.rows: dict = {}  # scene name -> asrp_asset_setup
        self.attached: dict = {}  # scene name -> asrp_attached (its results path was blanked)
        self.marks: dict = {}  # mesh name -> the attach record on the mesh (its results path was blanked)
        self.run_dirs: dict = {}  # (scene name, index) -> the Advanced list entry's run folder (blanked)
        self.switches: list = []  # (object name, modifier name, show_viewport, show_render)
        self.fallback = False  # `save_pre` failed: the file got the minimal write and memory goes back whole
        self.first: dict | None = None  # a never-saved document: {"doc", "owner", "scenes"} the real first save puts back

    def restore(self, identity: bool) -> None:
        """`identity`: also the document, the references and the owner (a Save Copy or a failed save)."""
        for scene in bpy.data.scenes:
            if scene.name in self.rows:
                scene.asrp_asset_setup = self.rows[scene.name]
            if scene.name in self.attached:
                scene.asrp_attached = self.attached[scene.name]
            if identity:
                for key, value in self.props.get(scene.name, {}).items():
                    if value is ABSENT:
                        if key in scene.keys():
                            del scene[key]
                    else:
                        scene[key] = value
        for name, text in self.marks.items():
            mesh = bpy.data.meshes.get(name)
            if mesh is not None:
                mesh[cache_binding.MARK_ATTACH] = text
        for (scene_name, index), run_dir in self.run_dirs.items():
            scene = bpy.data.scenes.get(scene_name)
            if scene is not None and index < len(scene.asrp_results):
                scene.asrp_results[index].run_dir = run_dir
        for obj_name, mod_name, viewport, render in self.switches:
            obj = bpy.data.objects.get(obj_name)
            mod = obj.modifiers.get(mod_name) if obj is not None else None
            if mod is not None:
                mod.show_viewport, mod.show_render = viewport, render


_PENDING: Snapshot | None = None
_NESTED = False  # the second write of a first save is running: its handlers do not start another


def owned(obj, listed: set) -> bool:
    """An object the add-on made or marked: one of its role objects, the highlight, a mesh carrying its marks, or one of the
    Advanced results."""
    if obj.get(asset.ROLE_KEY) is not None or obj.get(HIGHLIGHT_KEY) or obj.name in listed:
        return True
    return obj.type == "MESH" and obj.data is not None and any(k.startswith("asrp_") for k in obj.data.keys())


def add_on_cache_modifiers():
    """Every Mesh Cache modifier of an object the add-on made or marked (whatever attached it: an attach, the highlight, Ziva's
    overlay, an Advanced result, a package preview), and any Mesh Cache modifier that carries the add-on's own name."""
    listed = {e.obj.name for s in bpy.data.scenes for e in s.asrp_results if e.obj is not None}
    for obj in bpy.data.objects:
        mine = owned(obj, listed)
        for mod in obj.modifiers:
            if mod.type == "MESH_CACHE" and (mine or mod.name == cache_binding.MODIFIER_NAME):
                yield obj, mod


def document_ids(scenes) -> set:
    return {s.get(PROP_DOC) for s in scenes if is_uuid4(s.get(PROP_DOC))}


def unique_binding_ids(scenes) -> dict:
    """Scene name -> the binding id it is saved with. Two Blender Scenes never share one (a copied Scene carries its source's
    reference): a Scene this session knows keeps its id, any later holder of the same id gets a new one."""
    order = sorted(scenes, key=lambda s: live_binding(s) is None)  # stable: live Scenes first, then file order
    seen, out = set(), {}
    for scene in order:
        old = parse_ref(scene)
        out[scene.name] = old["binding_id"] if old and old["binding_id"] not in seen else str(uuid.uuid4())
        seen.add(out[scene.name])
    return out


def without_results(text):
    """The attach record `text` with its absolute results path blanked, or None when it holds none. A record that is not a
    JSON object is blanked whole (it could hold anything)."""
    if not isinstance(text, str) or not text:
        return None
    try:
        sel = json.loads(text)
    except ValueError:
        return ""
    if not isinstance(sel, dict):
        return ""
    return json.dumps({**sel, "results": ""}) if sel.get("results") else None


def is_blank_record(text) -> bool:
    try:
        sel = json.loads(text) if isinstance(text, str) and text else None
    except ValueError:
        return False
    return isinstance(sel, dict) and sel.get("results") == ""


def write_reference(target: str, snap: Snapshot) -> None:
    """The document, the reference and the owner of every bound Scene, as the file at `target` is to hold them."""
    current = bpy.data.filepath
    first = not current
    same = same_file(current, target)
    target_folder = os.path.dirname(real(target))
    source_folder = os.path.dirname(real(current)) if current else None
    ids = unique_binding_ids(bpy.data.scenes)
    bound = []
    for scene in bpy.data.scenes:
        snap.props[scene.name] = {k: (scene[k] if k in scene.keys() else ABSENT) for k in (PROP_REF, PROP_DOC, PROP_OWNER)}
        ref = make_ref(scene, target_folder, source_folder, ids[scene.name])
        if ref is not None:
            bound.append((scene, ref))
    kept = document_ids(s for s, _r in bound)
    doc = next(iter(kept)) if same and len(kept) == 1 else str(uuid.uuid4())
    if first:  # a first save and its Save Copy are not told apart here: the file gets what a copy needs (ruling 76)
        snap.first = {"doc": next(iter(kept)) if len(kept) == 1 else str(uuid.uuid4()), "owner": real(target),
                      "scenes": [s.name for s, _r in bound]}
    for scene, ref in bound:
        scene[PROP_REF] = dumps_ref(ref)
        scene[PROP_DOC] = doc
        if not same and PROP_OWNER in scene.keys():
            del scene[PROP_OWNER]


def blank_rows(snap: Snapshot) -> None:
    """The rows come back from the store on load: none is written into the file, nor a message that names a path."""
    for scene in bpy.data.scenes:
        if parse_rows(scene.asrp_asset_setup) is not None or is_error_text(scene.asrp_asset_setup):
            snap.rows[scene.name] = scene.asrp_asset_setup
            scene.asrp_asset_setup = ""


def blank_paths(snap: Snapshot) -> None:
    """No absolute path of a results or run folder goes into the file (ruling 77)."""
    for scene in bpy.data.scenes:
        text = scene.asrp_attached
        blank = without_results(text)
        if blank is not None:
            snap.attached[scene.name] = text
            scene.asrp_attached = blank
        for index, entry in enumerate(scene.asrp_results):
            if entry.run_dir:
                snap.run_dirs[(scene.name, index)] = entry.run_dir
                entry.run_dir = ""
    for mesh in bpy.data.meshes:
        text = mesh.get(cache_binding.MARK_ATTACH)
        blank = without_results(text)
        if blank is not None:
            snap.marks[mesh.name] = text
            mesh[cache_binding.MARK_ATTACH] = blank


def disable_caches(snap: Snapshot) -> None:
    """Saved disabled (ruling 56): only the load's own verification turns a cache on again."""
    for obj, mod in add_on_cache_modifiers():
        snap.switches.append((obj.name, mod.name, mod.show_viewport, mod.show_render))
        mod.show_viewport = mod.show_render = False


def apply_save(target: str, snap: Snapshot) -> None:
    """Everything `save_pre` writes. The caller restores `snap` when this raises."""
    write_reference(target, snap)
    blank_rows(snap)
    blank_paths(snap)
    disable_caches(snap)


def strip_identity(snap: Snapshot) -> None:
    """A file written to another place than the document's own, with no new reference worked out: it carries no reference,
    document id or owner at all (it opens as a file the add-on does not know) rather than the document's own."""
    for scene in bpy.data.scenes:
        keys = [k for k in (PROP_REF, PROP_DOC, PROP_OWNER) if k in scene.keys()]
        snap.props[scene.name] = {k: (scene[k] if k in scene.keys() else ABSENT) for k in (PROP_REF, PROP_DOC, PROP_OWNER)}
        for key in keys:
            del scene[key]


def minimal_save(target: str, snap: Snapshot) -> None:
    """After `apply_save` failed and memory was restored: the file is still written without rows and with its caches disabled,
    each step on its own, so that one failing does not leave the others undone. Memory goes back whole afterwards."""
    snap.fallback = True
    steps = [blank_rows, blank_paths, disable_caches]
    if not same_file(bpy.data.filepath, target):
        steps.append(strip_identity)
    for step in steps:
        try:
            step(snap)
        except Exception:  # noqa: BLE001  never blocks the user's save
            traceback.print_exc()


def parse_rows(text):
    """The Physics setup text when it holds a binding (rows and participants), else None."""
    try:
        rows = json.loads(text) if text else None
    except ValueError:
        return None
    return rows if isinstance(rows, dict) and isinstance(rows.get("binding"), dict) else None


def is_error_text(text) -> bool:
    """The Physics setup text `problem` writes in place of the rows."""
    try:
        value = json.loads(text) if text else None
    except ValueError:
        return False
    return isinstance(value, dict) and set(value) == {"error"}


@persistent
def save_pre(target=None, *_args) -> None:
    global _PENDING
    if _PENDING is not None:  # a save that never reported back: its changes are undone first
        _PENDING.restore(True)
    target = target if isinstance(target, str) and target else bpy.data.filepath
    _PENDING = snap = Snapshot()
    try:
        apply_save(target, snap)
    except Exception:  # noqa: BLE001  the save goes on, memory as it was and the file without rows, with its caches off
        traceback.print_exc()
        try:
            snap.restore(True)
        except Exception:  # noqa: BLE001
            traceback.print_exc()
        _PENDING = snap = Snapshot()
        minimal_save(target, snap)
    try:
        hold_staged(target)
    except Exception:  # noqa: BLE001  test machinery only
        traceback.print_exc()


def finish_first_save(snap: Snapshot) -> None:
    """A real first save: memory has its own document id and the owner, and the file is written again with them."""
    global _NESTED
    for name in snap.first["scenes"]:
        scene = bpy.data.scenes.get(name)
        if scene is not None:
            scene[PROP_DOC], scene[PROP_OWNER] = snap.first["doc"], snap.first["owner"]
    _NESTED = True
    try:
        bpy.ops.wm.save_mainfile()
    except Exception:  # noqa: BLE001  the first write is a complete file; the user's save is not blocked
        traceback.print_exc()
    finally:
        _NESTED = False


@persistent
def save_post(target=None, *_args) -> None:
    global _PENDING
    target = target if isinstance(target, str) and target else bpy.data.filepath
    snap, _PENDING = _PENDING, None
    copy = not same_file(bpy.data.filepath, target)  # a Save Copy leaves the active path where it was
    nested = snap is not None and snap.first is not None and not copy and not _NESTED
    if not nested:  # the file a real first save is written again over is not the one the barrier reports
        reach("blend_committed", target)
    if snap is not None:
        # a Save Copy leaves the active path where it was: memory goes back whole; a Save and a Save As keep the new identity
        snap.restore(identity=copy or snap.fallback)
        if nested:
            finish_first_save(snap)


@persistent
def save_post_fail(target=None, *_args) -> None:
    global _PENDING
    target = target if isinstance(target, str) and target else bpy.data.filepath
    reach_staged(target)
    snap, _PENDING = _PENDING, None
    if snap is not None:
        snap.restore(True)


# --- opening ------------------------------------------------------------------------------------------------------------


def on_open(scene) -> None:
    """A scene was opened in `scene` (Open scene or Open asset): it joins its file's document, with a binding of its own."""
    _PROBLEMS.pop(scene.session_uid, None)
    _KEEP_SELECTION.pop(scene.session_uid, None)
    _REFUSED.pop(scene.session_uid, None)
    live = live_binding(scene)
    if live is None:
        return
    others = [s for s in bpy.data.scenes if s != scene and (parse_ref(s) is not None or is_uuid4(s.get(PROP_DOC)))]
    kept = document_ids(others) or document_ids([scene])  # the Scene's own valid id counts when no other says: opening again in a saved file keeps its document
    scene[PROP_DOC] = next(iter(kept)) if len(kept) == 1 else str(uuid.uuid4())
    joined = [scene, *others]
    owners = [s[PROP_OWNER] for s in joined if isinstance(s.get(PROP_OWNER), str) and s[PROP_OWNER]]
    if owners and PROP_OWNER not in scene.keys():
        scene[PROP_OWNER] = owners[0]
    binding, store = live
    folder = os.path.dirname(real(bpy.data.filepath)) if bpy.data.filepath else None
    scene[PROP_REF] = dumps_ref({"format": REF_FORMAT, "binding_id": str(uuid.uuid4()), "store_id": binding["store_id"],
                                 "revision": binding["revision"], "store_hint": relative_hint(folder, store) if folder else None,
                                 "session_id": None, "state_id": None, "selection": None})  # a new Open is a new binding


def problem(scene, text: str) -> None:
    _PROBLEMS[scene.session_uid] = text
    if parse_rows(scene.asrp_asset_setup) is None:
        scene.asrp_asset_setup = json.dumps({"error": text})


def explain(exc: BaseException) -> str:
    return str(exc) if isinstance(exc, ValueError) else f"{type(exc).__name__}: {exc}"


def restore_scene(scene, ref: dict, folder: str) -> None:
    """One bound Scene of a file that was just loaded: find the store, verify the revision, then attach the saved selection."""
    store = resolve_hint(ref["store_hint"], folder)
    if store is None or not os.path.isdir(store):
        _REFUSED[scene.session_uid] = "missing"
    if store is None:
        problem(scene, "The scene store of this file has no saved place (it was on another drive than the file). "
                       "Press Locate store.")
        return
    if not os.path.isdir(store):
        problem(scene, "The scene store of this file is not where it was saved. Press Locate store and choose its folder.")
        return
    try:
        view, read = verify_store(store, ref)
    except READ_ERRORS as exc:
        if store_fault(exc):  # another store, a damaged or absent revision or blob: a good copy may be elsewhere
            _REFUSED[scene.session_uid] = "unverified"
            problem(scene, f"The scene of this file did not verify in its store: {sentence(explain(exc))} Press Locate store to choose a good copy.")
        else:
            problem(scene, f"The scene of this file could not be checked: {sentence(explain(exc))} Open the file again once that is fixed.")
        return
    asset.bind_view(scene, view, store, read)  # the rows, the store the attach reads from, and the edit fields
    restore_selection(scene, ref, folder)


def verify_store(store: str, ref: dict) -> tuple[dict, dict]:
    """(the view, what `asset.bind_view` writes from it) of the revision `ref` names, read from the store folder `store`: the core
    checks the store's id, the revision's bytes and its whole closure. Raises and changes nothing when anything is wrong."""
    view = scene_view.inspect(store, ref["revision"], ref["store_id"])
    return view, asset.read_view(view)


# The core's error codes that are a fault of the store itself (revision_store.py, scene_cli.py): another store id (store_mismatch), a
# missing revision or blob (missing), a damaged one (digest_mismatch) or an invalid one (invalid). Not "io" (an input/output error),
# "conflict" (a concurrent change), a timeout, or anything the add-on itself raised: those say the check could not be made.
STORE_FAULTS = frozenset(("store_mismatch", "missing", "digest_mismatch", "invalid"))


def store_fault(exc: BaseException) -> bool:
    return isinstance(exc, scene_view.CoreError) and exc.code in STORE_FAULTS


def sentence(text: str) -> str:
    text = text.strip()
    return text if text.endswith((".", "!", "?")) else text + "."


READ_ERRORS = (ValueError, OSError, RuntimeError, KeyError, TypeError, subprocess.TimeoutExpired)


def restore_selection(scene, ref: dict, folder: str) -> None:
    """The saved selection of a Scene whose store was verified and bound (see `attach_saved`). When it could not be shown, the
    attach record as it is now is remembered: the selection is kept only while that record stays."""
    attach_saved(scene, ref, folder)
    if scene.session_uid in _KEEP_SELECTION:
        _KEEP_SELECTION[scene.session_uid] = scene.asrp_attached


def attach_saved(scene, ref: dict, folder: str) -> None:
    """The saved selection of a Scene whose store was verified and bound: find its results, check them and attach. What cannot be
    proven leaves the cache off and says why; the saved selection is then kept for the next save, not replaced."""
    _KEEP_SELECTION.pop(scene.session_uid, None)
    sel = ref["selection"]
    if sel is None:
        return
    _KEEP_SELECTION[scene.session_uid] = None
    results = resolve_hint(sel["results_hint"], folder)
    if results is None or not os.path.exists(results):
        problem(scene, "The results this file was showing are not where they were saved. The cache stays off.")
        return
    try:
        manifest, digest = cache_binding.results_manifest(results)
        subject = manifest.get("subject")
        if (digest != sel["results_sha256"] or not isinstance(subject, dict) or subject.get("kind") != sel["subject_kind"]
                or subject.get("id") != sel["subject_id"] or (manifest.get("scene") or {}).get("revision") != sel["revision"]):
            problem(scene, "The results at the saved place are not the results this file was showing. The cache stays off.")
            return
        with bpy.context.temp_override(scene=scene):
            cache_binding.attach(bpy.context, results, sel["object_id"], sel["surface_id"], sel["layer"], read=(manifest, digest))
    except (ValueError, OSError, RuntimeError, KeyError, TypeError, AttributeError, subprocess.TimeoutExpired) as exc:
        problem(scene, f"The saved result was not shown again: {explain(exc)}")
        return
    _KEEP_SELECTION.pop(scene.session_uid, None)


def on_load() -> None:
    """File > Open: every Scene that carries a reference is checked and, when everything holds, shows its result again. It
    never raises: a Scene that cannot be restored says why in the File reference panel."""
    _PROBLEMS.clear()
    _KEEP_SELECTION.clear()
    _REFUSED.clear()
    edit_fields.forget_all()
    for scene in bpy.data.scenes:  # what came with the file is never an edit field: they are made again, from a verified view, below
        edit_fields.clear(scene)
    if not bpy.data.filepath:
        return
    try:
        restore_all(os.path.dirname(real(bpy.data.filepath)))
    finally:
        settle_blank_records(os.path.dirname(real(bpy.data.filepath)))
        for scene in bpy.data.scenes:  # the attach record the load leaves is the one a kept selection is compared with
            if scene.session_uid in _KEEP_SELECTION:
                _KEEP_SELECTION[scene.session_uid] = scene.asrp_attached


def settle_blank_records(folder: str) -> None:
    """The attach records `save_pre` blanked (no results path is in the file) that no attach on load wrote again: the results
    path is worked out from the relative hint, in memory only (the next save blanks it again), so that the panels still name a
    result that is gone or does not match and the cache stays off. A record whose hint leads nowhere is removed."""
    found: dict = {}  # results_sha256 -> where the hint leads
    for scene in bpy.data.scenes:
        ref = parse_ref(scene)
        sel = ref["selection"] if ref else None
        where = resolve_hint(sel["results_hint"], folder) if sel else None
        if where:
            found[sel["results_sha256"]] = where
        if is_blank_record(scene.asrp_attached):
            record = json.loads(scene.asrp_attached)
            if where and record.get("results_sha256") == sel["results_sha256"]:
                scene.asrp_attached = json.dumps({**record, "results": where})
            else:
                scene.asrp_attached = scene.asrp_source_result = scene.asrp_source_open = ""
    for mesh in bpy.data.meshes:
        if is_blank_record(mesh.get(cache_binding.MARK_ATTACH)):
            record = json.loads(mesh[cache_binding.MARK_ATTACH])
            if record.get("results_sha256") in found:
                mesh[cache_binding.MARK_ATTACH] = json.dumps({**record, "results": found[record["results_sha256"]]})
            else:
                del mesh[cache_binding.MARK_ATTACH]


def reverify_results(scene) -> None:
    """The Advanced results of a Scene were saved with their caches off and no run folder. The folder is taken from the modifier's
    own (relative) path; `asset.set_cache` checks the package and the cache file and only then switches the cache on. An entry
    that cannot be proven stays off."""
    from . import playback_cache, read_manifest

    for entry in scene.asrp_results:
        obj = entry.obj
        mods = [m for m in obj.modifiers if m.type == "MESH_CACHE" and m.name == cache_binding.MODIFIER_NAME] if asset.is_live(obj) else []
        if len(mods) != 1 or not mods[0].filepath:
            continue
        path = os.path.abspath(bpy.path.abspath(mods[0].filepath))
        try:
            manifest = read_manifest(os.path.dirname(path))
            if os.path.basename(path) != playback_cache(manifest, entry.version or "physics"):
                continue
            asset.set_cache(obj, os.path.dirname(path), manifest, os.path.basename(path))
        except (ValueError, OSError, KeyError, TypeError):
            continue
        if not entry.run_dir:
            entry.run_dir = str(Path(os.path.dirname(path)).resolve())


def verify_overlays() -> None:
    """After a load, in every Blender Scene (not only the current one): its Advanced results, Ziva's lips and the difference
    colours, and the highlight points are verified again; each one stays off unless its own check passes."""
    from . import compare

    for scene in list(bpy.data.scenes):
        with bpy.context.temp_override(scene=scene, view_layer=scene.view_layers[0]):
            for step in (reverify_results, lambda s: compare.sync(bpy.context), asset.follow_lips):
                try:
                    step(scene)
                except (RuntimeError, ValueError, OSError, ReferenceError, KeyError, TypeError, AttributeError):
                    pass


def restore_all(folder: str) -> None:
    bound = [(s, parse_ref(s)) for s in bpy.data.scenes if PROP_REF in s.keys()]
    for scene, ref in bound:
        if ref is None:
            _PROBLEMS[scene.session_uid] = "The reference saved in this file is damaged, so its scene is not opened again."
    good = [(s, r) for s, r in bound if r is not None]
    if len(document_ids(s for s, _r in good)) > 1:
        for scene, _ref in good:
            _PROBLEMS[scene.session_uid] = "The Scenes of this file do not agree on their document, so none is opened again."
        return
    for scene, ref in good:
        try:
            restore_scene(scene, ref, folder)
        except Exception as exc:  # noqa: BLE001  a handler that raises hides the load; say it in the panel
            problem(scene, f"The saved reference could not be restored: {explain(exc)}")


# --- locating a moved store (ruling 58, 59) -------------------------------------------------------------------------------


def needs_locate(scene) -> bool:
    """Locate case (a): this load refused the Scene because of its store: no saved place, not there, or a store fault (ruling 91)."""
    return scene.session_uid in _REFUSED and parse_ref(scene) is not None and live_binding(scene) is None


def is_bound(scene) -> bool:
    """Locate case (b): a verified view was bound to this Scene in this session (its store folder is in memory)."""
    return live_binding(scene) is not None and asset._OPEN_STORES.get(scene.session_uid) is not None


def run_in_progress() -> bool:
    return bool(sys.modules[__package__].SESSION.running)


class ASRP_OT_locate_store(bpy.types.Operator):
    bl_idname = "asrp.locate_store"
    bl_label = "Locate store"
    bl_description = ("Point this Blender Scene at the folder its scene store is in now. The folder is checked first (store id, "
                      "revision, every file); the saved place changes only in memory, and in the file when you save")

    store: bpy.props.StringProperty(subtype="DIR_PATH", description="The folder that holds the scene store",
                                options={"SKIP_SAVE"})
    directory: bpy.props.StringProperty(subtype="DIR_PATH", options={"HIDDEN", "SKIP_SAVE"})  # what Blender's folder chooser fills in

    def invoke(self, context, event):
        context.window_manager.fileselect_add(self)
        return {"RUNNING_MODAL"}

    def execute(self, context):
        scene = context.scene
        chosen = self.store or self.directory
        try:
            note = locate_store(scene, bpy.path.abspath(chosen) if chosen else "")
        except READ_ERRORS as exc:
            self.report({"ERROR"}, explain(exc))
            return {"CANCELLED"}
        self.report({"WARNING"} if note else {"INFO"}, note or "Scene store located.")
        return {"FINISHED"}


def locate_store(scene, chosen: str) -> str:
    """Point `scene`'s binding at the store folder `chosen` (ruling 88). Either (a) this load refused the Scene for its store: the
    candidate is verified like a load does, and the view, the edit fields and the saved selection are bound as the load would
    have; or (b) the Scene is bound in this session: the candidate is verified and only the store's place moves (the folder in
    memory and the hint), the shown result, selection, rows, edit fields and typed values stay. Anything else is refused. The
    file changes only with Blender's own Save. Raises ValueError and changes nothing when refused. Returns a line about the result
    when the store was located but the saved result could not be shown ("" otherwise)."""
    if run_in_progress():
        raise ValueError("A run is in progress. Wait for it or cancel it first.")
    ref = parse_ref(scene)
    bound, missing = is_bound(scene), needs_locate(scene)
    if ref is None or not (bound or missing):
        if scene.session_uid in _PROBLEMS:  # this load refused the Scene for another reason (document, damaged reference): say that
            why = _PROBLEMS[scene.session_uid]
        elif ref is None:
            why = "This Blender Scene has no scene reference of this file."
        else:
            why = ("This Blender Scene was not opened in this session and may be a copy of another Scene. "
                   "Open the scene in it with Open asset.")
        raise ValueError(f"Locate store does not apply to this Blender Scene. {why}")
    if not chosen or not os.path.isdir(chosen):
        raise ValueError("Choose the folder of the scene store.")
    candidate = os.path.abspath(chosen)
    want = ref
    if bound:
        binding = live_binding(scene)[0]
        want = {**ref, "store_id": binding["store_id"], "revision": binding["revision"]}
    try:
        view, read = verify_store(candidate, want)
    except READ_ERRORS as exc:
        if store_fault(exc):
            raise ValueError(f"This folder is not the scene store of this file: {explain(exc)}") from exc
        raise ValueError(f"This folder could not be checked: {sentence(explain(exc))} Try again once that is fixed.") from exc
    reach("hint_pending", candidate)  # test machinery: the candidate verified, nothing of the Scene has changed yet
    folder = os.path.dirname(real(bpy.data.filepath)) if bpy.data.filepath else None
    located = {**ref, "store_hint": relative_hint(folder, candidate) if folder else None}
    if bound:
        asset.set_open_store(scene, candidate)
        scene[PROP_REF] = dumps_ref(located)
    else:
        asset.bind_view(scene, view, candidate, read)
        _REFUSED.pop(scene.session_uid, None)
        _PROBLEMS.pop(scene.session_uid, None)
        scene[PROP_REF] = dumps_ref(located)
        if folder is not None:
            restore_selection(scene, located, folder)
    try:
        bpy.ops.ed.undo_push(message="Locate store")  # property writes alone do not mark the file as changed
    except RuntimeError:
        pass
    text = _PROBLEMS.get(scene.session_uid, "") if not bound else ""
    return f"Scene store located. {text}" if text else ""


def draw_locate(context, layout, scene, missing_only: bool) -> None:
    """The Locate store button: in the Open step while the store is missing (with a line that says so), and always under Advanced."""
    if missing_only and not needs_locate(scene):
        return
    if missing_only:
        line = "The scene store did not verify." if _REFUSED.get(scene.session_uid) == "unverified" else "The scene store is missing."
        sys.modules[__package__].wrapped(context, layout, line, "ERROR", alert=True)
    row = layout.row()
    row.enabled = not run_in_progress()
    row.operator(ASRP_OT_locate_store.bl_idname, icon="FILE_FOLDER")


# --- the panel ----------------------------------------------------------------------------------------------------------


class ASRP_PT_file_reference(bpy.types.Panel):
    """Why the reference saved in this file was not restored: only drawn when there is something to say."""
    bl_label = "File reference"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "ASRP"
    bl_parent_id = "ASRP_PT_main"

    @classmethod
    def poll(cls, context):
        return bool(_PROBLEMS.get(context.scene.session_uid))

    def draw(self, context):
        sys.modules[__package__].wrapped(context, self.layout, _PROBLEMS.get(context.scene.session_uid, ""), "ERROR", alert=True)


def register() -> None:
    bpy.utils.register_class(ASRP_OT_locate_store)
    bpy.utils.register_class(ASRP_PT_file_reference)
    for handlers, fn in ((bpy.app.handlers.save_pre, save_pre), (bpy.app.handlers.save_post, save_post),
                         (bpy.app.handlers.save_post_fail, save_post_fail)):
        if fn not in handlers:
            handlers.append(fn)


def unregister() -> None:
    global _PENDING
    for handlers, fn in ((bpy.app.handlers.save_pre, save_pre), (bpy.app.handlers.save_post, save_post),
                         (bpy.app.handlers.save_post_fail, save_post_fail)):
        if fn in handlers:
            handlers.remove(fn)
    _PENDING = None
    bpy.utils.unregister_class(ASRP_PT_file_reference)
    bpy.utils.unregister_class(ASRP_OT_locate_store)


# --- test machinery: a barrier inside Blender's own save ------------------------------------------------------------------
#
# Two stages of the save can be named by the environment of a test (spec section 8): `blend_staged`, Blender's temporary
# file "<target>@" complete and closed while the target is not yet replaced, and `blend_committed`, the target just
# committed with nothing after it run. At the stage one JSON line {stage, pid, path} goes to the pipe the test inherited,
# then this process blocks reading one byte from its standard input (a byte: go on; end of file: exit at once).
#
# `blend_staged` is made exact on Windows by holding "<target>@" open without the right to rename it while Blender writes:
# its write goes on, its last step (renaming the temporary file onto the target) is refused by the operating system, and the
# save ends in `save_post_fail` with the temporary file complete and the target not replaced. Elsewhere that stage is not
# reported (a rename there cannot be held back).

_STAGE_DONE: set = set()
_HELD: dict = {}


def armed(stage: str) -> bool:
    return os.environ.get("ASRP_TEST_BARRIER") == stage and bool(os.environ.get("ASRP_TEST_BARRIER_PIPE")) and stage not in _STAGE_DONE


def hold_staged(target: str) -> None:
    if not armed("blend_staged") or os.name != "nt":
        return
    import ctypes
    from ctypes import wintypes

    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateFileW.restype = wintypes.HANDLE
    k32.CreateFileW.argtypes = (wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID, wintypes.DWORD, wintypes.DWORD,
                                wintypes.HANDLE)
    k32.CloseHandle.argtypes = (wintypes.HANDLE,)
    handle = k32.CreateFileW(target + "@", 0x80000000 | 0x40000000, 0x1 | 0x2, None, 4, 0x80, None)  # read+write; share read+write only
    if handle not in (None, 0, ctypes.c_void_p(-1).value):
        _HELD[target] = lambda: k32.CloseHandle(handle)


def reach_staged(target: str) -> None:
    release = _HELD.pop(target, None)
    if release is not None:
        try:
            if os.path.isfile(target + "@"):
                reach("blend_staged", target + "@")
        finally:
            release()


def reach(stage: str, path: str) -> None:
    if not armed(stage):
        return
    _STAGE_DONE.add(stage)
    value = os.environ["ASRP_TEST_BARRIER_PIPE"]
    if os.name == "nt":
        import msvcrt

        fd = msvcrt.open_osfhandle(int(value), os.O_WRONLY)
    else:
        fd = int(value)
    os.write(fd, (json.dumps({"stage": stage, "pid": os.getpid(), "path": os.path.abspath(path)}) + "\n").encode("utf-8"))
    if not os.read(0, 1):
        os._exit(0)
