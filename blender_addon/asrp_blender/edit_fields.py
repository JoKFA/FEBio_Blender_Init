"""The fields of Physics setup > Edit parameters: what a researcher types before Apply (rulings 60 and 81).

One text field per editable parameter of the open revision (the view's `editable` flags decide which, not a list here) and one
per label (object, attachment, driver), each next to the value the view has (`base`). They live on the Blender Scene.

They are made from a verified view, by `asset.bind_view`, at the places that already hold one (Open scene, Open asset, the
verification of a loaded file, the end of an Apply; ticket 014's Locate store will call the same function). Nothing here is
made while a panel draws, and no view is kept in memory: a typed value that was not applied is dropped when the Scene is bound
again, and when a file is loaded every Scene's fields are emptied before any Scene is verified (`blend_ref.on_load`).

`read` takes everything it needs from the view and changes nothing, so a view that cannot be read is found before anything of
the Scene is touched; `make` only writes.
"""

import bpy

SCENE_OWNER = "scene"
_MADE: set = set()  # scene.session_uid of the Scenes `make` filled in this session since the last load (a Scene's uid survives undo)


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


def token_of(store_id: str, revision: str) -> str:
    return f"{store_id}|{revision}"


def short_name(field: str) -> str:
    """"E" for material.E_mpa, "density" for material.density_t_per_mm3: the first word of the field's last part."""
    return field.rsplit(".", 1)[-1].split("_")[0]


SUPERSCRIPTS = str.maketrans("⁰¹²³⁴⁵⁶⁷⁸⁹⁻", "0123456789-")


def plain_unit(unit: str) -> str:
    """A unit as the panel draws it: superscript digits and the superscript minus written plainly ("s-1", "mm3")."""
    return unit.translate(SUPERSCRIPTS)


def number_text(value) -> str:
    return repr(float(value))


def read(view: dict) -> dict:
    """The fields of this view as plain data: {"token", "params": [...], "labels": [...]}. KeyError, TypeError or ValueError
    when the view is not what the core promises; nothing is changed."""
    names = {o["id"]: o["display_name"] for key in ("objects", "attachments", "drivers") for o in view[key]}
    names[SCENE_OWNER] = "Scene"
    params = []
    for p in view["parameters"]:
        value = p.get("value")
        if p.get("editable") is not True or isinstance(value, bool) or not isinstance(value, (int, float)):
            continue
        unit = p.get("unit")
        text = number_text(value)
        params.append({"owner_id": p["owner_id"], "field": p["field"], "text": text, "base": text,
                       "title": short_name(p["field"]) + (f" ({plain_unit(str(unit))})" if unit and unit != "1" else ""),
                       "owner_name": names.get(p["owner_id"], p["owner_id"]),
                       "source": str(p.get("source") or ""), "note": str(p.get("note") or "")})
    labels = [{"entity_id": o["id"], "text": o["display_name"], "base": o["display_name"]}
              for key in ("objects", "attachments", "drivers") for o in view[key]]
    return {"token": token_of(view["store_id"], view["revision"]), "params": params, "labels": labels}


def make(scene, fields: dict) -> None:
    """Replace the fields of this Blender Scene by what `read` made."""
    clear(scene)
    for p in fields["params"]:
        item = scene.asrp_edit_params.add()
        for key, value in p.items():
            setattr(item, key, value)
    for entry in fields["labels"]:
        item = scene.asrp_edit_labels.add()
        for key, value in entry.items():
            setattr(item, key, value)
    scene.asrp_edit_token = fields["token"]
    _MADE.add(scene.session_uid)


def made_here(scene) -> bool:
    """True when this session bound a verified view to this Scene (and made its fields) since the last file load. Fields that came
    any other way (a copied or appended Scene, the add-on enabled on an open file) are not this session's and are never used."""
    return scene.session_uid in _MADE


def forget_all() -> None:
    _MADE.clear()


def clear(scene) -> None:
    """No fields: the Scene has no verified view to edit."""
    scene.asrp_edit_params.clear()
    scene.asrp_edit_labels.clear()
    scene.asrp_edit_token = ""
    _MADE.discard(scene.session_uid)


CLASSES = (ASRP_EditParam, ASRP_EditLabel)


def register() -> None:
    S = bpy.types.Scene
    S.asrp_edit_params = bpy.props.CollectionProperty(type=ASRP_EditParam)
    S.asrp_edit_labels = bpy.props.CollectionProperty(type=ASRP_EditLabel)
    S.asrp_edit_token = bpy.props.StringProperty(description="The revision (store|revision) the edit fields were made from")


def unregister() -> None:
    forget_all()  # the memory of the Scenes bound belongs to this registration
    for name in ("asrp_edit_token", "asrp_edit_labels", "asrp_edit_params"):
        delattr(bpy.types.Scene, name)
