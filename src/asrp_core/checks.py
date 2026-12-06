"""Candidate run publication gates over the unfiltered FEBio position records."""

import math
import re
from dataclasses import asdict

import numpy as np

from asrp_core import embed, febio, plausibility, run, simulate, tetmesh
from asrp_core.revision_store import RevisionError

POSITIONS = febio.NODE_DATA_FILE
CHECKS = "checks.json"
VOLUME_WARNING = "volume_ratio_out_of_range"
VOLUME_EXAMPLE_LIMIT = 100
_FLOAT = r"[-+]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][-+]?[0-9]+)?"
STEP = re.compile(r"\*Step\s*=\s*([0-9]+)")
TIME = re.compile(r"\*Time\s*=\s*(" + _FLOAT + ")")
DATA = re.compile(r"\*Data\s*=\s*positions")
ROW = re.compile(r"([0-9]+),\s*(" + _FLOAT + r"),\s*(" + _FLOAT + r"),\s*(" + _FLOAT + ")")


def solve_log(folder, return_code, fps, frames):
    log = folder / run.LOG_NAME
    text = log.read_text(errors="replace") if log.is_file() else ""
    if (return_code != 0 or febio.NORMAL_TERMINATION not in text or febio.ERROR_TERMINATION in text
            or "No contact pairs found" in text):
        failure = febio.read_failure(log)
        message = failure.message if failure else "FEBio did not terminate normally or found no contact pairs"
        raise RevisionError("solver_failed", message, log.name, actual=return_code)
    end = febio.time_reached(log)
    planned = (frames - 1) / fps
    if end is None or not math.isfinite(end) or abs(end - planned) > 1e-5 * planned:
        raise RevisionError("solver_failed", "FEBio did not reach the final planned time", log.name, planned, end)
    return end


def positions(path, node_ids, fps, frames):
    """Check every header, time, and raw node row before frame indexing or unit conversion."""
    steps, times, raw_times = [], [], []
    values = np.empty((frames - 1, len(node_ids), 3), dtype=float)

    def invalid(index, field, message, expected=None, actual=None):
        raise RevisionError("invalid", message, f"{POSITIONS}#/records/{index}/{field}", expected, actual)

    try:
        with path.open("r", encoding="ascii") as source:
            for i in range(frames - 1):
                step_line, time_line, data_line = (source.readline().strip() for _ in range(3))
                step = STEP.fullmatch(step_line)
                if step is None or int(step[1]) <= (steps[-1] if steps else 0):
                    invalid(i, "step", "Expected a complete record with an increasing positive step", actual=step_line)
                steps.append(int(step[1]))
                time_match = TIME.fullmatch(time_line)
                wanted = (i + 1) / fps
                tolerance = min(0.001 / fps, 1e-5 * max(1, abs(wanted)))
                actual = float(time_match[1]) if time_match else math.nan
                if (not math.isfinite(actual) or actual <= (times[-1] if times else 0)
                        or abs(actual - wanted) > tolerance):
                    invalid(i, "time", "Position record time differs from the planned frame", wanted, time_line)
                times.append(actual)
                raw_times.append(time_match[1])
                if not DATA.fullmatch(data_line):
                    invalid(i, "rows", "Expected the positions data record", actual=data_line)
                for j, node in enumerate(node_ids):
                    line = source.readline().strip()
                    row = ROW.fullmatch(line)
                    if row is None or int(row[1]) != node:
                        invalid(i, "rows", "Expected all node IDs once, in the sealed order", node, line)
                    xyz = [float(x) for x in row.groups()[1:]]
                    if not all(map(math.isfinite, xyz)):
                        invalid(i, "rows", "A position has a non-finite component", actual=dict(node_id=node, row=line))
                    values[i, j] = xyz
            if any(line.strip() for line in source):
                invalid(frames - 1, "step", "Extra position record or unrecognised trailing data")
    except (FileNotFoundError, UnicodeDecodeError, ValueError) as exc:
        raise RevisionError("invalid", "Position file is missing or malformed", POSITIONS) from exc
    return values, dict(record_steps=steps, record_times=times, raw_times=raw_times, node_count=len(node_ids))


def volume_severity(ratio):
    """Distance from rest as a factor, treating reciprocal ratios equally."""
    return ratio if ratio >= 1 else 1.0 / ratio


def _volume_warnings(model, node_frames, object_id):
    mesh = model.mesh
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


def evaluate(snapshot, model, raw, report):
    tissue = snapshot.record["mesh"]["object_id"]
    surface = next(s for s in snapshot.record["result_seed"]["surfaces"] if s["object_id"] == tissue)
    rest = snapshot.rests[surface["surface_id"]]
    model.display, model.faces = np.array(rest["vertices_mm"]), rest["faces"]
    with np.errstate(over="ignore", invalid="ignore", divide="ignore"):
        accepted = raw / model.k
    if not np.isfinite(accepted).all():
        raise RevisionError("invalid", "Positions must stay finite after dividing by the physics length scale", POSITIONS)
    node_frames = np.concatenate([model.mesh.nodes[None], accepted[:, :len(model.mesh.nodes)]])
    warnings = _volume_warnings(model, node_frames, tissue)
    physics = np.stack([embed.apply(snapshot.embedding, nodes) for nodes in node_frames])
    checks, _ = simulate._physics_checks(
        model, node_frames, physics,
        dict(positions=accepted, node_ids=snapshot.record["numbering"]["display_node_ids"]),
        list(range(1, model.frames)), report, material_values=snapshot.record["materials"][0])
    report["checks"] = {name: asdict(check) for name, check in checks.items()}
    for name in ("b", "b2", "c"):
        if checks[name].passed is False:
            raise RevisionError("invalid", checks[name].message, f"{CHECKS}#/checks/{name}")
    if checks["d"].passed is False and not warnings:
        raise RevisionError("invalid", checks["d"].message, f"{CHECKS}#/checks/d")
    return physics, warnings
