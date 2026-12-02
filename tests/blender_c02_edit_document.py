"""Run INSIDE Blender, headless (tests/test_c02_edit_document.py starts it): T-44 ticket 013 on the add-on itself, the
Physics setup's "Edit parameters".

    blender --background --factory-startup --python-exit-code 1 --python tests/blender_c02_edit_document.py -- <steps.json>

steps.json: {"result": <path>, "steps": [...]}. The steps run in order in one Blender session; each records what it
observed and the next step goes on whatever happened (an exception is recorded, never hidden). Steps:

    {"do": "open", "store", "revision", "store_id"}   bpy.ops.asrp.open_scene(store=, revision=, store_id=) (ticket 009)
    {"do": "attach", "results", "object_id", "surface_id", "layer"}
                                                      bpy.ops.asrp.attach_result(...)                      (ticket 010)
    {"do": "frame", "frame"}                          scene.frame_set(frame)
    {"do": "save", "how", "filepath"?}                Blender's own save: "as", "save" or "copy" (Save Copy), as in
                                                      tests/blender_c02_blend_save.py (ticket 012)
    {"do": "sha", "path"} / {"do": "copy_file", "src", "dst"}   a file's sha256 / a byte copy of it (and its sha256)
    {"do": "swap_dirs", "a", "b"}                     exchange the names of two folders (a store and another one)
    {"do": "open_file", "filepath"}                   bpy.ops.wm.open_mainfile(filepath=, load_ui=False)
    {"do": "dirty"}                                   bpy.data.is_dirty
    {"do": "dump"}                                    every object of the current scene, with the evaluated mesh
    {"do": "panel"}                                   draw every ASRP panel with a recording layout (texts, operators,
                                                      properties, the edit controls found, the panels' options)
    {"do": "set", "owner_id", "field", "value"}       set the Physics setup's edit control of that parameter
    {"do": "set", "entity_id", "label"}               set the Physics setup's label control of that entity
    {"do": "apply", "fault"?, "interfere"?, ...}      bpy.ops.asrp.apply_edits(), watched (below)

THE EDIT CONTROLS (the entry point the test file states): drawing ASRP_PT_setup, and the panels whose bl_parent_id
leads to it, with a recording layout, every `layout.prop(data, name)` whose `data` has string attributes `owner_id` and
`field` is the control of that view parameter, and every one whose `data` has a string attribute `entity_id` is the
label control of that entity. "set" finds the control there and writes the value the way the property is typed (a
float to a FLOAT property, the text a researcher would type to a STRING one: repr of the number, or the label), as
typing into the drawn field does. Nothing else of the add-on's storage is assumed.

"apply" records, for every command line the add-on starts through subprocess.Popen, the argv and, for `asrp scene
edit`, the patch it hands over: the bytes of the --patch file as they are when the process starts, or for "--patch -"
the input given to communicate(). Faults and interference act at that boundary, once per apply:

    fault "fail_exit"        the `scene edit` command is replaced by a process that writes one JSON error object
                             {code:"io",...} to stderr and exits 1 (the core is not run; nothing is published)
    fault "wrong_response"   the real `scene edit` runs and publishes; its stdout object's store_id is replaced by
                             another UUIDv4 before the add-on reads it
    interfere "document"     after the real `scene edit` has exited 0 and before the add-on has its stdout: every
                             Blender Scene's asrp_document_id is replaced by a new UUIDv4 (what Save As does in memory,
                             ticket 012; ruling 54 puts the id on the bound Scenes in memory)
    interfere "binding"      at the same moment: bpy.ops.asrp.open_scene(store=, revision=<"revision">, store_id=) in
                             the same Blender Scene (the binding is re-opened at another revision)
    interfere "sibling"      at the same moment: another child of the same parent is published through the core's own
                             command (<"core"> + `scene edit <"parent"> --store --expect-store-id --patch <"patch">`,
                             as a second window or process would) and this Blender Scene's binding is moved to it with
                             bpy.ops.asrp.open_scene(store=, revision=<that child>, store_id=)

Background Blender runs an operator to its end on the main thread, so no host change can happen between a commit
starting and its response except at this boundary; the boundary is reached deterministically (no sleep).

Steps added for rulings 80 to 84:

    {"do": "fields"}                                  the edit fields that EXIST, found without drawing anything: every
                                                      PropertyGroup reachable from a Python-defined property of a Blender
                                                      Scene or of the window manager whose string attributes are
                                                      `owner_id` and `field` (a parameter) or `entity_id` (a label), per
                                                      Blender Scene ("" for the window manager), with all its values
    {"do": "spy_draw"}                                draw ASRP_PT_setup and the panels under it, recording every process
                                                      started (subprocess.Popen._execute_child), every timer registered
                                                      (bpy.app.timers.register) and every difference in Blender's data
                                                      (every Scene's, object's and mesh's custom properties and every
                                                      Python-defined property of the Scenes and the window manager, walked
                                                      into PropertyGroups and collections; object and mesh names)
    {"do": "tamper_fields", "keep": [[owner, field] | [entity], ...]}
                                                      write a made-up value into every writable property of every edit
                                                      field's data except `owner_id`, `field`, `entity_id` and the typed
                                                      text of the fields named in keep ("999.0" in a parameter's string
                                                      properties, "tampered" in a label's, 999 in numbers)
    {"do": "copy_scene", "type", "name"}              bpy.ops.scene.new(type=) (LINK_COPY or FULL_COPY: Blender's own
                                                      Scene copy), the new Scene renamed `name`, the current Scene set back
    {"do": "twin", "object_id", "scene", "name"}      a new Blender Scene `scene` with a new object `name` that uses the mesh
                                                      of the current Scene's object marked object_id (a linked duplicate)
    {"do": "switch_scene", "name"}                    make that Blender Scene the window's scene
    {"do": "dump", "scene"?}                          as "dump", of the named Blender Scene
    {"do": "damage", "path" | "object_id"}            flip the last byte of a file (or of the file the object's one Mesh
                                                      Cache modifier plays)
    {"do": "memory"}                                  every Blender Scene's asrp* properties (custom or registered)

Steps added for ruling 86:

    {"do": "remember_control", "owner_id", "field"}   note which property the drawn control of that parameter edits
    {"do": "set_stored", "scene", "owner_id", "field", "value"}
                                                      write the value into that property of the field stored on the named
                                                      Scene (found as in "fields", without drawing)
    {"do": "append_scene", "path", "source", "name"}  File > Append of the Scene `source` from a saved .blend into the open
                                                      file (bpy.data.libraries.load, link=False), renamed `name`
    {"do": "reregister"}                              the add-on's unregister() then register() while the file stays open
                                                      (what disabling and enabling it in the preferences calls)

Each step is framed on stdout by "@@ASRP-STEP <i> BEGIN/END" lines (flushed), so the test can give each step the
operator reports Blender prints in background mode ("Info: ...", "Warning: ...", "Error: ...").
"""

import hashlib
import json
import os
import shutil
import struct
import subprocess
import sys
import traceback
import types
import uuid
from pathlib import Path

import bpy

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "blender_addon"))
import asrp_blender  # noqa: E402

spec = json.loads(Path(sys.argv[sys.argv.index("--") + 1]).read_text(encoding="utf-8"))
asrp_blender.register()

DOC = "asrp_document_id"
NOT_A_CONTROL = {"owner_id", "field", "entity_id", "unit", "source", "note", "editable", "kind"}


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def plain(value):
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    if isinstance(value, bpy.types.ID):
        return f"<ID {type(value).__name__} {value.name}>"
    if hasattr(value, "to_dict"):
        return {k: plain(v) for k, v in value.to_dict().items()}
    if isinstance(value, dict):
        return {str(k): plain(v) for k, v in value.items()}
    if hasattr(value, "to_list"):
        return [plain(v) for v in value.to_list()]
    if isinstance(value, (list, tuple)):
        return [plain(v) for v in value]
    return repr(value)


def marks(idblock) -> dict:
    return {k: plain(idblock[k]) for k in idblock.keys() if k.startswith("asrp_")}


def f32_hex(values) -> str:
    return struct.pack(f"<{len(values)}f", *values).hex()


# --- the panels, drawn with a recording layout -------------------------------------------------------------------


class Rec:
    def __init__(self, log, parent=None):
        self.log, self.parent = log, parent
        self.enabled, self.alert, self.alignment, self.active, self.scale_y = True, False, "EXPAND", True, 1.0
        self.use_property_split = self.use_property_decorate = False

    def label(self, text="", **kw):
        self.log.append({"what": "label", "text": str(text)})

    def operator(self, idname, text="", **kw):
        op = types.SimpleNamespace()
        enabled, node = True, self
        while node is not None:  # a button works only when its layout and every layout above it are enabled
            enabled = enabled and bool(node.enabled)
            node = node.parent
        self.log.append({"what": "op", "idname": idname, "text": str(text or ""), "props": op, "enabled": enabled})
        return op

    def prop(self, data, name="", **kw):
        self.log.append({"what": "prop", "data": data, "name": name, "text": str(kw.get("text") or "")})

    def row(self, **kw):
        return Rec(self.log, self)

    split = column = box = row

    def __getattr__(self, name):  # separator, template_*, ...: draws no row
        def make(*args, **kw):
            return Rec(self.log, self)
        return make


def draw(cls) -> list:
    log = []
    me = types.SimpleNamespace(layout=Rec(log), bl_label=getattr(cls, "bl_label", ""))
    for name, fn in vars(cls).items():
        if callable(fn) and name not in ("draw", "poll", "draw_header"):
            setattr(me, name, types.MethodType(fn, me))
    cls.draw(me, bpy.context)
    return log


def panel_classes() -> dict:
    return {n: getattr(asrp_blender, n) for n in sorted(dir(asrp_blender)) if n.startswith("ASRP_PT_")}


def under_setup(name: str, classes: dict) -> bool:
    """ASRP_PT_setup itself, or a panel whose bl_parent_id chain leads to it."""
    seen = set()
    while name and name not in seen:
        if name == "ASRP_PT_setup":
            return True
        seen.add(name)
        cls = classes.get(name)
        name = getattr(cls, "bl_parent_id", "") if cls is not None else ""
    return False


def _str_attr(data, key):
    try:
        value = getattr(data, key)
    except Exception:  # noqa: BLE001
        return None
    return value if isinstance(value, str) else None


def controls() -> dict:
    """The edit controls drawn in Physics setup (and its child panels): {"params": {(owner, field): [(data, name)]},
    "labels": {entity_id: [(data, name)]}}."""
    classes = panel_classes()
    params, labels = {}, {}
    for name, cls in classes.items():
        if not under_setup(name, classes):
            continue
        for r in draw(cls):
            if r["what"] != "prop" or r["name"] in NOT_A_CONTROL or r["data"] is None:
                continue
            owner, field, ent = (_str_attr(r["data"], k) for k in ("owner_id", "field", "entity_id"))
            if owner is not None and field is not None:
                params.setdefault((owner, field), []).append((r["data"], r["name"]))
            elif ent is not None:
                labels.setdefault(ent, []).append((r["data"], r["name"]))
    return {"params": params, "labels": labels}


def _value_of(data, name):
    try:
        return plain(getattr(data, name))
    except Exception:  # noqa: BLE001
        return None


def panel() -> dict:
    classes = panel_classes()
    out = {"texts": [], "ops": [], "props": [], "errors": {}, "panels": {}}
    for name, cls in classes.items():
        out["panels"][name] = {"options": sorted(getattr(cls, "bl_options", set()) or ()),
                               "parent": getattr(cls, "bl_parent_id", ""), "under_setup": under_setup(name, classes)}
        try:
            log = draw(cls)
        except Exception:  # noqa: BLE001
            out["errors"][name] = traceback.format_exc(limit=4)
            continue
        for r in log:
            if r["what"] in ("label", "op", "prop") and r["text"]:
                out["texts"].append({"panel": name, "text": r["text"]})
            if r["what"] == "op":
                out["ops"].append({"panel": name, "idname": r["idname"], "text": r["text"], "enabled": r["enabled"]})
            if r["what"] == "prop":
                d = r["data"]
                out["props"].append({"panel": name, "name": r["name"], "text": r["text"],
                                     "owner_id": _str_attr(d, "owner_id"), "field": _str_attr(d, "field"),
                                     "entity_id": _str_attr(d, "entity_id"), "value": _value_of(d, r["name"])})
    try:
        found = controls()
        out["controls"] = {"params": [[o, f, len(v)] for (o, f), v in sorted(found["params"].items())],
                           "labels": [[e, len(v)] for e, v in sorted(found["labels"].items())]}
        out["values"] = {"params": [[o, f, _value_of(*v[0])] for (o, f), v in sorted(found["params"].items())],
                         "labels": [[e, _value_of(*v[0])] for e, v in sorted(found["labels"].items())]}
    except Exception:  # noqa: BLE001
        out["errors"]["controls"] = traceback.format_exc(limit=4)
    return out


def write_control(data, name, value) -> None:
    prop = data.bl_rna.properties[name]
    if prop.type == "FLOAT":
        setattr(data, name, float(value))
    elif prop.type == "INT":
        setattr(data, name, int(value))
    elif prop.type == "STRING":
        setattr(data, name, value if isinstance(value, str) else repr(value))
    else:
        raise TypeError(f"the control {name} is a {prop.type} property")


def set_control(step: dict) -> dict:
    found = controls()
    if "entity_id" in step:
        hits = found["labels"].get(step["entity_id"], [])
        value, what = step["label"], f"label control of {step['entity_id']}"
    else:
        hits = found["params"].get((step["owner_id"], step["field"]), [])
        value, what = step["value"], f"edit control of {step['owner_id']} {step['field']}"
    if len(hits) != 1:
        raise RuntimeError(f"Physics setup draws {len(hits)} {what}, not one")
    data, name = hits[0]
    write_control(data, name, value)
    return {"set": what, "now": _value_of(data, name)}


# --- watching what the add-on starts -----------------------------------------------------------------------------

_REAL_POPEN = subprocess.Popen
SPAWNED: list = []
WATCH = {"fault": None, "interfere": None, "step": None, "armed": False, "events": []}


def _is_edit(args: list) -> bool:
    return "scene" in args and "edit" in args and args.index("edit") == args.index("scene") + 1


def _arg_after(args: list, flag: str):
    return args[args.index(flag) + 1] if flag in args and args.index(flag) + 1 < len(args) else None


def _interfere() -> None:
    kind, step = WATCH["interfere"], WATCH["step"]
    record = {"interfere": kind}
    if kind == "document":
        new = str(uuid.uuid4())
        changed = []
        for s in bpy.data.scenes:
            if DOC in s.keys():
                s[DOC] = new
                changed.append(s.name)
            elif hasattr(type(s), DOC) or DOC in s.bl_rna.properties:
                if getattr(s, DOC, ""):
                    setattr(s, DOC, new)
                    changed.append(s.name)
        record.update(new=new, scenes=changed)
    elif kind == "binding":
        state = bpy.ops.asrp.open_scene(store=step["store"], revision=step["revision"], store_id=step["store_id"])
        record["state"] = sorted(state)
    elif kind == "sibling":
        done = _REAL_POPEN([*step["core"], "scene", "edit", step["parent"], "--store", step["store"],
                            "--expect-store-id", step["store_id"], "--patch", step["patch"]],
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        so, se = done.communicate(timeout=600)
        if done.returncode != 0:
            raise RuntimeError(f"test set-up: the sibling edit failed: {se!r}")
        revision = json.loads(so.decode("utf-8"))["revision"]
        state = bpy.ops.asrp.open_scene(store=step["store"], revision=revision, store_id=step["store_id"])
        record.update(revision=revision, state=sorted(state))
    else:
        raise ValueError(f"unknown interference {kind!r}")
    WATCH["events"].append(record)


class _WatchedPopen(_REAL_POPEN):
    def __init__(self, args, *a, **k):
        listed = [args] if isinstance(args, str) else [os.fsdecode(os.fspath(x)) for x in args]
        self._asrp = {"argv": listed, "edit": _is_edit(listed), "patch": None, "patch_from": None}
        SPAWNED.append(self._asrp)
        self._asrp_done = False
        if self._asrp["edit"]:
            p = _arg_after(listed, "--patch")
            if p and p != "-":
                self._asrp["patch_from"] = "file"
                self._asrp["patch"] = Path(p).read_bytes().decode("utf-8", "replace") if Path(p).is_file() else None
            elif p == "-":
                self._asrp["patch_from"] = "stdin"
            if WATCH["armed"] and WATCH["fault"] == "fail_exit":
                WATCH["armed"] = False
                WATCH["events"].append({"fault": "fail_exit"})
                code = ("import json, sys; sys.stderr.write(json.dumps({'code': 'io', 'message': 'test fault: the "
                        "store could not be written', 'at': None, 'expected': None, 'actual': None}) + '\\n'); "
                        "sys.exit(1)")
                args = [sys.executable, "-I", "-c", code]
        super().__init__(args, *a, **k)

    def _after(self, stdout):
        if self._asrp_done or not self._asrp["edit"] or not WATCH["armed"] or self.returncode != 0:
            return stdout
        self._asrp_done = True
        WATCH["armed"] = False
        if WATCH["interfere"]:
            _interfere()
        if WATCH["fault"] == "wrong_response" and stdout is not None:
            text = stdout.decode("utf-8") if isinstance(stdout, bytes) else stdout
            obj = json.loads(text)
            obj["store_id"] = str(uuid.uuid4())
            WATCH["events"].append({"fault": "wrong_response", "store_id": obj["store_id"]})
            new = json.dumps(obj) + "\n"
            return new.encode("utf-8") if isinstance(stdout, bytes) else new
        return stdout

    def communicate(self, input=None, *a, **k):  # noqa: A002
        if self._asrp["edit"] and self._asrp["patch_from"] == "stdin" and input is not None:
            self._asrp["patch"] = input.decode("utf-8", "replace") if isinstance(input, bytes) else input
        self._asrp_in_communicate = True
        try:
            out, err = super().communicate(input, *a, **k)
        finally:
            self._asrp_in_communicate = False
        return self._after(out), err

    def wait(self, *a, **k):
        code = super().wait(*a, **k)
        if not getattr(self, "_asrp_in_communicate", False):
            self._after(None)
        return code


def press(call) -> dict:
    try:
        state = call()
        return {"finished": "FINISHED" in state, "state": sorted(state), "error": ""}
    except Exception as exc:  # noqa: BLE001  recorded, the test shows it
        return {"finished": False, "state": [], "error": f"{type(exc).__name__}: {exc}"}


def apply(step: dict) -> dict:
    SPAWNED.clear()
    WATCH.update(fault=step.get("fault"), interfere=step.get("interfere"), step=step,
                 armed=bool(step.get("fault") or step.get("interfere")), events=[])
    subprocess.Popen = _WatchedPopen
    try:
        out = press(lambda: bpy.ops.asrp.apply_edits())
    finally:
        subprocess.Popen = _REAL_POPEN
        WATCH["armed"] = False
    out["spawned"] = [dict(x) for x in SPAWNED]
    out["edits"] = [x for x in out["spawned"] if x["edit"]]
    out["events"] = list(WATCH["events"])
    out["dirty"] = bpy.data.is_dirty
    return out


# --- reading Blender's own data ----------------------------------------------------------------------------------


def file_state(path: str) -> dict:
    p = Path(bpy.path.abspath(path)) if path else None
    if p is None or not p.is_file():
        return {"path": str(p) if p else "", "exists": False}
    data = p.read_bytes()
    receipt = p.parent / "playback.json"
    out = {"path": os.path.normcase(os.path.realpath(p)), "exists": True, "sha256": sha(data), "receipt": None}
    if receipt.is_file():
        try:
            out["receipt"] = json.loads(receipt.read_bytes().decode("utf-8"))
        except ValueError:
            out["receipt"] = "<not json>"
    return out


def modifiers(obj) -> list:
    out = []
    for m in obj.modifiers:
        item = {"name": m.name, "type": m.type, "show_viewport": m.show_viewport, "show_render": m.show_render}
        if m.type == "MESH_CACHE":
            item["filepath"] = m.filepath
            item["file"] = file_state(m.filepath)
        out.append(item)
    return out


def dump() -> dict:
    scene = bpy.context.scene
    bpy.context.view_layer.update()
    dg = bpy.context.evaluated_depsgraph_get()
    objects = []
    for obj in scene.objects:
        item = {"name": obj.name, "type": obj.type, "modifiers": modifiers(obj), "object_marks": marks(obj)}
        if obj.type == "MESH":
            me = obj.data
            n = len(me.vertices)
            co = [0.0] * (3 * n)
            me.vertices.foreach_get("co", co)
            item.update({"mesh_name": me.name, "marks": marks(me), "co_f32_hex": f32_hex(co),
                         "polygons": [list(p.vertices) for p in me.polygons], "rows": None})
            attr = me.attributes.get("asrp_source_row")
            if attr is not None and attr.domain == "POINT" and attr.data_type == "INT":
                rows = [0] * n
                attr.data.foreach_get("value", rows)
                item["rows"] = rows
            ev = obj.evaluated_get(dg)
            em = ev.to_mesh()
            try:
                eco = [0.0] * (3 * len(em.vertices))
                em.vertices.foreach_get("co", eco)
                item["eval_local_f32_hex"] = f32_hex(eco)
            finally:
                ev.to_mesh_clear()
        objects.append(item)
    return {"scene": scene.name, "frame": scene.frame_current, "objects": objects}


def scene_props(s) -> dict:
    out = {k: plain(s[k]) for k in s.keys() if k.startswith("asrp")}
    for p in s.bl_rna.properties:
        if p.identifier.startswith("asrp") and p.identifier not in out:
            try:
                value = getattr(s, p.identifier)
            except Exception:  # noqa: BLE001
                continue
            out[p.identifier] = value if isinstance(value, (str, int, float, bool)) else repr(value)
    return out


def memory() -> dict:
    return {"filepath": bpy.data.filepath, "scenes": {s.name: scene_props(s) for s in bpy.data.scenes}}


IDENTITY = ("owner_id", "field", "entity_id")


def deep(value, depth: int):
    """A plain copy of a property value: IDs by name, PropertyGroups and collections walked, Blender's own structs by type."""
    if isinstance(value, bpy.types.ID):
        return f"<ID {type(value).__name__} {value.name}>"
    if depth > 5:
        return repr(value)
    if isinstance(value, bpy.types.bpy_prop_collection):
        return [deep(x, depth + 1) for x in value]
    if isinstance(value, bpy.types.PropertyGroup):
        return struct_values(value, False, depth + 1)
    if isinstance(value, bpy.types.bpy_struct):
        return f"<{type(value).__name__}>"
    return plain(value)


def struct_values(data, runtime_only: bool, depth: int = 0) -> dict:
    out = {}
    for p in data.bl_rna.properties:
        if p.identifier == "rna_type" or (runtime_only and not p.is_runtime):
            continue
        try:
            out[p.identifier] = deep(getattr(data, p.identifier), depth)
        except Exception:  # noqa: BLE001
            out[p.identifier] = "<unreadable>"
    return out


def snapshot() -> dict:
    idp = lambda block: {k: plain(block[k]) for k in block.keys()}  # noqa: E731
    return {"scenes": {s.name: {"idprops": idp(s), "rna": struct_values(s, True)} for s in bpy.data.scenes},
            "window_manager": struct_values(bpy.context.window_manager, True),
            "objects": {o.name: {"idprops": idp(o), "data": o.data.name if o.data is not None else None,
                                 "scenes": sorted(s.name for s in o.users_scene)} for o in bpy.data.objects},
            "meshes": {m.name: idp(m) for m in bpy.data.meshes}}


def differences(a, b, path="") -> list:
    if isinstance(a, dict) and isinstance(b, dict):
        out = []
        for k in sorted(set(a) | set(b)):
            out += differences(a.get(k, "<absent>"), b.get(k, "<absent>"), f"{path}/{k}")
        return out
    return [] if json.dumps(a, sort_keys=True, default=repr) == json.dumps(b, sort_keys=True, default=repr) else [path]


def _groups_under(data, depth: int, out: list) -> None:
    if depth > 3:
        return
    for p in data.bl_rna.properties:
        if p.identifier == "rna_type" or p.type not in ("POINTER", "COLLECTION"):
            continue
        try:
            value = getattr(data, p.identifier)
        except Exception:  # noqa: BLE001
            continue
        items = list(value) if p.type == "COLLECTION" else [value]
        for item in items:
            if isinstance(item, bpy.types.PropertyGroup):
                out.append(item)
                _groups_under(item, depth + 1, out)


def field_groups(holder) -> list:
    groups = []
    for p in holder.bl_rna.properties:
        if not p.is_runtime or p.type not in ("POINTER", "COLLECTION"):
            continue
        try:
            value = getattr(holder, p.identifier)
        except Exception:  # noqa: BLE001
            continue
        items = list(value) if p.type == "COLLECTION" else [value]
        for item in items:
            if isinstance(item, bpy.types.PropertyGroup):
                groups.append(item)
                _groups_under(item, 1, groups)
    return groups


REMEMBERED: dict = {}  # (owner_id, field) -> the identifier of the property the drawn control edits


def remember_control(step: dict) -> dict:
    hits = controls()["params"].get((step["owner_id"], step["field"]), [])
    if len(hits) != 1:
        raise RuntimeError(f"Physics setup draws {len(hits)} controls of {step['owner_id']} {step['field']}")
    REMEMBERED[(step["owner_id"], step["field"])] = hits[0][1]
    return {"property": hits[0][1]}


def set_stored(step: dict) -> dict:
    """Write a value into the field of (owner_id, field) that is stored on the named Scene, without drawing: the
    property the drawn control edited (remember_control) of the PropertyGroup with those owner_id/field."""
    key = (step["owner_id"], step["field"])
    name = REMEMBERED[key]
    hits = [g for g in field_groups(bpy.data.scenes[step["scene"]])
            if (_str_attr(g, "owner_id"), _str_attr(g, "field")) == key]
    if len(hits) != 1:
        raise RuntimeError(f"{len(hits)} stored fields of {key} on {step['scene']}")
    write_control(hits[0], name, step["value"])
    return {"property": name, "now": _value_of(hits[0], name)}


def append_scene(step: dict) -> dict:
    """File > Append of a Scene datablock from a saved .blend into the open file (bpy.data.libraries.load)."""
    before = {s.name for s in bpy.data.scenes}
    with bpy.data.libraries.load(step["path"], link=False) as (src, dst):
        dst.scenes = [step["source"]]
    new = [s for s in bpy.data.scenes if s.name not in before]
    if len(new) != 1:
        raise RuntimeError(f"appending made {len(new)} Scenes")
    new[0].name = step["name"]
    return {"scene": new[0].name, "current": bpy.context.scene.name}


def stored_fields() -> list:
    """The edit fields that exist (no draw): PropertyGroups under a Python-defined property of a Scene or the window
    manager with string `owner_id` and `field`, or string `entity_id`."""
    out = []
    holders = [(s.name, s) for s in bpy.data.scenes] + [("", bpy.context.window_manager)]
    for where, holder in holders:
        groups = field_groups(holder)
        for g in groups:
            owner, field, ent = (_str_attr(g, k) for k in IDENTITY)
            if owner is not None and field is not None and (owner or field):
                out.append({"scene": where, "owner_id": owner, "field": field, "values": struct_values(g, False)})
            elif ent:
                out.append({"scene": where, "entity_id": ent, "values": struct_values(g, False)})
    return out


def spy_draw() -> dict:
    classes = panel_classes()
    before = snapshot()
    started, timers, errors = [], [], {}
    real_exec, real_timer = _REAL_POPEN._execute_child, bpy.app.timers.register

    def exec_spy(self, args, *a, **k):
        started.append([os.fsdecode(os.fspath(x)) for x in args] if isinstance(args, (list, tuple)) else [str(args)])
        return real_exec(self, args, *a, **k)

    def timer_spy(function, *a, **k):
        timers.append(getattr(function, "__qualname__", repr(function)))
        return real_timer(function, *a, **k)

    _REAL_POPEN._execute_child = exec_spy
    bpy.app.timers.register = timer_spy
    try:
        for name, cls in classes.items():
            if under_setup(name, classes):
                try:
                    draw(cls)
                except Exception:  # noqa: BLE001
                    errors[name] = traceback.format_exc(limit=4)
    finally:
        _REAL_POPEN._execute_child = real_exec
        bpy.app.timers.register = real_timer
    return {"spawned": started, "timers": timers, "changed": differences(before, snapshot())[:40], "errors": errors}


def tamper_fields(step: dict) -> dict:
    keep = {tuple(k) for k in step.get("keep", [])}
    found = controls()
    written = []
    for kind, table in (("param", found["params"]), ("label", found["labels"])):
        for key, hits in table.items():
            key = key if isinstance(key, tuple) else (key,)
            for data, name in hits:
                for p in data.bl_rna.properties:
                    ident = p.identifier
                    if ident == "rna_type" or ident in IDENTITY or p.is_readonly or (key in keep and ident == name):
                        continue
                    if p.type == "STRING":
                        setattr(data, ident, "999.0" if kind == "param" else "tampered")
                    elif p.type == "FLOAT" and not getattr(p, "array_length", 0):
                        setattr(data, ident, min(999.0, p.hard_max))
                    elif p.type == "INT" and not getattr(p, "array_length", 0):
                        setattr(data, ident, min(999, p.hard_max))
                    else:
                        continue
                    written.append([list(key), ident])
    return {"written": written}


def marked(scene, object_id: str):
    found = [o for o in scene.objects if o.type == "MESH" and o.data.get("asrp_object_id") == object_id]
    if len(found) != 1:
        raise RuntimeError(f"{len(found)} objects marked {object_id} in {scene.name}")
    return found[0]


def copy_scene(step: dict) -> dict:
    source = bpy.context.scene
    out = press(lambda: bpy.ops.scene.new(type=step["type"]))
    new = bpy.context.scene
    if new is not source:
        new.name = step["name"]
    bpy.context.window.scene = source
    out.update(scene=new.name, source=source.name, current=bpy.context.scene.name)
    return out


def twin(step: dict) -> dict:
    obj = marked(bpy.context.scene, step["object_id"])
    other = bpy.data.scenes.new(step["scene"])
    new = bpy.data.objects.new(step["name"], obj.data)
    other.collection.objects.link(new)
    return {"object": obj.name, "twin": new.name, "scene": other.name, "mesh_users": obj.data.users}


def save(step: dict) -> dict:
    how = step["how"]
    if how == "as":
        out = press(lambda: bpy.ops.wm.save_as_mainfile(filepath=step["filepath"]))
    elif how == "save":
        out = press(lambda: bpy.ops.wm.save_mainfile())
    elif how == "copy":
        out = press(lambda: bpy.ops.wm.save_as_mainfile(filepath=step["filepath"], copy=True))
    else:
        raise ValueError(f"unknown save {how!r}")
    out["dirty"] = bpy.data.is_dirty
    return out


def run(step: dict) -> dict:
    do = step["do"]
    if do == "open":
        return press(lambda: bpy.ops.asrp.open_scene(store=step["store"], revision=step["revision"],
                                                     store_id=step["store_id"]))
    if do == "attach":
        return press(lambda: bpy.ops.asrp.attach_result(results=step["results"], object_id=step["object_id"],
                                                        surface_id=step["surface_id"], layer=step["layer"]))
    if do == "frame":
        bpy.context.scene.frame_set(int(step["frame"]))
        return {"frame": bpy.context.scene.frame_current}
    if do == "save":
        return save(step)
    if do == "sha":
        p = Path(step["path"])
        return {"exists": p.is_file(), "sha256": sha(p.read_bytes()) if p.is_file() else None}
    if do == "copy_file":
        shutil.copyfile(step["src"], step["dst"])
        return {"sha256": sha(Path(step["dst"]).read_bytes())}
    if do == "swap_dirs":
        a, b = Path(step["a"]), Path(step["b"])
        tmp = a.with_name(a.name + ".swap")
        a.rename(tmp)
        b.rename(a)
        tmp.rename(b)
        return {"swapped": [str(a), str(b)]}
    if do == "open_file":
        return press(lambda: bpy.ops.wm.open_mainfile(filepath=step["filepath"], load_ui=False))
    if do == "dirty":
        return {"dirty": bpy.data.is_dirty}
    if do == "dump":
        if step.get("scene") and bpy.data.scenes[step["scene"]] is not bpy.context.scene:
            current = bpy.context.scene
            bpy.context.window.scene = bpy.data.scenes[step["scene"]]
            try:
                return {"dump": dump()}
            finally:
                bpy.context.window.scene = current
        return {"dump": dump()}
    if do == "memory":
        return {"memory": memory()}
    if do == "fields":
        return {"fields": stored_fields()}
    if do == "spy_draw":
        return spy_draw()
    if do == "tamper_fields":
        return tamper_fields(step)
    if do == "copy_scene":
        return copy_scene(step)
    if do == "twin":
        return twin(step)
    if do == "remember_control":
        return remember_control(step)
    if do == "set_stored":
        return set_stored(step)
    if do == "append_scene":
        return append_scene(step)
    if do == "reregister":  # the add-on disabled and enabled again while the file stays open
        asrp_blender.unregister()
        asrp_blender.register()
        return {"reregistered": True}
    if do == "switch_scene":
        bpy.context.window.scene = bpy.data.scenes[step["name"]]
        return {"scene": bpy.context.scene.name}
    if do == "damage":
        if step.get("object_id"):  # the file the object's one Mesh Cache modifier plays
            [mod] = [m for m in marked(bpy.context.scene, step["object_id"]).modifiers if m.type == "MESH_CACHE"]
            step = {**step, "path": bpy.path.abspath(mod.filepath)}
        p = Path(step["path"])
        raw = bytearray(p.read_bytes())
        raw[-1] ^= 0xFF
        p.write_bytes(bytes(raw))
        return {"damaged": str(p)}
    if do == "panel":
        return panel()
    if do == "set":
        return set_control(step)
    if do == "apply":
        return apply(step)
    raise ValueError(f"unknown step {do!r}")


results = []
for index, step in enumerate(spec["steps"]):
    print(f"@@ASRP-STEP {index} BEGIN", flush=True)
    try:
        out = run(step)
    except Exception:  # noqa: BLE001  recorded, the test shows it
        out = {"exception": traceback.format_exc(limit=6)}
    print(f"@@ASRP-STEP {index} END", flush=True)
    out["do"] = step["do"]
    results.append(out)

Path(spec["result"]).write_text(json.dumps({"steps": results}, ensure_ascii=False), encoding="utf-8")
