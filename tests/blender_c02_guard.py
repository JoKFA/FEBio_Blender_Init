"""Run INSIDE Blender, headless (tests/test_c02_compare_preview.py and tests/test_c02_addon_boundary.py start it):
T-44 ticket 011 on the add-on itself, through its own operators and callbacks.

    blender --background --factory-startup --python-exit-code 1 --python tests/blender_c02_guard.py -- <steps.json>

steps.json: {"result": <path>, "steps": [...]}. The steps run in order in one Blender session; each records what it
observed and the next step goes on whatever happened (an exception is recorded, never hidden). Every observation is read
back from Blender's own data (meshes, objects, modifiers, colour attributes, the depsgraph's evaluated geometry) and from
the files a modifier points at, never from what the add-on says about itself. Steps:

    {"do": "open", "store", "revision", "store_id"}    bpy.ops.asrp.open_scene(store=, revision=, store_id=)  (ticket 009)
    {"do": "attach", "results", "object_id", "surface_id", "layer", "fault"?}
                                                       bpy.ops.asrp.attach_result(...)                       (ticket 010)
    {"do": "load_run_folder", "directory"}             bpy.ops.asrp.load_run_folder(directory=)   Advanced: Load run folder
    {"do": "load_playback", "directory", "version"?}   bpy.ops.asrp.load_playback(directory=, version=)  Advanced: Load result
    {"do": "set_layer", "layer", "fault"?}             bpy.ops.asrp.set_layer(layer=)       the Results panel's layer buttons
    {"do": "highlight", "target"}                      bpy.ops.asrp.highlight(kind="attachment", target=<attachment id>)
    {"do": "follow"}                                   asrp_blender.asset.follow_lips(scene) (named in spec section 7)
    {"do": "ziva_folder", "folder"}                    the Ziva reference folder for this session (the preference the
                                                       "Ziva reference folder" button sets; the button itself would also
                                                       save Blender's user preferences, which a test must not do)
    {"do": "compare"}                                  bpy.ops.asrp.compare(), then the add-on's compare timer callback
                                                       (asrp_blender.compare_tick) until it stops, as Blender's timer would
    {"do": "prop", "name", "value"}                    set a scene property (its update callback runs), e.g. the compare
                                                       panel's "Show Ziva's lips" / "Show difference as colours"
    {"do": "frame", "frame"}                           scene.frame_set(frame) (frame_change handlers run)
    {"do": "dump", "scene"?}                           the state of every object of the current (or named) scene
    {"do": "panel"}                                    draw every ASRP panel with a recording layout
    {"do": "bystander", "name"}                        an unrelated 3-vertex mesh object in the scene
    {"do": "swap_names", "a", "b"}                     swap the Blender names of the objects marked a and b
    {"do": "tamper", "object_id", "bundle"?, "how", ...}  change the target mesh in one way (see tamper())
    {"do": "decoy_cache", "object_id", "pc2"}          point the object's Mesh Cache modifier at another PC2 file of the
                                                       same size (a cache nobody checked), settings unchanged
    {"do": "swap_reference_final"}                     in the reference (Ziva) package the scene plays from, overwrite
                                                       playback_final.pc2 with the bytes of playback.pc2 (same size)
    {"do": "copy_file", "src", "dst"}                  overwrite dst with the bytes of src
    {"do": "frame", "frame", "trap": true}             as "frame", with every frame_change_post handler wrapped for the
                                                       step so that an exception it raises is recorded ("handler_errors";
                                                       Blender itself only prints it) and raised on as before
    {"do": "mod_add", "object_id", "type", "name", "index"?, "pc2"?}
                                                       a hand-made modifier on the object (a Mesh Cache on `pc2`), at the
                                                       end of the stack or at `index`
    {"do": "mod_set", "object_id", "prop", "value"}    one setting of the object's one Mesh Cache modifier
    {"do": "mod_remove", "object_id", "name"}          remove the modifier of that name
    {"do": "truncate", "folder", "pattern"}            cut every file of folder matching pattern to half its bytes
    {"do": "save", "path"} / {"do": "load", "path"}    bpy.ops.wm.save_as_mainfile / bpy.ops.wm.open_mainfile (the
                                                       add-on's load_post handler runs)

The operators, the frame and prop steps record every file the add-on's Python opens while they run (builtins.open,
io.open, os.open; Path.read_text/read_bytes go through io.open) and every command line it starts (subprocess.Popen).

Faults (spec section 6 step 1: the host checks what the core returns), as in tests/blender_c02_attach.py: while a step
with a fault runs, every `results export-playback ... --out D` the add-on starts runs for real; when it has exited 0, D
is damaged as named:
    other_layer   D and stdout replaced by a real export of the other layer (a whole, self-consistent export)
One fault acts on another command: while the step runs, every `scene inspect <fault_revision> ...` that exits 0 has its
printed view changed:
    view_no_reference   the surface entry of `fault_object` loses its reference_sha256 (a malformed view)
"""

import builtins
import io
import json
import os
import subprocess
import sys
import tempfile
import time
import traceback
import types
import uuid
from pathlib import Path

import bpy
from mathutils import Vector

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "blender_addon"))
import asrp_blender  # noqa: E402

spec = json.loads(Path(sys.argv[sys.argv.index("--") + 1]).read_text(encoding="utf-8"))
asrp_blender.register()


def sha(data: bytes) -> str:
    import hashlib
    return hashlib.sha256(data).hexdigest()


# --- watching what the add-on reads and starts, and damaging what the core hands back ----------------------------

_REAL = {"open": builtins.open, "io_open": io.open, "os_open": os.open, "popen": subprocess.Popen}
READS: list = []
SPAWNED: list = []
FAULT = {"kind": None, "hits": 0, "damaged": [], "revision": None, "object": None}


def _name(path) -> str:
    try:
        return os.fsdecode(os.fspath(path))
    except TypeError:
        return repr(path)


def _watched_open(file, *a, **k):
    READS.append(_name(file))
    return _REAL["open"](file, *a, **k)


def _watched_io_open(file, *a, **k):
    READS.append(_name(file))
    return _REAL["io_open"](file, *a, **k)


def _watched_os_open(path, *a, **k):
    READS.append(_name(path))
    return _REAL["os_open"](path, *a, **k)


def _arg_after(args: list, flag: str):
    return args[args.index(flag) + 1] if flag in args and args.index(flag) + 1 < len(args) else None


def _damage(args: list, stdout):
    kind = FAULT["kind"]
    out = Path(_arg_after(args, "--out"))
    FAULT["hits"] += 1
    FAULT["damaged"].append(out)
    if kind == "other_layer":
        layer = _arg_after(args, "--layer")
        other = "final" if layer == "physics" else "physics"
        tmp = Path(tempfile.mkdtemp(prefix="c02_fault_")) / "D"
        args2 = list(args)
        args2[args2.index("--layer") + 1] = other
        args2[args2.index("--out") + 1] = str(tmp)
        p = _REAL["popen"](args2, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        so, se = p.communicate(timeout=600)
        if p.returncode != 0:
            raise RuntimeError(f"test fault set-up: the export of the other layer failed: {se!r}")
        (out / "playback.json").write_bytes((tmp / "playback.json").read_bytes())
        (out / "playback.pc2").write_bytes((tmp / "playback.pc2").read_bytes())
        if stdout is None:
            return stdout
        text = so.decode("utf-8")
        return text.encode("utf-8") if isinstance(stdout, bytes) else text
    raise ValueError(f"unknown fault {kind!r}")


class _WatchedPopen(_REAL["popen"]):
    def __init__(self, args, *a, **k):
        self._asrp_args = [args] if isinstance(args, str) else [_name(x) for x in args]
        SPAWNED.append(list(self._asrp_args))
        self._asrp_done = False
        super().__init__(args, *a, **k)

    def _asrp_after(self, stdout):
        a = self._asrp_args
        if FAULT["kind"] == "view_no_reference":
            if self._asrp_done or self.returncode != 0 or stdout is None or not (
                    "scene" in a and "inspect" in a and FAULT["revision"] in a):
                return stdout
            self._asrp_done = True
            text = stdout.decode("utf-8") if isinstance(stdout, bytes) else stdout
            view = json.loads(text)
            hit = [s for s in view["surfaces"] if s.get("object_id") == FAULT["object"]]
            for s in hit:
                del s["reference_sha256"]
            FAULT["hits"] += len(hit)
            text = json.dumps(view)
            return text.encode("utf-8") if isinstance(stdout, bytes) else text
        if self._asrp_done or FAULT["kind"] is None or not ("export-playback" in a and "--out" in a) or self.returncode != 0:
            return stdout
        self._asrp_done = True
        return _damage(a, stdout)

    def communicate(self, *a, **k):
        self._asrp_in_communicate = True
        try:
            out, err = super().communicate(*a, **k)
        finally:
            self._asrp_in_communicate = False
        return self._asrp_after(out), err

    def wait(self, *a, **k):
        code = super().wait(*a, **k)
        if not getattr(self, "_asrp_in_communicate", False):
            self._asrp_after(None)
        return code


def watch(on: bool) -> None:
    builtins.open = _watched_open if on else _REAL["open"]
    io.open = _watched_io_open if on else _REAL["io_open"]
    os.open = _watched_os_open if on else _REAL["os_open"]
    subprocess.Popen = _WatchedPopen if on else _REAL["popen"]


def watched(call, fault=None, operator=True, step=None) -> dict:
    """Run `call` with the watch on. For an operator: FINISHED or the error it reported (bpy raises for a reported
    error). A fault-damaged export folder is renamed away afterwards, so a later request finds its folder free."""
    READS.clear()
    SPAWNED.clear()
    FAULT["kind"], FAULT["hits"], FAULT["damaged"] = fault, 0, []
    FAULT["revision"], FAULT["object"] = (step or {}).get("fault_revision"), (step or {}).get("fault_object")
    watch(True)
    out = {}
    try:
        state = call()
        if operator:
            out = {"finished": "FINISHED" in state, "state": sorted(state), "error": ""}
    except Exception as exc:  # noqa: BLE001  recorded, the test shows it
        if not operator:
            raise
        out = {"finished": False, "state": [], "error": f"{type(exc).__name__}: {exc}"}
    finally:
        watch(False)
        FAULT["kind"] = None
        for path in FAULT["damaged"]:
            if path.exists():
                path.rename(path.with_name(f"{path.name}.damaged-{uuid.uuid4().hex[:8]}"))
    out["reads"], out["spawned"], out["fault_hits"] = list(READS), [list(x) for x in SPAWNED], FAULT["hits"]
    return out


# --- reading Blender's own data ----------------------------------------------------------------------------------


def plain(value):
    if hasattr(value, "to_dict"):
        return value.to_dict()
    if hasattr(value, "to_list"):
        return value.to_list()
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    return repr(value)


def marks(idblock) -> dict:
    return {k: plain(idblock[k]) for k in idblock.keys() if k.startswith("asrp_")}


def f32_hex(values) -> str:
    import struct
    return struct.pack(f"<{len(values)}f", *values).hex()


def file_state(path: str) -> dict:
    p = Path(bpy.path.abspath(path)) if path else None
    if p is None or not p.is_file():
        return {"path": str(p) if p else "", "exists": False}
    data = p.read_bytes()
    out = {"path": str(p), "exists": True, "sha256": sha(data), "bytes": len(data),
           "hex": data.hex() if len(data) <= 4096 else None, "receipt": None, "reference_package": False}
    receipt = p.parent / "playback.json"
    if receipt.is_file():
        try:
            out["receipt"] = json.loads(receipt.read_bytes().decode("utf-8"))
        except ValueError:
            out["receipt"] = "<not json>"
        if isinstance(out["receipt"], dict) and "topology" in out["receipt"]:
            out["reference_package"] = True  # a reference (Ziva) package: playback.json carries a topology note
            out["receipt"] = None
    return out


MOD_PROPS = ("cache_format", "deform_mode", "time_mode", "play_mode", "frame_start", "frame_scale", "forward_axis",
             "up_axis", "show_viewport", "show_render")


def modifiers(obj) -> list:
    out = []
    for m in obj.modifiers:
        item = {"name": m.name, "type": m.type}
        if m.type == "MESH_CACHE":
            item.update({k: plain(getattr(m, k)) for k in MOD_PROPS if hasattr(m, k)})
            item["filepath"] = m.filepath
            item["file"] = file_state(m.filepath)
        out.append(item)
    return out


def animation(obj) -> list:
    ad = obj.animation_data
    if ad is None or ad.action is None:
        return []
    out = []
    fcurves = getattr(ad.action, "fcurves", None)
    if fcurves is None:
        fcurves = []
        for layer in getattr(ad.action, "layers", []):
            for strip in layer.strips:
                for bag in getattr(strip, "channelbags", []):
                    fcurves.extend(bag.fcurves)
    for fc in fcurves:
        out.append([fc.data_path, fc.array_index, [list(k.co) for k in fc.keyframe_points]])
    return sorted(out, key=lambda x: (x[0], x[1]))


def depsgraph():
    bpy.context.view_layer.update()
    return bpy.context.evaluated_depsgraph_get()


def point_cloud(obj, dg):
    ev = obj.evaluated_get(dg)
    try:
        geometry = ev.evaluated_geometry()
    except Exception:  # noqa: BLE001
        return None
    pc = geometry.pointcloud
    if pc is None or len(pc.points) == 0:
        return None
    mw = obj.matrix_world
    return [list(mw @ Vector(p.co)) for p in pc.points]


def colours(me) -> list:
    out = []
    for a in me.color_attributes:
        n = len(a.data)
        values = [0.0] * (4 * n)
        a.data.foreach_get("color", values)
        out.append({"name": a.name, "domain": a.domain, "data_type": a.data_type,
                    "values": [values[4 * i:4 * i + 4] for i in range(n)]})
    return out


def mesh_state(obj, dg) -> dict:
    me = obj.data
    n = len(me.vertices)
    co = [0.0] * (3 * n)
    me.vertices.foreach_get("co", co)
    out = {"mesh_name": me.name, "marks": marks(me),
           "attributes": [{"name": a.name, "domain": a.domain, "data_type": a.data_type} for a in me.attributes],
           "vertex_count": n, "co_f32_hex": f32_hex(co), "polygons": [list(p.vertices) for p in me.polygons],
           "rows": None, "colours": colours(me)}
    attr = me.attributes.get("asrp_source_row")
    if attr is not None and attr.domain == "POINT" and attr.data_type == "INT":
        rows = [0] * n
        attr.data.foreach_get("value", rows)
        out["rows"] = rows
    ev = obj.evaluated_get(dg)
    em = ev.to_mesh()
    try:
        eco = [0.0] * (3 * len(em.vertices))
        em.vertices.foreach_get("co", eco)
        out["eval_local_f32_hex"] = f32_hex(eco)
        out["eval_polygons"] = [list(p.vertices) for p in em.polygons]
    finally:
        ev.to_mesh_clear()
    return out


def visible(obj) -> bool:
    try:
        hidden = obj.hide_get()
    except RuntimeError:
        hidden = True
    return not (obj.hide_viewport or hidden)


def dump(scene_name=None) -> dict:
    current = bpy.context.scene
    if scene_name and bpy.data.scenes[scene_name] is not current:
        bpy.context.window.scene = bpy.data.scenes[scene_name]
        try:
            return dump()
        finally:
            bpy.context.window.scene = current
    scene = current
    dg = depsgraph()
    objects = []
    for obj in scene.objects:
        item = {"name": obj.name, "type": obj.type, "scenes": sorted(s.name for s in obj.users_scene),
                "matrix_world": [x for row in obj.matrix_world for x in row], "modifiers": modifiers(obj),
                "animation": animation(obj), "object_marks": marks(obj), "visible": visible(obj),
                "hide_render": obj.hide_render}
        points = point_cloud(obj, dg) if obj.type == "MESH" else None
        item["points"] = points
        if obj.type == "MESH":
            item.update(mesh_state(obj, dg))
        objects.append(item)
    render = scene.render
    return {"scene": scene.name, "frame": scene.frame_current, "frame_start": scene.frame_start,
            "frame_end": scene.frame_end, "fps": render.fps, "fps_base": render.fps_base, "objects": objects,
            "show_ziva": bool(getattr(scene, "asrp_show_ziva", False)),
            "show_heat": bool(getattr(scene, "asrp_show_heat", False))}


def marked(object_id: str, bundle=None) -> list:
    dg = depsgraph()
    return [o for o in bpy.context.scene.objects
            if o.type == "MESH" and o.data.get("asrp_object_id") == object_id and point_cloud(o, dg) is None
            and (bundle is None or o.data.get("asrp_bundle_id") == bundle)]


def the(object_id: str, bundle=None):
    found = marked(object_id, bundle)
    if len(found) != 1:
        raise RuntimeError(f"test set-up: {len(found)} objects of the scene are marked {object_id!r} ({bundle})")
    return found[0]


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
        self.log.append({"what": "op", "idname": idname, "text": str(text or ""), "props": op,
                         "depress": bool(kw.get("depress", False))})
        return op

    def prop(self, data, name="", **kw):
        value = getattr(data, name, None) if name else None
        self.log.append({"what": "prop", "name": name, "text": str(kw.get("text") or ""),
                         "value": value if isinstance(value, (str, int, float, bool)) else None})

    def row(self, **kw):
        return Rec(self.log, self)

    split = column = box = row

    def __getattr__(self, name):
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


def panel() -> dict:
    out = {"texts": [], "ops": [], "props": [], "errors": {}}
    for name in sorted(n for n in dir(asrp_blender) if n.startswith("ASRP_PT_")):
        cls = getattr(asrp_blender, name)
        try:
            log = draw(cls)
        except Exception:  # noqa: BLE001
            out["errors"][name] = traceback.format_exc(limit=4)
            continue
        for r in log:
            if r["what"] in ("label", "op", "prop") and r["text"]:
                out["texts"].append({"panel": name, "text": r["text"]})
            if r["what"] == "op":
                out["ops"].append({"panel": name, "idname": r["idname"], "text": r["text"], "depress": r["depress"],
                                   "props": {k: plain(v) for k, v in vars(r["props"]).items()}})
            if r["what"] == "prop":
                out["props"].append({"panel": name, "name": r["name"], "text": r["text"], "value": r["value"]})
    return out


# --- changing the target mesh ------------------------------------------------------------------------------------


def tamper(step: dict) -> dict:
    """faces_in_place: the polygons' corner rows rewritten in place (same polygon and corner counts, same datablock,
    so its colour attributes and modifiers stay); mark: one asrp_* property set; co: one coordinate set."""
    obj = the(step["object_id"], step.get("bundle"))
    me = obj.data
    how = step["how"]
    if how == "faces_in_place":
        for poly, rows in zip(me.polygons, step["faces"], strict=True):
            poly.vertices = rows
    elif how == "mark":
        me[step["key"]] = step["value"]
    elif how == "co":
        v = me.vertices[step["row"]]
        co = list(v.co)
        co[step["axis"]] = step["value"]
        v.co = co
    else:
        raise ValueError(f"unknown tamper {how!r}")
    me.update()
    return {"object": obj.name, "polygons": [list(p.vertices) for p in me.polygons]}


def reference_package() -> Path:
    found = set()
    for obj in bpy.context.scene.objects:
        for m in obj.modifiers:
            if m.type == "MESH_CACHE" and m.filepath:
                folder = Path(bpy.path.abspath(m.filepath)).parent
                pb = folder / "playback.json"
                if pb.is_file() and "topology" in json.loads(pb.read_text(encoding="utf-8")):
                    found.add(folder)
    if len(found) != 1:
        raise RuntimeError(f"test set-up: {len(found)} reference packages are played in the scene: {sorted(found)}")
    return found.pop()


def compare_and_wait() -> dict:
    state = bpy.ops.asrp.compare()
    if "FINISHED" not in state:
        return state
    deadline = time.monotonic() + 900
    while time.monotonic() < deadline:
        if asrp_blender.compare_tick() is None:
            return state
        time.sleep(0.2)
    raise RuntimeError("the comparison did not end within 900 s")


# --- the steps ---------------------------------------------------------------------------------------------------


def run(step: dict) -> dict:
    do = step["do"]
    scene = bpy.context.scene
    if do == "open":
        return watched(lambda: bpy.ops.asrp.open_scene(store=step["store"], revision=step["revision"],
                                                       store_id=step["store_id"]))
    if do == "attach":
        return watched(lambda: bpy.ops.asrp.attach_result(results=step["results"], object_id=step["object_id"],
                                                          surface_id=step["surface_id"], layer=step["layer"]),
                       fault=step.get("fault"), step=step)
    if do == "load_run_folder":
        return watched(lambda: bpy.ops.asrp.load_run_folder(directory=step["directory"]))
    if do == "load_playback":
        return watched(lambda: bpy.ops.asrp.load_playback(directory=step["directory"],
                                                          version=step.get("version", "physics")))
    if do == "set_layer":
        return watched(lambda: bpy.ops.asrp.set_layer(layer=step["layer"]), fault=step.get("fault"))
    if do == "highlight":
        return watched(lambda: bpy.ops.asrp.highlight(kind="attachment", target=step["target"]))
    if do == "follow":
        return watched(lambda: asrp_blender.asset.follow_lips(scene), operator=False)
    if do == "ziva_folder":
        asrp_blender.set_ziva_preference(step["folder"])
        return {"folder": asrp_blender.ziva_folder()}
    if do == "compare":
        return watched(compare_and_wait)
    if do == "prop":
        return watched(lambda: setattr(scene, step["name"], step["value"]), operator=False)
    if do == "frame":
        if not step.get("trap"):
            out = watched(lambda: scene.frame_set(int(step["frame"])), operator=False)
            out["frame"] = scene.frame_current
            return out
        errors, handlers = [], bpy.app.handlers.frame_change_post
        originals = list(handlers)

        def trapped(fn):
            def call(*args, **kw):
                try:
                    return fn(*args, **kw)
                except BaseException:
                    errors.append(f"{getattr(fn, '__qualname__', fn)}: {traceback.format_exc(limit=6)}")
                    raise
            return call

        handlers.clear()
        handlers.extend(trapped(fn) for fn in originals)
        try:
            out = watched(lambda: scene.frame_set(int(step["frame"])), operator=False)
        finally:
            handlers.clear()
            handlers.extend(originals)
        out["frame"], out["handler_errors"] = scene.frame_current, errors
        return out
    if do == "mod_add":
        obj = the(step["object_id"])
        mod = obj.modifiers.new(step["name"], step["type"])
        if step["type"] == "MESH_CACHE":
            mod.cache_format, mod.filepath = "PC2", step["pc2"]
        if "index" in step:
            obj.modifiers.move(len(obj.modifiers) - 1, int(step["index"]))
        return {"object": obj.name, "modifiers": [m.name for m in obj.modifiers]}
    if do == "mod_set":
        obj = the(step["object_id"])
        mods = [m for m in obj.modifiers if m.type == "MESH_CACHE"]
        if len(mods) != 1:
            raise RuntimeError(f"test set-up: {len(mods)} Mesh Cache modifiers on {obj.name}")
        setattr(mods[0], step["prop"], step["value"])
        return {"object": obj.name, step["prop"]: plain(getattr(mods[0], step["prop"]))}
    if do == "mod_remove":
        obj = the(step["object_id"])
        obj.modifiers.remove(obj.modifiers[step["name"]])
        return {"object": obj.name, "modifiers": [m.name for m in obj.modifiers]}
    if do == "truncate":
        cut = []
        for p in sorted(Path(step["folder"]).glob(step["pattern"])):
            data = p.read_bytes()
            p.write_bytes(data[:len(data) // 2])
            cut.append([str(p), len(data), len(data) // 2])
        if not cut:
            raise RuntimeError(f"test set-up: no {step['pattern']} in {step['folder']}")
        return {"cut": cut}
    if do == "save":
        return watched(lambda: bpy.ops.wm.save_as_mainfile(filepath=step["path"]))
    if do == "load":
        return watched(lambda: bpy.ops.wm.open_mainfile(filepath=step["path"]))
    if do == "dump":
        return {"dump": dump(step.get("scene"))}
    if do == "panel":
        return panel()
    if do == "bystander":
        mesh = bpy.data.meshes.new(step["name"])
        mesh.from_pydata([(0.0, 0.0, 0.0), (0.25, 0.0, 0.0), (0.0, 0.25, 0.125)], [], [(0, 1, 2)])
        obj = bpy.data.objects.new(step["name"], mesh)
        bpy.context.collection.objects.link(obj)
        return {"name": obj.name}
    if do == "swap_names":
        a, b = the(step["a"]), the(step["b"])
        na, nb = a.name, b.name
        a.name = "__swap__"
        b.name = na
        a.name = nb
        return {"a": a.name, "b": b.name}
    if do == "tamper":
        return tamper(step)
    if do == "decoy_cache":
        obj = the(step["object_id"])
        mods = [m for m in obj.modifiers if m.type == "MESH_CACHE"]
        if len(mods) != 1:
            raise RuntimeError(f"test set-up: {len(mods)} Mesh Cache modifiers on {obj.name}")
        mods[0].filepath = step["pc2"]
        return {"object": obj.name, "filepath": mods[0].filepath}
    if do == "swap_reference_final":
        folder = reference_package()
        (folder / "playback_final.pc2").write_bytes((folder / "playback.pc2").read_bytes())
        return {"folder": str(folder)}
    if do == "copy_file":
        Path(step["dst"]).write_bytes(Path(step["src"]).read_bytes())
        return {}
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
