"""ASRP Blender add-on: UI only. All solver work runs in asrp_core, as a subprocess."""
import atexit

import bpy

from . import asset, blend_ref, compare, job_owner, loading, scene_edits, scene_view, session  # noqa: F401
from .attach_panel import ASRP_OT_attach_result, ASRP_PT_results_source
from .blend_ref import ASRP_OT_locate_store, ASRP_PT_file_reference  # noqa: F401
from .checks import (  # noqa: F401
    _REPORTS,
    CHECK_KEYS,
    all_passed,
    check_label,
    check_rows,
    landmark_summary,
    read_report,
)
from .comparison_ui import ASRP_OT_compare, compare_tick, ensure_compare_timer  # noqa: F401
from .edit_fields import ASRP_EditLabel, ASRP_EditParam  # noqa: F401
from .panels import (
    ASRP_PT_advanced,
    ASRP_PT_asset,
    ASRP_PT_asset_details,
    ASRP_PT_checks,
    ASRP_PT_compare,
    ASRP_PT_main,
    ASRP_PT_motion,
    ASRP_PT_results,
    ASRP_PT_run,
    ASRP_PT_run_files,
    ASRP_PT_setup,
    wrapped,  # noqa: F401
)
from .playback import (
    DOMAIN_COLORS,  # noqa: F401
    VERSION_WORDS,  # noqa: F401
    ASRP_OT_load_playback,
    ASRP_OT_load_run_folder,
    ASRP_OT_remove_result,
    ASRP_OT_set_layer,
    ASRP_OT_show_result,
    add_run_folder,  # noqa: F401
    build_playback_object,  # noqa: F401
    check_point_cache,  # noqa: F401
    hide_object,  # noqa: F401
    is_live,  # noqa: F401
    playback_cache,  # noqa: F401
    read_manifest,  # noqa: F401
    remove_entry,  # noqa: F401
    result_groups,  # noqa: F401
    show_entry,  # noqa: F401
    shown_entry,  # noqa: F401
)
from .project import (
    ASRP_OT_check_backend,
    ASRP_OT_choose_project,
    ASRP_OT_choose_ziva,
    ASRP_Preferences,
    preference_project,
    preferences,  # noqa: F401
    save_preferences,  # noqa: F401
    set_project_preference,  # noqa: F401
    set_ziva_preference,  # noqa: F401
    ziva_folder,  # noqa: F401
)
from .properties import (
    ASRP_AssetObject,
    ASRP_Motion,
    ASRP_Result,
    register_properties,
    unregister_properties,
)
from .run import (
    LOADED_AT,  # noqa: F401
    RUN_AGAIN_S,  # noqa: F401
    SESSION,
    TICK_S,  # noqa: F401
    ASRP_OT_cancel_run,
    ASRP_OT_pick_motion,
    ASRP_OT_run,
    ASRP_OT_run_motion,
    ensure_timer,  # noqa: F401
    on_load_post,
    tick,
)
from .scene_edits import ASRP_OT_apply_edits, ASRP_PT_edit  # noqa: F401
from .scene_operators import (
    ASRP_OT_check_setup,
    ASRP_OT_clear_highlight,
    ASRP_OT_highlight,
    ASRP_OT_open_asset,
    ASRP_OT_open_scene,
    asset_open,  # noqa: F401
)
from .session import (  # noqa: F401
    ENDED,
    EXIT_WAIT_S,
    RunSession,
    core_command,
    core_project,
    project_problem,
    register_exit_handler,
)

classes = (ASRP_Preferences, loading.ASRP_OT_load_result_manifest, ASRP_OT_choose_project, ASRP_OT_choose_ziva, ASRP_OT_compare, ASRP_OT_check_backend, ASRP_OT_load_playback, ASRP_Result, ASRP_Motion,
           ASRP_AssetObject, ASRP_OT_run, ASRP_OT_open_asset, ASRP_OT_open_scene, ASRP_OT_pick_motion, ASRP_OT_run_motion, ASRP_OT_set_layer,
           ASRP_OT_attach_result, ASRP_OT_cancel_run, ASRP_OT_load_run_folder, ASRP_OT_show_result, ASRP_OT_remove_result,
           ASRP_OT_highlight, ASRP_OT_clear_highlight, ASRP_OT_check_setup,
           ASRP_PT_main, ASRP_PT_asset, ASRP_PT_asset_details, ASRP_PT_setup, ASRP_PT_motion, ASRP_PT_run, ASRP_PT_results, ASRP_PT_results_source, ASRP_PT_compare, ASRP_PT_checks, ASRP_PT_advanced,
           ASRP_PT_run_files, *scene_edits.CLASSES)
_exit_handler = None


def register():
    for cls in classes:
        bpy.utils.register_class(cls)
    scene_edits.register()
    register_properties()
    global _exit_handler
    session.preference_project = preference_project
    if on_load_post not in bpy.app.handlers.load_post:
        bpy.app.handlers.load_post.append(on_load_post)
    blend_ref.register()  # the save handlers and the File reference panel
    _exit_handler = register_exit_handler(SESSION, job_owner.forget_all)


def unregister():
    global _exit_handler
    if bpy.app.timers.is_registered(tick):
        bpy.app.timers.unregister(tick)
    if bpy.app.timers.is_registered(compare_tick):
        bpy.app.timers.unregister(compare_tick)
    compare.SESSION.close()
    compare.unregister_handlers()
    if on_load_post in bpy.app.handlers.load_post:
        bpy.app.handlers.load_post.remove(on_load_post)
    blend_ref.unregister()
    scene_edits.unregister()
    # Blender's exit calls unregister() for an installed add-on before Python shuts down, so the run is stopped here:
    # cancel file, wait at most EXIT_WAIT_S for the core to stop FEBio, then kill the tree. atexit is only the fallback.
    SESSION.close(wait=EXIT_WAIT_S)
    job_owner.unregister()  # only now: the child is closed before its request file is forgotten
    if _exit_handler is not None:
        atexit.unregister(_exit_handler)
        _exit_handler = None
    S = bpy.types.Scene
    session.preference_project = lambda: ""
    unregister_properties(S)
    for cls in reversed(classes):
        bpy.utils.unregister_class(cls)
