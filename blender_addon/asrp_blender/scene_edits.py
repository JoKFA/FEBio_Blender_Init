"""Physics setup > Edit parameters: change a parameter or a label of the open scene, publish the edit as a child revision, and move
only this Blender file's binding to it (spec sections 3, 6 and 7; rulings 37 to 39 and 60 to 62).

What the panel holds. One text field per editable parameter of the open revision (the view's `editable` flags decide which, not a
list here) and one per label (object, attachment, driver), each next to the value the view has (`base`). They are made from the
view `asrp scene inspect` prints, once per binding, when Physics setup is drawn; they live on the Blender Scene, so a typed value
is kept with the file like any other panel field and is dropped when the binding moves to another revision.

What Apply does (`asrp.apply_edits`). It builds ONE patch from the fields whose number differs from the view's (a value that is
only the float32 of the view's counts as unchanged) and the labels whose text differs; with nothing different it starts nothing.
The patch goes to `asrp scene edit R --store S --expect-store-id U`; the core judges the values and the labels and publishes the
child or nothing. The answer is checked against what was asked (store, parent). Only then is the host looked at again: when the
document, the binding or the revision of this Scene is not what it was when the edit started, the child stays in the store, the
file is not moved to it and the refusal says conflict. Otherwise the marks of the Scene's meshes, its Physics setup rows, its
reference and the object names of the renamed labels move to the child, and the file is marked changed (it reaches disk only
through Blender's own Save). A number that changed clears the shown result; a rename keeps it after it is verified again.
"""

import json
import math
import struct
import subprocess
import sys
import tempfile
from pathlib import Path

import bpy

from . import asset, attach_panel, blend_ref, cache_binding, scene_view

PATCH_FORMAT = "asrp-scene-patch/1"
MATERIAL = "material."
NUMERIC_OPS = ("set_material", "set_mass_damping")
SCENE_OWNER = "scene"


class EditRefused(ValueError):
    """The apply was refused or could not be finished; the message says why, in English. Nothing of the host was changed unless
    the message says the edit was published."""


def _entry():
    return sys.modules[__package__]  # the package itself, loaded by the time anything here runs


# --- the fields -----------------------------------------------------------------------------------------------------------


class ASRP_EditParam(bpy.types.PropertyGroup):
    """The field of one editable parameter: `text` is what the researcher types, `base` the view's value as text."""
    owner_id: bpy.props.StringProperty()
    field: bpy.props.StringProperty()
    text: bpy.props.StringProperty()
    base: bpy.props.StringProperty()
    title: bpy.props.StringProperty()
    owner_name: bpy.props.StringProperty()
    source: bpy.props.StringProperty()
    note: bpy.props.StringProperty()


class ASRP_EditLabel(bpy.types.PropertyGroup):
    """The field of one label: `text` is what the researcher types, `base` the view's display name."""
    entity_id: bpy.props.StringProperty()
    text: bpy.props.StringProperty()
    base: bpy.props.StringProperty()


_VIEWS: dict = {}  # scene.session_uid -> ((store id, revision), view): a revision never changes, so its view is kept
_FAILED: dict = {}  # scene.session_uid -> (token, message): the view could not be read for this binding; not asked again
_LATER: set = set()  # scene.session_uid of the Scenes whose fields a timer will make (a panel may not write while it draws)


def token_of(binding: dict, binding_id: str) -> str:
    return f"{binding['store_id']}|{binding['revision']}|{binding_id}"


def short_name(field: str) -> str:
    """"E" for material.E_mpa, "density" for material.density_t_per_mm3: the first word of the field's last part."""
    return field.rsplit(".", 1)[-1].split("_")[0]


def number_text(value) -> str:
    return repr(float(value))


def populate(scene, view: dict, token: str) -> None:
    """Make the fields of this Scene from the view of its revision."""
    names = {o["id"]: o["display_name"] for key in ("objects", "attachments", "drivers") for o in view[key]}
    names[SCENE_OWNER] = "Scene"
    scene.asrp_edit_params.clear()
    scene.asrp_edit_labels.clear()
    for p in view["parameters"]:
        value = p.get("value")
        if p.get("editable") is not True or isinstance(value, bool) or not isinstance(value, (int, float)):
            continue
        item = scene.asrp_edit_params.add()
        item.owner_id, item.field = p["owner_id"], p["field"]
        item.text = item.base = number_text(value)
        unit = p.get("unit")
        item.title = short_name(p["field"]) + (f" ({unit})" if unit and unit != "1" else "")
        item.owner_name = names.get(p["owner_id"], p["owner_id"])
        item.source, item.note = str(p.get("source") or ""), str(p.get("note") or "")
    for key in ("objects", "attachments", "drivers"):
        for o in view[key]:
            item = scene.asrp_edit_labels.add()
            item.entity_id = o["id"]
            item.text = item.base = o["display_name"]
    scene.asrp_edit_token = token


def view_of(scene, binding: dict, token: str) -> tuple:
    """(view, "") of the binding's revision, from memory or from `asrp scene inspect`; (None, why not) when it cannot be read."""
    uid, key = scene.session_uid, (binding["store_id"], binding["revision"])
    kept = _VIEWS.get(uid)
    if kept is not None and kept[0] == key:
        return kept[1], ""
    failed = _FAILED.get(uid)
    if failed is not None and failed[0] == token:
        return None, failed[1]
    try:
        view = scene_view.inspect(asset.open_store(scene), binding["revision"], binding["store_id"])
    except (ValueError, OSError, RuntimeError, KeyError, subprocess.TimeoutExpired) as exc:
        _FAILED[uid] = (token, f"The scene could not be read for editing: {exc}")
        return None, _FAILED[uid][1]
    _VIEWS[uid] = (key, view)
    return view, ""


def binding_of(scene):
    """(binding, token) of the open scene of this Blender Scene, or None when there is none to edit (the panel above says so)."""
    ref = blend_ref.parse_ref(scene)
    try:
        binding = asset.open_binding(scene)
    except ValueError:
        return None
    return (binding, token_of(binding, ref["binding_id"])) if ref is not None else None


def populate_later(uid: int) -> None:
    """Called by a timer: a panel draws with writes refused, so the fields are made here and the panel is drawn again."""
    _LATER.discard(uid)
    scene = next((s for s in bpy.data.scenes if s.session_uid == uid), None)
    found = binding_of(scene) if scene is not None else None
    if found is None:
        return
    binding, token = found
    view, _why = view_of(scene, binding, token)
    if view is not None:
        populate(scene, view, token)
    _entry().redraw()


def changed_fields(scene) -> bool:
    return any(i.text != i.base for i in scene.asrp_edit_params) or any(i.text != i.base for i in scene.asrp_edit_labels)


# --- the patch --------------------------------------------------------------------------------------------------------------


def float32(x: float):
    try:
        return struct.unpack("<f", struct.pack("<f", x))[0]
    except (OverflowError, struct.error):
        return None


def parse_number(text: str, what: str) -> float:
    try:
        x = float(text)
    except ValueError:
        raise EditRefused(f"{what}: {text!r} is not a number") from None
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
    """The ops of the fields that differ from the view: (owner, field, text, base) per parameter, (id, text, base) per label."""
    ops = []
    for owner, field, text, base in params:
        new, old = parse_number(text, f"{short_name(field)} of {owner}"), float(base)
        if new != old and new != float32(old):  # a value that is only the float32 of the view's is the view's
            ops.append(numeric_op(owner, field, new))
    for entity, text, base in labels:
        if text != base:
            ops.append({"op": "rename", "id": entity, "display_name": text})
    return ops


def host_state(scene) -> dict:
    """What an edit must find again when its answer arrives: the document, the binding, the store and the revision."""
    found = binding_of(scene)
    if found is None:
        raise EditRefused("This scene is not bound to a published revision. Press Open scene first.")
    binding, _token = found
    return {"document": scene.get(blend_ref.PROP_DOC), "binding_id": blend_ref.parse_ref(scene)["binding_id"],
            "store_id": binding["store_id"], "revision": binding["revision"], "store": asset.open_store(scene)}


def host_objects(scene, binding: dict) -> dict:
    """{object id: object}: the one verified instance, in this Blender Scene, of every object of the binding that is in it."""
    return {oid: scene_view.verified_instance(scene, oid, binding) for oid in binding["objects"] if scene_view.instances(scene, oid)}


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


def move_to_child(context, scene, host: dict, child: str, view: dict, renamed: set, numeric: bool) -> list:
    """Everything of this Blender Scene that names a revision, moved from the parent to the child. Returns the notes to tell. The
    view and the objects are read first: nothing is changed unless all of it fits."""
    binding = asset.open_binding(scene)
    objects = host_objects(scene, binding)
    rows = scene_view.setup_rows(view)
    if {k: v for k, v in rows["binding"].items() if k != "revision"} != {k: v for k, v in binding.items() if k != "revision"}:
        raise EditRefused("The child's surfaces are not the ones this scene shows, so nothing was moved.")
    selection = None if numeric else attach_panel.attached_selection(scene)
    ref = blend_ref.parse_ref(scene)
    labels = {o["id"]: o["display_name"] for o in view["objects"]}
    for obj in objects.values():
        obj.data[scene_view.MARK_REVISION] = child
    for oid in renamed & set(objects):
        objects[oid].name = labels[oid]
        objects[oid].data.name = objects[oid].name
    scene.asrp_asset_setup = json.dumps(rows)
    scene.asrp_asset_material, scene.asrp_asset_units = scene_view.material_line(view), scene_view.units_line(view)
    scene[blend_ref.PROP_REF] = blend_ref.dumps_ref({**ref, "revision": child, **({"selection": None} if numeric else {})})
    notes = []
    if numeric:
        asset.clear_result(scene)  # no session or state exists in this version: the shown result and its selection are what is cleared
    elif selection is not None and selection.get("subject_kind") != "legacy_bundle":
        try:
            cache_binding.attach(context, selection["results"], selection["object_id"], selection["surface_id"], selection["layer"])
        except (ValueError, OSError, RuntimeError, KeyError, subprocess.TimeoutExpired) as exc:
            asset.clear_result(scene)
            notes.append(f"The shown result was not kept: {exc}")
    _VIEWS[scene.session_uid] = ((host["store_id"], child), view)
    populate(scene, view, token_of({"store_id": host["store_id"], "revision": child}, host["binding_id"]))
    return notes


class ASRP_OT_apply_edits(bpy.types.Operator):
    bl_idname = "asrp.apply_edits"
    bl_label = "Apply edits"
    bl_description = ("Publish the changed parameters and labels as one new revision of the scene (`asrp scene edit`) and move "
                      "this file to it. Other files keep the revision they have. The file is marked changed: save it to keep it")

    def execute(self, context):
        scene = context.scene
        try:
            if _entry().SESSION.running:
                raise EditRefused("A run is in progress. Wait for it or cancel it first.")
            host = host_state(scene)
            token = token_of(host, host["binding_id"])
            if scene.asrp_edit_token != token:  # the fields were never drawn for this binding: nothing was typed
                self.report({"INFO"}, "Nothing was changed")
                return {"CANCELLED"}
            params = [(i.owner_id, i.field, i.text, i.base) for i in scene.asrp_edit_params]
            labels = [(i.entity_id, i.text, i.base) for i in scene.asrp_edit_labels]
            ops = build_ops(params, labels)
            if not ops:
                self.report({"INFO"}, "Nothing was changed")
                return {"CANCELLED"}
            host_objects(scene, asset.open_binding(scene))  # a mesh that cannot be moved is found before anything is published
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
            notes = move_to_child(context, scene, host, child, view, renamed, numeric)
        except (ValueError, OSError, RuntimeError, subprocess.TimeoutExpired) as exc:
            self.report({"ERROR"}, str(exc))
            return {"CANCELLED"}
        try:
            bpy.ops.ed.undo_push(message="Edit parameters")  # a change of custom properties alone does not mark the file as changed
        except RuntimeError as exc:
            notes.append(f"The file could not be marked as changed, so save it by hand ({exc})")
        counts = [f"{n} {w}" for n, w in ((sum(o['op'] in NUMERIC_OPS for o in ops), "values"), (len(renamed), "labels")) if n]
        self.report({"WARNING"} if notes else {"INFO"}, f"Edited {' and '.join(counts)}: revision {child[:8]}. Save the file to keep it."
                    + "".join(f" {n}" for n in notes))
        return {"FINISHED"}


# --- the panel ------------------------------------------------------------------------------------------------------------


def source_line(item) -> str:
    return f"{item.source}: {item.note}" if item.note else item.source


def draw_controls(context, layout) -> None:
    scene = context.scene
    wrapped = _entry().wrapped
    found = binding_of(scene)
    if found is None:
        return
    binding, token = found
    if scene.asrp_edit_token != token:
        view, why = view_of(scene, binding, token)
        if view is None:
            wrapped(context, layout, why, "ERROR", alert=True)
            return
        try:
            populate(scene, view, token)
        except (AttributeError, RuntimeError):  # a panel may not write while it draws: a timer does it, then the panel is drawn again
            if scene.session_uid not in _LATER:
                _LATER.add(scene.session_uid)
                bpy.app.timers.register(lambda uid=scene.session_uid: populate_later(uid), first_interval=0.0)
            layout.label(text="Reading the scene...")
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
    """The edit fields, inside Physics setup (closed by default, so the default layout does not grow)."""
    bl_label = "Edit parameters"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "ASRP"
    bl_parent_id = "ASRP_PT_setup"

    @classmethod
    def poll(cls, context):
        return binding_of(context.scene) is not None

    def draw(self, context):
        draw_controls(context, self.layout)


CLASSES = (ASRP_EditParam, ASRP_EditLabel, ASRP_OT_apply_edits, ASRP_PT_edit)


def register() -> None:
    S = bpy.types.Scene
    S.asrp_edit_params = bpy.props.CollectionProperty(type=ASRP_EditParam)
    S.asrp_edit_labels = bpy.props.CollectionProperty(type=ASRP_EditLabel)
    S.asrp_edit_token = bpy.props.StringProperty(description="The binding the edit fields were made for")


def unregister() -> None:
    for name in ("asrp_edit_token", "asrp_edit_labels", "asrp_edit_params"):
        delattr(bpy.types.Scene, name)
