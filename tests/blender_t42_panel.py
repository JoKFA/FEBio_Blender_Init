"""Run INSIDE Blender, headless (tests/test_t42_panel.py starts it): T-42 items 4 and 5 on the add-on itself.

    blender --background --factory-startup --python-exit-code 1 --python tests/blender_t42_panel.py -- <jobs.json>

jobs.json: {"result": <path>, "jobs": [...]}; each job is one of
    {"kind": "load", "folder": <playback package>}          press Load result on the folder; record whether it
                                                            finished, the error text, and what it left behind
    {"kind": "texts", "folder": <run folder> or null,       (open the scene of the store revision, load the run
     "open"?: {store, revision, store_id}}                  folder with Load run folder, then) draw
                                                            every ASRP panel with a recording layout and record
                                                            every text drawn
    {"kind": "asset_run", "scene_json", "run_dir",          the three-step path: asset objects, a completed Run
     "cut_after_run": <file> or null, "switch": [layers]}   through the panel's timer callback, then the Results
                                                            layer buttons; record each step's error, the files the
                                                            add-on opened in the callback and the asset's caches
    {"kind": "preview", "folder", "version"?}               press Load result on an old package; record every mesh
                                                            that plays a cache afterwards
Writes {"jobs": [one result per job]} to the result path.
"""

import builtins
import hashlib
import io
import json
import os
import struct
import sys
import traceback
import types
from pathlib import Path

import bpy

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "blender_addon"))
import asrp_blender  # noqa: E402

jobs_path = Path(sys.argv[sys.argv.index("--") + 1])
spec = json.loads(jobs_path.read_text(encoding="utf-8"))
asrp_blender.register()


class Rec:
    """A stand-in for bpy's UILayout that records what is drawn; anything it does not know draws nothing."""

    def __init__(self, log):
        self.log = log

    def label(self, text="", **kw):
        self.log.append(str(text))

    def operator(self, idname, text="", **kw):
        self.log.append(str(text))
        return types.SimpleNamespace()

    def prop(self, *args, text=None, **kw):
        if text:
            self.log.append(str(text))

    def __getattr__(self, name):  # row, column, box, split, separator, template_*, ...
        def make(*args, **kw):
            return Rec(self.log)
        return make


def panel_texts() -> tuple[list[str], dict]:
    texts, errors = [], {}
    panels = [getattr(asrp_blender, n) for n in dir(asrp_blender) if n.startswith("ASRP_PT_")]
    for cls in panels:
        me = types.SimpleNamespace(layout=Rec(texts), bl_label=getattr(cls, "bl_label", ""))
        for name, fn in vars(cls).items():  # the panel's own helper methods (draw_running, draw_outcome, ...)
            if callable(fn) and name not in ("draw", "poll", "draw_header"):
                setattr(me, name, types.MethodType(fn, me))
        try:
            cls.draw(me, bpy.context)
        except Exception:  # recorded, not hidden: the test shows it
            errors[cls.__name__] = traceback.format_exc(limit=3)
    return texts, errors


def recording(fn, log: list):
    """fn (open / io.open / os.open) that first notes the path it is asked to open in log."""
    def wrapper(file, *args, **kwargs):
        log.append(os.fsdecode(os.fspath(file)) if isinstance(file, (str, bytes, os.PathLike)) else repr(file))
        return fn(file, *args, **kwargs)
    return wrapper


def asrp_objects() -> int:
    return sum(1 for o in bpy.data.objects if o.name.startswith("ASRP"))


results = []
for job in spec["jobs"]:
    out = {"kind": job["kind"], "folder": job.get("folder")}
    if job["kind"] == "load":
        before_objects, before_results = asrp_objects(), len(bpy.context.scene.asrp_results)
        try:
            state = bpy.ops.asrp.load_playback(directory=job["folder"])
            out["finished"], out["error"] = "FINISHED" in state, ""
        except Exception as exc:  # an operator that reports an error raises here when called from Python
            out["finished"], out["error"] = False, str(exc)
        out["objects_added"] = asrp_objects() - before_objects
        out["results_added"] = len(bpy.context.scene.asrp_results) - before_results
    elif job["kind"] == "preview":
        # Load result on an old package with the asset's objects present: the meshes that play a cache afterwards, as
        # (asrp_* marks, the sha256 of their float32 coordinates, their polygons' sha256, the cache file).
        scene = bpy.context.scene
        before = {o.name for o in bpy.data.objects}
        caches_before = {o.name: [m.filepath for m in o.modifiers if m.type == "MESH_CACHE"] for o in scene.objects}
        try:
            state = bpy.ops.asrp.load_playback(directory=job["folder"], version=job.get("version", "physics"))
            out["finished"], out["error"] = "FINISHED" in state, ""
        except Exception as exc:
            out["finished"], out["error"] = False, str(exc)
        out["playing"] = []
        for obj in scene.objects:
            mods = [m for m in obj.modifiers if m.type == "MESH_CACHE"] if obj.type == "MESH" else []
            if not mods:
                continue
            me = obj.data
            co = [0.0] * (3 * len(me.vertices))
            me.vertices.foreach_get("co", co)
            polys = json.dumps([list(p.vertices) for p in me.polygons], separators=(",", ":")).encode("utf-8")
            out["playing"].append({"name": obj.name, "new": obj.name not in before,
                                   "changed": caches_before.get(obj.name) != [m.filepath for m in mods],
                                   "marks": {k: str(me[k]) for k in me.keys() if k.startswith("asrp_")},
                                   "co_f32_sha256": hashlib.sha256(struct.pack(f"<{len(co)}f", *co)).hexdigest(),
                                   "polygons_sha256": hashlib.sha256(polys).hexdigest(),
                                   "cache": bpy.path.abspath(mods[0].filepath)})
    elif job["kind"] == "asset_run":
        # The three-step panel path: the asset's objects (as Open asset makes them, from an imported scene), then a
        # finished run handed to the panel's timer callback exactly as a Run that completed, then the Results layer
        # buttons. `cut_after_run` cuts 24 bytes off that cache file after the run was shown. While the timer callback
        # runs, every file the add-on's Python opens is recorded ("reads"); afterwards the Mesh Cache files of every
        # asset object ("caches").
        scene = bpy.context.scene
        try:
            made = asrp_blender.asset.create_objects(bpy.context, Path(job["scene_json"]))
            asrp_blender.asset.register_objects(scene, made, Path(job["scene_json"]))
        except Exception:  # recorded: the test says the path it drives is gone
            out["setup_error"] = traceback.format_exc(limit=3)
            results.append(out)
            continue
        session = asrp_blender.SESSION
        session.reset()
        session.state, session.run_dir, session.target, session.handled = "complete", Path(job["run_dir"]), "asset", False
        # where the run started, as start_run records it for an old-path run (ruling 102b: no origin, no delivery)
        session.origin = (scene.session_uid, asrp_blender.job_owner.LOADS[0])
        reads = []
        real = {"open": builtins.open, "io_open": io.open, "os_open": os.open}
        builtins.open, io.open, os.open = (recording(real["open"], reads), recording(real["io_open"], reads),
                                           recording(real["os_open"], reads))
        try:
            asrp_blender.tick()
        finally:
            builtins.open, io.open, os.open = real["open"], real["io_open"], real["os_open"]
        out["reads"] = reads
        out["caches"] = {role: [m.filepath for m in obj.modifiers if m.type == "MESH_CACHE"] for role, obj in made.items()}
        out["run_error"], out["asset_run"], out["layer"] = session.load_error, scene.asrp_asset_run, scene.asrp_asset_layer
        if job.get("cut_after_run"):
            path = Path(job["run_dir"]) / job["cut_after_run"]
            data = path.read_bytes()
            path.write_bytes(data[: len(data) - 24])
        out["switches"] = []
        for layer in job.get("switch", []):
            try:
                state = bpy.ops.asrp.set_layer(layer=layer)
                finished, error = "FINISHED" in state, ""
            except Exception as exc:
                finished, error = False, str(exc)
            out["switches"].append({"layer": layer, "finished": finished, "error": error,
                                    "shown": scene.asrp_asset_layer})
    else:
        if job.get("open"):
            o = job["open"]
            try:
                out["opened"] = "FINISHED" in bpy.ops.asrp.open_scene(store=o["store"], revision=o["revision"],
                                                                       store_id=o["store_id"])
            except Exception as exc:
                out["opened"], out["open_error"] = False, str(exc)
        if job.get("folder"):
            try:
                out["loaded"] = "FINISHED" in bpy.ops.asrp.load_run_folder(directory=job["folder"])
            except Exception as exc:
                out["loaded"], out["load_error"] = False, str(exc)
        out["texts"], out["errors"] = panel_texts()
    results.append(out)

Path(spec["result"]).write_text(json.dumps({"jobs": results}, indent=1), encoding="utf-8")
