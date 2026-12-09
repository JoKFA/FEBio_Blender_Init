"""Migrate the checked v1 closure while preserving its units and ordering."""

from pathlib import Path

from asrp_core import scene_v2 as v2
from asrp_core import skinning, tetmesh, v1_revision
from asrp_core.revision_store import RevisionError, strict_json
from asrp_core.scene_v2 import pointer, require, source
from asrp_core.scene_view import read_obj
from asrp_core.solver_settings import MOVED

FILE = "scene.json"


def read(root):
    path = root / FILE
    if not path.is_file():
        raise RevisionError("missing", "V1 source directory must contain scene.json", path)
    try:
        _, frozen = v1_revision.read_source(root, check=False)
    except RevisionError as exc:
        if exc.details["code"] == "unsupported_format":
            at = exc.details["at"]
            exc.details["at"] = FILE + "#/format_version" if at == str(path) else at + "#/format"
        raise
    return frozen, strict_json(frozen.declaration, FILE)


def origin(frozen):
    return v2.closure_digest({FILE: frozen.declaration, **frozen.files})


def _known(tree, schema, at):
    if isinstance(schema, dict) and isinstance(tree, dict):
        v2._keys(tree, at, (), schema)
        for key, value in tree.items():
            _known(value, schema[key], at + pointer(key))
    elif isinstance(schema, list) and isinstance(tree, list):
        for i, value in enumerate(tree):
            _known(value, schema[0], at + pointer(i))


def _param(value, *parts, handling="legacy_exact"):
    return v2.parameter(value, source(FILE, *parts), handling=(handling,))


def _values(row, *parts):
    return {key: (_param(value["value"], *parts, key, "value") if isinstance(value, dict)
                  else _param(value, *parts, key)) for key, value in row.items()}


def _tet(data, item, path, at):
    doc = strict_json(data, path)
    try:
        _, metadata = tetmesh.load(tetmesh.TetMeshDocument(path, doc))
    except tetmesh.ContentMismatch as exc:
        raise RevisionError("digest_mismatch", str(exc), path + "#/content_sha256", exc.expected, exc.actual) from exc
    except (ValueError, TypeError, OverflowError) as exc:
        raise RevisionError("invalid", str(exc), path) from exc
    origin = item.get("source_obj")
    require(isinstance(origin, dict) and v2.digest(origin.get("sha256")), at + "/source_obj/sha256")
    for loc, want, got in (
        (at + "/tet_mesh/content_sha256", item["tet_mesh"].get("content_sha256"), metadata["content_sha256"]),
        (path + "#/source/sha256", origin["sha256"], metadata["source"]["sha256"]),
    ):
        if want != got:
            raise RevisionError("digest_mismatch", "Preferred tet digest differs", loc, want, got)
    return metadata["content_sha256"]


def _binding(scene, tree, files, surfaces):
    landmark, tissues = tree["landmarks"], tree["soft_tissues"]
    require(len(tissues) == 1, FILE + "#/landmarks", "A display binding needs one tissue owner")
    tissue, = tissues
    surface = surfaces[tissue["name"]]
    path = v1_revision.logical_path(landmark["weights"]["path"])
    data = files[path]
    binding = strict_json(data, path)
    fmt = binding.get("format") if isinstance(binding, dict) else None
    if fmt != v2.SKIN:
        raise RevisionError("unsupported_format", "Expected a landmark binding", path + "#/format", v2.SKIN, fmt)
    mesh = binding.get("mesh")
    if isinstance(mesh, str) and mesh:
        require(Path(tissue["source_obj"]["file"]).name == skinning.mesh_source_file(mesh),
                path + "#/mesh", "Binding belongs to another tissue mesh")
    try:
        skin = skinning.from_document(binding, path)
    except skinning.SkinError as exc:
        raise RevisionError("invalid", str(exc), path + "#" + pointer(exc.field)) from exc
    positions = landmark["rest_positions_mm"]
    require(binding["names"] == landmark["names"], path + "#/names", "Binding landmark order differs")
    for i, (actual, declared) in enumerate(zip(skin.rest_world[:, :3, 3], positions, strict=True)):
        require(all(abs(a - b) <= 1e-9 for a, b in zip(actual, declared, strict=True)),
                path + "#" + pointer("rest_world", i), "Binding landmark rest position differs")
    require(len(skin.weights) == surface["vertex_count"], path + "#/weights")
    scene.manifest["display_bindings"] = [dict(
        surface_id=surface["id"], blob=scene.blob(v2.SKIN, data), base="physics",
        rest_positions_mm=_param(positions, "landmarks", "rest_positions_mm"),
        source=[source(FILE, "landmarks"), source(path)], handling=["legacy_exact"])]


def adopt(root):
    frozen, tree = read(root)
    _known(tree, dict(v1_revision.SCHEMA, origin=None), FILE + "#")
    files, tets = frozen.files, {}
    for i, item in enumerate(tree["soft_tissues"]):
        name = v1_revision.logical_path(item["tet_mesh"]["path"])
        tets[item["name"]] = name, _tet(files[name], item, name, FILE + "#" + pointer("soft_tissues", i))
    v1_revision.check_eligibility(frozen, FILE)
    units = tree["units"]
    scale = (_param(units["physics_length_scale"]["value"], "units", "physics_length_scale", "value")
             if "physics_length_scale" in units else
             v2.parameter(1.0, dict(rule="ADR-22"), handling=("asrp_setting",)))
    scene = v2.Scene("scene_v1", origin(frozen), dict(
        mm_per_scene_unit=_param(units["mm_per_scene_unit"]["value"], "units", "mm_per_scene_unit", "value"),
        physics_length_scale=scale, axes_from_source=units["axes_from_source"]))
    manifest = scene.manifest
    declared = _values(tree["solver"], "solver")
    manifest.update(solver={key: value for key, value in declared.items() if key not in MOVED},
                    session_defaults={key: declared[key] for key in MOVED if key in declared}, simplifications=tree.get("simplifications") or [],
                    warnings=sorted(set(frozen.warnings)))
    drivers, objects, surfaces = {}, {}, {}
    for i, row in enumerate(tree["drivers"]):
        name, parts = row["name"], ("drivers", i)
        hinge = row.get("hinge")
        drivers[name] = scene.add("drivers", "drivers/" + name, display_name=name, channel=name, blend=None,
                                  hinge=None if hinge is None else _values(
                                      v2.project(hinge, "pivot_mm axis"), *parts, "hinge"),
                                  absent_means_rest=_param(row.get("absent_means_rest", False),
                                                           *parts, "absent_means_rest"))
        drivers[name]["absent_means_rest"]["source"][0]["name"] = name  # its source key, checked by v2 validation
    for i, row in enumerate(tree["drivers"]):
        blend = row.get("blend")
        if blend is not None:
            relative = blend.get("relative_to")
            drivers[row["name"]]["blend"] = dict(
                of=drivers[blend["of"]]["id"], relative_to=drivers[relative]["id"] if relative is not None else None,
                factor=_param(blend["factor"]["value"], "drivers", i, "blend", "factor", "value"))
    for role, group in v1_revision.ENTITY_GROUPS[:3]:
        for i, row in enumerate(tree.get(group, [])):
            name, parts = row["name"], (group, i)
            key, ref = f"{group}/{name}", source(FILE, *parts, name=name)
            obj = scene.add("objects", key, display_name=name, role=role, surface_id=None, preferred_tet=None,
                            driver_id=drivers[row["driver"]]["id"] if row.get("driver") else None, material_ids=[],
                            fields=_values({k: row[k] for k in ("motion", "mass_t") if k in row}, *parts),
                            source=[ref], handling=["legacy_exact"])
            objects[name] = obj
            if role != "anchor":
                path = v1_revision.logical_path(row["mesh"]["path"])
                surface = scene.surface(key, obj["id"], *read_obj(files[path], path), "legacy_exact", source(path), ref)
                surfaces[name] = surface
                obj["surface_id"] = surface["id"]
            if role == "tissue":
                path, digest = tets[name]
                obj["preferred_tet"] = dict(content_sha256=digest, blob=scene.blob(v2.TET, files[path]))
                material = _values(row["material"], *parts, "material")
                material["E_mpa"]["source"][0]["name"] = name
                mat = scene.add("materials", key, fields=material)
                obj["material_ids"].append(mat["id"])
    if tree.get("landmarks") is not None:
        _binding(scene, tree, files, surfaces)
    for i, row in enumerate(tree["attachments"]):
        name, parts = row["name"], ("attachments", i)
        surface, target = surfaces[row["from"]], objects[row["to"]]
        ref = source(FILE, *parts, name=name)
        weights, gradient = scene.weights(surface, source(FILE, *parts, "weights"),
                                          "present" if row["weights"] else "empty_sparse", 0.0, row["weights"],
                                          legacy=True)
        fields = {key: _param(None, *parts, handling="not_applicable")
                  for key in ("mode", "correspondence", "maintain_offset", "damping", "envelope")}
        fields.update(kind=_param(row["kind"], *parts, "kind"),
                      stiffness_n_per_mm=_param(row["stiffness"]["value"], *parts, "stiffness", "value"))
        scene.add("attachments", f"attachments/{name}", display_name=name, fields=fields, source=[ref],
                  source_surface_id=surface["id"], target_object_id=target["id"], target_surface_id=target["surface_id"],
                  gradient=gradient, source_weights=weights, handling=["legacy_exact"],
                  target_weights=v2.absent_map(target["surface_id"], ref, "not_applicable"),
                  envelope_weights=v2.absent_map(surface["id"], ref, "not_applicable"))
    v2.validate(manifest)
    return scene
