"""Resolve, verify and measure the one tet mesh used by a legacy-v1 build."""

from dataclasses import asdict
from importlib.resources import files
from pathlib import Path

import numpy as np

from asrp_core import embed, legacy_v1, scene_view, tetmesh
from asrp_core import revision_store as store
from asrp_core import scene_v2 as v2
from asrp_core.asset.coords import triangulate
from asrp_core.results import check_member_name, read_member
from asrp_core.revision_store import RevisionError

FORMAT = "asrp-build-profile/1"
LEGACY = "legacy-v1"
PROFILE_AT = "profile.json#"
OWNERSHIP_TOL_MM = 1e-9  # the generator's own bound on how far the stored weights may put a rest row (tetgen.WEIGHT_TOL)
TET_FACES = ((1, 2, 3), (0, 3, 2), (0, 1, 3), (0, 2, 1))  # the four faces of a tet, by corner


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


def _generated(preferred, data, obj, rest, at, actual):
    """The `asrp-tetmesh/2` document a build reads (ADR-64): its digests, ranges and tips (`loads_generated`), then the
    record against this object. The side of every row was proven by the generator; nothing here searches by coordinates.
    A document that is not this revision's surface rows, cell or switch is `digest_mismatch` at `preferred_tet`."""
    try:
        doc = tetmesh.loads_generated(data)
    except tetmesh.GeneratedMeshError as exc:
        raise RevisionError(exc.code, f"Invalid generated tet mesh: {exc}", at + "/blob",
                            actual={**actual, "check": exc.check, "pointer": exc.at}) from exc
    if doc.meta["content_sha256"] != preferred["content_sha256"]:
        raise RevisionError("digest_mismatch", "Preferred tet content digest differs", at + "/content_sha256",
                            preferred["content_sha256"], {**actual, "sha256": doc.meta["content_sha256"]})
    vertices, faces, fields = rest["vertices_mm"], rest["faces"], obj["fields"]
    made = doc.meta["source"], doc.meta["params"]
    wanted = dict(surface_reference_sha256=scene_view.reference_sha256(vertices, faces), vertex_count=len(vertices),
                  face_count=len(faces))
    switch = fields.get("split_openings", {}).get("value")
    if (made[0] != wanted or made[1]["cell_mm"] != fields.get("tet_size_mm", {}).get("value")
            or made[1]["split_openings"] is not switch):
        raise RevisionError("digest_mismatch", "The tet mesh was generated from another surface, row order, cell or switch",
                            at, made[0]["surface_reference_sha256"], {**actual, "sha256": wanted["surface_reference_sha256"]})
    corners = doc.nodes[doc.tets[doc.own_tet]]
    gap = np.linalg.norm(np.einsum("vj,vjk->vk", doc.own_bary, corners) - np.asarray(vertices, dtype=float), axis=1)
    worst = int(np.argmax(gap))
    v2.require(gap[worst] <= OWNERSHIP_TOL_MM, at, "The stored ownership does not reproduce the rest surface",
               actual={**actual, "row": worst})
    return doc


def owned_embedding(doc, vertices) -> embed.Embedding:
    """The display embedding from the stored ownership: each row's owner tet and weights as the document gives them.
    `distance_mm` is the row's distance to its own tet (0 when no weight is negative)."""
    nodes = doc.tets[doc.own_tet]
    distance = np.zeros(len(doc.own_tet))
    points = np.asarray(vertices, dtype=float)
    for row in np.flatnonzero(doc.own_bary.min(axis=1) < 0):
        corners = doc.nodes[nodes[row]]
        distance[row] = tetmesh.distance_to_triangles(points[row][None], corners[list(TET_FACES)])[0]
    return embed.Embedding(doc.own_tet.copy(), nodes, doc.own_bary.copy(), distance)


def select(rule, profile_path, scene, obj, surface, rest, blobs, at):
    """The tissue's mesh for this build: (mesh, record details, separation, the generated document or None)."""
    vertices = rest["vertices_mm"]
    triangles = triangulate(rest["faces"])
    actual = {"object_id": obj["id"], "profile": rule}
    source, source_sha, selected_sha = rule["source"], None, None
    preferred = obj["preferred_tet"] if source == "scene_preferred" else None
    if preferred is not None and preferred["blob"]["format"] == v2.TET_GENERATED:
        source_sha = preferred["blob"]["sha256"]
        doc = _generated(preferred, blobs[source_sha], obj, rest, at, actual)
        return _select_generated(rule, doc, source_sha, actual, at)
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
        seam = kind == tetmesh.KIND_FINE and legacy_v1.is_legacy_lips(scene, obj, surface)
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
    return mesh, details, "required" if seam else "not_applicable", None


def _select_generated(rule, doc, source_sha, actual, at):
    """A generated mesh passed its generator's checks when it was made (ADR-64). Its boundary may be non-manifold where
    welded rows touch, so `tetmesh.check` and the lip-seam checks do not apply; the floors still do. `seam: required`
    takes only a mesh whose switch is on and where some opening really was split."""
    mesh = tetmesh.TetMesh(doc.nodes, doc.tets)
    validate_mesh(mesh, at, actual)
    quality = tetmesh.quality(mesh)
    v2.require(quality.min_dihedral_deg > tetmesh.MIN_DIHEDRAL_DEG and quality.min_tet_volume_mm3 > tetmesh.MIN_TET_VOLUME_MM3,
               at + "/quality", f"Generated mesh below the quality floors: {quality}", actual=actual)
    seam = rule["seam"] == "required"
    if seam:
        split = doc.meta["params"]["split_openings"] is True and any(
            o["pairs"] > o["welded_pairs"] for o in doc.meta["openings"])
        v2.require(split, at + "/separation", "The generated mesh has no split opening", actual=actual)
    meta = doc.meta
    details = dict(object_id=actual["object_id"], kind=tetmesh.KIND_GENERATED, source=rule["source"],
                   source_sha256=source_sha, archived_content_sha256=meta["content_sha256"],
                   content_sha256=tetmesh.content_sha256(mesh.nodes, mesh.tets), generator=meta["generator"],
                   lattice=None, metadata=meta, quality=meta["checks"])
    return mesh, details, "required" if seam else "not_applicable", doc
