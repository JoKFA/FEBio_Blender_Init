"""Run INSIDE Blender, headless (tests/test_c02_open_view.py starts it): T-44 ticket 009 on the add-on itself.

    blender --background --factory-startup --python-exit-code 1 --python tests/blender_c02_open_view.py -- <steps.json>

steps.json: {"result": <path>, "steps": [...]}. The steps run in order in one Blender session; each records what it
observed and the next step goes on whatever happened (an exception is recorded, never hidden). Every observation is
read back from Blender's own data (bpy.data meshes and objects, the depsgraph's evaluated geometry), never from what
the add-on says about itself. Steps:

    {"do": "open", "store", "revision", "store_id"}    press the add-on's Open for revision R of store S with the expected
                                                       store id U: bpy.ops.asrp.open_scene(store=, revision=, store_id=)
    {"do": "open_source", "source", "store"}           Open that imports a v1 scene folder first:
                                                       bpy.ops.asrp.open_scene(source=, store=)
    {"do": "attach", "results", "object_id", "surface_id", "layer"}
                                                       bpy.ops.asrp.attach_result(...) (ticket 010; used since 011)
    {"do": "highlight", "target"}                      bpy.ops.asrp.highlight(kind="attachment", target=<attachment id>)
    {"do": "follow", "frame"}                          set the scene frame, call asrp_blender.asset.follow_lips(scene)
    {"do": "dump"}                                     the state of every object of the current scene (below)
    {"do": "panel"}                                    draw every ASRP panel with a recording layout
    {"do": "bystander", "name"}                        make an unrelated mesh object (a 3-vertex triangle) in the scene
    {"do": "cache", "object_id", "pc2"}                put a Mesh Cache modifier (PC2, frame 0 = cache frame 0) on the one
                                                       object of the current scene whose mesh is marked object_id
    {"do": "rename", "object_id", "name"}              rename that object in Blender (the mesh's marks are not touched)
    {"do": "rename_like", "object_id", "like"}         give it the current name of the object marked `like`
    {"do": "swap_names", "a", "b"}                     swap the Blender names of the objects marked a and b
    {"do": "duplicate", "object_id"}                   a second instance of that object (own mesh copy, marks copied) in
                                                       the same collection, as Shift+D does
    {"do": "delete", "object_id"}                      delete that object
    {"do": "strip_marks", "object_id"}                 remove every asrp_* custom property and the asrp_source_row
                                                       attribute from its mesh (an old, unmarked mesh)
    {"do": "new_scene", "name"} / {"do": "switch_scene", "name"}   make / show another Blender Scene in the window
    {"do": "swap_rows", "object_id", "a", "b"}         swap two values of that mesh's asrp_source_row
    {"do": "set_mark", "object_id", "key", "value"}    change one asrp_* property of that mesh;
    {"do": "restore_mark", "object_id", "key"}         ... and put the old value back
    {"do": "edit_mode", "object_id", "on"}             put that object into edit mode (on) or back to object mode
    {"do": "replace_rows", "object_id", "domain", "data_type"}   asrp_source_row replaced by a same-named attribute of
                                                       that domain and type holding 0, 1, 2, ...; restore_rows undoes it
    {"do": "set_setup", "value"}                     the scene's Physics setup property as an older .blend holds it
    {"do": "env", "name", "value"}                     set an environment variable of this Blender process
    {"do": "open_asset"}                               press Open asset (bpy.ops.asrp.open_asset)
    {"do": "load_run_folder" | "load_playback", "directory"}   press Load run folder / Load result on a folder

"open", "open_source" and "highlight" also record, while the operator runs, every file the add-on's Python opens
(builtins.open, io.open, os.open) and every command line it starts (subprocess.Popen).

A dump lists, per object of the current scene: name, type, scenes, matrix_world, scale, mode, modifiers, and for a
mesh its asrp_* custom properties, attributes (name, domain, data type), the asrp_source_row values (when it is a
POINT/INT attribute), the vertex coordinates as the hex of their float32 bytes, the polygons' vertex lists, and the
world position of every evaluated vertex; for an object whose evaluated geometry is a point cloud (a highlight), the
world positions of its points; and the name of the object the scene's `asrp_asset_landmarks` pointer holds.
"""

import builtins
import io
import json
import os
import struct
import subprocess
import sys
import traceback
import types
from pathlib import Path

import bpy
from mathutils import Vector

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "blender_addon"))
import asrp_blender  # noqa: E402

spec = json.loads(Path(sys.argv[sys.argv.index("--") + 1]).read_text(encoding="utf-8"))
asrp_blender.register()

# --- watching what the add-on reads and starts -------------------------------------------------------------------

_REAL = {"open": builtins.open, "io_open": io.open, "os_open": os.open, "popen": subprocess.Popen}
READS: list = []
SPAWNED: list = []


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


class _WatchedPopen(_REAL["popen"]):
    def __init__(self, args, *a, **k):
        SPAWNED.append([args] if isinstance(args, str) else [_name(x) for x in args])
        super().__init__(args, *a, **k)


def watch(on: bool) -> None:
    builtins.open = _watched_open if on else _REAL["open"]
    io.open = _watched_io_open if on else _REAL["io_open"]
    os.open = _watched_os_open if on else _REAL["os_open"]
    subprocess.Popen = _WatchedPopen if on else _REAL["popen"]


def press(call) -> dict:
    """Run an operator with the watch on; FINISHED or the error it reported (bpy raises for a reported error)."""
    READS.clear()
    SPAWNED.clear()
    watch(True)
    try:
        state = call()
        out = {"finished": "FINISHED" in state, "state": sorted(state), "error": ""}
    except Exception as exc:  # noqa: BLE001  recorded, the test shows it
        out = {"finished": False, "state": [], "error": f"{type(exc).__name__}: {exc}"}
    finally:
        watch(False)
    out["reads"], out["spawned"] = list(READS), [list(x) for x in SPAWNED]
    return out


# --- reading Blender's own data ----------------------------------------------------------------------------------


def plain(value):
    """An ID property value as JSON."""
    if hasattr(value, "to_dict"):
        return value.to_dict()
    if hasattr(value, "to_list"):
        return value.to_list()
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    return repr(value)


def marks(idblock) -> dict:
    return {k: plain(idblock[k]) for k in idblock.keys() if k.startswith("asrp_")}


def depsgraph():
    bpy.context.view_layer.update()
    return bpy.context.evaluated_depsgraph_get()


def point_cloud(obj, dg):
    """World positions of the points of the object's evaluated point cloud, or None when it has none."""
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


def evaluated_world_vertices(obj, dg):
    ev = obj.evaluated_get(dg)
    me = ev.to_mesh()
    try:
        mw = obj.matrix_world
        return [list(mw @ v.co) for v in me.vertices]
    finally:
        ev.to_mesh_clear()


def mesh_state(obj) -> dict:
    me = obj.data
    n = len(me.vertices)
    co = [0.0] * (3 * n)
    me.vertices.foreach_get("co", co)
    out = {"mesh_name": me.name, "mesh_users": me.users, "marks": marks(me),
           "attributes": [{"name": a.name, "domain": a.domain, "data_type": a.data_type} for a in me.attributes],
           "vertex_count": n, "co_f32_hex": struct.pack(f"<{3 * n}f", *co).hex(),
           "polygons": [list(p.vertices) for p in me.polygons], "rows": None}
    attr = me.attributes.get("asrp_source_row")
    if attr is not None and attr.domain == "POINT" and attr.data_type == "INT" and len(attr.data) == n:  # (empty in edit mode)
        rows = [0] * n
        attr.data.foreach_get("value", rows)
        out["rows"] = rows
    return out


def dump() -> dict:
    scene = bpy.context.scene
    dg = depsgraph()
    objects = []
    for obj in scene.objects:
        item = {"name": obj.name, "type": obj.type, "scenes": sorted(s.name for s in obj.users_scene),
                "matrix_world": [x for row in obj.matrix_world for x in row], "scale": list(obj.scale),
                "mode": obj.mode, "modifiers": [m.type for m in obj.modifiers], "object_marks": marks(obj)}
        points = point_cloud(obj, dg) if obj.type == "MESH" else None
        item["points"] = points
        if obj.type == "MESH":
            item.update(mesh_state(obj))
            item["world"] = evaluated_world_vertices(obj, dg) if points is None else None
        objects.append(item)
    landmarks = getattr(scene, "asrp_asset_landmarks", None)  # the landmark dots' object (the add-on's own pointer)
    return {"scene": scene.name, "frame": scene.frame_current, "objects": objects,
            "landmarks": landmarks.name if landmarks is not None and landmarks.users_collection else None}


def marked(object_id: str) -> list:
    """Objects of the current scene whose mesh is marked object_id and whose evaluated geometry is not a point cloud
    (a highlight may carry a copy of the marks; it is not the instance)."""
    dg = depsgraph()
    return [o for o in bpy.context.scene.objects
            if o.type == "MESH" and o.data.get("asrp_object_id") == object_id and point_cloud(o, dg) is None]


def the(object_id: str):
    found = marked(object_id)
    if len(found) != 1:
        raise RuntimeError(f"test set-up: {len(found)} objects of the scene are marked {object_id!r}")
    return found[0]


# --- the panels, drawn with a recording layout (the limits are those of tools/check_panel.py) --------------------

LABEL_MAX = 34
ROW_PX, HEADER_PX, PAD_PX, BUDGET_PX = 21, 26, 8, 650
EXPAND_ROWS = {"asrp_tet_choice": 2}
ORDER = ["ASRP_PT_main", "ASRP_PT_asset", "ASRP_PT_asset_details", "ASRP_PT_setup", "ASRP_PT_motion", "ASRP_PT_run",
         "ASRP_PT_results"]


class Rec:
    def __init__(self, log, parent=None, kind="col"):
        self.log, self.parent, self.kind, self.own_scale = log, parent, kind, 1.0
        self.enabled, self.alert, self.alignment, self.active = True, False, "EXPAND", True
        self.use_property_split = self.use_property_decorate = False

    @property
    def scale_y(self):
        return self.own_scale * (1.0 if self.parent is None else self.parent.scale_y)

    @scale_y.setter
    def scale_y(self, value):
        self.own_scale = value

    def line(self):
        node = self
        while node is not None:
            if node.kind == "row":
                return id(node)
            node = node.parent
        return None

    def label(self, text="", **kw):
        self.log.append({"what": "label", "text": str(text), "h": self.scale_y, "line": self.line()})

    def operator(self, idname, text="", **kw):
        op = types.SimpleNamespace()
        self.log.append({"what": "op", "idname": idname, "text": str(text or ""), "h": self.scale_y,
                         "line": self.line(), "props": op})
        return op

    def prop(self, *args, **kw):
        name = args[1] if len(args) > 1 else ""
        self.log.append({"what": "prop", "name": name, "text": str(kw.get("text") or ""),
                         "h": self.scale_y * EXPAND_ROWS.get(name, 1), "line": self.line()})

    def row(self, **kw):
        return Rec(self.log, self, "row")

    split = row

    def column(self, **kw):
        return Rec(self.log, self, "col")

    box = column

    def __getattr__(self, name):  # separator, template_*, ...: draws no row
        def make(*args, **kw):
            return Rec(self.log, self, "col")
        return make


def draw(cls) -> list:
    log = []
    me = types.SimpleNamespace(layout=Rec(log), bl_label=getattr(cls, "bl_label", ""))
    for name, fn in vars(cls).items():
        if callable(fn) and name not in ("draw", "poll", "draw_header"):
            setattr(me, name, types.MethodType(fn, me))
    cls.draw(me, bpy.context)
    return log


def op_label(idname: str) -> str:
    """What a button drawn without text shows: the operator's own label (bl_label)."""
    module, name = idname.split(".", 1)
    try:
        return getattr(getattr(bpy.ops, module), name).get_rna_type().name
    except Exception:  # noqa: BLE001  an operator that is not registered has no label
        return ""


def rows_of(log) -> float:
    total, lines = 0.0, {}
    for r in log:
        if r["line"] is None:
            total += r["h"]
        else:
            lines[r["line"]] = max(lines.get(r["line"], 0.0), r["h"])
    return total + sum(lines.values())


def panel() -> dict:
    out = {"texts": [], "ops": [], "errors": {}, "height_px": 0.0, "panels": []}
    for name in [n for n in dir(asrp_blender) if n.startswith("ASRP_PT_")]:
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
                out["ops"].append({"panel": name, "idname": r["idname"], "text": r["text"],
                                   "label": r["text"] or op_label(r["idname"]),
                                   "props": {k: plain(v) for k, v in vars(r["props"]).items()}})
    px = 0.0
    for name in ORDER:
        cls = getattr(asrp_blender, name, None)
        if cls is None:
            continue
        out["panels"].append(name)
        px += HEADER_PX
        if "DEFAULT_CLOSED" not in getattr(cls, "bl_options", ()):
            try:
                rows = rows_of(draw(cls))
            except Exception:  # noqa: BLE001
                continue
            px += rows * ROW_PX + (PAD_PX if rows else 0)
    out["height_px"] = px
    return out


# --- the steps ---------------------------------------------------------------------------------------------------


def run(step: dict) -> dict:
    do = step["do"]
    scene = bpy.context.scene
    if do == "open":
        return press(lambda: bpy.ops.asrp.open_scene(store=step["store"], revision=step["revision"],
                                                     store_id=step["store_id"]))
    if do == "open_source":
        return press(lambda: bpy.ops.asrp.open_scene(source=step["source"], store=step["store"]))
    if do == "attach":  # ticket 011: an attached, verified result (ruling 26's operator)
        return press(lambda: bpy.ops.asrp.attach_result(results=step["results"], object_id=step["object_id"],
                                                        surface_id=step["surface_id"], layer=step["layer"]))
    if do == "highlight":
        out = press(lambda: bpy.ops.asrp.highlight(kind="attachment", target=step["target"]))
        out["dump"] = dump()
        return out
    if do == "follow":
        scene.frame_set(int(step["frame"]))
        asrp_blender.asset.follow_lips(scene)
        return {"dump": dump()}
    if do == "dump":
        return {"dump": dump()}
    if do == "panel":
        return panel()
    if do == "bystander":
        mesh = bpy.data.meshes.new(step["name"])
        mesh.from_pydata([(0.0, 0.0, 0.0), (0.25, 0.0, 0.0), (0.0, 0.25, 0.125)], [], [(0, 1, 2)])
        obj = bpy.data.objects.new(step["name"], mesh)
        bpy.context.collection.objects.link(obj)
        return {"name": obj.name}
    if do == "cache":
        obj = the(step["object_id"])
        mod = obj.modifiers.new("test cache", "MESH_CACHE")
        mod.cache_format, mod.filepath = "PC2", step["pc2"]
        mod.frame_start, mod.frame_scale = 0.0, 1.0
        mod.time_mode, mod.play_mode, mod.deform_mode = "FRAME", "SCENE", "OVERWRITE"
        mod.forward_axis, mod.up_axis = "POS_Y", "POS_Z"
        obj.modifiers.move(len(obj.modifiers) - 1, 0)
        return {"object": obj.name}
    if do == "rename":
        obj = the(step["object_id"])
        obj.name = step["name"]
        return {"name": obj.name}
    if do == "rename_like":  # give the object the current name of another one (Blender suffixes it: "<name>.001")
        obj = the(step["object_id"])
        obj.name = the(step["like"]).name
        return {"name": obj.name}
    if do == "swap_names":
        a, b = the(step["a"]), the(step["b"])
        na, nb = a.name, b.name
        a.name = "__swap__"
        b.name = na
        a.name = nb
        return {"a": a.name, "b": b.name}
    if do == "duplicate":
        obj = the(step["object_id"])
        dup = obj.copy()
        dup.data = obj.data.copy()
        for col in obj.users_collection:
            col.objects.link(dup)
        return {"name": dup.name}
    if do == "delete":
        obj = the(step["object_id"])
        bpy.data.objects.remove(obj, do_unlink=True)
        return {}
    if do == "strip_marks":
        me = the(step["object_id"]).data
        for k in [k for k in me.keys() if k.startswith("asrp_")]:
            del me[k]
        if "asrp_source_row" in me.attributes:
            me.attributes.remove(me.attributes["asrp_source_row"])
        return {}
    if do == "swap_rows":  # swap two values of the mesh's asrp_source_row (the same step again swaps them back)
        attr = the(step["object_id"]).data.attributes["asrp_source_row"]
        a, b = int(step["a"]), int(step["b"])
        attr.data[a].value, attr.data[b].value = attr.data[b].value, attr.data[a].value
        return {"rows": [attr.data[a].value, attr.data[b].value]}
    if do == "set_mark":  # change one asrp_* custom property of the mesh; restore_mark puts the old value back
        me = the(step["object_id"]).data
        SAVED[(step["object_id"], step["key"])] = me[step["key"]]
        me[step["key"]] = step["value"]
        return {}
    if do == "restore_mark":
        the_mesh = [o for o in bpy.context.scene.objects if o.type == "MESH"
                    and o.data.get("asrp_object_id") == step["object_id"]]
        assert len(the_mesh) == 1
        the_mesh[0].data[step["key"]] = SAVED.pop((step["object_id"], step["key"]))
        return {}
    if do == "edit_mode":  # the object active and selected, then Object > Edit mode (or back)
        obj = the(step["object_id"])
        for other in bpy.context.view_layer.objects:
            other.select_set(False)
        obj.select_set(True)
        bpy.context.view_layer.objects.active = obj
        with bpy.context.temp_override(active_object=obj, object=obj, selected_objects=[obj]):
            bpy.ops.object.mode_set(mode="EDIT" if step["on"] else "OBJECT")
        return {"mode": obj.mode}
    if do == "replace_rows":  # asrp_source_row replaced by an attribute of the same name, another domain or type
        me = the(step["object_id"]).data
        me.attributes.remove(me.attributes["asrp_source_row"])
        attr = me.attributes.new("asrp_source_row", step["data_type"], step["domain"])
        n = len(attr.data)
        attr.data.foreach_set("value", [float(i) for i in range(n)] if step["data_type"] == "FLOAT" else list(range(n)))
        return {"domain": attr.domain, "data_type": attr.data_type, "count": n}
    if do == "restore_rows":  # the real one again: INT on points, 0..V-1
        me = the(step["object_id"]).data
        me.attributes.remove(me.attributes["asrp_source_row"])
        me.attributes.new("asrp_source_row", "INT", "POINT").data.foreach_set("value", list(range(len(me.vertices))))
        return {}
    if do == "set_setup":  # what a .blend saved before this ticket holds in the Physics setup property
        scene.asrp_asset_setup = step["value"]
        return {}
    if do == "env":
        os.environ[step["name"]] = step["value"]
        return {}
    if do == "open_asset":
        return press(lambda: bpy.ops.asrp.open_asset())
    if do in ("load_run_folder", "load_playback"):
        before = len(scene.asrp_results)
        out = press(lambda: getattr(bpy.ops.asrp, do)(directory=step["directory"]))
        out["results_added"] = len(scene.asrp_results) - before
        return out
    if do == "new_scene":
        new = bpy.data.scenes.new(step["name"])
        bpy.context.window.scene = new
        return {"scene": bpy.context.scene.name}
    if do == "switch_scene":
        bpy.context.window.scene = bpy.data.scenes[step["name"]]
        return {"scene": bpy.context.scene.name}
    raise ValueError(f"unknown step {do!r}")


SAVED: dict = {}
results = []
for step in spec["steps"]:
    try:
        out = run(step)
    except Exception:  # noqa: BLE001  recorded, the test shows it
        out = {"exception": traceback.format_exc(limit=6)}
    out["do"] = step["do"]
    results.append(out)

Path(spec["result"]).write_text(json.dumps({"steps": results}, ensure_ascii=False), encoding="utf-8")
