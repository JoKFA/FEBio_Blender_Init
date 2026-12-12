"""Seal the static legacy-v1 computation and load a verified snapshot for replay."""

import os
import re
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np

from asrp_core import (
    build_mesh,
    build_numbering,
    embed,
    legacy_v1,
    results,
    skinning,
    tetmesh,
)
from asrp_core import revision_store as store
from asrp_core import scene_v2 as v2
from asrp_core.revision_store import RevisionError

NAME = "build.json"
FORMAT = "asrp-build/2"
WRITER = "asrp-febio/1"
AT = NAME + "#"
DOFS = ("x", "y", "z", "Ru", "Rv", "Rw")
MATERIAL = ("density_t_per_mm3", "E_mpa", "nu")
PHYSICAL = ("fps", "gravity_mm_per_s2", "damping")
EMBEDDING = "asrp-tet-embedding/1"  # display rows found in the tets by coordinates (asrp-tetmesh/1 meshes)
SCENE_OWNERSHIP = "scene_ownership"  # display rows read from a generated mesh's stored ownership (ADR-64)


def unsupported(at, message, actual=None):
    raise RevisionError("unsupported_format", message, at, actual=actual)


def member(payloads, path, fmt, data):
    payloads[path] = data
    return results.file_ref(path, fmt, data)


def array_file(payloads, path, dtype, data):
    output = BytesIO()
    np.save(output, np.ascontiguousarray(data, dtype=dtype), allow_pickle=False)
    return member(payloads, path, "npy", output.getvalue())


def read_array(data, ref, dtype, columns, rows=None):
    at = ref["path"]
    try:
        stream = BytesIO(data[at])
        array = np.load(stream, allow_pickle=False)
        good = (isinstance(array, np.ndarray) and array.dtype.str == dtype and array.ndim == len(columns) + 1
                and array.shape[1:] == columns and (rows is None or len(array) == rows)
                and array.flags.c_contiguous and stream.tell() == len(data[at]) and np.isfinite(array).all())
    except (ValueError, EOFError, OSError, TypeError, KeyError, OverflowError) as exc:
        raise RevisionError("invalid", "Invalid NPY member", at) from exc
    v2.require(good, at, "Unexpected NPY dimensions, dtype or values")
    return array


def _blob_closure(root, manifest, obj, rule, at):
    try:
        return dict(v2.verified_blobs(root, manifest))
    except RevisionError as exc:
        desc = obj["preferred_tet"]
        details = exc.details
        if (rule["source"] == "scene_preferred" and desc and details["code"] in ("missing", "digest_mismatch")
                and str(details["at"]) == str(root / "blobs" / desc["blob"]["sha256"])):
            expected = desc["blob"]["sha256"]
            raise RevisionError(details["code"], details["message"], at + "/blob", expected,
                                dict(object_id=obj["id"], path="blobs/" + expected, sha256=details["actual"])) from exc
        raise


def _values(fields):
    return {key: param["value"] for key, param in fields.items()}


def _body_tables(manifest, targets, object_names, stub_size_febio):
    drivers = {}
    for row in manifest["drivers"]:
        blend, hinge = row["blend"], row["hinge"]
        drivers[row["id"]] = dict(id=row["id"], channel=row["channel"], hinge=_values(hinge) if hinge else None,
                                  blend=dict(of=blend["of"], relative_to=blend["relative_to"],
                                             factor=blend["factor"]["value"]) if blend else None,
                                  absent_means_rest=row["absent_means_rest"]["value"])
    for i, d in enumerate(drivers.values()):
        blend = d["blend"]
        if blend and any(drivers[key]["blend"] for key in (blend["of"], blend["relative_to"]) if key is not None):
            v2.invalid(f"scene.json#/drivers/{i}/blend", "A blend needs direct drivers", actual=d["id"])
    bodies = {}
    for i, row in enumerate(manifest["objects"]):
        if row["role"] not in ("bone", "anchor"):
            continue
        identity = row["id"]
        prescribed = row["role"] == "anchor" or _values(row["fields"]).get("motion") == "prescribed"
        driver_id = row["driver_id"]
        v2.require(prescribed == (driver_id is not None), f"scene.json#/objects/{i}/driver_id",
                   "Rigid motion declaration does not match its driver", actual=identity)
        driver = drivers.get(driver_id)
        source = drivers[driver["blend"]["of"]] if driver and driver["blend"] else driver
        pivot = source["hinge"]["pivot_mm"] if source and source["hinge"] else [0., 0., 0.]
        bodies[identity] = dict(object_id=identity, surface_id=row["surface_id"], name=object_names[identity],
                                driver_id=driver_id, motion="prescribed" if prescribed else "fixed",
                                pivot_mm=pivot, solver=identity in targets, dofs=list(DOFS) if prescribed else [],
                                stub_size_febio=stub_size_febio if identity in targets else None)
    return list(drivers.values()), [bodies[key] for key in targets] + [
        body for key, body in bodies.items() if key not in targets]


def _edge_inputs(manifest, objects, surface, blobs, object_names):
    edges, inputs = [], []
    edge_labels = legacy_v1.febio_names(manifest["attachments"], "attachments")
    for index, row in enumerate(manifest["attachments"]):
        at = f"scene.json#/attachments/{index}"
        fields = _values(row["fields"])
        identity, target = row["id"], row["target_object_id"]
        if objects[target]["role"] not in ("bone", "anchor"):
            unsupported(at + "/target_object_id", "Attachments need a rigid target", identity)
        for field in ("mode", "correspondence", "maintain_offset", "damping", "envelope"):
            if fields[field] is not None:
                unsupported(at + v2.pointer("fields", field, "value"), "Unsupported legacy attachment field", identity)
        if "stiffness_n_per_mm" not in fields:
            unsupported(at + "/fields/stiffness_n_per_mm/value", "Expected migrated attachment stiffness", identity)
        weights = row["source_weights"]
        loc = at + "/source_weights"
        if weights["default"] != 0:
            raise RevisionError("unsupported", "legacy-v1 requires a zero attachment weight default",
                                loc, expected=0, actual=weights["default"])
        v2.require(row["source_surface_id"] == surface["id"] and weights["blob"] is not None,
                   loc, "Expected a weight map on the tissue surface", actual=identity)
        dense, order = v2.read_weights(blobs[weights["blob"]["sha256"]], surface, loc)
        valid = (isinstance(order, list) and all(v2.count(i) and i < len(dense) for i in order)
                 and len(set(order)) == len(order))
        v2.require(valid and any(dense[i] > 0 for i in order), loc, "Missing or invalid legacy weight order", actual=identity)
        v2.require(len(order) == weights["listed_count"] and
                   {i for i, w in enumerate(dense) if w != weights["default"]}.issubset(order), loc,
                   "Weight order differs from the declared map", actual=identity)
        order = [[i, dense[i]] for i in order]
        kind, stiffness = fields["kind"], fields["stiffness_n_per_mm"]
        v2.require((kind == "hard" and stiffness is None) or (kind == "spring" and v2._positive(stiffness)),
                   at + "/fields/stiffness_n_per_mm/value", actual=identity)
        name = edge_labels[identity]
        v2.require(re.fullmatch(r"[A-Za-z0-9_.-]+", name), at, "Expected an ASCII edge name", actual=identity)
        inputs.append(legacy_v1.Attachment(name, kind, object_names[target], order, stiffness))
        edges.append(dict(id=identity, source_surface_id=surface["id"], target_object_id=target, order=order,
                          stiffness_n_per_mm=stiffness, kind=kind))
    return edges, inputs


def _seal_edges(payloads, edges, groups, hard, display, e, numbering, delta):
    refs = []
    for edge, g, translated in zip(edges, groups, numbering["edges"], strict=True):
        support = [dict(vertex=int(i), weight=float(w), point_mm=display[i].tolist(),
                        nodes=e.nodes[i].tolist(), bary=e.bary[i].tolist(),
                        share=embed.spread(e.bary[i:i + 1])[0].tolist() if g.kind == "spring" else None)
                   for i, w in zip(g.vertices, g.weights, strict=True)]
        group = dict(name=g.name, target=g.target, vertices=g.vertices.tolist(), weights=g.weights.tolist(),
                     nodes=g.nodes.tolist(), clipped=g.clipped, max_distance_mm=g.max_distance_mm,
                     conflicts=g.conflicts, shared=g.shared, levels=g.levels, max_level_error=g.max_level_error,
                     stiffness=[[n, value, g.level_of[n]] for n, value in sorted(g.stiffness.items())])
        record = dict(**edge, group=group, support=support, discrete=translated["levels"],
                      hard_held=[int(n) for n in g.nodes if hard.get(int(n)) == g.target]
                      if g.kind == "hard" else [],
                      hard_suppressed=[int(n) for n in g.nodes if int(n) in hard] if g.kind == "spring" else [],
                      target_triangle=None, beta=None, area_mm2=None, applicability="legacy_stored_stiffness",
                      spring_offset_febio=delta)
        ref = member(payloads, f"attachments/{edge['id']}.json", "asrp-build-attachment/1", store.canonical(record))
        refs.append(dict(id=edge["id"], record=ref))
    return refs



def _parameters(manifest, tissue):
    wanted = tissue["material_ids"]
    if len(wanted) != 1:
        unsupported("scene.json#/materials", "Expected exactly one tissue material", tissue["id"])
    index, material = next((i, row) for i, row in enumerate(manifest["materials"]) if row["id"] == wanted[0])
    values = _values(material["fields"])
    if values["model"] != "neo-Hookean":
        unsupported(f"scene.json#/materials/{index}/fields/model/value", "Expected neo-Hookean material", material["id"])
    scale = manifest["coordinates"]["physics_length_scale"]["value"]
    return scale, dict(id=material["id"], object_id=tissue["id"], **{k: values[k] for k in MATERIAL}), _physical(
        manifest["solver"])


def _physical(solver):
    """The three scene settings that enter the computed model (gravity, mass damping, frame rate) and where each came
    from. The session solver settings and the motion between frames are not part of the build (ADR-47 section 3)."""
    values, sources = {}, {}
    for field in PHYSICAL:
        entry = solver.get(field)
        at = f"scene.json#/solver/{field}"
        v2.require(isinstance(entry, dict) and entry.get("value") is not None, at + "/value",
                   "Required solver setting is absent")
        values[field], sources[field] = entry["value"], at
    return dict(values=values, sources=sources)


def _bindings(manifest, blobs, embeddings):
    """Every display binding of the scene by surface: its base and its skin bytes. A binding the results could not
    honour is refused here: `rest` under a surface that has a `physics` layer of its own, a binding on a rigid
    surface (no `final` there), and a landmark channel that two bindings name (one segment key, two surfaces)."""
    surfaces = {row["id"]: row for row in manifest["surfaces"]}
    roles = {row["id"]: row["role"] for row in manifest["objects"]}
    out, owner = {}, {}
    for i, binding in enumerate(manifest["display_bindings"]):
        at = f"scene.json#/display_bindings/{i}"
        row = surfaces[binding["surface_id"]]
        if roles[row["object_id"]] in ("bone", "anchor"):
            raise RevisionError("unsupported", "A rigid surface takes no display binding: it has no final layer",
                                at, actual=row["id"])
        if binding["base"] == "rest" and row["id"] in embeddings:
            raise RevisionError("unsupported", "A solved tissue surface has a physics layer; its binding cannot "
                                "declare base rest", at, "physics", "rest")
        data = blobs[binding["blob"]["sha256"]]
        skin = _read_skin(data, at + "/blob", row["vertex_count"])
        positions = np.asarray(binding["rest_positions_mm"]["value"])
        v2.require(positions.shape == skin.rest_world[:, :3, 3].shape and
                   np.allclose(skin.rest_world[:, :3, 3], positions, rtol=0, atol=1e-9), at + "/rest_positions_mm",
                   "Landmark rest positions differ from the binding")
        for name in skin.names:
            v2.require(owner.setdefault(name, i) == i and skin.names.count(name) == 1, at + "/blob",
                       f"Landmark channel {name!r} is named twice across the display bindings", actual=name)
        out[row["id"]] = binding["base"], data
    return out


def _seal_surfaces(root, manifest, payloads, blobs, embeddings, owned=None):
    """`owned` maps a surface ID to the `ownership_sha256` of the generated document its embedding was read from."""
    owned = owned or {}
    out = []
    bindings = _bindings(manifest, blobs, embeddings)
    for row in manifest["surfaces"]:
        raw = blobs[row["mesh"]["sha256"]]
        v2.read_surface(root, row, raw)
        base = f"surfaces/{row['id']}"
        rest = member(payloads, f"{base}/rest.json", v2.REST, raw)
        info = dict(surface_id=row["id"], object_id=row["object_id"], reference_sha256=row["reference_sha256"],
                    vertex_count=row["vertex_count"], face_count=row["face_count"], rest=rest,
                    order_scope="archived_reference", embedding=None, display_binding=None)
        if (e := embeddings.get(row["id"])) is not None:
            info["embedding"] = dict(algorithm=EMBEDDING,
                                     **{key: array_file(payloads, f"{base}/{key}.npy", dtype, getattr(e, key))
                                        for key, dtype in (("tet", "<i8"), ("nodes", "<i8"), ("bary", "<f8"),
                                                           ("distance_mm", "<f8"))})
            if row["id"] in owned:
                info["embedding"].update(algorithm=SCENE_OWNERSHIP, ownership_sha256=owned[row["id"]])
        if row["id"] in bindings:
            declared, data = bindings[row["id"]]
            info["display_binding"] = dict(surface_id=row["id"], base=declared,
                                           skin=member(payloads, f"{base}/binding.json", v2.SKIN, data))
        out.append(info)
    return out


def _read_skin(raw, at, vertices):
    try:
        binding = skinning.from_document(store.strict_json(raw, at), at)
    except skinning.SkinError as exc:
        raise RevisionError("invalid", str(exc), at) from exc
    v2.require(len(binding.weights) == vertices, at, "Landmark binding belongs to another reference surface")
    return binding


def _result_seed(scene, surfaces):
    return dict(scene={key: scene[key] for key in ("store_id", "revision", "format")},
                coordinates=results.COORDINATES,
                surfaces=[dict(**{key: row[key] for key in ("object_id", "surface_id", "reference_sha256", "rest",
                                                           "order_scope", "vertex_count")},
                               tissue=row["embedding"] is not None, landmark=row["display_binding"] is not None)
                          for row in surfaces])


def _make(root, revision, store_id, manifest, profile_argument):
    objects = {row["id"]: row for row in manifest["objects"]}
    tissues = [(i, row) for i, row in enumerate(objects.values()) if row["role"] == "tissue"]
    if not tissues or manifest["origin"]["kind"] != "scene_v1":
        unsupported("scene.json#/objects", "legacy-v1 requires one migrated tissue")
    if len(tissues) > 1:
        index, second = tissues[1]
        unsupported(f"scene.json#/objects/{index}", "legacy-v1 requires one migrated tissue", second["id"])
    index, tissue = tissues[0]
    at = f"scene.json#/objects/{index}/preferred_tet"
    profile_bytes, profile_path, default, overrides, start_id = build_mesh.profile(profile_argument, {tissue["id"]})
    rule = overrides.get(tissue["id"], default)
    blobs = _blob_closure(root, manifest, tissue, rule, at)
    v2.validate(manifest)
    surface = next(row for row in manifest["surfaces"] if row["id"] == tissue["surface_id"])
    rest = v2.read_surface(root, surface, blobs[surface["mesh"]["sha256"]])
    mesh, detail, seam, generated = build_mesh.select(rule, profile_path, manifest, tissue, surface, rest, blobs, at)
    display = np.asarray(rest["vertices_mm"], dtype=float)
    if generated is None:
        e, owned = embed.embed(mesh, display), {}
    else:  # the stored ownership, never a search by coordinates (ADR-64)
        e, owned = build_mesh.owned_embedding(generated, display), {surface["id"]: generated.meta["ownership_sha256"]}
        detail["tip_tets"] = generated.tip_tets.tolist()
    h = float(tetmesh.quality(mesh).median_edge_mm)
    worst = int(np.argmax(e.distance_mm))
    v2.require(e.distance_mm[worst] <= legacy_v1.MAX_DISTANCE_EDGES * h,
               f"scene.json#/surfaces/{manifest['surfaces'].index(surface)}/mesh",
               "Display vertex is too far from the tet mesh", actual=dict(object_id=tissue["id"], row=worst))
    k, material, physical = _parameters(manifest, tissue)
    object_names = legacy_v1.febio_names(manifest["objects"], "objects")
    v2.require(all(re.fullmatch(r"[A-Za-z0-9_.-]+", name) for name in object_names.values()),
               "scene.json#/objects", "Object names passed to FEBio must be ASCII labels")
    edges, inputs = _edge_inputs(manifest, objects, surface, blobs, object_names)
    targets = dict.fromkeys(edge["target_object_id"] for edge in edges)
    drivers, bodies = _body_tables(manifest, targets, object_names, h * k)
    try:
        groups, ownership = legacy_v1.attachment_groups(inputs, mesh, e)
    except legacy_v1.AttachmentError as exc:
        raise RevisionError("invalid", str(exc), "scene.json#/attachments") from exc
    hard = {n: target for n, (target, _) in ownership.items()}
    delta = legacy_v1.SPRING_OFFSET_EDGES * h * k
    numbering = legacy_v1.numbering(tissue["id"], len(mesh.nodes), len(mesh.tets), bodies, groups, hard,
                                    start_id=start_id)
    payloads = {}
    detail.update(nodes=array_file(payloads, "mesh/nodes.npy", "<f8", mesh.nodes),
                  tets=array_file(payloads, "mesh/tets.npy", "<i8", mesh.tets),
                  median_edge_mm=h, spring_offset_febio=delta)
    surfaces = _seal_surfaces(root, manifest, payloads, blobs, {surface["id"]: e}, owned)
    attachments = _seal_edges(payloads, edges, groups, hard, display, e, numbering, delta)
    profile_ref = member(payloads, "profile.json", build_mesh.FORMAT, profile_bytes)
    effective = dict(implementation=build_mesh.LEGACY, start_id=start_id,
                     meshes={tissue["id"]: dict(rule=rule, kind=detail["kind"],
                     content_sha256=detail["content_sha256"], lattice=detail["lattice"], separation=seam)},
                     embed_distance_edges=legacy_v1.MAX_DISTANCE_EDGES, spring_offset_edges=legacy_v1.SPRING_OFFSET_EDGES,
                     spring_level_tolerance=legacy_v1.SPRING_LEVEL_TOLERANCE)
    scene = dict(store_id=store_id, revision=revision, format=v2.FORMAT,
                 source_capture_digest=manifest["origin"]["sha256"])
    public_objects = {tissue["id"], *(b["object_id"] for b in bodies)}
    seed = _result_seed(scene, [s for s in surfaces if s["object_id"] in public_objects])
    record = dict(format=FORMAT, scene=scene, coordinates=results.COORDINATES, physics_length_scale=k,
                  profile=dict(name=build_mesh.LEGACY, source="bundled" if profile_path is None else "file",
                               source_sha256=profile_ref["sha256"], source_file=profile_ref, effective=effective,
                               effective_sha256=store.sha256(store.canonical(effective))),
                  meshes=[detail], surfaces=surfaces, attachments=attachments, materials=[material], bodies=bodies,
                  drivers=drivers, numbering=numbering, backend=dict(writer_version=WRITER, xml_version="4.0",
                                                   numeric="float-repr", length_conversion="geometric_mm_times_scale"),
                  physical=physical, result_seed=seed)
    refs = [profile_ref, detail["nodes"], detail["tets"], *(item["record"] for item in attachments)]
    for item in surfaces:
        refs.append(item["rest"])
        if item["embedding"]:
            refs.extend(ref for ref in item["embedding"].values() if isinstance(ref, dict))
        if item["display_binding"]:
            refs.append(item["display_binding"]["skin"])
    record["files"] = sorted(refs, key=lambda ref: ref["path"])
    record["build_id"] = store.sha256(store.canonical(record))
    payloads[NAME] = store.canonical(record)
    return record, payloads


@dataclass
class Snapshot:
    record: dict
    files: dict[str, bytes]
    meshes: dict[str, tetmesh.TetMesh]
    embeddings: dict[str, dict[str, embed.Embedding]]
    rests: dict
    groups: list[legacy_v1.Group]
    hard: dict[tuple[str, int], str]
    anchor_positions_febio: dict[int, np.ndarray]
    skins: dict[str, dict[str, skinning.Skin]]
    attachments_by_id: dict
    stiffness_by_edge: dict
    bases: dict[str, str]  # bound surface ID -> the base its binding declares ("physics" or "rest")


def load(root, *, sealed=None):
    """Use the verified bytes without reopening external members."""
    reader = (lambda name: results.read_member(root, name)) if sealed is None else sealed.__getitem__
    manifest = root / NAME
    if sealed is None and (manifest.is_symlink() or manifest.is_junction()):
        v2.invalid(NAME, "Build manifest must be a regular file without links")
    raw = reader(NAME)
    record = store.strict_json(raw, NAME)
    v2.require(isinstance(record, dict) and isinstance(record.get("format"), str), AT + "/format")
    if record["format"] != FORMAT:
        unsupported(AT + "/format", "Unsupported build format", record["format"])
    v2.require(store.canonical(record) == raw, NAME, "Build manifest is not canonical")
    store.verify_digest(store.canonical({k: v for k, v in record.items() if k != "build_id"}),
                        record.get("build_id"), AT + "/build_id")
    backend = record.get("backend")
    v2.require(isinstance(backend, dict), AT + "/backend")
    if backend.get("writer_version") != WRITER:
        unsupported(AT + "/backend/writer_version", "Unsupported FEBio writer", backend.get("writer_version"))
    refs = record.get("files")
    v2.require(isinstance(refs, list), AT + "/files")
    payloads, by_path = {NAME: raw}, {}
    for i, ref in enumerate(refs):
        name = results._file_path(ref, AT + v2.pointer("files", i), NAME)
        v2.require(name not in payloads, AT + v2.pointer("files", i), "Duplicate member path")
        path = root / name
        if sealed is None and any(p.is_symlink() or p.is_junction()
                                  for p in (path, *path.parents) if p != root and p.is_relative_to(root)):
            v2.invalid(name, "Build members must be regular files without links")
        if sealed is not None and name not in sealed:
            raise RevisionError("missing", "Missing build member", name)
        data = reader(name)
        store.verify_digest(data, ref["sha256"], name)
        v2.require(len(data) == ref["bytes"], name, "Member length differs from its descriptor")
        payloads[name], by_path[name] = data, ref
    if sealed is None:
        browser_files = {"thumbs.db", "desktop.ini", ".ds_store"}
        extra = []
        for path in root.rglob("*"):
            name = path.relative_to(root).as_posix()
            if name in payloads:
                continue
            if path.is_symlink() or path.is_junction():
                extra.append(name)
            elif not path.is_dir() and path.name.casefold() not in browser_files:
                extra.append(name)
        v2.require(not extra, AT + "/files", "Unexpected members in build closure", actual=sorted(extra))
    try:
        return _decode(record, payloads, by_path)
    except (ValueError, IndexError, TypeError, KeyError, AttributeError, OverflowError) as exc:
        raise RevisionError("invalid", "Invalid build structure: " + str(exc), NAME) from exc



def _decode(record, payloads, refs):
    used = set()

    def get(ref):
        path = ref["path"]
        v2.require(refs.get(path) == ref, AT + "/files", "Reference is outside the build closure", actual=path)
        used.add(path)
        return payloads[path]

    def array(ref, dtype, columns, count=None):
        get(ref)
        return read_array(payloads, ref, dtype, columns, count)

    scene = record["scene"]
    v2.require(store.is_uuid4(scene["store_id"]) and v2.digest(scene["revision"])
               and scene["format"] == v2.FORMAT and v2.digest(scene["source_capture_digest"]), AT + "/scene")
    v2.require(record["coordinates"] == results.COORDINATES, AT + "/coordinates")
    k = record["physics_length_scale"]
    v2.require(v2._positive(k), AT + "/physics_length_scale")
    profile = record["profile"]
    store.verify_digest(store.canonical(profile["effective"]), profile["effective_sha256"],
                        AT + "/profile/effective_sha256")
    store.verify_digest(get(profile["source_file"]), profile["source_sha256"], AT + "/profile/source_sha256")
    meshes, mesh_records = {}, {}
    for i, info in enumerate(record["meshes"]):
        at = AT + v2.pointer("meshes", i)
        oid = info["object_id"]
        v2.require(store.is_uuid4(oid) and oid not in meshes, at + "/object_id")
        mesh = tetmesh.TetMesh(array(info["nodes"], "<f8", (3,)), array(info["tets"], "<i8", (4,)))
        real_digest = tetmesh.content_sha256(mesh.nodes, mesh.tets)
        if info["content_sha256"] != real_digest:
            raise RevisionError("digest_mismatch", "Tet array digest differs", at + "/content_sha256",
                                info["content_sha256"], real_digest)
        build_mesh.validate_mesh(mesh, at, dict(object_id=oid))
        if info["kind"] == tetmesh.KIND_GENERATED:
            tips = info.get("tip_tets")
            v2.require(isinstance(tips, list) and all(type(x) is int and 0 <= x < len(mesh.tets) for x in tips)
                       and all(a < b for a, b in zip(tips, tips[1:])), at + "/tip_tets",
                       "Expected the mesh's tip tets: strictly increasing tet indices", actual=oid)
        else:
            v2.require("tip_tets" not in info, at + "/tip_tets", "Only a generated mesh has tip tets", actual=oid)
        chosen = profile["effective"]["meshes"].get(oid)
        v2.require(isinstance(chosen, dict) and all(chosen[key] == info[key] for key in
                   ("kind", "content_sha256", "lattice")), AT + "/profile/effective")
        v2.require(v2._positive(info["median_edge_mm"]) and v2._positive(info["spring_offset_febio"]), at)
        meshes[oid], mesh_records[oid] = mesh, info
    v2.require(meshes and set(meshes) == set(profile["effective"]["meshes"]), AT + "/profile/effective")
    materials = record["materials"]
    v2.require(len(materials) == len(meshes) and {m["object_id"] for m in materials} == set(meshes)
               and all(v2.VALUE_CHECKS[key](m[key]) for m in materials for key in MATERIAL), AT + "/materials")
    physical = record["physical"]
    v2.require(set(physical) == {"values", "sources"} and set(physical["values"]) == set(PHYSICAL)
               and physical["sources"] == {field: f"scene.json#/solver/{field}" for field in PHYSICAL},
               AT + "/physical")
    for field, value in physical["values"].items():
        v2.require(v2.VALUE_CHECKS[field](value), AT + v2.pointer("physical", "values", field))
    rests, skins, embeddings, selected, surface_objects, bases, channels = {}, {}, {}, [], {}, {}, set()
    body_ids = {row["object_id"] for row in record["bodies"]}
    for i, surface in enumerate(record["surfaces"]):
        identity, oid = surface["surface_id"], surface["object_id"]
        at = AT + v2.pointer("surfaces", i)
        v2.require(store.is_uuid4(identity) and store.is_uuid4(oid) and identity not in rests, at)
        rest = store.strict_json(get(surface["rest"]), surface["rest"]["path"])
        vertices, faces = rest["vertices_mm"], rest["faces"]
        v2.require(len(vertices) == surface["vertex_count"] and len(faces) == surface["face_count"]
                   and all(v2._vec3(v) for v in vertices)
                   and all(len(f) >= 3 and len(set(f)) == len(f) and
                           all(v2.count(n) and n < len(vertices) for n in f) for f in faces), at + "/rest")
        digest = v2.reference_sha256(vertices, faces)
        if digest != surface["reference_sha256"]:
            raise RevisionError("digest_mismatch", "Rest surface fingerprint differs", surface["rest"]["path"],
                                surface["reference_sha256"], digest)
        rests[identity], surface_objects[identity] = rest, oid
        if oid in body_ids or oid in meshes:
            selected.append(surface)
        e, count = surface["embedding"], len(vertices)
        if e is not None:
            v2.require(oid in meshes, at + "/embedding")
            mesh = meshes[oid]
            embedding = embed.Embedding(array(e["tet"], "<i8", (), count), array(e["nodes"], "<i8", (4,), count),
                                        array(e["bary"], "<f8", (4,), count), array(e["distance_mm"], "<f8", (), count))
            v2.require(np.all((embedding.tet >= 0) & (embedding.tet < len(mesh.tets))) and
                       np.array_equal(mesh.tets[embedding.tet], embedding.nodes) and np.all(embedding.distance_mm >= 0)
                       and np.allclose(embedding.bary.sum(axis=1), 1.0, rtol=0, atol=1e-9), at + "/embedding")
            if mesh_records[oid]["kind"] == tetmesh.KIND_GENERATED:
                v2.require(e["algorithm"] == SCENE_OWNERSHIP and e["ownership_sha256"]
                           == tetmesh.ownership_sha256(embedding.tet, embedding.bary), at + "/embedding",
                           "A generated mesh's embedding is its stored ownership")
            else:
                v2.require(e["algorithm"] == EMBEDDING and "ownership_sha256" not in e, at + "/embedding")
            embeddings.setdefault(oid, {})[identity] = embedding
        if bound := surface["display_binding"]:
            # `physics` under an object without a mesh here is legal: its final is unavailable (object_not_solved)
            v2.require(set(bound) == {"surface_id", "base", "skin"} and bound["surface_id"] == identity
                       and bound["base"] in v2.BASES and oid not in body_ids
                       and (bound["base"] == "physics" or e is None), at + "/display_binding")
            skin = _read_skin(get(bound["skin"]), bound["skin"]["path"], count)
            v2.require(len(set(skin.names)) == len(skin.names) and channels.isdisjoint(skin.names),
                       at + "/display_binding", "Landmark channel is named twice across the display bindings")
            channels.update(skin.names)
            skins.setdefault(oid, {})[identity] = skin
            bases[identity] = bound["base"]
    v2.require(set(embeddings) == set(meshes) and record["result_seed"] == _result_seed(scene, selected),
               AT + "/result_seed")
    bodies, drivers = record["bodies"], record["drivers"]
    driver_ids = {d["id"] for d in drivers}
    channels = [d["channel"] for d in drivers]
    v2.require(len(driver_ids) == len(drivers) and all(v2.valid_channel(channel) for channel in channels)
               and len(set(channels)) == len(drivers), AT + "/drivers")
    direct = {d["id"] for d in drivers if d["blend"] is None}
    for i, d in enumerate(drivers):
        blend = d["blend"]
        v2.require(not blend or (blend["of"] in direct
                   and (blend["relative_to"] is None or blend["relative_to"] in direct)
                   and v2.number(blend["factor"]) and 0 <= blend["factor"] <= 1),
                   AT + v2.pointer("drivers", i, "blend"))
    v2.require(len(body_ids) == len(bodies) and len({b["name"] for b in bodies}) == len(bodies), AT + "/bodies")
    for i, b in enumerate(bodies):
        v2.require(v2._vec3(b["pivot_mm"]) and re.fullmatch(r"[A-Za-z0-9_.-]+", b["name"]) and
                   (v2._positive(b["stub_size_febio"]) if b["solver"] else b["stub_size_febio"] is None) and
                   ((b["motion"] == "prescribed" and b["driver_id"] in driver_ids and b["dofs"] == list(DOFS))
                    or (b["motion"] == "fixed" and b["driver_id"] is None and not b["dofs"])),
                   AT + v2.pointer("bodies", i))
    groups, attachment_rows, hard, identities = [], [], {}, set()
    body_names = {b["object_id"]: b["name"] for b in bodies if b["solver"]}
    for i, entry in enumerate(record["attachments"]):
        at = AT + v2.pointer("attachments", i)
        row = store.strict_json(get(entry["record"]), entry["record"]["path"])
        data = row["group"]
        surface_id = row["source_surface_id"]
        oid = surface_objects.get(surface_id)
        embedding = embeddings.get(oid, {}).get(surface_id)
        v2.require(row["id"] == entry["id"] and store.is_uuid4(row["id"]) and row["id"] not in identities
                   and embedding is not None and row["kind"] in ("hard", "spring")
                   and body_names.get(row["target_object_id"]) == data["target"], at)
        identities.add(row["id"])
        verts, nodes = np.array(data["vertices"], dtype=int), np.array(data["nodes"], dtype=int)
        v2.require(all(v2.count(v) for v in data["vertices"]) and len(verts) > 0
                   and np.all(verts < len(embedding.nodes)) and np.array_equal(np.unique(embedding.nodes[verts]), nodes),
                   at + "/record")
        if row["kind"] == "hard":
            for n in nodes.tolist():
                v2.require(hard.setdefault((oid, n), data["target"]) == data["target"], at)
        v2.require(row["hard_held"] == (nodes.tolist() if row["kind"] == "hard" else []), at)
        group = legacy_v1.Group(data["name"], row["kind"], data["target"], verts, np.array(data["weights"]), nodes,
                               data["clipped"], data["max_distance_mm"], row["stiffness_n_per_mm"],
                               conflicts=data["conflicts"], shared=data["shared"], levels=data["levels"],
                               max_level_error=data["max_level_error"])
        v2.require(re.fullmatch(r"[A-Za-z0-9_.-]+", group.name) and all(v2._positive(x) for x in group.levels), at)
        for n, value, level in data["stiffness"]:
            v2.require(n in nodes and v2._positive(value) and v2.count(level) and level < len(group.levels), at)
            group.stiffness[n], group.level_of[n] = value, level
        groups.append(group)
        attachment_rows.append(row)
    v2.require(used == set(refs), AT + "/files", "Unused members in build closure")
    for row, group in zip(attachment_rows, groups, strict=True):
        oid = surface_objects[row["source_surface_id"]]
        suppressed = [int(n) for n in group.nodes if (oid, int(n)) in hard] if group.kind == "spring" else []
        v2.require(row["hard_suppressed"] == suppressed and not set(suppressed).intersection(group.stiffness),
                   AT + "/attachments")
    anchors = build_numbering.read(record["numbering"], meshes, mesh_records, bodies, attachment_rows, groups,
                                   surface_objects, profile["effective"]["start_id"], k)
    attachments_by_id = {row["id"]: row for row in attachment_rows}
    stiffness_by_edge = {row["id"]: {level["id"]: (level, stiffness) for level, stiffness in
                         zip(row["discrete"], row["group"]["levels"], strict=True)} for row in attachment_rows}
    return Snapshot(record, payloads, meshes, embeddings, rests, groups, hard, anchors, skins,
                    attachments_by_id, stiffness_by_edge, bases)


def create(root, revision, profile_argument, out, expected_store_id=None):
    root, out = Path(root).resolve(), Path(out)
    try:
        identity = store.open_store(root, expected_store_id)
    except RevisionError as exc:
        if exc.details["code"] == "store_mismatch":
            exc.details["at"] = "store.json#/store_id"
        raise
    v2.require(v2.digest(revision), "revision", "Expected a revision SHA-256")
    manifest = store.read_manifest(root, revision)
    if manifest.get("format_version") != v2.FORMAT:
        unsupported("scene.json#/format_version", "Build requires scene format v2", manifest.get("format_version"))
    v2.validate(manifest, admit=False)
    target = out.parent.resolve() / out.name
    v2.require(out.name not in ("", ".", "..") and not target.is_relative_to(root), "--out",
               "Build output must be outside the store")
    if os.path.lexists(target):
        raise RevisionError("conflict", "Build output already exists", "--out")
    record, payloads = _make(root, revision, identity, manifest, profile_argument)
    target.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix=".asrp-build-", dir=target.parent) as temporary:
        stage = Path(temporary) / "build"
        for name, data in payloads.items():
            path = stage / name
            path.parent.mkdir(parents=True, exist_ok=True)
            store.write_new(path, data)
        load(stage)
        if not store.install_new(stage, target):
            raise RevisionError("conflict", "Build output already exists", "--out")
    return dict(build_id=record["build_id"], manifest=NAME, revision=revision, store_id=identity,
                warnings=manifest["warnings"])
