"""The FEBio 4 cold-start writer and the official dynamic free-body example."""

import math
from pathlib import Path
from xml.sax.saxutils import escape

import numpy as np

from asrp_core import febio, trajectory
from asrp_core import scene_v2 as v2
from asrp_core.revision_store import RevisionError, strict_json

FEBIO_GRAVITY_SIGN = -1.0  # docs/05 pit 1: FEBio's const body load acts opposite to the manual
REST_TOLERANCE = 1e-9  # frame 0 of every motion must be the rest pose (identity) to this
RIGID_DENSITY = 1e-9  # t/mm^3; no meaning, every rigid body is fixed or fully prescribed
IDENTITY = np.eye(4).ravel().tolist()
RIGID_DOFS = ("Rx", "Ry", "Rz", "Ru", "Rv", "Rw")


def decode_motion(raw, path, record, skin):
    doc = strict_json(raw, path)
    v2.require(isinstance(doc, dict), path, "Expected a trajectory object")
    at = str(path) + "#"
    if doc.get("format_version") != trajectory.FORMAT_VERSION:
        raise RevisionError("unsupported_format", "Unsupported trajectory format", at + "/format_version",
                            trajectory.FORMAT_VERSION, doc.get("format_version"))
    values = record["physical"]["values"]
    fps, count, channels = doc.get("fps"), doc.get("frames"), doc.get("drivers")
    v2.require(v2._positive(fps) and fps == values["fps"], at + "/fps", "Motion FPS differs from build")
    v2.require(v2.count(count) and count >= 2, at + "/frames", "A cold start needs at least two frames")
    v2.require(isinstance(channels, dict), at + "/drivers")
    direct = {d["channel"] for d in record["drivers"] if not d["blend"]}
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
                v2.require(np.max(np.abs(np.asarray(matrix) - IDENTITY)) <= REST_TOLERANCE,
                           item, f"Driver {name!r} must start at rest")
        try:
            rotation_track(matrices)
        except RotationStep as exc:
            raise RevisionError("invalid", str(exc), loc + v2.pointer(exc.row)) from exc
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
    tracks = {d["id"]: motion.drivers.get(d["channel"], rest) for d in record["drivers"] if not d["blend"]}
    present = {d["id"] for d in record["drivers"] if d["channel"] in motion.drivers}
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


def _x(name: str) -> str:
    """A scene name written into the .feb (attribute or text): XML-escaped. Scene validation already limits names to
    letters, digits, _ - . ; this is the second line of defence."""
    return escape(name, {'"': "&quot;"})


def _num(v) -> str:
    """A number as FEBio reads it: Python's float repr (round-trips exactly), never a numpy repr."""
    return repr(float(v))


def _vec(p) -> str:
    return ",".join(_num(c) for c in p)


def _matrix(m) -> tuple[np.ndarray, np.ndarray]:
    a = np.array(m, dtype=float).reshape(4, 4)
    return a[:3, :3], a[:3, 3]


def proper_rotation(r) -> np.ndarray:
    """The rotation nearest to an admitted 3x3 part (its polar factor). One that is a rotation already, to the last
    digits, is returned as it is, so exact input keeps its bytes."""
    r = np.asarray(r, dtype=float).reshape(3, 3)
    if np.max(np.abs(r @ r.T - np.eye(3))) <= 1e-15:
        return r
    u, _, vt = np.linalg.svd(r)
    if np.linalg.det(u @ vt) < 0:  # never for an admitted matrix (its determinant is positive)
        u[:, -1] = -u[:, -1]
    return u @ vt


def effective_pose(m) -> list[float]:
    """The one pose an admitted 16-number row stands for: nearest rotation, the translation as given, a last row of
    exactly 0 0 0 1, and no negative zero. The same list is judged, hashed, sampled, solved and displayed."""
    a = np.asarray(m, dtype=float).reshape(4, 4)
    rows = np.concatenate((proper_rotation(a[:3, :3]), a[:3, 3:4]), axis=1)
    return [float(v) + 0.0 for v in rows.ravel()] + [0.0, 0.0, 0.0, 1.0]


def rotation_vector(r, previous=None) -> np.ndarray:
    """log(R) as FEBio receives it: axis times angle (rad), the principal value (angle 0..pi), exact near a half turn.

    The angle is atan2 of the skew part's length and the trace term. The axis comes from the skew part while the turn
    is under a quarter, and from the symmetric part (cos I + (1 - cos) n n^T) above it, where the skew part fades.
    Within 1e-9 rad of a half turn the two directions are one rotation: the side nearer to `previous` (the frame
    before's vector) is taken, and +n when there is none to go by."""
    r = proper_rotation(r)
    vee = np.array([r[2, 1] - r[1, 2], r[0, 2] - r[2, 0], r[1, 0] - r[0, 1]])
    s = float(np.linalg.norm(vee)) / 2
    c = (float(np.trace(r)) - 1) / 2
    angle = math.atan2(s, c)
    if c > 0:
        # Under a quarter turn the trace formula is well conditioned; keeping it exactly keeps the sealed solver
        # inputs (T-43 baselines, jaw turns of a few degrees) byte for byte.
        angle = math.acos(max(-1.0, min(1.0, c)))
        return vee / 2 if angle < 1e-12 else vee * (angle / (2 * math.sin(angle))) + 0.0
    outer = ((r + r.T) / 2 - c * np.eye(3)) / (1 - c)  # n n^T
    column = int(np.argmax(np.diag(outer)))
    axis = outer[:, column] / math.sqrt(outer[column, column])
    if math.pi - angle < 1e-9:
        angle = math.pi
        if previous is not None and float(axis @ np.asarray(previous, dtype=float)) < 0:
            axis = -axis
    elif float(axis @ vee) < 0:
        axis = -axis
    return axis * angle + 0.0  # no negative zero among the values that are sampled and hashed


def rotation_track(poses, previous=None) -> list[np.ndarray]:
    """The rotation vectors of consecutive frames of one rigid track. FEBio interpolates the three components between
    frames, so two neighbours must be less than a half turn apart: past it the principal value flips to the other side
    and the body would swing back almost a full turn. Raises `RotationStep` naming the later frame's row. `previous`
    is the vector of the frame before row 0, known when row 0 continues a parent state."""
    out = []
    for i, pose in enumerate(poses):
        w = rotation_vector(np.asarray(pose, dtype=float).reshape(4, 4)[:3, :3], previous)
        if previous is not None and float(np.linalg.norm(w - np.asarray(previous, dtype=float))) >= math.pi:
            raise RotationStep(i, "The turn from the frame before is a half turn or more; FEBio interpolates rotation "
                               "vectors by component and would swing the body back the long way. Turn in smaller "
                               "steps")
        out.append(w)
        previous = w
    return out


class RotationStep(ValueError):
    def __init__(self, row, message):
        super().__init__(message)
        self.row = row


def seam_rotation(prior, driver_id, channel):
    """The rotation vector a parent state ended on for one driver: what FEBio was sent when a solver body carries all
    three turn curves of that driver, otherwise the vector of the sealed end pose."""
    sent = {c["dof"]: c["frame_values"][-1] for c in prior["curves"] if c["driver_id"] == driver_id}
    if all(dof in sent for dof in ("Ru", "Rv", "Rw")):
        return np.array([sent["Ru"], sent["Rv"], sent["Rw"]])
    try:
        return rotation_track(prior["drivers"][channel])[-1]
    except RotationStep:  # a published parent passed this rule; only the end value is wanted here
        return rotation_vector(np.asarray(prior["drivers"][channel][-1], dtype=float).reshape(4, 4)[:3, :3])


def hermite_tangents(values) -> list[float]:
    """Slopes (per frame interval) of a monotone cubic Hermite curve through `values`, one per frame (T-33). Inside:
    the slope through the two neighbours, limited to 3 x the smaller of the two secants, and 0 at a local extreme or a
    plateau (the same rule tools/head_shake_motion.py draws its curve with), so the curve never leaves the band
    between two neighbouring values (no overshoot: a bone held still stays still). At the two ends: the one secant."""
    v = [float(x) for x in values]
    n = len(v)
    if n < 2:
        return [0.0] * n
    secant = [v[i + 1] - v[i] for i in range(n - 1)]
    out = [secant[0]]
    for i in range(1, n - 1):
        a, b = secant[i - 1], secant[i]
        if a * b <= 0:
            out.append(0.0)
            continue
        limit = 3 * min(abs(a), abs(b))
        out.append(math.copysign(min(abs((v[i + 1] - v[i - 1]) / 2), limit), a))
    out.append(secant[-1])
    return out


def smooth_samples(times, values, per_frame: int) -> list[tuple[float, float]]:
    """The monotone cubic Hermite curve (`hermite_tangents`) through (times, values), sampled at `per_frame` equal pieces
    in every interval between two frames: [(t, value)] with the frame points themselves among the samples, to the bit."""
    m = hermite_tangents(values)
    pts = [(times[0], float(values[0]))]
    for i in range(len(times) - 1):
        t0, t1, v0, v1 = times[i], times[i + 1], float(values[i]), float(values[i + 1])
        for j in range(1, per_frame + 1):
            if j == per_frame:
                pts.append((t1, v1))
                continue
            s = j / per_frame
            pts.append((t0 + (t1 - t0) * s,
                        (2 * s**3 - 3 * s**2 + 1) * v0 + (s**3 - 2 * s**2 + s) * m[i]
                        + (-2 * s**3 + 3 * s**2) * v1 + (s**3 - s**2) * m[i + 1]))
    return pts


def solid_nodes(nodes, scale, *, start_id=1):
    return [f'      <node id="{i}">{_vec(p * scale)}</node>' for i, p in enumerate(nodes, start_id)]


def solid_material(name, material, *, identity=1):
    return f"""    <material id="{identity}" name="{_x(name)}" type="neo-Hookean">
      <density>{_num(material["density_t_per_mm3"])}</density>
      <E>{_num(material["E_mpa"])}</E>
      <v>{_num(material["nu"])}</v>
    </material>"""


def solid_elements(name, tets, *, start_id=1, first_node=1):
    rows = "\n".join(f'      <elem id="{i}">{",".join(str(int(c) + first_node) for c in tet)}</elem>'
                     for i, tet in enumerate(tets, start_id))
    return f'    <Elements type="tet4" name="{_x(name)}">\n{rows}\n    </Elements>'


def load_controller(identity, name, points, interpolation="LINEAR", extension=""):
    rows = "\n".join(f"        <pt>{_num(t)},{_num(v)}</pt>" for t, v in points)
    return (f'    <load_controller id="{identity}" name="{name}" type="loadcurve">\n'
            f"      <interpolate>{interpolation}</interpolate>\n{extension}      <points>\n"
            f"{rows}\n      </points>\n    </load_controller>")


def dynamic_control(steps, dt, *, plot, output, retries, opt_iter, dtmin, solver_settings,
                    dtmax_controller=None, plot_range=None, analysis="DYNAMIC"):
    """Write a dynamic solid Control block, with the caller's time and solver settings."""
    controller = "" if dtmax_controller is None else f' lc="{dtmax_controller}"'
    plot_span = "" if plot_range is None else f"    <plot_range>{plot_range}</plot_range>\n"
    settings = "\n".join(f"      {line}" for line in solver_settings)
    return f"""  <Control>
    <analysis>{analysis}</analysis>
    <time_steps>{steps}</time_steps>
    <step_size>{_num(dt)}</step_size>
{plot_span}    <plot_level>{plot}</plot_level>
    <output_level>{output}</output_level>
    <time_stepper type="default">
      <max_retries>{retries}</max_retries>
      <opt_iter>{opt_iter}</opt_iter>
      <dtmin>{_num(dtmin)}</dtmin>
      <dtmax{controller}>{_num(dt)}</dtmax>
    </time_stepper>
    <solver type="solid">
{settings}
    </solver>
  </Control>"""


def body_load(kind, parameters, *, name=None):
    label = "" if name is None else f' name="{_x(name)}"'
    rows = "\n".join(f"      {parameter}" for parameter in parameters)
    return f'    <body_load{label} type="{kind}">\n{rows}\n    </body_load>'


def load_section(*loads):
    entries = "\n".join(loads)
    return f"  <Loads>\n{entries}\n  </Loads>"


def node_output(node_ids, node_count):
    ids = sorted(set(node_ids))
    if not ids:
        return ""
    selection = ("/>" if ids == list(range(1, node_count + 1))
                 else f">{','.join(map(str, ids))}</node_data>")
    return f"""  <Output>
    <logfile>
      <node_data data="x;y;z" name="{febio.NODE_DATA_NAME}" delim="," file="{febio.NODE_DATA_FILE}"{selection}
    </logfile>
  </Output>"""


def rigid_motion(bodies, body_rows, tracks, k, times, samples_per_frame, previous=None):
    """`previous`: object ID -> the rotation vector of the frame before row 0 (a continuation), see rotation_track."""
    rigid, curves = [], []
    for body in bodies:
        if not body["solver"]:
            continue
        row = body_rows[body["object_id"]]
        domain = _x(row["domain"])
        if body["motion"] == "fixed":
            name = _x(row["boundary"][0])
            rigid.append(f'    <rigid_bc name="{name}" type="rigid_fixed">\n      <rb>{domain}</rb>\n'
                         + "\n".join(f"      <{d}_dof>1</{d}_dof>" for d in RIGID_DOFS)
                         + "\n    </rigid_bc>")
            continue
        pivot = np.array(body["pivot_mm"])
        moves = []
        turns = rotation_track(tracks[body["object_id"]], (previous or {}).get(body["object_id"]))
        for transform in tracks[body["object_id"]]:
            rotation, translation = _matrix(transform)
            moves.append((proper_rotation(rotation) @ pivot + translation - pivot) * k)
        for i, (dof, boundary) in enumerate(zip(body["dofs"], row["boundary"], strict=True)):
            if i < 3:
                values = [p[i] for p in moves]
                kind, unit = "rigid_displacement", "febio_length"
            else:
                values = [w[i - 3] for w in turns]
                kind, unit = "rigid_rotation", "rad"
            controller = row["controllers"][dof]
            points = smooth_samples(times, values, samples_per_frame) if samples_per_frame else zip(times, values)
            curves.append(dict(body=body["name"], dof=dof, controller_id=controller, unit=unit,
                               points=[[float(t), float(v)] for t, v in points],
                               frame_values=[float(v) for v in values], object_id=body["object_id"],
                               driver_id=body["driver_id"], mode="smooth" if samples_per_frame else "linear"))
            rigid.append(f'    <rigid_bc name="{_x(boundary)}" type="{kind}">\n      <rb>{domain}</rb>\n'
                         f'      <dof>{dof}</dof>\n      <value lc="{controller}">1.0</value>\n    </rigid_bc>')
    return rigid, curves


def write_cold_start(record, settings, segment, meshes, spring_levels, anchor_positions, motion, *, node_ids,
                     start_time):
    """Serialize each solved object and the motion using the sealed FEBio IDs.

    `settings`: the resolved session solver settings' values (solver_settings.resolve); `segment`: the segment settings
    (interpolation, smooth_samples_per_substep). Gravity, mass damping and the frame rate come from the build."""
    k = record["physics_length_scale"]
    numbering, values, bodies = record["numbering"], record["physical"]["values"], record["bodies"]
    fps, substeps = float(values["fps"]), int(settings["substeps_per_frame"])
    dt_frame = 1.0 / fps
    dt = dt_frame / substeps
    times = [start_time + f * dt_frame for f in range(motion.frames)]
    smooth = segment["interpolation"] == "smooth"
    tracks = _body_motion(record, motion)
    body_rows = {row["object_id"]: row for row in numbering["body_rows"]}
    rigid, curves = rigid_motion(bodies, body_rows, tracks, k, times,
                                  substeps * segment["smooth_samples_per_substep"] if smooth else 0)
    gravity_id, must_points_id = numbering["gravity_controller"], numbering["must_points_controller"]
    load_lines = [
        load_controller(gravity_id, f"lc{gravity_id}", [(times[0], 1.0), (times[-1], 1.0)]),
        load_controller(must_points_id, "must_points", [(t, dt) for t in times], "STEP"),
        *(load_controller(c["controller_id"], f"lc{c['controller_id']}", c["points"]) for c in curves),
    ]
    curve_groups = {}
    for curve in curves:
        curve_groups.setdefault(curve["object_id"], []).append(curve)
    for body in bodies:
        oid = body["object_id"]
        if oid in curve_groups:
            tracks[oid] = _written_transform(curve_groups[oid], body, k, motion.frames)

    control = segment_control((motion.frames - 1) * substeps, dt, settings, must_points_id, "PLOT_MUST_POINTS")
    text = root_model(record, meshes, spring_levels, anchor_positions, rigid, load_lines, control,
                      node_output(node_ids, numbering["node_count"]))
    return text, tracks, dict(format="asrp-cold-start-samples/1", build_id=record["build_id"],
                              fps=fps, frames=motion.frames, physics_length_scale=k,
                              substeps_per_frame=substeps, curves=curves)


def segment_control(steps, dt, settings, must_points_id, plot):
    return dynamic_control(
        steps, dt, plot=plot, output="OUTPUT_MUST_POINTS",
        retries=settings["max_retries"], opt_iter=settings["opt_iter"], dtmin=dt * settings["dtmin_fraction"],
        dtmax_controller=must_points_id, analysis=settings["analysis"].upper(),
        solver_settings=(f'<qn_method type="{_x(settings["qn_method"])}"/>',
                         f"<rhoi>{_num(settings['numerical_damping_rhoi'])}</rhoi>"))



def root_model(record, meshes, stiffness_by_edge, anchor_positions, rigid, load_lines, control, output):
    """Assemble the static model in build order. Each stiffness belongs to one edge and discrete material ID."""
    k = record["physics_length_scale"]
    numbering, values, bodies = record["numbering"], record["physical"]["values"], record["bodies"]
    body_rows = {row["object_id"]: row for row in numbering["body_rows"]}
    gravity_id = numbering["gravity_controller"]
    node_lines, materials, elements, domains = [], [], [], []
    material_by_object = {row["object_id"]: row for row in record["materials"]}
    for row in numbering["tissues"]:
        oid, domain = row["object_id"], row["domain"]
        mesh = meshes[oid]
        node_lines.extend(solid_nodes(mesh.nodes, k, start_id=row["nodes"][0]))
        materials.append(solid_material(domain, material_by_object[oid], identity=row["material"]))
        elements.append(solid_elements(domain, mesh.tets, start_id=row["elements"][0], first_node=row["nodes"][0]))
        domains.append(f'    <SolidDomain name="{_x(domain)}" mat="{_x(domain)}"/>')
    nodesets, ties = [], []
    for body in bodies:
        if not body["solver"]:
            continue
        row = body_rows[body["object_id"]]
        stub_size = body["stub_size_febio"]
        domain = _x(row["domain"])
        center = np.array(body["pivot_mm"]) * k
        stub = row["stub"]
        for node, point in zip(stub, (center, center + [stub_size, 0, 0], center + [0, stub_size, 0],
                                      center + [0, 0, stub_size]), strict=True):
            node_lines.append(f'      <node id="{node}">{_vec(point)}</node>')
        materials.append(f"""    <material id="{row['material']}" name="{domain}" type="rigid body">
      <density>{_num(RIGID_DENSITY)}</density>
      <center_of_mass>{_vec(center)}</center_of_mass>
    </material>""")
        elements.append(f'    <Elements type="tet4" name="{domain}">\n'
                        f'      <elem id="{row["element"]}">{",".join(map(str, stub))}</elem>\n    </Elements>')
        domains.append(f'    <SolidDomain name="{domain}" mat="{domain}"/>')
        # Canonical JSON sorts the node-set keys. FEBio receives the original hard-then-anchor order.
        for key in sorted(row["nodesets"], key=lambda name: row["nodesets"][name] == row["anchors"]):
            name = _x(key)
            ids = ",".join(map(str, row["nodesets"][key]))
            nodesets.append(f'    <NodeSet name="{name}">{ids}</NodeSet>')
            ties.append(f'    <bc name="{name}" type="rigid" node_set="{name}">\n'
                        f'      <rb>{domain}</rb>\n    </bc>')
    node_lines.extend(f'      <node id="{node}">{_vec(point)}</node>' for node, point in anchor_positions.items())

    sets, discrete = [], []
    for attachment in record["attachments"]:
        for level, stiffness in stiffness_by_edge[attachment["id"]].values():
            name, dmat = _x(level["name"]), level["id"]
            pairs = "\n".join(f"      <delem>{a},{b}</delem>" for a, b, _ in level["pairs"])
            sets.append(f'    <DiscreteSet name="{name}">\n{pairs}\n    </DiscreteSet>')
            discrete.append(f'    <discrete_material id="{dmat}" name="{name}" type="linear spring">\n'
                            f"      <E>{_num(stiffness)}</E>\n    </discrete_material>")
            discrete.append(f'    <discrete dmat="{dmat}" discrete_set="{name}"/>')

    gravity = [f'<{axis} lc="{gravity_id}">{_num(FEBIO_GRAVITY_SIGN * g)}</{axis}>'
               for axis, g in zip("xyz", values["gravity_mm_per_s2"])]
    loads = [body_load("const", gravity, name="gravity")]
    if values["damping"]:
        loads.append(body_load("mass damping", [f"<C>{_num(values['damping'])}</C>"], name="damping"))
    return f"""<?xml version="1.0" encoding="ISO-8859-1"?>
<!-- written by asrp_core.generate (T-06a): coordinates are geometric mm x k = {_num(k)} (ADR-36) -->
<febio_spec version="4.0">
  <Module type="solid"/>
{control}
  <Material>
{chr(10).join(materials)}
  </Material>
  <Mesh>
    <Nodes name="all">
{chr(10).join(node_lines)}
    </Nodes>
{chr(10).join(elements)}
{chr(10).join(nodesets)}
{chr(10).join(sets)}
  </Mesh>
  <MeshDomains>
{chr(10).join(domains)}
  </MeshDomains>
  <Boundary>
{chr(10).join(ties)}
  </Boundary>
  <Rigid>
{chr(10).join(rigid)}
  </Rigid>
  <Discrete>
{chr(10).join(discrete)}
  </Discrete>
{load_section(*loads)}
  <LoadData>
{chr(10).join(load_lines)}
  </LoadData>
{output}
</febio_spec>
"""



def write_official_dy01(path: Path) -> None:
    """Express Verify/dy01.feb as a free neo-Hookean tet4 body, using the pinned source's actual load."""
    nodes = np.array([(x, y, z) for x in (-0.5, 0.5) for y in (-0.5, 0.5) for z in (0., 1.)])
    tets = [(0, 4, 6, 7), (0, 6, 2, 7), (0, 2, 3, 7), (0, 3, 1, 7), (0, 1, 5, 7), (0, 5, 4, 7)]
    node_lines = solid_nodes(nodes, 1.0)
    material = solid_material("tissue", dict(density_t_per_mm3=1000, E_mpa=1, nu=0))
    elements = solid_elements("tissue", tets)
    extension = "      <extend>CONSTANT</extend>\n"
    ramp = [(0, 0), (1, 1)]
    curves = [load_controller(i, f"LC{i}", ramp, "SMOOTH", extension) for i in (1, 2)]
    curves.append(load_controller(3, "LC3", [(0, 1), (1, 1)], extension=extension))
    control = dynamic_control(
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
    loads = load_section(body_load("const", ['<x lc="1">0</x>', '<y lc="2">0</y>', '<z lc="3">1</z>']))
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
{node_output(range(1, len(nodes) + 1), len(nodes))}
</febio_spec>
"""
    path.write_text(text, encoding="ascii", newline="\n")
