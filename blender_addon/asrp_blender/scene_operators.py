import subprocess
import sys
from pathlib import Path

import bpy

from . import asset, blend_ref, job_owner, scene_view

# Scene operators use the same replaceable run session as the package.
_package = sys.modules[__package__]


def asset_open(scene) -> bool:
    try:
        asset.asset_objects(scene)
        return True
    except ValueError:
        return False


class ASRP_OT_open_asset(bpy.types.Operator):
    bl_idname = "asrp.open_asset"
    bl_label = "Open asset"
    bl_description = ("Import the lab export (`asrp import-asset`) and show skull, jaw, upper teeth, lower teeth and lips "
                      "as five objects. The window waits while it imports")

    def execute(self, context):
        if _package.SESSION.running:
            self.report({"ERROR"}, "A run is in progress. Wait for it or cancel it first.")
            return {"CANCELLED"}
        try:
            made = asset.open_asset(context)
            context.scene.asrp_asset_export = str(asset.export_folder())
        except (ValueError, OSError, RuntimeError, subprocess.TimeoutExpired) as exc:
            self.report({"ERROR"}, str(exc))
            return {"CANCELLED"}
        job_owner.started(context.scene)  # a new Open: its job notes go
        _package.SESSION.reset()  # the asset is new: "Complete" of a run on the asset before it is not this asset's status
        blend_ref.on_open(context.scene)
        hidden = context.scene.asrp_asset_hidden
        self.report({"INFO"}, f"Opened {len(made)} objects: {', '.join(scene_view.legacy_key(o) for o in made)}" + (f"; hid {hidden}" if hidden else ""))
        return {"FINISHED"}


class ASRP_OT_open_scene(bpy.types.Operator):
    bl_idname = "asrp.open_scene"
    bl_label = "Open scene"
    bl_description = ("Open a published revision of a scene store (`asrp scene inspect`), or import a v1 scene folder into the store "
                      "first (`asrp scene import-v1`). The meshes are built from the view the core prints")

    source: bpy.props.StringProperty(subtype="DIR_PATH")  # a v1 scene folder to import first; empty to open a published revision
    store: bpy.props.StringProperty(subtype="DIR_PATH")
    revision: bpy.props.StringProperty()
    store_id: bpy.props.StringProperty()  # the id the store must have: a revision is never opened from an unexpected store

    def execute(self, context):
        if _package.SESSION.running:
            self.report({"ERROR"}, "A run is in progress. Wait for it or cancel it first.")
            return {"CANCELLED"}
        path = lambda text: bpy.path.abspath(text) if text.startswith("//") else text  # noqa: E731  only a Blender-relative path changes
        try:
            made = asset.open_scene(context, path(self.store), self.revision.strip(), self.store_id.strip(), path(self.source))
        except (ValueError, OSError, RuntimeError, subprocess.TimeoutExpired) as exc:
            self.report({"ERROR"}, str(exc))
            return {"CANCELLED"}
        job_owner.started(context.scene)  # a new Open: its job notes go
        _package.SESSION.reset()  # the scene is new: the status of a run on the one before it is not this scene's
        blend_ref.on_open(context.scene)
        hidden = context.scene.asrp_asset_hidden
        self.report({"INFO"}, f"Opened {len(made)} objects: {', '.join(scene_view.legacy_key(o) for o in made)}" + (f"; hid {hidden}" if hidden else ""))
        return {"FINISHED"}


class ASRP_OT_highlight(bpy.types.Operator):
    bl_idname = "asrp.highlight"
    bl_label = "Highlight"
    bl_description = ("Show this row in the 3D view: a tissue or bone is selected and made active, an attachment colours its "
                      "vertices on the lips. A result on the asset is not touched")

    kind: bpy.props.StringProperty()  # "part" (a tissue or a bone) or "attachment"
    target: bpy.props.StringProperty()  # the id of the object ("bone.jaw") or of the attachment ("attachment.lips_to_jaw")

    def execute(self, context):
        scene = context.scene
        try:
            if self.kind == "part":
                asset.select_part(context, asset.part_object(scene, self.target))  # found by its marks, never by its name
            elif self.kind == "attachment":
                asset.highlight_attachment(context, self.target)
            else:
                raise ValueError(f"Cannot highlight a {self.kind!r}")
        except (ValueError, RuntimeError, OSError, KeyError) as exc:
            self.report({"ERROR"}, str(exc))
            return {"CANCELLED"}
        return {"FINISHED"}


class ASRP_OT_clear_highlight(bpy.types.Operator):
    bl_idname = "asrp.clear_highlight"
    bl_label = "Clear highlight"
    bl_description = "Put the 3D view back as it was before an attachment was highlighted"

    def execute(self, context):
        asset.clear_highlight(context)
        return {"FINISHED"}


class ASRP_OT_check_setup(bpy.types.Operator):
    bl_idname = "asrp.check_setup"
    bl_label = "Check setup"
    bl_description = "Run `asrp check` on the asset's scene file and say in plain words what it found"

    def execute(self, context):
        scene = context.scene
        if not asset_open(scene) or not Path(scene.asrp_asset_scene).is_file():
            self.report({"ERROR"}, "Open the asset first")
            return {"CANCELLED"}
        try:
            scene.asrp_setup_check = asset.run_setup_check(scene)
        except (ValueError, RuntimeError, OSError, subprocess.TimeoutExpired) as exc:
            scene.asrp_setup_check = f"Setup check: could not be run. {exc}"
        return {"FINISHED"}
