"""Run INSIDE Blender, headless (tests/test_t42_panel.py starts it): T-42 items 4 and 5 on the add-on itself.

    blender --background --factory-startup --python-exit-code 1 --python tests/blender_t42_panel.py -- <jobs.json>

jobs.json: {"result": <path>, "jobs": [...]}; each job is one of
    {"kind": "load", "folder": <playback package>}          press Load result on the folder; record whether it
                                                            finished, the error text, and what it left behind
    {"kind": "texts", "folder": <run folder> or null}       (load the run folder with Load run folder, then) draw
                                                            every ASRP panel with a recording layout and record
                                                            every text drawn
Writes {"jobs": [one result per job]} to the result path.
"""

import json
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
    else:
        if job.get("folder"):
            state = bpy.ops.asrp.load_run_folder(directory=job["folder"])
            out["loaded"] = "FINISHED" in state
        out["texts"], out["errors"] = panel_texts()
    results.append(out)

Path(spec["result"]).write_text(json.dumps({"jobs": results}, indent=1), encoding="utf-8")
