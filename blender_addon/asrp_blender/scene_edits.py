"""Physics setup > Edit parameters: change a parameter or a label of the open scene, publish the edit as a child revision, and move
only this Blender file's binding to it (spec sections 3, 6 and 7; rulings 37 to 39, 60 to 62 and 80 to 84).

What the panel holds. The fields (`edit_fields.py`) are made from a verified view when the Scene is bound (`asset.bind_view`), never
while a panel draws: the panel only shows them and starts nothing, writes nothing and arms no timer. A Scene with no fields (none
opened, or its scene could not be verified after a load) draws no edit control and Apply refuses there.

What Apply does (`asrp.apply_edits`). Everything that can fail comes first: the fields' numbers are read (ASCII digits only), ONE
patch is built from the fields that differ from the view's (a value that is only the float32 of the view's counts as unchanged;
with nothing different nothing is started), the instances of the open scene are verified and found not to be shared with another
Blender Scene or another object's mesh. The patch goes to `asrp scene edit R --store S --expect-store-id U`; the core judges the
values and the labels and publishes the child or nothing. The answer is checked against what was asked. Only then is the host looked
at again: when the document, the binding or the revision of this Scene is not what it was when the edit started, the child stays in
the store, the file is not moved to it and the refusal says conflict. Then the move to the child is planned (the instances, the
rows, the fields' contents are read and checked; nothing is written) and only after that written: the marks of the meshes, the names
of the renamed objects, the rows and the fields (`asset.bind_view`) and the reference. A number that changed clears the shown result;
a rename keeps it after it is verified again, as the very last step: whatever that raises, the result is cleared and a note says
so. The file is marked changed whenever anything was written (it reaches disk only through Blender's own Save).
"""

import json
import math
import re
import struct
import subprocess
import sys
import tempfile
from pathlib import Path

import bpy

from . import asset, attach_panel, blend_ref, cache_binding, edit_fields, scene_view
from .edit_fields import SCENE_OWNER, short_name

PATCH_FORMAT = "asrp-scene-patch/1"
MATERIAL = "material."
NUMERIC_OPS = ("set_material", "set_mass_damping")
NUMBER = re.compile(r"[+-]?(?:[0-9]+\.?[0-9]*|\.[0-9]+)(?:[eE][+-]?[0-9]+)?")


class EditRefused(ValueError):
    """The apply was refused or could not be finished; the message says why, in English. Nothing of the host was changed unless
    the message says the edit was published."""


def _entry():
    return sys.modules[__package__]  # the package itself, loaded by the time anything here runs


def has_fields(scene) -> bool:
    return edit_fields.made_here(scene) and bool(scene.asrp_edit_token) and (len(scene.asrp_edit_params) > 0 or len(scene.asrp_edit_labels) > 0)


def changed_fields(scene) -> bool:
    return any(i.text != i.base for i in scene.asrp_edit_params) or any(i.text != i.base for i in scene.asrp_edit_labels)


# --- the patch --------------------------------------------------------------------------------------------------------------


def float32(x: float):
    try:
        return struct.unpack("<f", struct.pack("<f", x))[0]
    except (OverflowError, struct.error):
        return None


def parse_number(text: str, what: str) -> float:
    """A number as a researcher types it: ASCII digits with an optional sign, decimal point and exponent, spaces around it ignored.
    Whatever else `float()` would take (`1_6e-2`, full-width digits, `inf`, `nan`) is refused, and so is an empty field."""
    body = text.strip(" ")
    if NUMBER.fullmatch(body) is None:
        raise EditRefused(f"{what}: {text!r} is not a number (digits, a sign, a decimal point and an exponent only)")
    x = float(body)
    if not math.isfinite(x):
        raise EditRefused(f"{what}: {text!r} is not a finite number")
    return x


def numeric_op(owner: str, field: str, value: float) -> dict:
    if field.startswith(MATERIAL):
        return {"op": "set_material", "id": owner, "field": field[len(MATERIAL):], "value": value}
    if (owner, field) == (SCENE_OWNER, "solver.damping"):
        return {"op": "set_mass_damping", "value": value}
    raise EditRefused(f"{owner} {field} cannot be edited here")


def build_ops(params: list, labels: list) -> list:
    """The ops of the fields that differ from the view: (owner, field, text, base) per parameter, (id, text, base) per label. A
    field that was not touched is not read at all; a typed one that is not a number is refused, naming the field."""
    ops = []
    for owner, field, text, base in params:
        if text == base:
            continue
        new, old = parse_number(text, f"{short_name(field)} of {owner}"), float(base)
        if new != old and new != float32(old):  # a value that is only the float32 of the view's is the view's
            ops.append(numeric_op(owner, field, new))
    for entity, text, base in labels:
        if text != base:
            ops.append({"op": "rename", "id": entity, "display_name": text})
    return ops


def host_state(scene) -> dict:
    """What an edit must find again when its answer arrives: the document, the binding, the store and the revision. EditRefused
    when this Scene has no verified scene to edit (no fields, no binding, or fields made for another revision)."""
    if not has_fields(scene):
        raise EditRefused("There is nothing to edit here: no scene is open in this Blender Scene, or the scene of this file could "
                          "not be verified. Press Open asset to open it.")
    try:
        binding = asset.open_binding(scene)
        store = asset.open_store(scene)
    except ValueError as exc:
        raise EditRefused(str(exc)) from exc
    ref = blend_ref.parse_ref(scene)
    if ref is None:
        raise EditRefused("This scene is not bound to a published revision. Press Open asset first.")
    if scene.asrp_edit_token != edit_fields.token_of(binding["store_id"], binding["revision"]):
        raise EditRefused("The edit fields are not those of the open revision. Press Open asset again.")
    return {"document": scene.get(blend_ref.PROP_DOC), "binding_id": ref["binding_id"], "store_id": binding["store_id"],
            "revision": binding["revision"], "store": store}


def open_objects(scene, binding: dict) -> dict:
    """{object id: object}: the one verified instance, in this Blender Scene, of every object of the binding that is in it, none of
    them shared with another Blender Scene or with another object's mesh (an edit moves the mark on the mesh). EditRefused when
    one is shared; ValueError when one cannot be verified."""
    objects = {oid: scene_view.verified_instance(scene, oid, binding) for oid in binding["objects"] if scene_view.instances(scene, oid)}
    shared = asset.shared_elsewhere(scene, objects.values(), meshes=True)
    if shared:
        raise EditRefused(f"These objects of the open scene are also used outside this Blender Scene: {'; '.join(shared)}. An edit "
                          "moves the revision mark on their meshes there too. Take them out of the other Scene, or make the mesh "
                          "single-user, then press Apply edits again. Nothing was changed.")
    return objects


def publish(host: dict, ops: list) -> str:
    """`asrp scene edit` of the revision the edit started from; the new revision, after the answer was checked against the ask."""
    patch = json.dumps({"format": PATCH_FORMAT, "ops": ops}, ensure_ascii=False, allow_nan=False)
    with tempfile.TemporaryDirectory(prefix="asrp_edit_") as folder:
        path = Path(folder) / "patch.json"
        path.write_text(patch, encoding="utf-8", newline="\n")
        out = scene_view.run_core_json("scene", "edit", host["revision"], "--store", host["store"], "--expect-store-id",
                                       host["store_id"], "--patch", str(path))
    if out.get("store_id") != host["store_id"] or out.get("parent_revision") != host["revision"]:
        raise EditRefused("The core answered for another store or another parent revision than the edit asked for, "
                          "so nothing was moved.")
    if not cache_binding.is_hex64(out.get("revision")):
        raise EditRefused("The core did not name the revision it made, so nothing was moved.")
    return out["revision"]


# --- moving the file to the child -----------------------------------------------------------------------------------------


def plan_move(scene, view: dict, numeric: bool) -> dict:
    """Everything the move to the child needs, read and checked; nothing is written. ValueError (EditRefused) when anything does
    not fit: the file then stays on the parent."""
    binding = asset.open_binding(scene)
    objects = open_objects(scene, binding)
    read = asset.read_view(view)
    if {k: v for k, v in read["rows"]["binding"].items() if k != "revision"} != {k: v for k, v in binding.items() if k != "revision"}:
        raise EditRefused("The child's surfaces are not the ones this scene shows.")
    ref = blend_ref.parse_ref(scene)
    if ref is None:
        raise EditRefused("This scene is not bound to a published revision any more.")
    selection = None if numeric else attach_panel.attached_selection(scene)
    return {"objects": objects, "read": read, "ref": ref, "selection": selection,
            "labels": {o["id"]: o["display_name"] for o in view["objects"]}}


def write_move(context, scene, host: dict, child: str, view: dict, plan: dict, renamed: set, numeric: bool, notes: list) -> None:
    """Everything of this Blender Scene that names a revision, moved from the parent to the child: writes only (see `plan_move`),
    and the shown result of a rename-only edit verified again as the last step."""
    objects = plan["objects"]
    for obj in objects.values():
        obj.data[scene_view.MARK_REVISION] = child
    for oid in renamed & set(objects):
        objects[oid].name = f"{asset.ASSET_PREFIX}{plan['labels'][oid]}"  # the name Open gives (Blender may suffix or cut it)
        objects[oid].data.name = objects[oid].name
    asset.bind_view(scene, view, host["store"], plan["read"])
    scene[blend_ref.PROP_REF] = blend_ref.dumps_ref({**plan["ref"], "revision": child, **({"selection": None} if numeric else {})})
    selection = plan["selection"]
    if numeric:
        asset.clear_result(scene)  # no session or state exists in this version: the shown result and its selection are what is cleared
    elif selection is not None and selection.get("subject_kind") != "legacy_bundle":
        try:
            cache_binding.attach(context, selection["results"], selection["object_id"], selection["surface_id"], selection["layer"])
        except Exception as exc:  # noqa: BLE001  whatever the check raises, the result is not shown and the move stands
            asset.clear_result(scene)
            notes.append(f"The shown result was not kept: {exc}")


def mark_changed(notes: list) -> None:
    """A change of custom properties alone does not mark the file as changed (measured), an undo step does."""
    try:
        bpy.ops.ed.undo_push(message="Edit parameters")
    except RuntimeError as exc:
        notes.append(f"The file could not be marked as changed, so save it by hand ({exc})")


class ASRP_OT_apply_edits(bpy.types.Operator):
    bl_idname = "asrp.apply_edits"
    bl_label = "Apply edits"
    bl_description = ("Publish the changed parameters and labels as one new revision of the scene (`asrp scene edit`) and move "
                      "this file to it. Other files keep the revision they have. The file is marked changed: save it to keep it")

    def execute(self, context):
        scene = context.scene
        notes: list = []
        try:
            if _entry().SESSION.running:
                raise EditRefused("A run is in progress. Wait for it or cancel it first.")
            host = host_state(scene)
            ops = build_ops([(i.owner_id, i.field, i.text, i.base) for i in scene.asrp_edit_params],
                            [(i.entity_id, i.text, i.base) for i in scene.asrp_edit_labels])
            if not ops:
                self.report({"INFO"}, "Nothing was changed")
                return {"CANCELLED"}
            open_objects(scene, asset.open_binding(scene))  # a mesh that cannot be moved is found before anything is published
            renamed = {o["id"] for o in ops if o["op"] == "rename"}
            numeric = any(o["op"] in NUMERIC_OPS for o in ops)
            child = publish(host, ops)  # the objects of the scene are not held across this call: it may change the scene
            try:
                view = scene_view.inspect(host["store"], child, host["store_id"])
            except (ValueError, OSError, RuntimeError, subprocess.TimeoutExpired) as exc:
                raise EditRefused(f"The edit was published as revision {child[:8]}, but it could not be read, so this file "
                                  f"was not moved: {exc}") from exc
            try:
                now = host_state(scene)
            except EditRefused:
                now = None
            if now != host:
                raise EditRefused(f"conflict: this file changed while the edit was being published, so it was not moved. "
                                  f"The new revision {child[:8]} is in the store.")
            try:
                plan = plan_move(scene, view, numeric)
            except (ValueError, OSError, RuntimeError, KeyError, TypeError) as exc:
                raise EditRefused(f"The edit was published as revision {child[:8]}, but this file was not moved: {exc}") from exc
            try:
                write_move(context, scene, host, child, view, plan, renamed, numeric, notes)
            finally:
                mark_changed(notes)  # whatever was written, the file is changed
        except (ValueError, OSError, RuntimeError, subprocess.TimeoutExpired) as exc:
            self.report({"ERROR"}, str(exc))
            return {"CANCELLED"}
        counts = [f"{n} {w}" for n, w in ((sum(o['op'] in NUMERIC_OPS for o in ops), "values"), (len(renamed), "labels")) if n]
        self.report({"WARNING"} if notes else {"INFO"}, f"Edited {' and '.join(counts)}: revision {child[:8]}. Save the file to keep it."
                    + "".join(f" {n}" for n in notes))
        return {"FINISHED"}


# --- the panel ------------------------------------------------------------------------------------------------------------


def source_line(item) -> str:
    return f"{item.source}: {item.note}" if item.note else item.source


def draw_controls(context, layout) -> None:
    """Shows the fields that exist. It starts nothing, writes nothing and arms no timer."""
    scene = context.scene
    wrapped = _entry().wrapped
    if not has_fields(scene):
        return
    row = layout.row()
    row.enabled = changed_fields(scene) and not _entry().SESSION.running
    row.operator(ASRP_OT_apply_edits.bl_idname, text="Apply edits", icon="CHECKMARK")
    owner = None
    for item in scene.asrp_edit_params:
        col = layout.column(align=True)
        if item.owner_id != owner:
            owner = item.owner_id
            wrapped(context, col, item.owner_name)
        col.prop(item, "text", text=item.title)
        wrapped(context, col, source_line(item), small=True)
    layout.label(text="Labels")
    for item in scene.asrp_edit_labels:
        col = layout.column(align=True)
        wrapped(context, col, item.entity_id, small=True)
        col.prop(item, "text", text="")


class ASRP_PT_edit(bpy.types.Panel):
    """The edit fields, in a child of Physics setup that is closed by default (so the default layout does not grow)."""
    bl_label = "Edit parameters"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "ASRP"
    bl_parent_id = "ASRP_PT_setup"
    bl_options = {"DEFAULT_CLOSED"}

    @classmethod
    def poll(cls, context):
        return has_fields(context.scene)

    def draw(self, context):
        draw_controls(context, self.layout)


CLASSES = (*edit_fields.CLASSES, ASRP_OT_apply_edits, ASRP_PT_edit)


def register() -> None:
    edit_fields.register()


def unregister() -> None:
    edit_fields.unregister()
