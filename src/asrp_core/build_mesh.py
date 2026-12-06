"""Resolve, verify and measure the one tet mesh used by a legacy-v1 build."""

from dataclasses import asdict
from importlib.resources import files
from pathlib import Path

import numpy as np

from asrp_core import revision_store as store
from asrp_core import scene_v2 as v2
from asrp_core import tetmesh
from asrp_core.asset.coords import triangulate
from asrp_core.results import check_member_name, read_member
from asrp_core.revision_store import RevisionError

FORMAT = "asrp-build-profile/1"
LEGACY = "legacy-v1"
PROFILE_AT = "profile.json#"


def profile(argument, objects):
    path = None if argument == LEGACY else Path(argument).resolve()
    try:
        raw = (files("asrp_core").joinpath("profiles", "legacy-v1.json").read_bytes()
               if path is None else path.read_bytes())
    except FileNotFoundError as exc:
        raise RevisionError("missing", "Build profile does not exist", "--profile", actual=argument) from exc
    doc = store.strict_json(raw, PROFILE_AT)
    v2._keys(doc, PROFILE_AT, ("format", "implementation", "mesh"), ("start_id",))
    for field, expected in (("format", FORMAT), ("implementation", LEGACY)):
        if doc[field] != expected:
            raise RevisionError("unsupported_format", "Unsupported build profile", PROFILE_AT + v2.pointer(field),
                                expected, doc[field])
    start_id = doc.get("start_id", 1)
    v2.require(type(start_id) is int and start_id > 0, PROFILE_AT + "/start_id")
    mesh = doc["mesh"]
    v2._keys(mesh, PROFILE_AT + "/mesh", ("default",), ("overrides",))
    overrides = mesh.get("overrides", {})
    if overrides is None:
        overrides = {}
    v2.require(isinstance(overrides, dict), PROFILE_AT + "/mesh/overrides")
    for key, rule in [("default", mesh["default"]), *overrides.items()]:
        at = PROFILE_AT + ("/mesh/default" if key == "default" else v2.pointer("mesh", "overrides", key))
        v2.require(key == "default" or key in objects, at, "Unknown object in mesh profile")
        v2.require(isinstance(rule, dict), at)
        source = rule.get("source")
        v2.require(source in ("scene_preferred", "file", "lattice"), at + "/source")
        fields = {"scene_preferred": (), "file": ("path", "sha256", "source_surface_sha256"),
                  "lattice": ("cell_mm", "shift_mm")}[source]
        v2._keys(rule, at, ("source", "seam", *fields))
        seam = rule["seam"]
        allowed = ("none", "required", "legacy_preferred_lips") if path is None else ("none", "required")
        v2.require(seam in allowed and (source != "lattice" or seam == "none"), at + "/seam")
        if source == "file":
            check_member_name(rule["path"], at + "/path")
            for field in ("sha256", "source_surface_sha256"):
                v2.require(v2.digest(rule[field]), at + "/" + field)
        if source == "lattice":
            v2.require(v2._positive(rule["cell_mm"]), at + "/cell_mm")
            v2.require(v2._vec3(rule["shift_mm"]), at + "/shift_mm")
    return raw, path, mesh["default"], overrides, start_id


def validate_mesh(mesh, at, actual):
    nodes, tets = mesh.nodes, mesh.tets
    v2.require(nodes.ndim == 2 and nodes.shape[1] == 3 and len(nodes) and np.isfinite(nodes).all(),
               at + "/nodes", "Expected finite three-dimensional nodes", actual=actual)
    v2.require(tets.ndim == 2 and tets.shape[1] == 4 and len(tets),
               at + "/tets", "Expected four-node tetrahedra", actual=actual)
    for condition, message in (
        (((tets < 0) | (tets >= len(nodes))).any(axis=1), "Tet index is outside the node table"),
        ((np.diff(np.sort(tets, axis=1), axis=1) == 0).any(axis=1), "Tet repeats a node"),
    ):
        bad = np.flatnonzero(condition)
        v2.require(not len(bad), at + "/tets", message, actual={**actual, "row": int(bad[0])} if len(bad) else actual)
    v2.require(len(np.unique(tets)) == len(nodes), at + "/nodes", "Mesh has orphan nodes", actual=actual)
    volume = tetmesh.signed_volumes(nodes, tets)
    bad = np.flatnonzero(~np.isfinite(volume) | (volume <= 0))
    v2.require(not len(bad), at + "/tets", "Non-finite, inverted or flat rest tetrahedron",
               actual={**actual, "row": int(bad[0])} if len(bad) else actual)


def _archive_mesh(data, member, at, actual):
    doc = store.strict_json(data, member)
    v2.require(isinstance(doc, dict), at, "Expected a tet document", actual=actual)
    if doc.get("format") != tetmesh.FORMAT or doc.get("format_version") != tetmesh.FORMAT_VERSION:
        raise RevisionError("unsupported_format", "Unsupported tet format", member + "#/format_version",
                            tetmesh.FORMAT_VERSION, doc.get("format_version"))
    v2.require(tetmesh.mesh_kind(doc) in tetmesh.KINDS, at + "/kind", "Unknown mesh kind", actual=actual)
    for field, size, cell in (("nodes", 3, v2.number), ("tets", 4, v2.count)):
        rows = doc.get(field)
        v2.require(isinstance(rows, list) and rows, at + "/" + field, actual=actual)
        for i, row in enumerate(rows):
            v2.require(isinstance(row, list) and len(row) == size and all(cell(x) for x in row),
                       at + "/" + field, "Invalid tet mesh row", actual={**actual, "row": i, "value": row})
    try:
        return tetmesh.load(tetmesh.TetMeshDocument(member, doc))
    except tetmesh.ContentMismatch as exc:
        raise RevisionError("digest_mismatch", str(exc), at + "/content_sha256", exc.expected,
                            {**actual, "sha256": exc.actual}) from exc
    except (ValueError, OverflowError, TypeError) as exc:
        raise RevisionError("invalid", str(exc), at + "/tets", actual=actual) from exc


def select(rule, profile_path, scene, obj, surface, rest, blobs, at):
    vertices = rest["vertices_mm"]
    triangles = triangulate(rest["faces"])
    actual = {"object_id": obj["id"], "profile": rule}
    source, source_sha, selected_sha = rule["source"], None, None
    if source == "lattice":
        cell, shift = rule["cell_mm"], rule["shift_mm"]
        mesh = tetmesh.lattice_tetrahedralize(vertices, triangles, cell, shift)
        meta = {"kind": tetmesh.KIND_LATTICE, "params": {"cell_mm": cell, "shift_mm": shift}}
    else:
        if source == "scene_preferred":
            preferred = obj["preferred_tet"]
            if preferred is None:
                raise RevisionError("missing", "No preferred tet mesh", at, actual=actual)
            source_sha = preferred["blob"]["sha256"]
            member = "blobs/" + source_sha
            data = blobs[source_sha]
            selected_sha = preferred["content_sha256"]
        else:
            member = rule["path"]
            data = read_member(profile_path.parent, member)
            source_sha = store.sha256(data)
            if source_sha != rule["sha256"]:
                raise RevisionError("digest_mismatch", "Explicit mesh file digest differs", at + "/content_sha256",
                                    rule["sha256"], {**actual, "sha256": source_sha})
            if rule["source_surface_sha256"] != surface["reference_sha256"]:
                raise RevisionError("digest_mismatch", "Explicit mesh has another reference surface",
                                    at + "/content_sha256", rule["source_surface_sha256"],
                                    {**actual, "sha256": surface["reference_sha256"]})
        mesh, meta = _archive_mesh(data, member, at, actual)
        if selected_sha is not None and selected_sha != meta["content_sha256"]:
            raise RevisionError("digest_mismatch", "Preferred tet content digest differs", at + "/content_sha256",
                                selected_sha, {**actual, "sha256": meta["content_sha256"]})
    validate_mesh(mesh, at, actual)

    kind, params = tetmesh.mesh_kind(meta), meta.get("params") or {}
    seam = rule["seam"] == "required"
    if rule["seam"] == "legacy_preferred_lips":
        seam = (kind == tetmesh.KIND_FINE and scene["origin"]["kind"] == "scene_v1"
                and scene["source_to_id"].get("object/soft_tissues/lips") == obj["id"]
                and any(ref.get("path") == "meshes/lips.obj" for ref in surface["source"]))
    settings = None
    if kind == tetmesh.KIND_LATTICE:
        v2.require(not seam, at + "/separation", "A lattice cannot retain a required lip seam", actual=actual)
        cell, shift = params.get("cell_mm"), params.get("shift_mm", [0.0, 0.0, 0.0])
        v2.require(v2._positive(cell) and v2._vec3(shift), at + "/kind", "Missing lattice parameters", actual=actual)
        settings = dict(cell_mm=cell, shift_mm=shift, origin_mm=tetmesh.lattice_origin(vertices, shift).tolist())
        checked = tetmesh.check_lattice(mesh, vertices, triangles, cell, shift, check_rebuild=False)
    else:
        checked = tetmesh.check(mesh, vertices, triangles, lip_seam=seam)
        if seam:
            v2.require(checked.separation_applicable, at + "/separation", "Reference surface has no open lip seam",
                       actual=actual)
            if any("genus" in msg or "upper and lower lip" in msg or "one side" in msg for msg in checked.failures):
                v2.invalid(at + "/separation", "; ".join(checked.failures), actual=actual)
    v2.require(not checked.failures, at + "/quality", "; ".join(checked.failures), actual=actual)
    digest = tetmesh.content_sha256(mesh.nodes, mesh.tets)
    details = dict(object_id=obj["id"], kind=kind, source=source, source_sha256=source_sha,
                   archived_content_sha256=meta.get("content_sha256"), content_sha256=digest,
                   generator=meta.get("generator", params.get("tool", "asrp-lattice/1" if settings else "archived")),
                   lattice=settings, metadata=meta, quality=asdict(checked))
    return mesh, details, "required" if seam else "not_applicable"
