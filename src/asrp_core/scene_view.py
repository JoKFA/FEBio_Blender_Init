"""The pre-run scene view (`asrp-scene-view/1`): computed on every call from a verified revision, never stored.

The view comes from the verbatim v1 declaration and the files the revision names, read through
`revision_store.read_revision` (manifest, entity table, every blob's length and digest, the closure). It does not
re-run the v1 check; that ran when the revision was made. Geometry is checked again here because the view hands it
to a host that draws it.
"""

from __future__ import annotations

import hashlib
import io
import math
import struct
from pathlib import Path
from typing import TYPE_CHECKING

import numpy as np

from asrp_core import revision_store, tetmesh
from asrp_core.revision_store import RevisionError, sha256, strict_json
from asrp_core.solver_settings import RHOI

if TYPE_CHECKING:
    from asrp_core.v1_revision import V1Revision

VIEW_FORMAT = "asrp-scene-view/1"
SOURCE_FORMAT = "asrp-scene/1"
COORDINATES = {"length_unit": "mm", "up": "Z", "space": "world", "vertex_order": "source_rows_0_based"}

# Unit by physical quantity. Keys are (owner kind, v1 field path); anything else (an extension) has no unit.
UNITS = {
    ("tissue", "material.E_mpa"): "MPa", ("tissue", "material.nu"): "1",
    ("tissue", "material.density_t_per_mm3"): "t/mm³", ("bone", "mass_t"): "t",
    ("attachment", "stiffness"): "N/mm", ("driver", "blend.factor"): "1",
    ("scene", "units.mm_per_scene_unit"): "mm", ("scene", "units.physics_length_scale"): "1",
    ("scene", "solver.fps"): "fps", ("scene", "solver.substeps_per_frame"): "1",
    ("scene", "solver.damping"): "s⁻¹", ("scene", "solver.gravity_mm_per_s2"): "mm/s²",
    ("scene", "solver.numerical_damping_rhoi"): "1", ("scene", "solver.motion_between_frames"): None,
}
EDITABLE_MATERIAL = ("material.E_mpa", "material.nu", "material.density_t_per_mm3")
EDITABLE_SCENE = ("solver.damping",)
# Legacy defaults for what a v1 file may leave out: (section, key, value, note).
DEFAULTS = (
    ("units", "physics_length_scale", 1.0, "not in scene.json, so 1.0 (ADR-22)"),
    ("solver", "numerical_damping_rhoi", RHOI, "not in scene.json, so the generator's default"),
    ("solver", "motion_between_frames", "linear", 'not in scene.json, so "linear"'),
)


def _invalid(message: str, at=None) -> RevisionError:
    return RevisionError("invalid", message, at)


def read_obj(data: bytes, at: str) -> tuple[list[list[float]], list[list[int]]]:
    """Rows and 0-based polygons the way `asset.coords.read_obj` reads an OBJ (`v` and `f` lines, texture and
    normal indices dropped), then the checks a host needs: finite coordinates, at least three distinct corners per
    face, indices in range."""
    try:
        text = data.decode("utf-8")
        vertices, faces = [], []
        for line in io.StringIO(text, newline=None):
            if line.startswith("v "):
                vertices.append([float(c) for c in line.split()[1:4]])
            elif line.startswith("f "):
                faces.append([int(c.split("/")[0]) - 1 for c in line.split()[1:]])
    except ValueError as exc:
        raise _invalid(f"Unreadable OBJ: {exc}", at) from exc
    for index, row in enumerate(vertices):
        if len(row) != 3 or not all(math.isfinite(c) for c in row):
            raise _invalid(f"Vertex row {index} is not three finite numbers", at)
    for index, face in enumerate(faces):
        if len(set(face)) != len(face):
            raise _invalid(f"Face {index} (0-based, in file order) names a vertex more than once: "
                           f"{[corner + 1 for corner in face]}", at)
        if len(face) < 3:
            raise _invalid(f"Face {index} (0-based, in file order) has fewer than three vertices", at)
        if any(not 0 <= corner < len(vertices) for corner in face):
            raise _invalid(f"Face {index} refers to a vertex outside the {len(vertices)} rows", at)
    return vertices, faces


def reference_sha256(vertices, faces: list[list[int]]) -> str:
    """Spec section 4, the one fingerprint of a rest surface (scene view and results readers): ASRP-REST-1, NUL, u64
    vertex count, xyz as little-endian f64, u64 face count, then per face the u64 corner count and u64 rows. -0.0
    counts as 0.0; nothing is sorted. `vertices` is any (V, 3) array or list of rows."""
    rows = np.asarray(vertices, dtype="<f8").reshape(-1, 3) + 0.0  # + 0.0 folds -0.0 into 0.0
    flat = []
    for face in faces:
        flat.append(len(face))
        flat.extend(face)
    digest = hashlib.sha256(b"ASRP-REST-1\0" + struct.pack("<Q", len(rows)))
    digest.update(np.ascontiguousarray(rows, dtype="<f8").tobytes())
    digest.update(struct.pack("<Q", len(faces)))
    digest.update(np.array(flat, dtype="<u8").tobytes())
    return digest.hexdigest()


def _surface(surface_id: str, object_id: str, data: bytes, at: str) -> dict:
    rows, faces = read_obj(data, at)
    vertices = np.array(rows, dtype=np.float64).reshape(-1, 3)  # as read, sign of zero included
    return dict(id=surface_id, object_id=object_id, role="reference_display", vertices_mm=vertices.tolist(),
                faces=faces, vertex_count=len(rows), reference_sha256=reference_sha256(vertices, faces))


def _tet(data: bytes, declared: dict, path: str) -> dict:
    mesh = strict_json(data, path)
    if not isinstance(mesh, dict) or not isinstance(mesh.get("nodes"), list) or not isinstance(mesh.get("tets"), list):
        raise _invalid("Tet mesh must hold nodes and tets", path)
    kind = tetmesh.mesh_kind(mesh)
    if kind not in tetmesh.KINDS:
        raise _invalid(f"Unknown tet mesh kind {kind!r}", path)
    try:
        nodes = np.array(mesh["nodes"], dtype=np.float64).reshape(-1, 3)
        tets = np.array(mesh["tets"], dtype=np.int64).reshape(-1, 4)
    except (ValueError, TypeError) as exc:
        raise _invalid(f"Tet mesh arrays are malformed: {exc}", path) from exc
    content = tetmesh.content_sha256(nodes, tets)
    for expected in (mesh.get("content_sha256"), declared.get("content_sha256")):
        if content != expected:
            raise RevisionError("digest_mismatch", "Tet mesh content SHA-256 differs", path, expected, content)
    return dict(kind=kind, nodes=len(nodes), tets=len(tets), blob_sha256=sha256(data), content_sha256=content)


def is_editable(kind: str, field: str, item: dict | None = None) -> bool:
    """The one rule for which Params a scene edit may change (spec section 3): a neo-Hookean tissue's three material
    fields (`item` is the tissue's declaration row) and the scene's `solver.damping`."""
    if kind == "scene":
        return field in EDITABLE_SCENE
    return (kind == "tissue" and field in EDITABLE_MATERIAL and isinstance(item, dict)
            and isinstance(item.get("material"), dict) and item["material"].get("model") == "neo-Hookean")


def _escape_key(key: str) -> str:
    return key.replace("\\", "\\\\").replace(".", "\\.")


def _params(node, prefix: tuple[str, ...] = (), schema=None):
    """(field path, Param object, declared) for every {value, source} object under node, entering dicts only."""
    if isinstance(node, dict):
        if "value" in node and "source" in node:
            declared = isinstance(schema, dict) and "value" in schema and "source" in schema
            yield ".".join(_escape_key(part) for part in prefix), node, declared
            return
        for key, child in node.items():
            if key != "name":
                child_schema = schema.get(key) if isinstance(schema, dict) else None
                yield from _params(child, (*prefix, key), child_schema)


def _parameter_rows(tree: dict, groups) -> list[dict]:
    from asrp_core.v1_revision import SCHEMA

    rows = []

    def add(owner, kind, field, param, editable, declared):
        rows.append(dict(owner_id=owner, field=field, value=param["value"],
                         unit=UNITS.get((kind, field)) if declared else None,
                         source=param["source"], note=param.get("note"), editable=editable))

    for kind, group in groups:
        item_schema = SCHEMA[group][0]
        for item in tree.get(group) or []:
            owner = f"{kind}.{item['name']}"
            for field, param, declared in _params(item, schema=item_schema):
                add(owner, kind, field, param, declared and is_editable(kind, field, item), declared)
    skipped = {group for _, group in groups} | {"landmarks", "origin"}
    for field, param, declared in _params({key: value for key, value in tree.items() if key not in skipped},
                                          schema=SCHEMA):
        add("scene", "scene", field, param, declared and is_editable("scene", field), declared)
    for section, key, value, note in DEFAULTS:
        if key not in (tree.get(section) or {}):
            rows.append(dict(owner_id="scene", field=f"{section}.{key}", value=value,
                             unit=UNITS[("scene", f"{section}.{key}")], source="ours", note=note, editable=False))
    return sorted(rows, key=lambda row: (row["owner_id"], row["field"]))


def _landmarks(tree: dict, files: dict, surfaces: dict, tissues: list[dict]):
    """(groups, warnings). A group is made only when exactly one tissue can own the binding."""
    from asrp_core.v1_revision import logical_path

    landmarks = tree.get("landmarks")
    if landmarks is None:
        return [], []
    path = logical_path(landmarks["weights"]["path"])
    binding = files[path]
    rows = None
    try:
        parsed = strict_json(binding, path)
    except RevisionError:
        parsed = None
    if isinstance(parsed, dict) and parsed.get("format") == "asrp-skin/1" and isinstance(parsed.get("weights"), list):
        rows = len(parsed["weights"])
    owners = [t for t in tissues if rows is None or surfaces[f"surface.tissue.{t['name']}.rest"]["vertex_count"] == rows]
    if len(owners) != 1:
        why = (f"{len(owners)} soft tissues could own it" if owners
               else f"no soft tissue has the {rows} surface rows the binding covers")
        return [], [f"landmarks: owner cannot be determined, {why}; no landmark group was made"]
    object_id = f"tissue.{owners[0]['name']}"
    return [dict(id=f"landmarks.{object_id}", object_id=object_id, surface_id=f"surface.{object_id}.rest",
                 names=landmarks["names"], rest_positions_mm=landmarks["rest_positions_mm"],
                 binding_sha256=sha256(binding), note=landmarks.get("note"))], []


def _build(store_id: str, revision: str, frozen: V1Revision) -> dict:
    from asrp_core.v1_revision import SCHEMA, _unknown_fields, logical_path

    tree = strict_json(frozen.declaration, "scene.json")
    files = frozen.files
    labels = {row["id"]: row["display_name"] for row in frozen.manifest["entities"]}
    tissues, bones, anchors = tree["soft_tissues"], tree["bones"], tree.get("anchors") or []
    drivers, attachments = tree["drivers"], tree["attachments"]
    driver_ids = {f"driver.{d['name']}" for d in drivers}
    groups = (("tissue", "soft_tissues"), ("bone", "bones"), ("anchor", "anchors"), ("driver", "drivers"),
              ("attachment", "attachments"))

    def driver_id(name):
        return f"driver.{name}" if f"driver.{name}" in driver_ids else None

    surfaces = {}
    objects = []
    for kind, items in (("tissue", tissues), ("bone", bones)):
        for item in items:
            object_id = f"{kind}.{item['name']}"
            path = logical_path(item["mesh"]["path"])
            surface = _surface(f"surface.{object_id}.rest", object_id, files[path], path)
            surfaces[surface["id"]] = surface
    for kind, items in (("tissue", tissues), ("bone", bones), ("anchor", anchors)):
        for item in items:
            object_id = f"{kind}.{item['name']}"
            tet = None
            if kind == "tissue":
                path = logical_path(item["tet_mesh"]["path"])
                tet = _tet(files[path], item["tet_mesh"], path)
            objects.append(dict(id=object_id, role=kind, display_name=labels[object_id],
                                surface_ids=[f"surface.{object_id}.rest"] if kind != "anchor" else [],
                                motion=item.get("motion") if kind == "bone" else None,
                                driver_id=driver_id(item.get("driver")) if kind != "tissue" else None, tet=tet))

    kinds = {item["name"]: kind for kind, items in (("tissue", tissues), ("bone", bones), ("anchor", anchors))
             for item in items}
    edges = []
    for item in attachments:
        source = f"tissue.{item['from']}"
        source_surface = f"surface.{source}.rest"
        target = f"{kinds[item['to']]}.{item['to']}"
        rows = surfaces[source_surface]["vertex_count"]
        participants = [[row, weight] for row, weight in item["weights"] if weight > 0]
        if any(type(row) is not int or not 0 <= row < rows for row, _ in participants):
            raise _invalid(f"Attachment {item['name']!r} names a row outside its source surface", "scene.json")
        stiffness = item["stiffness"]
        edges.append(dict(id=f"attachment.{item['name']}", display_name=labels[f"attachment.{item['name']}"],
                          source_object_id=source, source_surface_id=source_surface, target_object_id=target,
                          target_surface_id=None if target.startswith("anchor.") else f"surface.{target}.rest",
                          kind=item["kind"],
                          stiffness=dict(value=stiffness["value"], unit="N/mm", source=stiffness["source"],
                                         note=stiffness.get("note")),
                          participants=participants))

    driver_rows = []
    for item in drivers:
        hinge, blend = item.get("hinge"), item.get("blend")
        driver_rows.append(dict(
            id=f"driver.{item['name']}", display_name=labels[f"driver.{item['name']}"],
            hinge=None if hinge is None else dict(pivot_mm=hinge["pivot_mm"], axis=hinge["axis"],
                                                  source=hinge["source"], note=hinge.get("note")),
            blend=None if blend is None else dict(of=driver_id(blend["of"]), factor=blend["factor"]["value"],
                                                  relative_to=None if blend.get("relative_to") is None
                                                  else driver_id(blend["relative_to"])),
            absent_means_rest=item.get("absent_means_rest") is True))

    landmark_groups, notes = _landmarks(tree, files, surfaces, tissues)
    return dict(
        format=VIEW_FORMAT, store_id=store_id, revision=revision, source_format=SOURCE_FORMAT,
        coordinates=dict(COORDINATES), objects=objects, surfaces=list(surfaces.values()),
        parameters=_parameter_rows(tree, groups), attachments=edges, landmark_groups=landmark_groups,
        drivers=driver_rows, simplifications=list(tree.get("simplifications") or []),
        warnings=sorted([*_unknown_fields(tree, SCHEMA), *notes]))


def inspect(root: Path, revision: str, expected_store_id: str | None = None) -> dict:
    """Verify the store identity and the revision, then build its view. Writes nothing."""
    store_id = revision_store.open_store(root, expected_store_id)
    manifest = revision_store.read_manifest(root, revision)
    return inspect_v1(root, revision, store_id, manifest)


def inspect_v1(root, revision, store_id, manifest):
    frozen = revision_store.read_revision(root, revision, manifest=manifest)
    try:
        return _build(store_id, revision, frozen)
    except (KeyError, TypeError, IndexError, AttributeError) as exc:
        raise _invalid(f"Revision declaration cannot be read as a scene view: {exc!r}", "scene.json") from exc
