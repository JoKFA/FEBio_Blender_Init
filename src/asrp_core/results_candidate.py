"""Assemble and verify a published cold-start result from its archived evidence."""

from pathlib import Path

import numpy as np

from asrp_core import build, plausibility, playback, results, trajectory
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
VOLUME_WARNING = "volume_ratio_out_of_range"
VOLUME_EXAMPLE_LIMIT = 100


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


def _volume_summary(report, object_id, frames, elements):
    """Reapply the publish rule to the archived checks and summarize the volume exceptions."""
    checks_at = CHECKS + "#/checks"
    entries = report.get("checks")
    v2.require(isinstance(entries, dict), checks_at, "Missing plausibility checks")
    for name in ("b", "b2", "c"):
        item = entries.get(name)
        v2.require(isinstance(item, dict) and "passed" in item
                   and (item["passed"] is True or item["passed"] is None),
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
    v2.require(isinstance(warnings, list) and len(warnings) == count, warnings_at,
               "Volume warnings do not match the number of out-of-range ratios")
    if count == 0:
        return []

    examples, worst, worst_key = [], None, None
    previous = (-1, -1)
    smallest, largest = float("inf"), 0
    for i, warning in enumerate(warnings):
        location = f"{warnings_at}/{i}"
        v2.require(isinstance(warning, dict) and warning.get("code") == VOLUME_WARNING
                   and warning.get("object_id") == object_id and warning.get("expected") == [low, high],
                   location, "Only volume ratio warnings are allowed")
        element, frame, ratio = warning.get("element"), warning.get("frame"), warning.get("actual")
        v2.require(v2.count(element) and element < elements and v2.count(frame) and frame < frames
                   and v2.number(ratio) and minimum <= ratio <= maximum and (ratio < low or ratio > high)
                   and (frame, element) > previous,
                   location, "Invalid or out-of-order volume warning")
        previous = (frame, element)
        smallest, largest = min(smallest, ratio), max(largest, ratio)
        sample = dict(object_id=object_id, element=element, frame=frame, ratio=ratio)
        if i < VOLUME_EXAMPLE_LIMIT:
            examples.append(sample)
        # The bounds are reciprocal. Ties pick the latest frame and then the first element.
        severity = ratio if ratio > high else 1.0 / ratio
        key = (severity, frame, -element)
        if worst_key is None or key > worst_key:
            worst, worst_key = sample, key
    v2.require((minimum >= low or smallest == minimum) and (maximum <= high or largest == maximum),
               warnings_at, "Volume warnings do not include the recorded extreme ratios")
    # The original diagnostic fields point to the worst sample for existing readers.
    return [dict(code=VOLUME_WARNING, count=count, worst=worst, examples=examples,
                 object_id=object_id, element=worst["element"], frame=worst["frame"],
                 actual=worst["ratio"], expected=[low, high])]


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
    v2.require(v2.count(frames) and frames >= 2 and fps == record["solver_defaults"]["values"]["fps"], AT + "/timeline")
    timeline = _timeline(frames, fps)
    motion = store.strict_json(data[MOTION], MOTION)
    v2.require(motion["frames"] == frames and abs(motion["fps"] - fps) <= 1e-9
               and execution["landmarks_applied"] == (motion.get("landmarks") is not None), AT + "/timeline")
    samples = _object(data[SAMPLES], SAMPLES)
    v2.require(samples["build_id"] == record["build_id"] and samples["frames"] == frames and samples["fps"] == fps,
               AT + "/evidence")
    v2.require(execution["status"] == "complete" and check["publish"] is True and
               check["build_id"] == record["build_id"] and check["attempt_uuid"] == execution["attempt_uuid"],
               AT + "/status")
    warnings = _volume_summary(check, record["mesh"]["object_id"], frames, len(snapshot.mesh.tets))
    v2.require(len(check["records"]["record_times"]) == frames - 1, CHECKS + "#/records")
    if execution["keep_xplt"]:
        evidence.append(need("model.xplt", "febio-xplt"))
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
