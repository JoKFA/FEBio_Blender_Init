"""The results manifest of a complete run folder of `asrp run <scene.json> <trajectory.json>` (SPEC 5, 5.2 items 1
and 2), read only: subject kind legacy_run, computed from the archived inputs, the report and the outputs.

Every file the provenance record lists is read once, under the run folder, and its bytes are checked against the
recorded length and digest before anything else uses them. The revision R is rebuilt from the archived scene.json
and the files it refers to by `v1_revision.freeze_v1`, the code an import uses. Then the records are checked against
each other: report and provenance, trajectory and scene, the display headers, arrays and PC2 caches, playback.json
and the archived OBJ. Evidence that contradicts itself is an error that names the offending file; it is never read
as a package or as a quieter manifest (ruling 18). Nothing is written.
"""

from __future__ import annotations

import io
import os
from pathlib import Path, PurePosixPath

import numpy as np

from asrp_core import (
    playback,
    provenance,
    results,
    results_bundle,
    run,
    scene_view,
    simulate,
    trajectory,
    v1_revision,
)
from asrp_core import scene as scene_module
from asrp_core.revision_store import (
    HEX64,
    RevisionError,
    canonical,
    logical_path,
    sha256,
    strict_json,
)

SCENE = "scene.json"
TRAJECTORY = "trajectory.json"
BINDING = "scene-binding.json"
PLAYBACK, PHYSICS_CACHE = simulate.PLAYBACK_FILES
GENERATED = "generated"
COMPLETE = "complete"
# layer -> (header, array, cache, producer), as simulate._write_results and playback.write_surface_bundle write them
LAYERS = {
    "physics": (simulate.DISPLAY, simulate.DISPLAY_ARRAY, PHYSICS_CACHE, "v1.embed"),
    "final": (simulate.FINAL_DISPLAY, simulate.FINAL_ARRAY, simulate.FINAL_PLAYBACK, "v1.landmark_skinning"),
}
VERSIONS = {"physics": PHYSICS_CACHE, "final": simulate.FINAL_PLAYBACK}
NOT_APPLIED = "landmark_layer_not_applied"
BONE_REASONS = {"physics": "legacy_no_vertex_array", "final": "no_display_postprocess"}
FIXED_FORMATS = {".npy": "npy", ".obj": "obj", ".pc2": "pc2/1", ".feb": "feb"}
OPAQUE = "opaque-v1"
IDENTITY = [1.0, 0.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0, 1.0]
_number, _index = results_bundle._number, results_bundle._index


def _invalid(message: str, at, expected=None, actual=None) -> RevisionError:
    return RevisionError("invalid", message, at, expected, actual)


def _object(value, at) -> dict:
    if not isinstance(value, dict):
        raise _invalid("Expected a JSON object", at)
    return value


def file_format(path: str, data: bytes) -> str:
    """File.format by SPEC 5.2: fixed names for NPY, OBJ, PC2 and FEBio XML; a JSON file's own format or
    format_version string (a tet mesh: asrp-tetmesh/<version>), else json; bytes that are not JSON are opaque."""
    suffix = PurePosixPath(path).suffix.lower()
    if suffix in FIXED_FORMATS:
        return FIXED_FORMATS[suffix]
    try:
        value = strict_json(data, path)
    except RevisionError:
        return OPAQUE
    if isinstance(value, dict):
        if value.get("format") == "asrp-tetmesh" and _index(value.get("format_version")):
            return f"asrp-tetmesh/{value['format_version']}"
        for key in ("format", "format_version"):
            if isinstance(value.get(key), str):
                return value[key]
    return "json"


def _records(prov: dict) -> tuple[dict[str, dict], set[str]]:
    """({logical path: {sha256, bytes}} for inputs and outputs, the input paths). A v1 scene may spell a reference
    with backslashes, so the names are put in the shared forward-slash form; a name recorded twice must agree."""
    recorded: dict[str, dict] = {}
    spelling: dict[str, str] = {}
    inputs: set[str] = set()
    for group in ("inputs", "outputs"):
        table = _object(prov.get(group), f"{provenance.FILE}#/{group}")
        for name, record in table.items():
            at = f"{provenance.FILE}#/{group}/{name}"
            try:
                path = logical_path(name)
            except RevisionError as exc:
                raise _invalid("A recorded file name is not a plain relative path inside the run folder", at,
                               actual=name) from exc
            if (not isinstance(record, dict) or set(record) != {"sha256", "bytes"}
                    or not isinstance(record["sha256"], str) or not HEX64.fullmatch(record["sha256"])
                    or not _index(record["bytes"]) or record["bytes"] < 0):
                raise _invalid("A recorded file is {sha256, bytes}", at)
            if spelling.setdefault(path.casefold(), path) != path or recorded.get(path, record) != record:
                raise _invalid("The same file is recorded twice with different spellings or digests", at)
            recorded[path] = record
            if group == "inputs":
                inputs.add(path)
    return recorded, inputs


def _read_recorded(root: Path, recorded: dict[str, dict]) -> dict[str, bytes]:
    files = {}
    for path in sorted(recorded):
        data = results.read_member(root, path)
        expected = recorded[path]
        if sha256(data) != expected["sha256"]:
            raise RevisionError("digest_mismatch", "The file differs from its provenance record", path,
                                expected["sha256"], sha256(data))
        if len(data) != expected["bytes"]:
            raise _invalid("The recorded length contradicts the recorded digest", path, expected["bytes"], len(data))
        files[path] = data
    return files


def _provenance(prov) -> str:
    """Checks the record is a complete generated run; returns its run_id."""
    at = provenance.FILE
    prov = _object(prov, at)
    if prov.get("format") != provenance.FORMAT:
        raise RevisionError("unsupported_format", "Unknown provenance format", f"{at}#/format", provenance.FORMAT,
                            prov.get("format"))
    if prov.get("mode") != GENERATED:
        raise RevisionError("unsupported_format", "Only a run generated from a scene has results to read",
                            f"{at}#/mode", GENERATED, prov.get("mode"))
    if prov.get("status") != COMPLETE:
        raise _invalid("The run did not complete, so it has no results", f"{at}#/status", COMPLETE, prov.get("status"))
    if not isinstance(prov.get("run_id"), str) or not prov["run_id"]:
        raise _invalid("run_id must be a non-empty string", f"{at}#/run_id")
    return prov["run_id"]


def _report(data: bytes, run_id: str) -> tuple[bool, bool]:
    """(passed, landmark layer applied) from run_report.json, after its run and status agree with provenance."""
    at = simulate.REPORT
    report = _object(strict_json(data, at), at)
    if report.get("format") != "asrp-run-report/1":
        raise RevisionError("unsupported_format", "Unknown run report format", f"{at}#/format", "asrp-run-report/1",
                            report.get("format"))
    if report.get("run_id") != run_id:
        raise _invalid("The report belongs to another run", f"{at}#/run_id", run_id, report.get("run_id"))
    if report.get("status") != COMPLETE:
        raise _invalid("The report contradicts the complete run in provenance.json", f"{at}#/status", COMPLETE,
                       report.get("status"))
    if not isinstance(report.get("passed"), bool):
        raise _invalid("passed must be true or false", f"{at}#/passed", actual=report.get("passed"))
    layer = report.get("landmark_layer")
    if not isinstance(layer, dict) or not isinstance(layer.get("applied"), bool):
        raise _invalid("landmark_layer.applied must be true or false", f"{at}#/landmark_layer")
    return report["passed"], layer["applied"]


def _require(paths, recorded, why: str) -> None:
    for path in paths:
        if path not in recorded:
            raise _invalid(f"A complete run records {path}: {why}", provenance.FILE, path)


def _timeline(traj_data: bytes, scene: scene_module.Scene) -> tuple[trajectory.Trajectory, float, list[float]]:
    try:
        traj = trajectory.from_json(strict_json(traj_data, TRAJECTORY))
    except trajectory.TrajectoryError as exc:
        raise _invalid(str(exc), TRAJECTORY) from exc
    if not _number(traj.fps) or traj.fps != scene.solver.fps.value:
        raise _invalid("The trajectory's fps differs from the scene's solver fps", f"{TRAJECTORY}#/fps",
                       scene.solver.fps.value, traj.fps)
    fps = float(traj.fps)  # always a float in the manifest (ruling 15)
    seconds = [i / fps for i in range(traj.frames)]
    if not _number(seconds[-1]):
        raise _invalid("fps is too small for the frame times to be finite", f"{TRAJECTORY}#/fps", actual=fps)
    return traj, fps, seconds


def _same_number(value, fps: float) -> bool:
    return _number(value) and float(value) == fps


def _check_playback(data: bytes, fps: float, frames: int, mesh: str, rest: tuple, feb_sha256: str,
                    final: bool) -> None:
    """playback.json against the trajectory, the archived OBJ (rows and polygons in their order), model.feb and the
    layers the report says were made."""
    at = PLAYBACK
    pb = _object(strict_json(data, at), at)
    if pb.get("format") != playback.FORMAT:
        raise RevisionError("unsupported_format", "Unknown playback format", f"{at}#/format", playback.FORMAT,
                            pb.get("format"))
    if pb.get("units") != "mm":
        raise _invalid("Units must be mm", f"{at}#/units", "mm", pb.get("units"))
    if not _same_number(pb.get("fps"), fps):
        raise _invalid("fps differs from the trajectory", f"{at}#/fps", fps, pb.get("fps"))
    if not _index(pb.get("frame_count")) or pb["frame_count"] != frames:
        raise _invalid("frame_count differs from the trajectory", f"{at}#/frame_count", frames, pb.get("frame_count"))
    results_bundle._check_rest(pb)
    vertices, faces = rest
    if (np.asarray(pb["vertices"], dtype="<f8").tobytes() != np.asarray(vertices, dtype="<f8").tobytes()
            or pb["faces"] != faces):
        raise _invalid(f"The rest rows or polygons differ from the archived {mesh}", f"{at}#/vertices", mesh)
    source = pb.get("source")
    expected_source = {"feb": run.FEB_NAME, "feb_sha256": feb_sha256, "surface": mesh}
    if not isinstance(source, dict) or {key: source.get(key) for key in expected_source} != expected_source:
        raise _invalid("source does not name the archived model.feb and display mesh", f"{at}#/source",
                       expected_source, source)
    if pb.get("cache") != PHYSICS_CACHE:
        raise _invalid("cache must name the physics cache", f"{at}#/cache", PHYSICS_CACHE, pb.get("cache"))
    versions = VERSIONS if final else None
    if pb.get("versions") != versions:
        raise _invalid("versions contradicts the landmark layer in run_report.json", f"{at}#/versions", versions,
                       pb.get("versions"))


def _array(data: bytes, at: str, shape: tuple[int, int, int]) -> np.ndarray:
    """A .npy file strictly: the npy format only, no pickle, no trailing bytes, little-endian float64 of the given
    shape, finite."""
    stream = io.BytesIO(data)
    try:
        array = np.lib.format.read_array(stream, allow_pickle=False)
    except (ValueError, EOFError) as exc:
        raise _invalid(f"Not a readable .npy array: {exc}", at) from exc
    if stream.read(1):
        raise _invalid("Bytes follow the array", at)
    if array.dtype != np.dtype("<f8"):
        raise _invalid("The array is not float64", at, "float64", str(array.dtype))
    if array.shape != shape:
        raise _invalid("The array's shape differs from the trajectory and the display mesh", at, list(shape),
                       list(array.shape))
    if not np.isfinite(array).all():
        raise _invalid("The array holds a NaN or infinite value", at)
    return array


def _check_layer(layer: str, files: dict[str, bytes], fps: float, frames: int, mesh: str, points: int) -> None:
    """One layer's header, array and PC2 cache, against each other and against the trajectory and the OBJ."""
    header_path, array_path, cache_path, _ = LAYERS[layer]
    header = _object(strict_json(files[header_path], header_path), header_path)
    if header.get("format") != simulate.DISPLAY_FORMAT:
        raise RevisionError("unsupported_format", "Unknown display header format", f"{header_path}#/format",
                            simulate.DISPLAY_FORMAT, header.get("format"))
    expected = {"units": "mm", "frames": frames, "vertex_count": points, "mesh": mesh,
                "array": PurePosixPath(array_path).name, "shape": [frames, points, 3]}
    for key, value in expected.items():
        if canonical(header.get(key)) != canonical(value):  # canonical: 8.0 or true is not the integer 8 or 1
            raise _invalid(f"{key} contradicts the trajectory, the display mesh or the array", f"{header_path}#/{key}",
                           value, header.get(key))
    if not _same_number(header.get("fps"), fps):
        raise _invalid("fps differs from the trajectory", f"{header_path}#/fps", fps, header.get("fps"))
    array = _array(files[array_path], array_path, (frames, points, 3))
    cache = results_bundle._read_pc2(files[cache_path], cache_path)
    if cache.shape != array.shape:
        raise _invalid("The cache's frames or points differ from the array", cache_path, list(array.shape),
                       list(cache.shape))
    with np.errstate(over="ignore"):  # a float64 beyond float32's range becomes inf and then differs
        rounded = array.astype("<f4")
    if cache.tobytes() != rounded.tobytes():
        raise _invalid(f"The cache is not the float32 of {array_path}, frame by frame and row by row", cache_path,
                       array_path)


def _final_files_absent(root: Path, recorded: dict) -> None:
    """A run whose report says no landmark layer was applied has no final files on disk or in its records."""
    for path in LAYERS["final"][:3]:
        if path in recorded or os.path.lexists(root / path):
            raise _invalid("A final-layer file exists while run_report.json says the layer was not applied", path,
                           simulate.REPORT)


def _rigid_tracks(scene: scene_module.Scene, traj: trajectory.Trajectory) -> list[dict]:
    """Each bone's 4x4 transform per frame from the archived scene and trajectory (`scene.driver_motion`); a fixed
    bone or a driver at rest is the identity."""
    try:
        motions = scene_module.driver_motion(scene, traj)
    except ValueError as exc:
        raise _invalid(str(exc), TRAJECTORY) from exc
    resting = {d.name for d in scene.drivers if d.absent_means_rest}
    tracks = []
    for bone in scene.bones:
        transforms = [IDENTITY] * traj.frames
        if bone.motion == "prescribed":
            if bone.driver in motions:
                transforms = [[float(x) for x in m] for m in motions[bone.driver]]
            elif bone.driver not in resting:
                raise _invalid(f"Bone {bone.name!r} follows driver {bone.driver!r}, which has no motion",
                               f"{TRAJECTORY}#/drivers")
        object_id = f"bone.{bone.name}"
        tracks.append({"object_id": object_id, "surface_id": f"surface.{object_id}.rest",
                       "producer": "v1.driver_motion", "transforms": transforms})
    return tracks


def read_run_folder(root: Path) -> results.ResultsRead:
    """The manifest of a run folder that holds provenance.json or run_report.json (the dispatch looked)."""
    if not os.path.lexists(root / provenance.FILE):  # name the record that is there (ruling 10)
        raise RevisionError("missing", "The run report has no provenance.json beside it", simulate.REPORT)
    prov_raw = results.read_member(root, provenance.FILE)
    prov = strict_json(prov_raw, provenance.FILE)
    run_id = _provenance(prov)
    recorded, inputs = _records(prov)
    _require((SCENE, TRAJECTORY, run.FEB_NAME), inputs, "the inputs it was run from")
    files = _read_recorded(root, recorded)
    files[provenance.FILE] = prov_raw
    if os.path.lexists(root / BINDING):
        files[BINDING] = results.read_member(root, BINDING)
    _require((simulate.REPORT, PLAYBACK, *LAYERS["physics"][:3]), recorded.keys() - inputs, "its results")
    passed, final = _report(files[simulate.REPORT], run_id)

    def read_files(names):
        for name in names:
            if name not in inputs:
                raise _invalid("scene.json refers to a file the run did not record as an input", SCENE, name)
        return {name: files[name] for name in names}

    frozen = v1_revision.freeze_v1(files[SCENE], read_files, SCENE)
    scene = scene_module.parse(strict_json(files[SCENE], SCENE)).scene
    if len(scene.soft_tissues) != 1:
        raise _invalid("A v1 run displays exactly one soft tissue", f"{SCENE}#/soft_tissues", 1,
                       len(scene.soft_tissues))
    traj, fps, seconds = _timeline(files[TRAJECTORY], scene)

    surfaces, rests = [], {}
    for kind, items in (("tissue", scene.soft_tissues), ("bone", scene.bones)):
        for item in items:
            path = v1_revision.logical_path(item.mesh.path)
            rests[item.name] = scene_view.read_obj(files[path], path)
            object_id = f"{kind}.{item.name}"
            surfaces.append({"object_id": object_id, "surface_id": f"surface.{object_id}.rest",
                             "reference_sha256": scene_view.reference_sha256(*rests[item.name]),
                             "rest": results.file_ref(path, "obj", files[path]), "order_scope": "archived_reference"})

    tissue = scene.soft_tissues[0]
    points = len(rests[tissue.name][0])
    layers = ["physics"]
    if final:
        if scene.landmarks is None:
            raise _invalid("run_report.json says the landmark layer was applied, but the scene has no landmarks",
                           simulate.REPORT)
        for path in LAYERS["final"][:3]:
            if path not in recorded.keys() - inputs:
                raise _invalid("run_report.json says the landmark layer was applied, but provenance.json does not "
                               "record its output", simulate.REPORT, path)
        layers.append("final")
    else:
        _final_files_absent(root, recorded)
    _check_playback(files[PLAYBACK], fps, traj.frames, tissue.mesh.path, rests[tissue.name],
                    sha256(files[run.FEB_NAME]), final)
    for layer in layers:
        _check_layer(layer, files, fps, traj.frames, tissue.mesh.path, points)

    evidence = {path: results.file_ref(path, file_format(path, data), data) for path, data in files.items()}
    streams = []
    for surface in surfaces:
        for layer, (header, array, _, producer) in LAYERS.items():
            stream = {"object_id": surface["object_id"], "surface_id": surface["surface_id"], "layer": layer,
                      "available": False, "reason": None, "producer": None, "header": None, "array": None,
                      "dtype": None, "shape": None, "first_row": None}
            if surface["object_id"].startswith("bone."):
                stream["reason"] = BONE_REASONS[layer]
            elif layer in layers:
                stream.update(available=True, producer=producer, header=evidence[header], array=evidence[array],
                              dtype="float64", shape=[traj.frames, points, 3], first_row=0)
            else:
                stream["reason"] = NOT_APPLIED
            streams.append(stream)

    manifest = {
        "format": results.FORMAT,
        "subject": {"kind": "legacy_run", "id": "legacy-run." + sha256(prov_raw), "recorded_run_id": run_id,
                    "session_id": None, "state_id": None, "parent_state_id": None, "build_id": None,
                    "absent_reason": "not_recorded_by_v1", "continuable": False},
        "scene": {"store_id": None, "revision": sha256(canonical(frozen.manifest)), "verification": "archived_v1"},
        "coordinates": dict(results.COORDINATES),
        "producer": {"adapter": results.ADAPTER, "software": prov.get("software")},
        "evidence": [evidence[path] for path in sorted(evidence)],
        "status": {"execution": COMPLETE, "plausibility_passed": passed, "verification_scope": "archived_reference",
                   "warnings": []},
        "timeline": {"fps": fps, "absolute_frames": list(range(traj.frames)), "seconds": seconds},
        "surfaces": surfaces,
        "streams": streams,
        "rigid_tracks": _rigid_tracks(scene, traj),
    }
    return results.ResultsRead(manifest, results.manifest_digest(manifest))
