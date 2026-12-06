"""`asrp run <scene.json> <trajectory.json>`: one physics run of a scene, start to finish (T-06a, docs/04 section 8).

1. `generate.build` checks the scene and trajectory, maps the attachments and writes the .feb (nothing is
   started if it refuses);
2. the run shell (`run.Prepared` -> `run.execute`, length_scale = k) makes the run folder, copies the
   inputs in, runs FEBio and writes physics/positions.json + positions.npy (the numbers, float64, frames x
   nodes x 3) already divided by k;
3. after a complete run, this module adds (all geometric mm, Z up, frames 0..N-1 of the trajectory; FEBio
   logs no frame 0, so frame 0 is the rest pose):

    physics/display.json          the display mesh at every frame, carried by the tet mesh (`embed`): a small
    physics/display.npy           header and the numbers (float64, frames x vertices x 3); `read_display`
    physics/settled_frame<n>.json the shape after the gravity-only settle, at the trajectory's
    physics/settled_frame<n>.obj  settle_until_frame n (14 for the lab's motions; playback starts from it,
                                  the lab's training does not): tet nodes and display mesh, and the display mesh as an OBJ with
                                  its faces. Written only when the trajectory names n >= 1 and every
                                  driver in use is at rest through frame n
    playback.json, playback.pc2   the display mesh and its point cache for Blender (`playback`)
    run_report.json               every temporary value and its source, the scene's simplifications,
                                  the generator's report, max|u|/δ per spring group, the plausibility
                                  checks a, b, b2, c, d (`plausibility`), return_to_settled (how far
                                  the tet nodes are from the settled shape once the drivers are back
                                  at rest; reported only), motion (the largest
                                  distance of any display vertex from its rest position over all frames,
                                  and the frame it occurs at), relative_to_head (per frame, the largest
                                  displacement of the free display vertices relative to the head, the
                                  body the hard attachments hold, minus the settled value; its maximum
                                  and frame; reported only, T-28), surface_health (flipped faces and
                                  stretched or squashed edges of the display surface against its rest
                                  shape, physics and final, at the last and the worst frame; reported
                                  only), surface_flags (what surface_health says in one line: flipped display
                                  faces are also added to `warnings`, so a PASSED run does not hide them; reported
                                  only, T-37), landmark_layer (below), timing. settled_shape also reports how far
                                  the tet nodes moved in the settle frame's last step (reported only), and three
                                  separate facts: `available` (the bones were still, the shape is written),
                                  `tissue_settled` (the tissue had stopped) and `comparable` (both)

When the trajectory has a `landmarks` section (T-09) the landmark layer is applied on top of the physics,
`final = physics + weights @ translations` (`skinning.deform`; the physics results above are not touched):

    final/display.json            the display mesh at every frame with the landmarks moved, same format as
    final/display.npy             physics/display.*
    playback_final.pc2            its point cache; playback.json then names both caches under "versions"

Without a `landmarks` section none of these exist; playback.json, playback.pc2 and physics/ are byte for byte what
they were, and run_report.json only gains `landmark_layer` (applied: false).
The checks stay physics checks. run_report.json says whether the layer was applied, how many landmarks
moved, the largest translation, and the largest difference between final and physics (with its frame).

A failed or cancelled run gets run_report.json (with check (a) failed) but no physics results.
"""

import json
import shutil
import tempfile
import time
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from asrp_core import (
    embed,
    febio,
    generate,
    plausibility,
    playback,
    provenance,
    run,
    skinning,
    trajectory,
)
from asrp_core import scene as scene_module

REPORT = "run_report.json"
DISPLAY = "physics/display.json"  # the header; the numbers are in DISPLAY_ARRAY
DISPLAY_ARRAY = "physics/display.npy"
DISPLAY_FORMAT = "asrp-display/2"
SETTLE_FRAMES = 5  # check (c) averages up to this many frames ending at settle_until_frame (one frame aliases the
# ringing); never frame 0, the rest pose, whose sag is exactly 0
# What a run that does not complete must not leave behind. A later stage that writes more files or report entries
# adds them here, so the one cleanup (`_discard_results`) stays complete.
FINAL_DISPLAY = "final/display.json"  # physics + landmark layer; same format as DISPLAY
FINAL_ARRAY = "final/display.npy"
FINAL_PLAYBACK = "playback_final.pc2"
PLAYBACK_FILES = ("playback.json", "playback.pc2")
RESULT_DIRS = ("physics", "final")
RESULT_FILES = (*PLAYBACK_FILES, FINAL_PLAYBACK)
RESULT_REPORT_KEYS = ("settled_shape", "return_to_settled", "spring_slip", "motion", "landmark_layer", "relative_to_head",
                      "surface_health", "surface_flags")
SLIP_LIMIT = 0.1  # docs/05 section 3: max|u| / δ above this, the spring result is off by more than ~2 %

def generator_settings(model: generate.Model | None = None) -> list[tuple]:
    """The settings the generator chose (all "ours"), for the run report next to the scene's own parameters. Read when
    a run is made, not when this module is imported, so the report says what the generator really used. With a model,
    the rhoi row is the value written into its .feb and says whether it came from the scene."""
    from_scene = model is not None and model.rhoi_from_scene
    rhoi = model.rhoi if model is not None else generate.RHOI
    return [
        ("generator.rhoi", rhoi, ("generalized-alpha spectral radius at infinity, from the scene's "
         "solver.numerical_damping_rhoi" if from_scene else "generalized-alpha spectral radius at infinity, the "
         "generator's default because the scene does not set solver.numerical_damping_rhoi") + ": 0 is FEBio's strongest "
         "damping of fast modes; numerical, not physical damping. Used by T-07's runs (tests/s3_attachment.py); docs/05 "
         "pit 2, T-28"),
        ("generator.gravity_sign_in_febio", generate.FEBIO_GRAVITY_SIGN, "docs/05 pit 1 (ADR-10): FEBio's const body load "
         "acts opposite to the manual, so the scene's physical gravity is written negated"),
        ("generator.gravity_from", 0.0, "gravity is on at full strength from t = 0, like the lab's frames 0-14"),
        ("generator.spring_offset_delta", f"{generate.SPRING_OFFSET_EDGES:g} x median tet edge x k", "docs/05 section 3: the anchors sit delta away along x, y, z "
         "(FEBio coordinates); delta must stay >= 10 x the slip, see max|u|/delta"),
        ("generator.spring_level_tolerance", generate.SPRING_LEVEL_TOLERANCE, "stiffness levels per spring group: log-spaced, as "
         "few as keep every node's binned stiffness within this fraction of its own value, each the mean of its members "
         "(one FEBio spring material per level); the level count and the largest error are in the generator report"),
        ("generator.max_distance_edges", generate.MAX_DISTANCE_EDGES, "a display vertex farther than this x the median tet edge "
         "from its tet stops the run (docs/05 section 3 rule 5)"),
        ("generator.max_retries", generate.MAX_RETRIES, "adaptive stepping as in tests/s2_lips_febio.py"),
        ("generator.dtmin_fraction", generate.DTMIN_FRACTION, "the step may shrink to this fraction of a frame step"),
        ("generator.motion_between_frames", "linear", "the rigid bodies' translation and rotation vector are interpolated "
         "linearly between frames (exact for a fixed hinge)"),
        ("plausibility.hard_tolerance_mm", plausibility.HARD_TOLERANCE_MM, "docs/07 section 3"),
        ("plausibility.sag_factor", plausibility.SAG_FACTOR, "check (c) passes when the measured sag is within this factor "
         "of the model's estimate, rho |g| k L^2 / (2 E), either way"),
    ]

class SceneRunError(Exception):
    """The scene could not be run; nothing was started. The message says what to do."""

    def __init__(self, message: str, at: str | None = None):
        super().__init__(message)
        self.at = at


@dataclass
class SceneRun:
    run_dir: Path
    status: str
    report: dict
    passed: bool  # complete and every plausibility check passed


def _dependency_names(scene: scene_module.Scene) -> list[str]:
    names = [t.mesh.path for t in scene.soft_tissues] + [t.tet_mesh.path for t in scene.soft_tissues]
    names += [b.mesh.path for b in scene.bones]
    if scene.landmarks is not None:
        names.append(scene.landmarks.weights.path)
    return names


def _inputs(model: generate.Model, trajectory_path: Path,
            revision_inputs: tuple[str, ...] | None = None) -> dict[str, Path]:
    """The files the run folder needs to be run again: scene.json, the trajectory, every file it refers to."""
    base = model.scene_path.parent
    out = {"scene.json": model.scene_path, "trajectory.json": trajectory_path}
    if revision_inputs is not None:
        # The verified revision's closure already has one entry per logical name.
        out.update((name, base / name) for name in revision_inputs)
        return out

    from asrp_core import v1_revision
    from asrp_core.revision_store import RevisionError, resolved_under

    root = base.resolve()
    for n in _dependency_names(model.scene):
        try:
            out[n] = resolved_under(root, v1_revision.logical_path(n))
        except RevisionError as exc:
            raise SceneRunError(str(exc)) from exc
    return out


def _retries(log: Path) -> int:
    text = log.read_text(errors="replace") if log.exists() else ""
    return text.count("Retrying time step")


def _write_obj(path: Path, vertices: np.ndarray, faces, header: str) -> None:
    lines = [f"# {header}"] + [f"v {x!r} {y!r} {z!r}" for x, y, z in vertices.tolist()]
    lines += ["f " + " ".join(str(i + 1) for i in f) for f in faces]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")


def slips(model: generate.Model, node_frames: np.ndarray) -> dict:
    """max|u| / δ per spring group: u is a spring node's distance from where its target puts the node's rest
    position, in FEBio coordinates (geometric x k, the coordinates δ is in), over every frame."""
    out = {}
    for g in model.groups:
        if g.kind != "spring" or not g.stiffness:
            continue
        nodes = np.array(sorted(g.stiffness))
        body = model.bodies[g.target]
        motion = body.transforms or [plausibility.IDENTITY] * len(node_frames)
        u = max(float(np.linalg.norm(node_frames[f][nodes] - plausibility._moved(motion[f], model.mesh.nodes[nodes]),
                                     axis=1).max()) for f in range(len(node_frames))) * model.k
        out[g.name] = {"max_slip_febio_mm": u, "delta_febio_mm": model.delta, "ratio": u / model.delta,
                       "flag": u / model.delta > SLIP_LIMIT}
    return out


def _parameters(model: generate.Model, trajectory_path: Path) -> list[dict]:
    rows = [{"where": f"scene.{w}", **p} for w, p in scene_module.parameters(model.scene.to_json())]
    rows += [{"where": w, "value": v, "source": "ours", "note": n} for w, v, n in generator_settings(model)]
    rows.append({"where": "trajectory.source", "value": model.trajectory.source,
                 "source": model.trajectory.source_tag or "unstated",
                 "note": f"{trajectory_path.name}: {model.trajectory.frames} frames at {model.trajectory.fps} fps"})
    return rows


def _discard_results(run_dir: Path, report: dict) -> None:
    """Remove every result of a run that did not complete: the result folders and files, and their report entries."""
    for name in RESULT_DIRS:
        shutil.rmtree(run_dir / name, ignore_errors=True)
    for name in RESULT_FILES:
        (run_dir / name).unlink(missing_ok=True)
    for key in RESULT_REPORT_KEYS:
        report.pop(key, None)


def _node_frames(model: generate.Model, positions: dict, logged: list[int]) -> np.ndarray:
    """The tet nodes at every frame, (frames, nodes, 3) geometric mm; frame 0 is the rest pose (FEBio logs none)."""
    index = {nid: i for i, nid in enumerate(positions["node_ids"])}
    tissue = [index[n + 1] for n in range(len(model.mesh.nodes))]
    node_frames = np.full((model.frames, len(model.mesh.nodes), 3), np.nan)
    node_frames[0] = model.mesh.nodes
    for f, frame in zip(logged, positions["positions"]):
        if 0 < f < model.frames:
            node_frames[f] = np.asarray(frame)[tissue]
    return node_frames


def _anchor_frames(model: generate.Model, positions: dict, logged: list[int]) -> np.ndarray:
    """The spring anchor nodes at every frame, (frames, anchors, 3) geometric mm; frame 0 is their rest position."""
    index = {nid: i for i, nid in enumerate(positions["node_ids"])}
    rest_febio = generate.node_rest_febio(model)
    anchor_ids = [sp.anchor for sp in model.springs]
    anchor_rest = np.array([rest_febio[a] for a in anchor_ids]).reshape(-1, 3) / model.k
    anchor_frames = np.full((model.frames, len(anchor_ids), 3), np.nan)
    anchor_frames[0] = anchor_rest
    for f, frame in zip(logged, positions["positions"]):
        if 0 < f < model.frames:
            anchor_frames[f] = np.asarray(frame)[[index[a] for a in anchor_ids]]
    return anchor_frames


def _physics_checks(model: generate.Model, node_frames: np.ndarray, display: np.ndarray, positions: dict,
                    logged: list[int], report: dict, *, material_values=None) -> tuple[dict, int | None]:
    """Checks b, b2, c, d; fills the report's motion, settled_shape, return_to_settled and spring_slip.
    Returns the checks and the frame of the settled shape to write (None: not available)."""
    checks = {}
    moved = np.linalg.norm(display - model.display[None], axis=2)  # (frames, vertices), geometric mm
    at = int(np.argmax(moved.max(axis=1)))
    report["motion"] = {"max_display_distance_mm": float(moved[at].max()), "frame": at}
    groups = [{"name": g.name, "kind": g.kind, "target": g.target, "nodes": g.nodes, "vertices": g.vertices}
              for g in model.groups]
    transforms = {name: b.transforms for name, b in model.bodies.items()}
    checks["b"] = plausibility.follows_bones(groups, model.mesh.nodes, node_frames, model.display, display, transforms)
    anchor_frames = _anchor_frames(model, positions, logged)
    checks["b2"] = plausibility.anchors_follow_bodies(
        anchor_frames[0], [{g.name: g.target for g in model.groups}[sp.group] for sp in model.springs],
        anchor_frames, transforms)
    attached = np.unique(np.concatenate([g.vertices for g in model.groups])) if model.groups else np.zeros(0, int)
    free = np.setdiff1d(np.arange(len(model.display)), attached)
    settle = model.trajectory.settle_until_frame
    settled = settle is not None and settle >= 1 and _still_until(model, settle)
    report["settled_shape"] = {"available": settled, "frame": settle if settled else None}
    if settled:
        if material_values is None:
            material_values = {name: param.value for name, param in model.scene.soft_tissues[0].material.params.items()}
        estimate = plausibility.expected_sag(model.display, free, attached, model.gravity,
                                             material_values["density_t_per_mm3"], material_values["E_mpa"], model.k)
        checks["c"] = plausibility.gravity_sag(model.display, display, free, model.gravity, estimate,
                                               range(max(1, settle - SETTLE_FRAMES + 1), settle + 1))
        report["settled_shape"] |= plausibility.tissue_step(node_frames, settle)  # reported; does not change `passed`
        # Three separate facts (T-37 item 13): `available` (the bones were still, so the shape is written),
        # `tissue_settled` (the tissue had stopped at that frame) and `comparable` (both: the frame can be compared with
        # another settled shape, e.g. Ziva's, without the comparison depending on when it was read).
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
    checks["d"] = plausibility.tet_mesh_valid(model.mesh.nodes, model.mesh.tets, node_frames)
    if settled:
        report["return_to_settled"] = plausibility.return_to_settled(
            node_frames, settle, [b.transforms for b in model.bodies.values()])
    report["spring_slip"] = slips(model, node_frames)
    report["relative_to_head"] = _relative_to_head(model, display, free, settle if settled else 0)
    return checks, (settle if settled else None)


def _relative_to_head(model: generate.Model, display: np.ndarray, free: np.ndarray, reference: int) -> dict:
    """Reported only (T-28): how far the free display vertices move against the head beyond the reference frame (the
    settled shape, else the rest pose). "The head" is the body the hard attachments hold (the skull in the lab's
    scene, moving when the head driver moves); with no hard attachment, or hard ones to two bodies, it is the world."""
    held = sorted({g.target for g in model.groups if g.kind == "hard"})
    body = held[0] if len(held) == 1 else None
    out = plausibility.relative_motion(model.display, display, free,
                                       model.bodies[body].transforms if body else None, reference)
    return {"body": body, "reference_frame": reference, **out}


def _landmark_layer(model: generate.Model, run_dir: Path, display: np.ndarray, report: dict) -> np.ndarray | None:
    """The landmark layer on top of the physics (T-09): final = display + weights @ translations, (frames,
    vertices, 3) mm, or None when the trajectory has no landmarks section. Fills report["landmark_layer"]."""
    found = trajectory.landmark_translations(model.trajectory)
    if found is None:
        report["landmark_layer"] = {"applied": False, "reason": "the trajectory has no landmarks section"}
        return None
    names, moves = found
    landmarks = model.scene.landmarks  # scene.check refused a trajectory with landmarks for a scene without
    skin = skinning.load(run_dir / landmarks.weights.path)  # the run folder's own copy of the scene's input
    if skin.weights.shape[0] != display.shape[1]:
        raise skinning.SkinError(f"the landmark weights have {skin.weights.shape[0]} rows but the display mesh has "
                                 f"{display.shape[1]} vertices; import the asset again so they come from the same mesh")
    if list(skin.names) != list(landmarks.names):  # the weight columns are in the skin file's order: never guess
        raise skinning.SkinError(
            f"the landmark weights list {len(skin.names)} landmarks and scene.json lists {len(landmarks.names)}, or "
            "the same landmarks in another order; the two must name the same landmarks in the same order. Import "
            "the asset again so both come from the same export")
    column = {n: i for i, n in enumerate(landmarks.names)}
    translations = np.zeros((display.shape[0], len(landmarks.names), 3))  # scene order; unnamed landmarks stay put
    for i, n in enumerate(names):
        translations[:, column[n]] = moves[:, i]
    final = skinning.deform(display, skin.weights, translations)
    shift = np.linalg.norm(final - display, axis=2)  # (frames, vertices)
    at = int(np.argmax(shift.max(axis=1)))
    report["landmark_layer"] = {
        "applied": True,
        "landmarks_moved": int(np.count_nonzero(np.any(translations != 0.0, axis=(0, 2)))),
        "max_translation_mm": float(np.linalg.norm(translations, axis=2).max()),
        "max_final_minus_physics_mm": float(shift[at].max()),
        "frame": at,
    }
    return final


def _surface_health(model: generate.Model, display: np.ndarray, final: np.ndarray | None) -> dict:
    """Reported only: the display surface against its rest shape (frame 0 of the display mesh), for the physics result
    and, when there is a landmark layer, the final shape; each at its last frame and at its worst frame. The five
    checks look only at the physics tet mesh; this is what a researcher looking at the surface sees. A flipped face is
    not a proof of self-intersection."""
    return {
        "physics": plausibility.surface_health(display[0], display, model.faces),
        "final": plausibility.surface_health(final[0], final, model.faces) if final is not None else None,
        "note": "reported only, not a check: faces and edges of the display surface against its rest shape (frame 0). "
                "A flipped face (normal against the rest normal) is not a proof of self-intersection; intersections "
                "are not measured. 'worst' is the frame with the most flipped faces (ties: the most edges shorter than "
                "half or longer than double their rest length)",
    }


def surface_flags(health: dict) -> dict:
    """What a plain PASSED hides (T-37 item 13): the five plausibility checks look only at the physics tet mesh, but the
    display surface can still have turned over. From `surface_health` (physics and, when there is a landmark layer,
    final): the flipped faces at the last and at the worst frame of each version, and one `line` that says so in words
    when any version has a flipped face (None otherwise). Reported only: it does not change `passed`, and a flipped face
    is not a proof of self-intersection."""
    versions = {}
    for version in ("physics", "final"):
        h = health.get(version) if isinstance(health, dict) else None
        versions[version] = None if not h else {
            "last": h["last"]["flipped_faces"], "worst": h["worst"]["flipped_faces"], "worst_frame": h["worst"]["frame"]}
    flipped = {v: s for v, s in versions.items() if s and s["worst"] > 0}
    line = None
    if flipped:
        parts = [f"{s['worst']} in the {v} version at frame {s['worst_frame']} ({s['last']} at the last frame)"
                 for v, s in flipped.items()]
        line = ("display surface: flipped faces, " + "; ".join(parts) + ". The plausibility checks look only at the tet "
                "mesh, so a PASSED run can still have them. Reported, not a check: a flipped face is not a proof of "
                "self-intersection (surface_health in run_report.json has the counts)")
    return {"flipped_faces": versions, "any_flipped": bool(flipped), "line": line}


def _outputs(settle: int | None, final: bool = False) -> list[str]:
    """The result files whose hashes go into the provenance record."""
    files = [run.POSITIONS, run.POSITIONS_ARRAY, DISPLAY, DISPLAY_ARRAY, *PLAYBACK_FILES]
    if settle is not None:
        files[4:4] = [f"{settled_path(settle)}.json", f"{settled_path(settle)}.obj"]
    if final:
        files += [FINAL_DISPLAY, FINAL_ARRAY, FINAL_PLAYBACK]
    return files


def run_scene(scene_path, trajectory_path, runs_dir: Path, exe: Path, name: str | None = None,
              on_progress=None, cancel=None, timeout: float = 3600, threads: int = febio.DEFAULT_THREADS,
              on_start=None, *, revision_inputs: tuple[str, ...] | None = None, keep_xplt: bool = False) -> SceneRun:
    """on_start(run_dir), if given, is called as soon as the run folder exists, before FEBio starts."""
    scene_path, trajectory_path = Path(scene_path), Path(trajectory_path)
    t0 = time.perf_counter()
    try:
        model = generate.build(scene_path, trajectory_path)
    except generate.GenerateError as e:
        message = str(e)
        # Match the diagnostics that generate.build and scene._check_trajectory emit for motion.
        motion_error = (": trajectory: " in message or "; trajectory: " in message
                        or message.startswith(("the trajectory needs ", "driver ", "a driver turns ")))
        raise SceneRunError(message, trajectory_path.name if motion_error else None) from e
    except (ValueError, TypeError, OverflowError, RecursionError) as e:
        # Some trajectory decoding errors escape the legacy checker without its trajectory: prefix.
        try:
            trajectory.read(trajectory_path)
        except (OSError, ValueError, TypeError, OverflowError, RecursionError):
            raise SceneRunError(str(e), trajectory_path.name) from e
        raise SceneRunError(str(e)) from e
    generated_s = time.perf_counter() - t0
    result = None
    try:
        with tempfile.TemporaryDirectory() as tmp:
            feb = Path(tmp) / run.FEB_NAME
            feb.write_text(model.feb_text, encoding="ascii", newline="\n")
            prepared = run.Prepared(
                feb, "generated", ["asrp", "run", scene_path.name, trajectory_path.name],
                {"generator": {w.split(".", 1)[1]: v for w, v, _ in generator_settings(model) if w.startswith("generator.")}
                 | {"spring_offset_delta_febio_mm": model.delta}},
                _inputs(model, trajectory_path, revision_inputs), length_scale=model.k)
            result = run.execute(prepared, runs_dir, exe, name or trajectory_path.stem, on_progress, cancel, timeout, threads,
                                  on_start, **({"keep_xplt": True} if keep_xplt else {}))
        return _finish_scene_run(result, model, trajectory_path, generated_s, revision_inputs, keep_xplt)
    except BaseException:
        if keep_xplt and result is not None:
            with suppress(OSError):
                run.unlink_with_retry(result.run_dir / run.PLOT_NAME)
        raise


def _finish_scene_run(result, model, trajectory_path, generated_s, revision_inputs, keep_xplt):
    run_dir = result.run_dir
    t1 = time.perf_counter()
    record = provenance.read(run_dir)
    if revision_inputs is not None:
        # Copy each logical file once, while retaining the keys used by v1 provenance and sealed baselines.
        from asrp_core.revision_store import logical_path

        inputs = record["inputs"]
        dependencies = {name: inputs[logical_path(name)] for name in _dependency_names(model.scene)}
        for name in revision_inputs:
            del inputs[name]
        inputs.update(dependencies)
    retries = _retries(run_dir / run.LOG_NAME)
    report = {
        "format": "asrp-run-report/1",
        "run_id": run_dir.name,
        "status": result.status,
        "frames": model.frames,
        "parameters": _parameters(model, trajectory_path),
        "simplifications": list(model.scene.simplifications),
        "warnings": list(model.warnings),
        "generator": model.report,
        "checks": {},
        "timing": {},
    }
    checks = {}
    status = result.status
    failure_text = result.failure.message if result.failure else None
    positions = logged = check_a = None
    try:
        if status == "complete":
            positions = run.read_positions(run_dir / run.POSITIONS)
            logged = [round(t * model.fps) for t in positions["times_s"]]
            check_a = plausibility.motion_completed("complete", model.frames, logged, retries)
            if not check_a.passed:  # FEBio reached the end time but dropped a frame: no results, like any failed run (T-08)
                status, failure_text = "failed", check_a.message
                _discard_results(run_dir, report)
                record["outputs"] = {}
                record["failure"] = {"frame": None, "message": check_a.message}
                report["status"] = "failed"
        if status != "complete":
            checks = _unrun_checks(check_a if logged is not None else
                                   plausibility.motion_completed(status, model.frames, [], retries, failure_text))
        else:
            checks["a"] = check_a
            node_frames = _node_frames(model, positions, logged)
            display = np.stack([embed.apply(model.embedding, p) for p in node_frames])
            found, settle = _physics_checks(model, node_frames, display, positions, logged, report)
            checks.update(found)
            final = _landmark_layer(model, run_dir, display, report)  # nothing is written yet
            report["surface_health"] = _surface_health(model, display, final)
            report["surface_flags"] = surface_flags(report["surface_health"])
            _write_results(run_dir, model, node_frames, display, settle, final)
            record["outputs"] = provenance.hash_files(run_dir, _outputs(settle, final is not None))
        # An invalid number (NaN, inf) in the report is a failed run, never a silently written one.
        json.dumps({**report, "checks": {key: c.to_json() for key, c in checks.items()}}, allow_nan=False)
    except Exception as e:  # FEBio finished but our own post-processing broke: the run must not look complete
        status = "failed"
        failure_text = run.scrub_paths(f"post-processing failed after FEBio finished: {type(e).__name__}: {e}", run_dir)
        _discard_results(run_dir, report)
        report["status"] = "failed"
        record["outputs"] = {}
        record["failure"] = {"frame": None, "message": failure_text}
        checks = _unrun_checks(plausibility.motion_completed("failed", model.frames, [], retries, failure_text))
    report["checks"] = {key: c.to_json() for key, c in checks.items()}
    if status == "complete" and (report.get("surface_flags") or {}).get("line"):
        report["warnings"].append(report["surface_flags"]["line"])  # its own line next to the PASSED (`asrp run` prints it)
    # Only an explicit False is a failure; None is "not run" (the reason is in the check). (a) must always run.
    passed = status == "complete" and checks["a"].passed is True and all(c.passed is not False for c in checks.values())
    if keep_xplt and not passed:
        run.unlink_with_retry(run_dir / run.PLOT_NAME)
    report["passed"] = passed
    report["not_run"] = {key: c.message for key, c in checks.items() if c.passed is None}
    febio_s = record.get("timing", {}).get("febio_seconds")
    steps = model.frames - 1
    report["timing"] = {
        "generate_s": round(generated_s, 3), "febio_s": febio_s, "post_s": round(time.perf_counter() - t1, 3),
        "febio_s_per_frame": round(febio_s / steps, 3) if febio_s else None,
    }
    (run_dir / REPORT).write_text(json.dumps(report, indent=2, ensure_ascii=False, allow_nan=False) + "\n",
                                       encoding="utf-8", newline="\n")
    record["outputs"] = {**record.get("outputs", {}), **provenance.hash_files(run_dir, [REPORT])} \
        if status == "complete" else {}
    record.pop("format", None)
    record["status"] = status
    provenance.write(run_dir, record)
    return SceneRun(run_dir, status, report, passed)


def _unrun_checks(check_a: plausibility.Check) -> dict:
    """The five checks of a run that did not complete: (a) as given, the others not run."""
    return {"a": check_a,
            "b": plausibility.Check("hard attachments follow their bones", None, "the run did not complete"),
            "b2": plausibility.Check("spring anchors follow their rigid bodies", None, "the run did not complete"),
            "c": plausibility.Check("gravity sag", None, "the run did not complete"),
            "d": plausibility.Check("the tet mesh stays valid", None, "the run did not complete")}


def read_display(path: Path) -> dict:
    """The display header plus "positions": a float64 array (frames, vertices, 3), geometric mm."""
    data = run.load_array(path, "positions", ("frames", "vertex_count"))
    shape = data["positions"].shape
    if list(shape) != [data["frames"], data["vertex_count"], 3]:
        raise run.RunError(f"{path.name} says {data['frames']} frames of {data['vertex_count']} vertices but its "
                           f"array has shape {list(shape)}. Run again.")
    return data


def settled_path(frame: int) -> str:
    return f"physics/settled_frame{frame}"


def _still_until(model: generate.Model, last: int) -> bool:
    """True when every moving body stays at its rest transform (identity) through frames 0..last, so
    those frames are the gravity-only settle the settled shape and check (c) assume."""
    eye = np.eye(4).ravel()
    for b in model.bodies.values():
        if b.transforms is None:
            continue
        for t in b.transforms[:last + 1]:
            if np.abs(np.asarray(t, dtype=float).ravel() - eye).max() > 1e-9:
                return False
    return True


def _write_results(run_dir: Path, model: generate.Model, node_frames: np.ndarray, display: np.ndarray,
                   settle: int | None = None, final: np.ndarray | None = None) -> None:
    (run_dir / "physics").mkdir(exist_ok=True)
    run.save_array(run_dir / DISPLAY, {
        "format": DISPLAY_FORMAT, "units": "mm", "fps": model.fps, "frames": model.frames,
        "vertex_count": int(len(model.display)), "mesh": model.scene.soft_tissues[0].mesh.path,
        "note": "frame 0 is the rest pose (FEBio logs no frame 0); positions are geometric mm (FEBio's / k)",
    }, display, Path(DISPLAY_ARRAY).name)
    if final is not None:
        run.save_array(run_dir / FINAL_DISPLAY, {
            "format": DISPLAY_FORMAT, "units": "mm", "fps": model.fps, "frames": model.frames,
            "vertex_count": int(len(model.display)), "mesh": model.scene.soft_tissues[0].mesh.path,
            "note": "physics + landmark layer (T-09); positions are geometric mm",
        }, final, Path(FINAL_ARRAY).name)
    if settle is not None:
        f = settle
        (run_dir / f"{settled_path(f)}.json").write_text(json.dumps({
            "format": "asrp-settled/1", "units": "mm", "frame": f, "time_s": f / model.fps,
            "note": "the shape after the gravity-only settle; playback starts here. NOT the base of the lab's saved "
            "training results, which sit on the rest shape (docs/13 E-13)",
            "tet_nodes": node_frames[f].tolist(), "display": display[f].tolist(),
        }), encoding="utf-8", newline="\n")
        _write_obj(run_dir / f"{settled_path(f)}.obj", display[f], model.faces,
                   f"{model.scene.soft_tissues[0].name}, frame {f} (settled under gravity), mm, Z up, asrp run (T-06a)")
    playback.write_surface_bundle(run_dir, model.display, model.faces, display, model.fps,
                                  run_dir / run.FEB_NAME, model.scene.soft_tissues[0].name,
                                  model.scene.soft_tissues[0].mesh.path, final)
