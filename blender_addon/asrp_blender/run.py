import sys
import time
import traceback
from pathlib import Path

import bpy
from bpy.app.handlers import persistent

from . import asset, blend_ref, compare, job_owner
from .playback import add_run_folder, show_entry
from .session import ENDED, NO_PROJECT, RunSession, core_project

# Look up the shared run state and timer on the package when they are used.
_package = sys.modules[__package__]

# --- running a scene from the panel, and the list of loaded results -----------------------------------------------------
# The run is `asrp run` as a subprocess (session.py). Nothing here computes: it starts the run, shows what it prints,
# loads the files a finished run wrote, and switches which loaded result is visible.


TICK_S = 0.25


RUN_AGAIN_S = 1.0  # a click on Run this soon after a run finished is refused (a second click of a double click)


LOADED_AT = [0.0]  # when the last finished run was put on screen: attaching takes seconds, so the guard counts from here too


SESSION = RunSession()


def redraw() -> None:
    try:
        for window in bpy.context.window_manager.windows:
            for area in window.screen.areas:
                if area.type == "VIEW_3D":
                    area.tag_redraw()
    except AttributeError:
        pass  # no window (background mode)


def tick():
    """The timer callback: take in what the run printed; when it has ended, load its results once.
    Returns the seconds until the next call, or None to stop the timer."""
    try:
        state = _package.SESSION.poll()
        if state == "running":
            redraw()
            return _package.TICK_S
        if state in ENDED and not _package.SESSION.handled:
            _package.SESSION.handled = True
            if _package.SESSION.job is not None:  # a job: its result goes to the document and Blender Scene that started it, if they are open now
                if job_owner.child_ended(_package.SESSION):  # the listing, the delivery, then its request file goes
                    _package.LOADED_AT[0] = time.monotonic()
            elif state == "complete":  # also when a plausibility check failed: the results are loaded, failed checks shown
                if _package.SESSION.run_dir is None:
                    raise ValueError("The run did not report its folder")
                # An old-style run delivers into the Blender Scene it started from, and nowhere once another file was loaded (95).
                scene = job_owner.legacy_scene(_package.SESSION)
                if scene is not None:
                    with bpy.context.temp_override(scene=scene, view_layer=scene.view_layers[0]):
                        if _package.SESSION.target == "asset":
                            asset.apply_result(bpy.context, _package.SESSION.run_dir)  # onto the five objects of Open asset
                        else:
                            add_run_folder(bpy.context, _package.SESSION.run_dir)
                    _package.LOADED_AT[0] = time.monotonic()
    except Exception as exc:  # noqa: BLE001  a timer that raises is unregistered silently: end in a visible error instead
        _package.SESSION.handled = True
        _package.SESSION.load_error = f"{type(exc).__name__}: {exc}" if not isinstance(exc, ValueError) else str(exc)
        _package.SESSION.kill_tree()  # whatever went wrong, no process tree stays running untracked (no-op if it has ended)
        if _package.SESSION.state == "running":
            _package.SESSION.state, _package.SESSION.error = "failed", _package.SESSION.load_error
    redraw()
    return None


def ensure_timer() -> None:
    # persistent: File > Open / revert must not drop the timer of a run that is still going
    if not bpy.app.timers.is_registered(_package.tick):
        bpy.app.timers.register(_package.tick, first_interval=_package.TICK_S, persistent=True)


@persistent
def on_load_post(*_args) -> None:
    """A file was loaded: a run may still be going (or have just ended), so poll it again. The panel's list belongs to
    the new file; the finished run's results are added to the scene that is current then."""
    asset._SAVED_SHADING.clear()  # the highlight of the file that was open is not this file's
    asset._SAVED_ACTIVE.clear()
    job_owner.loaded()  # what was said about jobs belongs to the file before; an old-style run no longer has a place to deliver to
    blend_ref.on_load()  # the references saved in the file are verified and their results attached again, before anything follows them
    if compare.SESSION.state in ("done", "failed"):
        compare.SESSION.reset()
    # every Blender Scene, not only the current one: its Advanced results, Ziva's lips and the colours (a file saved with them on
    # arms the handler again) and the highlight points (ruling 73) are verified against the file just loaded; each stays off unless it passes
    blend_ref.verify_overlays()
    if _package.SESSION.state == "running" or (_package.SESSION.state in ENDED and not _package.SESSION.handled):
        ensure_timer()  # the loaded file keeps what it shows: a run belongs to the Blender Scene that started it (rulings 94, 95)
    elif _package.SESSION.state in ENDED:
        _package.SESSION.reset()  # the outcome of a run in another file is not this file's banner
    try:
        job_owner.on_load()  # the jobs this file's own Scenes may take (ruling 90: asked when a file is loaded)
    except Exception:  # noqa: BLE001  a load handler that raises hides the load
        traceback.print_exc()


def start_run(op, context, scene_file, motion, runs_dir, name: str, target: str, job=None):
    """Start `asrp run` in the background; where the finished result goes is `target` ("asset" or "files"). `job`
    (job_owner.seal) is what a Run of a Blender Scene bound to a store fixes at its start: the run is the store's revision
    `scene_file` and its result goes only to the document and Blender Scene that started it. Without a job the run is an old-style
    one of a Blender Scene with nothing open; it delivers only into that Scene (job_owner.legacy_scene)."""
    scene = context.scene
    # A new run: no older result may stay on screen as if it were this run's (docs/04 section 9).
    show_entry(scene, -1)
    if target == "asset" or job is not None:  # a job's Blender Scene shows nothing of an older result either (ruling 90)
        asset.clear_result(scene)
    origin = None if job is not None else (scene.session_uid, job_owner.LOADS[0])  # where it started, recorded before the process is
    job_owner.started(scene)  # an attempt here: what was said about the last run of this Blender Scene is old news
    try:
        Path(runs_dir).mkdir(parents=True, exist_ok=True)
        _package.SESSION.start(str(scene_file), str(motion), str(runs_dir), name, job_owner.hand_over(job, runs_dir) if job is not None else (),
                      job, origin)
    except (RuntimeError, OSError) as exc:
        job_owner.forget_request(job)
        if _package.SESSION.state != "not_started":  # the folder could not be made: say so in the panel, not only in a popup
            _package.SESSION.reset()
            _package.SESSION.state, _package.SESSION.error, _package.SESSION.handled = "not_started", f"the run could not be started: {exc}", True
            _package.SESSION.job, _package.SESSION.origin = job, origin  # told in this Blender Scene only
        op.report({"ERROR"}, _package.SESSION.error)
        return {"CANCELLED"}
    _package.SESSION.target = target
    ensure_timer()
    return {"FINISHED"}


class ASRP_OT_run(bpy.types.Operator):
    bl_idname = "asrp.run"
    bl_label = "Run"
    bl_description = "Run the scene with the motion (`asrp run`) in the background, then load the result"

    def execute(self, context):
        scene = context.scene
        if _package.SESSION.running:
            self.report({"ERROR"}, job_owner.busy_text(scene))
            return {"CANCELLED"}
        try:
            kind = job_owner.run_kind(scene, bool(scene.asrp_scene_path))  # a bound Scene runs its own opened scene, never a typed one
        except ValueError as exc:
            self.report({"ERROR"}, str(exc))
            return {"CANCELLED"}
        scene_file, motion = bpy.path.abspath(scene.asrp_scene_path), bpy.path.abspath(scene.asrp_trajectory_path)
        if not (scene.asrp_scene_path or kind == "job") or not scene.asrp_trajectory_path:
            self.report({"ERROR"}, "Choose a scene file and a trajectory file first")
            return {"CANCELLED"}
        runs_dir = bpy.path.abspath(scene.asrp_runs_dir) if scene.asrp_runs_dir else ""
        if not runs_dir:
            project = core_project()
            if project is None:
                self.report({"ERROR"}, NO_PROJECT)
                return {"CANCELLED"}
            runs_dir = str(project / "runs")
        job = None
        if kind == "job":
            try:
                job = job_owner.seal(scene, motion, "files")
            except ValueError as exc:
                self.report({"ERROR"}, str(exc))
                return {"CANCELLED"}
            scene_file = job.revision
        return start_run(self, context, scene_file, motion, runs_dir, scene.asrp_run_name.strip(), "files", job)


class ASRP_OT_pick_motion(bpy.types.Operator):
    bl_idname = "asrp.pick_motion"
    bl_label = "Motion"
    bl_description = "Use this motion for the next run"

    index: bpy.props.IntProperty()

    def execute(self, context):
        scene = context.scene
        if not (0 <= self.index < len(scene.asrp_motions)) or scene.asrp_motions[self.index].error:
            self.report({"ERROR"}, "This motion file cannot be used")
            return {"CANCELLED"}
        scene.asrp_motion_index = self.index
        return {"FINISHED"}


class ASRP_OT_run_motion(bpy.types.Operator):
    bl_idname = "asrp.run_motion"
    bl_label = "Run"
    bl_description = "Run the picked motion on the opened asset in the background, then play it on the same objects"

    def execute(self, context):
        scene = context.scene
        if _package.SESSION.running or (_package.SESSION.state in ENDED and not _package.SESSION.handled):  # running, or finished and not yet shown
            self.report({"ERROR"}, job_owner.busy_text(scene))
            return {"CANCELLED"}
        if _package.SESSION.state == "complete" and time.monotonic() - max(_package.SESSION.ended_at, _package.LOADED_AT[0]) < _package.RUN_AGAIN_S:
            self.report({"ERROR"}, "The last run has just finished. Press Run again if you want another one.")
            return {"CANCELLED"}
        try:
            asset.asset_objects(scene)
        except ValueError as exc:
            self.report({"ERROR"}, str(exc))
            return {"CANCELLED"}
        try:
            job_owner.run_kind(scene, False)  # a bound Scene runs its own revision (it needs no import folder); one that cannot be read is refused
        except ValueError as exc:
            self.report({"ERROR"}, str(exc))
            return {"CANCELLED"}
        motion = asset.picked_motion(scene)
        if motion is None or motion.error:
            self.report({"ERROR"}, "Pick a motion first")
            return {"CANCELLED"}
        try:
            runs_dir = asset.runs_folder()
        except ValueError as exc:
            self.report({"ERROR"}, str(exc))
            return {"CANCELLED"}
        motion_file = Path(scene.asrp_asset_export) / "trajectories" / motion.file
        try:  # the run is the Scene's own revision, and its result comes back here only
            job = job_owner.seal(scene, motion_file, "asset")
        except ValueError as exc:
            self.report({"ERROR"}, str(exc))
            return {"CANCELLED"}
        return start_run(self, context, job.revision, motion_file, runs_dir, Path(motion.file).stem, "asset", job)


class ASRP_OT_cancel_run(bpy.types.Operator):
    bl_idname = "asrp.cancel_run"
    bl_label = "Cancel"
    bl_description = "Ask the running solver to stop. A cancelled run keeps no results; if the run has already finished, its results are kept"

    def execute(self, context):
        _package.SESSION.cancel()
        return {"FINISHED"}
