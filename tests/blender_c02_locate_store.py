"""Run INSIDE Blender, headless (tests/test_c02_locate_store.py starts it): T-44 ticket 014, Locate store.

    blender --background --factory-startup --python-exit-code 1 --python tests/blender_c02_locate_store.py -- <job.json>

job.json is one of two kinds.

{"mode": "steps", "result": <path>, "steps": [...]}: the repo's add-on is registered first (its handlers are on
bpy.app.handlers as in a user's Blender), then the steps run in order in one Blender session; each records what it
observed and the next step goes on whatever happened (an exception is recorded, never hidden). Steps:

    {"do": "open", "store", "revision", "store_id"}    bpy.ops.asrp.open_scene(store=, revision=, store_id=) (ticket 009)
    {"do": "attach", "results", "object_id", "surface_id", "layer"}
                                                       bpy.ops.asrp.attach_result(...)                    (ticket 010)
    {"do": "locate", "store"}                          bpy.ops.asrp.locate_store(store=)  (ticket 014, the assumed
                                                       entry point: the candidate store folder as an opaque path)
    {"do": "has_locate"}                               whether bpy.ops.asrp.locate_store exists, its label and the
                                                       names of its properties
    {"do": "frame", "frame"}                           scene.frame_set(frame)
    {"do": "save", "how", "filepath"?}                 Blender's own save: "as" save_as_mainfile(filepath=), "save"
                                                       save_mainfile()
    {"do": "open_file", "filepath"}                    bpy.ops.wm.open_mainfile(filepath=, load_ui=False): the add-on's
                                                       load handlers run, as on File > Open
    {"do": "memory"}                                   the memory state (below)
    {"do": "dump"}                                     every object of the current scene, with the evaluated mesh
    {"do": "panel"}                                    every ASRP panel drawn with a recording layout

{"mode": "read", "result": <path>, "files": [...]}: the add-on is NOT imported; each .blend is opened as an
independent process sees it (scene properties, the three names spec section 7 gives read as plain strings, mesh
marks and Mesh Cache modifiers, the file's uncompressed bytes written beside the result).

The memory state: bpy.data.filepath; per Blender Scene its custom properties and bpy.props properties named asrp*;
per Mesh Cache modifier its object, switches, file (resolved, real path, case-folded) and that file's sha256.

The test barrier (ASRP_TEST_BARRIER, ASRP_TEST_BARRIER_PIPE) is set by the test in this process's environment; this
script does nothing about it: the add-on reacts to it during the locate step.
"""

import hashlib
import json
import os
import struct
import sys
import traceback
import types
from pathlib import Path

import bpy

REPO = Path(__file__).resolve().parents[1]
job = json.loads(Path(sys.argv[sys.argv.index("--") + 1]).read_text(encoding="utf-8"))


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


def real(path: str) -> str:
    if not path:
        return ""
    return os.path.normcase(os.path.realpath(bpy.path.abspath(path)))


# --- read mode: an independent process without the add-on --------------------------------------------------------

REGISTERED = ("asrp_ref", "asrp_document_id", "asrp_first_save_owner")
ZSTD_MAGIC = bytes.fromhex("28b52ffd")


def raw_bytes(path: str, index: int) -> str:
    data = Path(path).read_bytes() if Path(path).is_file() else b""
    if data.startswith(ZSTD_MAGIC):
        import io

        import zstandard
        data = zstandard.ZstdDecompressor().stream_reader(io.BytesIO(data), read_across_frames=True).read()
    out = Path(job["result"]).with_name(f"{index}.raw")
    out.write_bytes(data)
    return str(out)


def read_file(path: str, index: int) -> dict:
    out = {"path": path, "raw": raw_bytes(path, index), "opened": False, "error": ""}
    try:
        bpy.ops.wm.open_mainfile(filepath=path, load_ui=False)
    except Exception as exc:  # noqa: BLE001
        out["error"] = f"{type(exc).__name__}: {exc}"
        return out
    out["opened"] = True
    out["scenes"] = [{"name": s.name, "props": {k: plain(s[k]) for k in s.keys()},
                      "registered": {k: getattr(s, k) for k in REGISTERED}}
                     for s in sorted(bpy.data.scenes, key=lambda s: s.name)]
    objects = []
    for obj in sorted(bpy.data.objects, key=lambda o: o.name):
        if obj.type != "MESH":
            continue
        caches = [{"show_viewport": m.show_viewport, "show_render": m.show_render, "filepath": m.filepath,
                   "resolved": real(m.filepath)} for m in obj.modifiers if m.type == "MESH_CACHE"]
        objects.append({"name": obj.name, "marks": marks(obj.data), "caches": caches})
    out["objects"] = objects
    return out


def read_mode() -> None:
    for name in REGISTERED:  # Blender 5 keeps bpy.props values apart; define the names to read them as strings
        setattr(bpy.types.Scene, name, bpy.props.StringProperty())
    files = []
    for i, f in enumerate(job["files"]):
        try:
            files.append(read_file(f, i))
        except Exception:  # noqa: BLE001
            files.append({"path": f, "opened": False, "error": traceback.format_exc(limit=6)})
    assert "asrp_blender" not in sys.modules, "the add-on was loaded into the reading process"
    Path(job["result"]).write_text(json.dumps({"files": files}, ensure_ascii=False), encoding="utf-8")


# --- steps mode: the add-on in a user's Blender -------------------------------------------------------------------


def cache_modifiers() -> list:
    out = []
    for obj in sorted(bpy.data.objects, key=lambda o: o.name):
        for m in obj.modifiers:
            if m.type == "MESH_CACHE":
                file = real(m.filepath)
                data = Path(file).read_bytes() if file and Path(file).is_file() else None
                out.append({"object": obj.name, "object_id": obj.data.get("asrp_object_id") if obj.type == "MESH" else None,
                            "show_viewport": m.show_viewport, "show_render": m.show_render, "file": file,
                            "file_sha256": sha(data) if data is not None else None})
    return out


def rna_value(value):
    if isinstance(value, bpy.types.bpy_prop_collection):
        return [{p.identifier: rna_value(getattr(item, p.identifier)) for p in item.bl_rna.properties
                 if p.identifier != "rna_type"} for item in value]
    return plain(value)


def scene_props(s) -> dict:
    out = {k: plain(s[k]) for k in s.keys() if k.startswith("asrp")}
    for p in s.bl_rna.properties:
        if p.identifier.startswith("asrp") and p.identifier not in out:
            out[p.identifier] = rna_value(getattr(s, p.identifier))
    return out


def memory() -> dict:
    return {"filepath": bpy.data.filepath,
            "scenes": [{"name": s.name, "props": scene_props(s)} for s in sorted(bpy.data.scenes, key=lambda s: s.name)],
            "modifiers": cache_modifiers()}


def dump() -> dict:
    scene = bpy.context.scene
    bpy.context.view_layer.update()
    dg = bpy.context.evaluated_depsgraph_get()
    objects = []
    for obj in scene.objects:
        if obj.type != "MESH":
            continue
        ev = obj.evaluated_get(dg)
        em = ev.to_mesh()
        try:
            co = [0.0] * (3 * len(em.vertices))
            em.vertices.foreach_get("co", co)
        finally:
            ev.to_mesh_clear()
        objects.append({"name": obj.name, "marks": marks(obj.data),
                        "eval_local_f32_hex": struct.pack(f"<{len(co)}f", *co).hex(),
                        "caches": [{"show_viewport": m.show_viewport, "show_render": m.show_render, "file": real(m.filepath)}
                                   for m in obj.modifiers if m.type == "MESH_CACHE"]})
    return {"scene": scene.name, "frame": scene.frame_current, "objects": objects}


# The panels, drawn with a recording layout (the limits are those of tools/check_panel.py and ruling 25).
ROW_PX, HEADER_PX, PAD_PX = 21, 26, 8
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


def rows_of(log) -> float:
    total, lines = 0.0, {}
    for r in log:
        if r["line"] is None:
            total += r["h"]
        else:
            lines[r["line"]] = max(lines.get(r["line"], 0.0), r["h"])
    return total + sum(lines.values())


def op_label(idname: str) -> str:
    """The label Blender draws for an operator button given no text: the operator's own bl_label."""
    try:
        family, name = idname.split(".", 1)
        return getattr(getattr(bpy.ops, family), name).get_rna_type().name
    except Exception:  # noqa: BLE001
        return ""


def panel(asrp_blender) -> dict:
    out = {"panels": {}, "errors": {}, "height_px": 0.0}
    for name in [n for n in dir(asrp_blender) if n.startswith("ASRP_PT_")]:
        cls = getattr(asrp_blender, name)
        meta = {"parent": getattr(cls, "bl_parent_id", ""), "options": sorted(getattr(cls, "bl_options", ())),
                "items": []}
        try:
            log = draw(cls)
        except Exception:  # noqa: BLE001
            out["errors"][name] = traceback.format_exc(limit=4)
            continue
        for r in log:
            item = {"what": r["what"], "text": r["text"]}
            if r["what"] == "op":
                item.update(idname=r["idname"], shown=r["text"] or op_label(r["idname"]))
            meta["items"].append(item)
        out["panels"][name] = meta
    px = 0.0
    for name in ORDER:
        cls = getattr(asrp_blender, name, None)
        if cls is None:
            continue
        px += HEADER_PX
        if "DEFAULT_CLOSED" not in getattr(cls, "bl_options", ()):
            try:
                rows = rows_of(draw(cls))
            except Exception:  # noqa: BLE001
                continue
            px += rows * ROW_PX + (PAD_PX if rows else 0)
    out["height_px"] = px
    return out


def press(call) -> dict:
    try:
        state = call()
        return {"finished": "FINISHED" in state, "state": sorted(state), "error": ""}
    except Exception as exc:  # noqa: BLE001  a reported error raises in bpy; the test shows it
        return {"finished": False, "state": [], "error": f"{type(exc).__name__}: {exc}"}


def has_locate() -> dict:
    found = hasattr(bpy.ops.asrp, "locate_store")
    out = {"exists": False, "label": "", "properties": []}
    if found:
        try:
            rna = bpy.ops.asrp.locate_store.get_rna_type()
            out = {"exists": True, "label": rna.name,
                   "properties": sorted(p.identifier for p in rna.properties if p.identifier != "rna_type")}
        except Exception:  # noqa: BLE001  an attribute that is not a registered operator
            pass
    return out


def run(step: dict, asrp_blender) -> dict:
    do = step["do"]
    if do == "open":
        return press(lambda: bpy.ops.asrp.open_scene(store=step["store"], revision=step["revision"],
                                                     store_id=step["store_id"]))
    if do == "attach":
        return press(lambda: bpy.ops.asrp.attach_result(results=step["results"], object_id=step["object_id"],
                                                        surface_id=step["surface_id"], layer=step["layer"]))
    if do == "locate":
        out = press(lambda: bpy.ops.asrp.locate_store(store=step["store"]))
        out["memory"] = memory()
        return out
    if do == "has_locate":
        return has_locate()
    if do == "frame":
        bpy.context.scene.frame_set(int(step["frame"]))
        return {"frame": bpy.context.scene.frame_current}
    if do == "save":
        if step["how"] == "as":
            out = press(lambda: bpy.ops.wm.save_as_mainfile(filepath=step["filepath"]))
        elif step["how"] == "save":
            out = press(lambda: bpy.ops.wm.save_mainfile())
        else:
            raise ValueError(f"unknown save {step['how']!r}")
        out["memory"] = memory()
        return out
    if do == "open_file":
        out = press(lambda: bpy.ops.wm.open_mainfile(filepath=step["filepath"], load_ui=False))
        out["memory"] = memory()
        return out
    if do == "memory":
        return {"memory": memory()}
    if do == "dump":
        return {"dump": dump()}
    if do == "panel":
        return {"panel": panel(asrp_blender)}
    raise ValueError(f"unknown step {do!r}")


def steps_mode() -> None:
    sys.path.insert(0, str(REPO / "blender_addon"))
    import asrp_blender
    asrp_blender.register()
    results = []
    for step in job["steps"]:
        try:
            out = run(step, asrp_blender)
        except Exception:  # noqa: BLE001  recorded, the test shows it
            out = {"exception": traceback.format_exc(limit=6)}
        out["do"] = step["do"]
        results.append(out)
    Path(job["result"]).write_text(json.dumps({"steps": results}, ensure_ascii=False), encoding="utf-8")


if job["mode"] == "read":
    read_mode()
else:
    steps_mode()
