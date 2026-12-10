"""Assemble and verify a published cold-start result from its archived evidence."""

from pathlib import Path

import numpy as np

from asrp_core import build, checks, plausibility, playback, results, solver_settings, trajectory
from asrp_core import revision_store as store
from asrp_core import scene_v2 as v2
from asrp_core.revision_store import RevisionError

KIND = "candidate_cold_start"
WRITER = "asrp-cold-start/1"
STREAM = "asrp-result-stream/1"
RUN = "candidate-run.json"
CHECKS = "checks.json"
BUILD_DIR = "build/"
MOTION = "inputs/trajectory.json"
SAMPLES = "samples.json"
RESERVED = {
    MOTION: "asrp-trajectory/1", SAMPLES: "asrp-cold-start-samples/1", RUN: WRITER, CHECKS: "asrp-cold-start-checks/1",
    "model.feb": "febio/4.0", "model.log": "text", "positions.txt": "text",
}
AT = "results.json#"
LAYERS = ("physics", "final")


def _timeline(frames, fps):
    return dict(fps=fps, absolute_frames=list(range(frames)), seconds=[i / fps for i in range(frames)])


def _subject(execution, record, run_name):
    return dict(kind=KIND, id="cold-start." + execution["attempt_uuid"], recorded_run_id=run_name,
                build_id=record["build_id"], continuable=False, session_id=None, state_id=None,
                parent_state_id=None, absent_reason=None)


def _surface(row, ref):
    return dict(object_id=row["object_id"], surface_id=row["surface_id"], reference_sha256=row["reference_sha256"],
                rest=ref, order_scope=row["order_scope"], vertex_count=row["vertex_count"])


def _producer(surface, layer):
    if not surface["tissue"]:
        return "rigid_transform"
    return "tet_embedding" if layer == "physics" else "landmark_skinning"


def _paths(surface, layer):
    base = f"streams/{surface['surface_id']}/{layer}"
    return (base + ".json", base + ".npy", base + ".pc2")


def _unavailable(surface, layer, apply_landmarks):
    if layer == "physics":
        return None
    if not surface["tissue"] or not surface["landmark"]:
        return "no_display_processing"
    return None if apply_landmarks else "landmark_layer_not_applied"


def _header(surface, layer, frames, timeline, build_id, array):
    return dict(format=STREAM, build_id=build_id, object_id=surface["object_id"], surface_id=surface["surface_id"],
                reference_sha256=surface["reference_sha256"], layer=layer, producer=_producer(surface, layer),
                coordinates=results.COORDINATES, timeline_sha256=store.sha256(store.canonical(timeline)),
                shape=[frames, surface["vertex_count"], 3], array=array)


def _stream(surface, layer, reason, header=None, array=None, shape=None):
    return dict(object_id=surface["object_id"], surface_id=surface["surface_id"], layer=layer,
                producer=_producer(surface, layer) if reason is None else None,
                available=reason is None, reason=reason, header=header, array=array, shape=shape,
                dtype="float64" if reason is None else None, first_row=0 if reason is None else None)


def _track(surface, transforms):
    return dict(object_id=surface["object_id"], surface_id=surface["surface_id"],
                producer=_producer(surface, "physics"), transforms=transforms)


def _rigid_positions(rest, transforms):
    matrices = np.array(transforms).reshape(-1, 4, 4)
    vertices = np.array(rest["vertices_mm"])
    return np.array([vertices @ m[:3, :3].T + m[:3, 3] for m in matrices])


def store_layers(snapshot, physics, final, execution, payloads):
    record = snapshot.record
    timeline = _timeline(execution["frames"], execution["fps"])
    for row in record["result_seed"]["surfaces"]:
        if row["tissue"]:
            layers = (physics, final)
        else:
            transforms = execution["rigid_tracks"][row["object_id"]]
            layers = (_rigid_positions(snapshot.rests[row["surface_id"]], transforms), None)
        for layer, values in zip(LAYERS, layers, strict=True):
            if values is None:
                continue
            header_name, array_name, pc2_name = _paths(row, layer)
            array = build.array_file(payloads, array_name, "<f8", values)
            header = _header(row, layer, execution["frames"], timeline, record["build_id"], array)
            build.member(payloads, header_name, STREAM, store.canonical(header))
            if row["tissue"]:
                with np.errstate(over="ignore"):
                    rounded = values.astype("<f4")
                v2.require(np.isfinite(rounded).all(), array_name, "Display array does not fit PC2 float32")
                build.member(payloads, pc2_name, "pc2/1", playback.pack_pc2(rounded))


def _object(data, name):
    value = store.strict_json(data, name)
    v2.require(isinstance(value, dict) and store.canonical(value) == data, name, "Expected a canonical object")
    return value


def _verified_warnings(report, snapshot, frames):
    """Verify the recorded publish gates against the sealed build and warning summary."""
    solver = report.get("solver")
    v2.require(isinstance(solver, dict) and type(solver.get("exit_code")) is int and solver["exit_code"] == 0
               and solver.get("normal_termination") is True, CHECKS + "#/solver",
               "FEBio must exit successfully and report normal termination")

    checks_at = CHECKS + "#/checks"
    entries = report.get("checks")
    v2.require(isinstance(entries, dict), checks_at, "Missing plausibility checks")
    required = {"b": bool(snapshot.hard),
                "b2": any(group.kind == "spring" and group.stiffness for group in snapshot.groups), "c": False}
    for name, must_pass in required.items():
        item = entries.get(name)
        v2.require(isinstance(item, dict) and "passed" in item
                   and (item["passed"] is True or (item["passed"] is None and not must_pass)),
                   f"{checks_at}/{name}", "A required plausibility check failed or is missing")

    at = checks_at + "/d"
    volume = entries.get("d")
    v2.require(isinstance(volume, dict) and type(volume.get("passed")) is bool,
               at, "Missing volume plausibility verdict")
    numbers = volume.get("numbers")
    v2.require(isinstance(numbers, dict), at, "Missing volume plausibility evidence")
    low, high = plausibility.VOLUME_RATIO_MIN, plausibility.VOLUME_RATIO_MAX
    minimum, maximum = numbers.get("min_volume_ratio"), numbers.get("max_volume_ratio")
    count, inverted = numbers.get("out_of_bound_tets"), numbers.get("inverted_tets")
    v2.require(v2.number(minimum) and v2.number(maximum) and 0 < minimum <= maximum
               and v2.count(inverted) and inverted == 0,
               at, "Published volume ratios must be finite and positive")
    v2.require(numbers.get("volume_ratio_bound") == [low, high]
               and v2.count(count) and (count == 0) == (low <= minimum <= maximum <= high)
               and volume["passed"] is (count == 0),
               at, "Volume verdict does not match the recorded ratios")
    v2.require(report.get("plausibility_passed") is (count == 0), CHECKS + "#/plausibility_passed",
               "The overall verdict does not match the plausibility checks")
    warnings = report.get("warnings")
    warnings_at = CHECKS + "#/warnings"
    v2.require(isinstance(warnings, list) and len(warnings) == (1 if count else 0), warnings_at,
               "Expected one summary for out-of-range volumes")
    if not count:
        return warnings

    warning = warnings[0]
    (object_id,) = snapshot.meshes
    elements = len(snapshot.meshes[object_id].tets)
    v2.require(isinstance(warning, dict) and warning.get("code") == checks.VOLUME_WARNING
               and v2.count(warning.get("count")) and warning["count"] == count <= frames * elements
               and warning.get("expected") == [low, high], warnings_at, "Invalid volume warning summary")

    def sample_key(sample, at):
        v2.require(isinstance(sample, dict) and set(sample) == {"object_id", "element", "frame", "ratio"}
                   and sample["object_id"] == object_id, at, "Invalid volume warning sample")
        element, frame, ratio = sample["element"], sample["frame"], sample["ratio"]
        v2.require(v2.count(element) and element < elements and v2.count(frame) and frame < frames
                   and v2.number(ratio) and minimum <= ratio <= maximum and (ratio < low or ratio > high),
                   at, "Invalid volume warning sample")
        return frame, element

    worst = warning.get("worst")
    worst_frame, worst_element = sample_key(worst, warnings_at + "/0/worst")
    severity = checks.volume_severity(worst["ratio"])
    v2.require(worst["ratio"] in (minimum, maximum)
               and severity == max(checks.volume_severity(minimum), checks.volume_severity(maximum))
               and warning.get("object_id") == object_id and warning.get("element") == worst_element
               and warning.get("frame") == worst_frame and warning.get("actual") == worst["ratio"],
               warnings_at + "/0/worst", "Worst sample differs from the recorded volume extrema")

    examples = warning.get("examples")
    v2.require(isinstance(examples, list) and len(examples) == min(count, checks.VOLUME_EXAMPLE_LIMIT),
               warnings_at + "/0/examples", "Invalid number of volume warning examples")
    previous = (-1, -1)
    for index, sample in enumerate(examples):
        location = f"{warnings_at}/0/examples/{index}"
        key = sample_key(sample, location)
        v2.require(key > previous, location, "Volume warning examples must be in frame and element order")
        if key == (worst_frame, worst_element):
            v2.require(sample == worst, location, "Example and worst sample differ at the same element and frame")
        previous = key
    v2.require(count > checks.VOLUME_EXAMPLE_LIMIT or worst in examples, warnings_at + "/0/examples",
               "A complete example list must contain the worst sample")
    v2.require(set(warning) == {"code", "count", "expected", "worst", "examples", "object_id", "element", "frame",
                                "actual"}, warnings_at + "/0",
               "Unexpected field in the volume warning summary")
    return warnings


def derive(root, data, formats, snapshot=None):
    """Verify contents and derive every public manifest field from the same bytes."""
    def need(name, fmt):
        if name not in data:
            raise RevisionError("missing", "Required candidate evidence is missing", name)
        v2.require(formats[name] == fmt, name, "Unexpected evidence format")
        return results.file_ref(name, fmt, data[name])

    try:
        return _derive(root, data, need, snapshot)
    except (KeyError, TypeError, ValueError, AttributeError, IndexError, OverflowError) as exc:
        raise RevisionError("invalid", "Invalid candidate result evidence: " + str(exc), "results.json") from exc


def _derive(root, data, need, snapshot):
    evidence = [need(name, fmt) for name, fmt in RESERVED.items()]
    build_files = {name[len(BUILD_DIR):]: raw for name, raw in data.items() if name.startswith(BUILD_DIR)}
    if build.NAME not in build_files:
        raise RevisionError("missing", "Candidate run lacks its sealed build", BUILD_DIR + build.NAME)
    snapshot = snapshot or build.load(Path(root) / "build", sealed=build_files)
    record = snapshot.record
    v2.require(build_files == snapshot.files, AT + "/evidence", "Candidate build snapshot closure differs")
    evidence.append(need(BUILD_DIR + build.NAME, build.FORMAT))
    evidence.extend(need(BUILD_DIR + f["path"], f["format"]) for f in record["files"])
    execution, check = _object(data[RUN], RUN), _object(data[CHECKS], CHECKS)
    frames, fps = execution["frames"], execution["fps"]
    v2.require(store.is_uuid4(execution["attempt_uuid"]) and execution["format"] == WRITER
               and execution["build_id"] == record["build_id"]
               and isinstance(execution["recorded_run_id"], str) and bool(execution["recorded_run_id"]),
               AT + "/subject")
    v2.require(v2.count(frames) and frames >= 2 and fps == record["physical"]["values"]["fps"], AT + "/timeline")
    timeline = _timeline(frames, fps)
    motion = store.strict_json(data[MOTION], MOTION)
    v2.require(motion["frames"] == frames and abs(motion["fps"] - fps) <= 1e-9
               and execution["landmarks_applied"] == (motion.get("landmarks") is not None), AT + "/timeline")
    samples = _object(data[SAMPLES], SAMPLES)
    v2.require(samples["build_id"] == record["build_id"] and samples["frames"] == frames and samples["fps"] == fps
               and v2.number(samples.get("physics_length_scale"))
               and samples["physics_length_scale"] == record["physics_length_scale"],
               AT + "/evidence")
    v2.require(samples["substeps_per_frame"] == execution["solver_settings"]["values"]["substeps_per_frame"],
               RUN + "#/solver_settings/values/substeps_per_frame",
               "The run record's substeps differ from the samples sent to the solver")
    v2.require(execution["status"] == "complete" and check["publish"] is True and
               check["build_id"] == record["build_id"] and check["attempt_uuid"] == execution["attempt_uuid"],
               AT + "/status")
    warnings = _verified_warnings(check, snapshot, frames)
    v2.require(len(check["records"]["record_times"]) == frames - 1, CHECKS + "#/records")
    if execution["keep_xplt"]:
        evidence.append(need("model.xplt", "febio-xplt"))
    # The run's `--settings` file, kept when one was given: what it declares is what the record says came from it.
    name, declared = solver_settings.FILE_NAME, {}
    if name in data:
        evidence.append(need(name, solver_settings.FILE_FORMAT))
        declared = solver_settings.parse(data[name], name, interpolation=True)
    recorded = execution["solver_settings"]
    from_file = {key: recorded["values"][key] for key, source in recorded["sources"].items()
                 if source.get("from") == "settings"}
    v2.require(from_file == {key: value for key, value in declared.items() if key in recorded["values"]}
               and declared.get("motion_between_frames", execution["segment_settings"]["interpolation"])
               == execution["segment_settings"]["interpolation"],
               RUN + "#/solver_settings/sources", "The run record's settings differ from its settings file")
    surfaces, streams, tracks = [], [], []
    for row in record["result_seed"]["surfaces"]:
        ref = row["rest"]
        surfaces.append(_surface(row, need(BUILD_DIR + ref["path"], ref["format"])))
        for layer in LAYERS:
            reason = _unavailable(row, layer, execution["landmarks_applied"])
            if reason:
                streams.append(_stream(row, layer, reason))
                continue
            header_name, array_name, pc2_name = _paths(row, layer)
            header, array = need(header_name, STREAM), need(array_name, "npy")
            expected = _header(row, layer, frames, timeline, record["build_id"], array)
            v2.require(_object(data[header_name], header_name) == expected, header_name,
                       "Stream header differs from the sealed surface, timeline or layer")
            values = build.read_array(data, array, "<f8", (row["vertex_count"], 3), frames)
            evidence.extend((header, array))
            if row["tissue"]:
                evidence.append(need(pc2_name, "pc2/1"))
                with np.errstate(over="ignore"):
                    rounded = values.astype("<f4")
                v2.require(np.isfinite(rounded).all() and playback.pack_pc2(rounded) == data[pc2_name], pc2_name,
                           "PC2 differs from the float32 view of the archived layer")
            else:
                transforms = execution["rigid_tracks"][row["object_id"]]
                v2.require(len(transforms) == frames and all(
                    isinstance(m, list) and trajectory.rigid_problem(m) is None for m in transforms),
                    AT + v2.pointer("rigid_tracks", len(tracks)), "Invalid rigid transforms")
                rest = snapshot.rests[row["surface_id"]]
                v2.require(np.array_equal(_rigid_positions(rest, transforms), values), array_name,
                           "Rigid positions differ from the archived transform")
                tracks.append(_track(row, transforms))
            streams.append(_stream(row, layer, None, header, array, expected["shape"]))
    v2.require({ref["path"] for ref in evidence} == set(data), AT + "/evidence", "Unexpected candidate evidence")
    return dict(format=results.FORMAT, subject=_subject(execution, record, execution["recorded_run_id"]),
                scene=dict(**record["result_seed"]["scene"], verification="sealed_build"),
                coordinates=results.COORDINATES, producer=dict(adapter=None, writer=WRITER, software=execution["software"]),
                evidence=sorted(evidence, key=lambda item: item["path"]), surfaces=surfaces, streams=streams,
                timeline=timeline, rigid_tracks=tracks, status=dict(execution="complete", verification_scope="sealed_build",
                warnings=warnings, plausibility_passed=check["plausibility_passed"]))
