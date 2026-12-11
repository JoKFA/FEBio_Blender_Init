"""ASRP Blender add-on: UI only. All solver work runs in asrp_core, as a subprocess."""

import bpy

from . import loading

classes = (loading.ASRP_Preferences, loading.ASRP_OT_check_backend, loading.ASRP_OT_load_result_manifest)


def register():
    for cls in classes:
        bpy.utils.register_class(cls)
    bpy.types.WindowManager.asrp_status = bpy.props.StringProperty()
    bpy.types.TOPBAR_MT_file_import.append(loading.menu_import)


def unregister():
    bpy.types.TOPBAR_MT_file_import.remove(loading.menu_import)
    del bpy.types.WindowManager.asrp_status
    for cls in reversed(classes):
        bpy.utils.unregister_class(cls)
