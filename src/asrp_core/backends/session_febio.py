"""Plan one FEBio segment, serialize it, and check the file that will actually be run."""

import xml.etree.ElementTree as ET

import numpy as np

from asrp_core import scene_v2 as v2
from asrp_core.backends import febio as writer
from asrp_core.revision_store import RevisionError

ARCHIVE = "state.dmp"
PLOT = "state.xplt"
PARENT = "parent.dmp"


def output_plan(snapshot, kind):
    nodes = set()
    deformable, stubs = [], []
    numbering = snapshot.record["numbering"]
    for tissue in numbering["tissues"]:
        oid = tissue["object_id"]
        first, last = tissue["nodes"]
        if kind == "comparison":
            nodes.update(range(first, last + 1))
        else:
            nodes.update(first + int(n) for n in np.unique(snapshot.meshes[oid].tets))
            for embedding in snapshot.embeddings[oid].values():
                nodes.update(first + int(n) for n in np.unique(embedding.nodes))
        deformable.extend(range(tissue["elements"][0], tissue["elements"][1] + 1))
    for body in numbering["body_rows"]:
        for ids in body["nodesets"].values():
            nodes.update(ids)
        if body["element"] is not None:
            stubs.append(body["element"])
            if kind == "comparison":
                nodes.update(body["stub"])
    plan = dict(kind=kind, positions=sorted(nodes))
    if kind == "comparison":
        # FEBio numbers the springs on from the largest Mesh/Elements ID, stubs included. A stub belongs to a
        # rigid body: its stress is zero, and FEBio 4.13 crashes on a restart that inherits a request for it.
        spring_count = sum(len(level["pairs"]) for row in snapshot.attachments_by_id.values()
                           for level in row["discrete"])
        first_spring = max(deformable + stubs, default=0) + 1
        plan.update(velocities=sorted(nodes),
                    stresses=sorted(deformable) + list(range(first_spring, first_spring + spring_count)))
    return plan


def _output(plan):
    ids = ",".join(map(str, plan["positions"]))
    entries = [f'<node_data data="x;y;z" name="positions" delim="," file="positions.txt">{ids}</node_data>']
    if plan["kind"] == "comparison":
        elements = ",".join(map(str, plan["stresses"]))
        entries.extend([f'<node_data data="vx;vy;vz" name="velocities" delim="," file="velocities.txt">{ids}</node_data>',
                        '<element_data data="sx;sy;sz;sxy;syz;sxz" name="stresses" delim="," file="stresses.txt">'
                        f'{elements}</element_data>'])
    return ('<Output><plotfile type="febio"><var type="displacement"/></plotfile><logfile>'
            + "".join(entries) + '</logfile></Output>')


def plan_segment(snapshot, effective, settings, prior=None):
    """`prior`: the parent state's sealed input, for the rotation a continued body's row 0 follows on from."""
    record = snapshot.record
    first, last = effective["start_frame"], effective["end_frame"]
    fps = record["physical"]["values"]["fps"]
    times = [f / fps for f in range(first, last + 1)]
    substeps = settings["solver_settings"]["values"]["substeps_per_frame"]
    dt = 1.0 / fps / substeps
    numbering = record["numbering"]
    channels = {row["id"]: row["channel"] for row in record["drivers"]}
    tracks = {body["object_id"]: effective["drivers"][channels[body["driver_id"]]] if body["driver_id"] else
              [writer.IDENTITY] * len(times) for body in record["bodies"]}
    smooth = effective["interpolation"] == "smooth"
    before = {body["object_id"]: writer.seam_rotation(prior, body["driver_id"], channels[body["driver_id"]])
              for body in record["bodies"] if prior is not None and body["driver_id"]}
    rigid, curves = writer.rigid_motion(record["bodies"], {r["object_id"]: r for r in numbering["body_rows"]},
                                       tracks, record["physics_length_scale"], times,
                                       substeps * settings["segment_settings"]["smooth_samples_per_substep"]
                                       if smooth else 0, before)
    points = [[t, dt] for t in times]
    gravity = numbering["gravity_controller"]
    must = numbering["must_points_controller"]
    controllers = {gravity: ("LINEAR", [[times[0], 1.0], [times[-1], 1.0]]), must: ("STEP", points)}
    controllers.update({c["controller_id"]: ("LINEAR", c["points"]) for c in curves})
    samples = dict(format="asrp-segment-samples/1", physics_length_scale=record["physics_length_scale"],
                   curves=curves, must_points=points, landmarks=effective["landmarks"], landmark_unit="mm")
    return tracks, rigid, controllers, samples


def write(path, snapshot, effective, values, output, rigid, controllers, *, root):
    numbering = snapshot.record["numbering"]
    fps = snapshot.record["physical"]["values"]["fps"]
    substeps = values["substeps_per_frame"]
    steps = (effective["end_frame"] - effective["start_frame"]) * substeps
    dt = 1.0 / fps / substeps
    must = numbering["must_points_controller"]
    plot = "PLOT_FINAL" if root else "PLOT_NEVER"
    ctl = writer.segment_control(steps, dt, values, must, plot)
    lines = [writer.load_controller(cid, "must_points" if cid == must else f"lc{cid}", points, mode)
             for cid, (mode, points) in controllers.items()]
    if root:
        content = writer.root_model(snapshot.record, snapshot.meshes, snapshot.stiffness_by_edge,
                                    snapshot.anchor_positions_febio, rigid, lines, ctl, _output(output))
    else:
        content = ('<?xml version="1.0" encoding="ISO-8859-1"?>\n<febio_restart version="4.0">\n'
                   f'<Archive>{PARENT}</Archive>\n<LoadData>\n' + "\n".join(lines)
                   + '\n</LoadData>\n<Step><step id="2">\n' + ctl + '\n</step></Step>\n</febio_restart>\n')
    path.write_bytes(content.encode("ascii"))
    _verify(path, root, values, steps, dt, must, plot, controllers, output, numbering, snapshot.record["bodies"])


def _rigid_operations(bodies, numbering):
    """What the root input does to each rigid body, one entry per rigid_bc: a fixed body's six fixed degrees of
    freedom, or a moving body's type, controller and multiplier per degree of freedom."""
    rows = {row["object_id"]: row for row in numbering["body_rows"]}
    out = []
    for body in bodies:
        if not body["solver"]:
            continue
        row = rows[body["object_id"]]
        if body["motion"] == "fixed":
            out.append((row["domain"], "rigid_fixed", tuple((d + "_dof", "1") for d in writer.RIGID_DOFS)))
            continue
        for i, dof in enumerate(body["dofs"]):
            out.append((row["domain"], "rigid_displacement" if i < 3 else "rigid_rotation",
                        (dof, row["controllers"][dof], 1.0)))
    return sorted(out, key=repr)


def _verify(path, root, values, steps, dt, must, plot, controllers, output, numbering, bodies):
    def check(condition, element):
        v2.require(condition, "model.feb", f"Written {element} differs from the segment plan")

    try:
        doc = ET.parse(path).getroot()
        check(doc.tag == ("febio_spec" if root else "febio_restart"), "document")
        controls = list(doc.iter("Control"))
        check(len(controls) == 1, "Control")
        ctl = controls[0]
        check(ctl is doc.find("Control" if root else "Step/step/Control"), "Step")
        for name, expected in (("analysis", values["analysis"].upper()), ("plot_level", plot),
                               ("output_level", "OUTPUT_MUST_POINTS"), ("time_steps", str(steps))):
            check(ctl.findtext(name) == expected, name)
        for name, expected in (("step_size", dt), ("time_stepper/dtmax", dt),
                               ("time_stepper/dtmin", dt * values["dtmin_fraction"]),
                               ("time_stepper/opt_iter", values["opt_iter"]),
                               ("time_stepper/max_retries", values["max_retries"]),
                               ("solver/rhoi", values["numerical_damping_rhoi"])):
            check(float(ctl.findtext(name, "nan")) == expected, name)
        check(ctl.find("time_stepper/dtmax").get("lc") == str(must), "dtmax lc")
        check(ctl.find("solver").get("type") == "solid" and
              ctl.find("solver/qn_method").get("type") == values["qn_method"], "solver/qn_method")
        actual = doc.findall("LoadData/load_controller")
        check(len(actual) == len(controllers) and {int(c.get("id")) for c in actual} == set(controllers), "LoadData")
        for curve in actual:
            cid = int(curve.get("id"))
            mode, points = controllers[cid]
            check(curve.get("type") == "loadcurve" and curve.findtext("interpolate") == mode and
                  [[float(t) for t in p.text.split(",")] for p in curve.findall("points/pt")] == points,
                  f"load_controller {cid}")
        if not root:
            check(doc.findtext("Archive") == PARENT and doc.find("Output") is None, "Archive/Output")
            return
        requests = doc.findall("Output/logfile/*")
        fields = {"positions": ("node_data", "x;y;z")}
        if output["kind"] == "comparison":
            fields.update(velocities=("node_data", "vx;vy;vz"), stresses=("element_data", "sx;sy;sz;sxy;syz;sxz"))
        check(len(requests) == len(fields) and {r.get("name") for r in requests} == fields.keys(), "logfile")
        for request in requests:
            name = request.get("name")
            check((request.tag, request.get("data")) == fields[name] and request.get("file") == name + ".txt"
                  and request.get("delim") == ",", name)
            check([int(t) for t in request.text.split(",")] == output[name], name + " IDs")
        check([v.get("type") for v in doc.findall("Output/plotfile/var")] == ["displacement"], "plotfile")
        actual_bcs = []
        for bc in doc.findall("Rigid/rigid_bc"):
            if bc.get("type") == "rigid_fixed":
                what = tuple((child.tag, child.text) for child in bc if child.tag != "rb")
            else:
                value = bc.find("value")
                check(sorted(child.tag for child in bc) == ["dof", "rb", "value"], "rigid_bc")
                what = (bc.findtext("dof"), int(value.get("lc")), float(value.text))
            actual_bcs.append((bc.findtext("rb"), bc.get("type"), what))
        # every operation with its type, controller, multiplier and how often it is written (a curve FEBio scales by
        # zero, or applies twice, is another motion than the one that was sampled)
        check(sorted(actual_bcs, key=repr) == _rigid_operations(bodies, numbering), "rigid_bc")
    except (AttributeError, ET.ParseError, ValueError, TypeError, KeyError) as exc:
        raise RevisionError("invalid", f"Malformed solver input element: {exc}", "model.feb") from exc
