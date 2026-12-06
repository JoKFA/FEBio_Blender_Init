"""The FEBio 4 cold-start writer and the official dynamic free-body example."""

from copy import copy
from dataclasses import replace
from pathlib import Path

import numpy as np

from asrp_core import generate, trajectory
from asrp_core import scene_v2 as v2
from asrp_core.revision_store import RevisionError, strict_json

IDENTITY = np.eye(4).ravel().tolist()


def decode_motion(raw, path, record, skin):
    doc = strict_json(raw, path)
    v2.require(isinstance(doc, dict), path, "Expected a trajectory object")
    at = str(path) + "#"
    if doc.get("format_version") != trajectory.FORMAT_VERSION:
        raise RevisionError("unsupported_format", "Unsupported trajectory format", at + "/format_version",
                            trajectory.FORMAT_VERSION, doc.get("format_version"))
    values = record["solver_defaults"]["values"]
    fps, count, channels = doc.get("fps"), doc.get("frames"), doc.get("drivers")
    v2.require(v2._positive(fps) and fps == values["fps"], at + "/fps", "Motion FPS differs from build")
    v2.require(v2.count(count) and count >= 2, at + "/frames", "A cold start needs at least two frames")
    v2.require(isinstance(channels, dict), at + "/drivers")
    direct = {d["name"]: d["id"] for d in record["drivers"] if not d["blend"]}
    for name, matrices in channels.items():
        loc = at + v2.pointer("drivers", name)
        v2.require(name in direct, loc, "Unknown or non-independent driver", actual=name)
        v2.require(isinstance(matrices, list) and len(matrices) == count, loc, "Wrong driver frame count")
        for frame, matrix in enumerate(matrices):
            item = loc + v2.pointer(frame)
            v2.require(isinstance(matrix, list) and all(v2.number(x) for x in matrix), item)
            problem = trajectory.rigid_problem(matrix)
            v2.require(problem is None, item, problem)
            if frame == 0:
                v2.require(np.max(np.abs(np.asarray(matrix) - IDENTITY)) <= generate.REST_TOLERANCE,
                           item, f"Driver {name!r} must start at rest")
            try:
                generate.rotation_vector(np.asarray(matrix, dtype=float).reshape(4, 4)[:3, :3])
            except generate.GenerateError as exc:
                raise RevisionError("invalid", str(exc), item) from exc
    try:
        motion = trajectory.from_json(doc)
    except (trajectory.TrajectoryError, OverflowError, TypeError) as exc:
        field = "landmarks" if "landmark" in str(exc).lower() else "settle_until_frame"
        raise RevisionError("invalid", str(exc), at + v2.pointer(field)) from exc
    found = trajectory.landmark_translations(motion)
    moves = None
    if found is not None:
        names, tracks = found  # trajectory.from_json already refuses duplicate names.
        v2.require(np.isfinite(tracks).all(), at + "/landmarks/translations_mm",
                   "Landmark translations must be finite")
        v2.require(skin is not None, at + "/landmarks", "Build has no landmark binding")
        columns = {n: i for i, n in enumerate(skin.names)}
        moves = np.zeros((motion.frames, len(columns), 3))
        for i, name in enumerate(names):
            v2.require(name in columns, at + v2.pointer("landmarks", "names", i),
                       "Landmark is not in the build", actual=name)
            moves[:, columns[name]] = tracks[:, i]
    return motion, moves


def _body_motion(record, motion):
    rest = [IDENTITY] * motion.frames
    tracks = {d["id"]: motion.drivers.get(d["name"], rest) for d in record["drivers"] if not d["blend"]}
    present = {d["id"] for d in record["drivers"] if d["name"] in motion.drivers}
    for d in record["drivers"]:
        blend = d["blend"]
        if blend is None:
            continue
        main, relative, factor = blend["of"], blend["relative_to"], blend["factor"]
        tracks[d["id"]] = (trajectory.relative_blend_transforms(tracks[relative], tracks[main], factor)
                           if relative in present else trajectory.blend_transforms(tracks[main], factor))
    return {b["object_id"]: tracks.get(b["driver_id"], rest) for b in record["bodies"]}


def _written_transform(samples, body, k, frames):
    """Recover poses from the exact six frame values sent to FEBio."""
    data = np.array([entry["frame_values"] for entry in samples]).T
    pivot = np.array(body["pivot_mm"])
    matrices = np.repeat(np.eye(4)[None], frames, axis=0)
    for frame, row in enumerate(data):
        rotation = trajectory._exp_rotation(row[3:])
        matrices[frame, :3, :3] = rotation
        matrices[frame, :3, 3] = row[:3] / k + pivot - rotation @ pivot
    return matrices.reshape(frames, 16).tolist()


def write_cold_start(snapshot, motion):
    record, model = snapshot.record, copy(snapshot.static)
    model.bodies = {name: replace(body) for name, body in model.bodies.items()}
    solver = record["solver_defaults"]
    values = solver["values"]
    model.trajectory = motion
    model.fps, model.frames, model.substeps = float(values["fps"]), motion.frames, int(values["substeps_per_frame"])
    model.rhoi, model.mass_damping = values["numerical_damping_rhoi"], values["damping"]
    model.gravity, model.smooth_motion = values["gravity_mm_per_s2"], values["motion_between_frames"] == "smooth"
    tracks = _body_motion(record, motion)
    for b in record["bodies"]:
        if b["solver"] and b["motion"] == "prescribed":
            model.bodies[b["name"]].transforms = tracks[b["object_id"]]
    curves = []
    model.feb_text = generate._feb(model, material=record["materials"][0], samples=curves, control=solver)
    by_body = {b["name"]: b for b in record["bodies"]}
    ids = {n["name"]: n["controllers"] for n in record["numbering"]["body_rows"]}
    for curve in curves:
        b = by_body[curve["body"]]
        v2.require(ids[b["name"]][curve["dof"]] == curve["controller_id"], "build.json#/numbering")
        curve.update(object_id=b["object_id"], driver_id=b["driver_id"], mode=values["motion_between_frames"])
    for b in record["bodies"]:
        samples = [curve for curve in curves if curve["object_id"] == b["object_id"]]
        if samples:
            tracks[b["object_id"]] = _written_transform(samples, b, model.k, model.frames)
            model.bodies[b["name"]].transforms = tracks[b["object_id"]]
    return model, tracks, dict(format="asrp-cold-start-samples/1", build_id=record["build_id"],
                               fps=model.fps, frames=model.frames, physics_length_scale=model.k,
                               substeps_per_frame=model.substeps, curves=curves)


def write_official_dy01(path: Path) -> None:
    """Express Verify/dy01.feb as a free neo-Hookean tet4 body, using the pinned source's actual load."""
    nodes = np.array([(x, y, z) for x in (-0.5, 0.5) for y in (-0.5, 0.5) for z in (0., 1.)])
    tets = [(0, 4, 6, 7), (0, 6, 2, 7), (0, 2, 3, 7), (0, 3, 1, 7), (0, 1, 5, 7), (0, 5, 4, 7)]
    node_lines = generate.solid_nodes(nodes, 1.0)
    material = generate.solid_material("tissue", dict(density_t_per_mm3=1000, E_mpa=1, nu=0))
    elements = generate.solid_elements("tissue", tets)
    extension = "      <extend>CONSTANT</extend>\n"
    ramp = [(0, 0), (1, 1)]
    curves = [generate.load_controller(i, f"LC{i}", ramp, "SMOOTH", extension) for i in (1, 2)]
    curves.append(generate.load_controller(3, "LC3", [(0, 1), (1, 1)], extension=extension))
    control = generate.dynamic_control(
        10, 0.1, plot="PLOT_MAJOR_ITRS", output="OUTPUT_MAJOR_ITRS", retries=5, opt_iter=10, dtmin=0.01,
        plot_range="0,-1",
        solver_settings=(
            "<equation_scheme>staggered</equation_scheme>",
            "<lstol>0.9</lstol>", "<lsmin>0.01</lsmin>", "<lsiter>5</lsiter>", "<max_refs>15</max_refs>",
            "<dtol>0.001</dtol>", "<etol>0.01</etol>", "<rtol>0</rtol>",
            "<rhoi>-2</rhoi>", "<alpha>1</alpha>", "<beta>0.25</beta>", "<gamma>0.5</gamma>",
            '<qn_method type="BFGS"><max_ups>10</max_ups></qn_method>',
        ),
    )
    loads = generate.load_section(generate.body_load("const", ['<x lc="1">0</x>', '<y lc="2">0</y>', '<z lc="3">1</z>']))
    text = f"""<?xml version="1.0" encoding="ISO-8859-1"?>
<febio_spec version="4.0">
  <Module type="solid"/>
{control}
  <Material>
{material}
  </Material>
  <Mesh>
    <Nodes name="all">
{chr(10).join(node_lines)}
    </Nodes>
{elements}
  </Mesh>
  <MeshDomains>
    <SolidDomain name="tissue" mat="tissue"/>
  </MeshDomains>
{loads}
  <LoadData>
{chr(10).join(curves)}
  </LoadData>
{generate.node_output()}
</febio_spec>
"""
    path.write_text(text, encoding="ascii", newline="\n")
