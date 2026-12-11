"""Physics and surface checks the session publication gate uses (session_checks, session_records)."""

import math
import re
from dataclasses import asdict

import numpy as np

from asrp_core import embed, febio, plausibility, tetmesh
from asrp_core.revision_store import RevisionError

POSITIONS = febio.NODE_DATA_FILE
CHECKS = "checks.json"
VOLUME_WARNING = "volume_ratio_out_of_range"
VOLUME_EXAMPLE_LIMIT = 100
SETTLE_FRAMES = 5  # Average the last frames of gravity-only settling, excluding rest.
_FLOAT = r"[-+]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][-+]?[0-9]+)?"
STEP = re.compile(r"\*Step\s*=\s*([0-9]+)")
TIME = re.compile(r"\*Time\s*=\s*(" + _FLOAT + ")")  # session_records reads the FEBio log with these
SLIP_LIMIT = 0.1  # docs/05 section 3: above this ratio, the spring result is off by more than about 2%.


def volume_severity(ratio):
    """Distance from rest as a factor, treating reciprocal ratios equally."""
    return ratio if ratio >= 1 else 1.0 / ratio


def _volume_warnings(mesh, node_frames, object_id):
    original = tetmesh.signed_volumes(mesh.nodes, mesh.tets)
    low, high = plausibility.VOLUME_RATIO_MIN, plausibility.VOLUME_RATIO_MAX
    count, examples, worst, worst_key = 0, [], None, None
    for frame, nodes in enumerate(node_frames):
        with np.errstate(over="ignore", invalid="ignore", divide="ignore"):
            ratio = tetmesh.signed_volumes(nodes, mesh.tets) / original
        bad = np.flatnonzero(~np.isfinite(ratio) | (ratio <= 0))
        if len(bad):
            element = int(bad[0])
            value = float(ratio[element])
            raise RevisionError("invalid", "Non-positive or non-finite deformed volume",
                                f"{CHECKS}#/objects/{object_id}/elements/{element}",
                                actual=dict(frame=frame, ratio=value if math.isfinite(value) else str(value)))
        outside = np.flatnonzero((ratio < low) | (ratio > high))
        count += len(outside)
        examples.extend(dict(object_id=object_id, element=int(i), frame=frame, ratio=float(ratio[i]))
                        for i in outside[:VOLUME_EXAMPLE_LIMIT - len(examples)])
        if len(outside):
            for element in (int(ratio.argmin()), int(ratio.argmax())):
                value = float(ratio[element])
                if low <= value <= high:
                    continue
                key = (volume_severity(value), frame, -element)
                if worst_key is None or key > worst_key:
                    worst_key = key
                    worst = dict(object_id=object_id, element=element, frame=frame, ratio=value)
    if worst is None:
        return []
    # Keep the original diagnostic fields as aliases for the worst sample.
    return [dict(code=VOLUME_WARNING, count=count, worst=worst, examples=examples,
                 object_id=object_id, element=worst["element"], frame=worst["frame"],
                 actual=worst["ratio"], expected=[low, high])]


def surface_health(faces, display: np.ndarray, final: np.ndarray | None) -> dict:
    """Reported only: the display surface against its rest shape (frame 0 of the display mesh), for the physics result
    and, when there is a landmark layer, the final shape; each at its last frame and at its worst frame. The five
    checks look only at the physics tet mesh; this is what a researcher looking at the surface sees. A flipped face is
    not a proof of self-intersection."""
    return {
        "physics": plausibility.surface_health(display[0], display, faces),
        "final": plausibility.surface_health(final[0], final, faces) if final is not None else None,
        "note": "reported only, not a check: faces and edges of the display surface against its rest shape (frame 0). "
                "A flipped face (normal against the rest normal) is not a proof of self-intersection; intersections "
                "are not measured. 'worst' is the frame with the most flipped faces (ties: the most edges shorter than "
                "half or longer than double their rest length)",
    }


def _anchor_frames(snapshot, accepted):
    """Anchor rest and logged positions in geometric mm, in sealed anchor ID order."""
    numbering = snapshot.record["numbering"]
    anchors = snapshot.anchor_positions_febio
    rest = np.array(list(anchors.values())).reshape(-1, 3) / snapshot.record["physics_length_scale"]
    column = {node: i for i, node in enumerate(numbering["display_node_ids"])}
    target = {node: body["name"] for body in numbering["body_rows"] for node in body["anchors"]}
    frames = np.concatenate([rest[None], accepted[:, [column[node] for node in anchors]]])
    return frames, [target[node] for node in anchors]


def _still_until(transforms, last):
    """True when all prescribed bodies stay at identity through the settle frame."""
    eye = np.eye(4).ravel()
    for track in transforms.values():
        if track is None:
            continue
        for transform in track[:last + 1]:
            if np.abs(np.asarray(transform, dtype=float).ravel() - eye).max() > 1e-9:
                return False
    return True


def _slips(groups, transforms, mesh_nodes, node_frames, k, delta):
    """Report max slip / offset per spring group, in FEBio coordinates."""
    out = {}
    for group in groups:
        if group.kind != "spring" or not group.stiffness:
            continue
        nodes = np.array(sorted(group.stiffness))
        motion = transforms[group.target] or [plausibility.IDENTITY] * len(node_frames)
        u = max(float(np.linalg.norm(node_frames[f][nodes] - plausibility._moved(motion[f], mesh_nodes[nodes]),
                                     axis=1).max()) for f in range(len(node_frames))) * k
        out[group.name] = {"max_slip_febio_mm": u, "delta_febio_mm": delta, "ratio": u / delta,
                           "flag": u / delta > SLIP_LIMIT}
    return out


def _relative_to_head(groups, transforms, rest, display, free, reference):
    """Measure free display vertices relative to the sole hard target, or the world."""
    held = sorted({group.target for group in groups if group.kind == "hard"})
    body = held[0] if len(held) == 1 else None
    out = plausibility.relative_motion(rest, display, free, transforms[body] if body else None, reference)
    return {"body": body, "reference_frame": reference, **out}


def _physics_checks(snapshot, tissue, motion, tracks, rest, node_frames, display, accepted, report):
    """Check bone motion, gravity sag and mesh validity. Record the physical diagnostics."""
    checks, record, mesh = {}, snapshot.record, snapshot.meshes[tissue]
    mesh_record = next(row for row in record["meshes"] if row["object_id"] == tissue)
    k, delta = record["physics_length_scale"], mesh_record["spring_offset_febio"]
    gravity = record["physical"]["values"]["gravity_mm_per_s2"]
    moved = np.linalg.norm(display - rest[None], axis=2)
    at = int(np.argmax(moved.max(axis=1)))
    report["motion"] = {"max_display_distance_mm": float(moved[at].max()), "frame": at}
    groups = [{"name": g.name, "kind": g.kind, "target": g.target, "nodes": g.nodes, "vertices": g.vertices}
              for g in snapshot.groups]
    transforms = {body["name"]: tracks[body["object_id"]] if body["motion"] == "prescribed" else None
                  for body in record["bodies"] if body["solver"]}
    checks["b"] = plausibility.follows_bones(groups, mesh.nodes, node_frames, rest, display, transforms)
    anchor_frames, targets = _anchor_frames(snapshot, accepted)
    checks["b2"] = plausibility.anchors_follow_bodies(anchor_frames[0], targets, anchor_frames, transforms)
    attached = np.unique(np.concatenate([g.vertices for g in snapshot.groups])) if snapshot.groups else np.zeros(0, int)
    free = np.setdiff1d(np.arange(len(rest)), attached)
    settle = motion.settle_until_frame
    settled = settle is not None and settle >= 1 and _still_until(transforms, settle)
    report["settled_shape"] = {"available": settled, "frame": settle if settled else None}
    if settled:
        material = next(row for row in record["materials"] if row["object_id"] == tissue)
        estimate = plausibility.expected_sag(rest, free, attached, gravity, material["density_t_per_mm3"],
                                             material["E_mpa"], k)
        checks["c"] = plausibility.gravity_sag(rest, display, free, gravity, estimate,
                                               range(max(1, settle - SETTLE_FRAMES + 1), settle + 1))
        # A shape is comparable when both the bodies and the tissue have settled.
        report["settled_shape"] |= plausibility.tissue_step(node_frames, settle)
        report["settled_shape"]["comparable"] = report["settled_shape"].get("tissue_settled") is True
    else:
        if settle is None:
            reason = "the trajectory does not say where the gravity-only settle ends (settle_until_frame)"
        elif settle == 0:
            reason = "settle_until_frame is 0: there is no frame after the rest pose in the gravity-only settle"
        else:
            reason = f"the motion starts on or before frame {settle}, the end of the gravity-only settle"
        checks["c"] = plausibility.Check("gravity sag", None, reason)
        report["settled_shape"]["reason"] = f"{reason}: the shape after the settle is not written"
        report["settled_shape"]["comparable"] = False
    checks["d"] = plausibility.tet_mesh_valid(mesh.nodes, mesh.tets, node_frames)
    if settled:
        report["return_to_settled"] = plausibility.return_to_settled(node_frames, settle, list(transforms.values()))
    report["spring_slip"] = _slips(snapshot.groups, transforms, mesh.nodes, node_frames, k, delta)
    report["relative_to_head"] = _relative_to_head(snapshot.groups, transforms, rest, display, free, settle if settled else 0)
    return checks


def evaluate(snapshot, tissue, surface_id, motion, tracks, raw, report):
    oid = tissue["object_id"]
    rest = snapshot.rests[surface_id]
    with np.errstate(over="ignore", invalid="ignore", divide="ignore"):
        accepted = raw / snapshot.record["physics_length_scale"]
    if not np.isfinite(accepted).all():
        raise RevisionError("invalid", "Positions must stay finite after dividing by the physics length scale", POSITIONS)
    mesh = snapshot.meshes[oid]
    start = tissue["nodes"][0] - snapshot.record["numbering"]["display_node_ids"][0]
    node_frames = np.concatenate([mesh.nodes[None], accepted[:, start:start + len(mesh.nodes)]])
    warnings = _volume_warnings(mesh, node_frames, oid)
    physics = np.stack([embed.apply(snapshot.embeddings[oid][surface_id], nodes) for nodes in node_frames])
    checks = _physics_checks(snapshot, oid, motion, tracks, np.array(rest["vertices_mm"]),
                             node_frames, physics, accepted, report)
    report["checks"] = {name: asdict(check) for name, check in checks.items()}
    for name in ("b", "b2", "c"):
        if checks[name].passed is False:
            raise RevisionError("invalid", checks[name].message, f"{CHECKS}#/checks/{name}")
    if checks["d"].passed is False and not warnings:
        raise RevisionError("invalid", checks["d"].message, f"{CHECKS}#/checks/d")
    return physics, warnings, rest["faces"]
