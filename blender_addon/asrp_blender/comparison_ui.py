import sys

import bpy

from . import asset, compare, loading
from .project import ziva_folder
from .run import redraw
from .scene_operators import asset_open

_package = sys.modules[__package__]


COMPARE_TICK_S = 0.5


def compare_tick():
    """The timer of a comparison: take in what the command printed; when it has ended, show what it wrote."""
    try:
        state = compare.SESSION.poll()
        if state == "running":
            redraw()
            return COMPARE_TICK_S
        if state == "done" and not compare.SESSION.handled:
            compare.SESSION.handled = True
            compare._REPORTS.clear()
            compare.sync(bpy.context)
    except Exception as exc:  # noqa: BLE001  a timer that raises is unregistered silently: end in a visible error instead
        compare.SESSION.kill_tree()
        compare.SESSION.state, compare.SESSION.error = "failed", f"{type(exc).__name__}: {exc}"
    redraw()
    return None


def ensure_compare_timer() -> None:
    if not bpy.app.timers.is_registered(_package.compare_tick):
        bpy.app.timers.register(_package.compare_tick, first_interval=COMPARE_TICK_S, persistent=True)


class ASRP_OT_compare(bpy.types.Operator):
    bl_idname = "asrp.compare"
    bl_label = "Compare"
    bl_description = ("Compare the result on the asset with the Ziva reference (`asrp compare`) in the background. The output goes "
                      "into the run folder's compare folder. The differences are reported, not judged")

    def execute(self, context):
        scene = context.scene
        if compare.SESSION.running:
            self.report({"ERROR"}, "A comparison is already in progress")
            return {"CANCELLED"}
        ziva = ziva_folder()
        if not ziva:
            self.report({"ERROR"}, "Choose the Ziva reference folder first")
            return {"CANCELLED"}
        run = loading.selected_run(scene)  # the selected result: the attached one
        if run is None or not asset_open(scene) or asset.files_problem(scene):
            self.report({"ERROR"}, "Run a motion on the asset first")
            return {"CANCELLED"}
        compare.drop(scene)  # an older comparison of this run is replaced
        try:
            compare.SESSION.start(str(run[0]), ziva, str(compare.out_folder(scene)))
        except (RuntimeError, OSError) as exc:
            self.report({"ERROR"}, str(exc))
            return {"CANCELLED"}
        ensure_compare_timer()
        return {"FINISHED"}
