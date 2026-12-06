"""Seal the static legacy-v1 computation and load a verified snapshot for replay."""

import os
import re
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace

import numpy as np

from asrp_core import build_mesh, embed, generate, results, skinning, tetmesh
from asrp_core import revision_store as store
from asrp_core import scene_v2 as v2
from asrp_core.revision_store import RevisionError

NAME = "build.json"
FORMAT = "asrp-build/1"
WRITER = "asrp-febio/1"
AT = NAME + "#"
DOFS = ("x", "y", "z", "Ru", "Rv", "Rw")
MATERIAL = ("density_t_per_mm3", "E_mpa", "nu")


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


def _labels(manifest, table):
    return {row["id"]: v2._source_key(table, row, False).rsplit("/", 1)[-1] for row in manifest[table]}


def _body_tables(manifest, targets):
    labels = _labels(manifest, "drivers")
    drivers = {}
    for row in manifest["drivers"]:
        blend, hinge = row["blend"], row["hinge"]
        drivers[row["id"]] = dict(id=row["id"], name=labels[row["id"]], hinge=_values(hinge) if hinge else None,
                                  blend=dict(of=blend["of"], relative_to=blend["relative_to"],
                                             factor=blend["factor"]["value"]) if blend else None,
                                  absent_means_rest=row["absent_means_rest"]["value"])
    for i, d in enumerate(drivers.values()):
        blend = d["blend"]
        if blend and any(drivers[key]["blend"] for key in (blend["of"], blend["relative_to"]) if key is not None):
            v2.invalid(f"scene.json#/drivers/{i}/blend", "A blend needs direct drivers", actual=d["id"])
    labels = _labels(manifest, "objects")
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
        bodies[identity] = dict(object_id=identity, surface_id=row["surface_id"], name=labels[identity],
                                driver_id=driver_id, motion="prescribed" if prescribed else "fixed",
                                pivot_mm=pivot, solver=identity in targets, dofs=list(DOFS) if prescribed else [])
    return list(drivers.values()), [bodies[key] for key in targets] + [
        body for key, body in bodies.items() if key not in targets]


def _edge_inputs(manifest, objects, surface, blobs):
    edges, inputs = [], []
    labels = _labels(manifest, "objects")
    edge_labels = _labels(manifest, "attachments")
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
        v2.require(row["source_surface_id"] == surface["id"] and weights["blob"] is not None,
                   loc, "Expected a weight map on the tissue surface", actual=identity)
        if weights["default"] != 0:
            raise RevisionError("unsupported", "legacy-v1 requires a zero attachment weight default",
                                loc, expected=0, actual=weights["default"])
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
        inputs.append(SimpleNamespace(name=name, kind=kind, target=labels[target], weights=order,
                                      stiffness=SimpleNamespace(value=stiffness)))
        edges.append(dict(id=identity, source_surface_id=surface["id"], target_object_id=target, order=order,
                          stiffness_n_per_mm=stiffness, kind=kind))
    return edges, inputs


def _static(mesh, k, h, delta, bodies, groups, hard):
    by_name = {b["name"]: generate.Body(b["name"], b["motion"], b["driver_id"], np.array(b["pivot_mm"]), None)
               for b in bodies if b["solver"]}
    return SimpleNamespace(mesh=mesh, k=k, median_edge_mm=h, delta=delta, bodies=by_name, groups=groups, hard=hard)


def _numbering(model, body_rows):
    _, bodies, springs, anchors = generate.allocate_nodes(model)
    nodes, elements = len(model.mesh.nodes), len(model.mesh.tets)
    controller, discrete = 3, 1
    by_name = {b.name: b for b in bodies}
    rigid = []
    for row in body_rows:
        name = row["name"]
        body = by_name.get(name)
        if body is None:
            rigid.append(dict(object_id=row["object_id"], name=name, material=None, element=None, stub=[],
                              controllers={}, boundary=[], nodesets={}, domain=None, anchors=[]))
            continue
        dofs = row["dofs"]
        ids = dict(zip(dofs, range(controller, controller + len(dofs)), strict=True))
        controller += len(dofs)
        held = [node + 1 for node, target in sorted(model.hard.items()) if target == name]
        rigid.append(dict(object_id=row["object_id"], name=name, material=body.material_id,
                          element=elements + body.material_id - 1, stub=body.stub, controllers=ids,
                          boundary=[f"{name}_{dof}" for dof in (dofs or ["fixed"])],
                          nodesets={f"{label}_{name}": points for label, points in
                                    (("hard", held), ("anchors", anchors[name])) if points},
                          domain=f"rb_{name}", anchors=anchors[name]))
    translated = []
    for group in model.groups:
        levels = []
        for level in range(len(group.levels)):
            levels.append(dict(id=discrete, name=f"springs_{group.name}_{level}",
                               pairs=[[sp.node + 1, sp.anchor, sp.axis] for sp in springs
                                      if sp.group == group.name and sp.level == level]))
            discrete += 1
        translated.append(dict(name=group.name, levels=levels))
    return dict(tissue_nodes=[1, nodes], tissue_elements=[1, elements], node_count=model.node_count,
                display_node_ids=list(range(1, model.node_count + 1)), body_rows=rigid, edges=translated,
                tissue_material=1, tissue_domain="tissue", gravity_controller=1, must_points_controller=2)


def _seal_edges(payloads, edges, model, e, numbering):
    refs = []
    for edge, g, translated in zip(edges, model.groups, numbering["edges"], strict=True):
        support = [dict(vertex=int(i), weight=float(w), point_mm=model.display[i].tolist(),
                        nodes=e.nodes[i].tolist(), bary=e.bary[i].tolist(),
                        share=embed.spread(e.bary[i:i + 1])[0].tolist() if g.kind == "spring" else None)
                   for i, w in zip(g.vertices, g.weights, strict=True)]
        group = dict(name=g.name, target=g.target, vertices=g.vertices.tolist(), weights=g.weights.tolist(),
                     nodes=g.nodes.tolist(), clipped=g.clipped, max_distance_mm=g.max_distance_mm,
                     conflicts=g.conflicts, shared=g.shared, levels=g.levels, max_level_error=g.max_level_error,
                     stiffness=[[n, value, g.level_of[n]] for n, value in sorted(g.stiffness.items())])
        record = dict(**edge, group=group, support=support, discrete=translated["levels"],
                      hard_held=[int(n) for n in g.nodes if model.hard.get(int(n)) == g.target]
                      if g.kind == "hard" else [],
                      hard_suppressed=[int(n) for n in g.nodes if int(n) in model.hard] if g.kind == "spring" else [],
                      target_triangle=None, beta=None, area_mm2=None, applicability="legacy_stored_stiffness",
                      spring_offset_febio=model.delta)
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
    solver = manifest["solver"]
    defaults = dict(numerical_damping_rhoi=generate.RHOI, motion_between_frames="linear")
    values_solver = {**defaults, **{key: value for key, value in _values(solver).items()
                                  if value is not None or key not in defaults}}
    for field in ("fps", "substeps_per_frame", "gravity_mm_per_s2", "damping"):
        v2.require(field in values_solver, f"scene.json#/solver/{field}/value", "Required solver setting is absent")
    return scale, dict(id=material["id"], object_id=tissue["id"], **{k: values[k] for k in MATERIAL}), dict(
        values=values_solver, sources=solver, defaults=defaults, max_retries=generate.MAX_RETRIES,
        opt_iter=generate.OPT_ITER, dtmin_fraction=generate.DTMIN_FRACTION,
        smooth_samples_per_substep=generate.SMOOTH_SAMPLES_PER_SUBSTEP)


def _seal_surfaces(root, manifest, payloads, blobs, tissue, e):
    out = []
    for row in manifest["surfaces"]:
        raw = blobs[row["mesh"]["sha256"]]
        v2.read_surface(root, row, raw)
        base = f"surfaces/{row['id']}"
        rest = member(payloads, f"{base}/rest.json", v2.REST, raw)
        info = dict(surface_id=row["id"], object_id=row["object_id"], reference_sha256=row["reference_sha256"],
                    vertex_count=row["vertex_count"], face_count=row["face_count"], rest=rest,
                    order_scope="archived_reference", embedding=None, display_binding=None)
        if row["id"] == tissue["surface_id"]:
            info["embedding"] = dict(algorithm="asrp-tet-embedding/1",
                                     **{key: array_file(payloads, f"{base}/{key}.npy", dtype, getattr(e, key))
                                        for key, dtype in (("tet", "<i8"), ("nodes", "<i8"), ("bary", "<f8"),
                                                           ("distance_mm", "<f8"))})
            binding = manifest["display_binding"]
            if binding is not None:
                v2.require(binding["surface_id"] == row["id"], "scene.json#/display_binding")
                data = blobs[binding["blob"]["sha256"]]
                skin = _read_skin(data, "scene.json#/display_binding", row["vertex_count"])
                positions = np.asarray(binding["rest_positions_mm"]["value"])
                v2.require(positions.shape == skin.rest_world[:, :3, 3].shape and
                           np.allclose(skin.rest_world[:, :3, 3], positions, rtol=0, atol=1e-9),
                           "scene.json#/display_binding")
                info["display_binding"] = member(payloads, f"{base}/binding.json", v2.SKIN, data)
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
    if len(tissues) != 1 or manifest["origin"]["kind"] != "scene_v1":
        unsupported("scene.json#/objects", "legacy-v1 requires one migrated tissue")
    index, tissue = tissues[0]
    at = f"scene.json#/objects/{index}/preferred_tet"
    profile_bytes, profile_path, default, overrides = build_mesh.profile(profile_argument, {tissue["id"]})
    rule = overrides.get(tissue["id"], default)
    blobs = _blob_closure(root, manifest, tissue, rule, at)
    v2.validate(manifest)
    surface = next(row for row in manifest["surfaces"] if row["id"] == tissue["surface_id"])
    rest = v2.read_surface(root, surface, blobs[surface["mesh"]["sha256"]])
    mesh, detail, seam = build_mesh.select(rule, profile_path, manifest, tissue, surface, rest, blobs, at)
    display = np.asarray(rest["vertices_mm"], dtype=float)
    e = embed.embed(mesh, display)
    h = float(tetmesh.quality(mesh).median_edge_mm)
    worst = int(np.argmax(e.distance_mm))
    v2.require(e.distance_mm[worst] <= generate.MAX_DISTANCE_EDGES * h,
               f"scene.json#/surfaces/{manifest['surfaces'].index(surface)}/mesh",
               "Display vertex is too far from the tet mesh", actual=dict(object_id=tissue["id"], row=worst))
    k, material, solver = _parameters(manifest, tissue)
    v2.require(all(re.fullmatch(r"[A-Za-z0-9_.-]+", name) for name in _labels(manifest, "objects").values()),
               "scene.json#/objects", "Object names passed to FEBio must be ASCII labels")
    edges, inputs = _edge_inputs(manifest, objects, surface, blobs)
    drivers, bodies = _body_tables(manifest, dict.fromkeys(edge["target_object_id"] for edge in edges))
    try:
        groups, ownership = generate.attachment_groups(inputs, mesh, e)
    except generate.GenerateError as exc:
        raise RevisionError("invalid", str(exc), "scene.json#/attachments") from exc
    hard = {n: target for n, (target, _) in ownership.items()}
    delta = generate.SPRING_OFFSET_EDGES * h * k
    model = _static(mesh, k, h, delta, bodies, groups, hard)
    model.display = display
    numbering = _numbering(model, bodies)
    payloads = {}
    detail.update(nodes=array_file(payloads, "mesh/nodes.npy", "<f8", mesh.nodes),
                  tets=array_file(payloads, "mesh/tets.npy", "<i8", mesh.tets),
                  median_edge_mm=h, spring_offset_febio=delta)
    surfaces = _seal_surfaces(root, manifest, payloads, blobs, tissue, e)
    attachments = _seal_edges(payloads, edges, model, e, numbering)
    profile_ref = member(payloads, "profile.json", build_mesh.FORMAT, profile_bytes)
    effective = dict(implementation=build_mesh.LEGACY, meshes={tissue["id"]: dict(rule=rule, kind=detail["kind"],
                     content_sha256=detail["content_sha256"], lattice=detail["lattice"], separation=seam)},
                     embed_distance_edges=generate.MAX_DISTANCE_EDGES, spring_offset_edges=generate.SPRING_OFFSET_EDGES,
                     spring_level_tolerance=generate.SPRING_LEVEL_TOLERANCE)
    scene = dict(store_id=store_id, revision=revision, format=v2.FORMAT,
                 source_capture_digest=manifest["origin"]["sha256"])
    public_objects = {tissue["id"], *(b["object_id"] for b in bodies)}
    seed = _result_seed(scene, [s for s in surfaces if s["object_id"] in public_objects])
    record = dict(format=FORMAT, scene=scene, coordinates=results.COORDINATES, physics_length_scale=k,
                  profile=dict(name=build_mesh.LEGACY, source="bundled" if profile_path is None else "file",
                               source_sha256=profile_ref["sha256"], source_file=profile_ref, effective=effective,
                               effective_sha256=store.sha256(store.canonical(effective))),
                  mesh=detail, surfaces=surfaces, attachments=attachments, materials=[material], bodies=bodies,
                  drivers=drivers, numbering=numbering, backend=dict(writer_version=WRITER, xml_version="4.0",
                                                   numeric="float-repr", length_conversion="geometric_mm_times_scale"),
                  solver_defaults=solver, result_seed=seed)
    refs = [profile_ref, detail["nodes"], detail["tets"], *(item["record"] for item in attachments)]
    for item in surfaces:
        refs.append(item["rest"])
        if item["embedding"]:
            refs.extend(ref for ref in item["embedding"].values() if isinstance(ref, dict))
        if item["display_binding"]:
            refs.append(item["display_binding"])
    record["files"] = sorted(refs, key=lambda ref: ref["path"])
    record["build_id"] = store.sha256(store.canonical(record))
    payloads[NAME] = store.canonical(record)
    return record, payloads


@dataclass
class Snapshot:
    record: dict
    files: dict[str, bytes]
    mesh: tetmesh.TetMesh
    embedding: embed.Embedding
    rests: dict
    static: SimpleNamespace
    skin: skinning.Skin | None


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
    info = record["mesh"]
    mesh = tetmesh.TetMesh(array(info["nodes"], "<f8", (3,)), array(info["tets"], "<i8", (4,)))
    real_digest = tetmesh.content_sha256(mesh.nodes, mesh.tets)
    if info["content_sha256"] != real_digest:
        raise RevisionError("digest_mismatch", "Tet array digest differs", AT + "/mesh/content_sha256",
                            info["content_sha256"], real_digest)
    build_mesh.validate_mesh(mesh, AT + "/mesh", dict(object_id=info["object_id"]))
    chosen = profile["effective"]["meshes"].get(info["object_id"])
    v2.require(isinstance(chosen, dict) and all(chosen[key] == info[key] for key in
               ("kind", "content_sha256", "lattice")), AT + "/profile/effective")
    materials = record["materials"]
    v2.require(len(materials) == 1 and materials[0]["object_id"] == info["object_id"] and all(
        v2.VALUE_CHECKS[key](materials[0][key]) for key in MATERIAL), AT + "/materials")
    solver = record["solver_defaults"]
    values = solver["values"]
    required = {"fps", "substeps_per_frame", "gravity_mm_per_s2", "damping", "numerical_damping_rhoi",
                "motion_between_frames"}
    v2.require(required.issubset(values) and v2._positive(solver["dtmin_fraction"])
               and solver["dtmin_fraction"] <= 1 and all(v2.count(solver[field]) and solver[field] > 0
               for field in ("max_retries", "opt_iter", "smooth_samples_per_substep")), AT + "/solver_defaults")
    for field, value in values.items():
        v2.require(v2.VALUE_CHECKS[field](value), AT + v2.pointer("solver_defaults", "values", field))
    rests, skin, embedding, selected = {}, None, None, []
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
        rests[identity] = rest
        if oid in body_ids or oid == info["object_id"]:
            selected.append(surface)
        if surface["embedding"] is not None:
            v2.require(embedding is None and oid == info["object_id"], at + "/embedding")
            e, count = surface["embedding"], len(vertices)
            embedding = embed.Embedding(array(e["tet"], "<i8", (), count), array(e["nodes"], "<i8", (4,), count),
                                        array(e["bary"], "<f8", (4,), count),
                                        array(e["distance_mm"], "<f8", (), count))
            v2.require(np.all((embedding.tet >= 0) & (embedding.tet < len(mesh.tets))) and
                       np.array_equal(mesh.tets[embedding.tet], embedding.nodes)
                       and np.all(embedding.distance_mm >= 0)
                       and np.allclose(embedding.bary.sum(axis=1), 1.0, rtol=0, atol=1e-9), at + "/embedding")
            if surface["display_binding"]:
                ref = surface["display_binding"]
                skin = _read_skin(get(ref), ref["path"], count)
    v2.require(embedding is not None and record["result_seed"] == _result_seed(scene, selected), AT + "/result_seed")
    bodies, drivers = record["bodies"], record["drivers"]
    driver_ids = {d["id"] for d in drivers}
    v2.require(len(driver_ids) == len(drivers) and len({d["name"] for d in drivers}) == len(drivers), AT + "/drivers")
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
                   ((b["motion"] == "prescribed" and b["driver_id"] in driver_ids and b["dofs"] == list(DOFS))
                    or (b["motion"] == "fixed" and b["driver_id"] is None and not b["dofs"])),
                   AT + v2.pointer("bodies", i))
    groups, hard, identities = [], {}, set()
    body_names = {b["object_id"]: b["name"] for b in bodies if b["solver"]}
    for i, entry in enumerate(record["attachments"]):
        at = AT + v2.pointer("attachments", i)
        row = store.strict_json(get(entry["record"]), entry["record"]["path"])
        data = row["group"]
        v2.require(row["id"] == entry["id"] and store.is_uuid4(row["id"]) and row["id"] not in identities
                   and row["source_surface_id"] in rests and row["kind"] in ("hard", "spring")
                   and body_names.get(row["target_object_id"]) == data["target"], at)
        identities.add(row["id"])
        verts, nodes = np.array(data["vertices"], dtype=int), np.array(data["nodes"], dtype=int)
        v2.require(all(v2.count(v) for v in data["vertices"]) and len(verts) > 0
                   and np.all(verts < len(embedding.nodes)) and np.array_equal(np.unique(embedding.nodes[verts]), nodes),
                   at + "/record")
        if row["kind"] == "hard":
            for n in nodes.tolist():
                v2.require(hard.setdefault(n, data["target"]) == data["target"], at)
        group = generate.Group(data["name"], row["kind"], data["target"], verts, np.array(data["weights"]), nodes,
                               data["clipped"], data["max_distance_mm"], row["stiffness_n_per_mm"],
                               conflicts=data["conflicts"], shared=data["shared"], levels=data["levels"],
                               max_level_error=data["max_level_error"])
        v2.require(re.fullmatch(r"[A-Za-z0-9_.-]+", group.name) and all(v2._positive(x) for x in group.levels), at)
        for n, value, level in data["stiffness"]:
            v2.require(n in nodes and v2._positive(value) and v2.count(level) and level < len(group.levels), at)
            group.stiffness[n], group.level_of[n] = value, level
        groups.append(group)
    v2.require(used == set(refs), AT + "/files", "Unused members in build closure")
    v2.require(v2._positive(info["median_edge_mm"]) and v2._positive(info["spring_offset_febio"]), AT + "/mesh")
    static = _static(mesh, k, info["median_edge_mm"], info["spring_offset_febio"], bodies, groups, hard)
    v2.require(record["numbering"] == _numbering(static, bodies), AT + "/numbering",
               "Numbering differs from the sealed static model")
    return Snapshot(record, payloads, mesh, embedding, rests, static, skin)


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
