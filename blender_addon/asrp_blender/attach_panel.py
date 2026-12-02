"""The panel side of attaching a result: the Attach result operator, the layer buttons and source lines the Results panel
draws for an attached result, and the revisions sub-panel. The checks and the change itself are in cache_binding.py; this
module only calls it (and takes `SESSION` and `wrapped` from the add-on's entry module when it draws, which is loaded by then)."""

import json
import subprocess
import sys
from pathlib import Path

import bpy

from . import asset, cache_binding


def attached_selection(scene):
    """The result attached through `asrp.attach_result` (the dict `cache_binding.prepare` made), or None."""
    try:
        sel = json.loads(scene.asrp_attached) if scene.asrp_attached and _entry().asset_open(scene) else None
    except ValueError:
        return None
    keys = ("results", "revision", "object_id", "surface_id", "layer", "layers", "order_scope", "first", "count")
    return sel if isinstance(sel, dict) and all(k in sel for k in keys) else None


def from_other_revision(scene, sel) -> bool:
    try:
        return sel["revision"] != asset.open_binding(scene)["revision"]
    except ValueError:
        return False




def draw_attached(context, layout, scene, sel) -> None:
    """The layer buttons of the attached result (one press re-attaches that layer, through every check), where it
    comes from, and which revision it was made on when that is not the open one."""
    for layer in ("physics", "final"):
        if layer not in sel["layers"]:
            continue
        on = sel["layer"] == layer
        op = layout.operator(ASRP_OT_attach_result.bl_idname, text=asset.LAYER_WORDS[layer], depress=on,
                             icon="HIDE_OFF" if on else "HIDE_ON")
        op.results, op.object_id, op.surface_id, op.layer = sel["results"], sel["object_id"], sel["surface_id"], layer
    path = Path(sel["results"])
    other = from_other_revision(scene, sel)
    if other or sel["order_scope"] != "archived_reference":  # the common case (a run of the open scene) is named by the Checks panel
        _wrapped(context, layout, f"Result: {path.parent.name if path.name.casefold() == 'results.json' else path.name}", small=True)
    if other:  # the order of two revisions is not known here: "another", not "earlier"
        _wrapped(context, layout, "Result from another revision", "INFO")
        _wrapped(context, layout, f"Made on revision {sel['revision'][:8]}", small=True)
    if sel["order_scope"] != "archived_reference":
        _wrapped(context, layout, f"Row order: {sel['order_scope']}", "INFO", small=True)
    for note in cache_binding.last_notes(scene):  # a bone the last attach left at rest, one line each
        _wrapped(context, layout, note, "INFO", small=True)


class ASRP_OT_attach_result(bpy.types.Operator):
    bl_idname = "asrp.attach_result"
    bl_label = "Attach result"
    bl_description = ("Play one layer of a result on the surface it was made for. The cache, the surface and the mesh are checked "
                      "first; when a check fails nothing changes")
    bl_options = {"UNDO"}

    results: bpy.props.StringProperty()  # a results.json or an old run folder: handed to the core as it is
    object_id: bpy.props.StringProperty()
    surface_id: bpy.props.StringProperty()
    layer: bpy.props.StringProperty()  # "physics" or "final"

    def execute(self, context):
        if _entry().SESSION.running:
            self.report({"ERROR"}, "A run is in progress. Wait for it or cancel it first.")
            return {"CANCELLED"}
        path = bpy.path.abspath(self.results) if self.results.startswith("//") else self.results
        if not path:
            self.report({"ERROR"}, "Choose the results to attach first")
            return {"CANCELLED"}
        try:
            plan = cache_binding.attach(context, path, self.object_id, self.surface_id, self.layer)
        except (ValueError, OSError, RuntimeError, KeyError, subprocess.TimeoutExpired) as exc:
            self.report({"ERROR"}, str(exc))
            return {"CANCELLED"}
        self.report({"INFO"}, f"Attached the {self.layer} layer of {self.object_id}" + "".join(f". {n}" for n in plan.notes))
        return {"FINISHED"}


class ASRP_PT_results_source(bpy.types.Panel):
    """The two full revision digests of an attached result that was made on another revision (fields to copy)."""
    bl_label = "Revisions"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "ASRP"
    bl_parent_id = "ASRP_PT_results"
    bl_options = {"DEFAULT_CLOSED"}

    @classmethod
    def poll(cls, context):
        sel = attached_selection(context.scene)
        return sel is not None and from_other_revision(context.scene, sel)

    def draw(self, context):
        layout, scene = self.layout, context.scene
        sel = attached_selection(scene)
        if sel is None or not from_other_revision(scene, sel):
            return
        layout.label(text="Result made on:")
        layout.prop(scene, "asrp_source_result", text="")
        layout.label(text="Scene open now:")
        layout.prop(scene, "asrp_source_open", text="")


def _wrapped(*args, **kwargs):
    return _entry().wrapped(*args, **kwargs)

def _entry():
    return sys.modules[__package__]  # the package itself, loaded by the time anything here runs
