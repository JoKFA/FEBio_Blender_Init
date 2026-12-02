"""Run INSIDE Blender, headless (tests/test_c02_blend_save.py starts it): T-44 ticket 012 on the add-on itself, through
Blender's own save entry points.

    blender --background --factory-startup --python-exit-code 1 --python tests/blender_c02_blend_save.py -- <steps.json>

steps.json: {"result": <path>, "steps": [...]}. The steps run in order in one Blender session; each records what it
observed and the next step goes on whatever happened (an exception is recorded, never hidden). The add-on is the
repo's, registered before anything else (its handlers are on bpy.app.handlers as they would be in a user's Blender).
Steps:

    {"do": "open", "store", "revision", "store_id"}     bpy.ops.asrp.open_scene(store=, revision=, store_id=) (ticket 009)
    {"do": "attach", "results", "object_id", "surface_id", "layer"}
                                                        bpy.ops.asrp.attach_result(...)                      (ticket 010)
    {"do": "new_scene", "name"} / {"do": "switch_scene", "name"}   make / show another Blender Scene in the window
    {"do": "frame", "frame"}                            scene.frame_set(frame)
    {"do": "save", "how", "filepath"?}                  Blender's own save, nothing else:
                                                          how "as"     bpy.ops.wm.save_as_mainfile(filepath=)
                                                          how "save"   bpy.ops.wm.save_mainfile()
                                                          how "copy"   bpy.ops.wm.save_as_mainfile(filepath=, copy=True)
                                                          how "invoke" bpy.ops.wm.save_as_mainfile('INVOKE_DEFAULT'): the
                                                                       file browser cannot open headless, so the
                                                                       operator ends before any save handler runs (as
                                                                       a cancelled picker does)
                                                        records FINISHED or the error, and the memory state afterwards
    {"do": "memory"}                                    the memory state (below)
    {"do": "sha", "path"}                               whether the file exists, and the sha256 of its bytes
    {"do": "open_file", "filepath"}                     bpy.ops.wm.open_mainfile(filepath=, load_ui=False): the add-on's
                                                        load handlers run, as on File > Open
    {"do": "dump"}                                      every object of the current scene, with the evaluated mesh
    {"do": "copy_scene"}                                bpy.ops.scene.new(type="FULL_COPY"): Blender's own Scene copy
    {"do": "ziva_folder", "folder"}                     asrp_blender.set_ziva_preference(folder) (Compare with Ziva, once)
    {"do": "compare"}                                   bpy.ops.asrp.compare(), then its timer until the comparison ended
    {"do": "prop", "name", "value"}                     setattr(scene, name, value): a panel check box (its update runs)
    {"do": "load_run_folder", "directory"}              bpy.ops.asrp.load_run_folder(directory=) (Advanced)
    {"do": "scene_state", "name"}                       the objects of the Blender Scene `name` (current or not), without
                                                        switching to it: visibility and every Mesh Cache modifier
    {"do": "file_panel"}                                per Blender Scene: is the File reference panel drawn, its text
    A save step may carry "inject": "uuid4" or "relpath": for that one save the standard-library function raises
    (uuid.uuid4 / os.path.relpath), so that the add-on's save_pre fails; "injected_calls" says how often it was called.

The memory state, read from Blender's own data: bpy.data.filepath; per Blender Scene every custom property and every
bpy.props-defined property whose name starts with "asrp" (Blender 5 keeps the two apart); per mesh its asrp_* marks; per
Mesh Cache modifier its object, show_viewport, show_render, the file it points at (resolved against the open .blend,
real path, case-folded) and the receipt playback.json beside that file.

The test barrier (ASRP_TEST_BARRIER, ASRP_TEST_BARRIER_PIPE) is set by the test in this process's environment; this
script does nothing about it: the add-on reacts to it during the save step.
"""

import hashlib
import json
import os
import sys
import time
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


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def plain(value):
    """An ID property value (or a registered property's stored value) as JSON; an ID datablock as its repr."""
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


def real(path: str) -> str:
    if not path:
        return ""
    return os.path.normcase(os.path.realpath(bpy.path.abspath(path)))


def receipt_of(path: str):
    if not path:
        return None
    pb = Path(bpy.path.abspath(path)).parent / "playback.json"
    if not pb.is_file():
        return None
    try:
        return json.loads(pb.read_bytes().decode("utf-8"))
    except ValueError:
        return "<not json>"


def cache_modifiers() -> list:
    out = []
    for obj in sorted(bpy.data.objects, key=lambda o: o.name):
        for m in obj.modifiers:
            if m.type == "MESH_CACHE":
                file = real(m.filepath)
                data = Path(file).read_bytes() if file and Path(file).is_file() else None
                out.append({"object": obj.name, "object_id": obj.data.get("asrp_object_id") if obj.type == "MESH" else None,
                            "name": m.name, "show_viewport": m.show_viewport, "show_render": m.show_render,
                            "file": file, "file_sha256": sha(data) if data is not None else None,
                            "receipt": receipt_of(m.filepath)})
    return out


def rna_value(value):
    if isinstance(value, bpy.types.bpy_prop_collection):
        return [{p.identifier: rna_value(getattr(item, p.identifier)) for p in item.bl_rna.properties
                 if p.identifier != "rna_type"} for item in value]
    return plain(value)


def scene_props(s) -> dict:
    """Custom properties named asrp*, and the add-on's bpy.props-defined properties named asrp* (Blender 5 stores
    those apart from custom properties, so scene.keys() does not list them)."""
    out = {k: plain(s[k]) for k in s.keys() if k.startswith("asrp")}
    for p in s.bl_rna.properties:
        if p.identifier.startswith("asrp") and p.identifier not in out:
            out[p.identifier] = rna_value(getattr(s, p.identifier))
    return out


def memory() -> dict:
    return {"filepath": bpy.data.filepath,
            "scenes": [{"name": s.name, "props": scene_props(s)}
                       for s in sorted(bpy.data.scenes, key=lambda s: s.name)],
            "meshes": {m.name: marks(m) for m in sorted(bpy.data.meshes, key=lambda m: m.name)
                       if any(k.startswith("asrp_") for k in m.keys())},
            "modifiers": cache_modifiers()}


def press(call) -> dict:
    try:
        state = call()
        return {"finished": "FINISHED" in state, "state": sorted(state), "error": ""}
    except Exception as exc:  # noqa: BLE001  recorded, the test shows it
        return {"finished": False, "state": [], "error": f"{type(exc).__name__}: {exc}"}


def f32_hex(values) -> str:
    import struct
    return struct.pack(f"<{len(values)}f", *values).hex()


def dump() -> dict:
    scene = bpy.context.scene
    bpy.context.view_layer.update()
    dg = bpy.context.evaluated_depsgraph_get()
    objects = []
    for obj in scene.objects:
        item = {"name": obj.name, "type": obj.type}
        if obj.type == "MESH":
            me = obj.data
            item["marks"] = marks(me)
            ev = obj.evaluated_get(dg)
            em = ev.to_mesh()
            try:
                co = [0.0] * (3 * len(em.vertices))
                em.vertices.foreach_get("co", co)
                item["eval_local_f32_hex"] = f32_hex(co)
            finally:
                ev.to_mesh_clear()
            item["modifiers"] = [{"type": m.type, "show_viewport": m.show_viewport, "show_render": m.show_render,
                                  "file": real(m.filepath) if m.type == "MESH_CACHE" else None} for m in obj.modifiers]
        objects.append(item)
    return {"scene": scene.name, "frame": scene.frame_current, "objects": objects}


def scene_state(name: str) -> dict:
    scene = bpy.data.scenes[name]
    objects = []
    for obj in sorted(scene.objects, key=lambda o: o.name):
        caches = []
        for m in obj.modifiers:
            if m.type == "MESH_CACHE":
                file = real(m.filepath)
                caches.append({"show_viewport": m.show_viewport, "show_render": m.show_render, "file": file,
                               "bytes": Path(file).stat().st_size if file and Path(file).is_file() else None})
        objects.append({"name": obj.name, "type": obj.type, "hide_viewport": obj.hide_viewport,
                        "hide_render": obj.hide_render, "marks": marks(obj.data) if obj.type == "MESH" else {},
                        "caches": caches})
    return {"scene": name, "current": bpy.context.scene.name, "objects": objects}


def compare_and_wait():
    state = bpy.ops.asrp.compare()
    if "FINISHED" not in state:
        return state
    deadline = time.monotonic() + 900
    while time.monotonic() < deadline:
        if asrp_blender.compare_tick() is None:
            return state
        time.sleep(0.2)
    raise RuntimeError("the comparison did not end within 900 s")


INJECT = {"uuid4": (uuid, "uuid4"), "relpath": (os.path, "relpath")}


def inject_failure(kind: str):
    """For the length of one save: the standard-library function `kind` raises (a new document id is drawn with
    uuid.uuid4 for another target; every hint is made with os.path.relpath), so that the add-on's save_pre fails.
    Returns (undo, calls)."""
    module, name = INJECT[kind]
    original, calls = getattr(module, name), [0]

    def fail(*_args, **_kw):
        calls[0] += 1
        raise RuntimeError(f"test injection: {name} fails")

    setattr(module, name, fail)
    return (lambda: setattr(module, name, original)), calls


def save(step: dict) -> dict:
    undo, calls = inject_failure(step["inject"]) if step.get("inject") else ((lambda: None), [0])
    try:
        out = save_now(step)
    finally:
        undo()
    out["injected_calls"] = calls[0]
    out["memory"] = memory()
    return out


def file_panel() -> dict:
    """Per Blender Scene: whether the File reference panel is drawn there, and the text it draws (the add-on's `wrapped`
    is recorded for the call)."""
    panel = bpy.types.ASRP_PT_file_reference
    out = {}
    for scene in sorted(bpy.data.scenes, key=lambda s: s.name):
        texts = []
        original = asrp_blender.wrapped
        asrp_blender.wrapped = lambda _ctx, _layout, text, *_a, _texts=texts, **_kw: _texts.append(text)
        try:
            with bpy.context.temp_override(scene=scene):
                shown = bool(panel.poll(bpy.context))
                if shown:
                    panel.draw(types.SimpleNamespace(layout=None), bpy.context)
        finally:
            asrp_blender.wrapped = original
        out[scene.name] = {"shown": shown, "texts": texts}
    return out


def save_now(step: dict) -> dict:
    how = step["how"]
    if how == "as":
        out = press(lambda: bpy.ops.wm.save_as_mainfile(filepath=step["filepath"]))
    elif how == "save":
        out = press(lambda: bpy.ops.wm.save_mainfile())
    elif how == "copy":
        out = press(lambda: bpy.ops.wm.save_as_mainfile(filepath=step["filepath"], copy=True))
    elif how == "invoke":
        out = press(lambda: bpy.ops.wm.save_as_mainfile("INVOKE_DEFAULT"))
    else:
        raise ValueError(f"unknown save {how!r}")
    return out


def run(step: dict) -> dict:
    do = step["do"]
    if do == "open":
        return press(lambda: bpy.ops.asrp.open_scene(store=step["store"], revision=step["revision"],
                                                     store_id=step["store_id"]))
    if do == "attach":
        return press(lambda: bpy.ops.asrp.attach_result(results=step["results"], object_id=step["object_id"],
                                                        surface_id=step["surface_id"], layer=step["layer"]))
    if do == "new_scene":
        bpy.context.window.scene = bpy.data.scenes.new(step["name"])
        return {"scene": bpy.context.scene.name}
    if do == "switch_scene":
        bpy.context.window.scene = bpy.data.scenes[step["name"]]
        return {"scene": bpy.context.scene.name}
    if do == "frame":
        bpy.context.scene.frame_set(int(step["frame"]))
        return {"frame": bpy.context.scene.frame_current}
    if do == "save":
        return save(step)
    if do == "memory":
        return {"memory": memory()}
    if do == "sha":
        p = Path(step["path"])
        return {"exists": p.is_file(), "sha256": sha(p.read_bytes()) if p.is_file() else None}
    if do == "open_file":
        out = press(lambda: bpy.ops.wm.open_mainfile(filepath=step["filepath"], load_ui=False))
        out["memory"] = memory()
        return out
    if do == "dump":
        return {"dump": dump()}
    if do == "copy_scene":
        out = press(lambda: bpy.ops.scene.new(type="FULL_COPY"))
        out["scene"] = bpy.context.scene.name
        return out
    if do == "ziva_folder":
        asrp_blender.set_ziva_preference(step["folder"])
        return {"folder": asrp_blender.ziva_folder()}
    if do == "compare":
        return press(compare_and_wait)
    if do == "prop":
        setattr(bpy.context.scene, step["name"], step["value"])
        return {"value": plain(getattr(bpy.context.scene, step["name"]))}
    if do == "load_run_folder":
        return press(lambda: bpy.ops.asrp.load_run_folder(directory=step["directory"]))
    if do == "scene_state":
        return {"state": scene_state(step["name"])}
    if do == "file_panel":
        return {"panel": file_panel()}
    raise ValueError(f"unknown step {do!r}")


results = []
for step in spec["steps"]:
    try:
        out = run(step)
    except Exception:  # noqa: BLE001  recorded, the test shows it
        out = {"exception": traceback.format_exc(limit=6)}
    out["do"] = step["do"]
    results.append(out)

Path(spec["result"]).write_text(json.dumps({"steps": results}, ensure_ascii=False), encoding="utf-8")
