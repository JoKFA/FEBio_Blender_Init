import json
import sys
import textwrap
from pathlib import Path

import bpy

from . import (
    asset,
    attach_panel,
    blend_ref,
    bundle_preview,
    compare,
    job_owner,
    loading,
    scene_view,
)
from .checks import (
    ALL_PASS_NOTE,
    all_passed,
    check_label,
    check_rows,
    landmark_summary,
    not_settled,
    read_report,
    report_warnings,
    run_time_line,
    settle_line,
    surface_line,
    worst_surface_line,
)
from .comparison_ui import ASRP_OT_compare
from .playback import (
    VERSION_BUTTONS,
    ASRP_OT_load_playback,
    ASRP_OT_load_run_folder,
    ASRP_OT_remove_result,
    ASRP_OT_set_layer,
    ASRP_OT_show_result,
    current_run,
    is_live,
    result_groups,
    shown_entry,
)
from .project import ASRP_OT_check_backend, ASRP_OT_choose_project, ASRP_OT_choose_ziva, ziva_folder
from .run import ASRP_OT_cancel_run, ASRP_OT_pick_motion, ASRP_OT_run, ASRP_OT_run_motion
from .scene_operators import (
    ASRP_OT_check_setup,
    ASRP_OT_clear_highlight,
    ASRP_OT_highlight,
    ASRP_OT_open_asset,
    asset_open,
)
from .session import core_project

# Panel callers can replace the package's label renderer or the active run session.
_package = sys.modules[__package__]


STATUS_ICONS = {"ok": "CHECKMARK", "warn": "INFO", "error": "ERROR"}


SMALL_ROW = 0.7  # height of a small line relative to a row


ROLE_WORDS = {"teeth_upper": "upper teeth", "teeth_lower": "lower teeth"}  # the objects as a person says them


STATE_WORDS = {
    "running": "Running",
    "complete": "Complete",
    "failed": "Failed. No results were loaded.",
    "cancelled": "Cancelled. No results were loaded.",
    "not_started": "Could not start. No results were loaded.",
}


def wrapped(context, layout, text: str, icon: str = "NONE", alert: bool = False, reserve: int = 0, small: bool = False, keep=()) -> None:
    """A label that wraps to the width of the side bar (`reserve` characters narrower, when a button sits beside it).
    `small`: a smaller line (70 % of a row) for what is secondary, so the panel stays short. `keep`: names the line must not
    break inside (a name the user typed may hold a space)."""
    width = max(16, int(getattr(context.region, "width", 280) / 8.5) - reserve)  # about 32 characters at the default 280 px
    col = layout.column(align=True)
    col.alert = alert
    if small:
        col.scale_y = SMALL_ROW
    for name in keep:
        text = text.replace(name, name.replace(" ", "\x00"))  # one word for the wrap, a space again below
    for i, line in enumerate([x.replace("\x00", " ") for x in textwrap.wrap(text, width=width)] or [""]):
        col.label(text=line, icon=icon if i == 0 else "BLANK1")


def step_layout(context, layout):
    """Where a step draws: the layout itself, or, while no project folder is known, a greyed-out column under the reason."""
    if core_project() is not None:
        return layout
    col = layout.column()
    col.enabled = False
    return col


def folder_lines(context, layout, label: str, folder) -> None:
    """"Scene files: runs/_asset/<stamp>" (relative to the project folder) and a button that opens that folder."""
    _package.wrapped(context, layout, f"{label}: {asset.relative_to_project(folder)}", "FILE_FOLDER")
    op = layout.operator("wm.path_open", text="Open folder", icon="FILEBROWSER")
    op.filepath = str(folder)


def scene_files_gone(scene) -> bool:
    return bool(scene.asrp_asset_scene) and not Path(scene.asrp_asset_scene).is_file()


def part_row(context, layout, line: str, kind: str, target: str, icon: str = "RESTRICT_SELECT_OFF", extra: str = "", keep=()) -> None:
    """A row of the Physics setup: the sentence (wrapped), and a small button that highlights it in the 3D view. `target` is
    the id of the object or of the attachment, never its name."""
    row = layout.row()
    col = row.column()
    _package.wrapped(context, col, line, reserve=4, keep=keep)
    if extra:
        _package.wrapped(context, col, extra, reserve=4, keep=keep)
    op = row.operator(ASRP_OT_highlight.bl_idname, text="", icon=icon)
    op.kind, op.target = kind, target


class ASRP_PT_main(bpy.types.Panel):
    bl_label = "ASRP"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "ASRP"

    def draw(self, context):
        if core_project() is None:  # the one thing to do before anything else; the steps below are greyed out until it is done
            _package.wrapped(context, self.layout, "Choose the ASRP project folder.", "ERROR")
            _package.wrapped(context, self.layout, "Asked once. Blender remembers.")
            self.layout.operator(ASRP_OT_choose_project.bl_idname, icon="FILE_FOLDER")
            _package.wrapped(context, self.layout, "The steps below stay grey until then.", "INFO")


class ASRP_PT_asset(bpy.types.Panel):
    bl_label = "1  Open the asset"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "ASRP"
    bl_parent_id = "ASRP_PT_main"

    def draw(self, context):
        layout, scene = step_layout(context, self.layout), context.scene
        col = layout.column(align=True)
        col.enabled = not _package.SESSION.running
        col.prop(scene, "asrp_tet_choice", expand=True)
        _package.wrapped(context, layout, asset.tet_line(scene.asrp_tet_choice or "coarse"), small=True)
        if scene.asrp_asset_objects and scene.asrp_asset_tet and scene.asrp_asset_tet != scene.asrp_tet_choice:
            _package.wrapped(context, layout, "Press Open asset again to use this mesh.", "INFO", alert=True)
        row = layout.row()
        row.enabled = not _package.SESSION.running
        row.operator(ASRP_OT_open_asset.bl_idname, icon="IMPORT")
        blend_ref.draw_locate(context, layout, scene, missing_only=True)  # the store of this Scene is missing: say so, offer Locate
        items = list(scene.asrp_asset_objects)
        if not items:
            layout.label(text="No asset is open")
            return
        if not asset_open(scene):
            _package.wrapped(context, layout, "An asset object was deleted. Press Open asset again.", "ERROR", alert=True)
            return
        problem = asset.files_problem(scene)
        if problem:
            _package.wrapped(context, layout, problem, "ERROR", alert=True)
        names = [scene_view.legacy_key(i.role) for i in items]  # the display text of an object: its id without the kind
        _package.wrapped(context, layout, "Open: " + ", ".join(ROLE_WORDS.get(n, n) for n in names), "CHECKMARK", small=True)
        if is_live(scene.asrp_asset_landmarks):
            hidden = scene.asrp_show_landmarks and loading.selected_run(scene) is not None
            layout.prop(scene, "asrp_show_landmarks", text="Show landmarks (hidden now)" if hidden else "Show landmarks")


class ASRP_PT_asset_details(bpy.types.Panel):
    """Everything about the open asset that is not needed to go on: closed, inside step 1."""
    bl_label = "Asset details"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "ASRP"
    bl_parent_id = "ASRP_PT_asset"
    bl_options = {"DEFAULT_CLOSED"}

    def draw(self, context):
        layout, scene = self.layout, context.scene
        _package.wrapped(context, layout, "One asset for both prototypes: skull, jaw, teeth, lips.")
        _package.wrapped(context, layout, "This .blend is the scene. Save it to keep the asset and the last result.")
        if not scene.asrp_asset_objects or not asset_open(scene):
            return
        for text in (scene.asrp_asset_units, scene.asrp_asset_material, *scene.asrp_asset_report.splitlines()):
            if text:
                _package.wrapped(context, layout, text)
        if scene.asrp_asset_scene and not scene_files_gone(scene):
            op = layout.operator("wm.path_open", text="Open import report", icon="TEXT")
            op.filepath = str(Path(scene.asrp_asset_scene).parent / "import_report.json")
            folder_lines(context, layout, "Scene files", Path(scene.asrp_asset_scene).parent)
        if is_live(scene.asrp_asset_landmarks) and scene.asrp_show_landmarks and loading.selected_run(scene) is not None:
            _package.wrapped(context, layout, "Landmarks show the rest positions; hidden while a result plays.", "INFO")
        if scene.asrp_asset_hidden:
            _package.wrapped(context, layout, f"Hidden, because the asset was inside it: {scene.asrp_asset_hidden}. "
                                     "The eye icon in the outliner shows it again.", "HIDE_ON")


class ASRP_PT_setup(bpy.types.Panel):
    bl_label = "Physics setup"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "ASRP"
    bl_parent_id = "ASRP_PT_main"
    bl_options = {"DEFAULT_CLOSED"}

    def draw(self, context):
        layout, scene = self.layout, context.scene
        if not asset_open(scene):
            layout.label(text="Open the asset first")
            return
        try:
            rows = json.loads(scene.asrp_asset_setup or "{}")
        except ValueError:
            rows = {"error": "The physics setup is not readable. Press Open asset again."}
        if rows.get("error") or not rows:
            _package.wrapped(context, layout, rows.get("error") or "The physics setup is empty. Press Open asset again.", "ERROR", alert=True)
            return
        if not isinstance(rows.get("binding"), dict):  # a .blend saved before scenes were opened from a store: open it again, never patch it
            _package.wrapped(context, layout, "This setup is from an older version. Press Open asset again.", "ERROR", alert=True)
            return
        keep = sorted({r["name"] for key in ("tissues", "bones") for r in rows[key] if " " in r["name"]}, key=len, reverse=True)
        layout.label(text="Soft tissue")
        for t in rows["tissues"]:
            part_row(context, layout, t["line"], "part", t["id"], extra=t["material"], keep=keep)
        layout.label(text="Bones")
        for b in rows["bones"]:
            part_row(context, layout, b["line"], "part", b["id"], keep=keep)
        layout.label(text="Attachments")
        for a in rows["attachments"]:
            on = scene.asrp_highlight == a["id"]
            part_row(context, layout, a["line"], "attachment", a["id"], icon="COLOR" if on else "VERTEXSEL", keep=keep)
        row = layout.row()
        row.enabled = bool(scene.asrp_highlight)
        row.operator(ASRP_OT_clear_highlight.bl_idname, icon="X")
        row = layout.row()
        row.enabled = not scene_files_gone(scene)
        row.operator(ASRP_OT_check_setup.bl_idname, icon="CHECKMARK")
        for i, line in enumerate(scene.asrp_setup_check.splitlines()):
            _package.wrapped(context, layout, line, alert=line.startswith("Error"), icon="INFO" if i == 0 else "BLANK1")
        _package.wrapped(context, layout, "Marking meshes as bone or tissue in Blender comes later.")


class ASRP_PT_motion(bpy.types.Panel):
    bl_label = "2  Choose a motion"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "ASRP"
    bl_parent_id = "ASRP_PT_main"

    def draw(self, context):
        layout, scene = step_layout(context, self.layout), context.scene
        if not asset_open(scene):
            layout.label(text="Open the asset first")
            return
        col = layout.column(align=True)
        col.enabled = not _package.SESSION.running
        for i, item in enumerate(scene.asrp_motions):
            if item.error:
                _package.wrapped(context, col, f"{item.file}: {item.error}", "ERROR", alert=True)
                continue
            op = col.operator(ASRP_OT_pick_motion.bl_idname, text=asset.motion_label(item), depress=(i == scene.asrp_motion_index),
                              icon="CHECKBOX_HLT" if i == scene.asrp_motion_index else "CHECKBOX_DEHLT")
            op.index = i
            small = col.row()
            small.scale_y = 0.7  # the details are a smaller second line under the title
            small.label(text="  " + asset.motion_details(item))


class ASRP_PT_run(bpy.types.Panel):
    bl_label = "3  Run"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "ASRP"
    bl_parent_id = "ASRP_PT_main"

    def draw(self, context):
        layout, scene = step_layout(context, self.layout), context.scene
        picked = asset.picked_motion(scene)
        bound = blend_ref.live_binding(scene) is not None  # a bound Scene runs its own revision: the import folder is not needed
        gone = scene_files_gone(scene) and not bound
        ready = asset_open(scene) and picked is not None and not picked.error and not gone
        row = layout.row()  # always the first row of the step, running or not: it does not move
        row.enabled = not (_package.SESSION.running and job_owner.session_here(scene)) and ready
        row.operator(ASRP_OT_run_motion.bl_idname, icon="PLAY")
        _package.wrapped(context, layout, "Computes the whole motion, then replays it. Not frame-by-frame.", small=True)
        if _package.SESSION.running and job_owner.session_here(scene):  # the progress is the Blender Scene's own that started the run
            self.draw_running(layout)
        else:
            if gone:
                _package.wrapped(context, layout, asset.files_problem(scene), "ERROR", alert=True)
            elif not ready:
                _package.wrapped(context, layout, "Open the asset and pick a motion first")
            self.draw_outcome(context, layout)
            self.draw_playback(context, layout)

    def draw_running(self, layout):
        s = _package.SESSION
        text = "Preparing..." if s.total is None and s.frame == 0 else f"Frame {s.frame} / {s.total if s.total is not None else '?'}"
        if hasattr(layout, "progress"):
            layout.progress(factor=(s.frame / s.total) if s.total else 0.0, text=text)
        else:
            layout.label(text=text, icon="TIME")
        layout.label(text=f"{int(s.elapsed)} s elapsed" + (". Cancelling..." if s.cancel_requested else ""))
        layout.operator(ASRP_OT_cancel_run.bl_idname, icon="CANCEL")

    def draw_playback(self, context, layout):
        """After a run: Play / Pause, what is playing, and where the run's files are."""
        scene = context.scene
        running_here = _package.SESSION.running and job_owner.session_here(scene)
        if running_here or (_package.SESSION.load_error and job_owner.session_here(scene)) or not (loading.selected_run(scene) is not None and asset_open(scene)):
            return
        if asset.files_problem(scene) and not blend_ref.is_bound(scene):  # a bound Scene plays its own revision: no import folder
            return  # the Asset section says the files are gone
        playing = bool(getattr(context.screen, "is_animation_playing", False))
        layout.operator("screen.animation_play", text="Pause" if playing else "Play", icon="PAUSE" if playing else "PLAY")
        first, last = scene.frame_start, scene.frame_end
        _package.wrapped(context, layout, f"Playing frame {first} to {last}. Space bar pauses." if playing
                else f"Frame {first} to {last} is ready. Space bar plays.", small=True)

    def draw_outcome(self, context, layout):
        job_owner.draw_notice(context, layout, context.scene)  # what became of a job's result: only in the Blender Scene that started it
        s = _package.SESSION
        if s.state == "idle" or not job_owner.session_here(context.scene):
            return
        if s.job is not None and (s.state == "complete" or job_owner.received_shown(context.scene)):
            return  # its outcome is the notice above (complete is said only once the result has been received); a process that
            #         failed after its results were committed is told in Checks
        ok = s.state == "complete" and not s.load_error
        _package.wrapped(context, layout, STATE_WORDS[s.state] if ok or s.state != "complete" else "Complete, but the results could not be loaded",
                "CHECKMARK" if ok else "ERROR")
        if s.state == "complete" and s.cancel_too_late:
            _package.wrapped(context, layout, "The cancel came too late: the run had already finished. This is a complete result and it is loaded.", "INFO")
        if s.state == "complete" and s.passed is False:
            _package.wrapped(context, layout, "A plausibility check failed (see Checks below). The results are loaded.", "ERROR", alert=True)
        if s.state in ("failed", "not_started"):
            _package.wrapped(context, layout, s.error, "ERROR", alert=True)
        elif s.state == "cancelled":
            _package.wrapped(context, layout, "The run was cancelled. No results were saved.", "ERROR", alert=True)
        if s.load_error:
            _package.wrapped(context, layout, f"The results could not be loaded: {s.load_error}", "ERROR", alert=True)


class ASRP_PT_run_files(bpy.types.Panel):
    """Run any scene file with any motion file (typed paths). Not part of the three steps; its result is loaded as new
    objects into the Results list, like Load run folder. A sub-panel of Advanced."""
    bl_label = "Run other files"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "ASRP"
    bl_parent_id = "ASRP_PT_advanced"
    bl_options = {"DEFAULT_CLOSED"}

    def draw(self, context):
        layout, scene = self.layout, context.scene
        col = layout.column(align=True)
        col.enabled = not _package.SESSION.running
        # Each label on its own line above its field: neither competes with the path for the width of the side bar.
        for label, prop in (("Scene", "asrp_scene_path"), ("Motion (trajectory.json)", "asrp_trajectory_path"),
                            ("Runs folder", "asrp_runs_dir"), ("Run name", "asrp_run_name")):
            col.label(text=label)
            col.prop(scene, prop, text="")
        if not scene.asrp_runs_dir:
            _package.wrapped(context, layout, "Empty runs folder = the project's runs")
        row = layout.row()
        row.enabled = not (_package.SESSION.running and job_owner.session_here(scene))
        row.operator(ASRP_OT_run.bl_idname, icon="PLAY")


class ASRP_PT_results(bpy.types.Panel):
    bl_label = "Results"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "ASRP"
    bl_parent_id = "ASRP_PT_main"

    def draw(self, context):
        layout, scene = self.layout, context.scene
        sel = attach_panel.attached_selection(scene)
        shown = scene.asrp_shown if shown_entry(scene) is not None else -1  # a deleted object is not "shown"
        run = Path(scene.asrp_asset_run) if scene.asrp_asset_run and asset_open(scene) else None
        if sel is not None and not loading.results_folder(sel["results"]).is_dir():
            _package.wrapped(context, layout, f"The files of the result on the asset ({loading.results_folder(sel['results']).name}) are gone. "
                                     "Run the motion again.", "ERROR", alert=True)
        elif sel is not None:
            attach_panel.draw_attached(context, layout, scene, sel)
        if run is not None and not (run / "playback.json").is_file():
            _package.wrapped(context, layout, f"The files of the result on the asset ({run.name}) are gone. Run the motion again.", "ERROR", alert=True)
        elif run is not None:
            for layer in ("physics", "final"):
                if layer == "final" and not (run / "playback_final.pc2").is_file():
                    continue  # the run had no landmark layer: there is no final shape
                on = scene.asrp_asset_layer == layer
                op = layout.operator(ASRP_OT_set_layer.bl_idname, text=asset.LAYER_WORDS[layer], depress=on,
                                     icon="HIDE_OFF" if on else "HIDE_ON")
                op.layer = layer
        if shown < 0 and run is None and sel is None:
            layout.label(text="No result is shown", icon="HIDE_ON")
        for indexes in result_groups(scene):
            _package.wrapped(context, layout, scene.asrp_results[indexes[0]].run_name)  # the run's name once, then its versions
            for i in indexes:
                entry = scene.asrp_results[i]
                word = VERSION_BUTTONS.get(entry.version, entry.version)
                row = layout.row(align=True)
                if not is_live(entry.obj):
                    row.alert = True
                    row.label(text=f"{word} (object deleted)", icon="ERROR")
                else:
                    op = row.operator(ASRP_OT_show_result.bl_idname, text=word, depress=(i == shown),
                                      icon="HIDE_OFF" if i == shown else "HIDE_ON")
                    op.index = i
                rm = row.operator(ASRP_OT_remove_result.bl_idname, text="", icon="X")
                rm.index = i
        for line in bundle_preview.lines(scene):  # the shown result is an old package on its own preview: its rows are unverified
            _package.wrapped(context, layout, line, "INFO", small=True)


class ASRP_PT_compare(bpy.types.Panel):
    bl_label = "Compare with Ziva"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "ASRP"
    bl_parent_id = "ASRP_PT_main"
    bl_options = {"DEFAULT_CLOSED"}

    def draw(self, context):
        layout, scene = self.layout, context.scene
        folder = ziva_folder()
        layout.operator(ASRP_OT_choose_ziva.bl_idname, text="Ziva reference folder", icon="FILE_FOLDER")
        if folder:
            _package.wrapped(context, layout, f"Reference: {Path(folder).name}")
        else:
            _package.wrapped(context, layout, "Choose the Ziva export folder once. It is the lab's data, outside the project.", "INFO")
        row = layout.row()
        has_result = loading.selected_run(scene) is not None
        row.enabled = bool(folder) and has_result and asset_open(scene) and not compare.SESSION.running and not asset.files_problem(scene)
        row.operator(ASRP_OT_compare.bl_idname, text="Compare", icon="PLAY")
        if not has_result:
            layout.label(text="Run a motion on the asset first")
        s = compare.SESSION
        if s.running:
            layout.label(text=f"Comparing... {int(s.elapsed)} s", icon="TIME")
        elif s.state == "failed":
            _package.wrapped(context, layout, f"The comparison failed: {s.error}", "ERROR", alert=True)
        for line in compare.summary_lines(scene):
            _package.wrapped(context, layout, line)
        for line in compare.overlay_notes(scene) + compare.heat_notes(scene):  # what has no counterpart, and so what is hidden
            _package.wrapped(context, layout, line, "INFO")
        if compare.ready(scene):
            _package.wrapped(context, layout, compare.REPORT_NOTE)
        row = layout.row()
        row.enabled = compare.ready(scene)
        row.prop(scene, "asrp_show_ziva", text="Show Ziva's lips")
        row = layout.row()
        row.enabled = compare.ready(scene)
        row.prop(scene, "asrp_show_heat", text="Show difference as colours")
        layout.label(text=compare.SCALE_LINE)


class ASRP_PT_checks(bpy.types.Panel):
    bl_label = "Checks"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "ASRP"
    bl_parent_id = "ASRP_PT_main"
    bl_options = {"DEFAULT_CLOSED"}

    def draw(self, context):
        layout, scene = self.layout, context.scene
        said = job_owner.diagnostic(scene)  # a run that was received although its process ended badly
        if said:
            _package.wrapped(context, layout, f"The process of the last run ended badly: {job_owner.short(said)}", "INFO", small=True)
        current = current_run(scene)
        if current is None:
            layout.label(text="No result is shown")
            return
        run_name, run_dir, version = current
        if not Path(run_dir).is_dir():
            _package.wrapped(context, layout, f"The run folder is gone ({run_name}). Run the motion again.", "ERROR", alert=True)
            return
        report = read_report(run_dir)
        _package.wrapped(context, layout, f"Run: {run_name}")
        took = run_time_line(report)
        if took:
            _package.wrapped(context, layout, took)
        rows = check_rows(report) if report is not None else None
        if rows is None:
            _package.wrapped(context, layout, "The run report is unreadable (run_report.json is missing or not shaped like a report).", "ERROR", alert=True)
            return
        for key, name, verdict, message in rows:
            fail = verdict == "FAIL"
            box = layout.column(align=True)
            row = box.split(factor=0.72)  # the check on the left, its verdict on the right
            row.alert = fail
            row.label(text=check_label(key, name))
            right = row.row()
            right.alignment = "RIGHT"
            right.label(text=verdict)
            if message and (fail or verdict == "NOT RUN" or scene.asrp_show_messages):
                # With the option on, the report's own (long) check name comes with the message of a passed check.
                text = message if fail or verdict == "NOT RUN" or name == key else f"{name}. {message}"
                _package.wrapped(context, box, text, alert=fail)
        if all_passed(rows):  # a green list must not read as "the surface is fine"
            _package.wrapped(context, layout, ALL_PASS_NOTE, "INFO")
        _package.wrapped(context, layout, landmark_summary(report))
        which = version if version in ("physics", "final") else None  # the layer on the asset's lips; None: final if there is one
        for line in (surface_line(report, which), worst_surface_line(report, which), settle_line(report)):
            if line:
                _package.wrapped(context, layout, line)
        for line in report_warnings(report):
            _package.wrapped(context, layout, f"Reported, not a check: {line}", "INFO")
        if not_settled(report):
            _package.wrapped(context, layout, "Tissue not settled at the settle frame", "ERROR", alert=True)
        layout.prop(scene, "asrp_show_messages", text="Show every check's message")


class ASRP_PT_advanced(bpy.types.Panel):
    """Everything that is not one of the three steps: the project folder, the backend check, loading a result or a run
    folder that is already on disk, and running other files."""
    bl_label = "Advanced"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "ASRP"
    bl_parent_id = "ASRP_PT_main"
    bl_options = {"DEFAULT_CLOSED"}

    def draw(self, context):
        layout = self.layout
        project = core_project()
        _package.wrapped(context, layout, f"Project: {project.name}" if project is not None else "No project folder chosen yet",
                "FILE_FOLDER" if project is not None else "ERROR")
        layout.operator(ASRP_OT_choose_project.bl_idname, text="Change project folder" if project is not None else "Choose project folder",
                        icon="FILE_FOLDER")
        layout.operator(ASRP_OT_check_backend.bl_idname, text="Check backend", icon="FILE_REFRESH")
        blend_ref.draw_locate(context, layout, context.scene, missing_only=False)
        status = context.window_manager.asrp_status
        if status:
            for check in json.loads(status):
                _package.wrapped(context, layout, f"{check['name']}: {check['detail']}", STATUS_ICONS[check["status"]])
        scene = context.scene
        run = loading.selected_run(scene)
        if run is not None and asset_open(scene) and not asset.files_problem(scene):  # the run's folder: out of the way of step 3
            folder_lines(context, layout, "Run files", run[0])
        layout.operator(ASRP_OT_load_playback.bl_idname, text="Load result", icon="IMPORT")
        layout.operator(ASRP_OT_load_run_folder.bl_idname, icon="FILE_FOLDER")
