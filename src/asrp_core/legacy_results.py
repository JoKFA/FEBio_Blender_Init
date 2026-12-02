"""The results manifest of a complete run folder of `asrp run <scene.json> <trajectory.json>` (SPEC 5, 5.2 items 1
and 2), read only: subject kind legacy_run, computed from the archived inputs, the report and the outputs.

Every file the provenance record lists is read once, under the run folder, and its bytes are checked against the
recorded length and digest before anything else uses them. The revision R is assembled from the archived scene.json
and the files it refers to by `v1_revision.assemble_v1`, the same R an import gives, without today's import check.
Then the records are checked against each other and against the recognised writer's own conventions
(`simulate`, `playback.write_surface_bundle`, `generate`): report and provenance, the outputs the writer always
records, trajectory and scene, the landmark layer's preconditions, the display headers, arrays and PC2 caches,
playback.json and the archived OBJ. Evidence that contradicts itself is an error that names the offending record;
it is never read as a package or as a quieter manifest (ruling 18). Nothing is written.

Scope: this proves that the sealed files and the writer's conventions agree with each other. The provenance record
is not signed, so it is not a defence against an archive whose files were rewritten and whose digests were resealed;
nor does it re-derive the solve (no step counts from model.feb, no frame times from the solver log).
Limit: every recorded file is held in memory and arrays are copied when compared, which suits the surfaces this
card targets but not very large archives.
"""

from __future__ import annotations

import io
import os
from collections.abc import Callable
from pathlib import Path, PurePosixPath

import numpy as np

from asrp_core import (
    generate,
    provenance,
    results,
    run,
    scene_view,
    simulate,
    skinning,
    tetmesh,
    trajectory,
    v1_revision,
)
from asrp_core import scene as scene_module
from asrp_core.results_bundle import check_rest, finite_number, is_index, playback_object, read_pc2
from asrp_core.revision_store import (
    HEX64,
    RevisionError,
    canonical,
    is_uuid4,
    logical_path,
    sha256,
    strict_json,
    verify_digest,
)

SCENE = "scene.json"
TRAJECTORY = "trajectory.json"
BINDING = results.BINDING_NAME
JOB_BINDING = results.JOB_BINDING_NAME
PLAYBACK, PHYSICS_CACHE = simulate.PLAYBACK_FILES
GENERATED = "generated"
COMPLETE = "complete"
REPORT_FORMAT = "asrp-run-report/1"
DISPLAY_FORMAT = "asrp-display/2"
# layer -> (header, array, cache, producer), as simulate._write_results and playback.write_surface_bundle write them
LAYERS = {
    "physics": (simulate.DISPLAY, simulate.DISPLAY_ARRAY, PHYSICS_CACHE, "v1.embed"),
    "final": (simulate.FINAL_DISPLAY, simulate.FINAL_ARRAY, simulate.FINAL_PLAYBACK, "v1.landmark_skinning"),
}
DISPLAY_HEADERS = frozenset(layer[0] for layer in LAYERS.values())
VERSIONS = {"physics": PHYSICS_CACHE, "final": simulate.FINAL_PLAYBACK}
NOT_APPLIED = "landmark_layer_not_applied"
BONE_REASONS = {"physics": "legacy_no_vertex_array", "final": "no_display_postprocess"}
FIXED_FORMATS = {".npy": "npy", ".obj": "obj", ".pc2": "pc2/1", ".feb": "feb"}
OPAQUE = "opaque-v1"
IDENTITY = [1.0, 0.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0, 1.0]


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
        if value.get("format") == tetmesh.FORMAT and value.get("format_version") == tetmesh.FORMAT_VERSION:
            return v1_revision.TET[1]
        for key in ("format", "format_version"):
            if isinstance(value.get(key), str):
                return value[key]
    return "json"


def _records(prov: dict) -> tuple[dict[str, dict], set[str]]:
    """({path: {sha256, bytes}} for inputs and outputs, the input paths). Input names keep the v1 scene's rule (a
    reference may use backslashes, put in forward-slash form); output names follow the rule of results records.
    Input spellings that give the same logical path with the same record are one file (a scene may write a path two
    ways, and the writer then records both); any other second listing (another case, another record, or an output) is
    refused."""
    recorded: dict[str, dict] = {}
    seen: dict[str, tuple[str, str, str]] = {}  # casefolded path -> (first spelling, path, group)
    inputs: set[str] = set()
    for group in ("inputs", "outputs"):
        table = _object(prov.get(group), f"{provenance.FILE}#/{group}")
        for name, record in table.items():
            at = f"{provenance.FILE}#/{group}/{name}"
            if group == "outputs":
                path = results.check_member_name(name, at)
            else:
                try:
                    path = logical_path(name)
                except RevisionError as exc:
                    raise _invalid("A recorded file name is not a plain relative path inside the run folder", at,
                                   actual=name) from exc
            if path.casefold() in {provenance.FILE, BINDING, JOB_BINDING, results.RESULTS_NAME, results.REQUIRED_NAME}:
                raise _invalid("Run metadata cannot appear in the provenance file table", at)
            if (not isinstance(record, dict) or set(record) != {"sha256", "bytes"}
                    or not isinstance(record["sha256"], str) or not HEX64.fullmatch(record["sha256"])
                    or not is_index(record["bytes"]) or record["bytes"] < 0):
                raise _invalid("A recorded file is {sha256, bytes}", at)
            first, first_path, first_group = seen.setdefault(path.casefold(), (name, path, group))
            same_input = group == first_group == "inputs" and first_path == path and recorded.get(path) == record
            if (first, first_group) != (name, group) and not same_input:
                raise _invalid("The same file is listed under two spellings or with two digests", at, first, name)
            recorded[path] = record
            if group == "inputs":
                inputs.add(path)
    return recorded, inputs


def _read_recorded(read: Callable[[str], bytes], recorded: dict[str, dict]) -> dict[str, bytes]:
    files = {}
    for path in sorted(recorded, key=display_header_first):
        data = read(path)
        expected = recorded[path]
        if sha256(data) != expected["sha256"]:
            raise RevisionError("digest_mismatch", "The file differs from its provenance record", path,
                                expected["sha256"], sha256(data))
        if len(data) != expected["bytes"]:
            raise _invalid("The recorded length contradicts the recorded digest", path, expected["bytes"], len(data))
        check_display_format(path, data)
        files[path] = data
    return files


def _provenance(prov) -> str:
    """Checks the record is a complete generated run without a recorded failure; returns its run_id."""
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
    if prov.get("failure"):
        raise _invalid("A failure is recorded beside status complete", f"{at}#/failure", None, prov["failure"])
    if not isinstance(prov.get("run_id"), str) or not prov["run_id"]:
        raise _invalid("run_id must be a non-empty string", f"{at}#/run_id")
    return prov["run_id"]


def display_header_first(path: str) -> tuple[bool, str]:
    """A display header is dispatched before the files it describes are demanded."""
    return path not in DISPLAY_HEADERS, path


def check_display_format(path: str, data: bytes) -> None:
    if path in DISPLAY_HEADERS:
        header = _object(strict_json(data, path), path)
        if header.get("format") != DISPLAY_FORMAT:
            raise RevisionError("unsupported_format", "Unknown display header format", f"{path}#/format",
                                DISPLAY_FORMAT, header.get("format"))


def _report(data: bytes, run_id: str) -> tuple[bool, bool, int | None]:
    """(passed, landmark layer applied, settled frame) from run_report.json, after its run and status agree with
    provenance and its `passed` agrees with its own checks by the writer's rule (`simulate.run_scene`)."""
    at = simulate.REPORT
    report = _object(strict_json(data, at), at)
    if report.get("format") != REPORT_FORMAT:
        raise RevisionError("unsupported_format", "Unknown run report format", f"{at}#/format", REPORT_FORMAT,
                            report.get("format"))
    if report.get("run_id") != run_id:
        raise _invalid("The report belongs to another run", f"{at}#/run_id", run_id, report.get("run_id"))
    if report.get("status") != COMPLETE:
        raise _invalid("The report contradicts the complete run in provenance.json", f"{at}#/status", COMPLETE,
                       report.get("status"))
    if not isinstance(report.get("passed"), bool):
        raise _invalid("passed must be true or false", f"{at}#/passed", actual=report.get("passed"))
    checks = report.get("checks")
    if not isinstance(checks, dict) or "a" not in checks:
        raise _invalid("checks must include check (a)", f"{at}#/checks")
    for name, check in checks.items():
        if (not isinstance(check, dict) or "passed" not in check
                or (check["passed"] is not None and not isinstance(check["passed"], bool))):
            raise _invalid("Each check must declare passed as true, false or null", f"{at}#/checks/{name}/passed")
    if checks["a"]["passed"] is not True:
        raise _invalid("Check (a) must pass in a complete run", f"{at}#/checks/a/passed", True, checks["a"]["passed"])
    by_rule = all(c["passed"] is not False for c in checks.values())
    if report["passed"] != by_rule:
        raise _invalid("passed contradicts the report's own checks", f"{at}#/passed", by_rule, report["passed"])
    layer = report.get("landmark_layer")
    if not isinstance(layer, dict) or not isinstance(layer.get("applied"), bool):
        raise _invalid("landmark_layer.applied must be true or false", f"{at}#/landmark_layer")
    settled = report.get("settled_shape")
    settle = None
    if isinstance(settled, dict) and settled.get("available") is True:
        settle = settled.get("frame")
        if not is_index(settle) or settle < 1:
            raise _invalid("settled_shape.frame must be a frame after the rest pose", f"{at}#/settled_shape/frame",
                           actual=settle)
    return report["passed"], layer["applied"], settle


def _scene(files: dict[str, bytes], inputs: set[str],
           labels: dict | None) -> tuple[v1_revision.V1Revision, scene_module.Scene]:
    """The in-memory revision and parsed scene, with its preferred tet meshes checked against it."""
    def read_files(names):
        for name in names:
            if name not in inputs:
                raise _invalid("scene.json refers to a file the run did not record as an input", SCENE, name)
        return {name: files[name] for name in names}

    frozen = v1_revision.assemble_v1(files[SCENE], read_files, SCENE, display_names=labels)
    parsed = scene_module.parse(strict_json(files[SCENE], SCENE))
    if not parsed.ok:
        raise _invalid("; ".join(parsed.errors), SCENE)
    scene = parsed.scene
    for index, tissue in enumerate(scene.soft_tissues):
        path = v1_revision.logical_path(tissue.tet_mesh.path)
        document = tetmesh.TetMeshDocument(path, _object(strict_json(files[path], path), path))
        checked = scene_module.Report()
        try:
            # Use the loader's tet-only check with sealed bytes in place of a disk path.
            scene_module._check_tet_mesh(Path("."), lambda _, document=document: document,
                                         tissue, scene.units, checked)
            if not checked.errors:
                continue
            # Recover full digests for the structured error; the scene checker reports shortened digests.
            _, meta = tetmesh.load(document)
        except tetmesh.ContentMismatch as exc:
            raise RevisionError("digest_mismatch", "The tet mesh differs from its recorded content digest",
                                path, exc.expected, exc.actual) from exc
        except (ValueError, TypeError, OverflowError) as exc:
            raise _invalid(f"Invalid tet mesh: {exc}", path) from exc
        declared = f"{SCENE}#/soft_tissues/{index}/tet_mesh/content_sha256"
        if tissue.tet_mesh.content_sha256 != meta["content_sha256"]:
            raise RevisionError("digest_mismatch", "The tet mesh content differs from its declared digest", declared,
                                tissue.tet_mesh.content_sha256, meta["content_sha256"])
        if tissue.source_obj.sha256 != meta["source"]["sha256"]:
            raise RevisionError("digest_mismatch", "The tet mesh was made from another surface", path,
                                tissue.source_obj.sha256, meta["source"]["sha256"])
        raise _invalid("; ".join(checked.errors), path)
    return frozen, scene


def _timeline(traj_data: bytes, scene: scene_module.Scene) -> tuple[trajectory.Trajectory, float]:
    """The trajectory and its fps as a float. A number no float can hold is reported only where this reader
    converts one (fps, frames, driver matrices, landmark translations); fields the writer ignores are left alone.
    The frame times are built by the caller once the arrays have shown that `frames` is real."""
    tree = strict_json(traj_data, TRAJECTORY)
    if isinstance(tree, dict) and tree.get("format_version") != trajectory.FORMAT_VERSION:
        raise RevisionError("unsupported_format", "Unknown trajectory format", f"{TRAJECTORY}#/format_version",
                            trajectory.FORMAT_VERSION, tree.get("format_version"))
    try:
        traj = trajectory.from_json(tree)
    except trajectory.TrajectoryError as exc:
        raise _invalid(str(exc), TRAJECTORY) from exc
    except OverflowError as exc:  # a driver matrix or landmark translation that no float can hold
        raise _invalid("A driver matrix or landmark translation holds a number no float can hold", TRAJECTORY) \
            from exc
    for key in ("fps", "frames"):
        if not finite_number(getattr(traj, key)):
            raise _invalid(f"{key} is a number no float can hold", f"{TRAJECTORY}#/{key}")
    if traj.frames < 2:  # generate.build refuses it: frame 0 is the rest pose
        raise _invalid("A run needs at least 2 frames", f"{TRAJECTORY}#/frames", 2, traj.frames)
    if traj.fps != scene.solver.fps.value:
        raise _invalid("The trajectory's fps differs from the scene's solver fps", f"{TRAJECTORY}#/fps",
                       scene.solver.fps.value, traj.fps)
    fps = float(traj.fps)  # always a float in the manifest (ruling 15)
    if not finite_number((traj.frames - 1) / fps):
        raise _invalid("fps is too small for the frame times to be finite", f"{TRAJECTORY}#/fps", actual=fps)
    return traj, fps


def _landmark_layer(root: Path, scene: scene_module.Scene, traj: trajectory.Trajectory, points: int) -> None:
    """What `simulate._landmark_layer` needs to apply the layer: landmarks in the scene, landmark motion in the
    trajectory naming only the scene's landmarks, and a weights file the writer's reader accepts, with one row per
    display row and the scene's names in the scene's order."""
    if scene.landmarks is None:
        raise _invalid("run_report.json says the landmark layer was applied, but the scene has no landmarks",
                       simulate.REPORT, f"{SCENE}#/landmarks")
    found = trajectory.landmark_translations(traj)
    if found is None:
        raise _invalid("run_report.json says the landmark layer was applied, but the trajectory moves no landmark",
                       f"{TRAJECTORY}#/landmarks")
    unknown = sorted(set(found[0]) - set(scene.landmarks.names))
    if unknown:
        raise _invalid("The trajectory moves landmarks the scene does not list", f"{TRAJECTORY}#/landmarks/names",
                       actual=unknown)
    path = v1_revision.logical_path(scene.landmarks.weights.path)
    # skinning.load reads a path; the name was confined to the run folder and its bytes verified a moment ago
    try:
        skin = skinning.load(root / path)
    except (ValueError, TypeError, IndexError, OverflowError) as exc:
        raise _invalid(run.scrub_paths(str(exc), root), path) from exc
    except OSError as exc:
        raise RevisionError("io", f"Cannot read landmark weights: {exc.strerror or type(exc).__name__}", path) from exc
    if skin.weights.shape[0] != points:
        raise _invalid("The landmark weights have another row count than the display surface", path, points,
                       skin.weights.shape[0])
    if list(skin.names) != list(scene.landmarks.names):
        raise _invalid("The landmark weights do not name the scene's landmarks in the scene's order", path,
                       list(scene.landmarks.names), list(skin.names))


def _same_number(value, fps: float) -> bool:
    return finite_number(value) and float(value) == fps


def _check_playback(data: bytes, fps: float, frames: int, tissue: scene_module.SoftTissue, rest: tuple,
                    feb_sha256: str, final: bool) -> None:
    """playback.json is the one `playback.write_surface_bundle` writes for this run: the trajectory's frames, the
    archived OBJ (rows and polygons in their order), the run's one material, model.feb and the layers made."""
    at = PLAYBACK
    pb = playback_object(data, at)
    if pb.get("units") != "mm":
        raise _invalid("Units must be mm", f"{at}#/units", "mm", pb.get("units"))
    if not _same_number(pb.get("fps"), fps):
        raise _invalid("fps differs from the trajectory", f"{at}#/fps", fps, pb.get("fps"))
    if not is_index(pb.get("frame_count")) or pb["frame_count"] != frames:
        raise _invalid("frame_count differs from the trajectory", f"{at}#/frame_count", frames, pb.get("frame_count"))
    check_rest(pb)
    vertices, faces = rest
    mesh = tissue.mesh.path
    if np.asarray(pb["vertices"], dtype="<f8").tobytes() != np.asarray(vertices, dtype="<f8").tobytes():
        raise _invalid(f"The rest rows differ from the archived {mesh}", f"{at}#/vertices", mesh)
    if pb["faces"] != faces:
        raise _invalid(f"The polygons differ from the archived {mesh}", f"{at}#/faces", mesh)
    written = {"node_ids": None, "materials": [tissue.name], "face_materials": [0] * len(faces)}
    for key, value in written.items():
        if key not in pb or canonical(pb[key]) != canonical(value):
            raise _invalid(f"{key} is not what the writer writes for this run", f"{at}#/{key}", value, pb.get(key))
    source = pb.get("source")
    if not isinstance(source, dict) or source.get("feb") != run.FEB_NAME or source.get("surface") != mesh:
        raise _invalid("source does not name the archived model.feb and display mesh", f"{at}#/source",
                       {"feb": run.FEB_NAME, "surface": mesh}, source)
    if source.get("feb_sha256") != feb_sha256:
        raise RevisionError("digest_mismatch", "source.feb_sha256 differs from model.feb", f"{at}#/source/feb_sha256",
                            source.get("feb_sha256"), feb_sha256)
    if pb.get("cache") != PHYSICS_CACHE:
        raise _invalid("cache must name the physics cache", f"{at}#/cache", PHYSICS_CACHE, pb.get("cache"))
    versions = VERSIONS if final else None
    if pb.get("versions") != versions:
        raise _invalid("versions contradicts the landmark layer in run_report.json", f"{at}#/versions", versions,
                       pb.get("versions"))


def read_npy(data: bytes, at: str, shape: tuple[int, int, int]) -> np.ndarray:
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
    """One layer's header, array and PC2 cache, against each other and against the trajectory and the OBJ (the
    header's format was checked first)."""
    header_path, array_path, cache_path, _ = LAYERS[layer]
    header = strict_json(files[header_path], header_path)
    expected = {"units": "mm", "frames": frames, "vertex_count": points, "mesh": mesh,
                "array": PurePosixPath(array_path).name, "shape": [frames, points, 3]}
    for key, value in expected.items():
        if canonical(header.get(key)) != canonical(value):  # canonical: 8.0 or true is not the integer 8 or 1
            raise _invalid(f"{key} contradicts the trajectory, the display mesh or the array", f"{header_path}#/{key}",
                           value, header.get(key))
    if not _same_number(header.get("fps"), fps):
        raise _invalid("fps differs from the trajectory", f"{header_path}#/fps", fps, header.get("fps"))
    array = read_npy(files[array_path], array_path, (frames, points, 3))
    cache = read_pc2(files[cache_path], cache_path)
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
    bone or a driver at rest is the identity. Only a motion this cold start could have run: as `generate.build`
    requires, every driven body with attachments starts at the identity."""
    try:
        motions = scene_module.driver_motion(scene, traj)
    except ValueError as exc:
        raise _invalid(str(exc), TRAJECTORY) from exc
    resting = {d.name for d in scene.drivers if d.absent_means_rest}
    bones = {b.name: b for b in scene.bones}
    anchors = {a.name: a for a in scene.anchors}
    drivers = {b.driver for b in scene.bones if b.motion == "prescribed"}
    for attachment in scene.attachments:
        body = bones.get(attachment.target)
        driver = (body.driver if body.motion == "prescribed" else None) if body else (
            anchors[attachment.target].driver if attachment.target in anchors else None)
        if driver is not None and not (driver in resting and driver not in motions):
            drivers.add(driver)
            first = motions[driver][0] if driver in motions else None
            if first is None or np.abs(np.asarray(first, dtype=float) - np.eye(4).ravel()).max() \
                    > generate.REST_TOLERANCE:
                raise _invalid(f"Driver {driver!r} does not start at the rest pose (identity), so a cold start "
                               "could not have run it", f"{TRAJECTORY}#/drivers/{driver}")
    for driver in sorted(drivers):
        if driver not in motions and driver not in resting:
            raise _invalid(f"Driver {driver!r} moves a body but has no motion", f"{TRAJECTORY}#/drivers")
    tracks = []
    for bone in scene.bones:
        transforms = [IDENTITY] * traj.frames
        if bone.motion == "prescribed" and bone.driver in motions:
            transforms = [[float(x) for x in m] for m in motions[bone.driver]]
        object_id = f"bone.{bone.name}"
        tracks.append({"object_id": object_id, "surface_id": f"surface.{object_id}.rest",
                       "producer": "v1.driver_motion", "transforms": transforms})
    return tracks


def _binding(data: bytes, scene: bytes) -> dict:
    binding = _object(strict_json(data, BINDING), BINDING)
    if binding.get("format") != results.BINDING_FORMAT:
        raise RevisionError("unsupported_format", "Unknown run binding format", BINDING,
                            results.BINDING_FORMAT, binding.get("format"))
    if (set(binding) != {"format", "store_id", "revision", "display_names", "scene_input_sha256"}
            or not is_uuid4(binding["store_id"]) or not isinstance(binding["display_names"], dict)):
        raise _invalid("Invalid scene binding fields", BINDING)
    for field in ("revision", "scene_input_sha256"):
        if not isinstance(binding[field], str) or not HEX64.fullmatch(binding[field]):
            raise _invalid("Expected a lowercase SHA-256 digest", f"{BINDING}#/{field}")
    verify_digest(scene, binding["scene_input_sha256"], SCENE)
    return binding


def read_run_folder(root: Path, *, allow_binding: bool = False,
                    sealed_files: dict[str, bytes] | None = None) -> results.ResultsRead:
    """Reconstruct a complete run's manifest. New runs may supply a binding and already-read evidence."""
    def read(path: str) -> bytes:
        if sealed_files is not None and path in sealed_files:
            return sealed_files[path]
        return results.read_member(root, path)

    has_binding = (sealed_files is not None and BINDING in sealed_files) or os.path.lexists(root / BINDING)
    if has_binding and not allow_binding:
        raise RevisionError("unsupported_format", "A run binding requires the results-required marker", BINDING)
    if (sealed_files is None or provenance.FILE not in sealed_files) and not os.path.lexists(root / provenance.FILE):
        # Name the record that is there (ruling 10).
        raise RevisionError("missing", "The run report has no provenance.json beside it", simulate.REPORT)
    prov_raw = read(provenance.FILE)
    prov = strict_json(prov_raw, provenance.FILE)
    run_id = _provenance(prov)
    recorded, inputs = _records(prov)
    outputs = recorded.keys() - inputs
    for path in (SCENE, TRAJECTORY, run.FEB_NAME):
        if path not in inputs:
            raise _invalid("A complete run records the inputs it was run from", provenance.FILE, path)
    files = _read_recorded(read, recorded)
    files[provenance.FILE] = prov_raw
    if simulate.REPORT not in outputs:
        raise _invalid("A complete run records its report", provenance.FILE, simulate.REPORT)
    passed, final, settle = _report(files[simulate.REPORT], run_id)
    if final:
        for path in LAYERS["final"][:3]:
            if path not in outputs:
                raise _invalid("run_report.json says the landmark layer was applied, but provenance.json does not "
                               "record its output", simulate.REPORT, path)
    else:
        _final_files_absent(root, recorded)
    binding = None
    if has_binding:
        files[BINDING] = read(BINDING)
        binding = _binding(files[BINDING], files[SCENE])
    if (sealed_files is not None and JOB_BINDING in sealed_files) or os.path.lexists(root / JOB_BINDING):
        if binding is None:
            raise _invalid("A job binding requires a scene binding", JOB_BINDING)
        data = read(JOB_BINDING)
        job = _object(strict_json(data, JOB_BINDING), JOB_BINDING)
        if job.get("format") != results.JOB_BINDING_FORMAT:
            raise RevisionError("unsupported_format", "Unknown job binding format", JOB_BINDING,
                                results.JOB_BINDING_FORMAT, job.get("format"))
        if (set(job) != {"format", "job_id", "request_sha256"} or not is_uuid4(job["job_id"])
                or not isinstance(job["request_sha256"], str) or not HEX64.fullmatch(job["request_sha256"])):
            raise _invalid("Invalid job binding fields", JOB_BINDING)
        files[JOB_BINDING] = data
    labels = binding["display_names"] if binding is not None else None
    frozen, scene = _scene(files, inputs, labels)
    revision = canonical(frozen.manifest)
    scene_identity = {"store_id": None, "revision": sha256(revision), "verification": "archived_v1"}
    if binding is not None:
        if labels.keys() != {row["id"] for row in frozen.manifest["entities"]}:
            raise _invalid("The binding must name every scene entity", f"{BINDING}#/display_names")
        verify_digest(revision, binding["revision"], f"{BINDING}#/revision")
        scene_identity.update(store_id=binding["store_id"], verification="bound_revision")
    if len(scene.soft_tissues) != 1:
        raise _invalid("A v1 run displays exactly one soft tissue", f"{SCENE}#/soft_tissues", 1,
                       len(scene.soft_tissues))
    traj, fps = _timeline(files[TRAJECTORY], scene)
    if settle is not None and settle >= traj.frames:
        raise _invalid("settled_shape.frame is outside the trajectory", f"{simulate.REPORT}#/settled_shape/frame",
                       actual=settle)
    for path in simulate._outputs(settle, final):  # what the writer always records
        if path not in outputs:
            raise _invalid("The writer records this output for every complete run", provenance.FILE, path)

    surfaces, rests = [], {}  # rests by object id: a tissue and a bone may share a name
    for kind, items in (("tissue", scene.soft_tissues), ("bone", scene.bones)):
        for item in items:
            path = v1_revision.logical_path(item.mesh.path)
            object_id = f"{kind}.{item.name}"
            rests[object_id] = scene_view.read_obj(files[path], path)
            surfaces.append({"object_id": object_id, "surface_id": f"surface.{object_id}.rest",
                             "reference_sha256": scene_view.reference_sha256(*rests[object_id]),
                             "rest": results.file_ref(path, "obj", files[path]), "order_scope": "archived_reference"})

    tissue = scene.soft_tissues[0]
    rest = rests[f"tissue.{tissue.name}"]
    points = len(rest[0])
    layers = ["physics", "final"] if final else ["physics"]
    if final:
        _landmark_layer(root, scene, traj, points)
    elif scene.landmarks is not None and traj.landmarks is not None:
        raise _invalid("run_report.json says the landmark layer was not applied, but trajectory.json has landmarks",
                       f"{simulate.REPORT}#/landmark_layer/applied")
    _check_playback(files[PLAYBACK], fps, traj.frames, tissue, rest, sha256(files[run.FEB_NAME]), final)
    for layer in layers:
        _check_layer(layer, files, fps, traj.frames, tissue.mesh.path, points)
    seconds = [i / fps for i in range(traj.frames)]  # frames is now the arrays' own frame count
    tracks = _rigid_tracks(scene, traj)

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
        "scene": scene_identity,
        "coordinates": dict(results.COORDINATES),
        "producer": {"adapter": results.ADAPTER, "software": prov.get("software")},
        "evidence": [evidence[path] for path in sorted(evidence)],
        "status": {"execution": COMPLETE, "plausibility_passed": passed, "verification_scope": "archived_reference",
                   "warnings": []},
        "timeline": {"fps": fps, "absolute_frames": list(range(traj.frames)), "seconds": seconds},
        "surfaces": surfaces,
        "streams": streams,
        "rigid_tracks": tracks,
    }
    return results.ResultsRead(manifest, results.manifest_digest(manifest))
