import json
import subprocess
import sys
from pathlib import Path

import bpy

from .session import core_command, core_project, project_problem

# The operators use the package's save callback, which the panel checks replace.
_package = sys.modules[__package__]

# --- the project folder (the preference of this add-on) ----------------------------------------------------------------------
# core_project() (session.py) looks at $ASRP_PROJECT, then at the folder chosen here, then at the repo the add-on lives in.


_SESSION_PROJECT = ""  # a folder chosen while the add-on is not enabled through Blender's add-on list (no preference to write to)


def preferences():
    """This add-on's preferences, or None when the add-on is not in Blender's list of enabled add-ons."""
    try:
        return bpy.context.preferences.addons[__package__].preferences
    except (KeyError, AttributeError):
        return None


def preference_project() -> str:
    prefs = preferences()
    chosen = prefs.project_dir if prefs is not None else ""
    return bpy.path.abspath(chosen) if chosen else _SESSION_PROJECT


def set_project_preference(folder: str) -> None:
    global _SESSION_PROJECT
    prefs = preferences()
    if prefs is not None:
        prefs.project_dir = folder
    else:
        _SESSION_PROJECT = folder


_SESSION_ZIVA = ""


def ziva_folder() -> str:
    """The Ziva reference folder chosen once (add-on preference only; never written into the .blend or a repo file)."""
    prefs = preferences()
    chosen = prefs.ziva_dir if prefs is not None else ""
    return bpy.path.abspath(chosen) if chosen else _SESSION_ZIVA


def set_ziva_preference(folder: str) -> None:
    global _SESSION_ZIVA
    prefs = preferences()
    if prefs is not None:
        prefs.ziva_dir = folder
    else:
        _SESSION_ZIVA = folder


def save_preferences() -> bool:
    """Write the user preferences to disk so the chosen folder survives a restart of Blender."""
    try:
        bpy.ops.wm.save_userpref()
        return True
    except RuntimeError:
        return False


class ASRP_Preferences(bpy.types.AddonPreferences):
    bl_idname = __package__

    project_dir: bpy.props.StringProperty(name="ASRP project folder", subtype="DIR_PATH",
                                          description="The folder ASRP was downloaded into (it holds pyproject.toml and src/asrp_core)")

    ziva_dir: bpy.props.StringProperty(name="Ziva reference folder", subtype="DIR_PATH",
                                       description="An export folder of the lab's Ziva runs (outside the project), used by Compare with Ziva")

    def draw(self, context):
        self.layout.prop(self, "project_dir")
        self.layout.prop(self, "ziva_dir")
        project = core_project()
        if project is None:
            self.layout.label(text="No project folder yet: choose it here or in the ASRP tab (N key).", icon="ERROR")
        else:
            self.layout.label(text=f"In use: {project}", icon="CHECKMARK")


class ASRP_OT_choose_project(bpy.types.Operator):
    bl_idname = "asrp.choose_project"
    bl_label = "Choose project folder"
    bl_description = "Choose the folder ASRP was downloaded into (once). It is remembered after Blender is closed"

    directory: bpy.props.StringProperty(subtype="DIR_PATH")

    def invoke(self, context, event):
        context.window_manager.fileselect_add(self)
        return {"RUNNING_MODAL"}

    def execute(self, context):
        folder = Path(bpy.path.abspath(self.directory))
        problem = project_problem(folder)
        if problem:
            self.report({"ERROR"}, problem)
            return {"CANCELLED"}
        set_project_preference(str(folder))
        saved = _package.save_preferences()
        self.report({"INFO"}, f"ASRP project folder: {folder}" + ("" if saved else ". It could not be saved: choose it again after restarting Blender"))
        return {"FINISHED"}


def run_core(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(core_command(*args), capture_output=True, text=True, timeout=120)


class ASRP_OT_check_backend(bpy.types.Operator):
    bl_idname = "asrp.check_backend"
    bl_label = "Check backend"
    bl_description = "Run `asrp doctor` in the solver core and show what it finds"

    def execute(self, context):
        try:
            proc = run_core("doctor", "--json")
        except (RuntimeError, subprocess.TimeoutExpired) as exc:
            self.report({"ERROR"}, str(exc))
            return {"CANCELLED"}
        if not proc.stdout.strip():
            self.report({"ERROR"}, f"The doctor command printed nothing: {proc.stderr.strip()}")
            return {"CANCELLED"}
        context.window_manager.asrp_status = proc.stdout
        checks = json.loads(proc.stdout)
        problems = [c["name"] for c in checks if c["status"] != "ok"]
        self.report({"WARNING" if problems else "INFO"}, f"Backend checks not ok: {problems}" if problems else "Backend ready")
        return {"FINISHED"}


class ASRP_OT_choose_ziva(bpy.types.Operator):
    bl_idname = "asrp.choose_ziva"
    bl_label = "Ziva reference folder"
    bl_description = "Choose the Ziva export folder to compare with (once). It is remembered in the add-on preferences, not in the .blend"

    directory: bpy.props.StringProperty(subtype="DIR_PATH")

    def invoke(self, context, event):
        context.window_manager.fileselect_add(self)
        return {"RUNNING_MODAL"}

    def execute(self, context):
        folder = Path(bpy.path.abspath(self.directory))
        if not folder.is_dir():
            self.report({"ERROR"}, f"{folder} is not a folder")
            return {"CANCELLED"}
        set_ziva_preference(str(folder))
        _package.save_preferences()
        self.report({"INFO"}, f"Ziva reference folder: {folder.name}")
        return {"FINISHED"}
