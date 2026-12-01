"""Edit a published v1 revision: a patch of renames and two kinds of numeric change makes a child revision.

The child is made from the parent's verified closure and published through `revision_store.publish`, like any other
revision. Only the declaration (when a number really changes) and the entity table (labels) differ from the parent.
"""

import json
import math
from pathlib import Path

from asrp_core import revision_store, scene_view
from asrp_core.revision_store import RevisionError, canonical, strict_json
from asrp_core.v1_revision import V1Revision, freeze_v1

PATCH_FORMAT = "asrp-scene-patch/1"
MATERIAL_FIELDS = ("E_mpa", "nu", "density_t_per_mm3")
OP_KEYS = {
    "rename": {"op", "id", "display_name"},
    "set_material": {"op", "id", "field", "value"},
    "set_mass_damping": {"op", "value"},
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
    if (not isinstance(value, str) or not value.strip()
            or any(ord(c) < 32 or 127 <= ord(c) <= 159 for c in value)):
        raise _invalid("A display name must be text with no control characters and not blank", at)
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
    if "note" in patch and not isinstance(note, str):
        raise _invalid("note must be text", "patch.note")
    ops = patch.get("ops")
    if not isinstance(ops, list) or not ops:
        raise _invalid("ops must be a non-empty array", "patch.ops")
    return ops, note


def _validated(ops: list, entities: dict, tree: dict) -> list[tuple]:
    """One step per op, or the first refusal: ("rename", entity id, label) or ("param", Param object, value)."""
    plan, seen = [], set()
    for index, op in enumerate(ops):
        at = f"patch.ops[{index}]"
        name = op.get("op") if isinstance(op, dict) else None
        if not isinstance(name, str) or name not in OP_KEYS:
            raise _invalid("Unknown operation", at)
        if set(op) != OP_KEYS[name]:
            raise _invalid(f"{name} takes exactly the keys {sorted(OP_KEYS[name])}", at)
        if any(key in op and not isinstance(op[key], str) for key in ("id", "field")):
            raise _invalid("id and field must be text", at)
        target = (name, op.get("id"), op.get("field"))
        if target in seen:
            raise _invalid("The same target is edited twice", at)
        seen.add(target)

        if name == "set_mass_damping":
            solver = tree.get("solver")
            param = solver.get("damping") if isinstance(solver, dict) else None
            if not scene_view.is_editable("scene", "solver.damping") or not _is_param(param):
                raise _invalid("The scene has no solver.damping to edit", at)
            plan.append(("param", param, _number(op["value"], "damping", f"{at}.value")))
            continue
        row = entities.get(op["id"]) if isinstance(op["id"], str) else None
        if row is None:
            raise _invalid("Unknown entity ID", f"{at}.id")
        if name == "rename":
            plan.append(("rename", row["id"], _label(op["display_name"], f"{at}.display_name")))
            continue
        field = op["field"]
        if row["kind"] != "tissue":
            raise _invalid("set_material needs a soft tissue", f"{at}.id")
        if not isinstance(field, str) or field not in MATERIAL_FIELDS:
            raise _invalid(f"field must be one of {list(MATERIAL_FIELDS)}", f"{at}.field")
        item = next(t for t in tree["soft_tissues"] if t["name"] == row["legacy_key"])
        param = item["material"].get(field) if isinstance(item.get("material"), dict) else None
        if not scene_view.is_editable("tissue", f"material.{field}", item) or not _is_param(param):
            raise _invalid("Only an existing neo-Hookean material parameter can be edited", at)
        plan.append(("param", param, _number(op["value"], field, f"{at}.value")))
    return plan


def _is_param(node) -> bool:
    return isinstance(node, dict) and "value" in node and "source" in node


def edit(root: Path, revision: str, patch: bytes, expected_store_id: str | None = None) -> dict:
    """Publish the child of `revision` that `patch` describes. Nothing is written unless the whole batch is valid."""
    revision_store.open_store(root, expected_store_id)
    parent: V1Revision = revision_store.read_revision(root, revision)
    ops, note = parse_patch(patch)
    tree = strict_json(parent.declaration, "scene.json")
    entities = {row["id"]: row for row in parent.manifest["entities"]}
    labels = {row["id"]: row["display_name"] for row in parent.manifest["entities"]}

    changed = False
    for step in _validated(ops, entities, tree):
        if step[0] == "rename":
            labels[step[1]] = step[2]
            continue
        _, param, value = step
        if canonical(param["value"]) == canonical(value):
            continue  # same value, same type: the Param stays whole
        param["value"] = value
        param["source"] = "ours"
        param.pop("note", None)
        changed = True
    declaration = parent.declaration
    if changed:
        declaration = (json.dumps(tree, indent=2, ensure_ascii=False, allow_nan=False) + "\n").encode("utf-8")
    child = freeze_v1(declaration, lambda names: {name: parent.files[name] for name in names}, "scene.json",
                      display_names=labels)
    result = revision_store.publish(root, child, action="edit", expected_store_id=expected_store_id,
                                    parent_revision=revision, note=note)
    return dict(result, parent_revision=revision)
