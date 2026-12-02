"""The one way a results layer gets onto a scene mesh: every check of spec section 6, then one change that is undone whole.

`attach` is what the panel's layer buttons, a loaded result and every later host path call. It asks the core for the results
manifest (`asrp results inspect`), the two scene views (`asrp scene inspect`: the open revision and the one the result was
made on) and the exported cache with its receipt (`asrp results export-playback`), and it changes the scene only after all of
these agree with each other and with the mesh Blender holds:

1. what the selection says (the manifest: object, surface, layer, frames, seconds, shape, source array) against what the
   core handed back (receipt fields, its digest, and the bytes of the cache file read here: header, length, sha256);
2. the open store, the open revision and the result's revision: object, surface and reference fingerprint equal in the open
   binding, both views, the mesh marks and the receipt;
3. the mesh itself, read again from the unevaluated datablock: row attribute, every coordinate bit for bit as float32 (the
   sign of zero included), every face with its first corner and winding. A re-triangulated sample frame changes no row and
   no rest face, so it plays; a changed rest diagonal, row or coordinate does not.

Nothing is installed before that. The install (modifier, marks, bone display, timeline, panel selection) is undone whole when
a step fails, including the cache file changing between the check and the install. No numpy here: the add-on has only the
standard library and Blender's API.
"""

import hashlib
import json
import math
import os
import struct
from pathlib import Path

from . import asset, scene_view

LAYERS = ("physics", "final")
RECEIPT_FORMAT = "asrp-playback/2"
RECEIPT_NAME, CACHE_NAME = "playback.json", "playback.pc2"
PC2_HEAD = "<12siiffi"
PC2_MAGIC = b"POINTCACHE2\0"
MODIFIER_NAME = "ASRP result"  # the one name the add-on gives a point cache modifier (asset.set_cache uses it too)
MODIFIER_PROPS = ("cache_format", "filepath", "deform_mode", "time_mode", "play_mode", "frame_start", "frame_scale",
                  "forward_axis", "up_axis", "interpolation", "factor", "show_viewport", "show_render")
EXPORT_FOLDER = "_playback"  # under the runs folder, beside _store and _asset
HEX64 = frozenset("0123456789abcdef")
RECEIPT_KEYS = ("format", "results_sha256", "subject_kind", "subject_id", "store_id", "revision", "object_id", "surface_id",
                "layer", "producer", "order_scope", "reference_sha256", "vertices_mm", "faces", "coordinates", "fps",
                "absolute_frames", "seconds", "source_array_sha256", "shape", "cache")
SELECTION_PROPS = ("asrp_attached", "asrp_source_result", "asrp_source_open")
MARK_ATTACH = "asrp_attached"  # on the mesh: the selection this attach recorded (what `loading.verified_playing` re-checks the cache against)


class AttachRefused(ValueError):
    """The attach was refused before anything changed (or was undone whole); the message says why, in English."""


class SurfaceMismatch(AttachRefused):
    """A well-formed scene view that says the object is another surface (other id, rest shape or row count) than the one asked
    for. A view that is not shaped as this add-on reads it is a plain AttachRefused, never this."""


# --- the small exact tools ----------------------------------------------------------------------------------------------


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def canonical(value) -> bytes:
    """Spec section 1, encoding C."""
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode("utf-8")


def same(a, b) -> bool:
    """Equal as canonical JSON: 1 and 1.0 and true differ, as they do for the core."""
    try:
        return canonical(a) == canonical(b)
    except (ValueError, TypeError, RecursionError):
        return False


def is_hex64(value) -> bool:
    return isinstance(value, str) and len(value) == 64 and set(value) <= HEX64


def _no_repeat(pairs):
    out = {}
    for key, value in pairs:
        if key in out:
            raise ValueError(f"the key {key!r} is there twice")
        out[key] = value
    return out


def _no_constant(name):
    raise ValueError(f"{name} is not a JSON number")


def strict_loads(raw: bytes, what: str):
    try:
        return json.loads(raw.decode("utf-8"), object_pairs_hook=_no_repeat, parse_constant=_no_constant)
    except (UnicodeDecodeError, ValueError, RecursionError) as exc:
        raise AttachRefused(f"{what} is damaged and cannot be read ({exc})") from None


def finite(x) -> bool:
    return isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x)


def rows_of(vertices, what: str) -> list:
    """The vertex rows as lists of three finite numbers, else a refusal."""
    if not isinstance(vertices, list) or not vertices or any(
            not isinstance(v, list) or len(v) != 3 or not all(finite(x) for x in v) for v in vertices):
        raise AttachRefused(f"{what}: the vertices are not a list of rows of three finite numbers")
    return vertices


def faces_of(faces, n: int, what: str) -> list:
    if not isinstance(faces, list) or any(
            not isinstance(f, list) or len(f) < 3 or len(set(f)) != len(f)
            or any(type(i) is not int or not 0 <= i < n for i in f) for f in faces):
        raise AttachRefused(f"{what}: a face is not three or more different rows of the {n}")
    return faces


def reference_sha256(vertices: list, faces: list) -> str:
    """Spec section 4: the fingerprint of a rest surface; a negative zero counts as zero, nothing is sorted."""
    raw = bytearray(b"ASRP-REST-1\0" + struct.pack("<Q", len(vertices)))
    for v in vertices:
        raw += struct.pack("<3d", *(x if x else 0.0 for x in v))
    raw += struct.pack("<Q", len(faces))
    for f in faces:
        raw += struct.pack("<Q", len(f)) + b"".join(struct.pack("<Q", i) for i in f)
    return sha256(bytes(raw))


def f32_bytes(rows, what: str) -> bytes:
    """The little-endian float32 bytes of each component, struct.pack("<f") of the binary64 (what Blender holds after
    `from_pydata`); a value beyond the float32 range is refused, never turned into infinity."""
    flat = [x for row in rows for x in row]
    try:
        return struct.pack(f"<{len(flat)}f", *flat)
    except (OverflowError, struct.error):
        raise AttachRefused(f"{what}: a coordinate is beyond the float32 range") from None


# --- 1. what the selection says -----------------------------------------------------------------------------------------


def expectation(manifest, digest: str, object_id: str, surface_id: str, layer: str) -> dict:
    """The independent expectation of spec section 6 step 1, taken from the manifest the selection came from."""
    try:
        subject, scene, timeline = manifest["subject"], manifest["scene"], manifest["timeline"]
        surface = next((s for s in manifest["surfaces"] if s["object_id"] == object_id and s["surface_id"] == surface_id), None)
        streams = [s for s in manifest["streams"] if s["object_id"] == object_id and s["surface_id"] == surface_id]
        stream = next((s for s in streams if s["layer"] == layer), None)
        want = {"digest": digest, "subject_kind": subject["kind"], "subject_id": subject["id"], "store_id": scene["store_id"],
                "revision": scene["revision"], "object_id": object_id, "surface_id": surface_id, "layer": layer,
                "coordinates": manifest["coordinates"], "fps": timeline["fps"], "frames": timeline["absolute_frames"],
                "seconds": timeline["seconds"], "tracks": manifest["rigid_tracks"]}
        if surface is not None:
            want.update(reference_sha256=surface["reference_sha256"], order_scope=surface["order_scope"])
        if stream is not None and stream["available"]:
            want.update(producer=stream["producer"], shape=stream["shape"], array_sha256=stream["array"]["sha256"],
                        first_row=stream["first_row"])
        want["layers"] = [s["layer"] for s in streams if s["available"]]
        want["why"] = stream.get("reason") if stream is not None else None
        want["has_surface"], want["has_stream"] = surface is not None, stream is not None
    except (KeyError, TypeError, AttributeError, StopIteration) as exc:
        raise AttachRefused(f"The results manifest is not shaped as this add-on reads it ({type(exc).__name__}: {exc})") from None
    if not want["has_surface"]:
        raise AttachRefused(f"These results have no surface {surface_id} of {object_id}")
    if not want["has_stream"]:
        raise AttachRefused(f"These results have no {layer} layer for {object_id}")
    if "producer" not in want:
        raise AttachRefused(f"The {layer} layer of {object_id} is not available in these results"
                            + (f" ({want['why']})" if want["why"] else ""))
    frames, seconds, shape = want["frames"], want["seconds"], want["shape"]
    bundle = want["subject_kind"] == "legacy_bundle"  # a package names no scene revision (null): it plays on its own preview mesh
    if ((not bundle and not is_hex64(want["revision"])) or not isinstance(want["subject_id"], str) or not want["subject_id"]
            or not (want["store_id"] is None or isinstance(want["store_id"], str))):
        raise AttachRefused("These results do not say which scene revision they were made on, so they cannot be attached")
    if not same(want["coordinates"], scene_view.COORDINATES):
        raise AttachRefused("These results are not in millimetres, Z up, in source row order")
    if (not isinstance(frames, list) or not frames or any(type(f) is not int for f in frames)
            or any(f != frames[0] + i for i, f in enumerate(frames))):
        raise AttachRefused("The result's frames are not consecutive whole numbers: one cache cannot play them")
    if not isinstance(seconds, list) or len(seconds) != len(frames) or not all(finite(s) for s in seconds):
        raise AttachRefused("The result's seconds do not match its frames")
    if not finite(want["fps"]) or want["fps"] <= 0:
        raise AttachRefused("The result's frame rate is not a positive number")
    if (not isinstance(shape, list) or len(shape) != 3 or shape[0] != len(frames) or shape[2] != 3
            or type(shape[1]) is not int or shape[1] <= 0 or want["first_row"] != 0):
        raise AttachRefused("The result's stream does not hold one row per frame of the timeline")
    for key in ("reference_sha256", "array_sha256"):
        if not is_hex64(want[key]):
            raise AttachRefused("The results manifest carries a digest that is not a sha256")
    return want


def display_rate(fps: float) -> tuple[int, float]:
    """(fps, fps_base) that give exactly `fps` frames per second in Blender: a whole rate stays whole, another one is
    the next whole number over a base, never rounded down."""
    whole = round(fps)
    pair = (whole, 1.0) if whole >= 1 and abs(fps - whole) <= 1e-9 * fps else (math.ceil(fps), math.ceil(fps) / fps)
    if not 1 <= pair[0] <= 240 or not 0.1 <= pair[1] <= 120:
        raise AttachRefused(f"Blender cannot show {fps:g} frames per second")
    return pair


def check_receipt(raw: bytes, returned: dict, want: dict) -> dict:
    """The receipt the core wrote against the selection and against what the core said about it. Returns the receipt."""
    if (returned.get("manifest") != RECEIPT_NAME or returned.get("results_sha256") != want["digest"]
            or not is_hex64(returned.get("receipt_sha256"))):
        raise AttachRefused("The export answered for other results than the ones selected")
    receipt = strict_loads(raw, RECEIPT_NAME)
    if not isinstance(receipt, dict) or any(k not in receipt for k in RECEIPT_KEYS):
        raise AttachRefused("The receipt of the export is not an asrp-playback/2 receipt")
    try:
        digest = sha256(canonical(receipt))
    except (ValueError, TypeError, RecursionError):
        raise AttachRefused("The receipt of the export cannot be encoded") from None
    if digest != returned["receipt_sha256"]:
        raise AttachRefused("The receipt beside the cache is not the one the export reported (its digest differs)")
    if receipt["format"] != RECEIPT_FORMAT:
        raise AttachRefused(f"The receipt has the format {receipt['format']!r}, not {RECEIPT_FORMAT}")
    pairs = (("results_sha256", "digest"), ("subject_kind", "subject_kind"), ("subject_id", "subject_id"),
             ("store_id", "store_id"), ("revision", "revision"), ("object_id", "object_id"), ("surface_id", "surface_id"),
             ("layer", "layer"), ("producer", "producer"), ("order_scope", "order_scope"),
             ("reference_sha256", "reference_sha256"), ("coordinates", "coordinates"), ("fps", "fps"),
             ("absolute_frames", "frames"), ("seconds", "seconds"), ("source_array_sha256", "array_sha256"),
             ("shape", "shape"))
    for field, key in pairs:
        if not same(receipt[field], want[key]):
            raise AttachRefused(f"The receipt's {field} is not what was selected, so this is not the stream that was chosen")
    cache = receipt["cache"]
    if (not isinstance(cache, dict) or cache.get("path") != CACHE_NAME or cache.get("format") != "pc2/1"
            or type(cache.get("bytes")) is not int or not is_hex64(cache.get("sha256"))):
        raise AttachRefused("The receipt does not describe a playback.pc2 cache")
    vertices = rows_of(receipt["vertices_mm"], "The receipt's rest surface")
    faces = faces_of(receipt["faces"], len(vertices), "The receipt's rest surface")
    if want["shape"][1] != len(vertices):
        raise AttachRefused("The receipt's rest surface does not have the rows of the stream")
    if reference_sha256(vertices, faces) != want["reference_sha256"]:
        raise AttachRefused("The receipt's rest surface is not the surface its fingerprint names")
    return receipt


def read_cache(path: Path, receipt: dict, want: dict) -> bytes:
    """The bytes of the cache the modifier will read, read once and checked: length, sha256 and the header (version 1, the
    surface's rows, start 0 and rate 1 in cache-local frames, one sample per frame of the timeline)."""
    if os.path.islink(path):
        raise AttachRefused(f"{path} is a link; the cache must be the exported file itself")
    try:
        data = path.read_bytes()
    except OSError as exc:
        raise AttachRefused(f"The exported cache cannot be read ({exc.strerror or type(exc).__name__}): {path}") from None
    rows, frames = want["shape"][1], len(want["frames"])
    head = struct.calcsize(PC2_HEAD)
    if len(data) != head + 12 * rows * frames or len(data) != receipt["cache"]["bytes"]:
        raise AttachRefused(f"The cache has {len(data)} bytes, not the {head + 12 * rows * frames} of {frames} frames of {rows} rows")
    magic, version, points, start, rate, samples = struct.unpack(PC2_HEAD, data[:head])
    if magic != PC2_MAGIC or version != 1 or points != rows or samples != frames:
        raise AttachRefused("The cache header is not a PC2 of the selected rows and frames")
    if start != 0.0 or rate != 1.0:
        raise AttachRefused(f"The cache starts at {start:g} with rate {rate:g}; the receipt's frames need start 0 and rate 1")
    if sha256(data) != receipt["cache"]["sha256"]:
        raise AttachRefused("The cache is not the file its receipt records (its sha256 differs)")
    return data


# --- 2 and 3. the views and the mesh ------------------------------------------------------------------------------------


def view_surface(view: dict, object_id: str, surface_id: str, reference: str, rows: int, which: str) -> dict:
    try:
        found = [s for s in view["surfaces"] if s["object_id"] == object_id]
        surface = found[0] if len(found) == 1 else None
        ok = (surface is not None and surface["id"] == surface_id and surface["reference_sha256"] == reference
              and surface["vertex_count"] == rows)
    except (KeyError, TypeError):
        raise AttachRefused(f"The scene view of {which} is not shaped as this add-on reads it") from None
    if not ok:
        raise SurfaceMismatch(f"{object_id} is not the same surface in {which}: another surface, rest shape or row count")
    return surface


def check_mesh(obj, name: str, sources: list, face_sources: list) -> None:
    """The unevaluated mesh against every source: every coordinate bit for bit and every face (the row attribute was checked by
    `scene_view.verified_instance` on this very object). `sources` are (label, rows), `face_sources` (label, faces). A refusal
    names the first row or face."""
    mesh = obj.data
    n = len(mesh.vertices)
    co = [0.0] * (3 * n)
    mesh.vertices.foreach_get("co", co)
    have = struct.pack(f"<{3 * n}f", *co)
    for label, source in sources:
        if len(source) != n:
            raise AttachRefused(f"{name} has {n} points but {label} has {len(source)}. Press Open asset again.")
        want = f32_bytes(source, label)
        if have != want:
            row = next(i for i in range(n) if have[12 * i:12 * i + 12] != want[12 * i:12 * i + 12])
            raise AttachRefused(f"A point of {name} (row {row}) is not where {label} has it, bit for bit. Press Open asset again.")
    polygons = [tuple(p.vertices) for p in mesh.polygons]
    for label, faces in face_sources:
        wanted = [tuple(f) for f in faces]
        if polygons != wanted:
            where = next((i for i, (a, b) in enumerate(zip(polygons, wanted, strict=False)) if a != b), min(len(polygons), len(wanted)))
            raise AttachRefused(f"The faces of {name} are not those of {label} (face {where}: corner order, first corner or "
                                "winding, or another number of faces). Press Open asset again.")


def bound_bones(scene) -> list:
    """The ids of the bones of the open scene (the setup rows the scene keeps), whether or not the result moves them."""
    try:
        return [b["id"] for b in json.loads(scene.asrp_asset_setup or "{}")["bones"]]
    except (ValueError, KeyError, TypeError):
        return []


def checked_tracks(want: dict, scene, binding: dict, open_view: dict, result_view: dict, notes: list) -> list:
    """(object, rows) of each bone the result moves that this scene has: the instance verified like the tissue, its surface
    the same in both views, its mesh the open view's; a bone the scene does not have is left out with a note."""
    out = []
    frames = len(want["frames"])
    for track in want["tracks"] if isinstance(want["tracks"], list) else []:
        try:
            oid, sid, transforms = track["object_id"], track["surface_id"], track["transforms"]
            if (not isinstance(transforms, list) or len(transforms) != frames
                    or any(not isinstance(m, list) or len(m) != 16 or not all(finite(x) for x in m) for m in transforms)):
                raise AttachRefused(f"The motion of {oid} is not one 4x4 transform per frame")
        except (KeyError, TypeError) as exc:
            raise AttachRefused(f"A rigid track of the results is not shaped as this add-on reads it ({exc})") from None
        entry = (binding.get("objects") or {}).get(oid)
        if entry is None or entry["surface_id"] != sid or not scene_view.instances(scene, oid):
            notes.append(f"{oid}: not animated, not in scene")
            continue
        obj = scene_view.verified_instance(scene, oid, binding)
        surface = view_surface(open_view, oid, sid, entry["reference_sha256"], entry["vertex_count"], "the open revision")
        try:
            view_surface(result_view, oid, sid, entry["reference_sha256"], entry["vertex_count"], "the result's revision")
        except SurfaceMismatch:  # the result was made with another bone of this name: its transforms are not this bone's
            notes.append(f"{oid}: not animated, other surface")  # a malformed view is not caught here: it stays a refusal
            continue
        vertices, faces = scene_view.checked_surface(surface)
        check_mesh(obj, obj.name, [("the open scene", vertices)], [("the open scene", faces)])
        out.append((obj, transforms))
    return out


# --- the plan: every check, no change ----------------------------------------------------------------------------------


class Plan:
    """What `prepare` proved and `commit` installs."""

    def __init__(self, **fields):
        self.__dict__.update(fields)


def export_folder(runs: Path, digest: str, object_id: str, surface_id: str, layer: str) -> Path:
    """Where the export of this selection goes: the same folder every time, so that asking again reuses it (the core
    verifies a folder it finds) and a damaged one is never replaced silently."""
    key = sha256(canonical([object_id, surface_id, layer]))
    return runs / EXPORT_FOLDER / f"{digest[:16]}-{key[:16]}"


def names_folder(text: str, folder: Path | None) -> bool:
    """Whether the core's refusal names the export folder (or a file in it): only then is the folder what is wrong."""
    if folder is None:
        return False
    have = os.path.normcase(str(folder))
    return have in text or have in os.path.normcase(text)


def ask_core(what: str, *args: str, folder: Path | None = None) -> dict:
    try:
        return scene_view.run_core_json(*args)
    except scene_view.CoreError as exc:
        hint = (" Delete that export folder and attach again."
                if exc.code in ("digest_mismatch", "conflict") and names_folder(str(exc), folder) else "")
        raise AttachRefused(f"The {what} was refused by the core: {exc}.{hint}") from exc
    except ValueError as exc:
        raise AttachRefused(f"The {what} did not give a usable answer: {exc}") from exc


def view_of(store: str, revision: str, store_id: str, which: str) -> dict:
    """`asrp scene inspect` of one revision of the open store (the core verifies the store and the revision's closure)."""
    try:
        return scene_view.inspect(store, revision, store_id)
    except scene_view.CoreError as exc:
        raise AttachRefused(f"The scene view of the {which} could not be read: {exc}") from exc
    except ValueError as exc:
        raise AttachRefused(f"The scene view of the {which} is not usable: {exc}") from exc


def results_manifest(results: str) -> tuple[dict, str]:
    """(manifest, its digest) of the results the user chose, as `asrp results inspect` prints them."""
    manifest = ask_core("results manifest", "results", "inspect", results)
    if not isinstance(manifest, dict):
        raise AttachRefused("The results manifest is not a JSON object")
    try:
        return manifest, sha256(canonical(manifest))
    except (ValueError, TypeError, RecursionError):
        raise AttachRefused("The results manifest cannot be encoded") from None


def export_checked(results: str, digest: str, want: dict, folder: Path) -> tuple[dict, dict, Path]:
    """The export of the selected stream into `folder` and every check of step 1 on what came back: (what the core printed, the
    receipt, the cache file). Used by a scene attach and by a package preview alike."""
    returned = ask_core("export", "results", "export-playback", results, "--object", want["object_id"], "--surface",
                        want["surface_id"], "--layer", want["layer"], "--out", str(folder), "--expect-sha256", digest, folder=folder)
    try:
        raw = (folder / RECEIPT_NAME).read_bytes()
    except OSError as exc:
        raise AttachRefused(f"The receipt of the export cannot be read ({exc.strerror or type(exc).__name__})") from None
    receipt = check_receipt(raw, returned, want)
    cache_path = folder / CACHE_NAME
    read_cache(cache_path, receipt, want)
    return returned, receipt, cache_path


def prepare(scene, binding: dict, store: str, runs: Path, results: str, object_id: str, surface_id: str, layer: str,
            read: tuple | None = None) -> Plan:
    """Every check of spec section 6 for one stream and one scene object; raises AttachRefused with nothing changed. `read` is
    the (manifest, digest) the caller already has."""
    if layer not in LAYERS:
        raise AttachRefused(f"The layer must be physics or final, not {layer!r}")
    entry = (binding.get("objects") or {}).get(object_id)
    if entry is None or entry.get("surface_id") != surface_id:
        raise AttachRefused(f"{surface_id} is not a surface of {object_id} in the open scene. Press Open asset again.")
    obj = scene_view.verified_instance(scene, object_id, binding)  # the one instance of this Scene, by its marks
    manifest, digest = read or results_manifest(results)
    want = expectation(manifest, digest, object_id, surface_id, layer)
    if want["store_id"] is not None and want["store_id"] != binding["store_id"]:
        raise AttachRefused("These results were made in another scene store than the one that is open")
    if want["reference_sha256"] != entry["reference_sha256"] or want["shape"][1] != entry["vertex_count"]:
        raise AttachRefused(f"The result's {object_id} is another surface than the open scene's: another shape or number of rows")
    open_view = view_of(store, binding["revision"], binding["store_id"], "open revision")
    result_view = open_view if want["revision"] == binding["revision"] else view_of(
        store, want["revision"], binding["store_id"], "result's revision")
    rows = want["shape"][1]
    surface = view_surface(open_view, object_id, surface_id, want["reference_sha256"], rows, "the open revision")
    view_surface(result_view, object_id, surface_id, want["reference_sha256"], rows, "the result's revision")

    folder = export_folder(runs, digest, object_id, surface_id, layer)
    returned, receipt, cache_path = export_checked(results, digest, want, folder)

    vertices, faces = scene_view.checked_surface(surface)
    check_mesh(obj, obj.name, [("the open scene", vertices), ("the receipt", receipt["vertices_mm"])],
               [("the open scene", faces), ("the receipt", receipt["faces"])])
    notes: list = []
    bones = checked_tracks(want, scene, binding, open_view, result_view, notes)
    moved = [b for b, _t in bones]
    idle = [o for oid in bound_bones(scene) for o in scene_view.instances(scene, oid) if o not in moved]
    fps, base = display_rate(want["fps"])
    frames = want["frames"]
    return Plan(obj=obj, want=want, receipt=receipt, cache_path=cache_path, cache_sha256=receipt["cache"]["sha256"], bones=bones,
                notes=notes, fps=fps, fps_base=base, first=frames[0], last=frames[-1], results=results,
                idle=idle,
                selection={"results": results, "results_sha256": digest, "subject_kind": want["subject_kind"],
                           "subject_id": want["subject_id"], "revision": want["revision"], "object_id": object_id,
                           "surface_id": surface_id, "layer": layer, "layers": want["layers"],
                           "order_scope": want["order_scope"], "receipt_sha256": returned["receipt_sha256"],
                           "first": frames[0], "count": len(frames)},
                open_revision=binding["revision"])


# --- the one change, undone whole --------------------------------------------------------------------------------------


def motion_state(obj) -> dict:
    ad = obj.animation_data
    return {"had": ad is not None, "action": ad.action if ad is not None else None, "location": tuple(obj.location),
            "mode": obj.rotation_mode, "quaternion": tuple(obj.rotation_quaternion), "euler": tuple(obj.rotation_euler),
            "scale": tuple(obj.scale)}


def restore_motion(obj, state: dict) -> None:
    if obj.animation_data is not None:
        obj.animation_data_clear()
    if state["had"]:
        ad = obj.animation_data_create()
        if state["action"] is not None:
            ad.action = state["action"]
    obj.location, obj.rotation_mode = state["location"], state["mode"]
    obj.rotation_quaternion, obj.rotation_euler, obj.scale = state["quaternion"], state["euler"], state["scale"]


def cache_modifiers(obj) -> list:
    return [m for m in obj.modifiers if m.type == "MESH_CACHE" and m.name == MODIFIER_NAME]


def snapshot(scene, plan: Plan) -> dict:
    obj = plan.obj
    render = scene.render
    return {"modifiers": [(i, {p: getattr(m, p) for p in MODIFIER_PROPS}) for i, m in enumerate(obj.modifiers)
                          if m.type == "MESH_CACHE" and m.name == MODIFIER_NAME],
            "scope": obj.data.get(scene_view.MARK_SCOPE), "attach": obj.data.get(MARK_ATTACH),
            "frame": (scene.frame_current, scene.frame_start, scene.frame_end),
            "rate": (render.fps, render.fps_base), "props": {k: getattr(scene, k) for k in SELECTION_PROPS},
            "bones": [(bone, motion_state(bone)) for bone in [b for b, _rows in plan.bones] + plan.idle],
            "result": (scene.asrp_asset_run, scene.asrp_asset_layer)}


def restore(scene, plan: Plan, before: dict) -> None:
    obj = plan.obj
    for m in cache_modifiers(obj):
        obj.modifiers.remove(m)
    for index, props in before["modifiers"]:
        m = obj.modifiers.new(MODIFIER_NAME, "MESH_CACHE")
        for key, value in props.items():
            setattr(m, key, value)
        obj.modifiers.move(len(obj.modifiers) - 1, index)
    if before["scope"] is None:
        if scene_view.MARK_SCOPE in obj.data:
            del obj.data[scene_view.MARK_SCOPE]
    else:
        obj.data[scene_view.MARK_SCOPE] = before["scope"]
    if before["attach"] is None:
        if MARK_ATTACH in obj.data:
            del obj.data[MARK_ATTACH]
    else:
        obj.data[MARK_ATTACH] = before["attach"]
    for bone, state in before["bones"]:
        restore_motion(bone, state)
    scene.asrp_asset_run, scene.asrp_asset_layer = before["result"]
    scene.render.fps, scene.render.fps_base = before["rate"]
    _current, scene.frame_start, scene.frame_end = before["frame"]
    for key, value in before["props"].items():
        setattr(scene, key, value)
    asset.sync_landmarks(scene)
    scene.frame_set(before["frame"][0])
    asset.follow_lips(scene)


def modifier_settings(cache_path, first: int) -> dict:
    """Every setting `install_modifier` gives the cache modifier; `verified_modifier` reads the same table, so what is installed
    and what is checked cannot drift apart. The modifier starts at the first absolute frame; the file's own start is 0."""
    return {"cache_format": "PC2", "filepath": str(cache_path), "deform_mode": "OVERWRITE", "time_mode": "FRAME",
            "play_mode": "SCENE", "frame_start": float(first), "frame_scale": 1.0, "forward_axis": "POS_Y", "up_axis": "POS_Z",
            "show_viewport": True, "show_render": True}


def verified_modifier(obj, cache_path, first: int):
    """The one Mesh Cache modifier of `obj` when it is exactly what `install_modifier` makes: the only one of its type (any
    name), first in the stack, with every setting of `modifier_settings`; else None."""
    import bpy

    mods = [m for m in obj.modifiers if m.type == "MESH_CACHE"]
    if len(mods) != 1 or obj.modifiers[0] != mods[0]:  # not `is`: Blender hands out a new wrapper at every access
        return None
    for key, want in modifier_settings(cache_path, first).items():
        have = getattr(mods[0], key)
        if key == "filepath":
            have, want = (os.path.normcase(os.path.abspath(bpy.path.abspath(x))) for x in (have, want))
        if have != want:
            return None
    return mods[0]


def install_modifier(obj, plan: Plan) -> None:
    old = cache_modifiers(obj)
    for extra in old[1:]:
        obj.modifiers.remove(extra)
    mod = old[0] if old else obj.modifiers.new(MODIFIER_NAME, "MESH_CACHE")
    for key, value in modifier_settings(plan.cache_path, plan.first).items():
        setattr(mod, key, value)
    obj.modifiers.move(list(obj.modifiers).index(mod), 0)  # first: nothing upstream may change the order of the rows


def commit(context, plan: Plan) -> None:
    """Install what `prepare` proved; any failure puts the scene back as it was and is raised as a refusal."""
    scene = context.scene
    before = snapshot(scene, plan)
    try:
        install_modifier(plan.obj, plan)
        plan.obj.data[scene_view.MARK_SCOPE] = plan.receipt["order_scope"]
        plan.obj.data[MARK_ATTACH] = json.dumps(plan.selection)  # what this very attach checked: the follow and the heat map re-check against it
        read_cache(plan.cache_path, plan.receipt, plan.want)  # the file the modifier now reads, read again: it checks its sha256
        for bone, transforms in plan.bones:
            asset.key_bone(bone, transforms, plan.want["frames"])
        for bone in plan.idle:  # a bone this result does not move keeps nothing of the previous result
            asset.clear_motion(bone)
        scene.asrp_asset_run = scene.asrp_asset_layer = ""  # the old Load path's result is not on this mesh any more
        scene.render.fps, scene.render.fps_base = plan.fps, plan.fps_base
        scene.frame_start, scene.frame_end = plan.first, plan.last
        scene.asrp_attached = json.dumps(plan.selection)
        scene.asrp_source_result, scene.asrp_source_open = plan.selection["revision"], plan.open_revision
        asset.sync_landmarks(scene)
        scene.frame_set(min(max(before["frame"][0], plan.first), plan.last))
        asset.follow_lips(scene)
    except Exception as exc:
        try:
            restore(scene, plan, before)
        except Exception as undo_exc:  # noqa: BLE001  say so: the scene could not be put back whole
            raise AttachRefused(f"The attach failed ({exc}) and could not be undone ({undo_exc}). Press Open asset again.") from exc
        if isinstance(exc, AttachRefused):
            raise
        raise AttachRefused(f"The attach failed and was undone ({type(exc).__name__}: {exc})") from exc


_NOTES: dict = {}  # scene.session_uid -> the notes of the last attach there (one short line each), replaced by the next attach


def last_notes(scene) -> list:
    """What the last attach left out and why (a bone that is not animated), one line each, for the Results panel."""
    return list(_NOTES.get(scene.session_uid, ()))


def attach(context, results: str, object_id: str, surface_id: str, layer: str, read: tuple | None = None,
           preview: dict | None = None) -> Plan:
    """`_attach`, then the notes of that attach kept where the Results panel draws them, whichever entry called."""
    plan = _attach(context, results, object_id, surface_id, layer, read, preview)
    _NOTES[context.scene.session_uid] = list(plan.notes)
    return plan


def _attach(context, results: str, object_id: str, surface_id: str, layer: str, read: tuple | None = None,
            preview: dict | None = None) -> Plan:
    """Check, then install one layer of `results` on the one instance of `object_id` in this Blender Scene. The results of an old
    stand-alone package take the same checks but never a mesh of the scene: they play on the package's own preview mesh
    (`bundle_preview.py`), which is only made when `preview` (what the caller knows of the package: {"name", "key", "materials",
    "face_materials"}) is given; without it an existing preview of that very package is used again, or the attach is refused.
    `read` is the (manifest, digest) the caller already has."""
    scene = context.scene
    manifest, digest = read or results_manifest(results)
    if isinstance(manifest.get("subject"), dict) and manifest["subject"].get("kind") == "legacy_bundle":
        from . import bundle_preview

        return bundle_preview.attach(context, results, (manifest, digest), object_id, surface_id, layer, preview)
    binding = asset.open_binding(scene)
    store = asset.open_store(scene)
    plan = prepare(scene, binding, store, Path(os.path.abspath(asset.runs_folder())), results, object_id, surface_id, layer,
                   read=(manifest, digest))
    commit(context, plan)
    from . import compare

    try:
        compare.sync(context)  # Ziva's lips and the difference colours follow the layer that is on the mesh now
    except (ValueError, OSError, RuntimeError):
        pass  # the attach is done and stays; a comparison that cannot be shown says so on its own panel
    return plan
