"""Publish a child revision from a batch of renames, numeric changes and tissue mesh switches.

The child is made from the parent's verified closure and published through `revision_store.publish`, like any other
revision. Only the declaration (when a number really changes), the entity table (labels) and, for `set_tet_mesh`, the
tissue's switch and generated mesh (scene_tet, ADR-64) differ from the parent.
"""

import math
import unicodedata
from pathlib import Path

from asrp_core import revision_store, scene_view
from asrp_core.revision_store import (
    LABEL_MAX,
    RevisionError,
    canonical,
    strict_json,
    valid_display_name,
)

PATCH_FORMAT = "asrp-scene-patch/1"
OP_KEYS = {
    "rename": {"op", "id", "display_name"},
    "set_material": {"op", "id", "field", "value"},
    "set_mass_damping": {"op", "value"},
    "set_tet_mesh": {"op", "id", "split_openings"},
}


def _invalid(message: str, at=None) -> RevisionError:
    return RevisionError("invalid", message, at)


def _in_range(field: str, value: float) -> bool:
    if field == "nu":
        return 0 <= value < 0.5
    if field == "damping":
        return value >= 0
    return value > 0  # E_mpa and density_t_per_mm3


def _number(value, field: str, at: str):
    """The patch's own value (int stays int), after the checks the old reader's float() would pass."""
    if type(value) not in (int, float):
        raise _invalid("Expected a JSON number", at)
    try:
        as_float = float(value)
    except OverflowError as exc:
        raise _invalid("Number is too large for a float", at) from exc
    if not math.isfinite(as_float) or not _in_range(field, as_float):
        raise _invalid(f"Value out of range for {field}", at)
    return value


def _label(value, at: str) -> str:
    if not valid_display_name(value):
        raise _invalid(f"A display name must be text, not blank, at most {LABEL_MAX} characters, with no "
                       "control, format or separator characters", at)
    return value


def parse_patch(data: bytes) -> tuple[list[dict], str | None]:
    """The patch's ops and note, every shape and range checked before anything is applied."""
    patch = strict_json(data, "patch")
    if not isinstance(patch, dict) or not set(patch) <= {"format", "ops", "note"}:
        raise _invalid("A patch is an object with format, ops and an optional note", "patch")
    if "format" not in patch:
        raise _invalid("Patch has no format", "patch")
    if patch["format"] != PATCH_FORMAT:
        raise RevisionError("unsupported_format", "Expected an asrp-scene-patch/1 patch", "patch", PATCH_FORMAT,
                            patch["format"] if isinstance(patch["format"], str) else None)
    note = patch.get("note")
    if "note" in patch and (not isinstance(note, str)
                            or any(unicodedata.category(c) == "Cc" and c not in "\n\t" for c in note)):
        raise _invalid("note must be text with no control character other than newline and tab", "patch.note")
    ops = patch.get("ops")
    if not isinstance(ops, list) or not ops:
        raise _invalid("ops must be a non-empty array", "patch.ops")
    return ops, note


def edit(root: Path, revision: str, patch: bytes, expected_store_id: str | None = None) -> dict:
    """Publish the child of `revision` that `patch` describes. Nothing is written unless the whole batch is valid."""
    store_id = revision_store.open_store(root, expected_store_id)  # the publish refuses another store at the path
    manifest = revision_store.read_manifest(root, revision)
    ops, note = parse_patch(patch)
    if manifest.get("format_version") == "asrp-scene/2":
        return _edit_v2(root, revision, manifest, ops, note, store_id)
    raise RevisionError("unsupported_format", "Only asrp-scene/2 revisions can be edited",
                        "scene.json#/format_version", "asrp-scene/2", manifest.get("format_version"))


def _edit_v2(root, revision, manifest, ops, note, expected_store_id):
    from types import SimpleNamespace

    from asrp_core import scene_tet, scene_v2

    payloads = dict(scene_v2.verified_blobs(root, manifest))
    switches = []  # set_tet_mesh ops that change a tissue: their meshes are made once every op has passed
    entities = {row["id"]: row for kind in ("objects", "attachments", "drivers") for row in manifest[kind]}
    materials = {row["id"]: row for row in manifest["materials"]}
    references = {}
    for row in manifest["objects"]:
        for identity in row["material_ids"]:
            references[identity] = references.get(identity, 0) + 1
    seen = set()
    for index, op in enumerate(ops):
        at = f"patch.ops[{index}]"
        name = op.get("op") if isinstance(op, dict) else None
        if not isinstance(name, str) or name not in OP_KEYS:
            raise _invalid("Unknown operation", at + ".op")
        if set(op) != OP_KEYS[name]:
            raise _invalid(f"{name} takes exactly the keys {sorted(OP_KEYS[name])}", at)
        for key in ("id", "field"):
            if key in op and not isinstance(op[key], str):
                raise _invalid(f"{key} must be text", at + "." + key)
        target = (name, op.get("id"), op.get("field"))
        if target in seen:
            raise _invalid("The same target is edited twice", at)
        seen.add(target)

        if name == "set_mass_damping":
            param = manifest["solver"].get("damping")
            if param is None:
                raise _invalid("The scene has no solver.damping to edit", "scene.json#/solver/damping")
            field = "damping"
        else:
            row = entities.get(op["id"])
            if row is None:
                raise _invalid("Unknown entity ID", at + ".id")
            if name == "rename":
                row["display_name"] = _label(op["display_name"], at + ".display_name")
                continue
            if name == "set_tet_mesh":  # before the material path: any tissue model, no neo-Hookean needed
                fields = row.get("fields", {})
                if row.get("role") != "tissue" or "tet_size_mm" not in fields or row.get("surface_id") is None:
                    raise _invalid("set_tet_mesh requires a tissue with tet_size_mm and a surface", at + ".id")
                value = op["split_openings"]
                if type(value) is not bool:
                    raise _invalid("split_openings must be true or false", at + ".split_openings")
                current = fields.get("split_openings")
                if current is None or current["value"] is not value:  # the same value changes nothing, as for numbers
                    switches.append((row, value, at + ".id"))
                continue
            ids = row.get("material_ids", [])
            if row.get("role") != "tissue" or len(ids) != 1 or references[ids[0]] != 1:
                raise _invalid("set_material requires a tissue with one unshared material", at + ".id")
            fields = materials[ids[0]]["fields"]
            field = op["field"]
            if (fields["model"]["value"] != "neo-Hookean" or f"material.{field}" not in scene_view.EDITABLE_MATERIAL
                    or field not in fields):
                raise _invalid("Field is not an editable neo-Hookean parameter", at + ".field")
            param = fields[field]
        value = _number(op["value"], field, at + ".value")
        if canonical(value) != canonical(param["value"]):
            param["value"] = value
            source = {"rule": "asrp-scene-patch/1 numeric edit"}
            if source not in param["source"]:
                param["source"].append(source)
            handling = set(param["handling"]) | {"asrp_setting"}
            param["handling"] = [code for code in scene_v2.HANDLING if code in handling]
    targets = [scene_tet.target(root, manifest, payloads, row, value, at, dict(object_id=row["id"]))
               for row, value, at in switches]
    meshes = scene_tet.prepare(root, targets) if targets else []  # before the writer lock; writes nothing
    for mesh in meshes:
        scene_tet.set_switch(mesh.target.obj, mesh.target.split_openings)
        mesh.target.obj["preferred_tet"] = scene_tet.descriptor(mesh)
        payloads.setdefault(mesh.sha256, mesh.data)
    scene_v2.validate(manifest)  # a new revision passes today's import-time checks (ADR-56)
    scene_tet.check_creation(manifest, payloads)
    child = SimpleNamespace(manifest=manifest, blobs=payloads.items, warnings=manifest["warnings"])
    with scene_tet.interrupts_deferred() as caught:
        result = revision_store.publish(root, child, action="edit", expected_store_id=expected_store_id,
                                        parent_revision=revision, note=note,
                                        after=(lambda r: scene_tet.write_cache(r, meshes)) if meshes else None)
    result = dict(result, parent_revision=revision)
    result["warnings"] = [*result["warnings"], *scene_tet.interrupted_warning(caught)]
    if any(op["op"] == "set_tet_mesh" for op in ops):
        result["tet_meshes"] = scene_tet.receipt(meshes)
    return result
