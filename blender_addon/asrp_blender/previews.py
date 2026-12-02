"""What marks a mesh as the preview of an old stand-alone playback package (spec section 5.2 item 3, section 6): an extra mark
on the datablock, `asrp_bundle_id`, the package's own id. A preview is not an object of the open scene: Open leaves it alone,
a result's clean-up does not touch its marks, and no scene object is ever given this mark. No import of the rest of the add-on."""

from . import scene_view

MARK_BUNDLE = "asrp_bundle_id"
BUNDLE_OBJECT, BUNDLE_SURFACE = "bundle.object", "bundle.surface"  # ids valid only inside one package (spec 5.2 item 3)


def is_preview(obj) -> bool:
    return obj is not None and obj.type == "MESH" and obj.data is not None and obj.data.get(MARK_BUNDLE) is not None


def previews_of(scene, bundle_id: str) -> list:
    """The meshes of this Blender Scene (and only this one) that are the preview of the package `bundle_id`."""
    return [o for o in scene.objects if is_preview(o) and o.data.get(MARK_BUNDLE) == bundle_id]


def scene_meshes(scene) -> list:
    """The marked meshes of the open scene: every marked mesh of this Blender Scene except package previews."""
    return [o for o in scene_view.marked_meshes(scene) if not is_preview(o)]
