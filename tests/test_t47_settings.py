"""T-47 slice 1: the session solver settings leave the build record (everyday level, synthetic stand-in solver).

Written before the code, as the judge of slice 1. The documents it follows, which changed first:
- docs/architecture/store-and-results-interface.md 2.4 (`asrp build`, `asrp run BUILD MOTION --candidate-build`);
- docs/architecture/build-and-attachments.md "五层设置归属" and "各层细则";
- docs/decisions/ADR-47.md section 3 and docs/tasks/T-47.md (起步约束 first bullet; 收卡记录 change 5).

What the documents say, and what is judged here:
- `build.json` is `asrp-build/2`; its `physical` part holds three settings and their sources (gravity_mm_per_s2, damping,
  fps) and nothing of the session or the segment: no substeps, rhoi, retries, target iterations, step-size fallback,
  quasi-Newton method, analysis type, interpolation. `build_id` is the canonical digest of the whole record without its
  `build_id`; the record seals the scene revision, so another revision is another build.
- the candidate run needs `--store`. It resolves the session settings ONCE from the scene revision the build names, in
  the store, and writes them into `candidate-run.json` (`solver_settings`: values, sources, environment; and
  `segment_settings`: interpolation, smooth_samples_per_substep). What it sends to the solver is the same.

Updated in slice 3 for the card's dated change (7) and G-17 (2.4 "这三项不在场景里"): substeps, rhoi and the
interpolation are no longer scene settings. Migration writes what a v1 scene declares into
`scene.json#/session_defaults`; the run takes each from its `--settings` file (copied as `settings.json`), then
`session_defaults`, then the default (substeps have none). What changed in the expected values, and why:
- a value taken from the scene is recorded `{"from":"scene","pointer":"scene.json#/session_defaults/<key>"}` (was:
  any text naming the scene and the key); a default is exactly `{"from":"default"}`;
- the hand-edited second revision changes `session_defaults` (was: `solver`, which is now refused as the old placement);
  its build still differs from the base build only by the revision it names;
- the altered-revision case changes a `session_defaults` value (was: `solver`); still `digest_mismatch`;
- substeps declared nowhere: the build is made (the build does not read session settings) and the run is refused
  `invalid` at `--settings` (was: refused at the build or the run, with `substeps_per_frame` somewhere in the error);
- new: another substeps value through `--settings` on the same revision runs the same build (change (7) cancels the
  part of change (5) that made a changed substeps declaration a new revision).
- a wrong store, a store without the revision, a missing `--store`, a runs folder inside the store: refused before any
  run folder exists and before the solver starts; the store is read only; a published result needs the store no more.

Expected values are worked out by hand from what each scene declares: frame rate, frame count (tests/t46_scene.py),
substeps and rhoi. The step size is 1 / (fps x substeps), the time steps (frames - 1) x substeps, the minimal step
(1 / 256) of that, the plate's curve K x OFFSET[0] x min(1, f / RAMP) with the monotone cubic Hermite midpoints done on
paper in the comments. Never the product's own output.

The page does not fix the exact names inside `sources` and `environment`, nor the layout of `physical`. The helpers
below accept a string or an object per source, and look for the thread counts and the executable by their meaning;
the values they must find are fixed.
"""

import copy
import hashlib
import json
import os
import shutil
import xml.etree.ElementTree as ET
from pathlib import Path

import c02_support as c
import pytest
import t45_bundle as b
import t46_scene as t

TOL = 1e-9
K = t.K

# What each scene declares (tests/cube_scene.py declares fps 30, one substep, damping 0 and gravity -9810 along z).
DEFAULT = dict(fps=30, substeps=1, rhoi=0.0, damping=0.0, gravity=[0.0, 0.0, -9810.0], interpolation="linear")
A_SOLVER = dict(fps=24, substeps_per_frame=3, damping=0.375, gravity_mm_per_s2=[0.0, 0.0, -4905.0],
                numerical_damping_rhoi=0.25)
A = dict(fps=24, substeps=3, rhoi=0.25, damping=0.375, gravity=[0.0, 0.0, -4905.0], interpolation="linear")
B_SOLVER = dict(substeps_per_frame=2, numerical_damping_rhoi=-2.0, motion_between_frames="smooth")
B = dict(DEFAULT, substeps=2, rhoi=-2.0, interpolation="smooth")
R1 = dict(DEFAULT, substeps=4, rhoi=0.5, interpolation="linear")  # the hand-edited revision of the two-revision store

SESSION_WORDS = ("substeps", "rhoi", "numerical_damping", "max_retries", "opt_iter", "dtmin", "qn_method",
                 "motion_between_frames", "interpolation", "smooth_samples", "analysis")
PHYSICAL = {"gravity_mm_per_s2", "damping", "fps"}


# --- reading what a run wrote --------------------------------------------------------------------------------------


def entries(value):
    """Every (key, value) pair of a JSON value, at any depth."""
    if isinstance(value, dict):
        for key, item in value.items():
            yield key, item
            yield from entries(item)
    elif isinstance(value, list):
        for item in value:
            yield from entries(item)


def session_words_in(text: str) -> list[str]:
    return [word for word in SESSION_WORDS if word in text.lower()]


def build_text(folder: Path) -> str:
    return "\n".join(p.read_bytes().decode("utf-8") for p in sorted(Path(folder).rglob("*.json")))


def physical_values(record: dict) -> dict:
    """{name: value} of the three physical settings, whether `physical` keeps them directly or under `values`."""
    part = record["physical"]
    flat = part["values"] if isinstance(part.get("values"), dict) else {k: v for k, v in part.items() if k != "sources"}
    return {key: (item["value"] if isinstance(item, dict) and "value" in item else item) for key, item in flat.items()}


def tree(folder: Path) -> dict[str, bytes]:
    return {p.relative_to(folder).as_posix(): p.read_bytes() for p in sorted(Path(folder).rglob("*")) if p.is_file()}


def sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def values_of(spec: dict) -> dict:
    return {"analysis": "dynamic", "substeps_per_frame": spec["substeps"], "numerical_damping_rhoi": spec["rhoi"],
            "max_retries": 8, "opt_iter": 10, "dtmin_fraction": 1 / 256, "qn_method": "BFGS"}


# --- hand expectations on model.feb ----------------------------------------------------------------------------------


def points(feb: ET.Element, lc: int) -> list[tuple[float, float]]:
    (controller,) = [x for x in feb.iter("load_controller") if int(x.get("id")) == lc]
    return [tuple(float(v) for v in p.text.split(",")) for p in controller.iter("pt")]


def flat(points) -> list[float]:
    """The numbers of a list of points, one after the other; pytest.approx does not take nested tuples."""
    return [float(v) for p in points for v in p]


def plate_x(feb: ET.Element) -> list[tuple[float, float]]:
    (bc,) = [x for x in feb.find("Rigid") if x.get("type") == "rigid_displacement" and x.findtext("rb") == "rb_plate"
             and x.findtext("dof").strip() == "x"]
    return points(feb, int(bc.find("value").get("lc")))


def check_model(feb: ET.Element, spec: dict) -> None:
    """The solver's input is the declared settings: time steps, step size, retries, target iterations, minimal step,
    rhoi, BFGS, gravity (FEBio's const load acts opposite, docs/05 pit 1), mass damping, the must points."""
    fps, substeps = spec["fps"], spec["substeps"]
    dt = 1.0 / (fps * substeps)
    control = feb.find("Control")
    assert control.findtext("analysis") == "DYNAMIC"
    assert int(control.findtext("time_steps")) == (t.FRAMES - 1) * substeps
    assert float(control.findtext("step_size")) == pytest.approx(dt, rel=1e-12)
    stepper = control.find("time_stepper")
    assert int(stepper.findtext("max_retries")) == 8 and int(stepper.findtext("opt_iter")) == 10
    assert float(stepper.findtext("dtmin")) == pytest.approx(dt / 256, rel=1e-12)
    assert float(stepper.findtext("dtmax")) == pytest.approx(dt, rel=1e-12)
    assert control.find("solver/qn_method").get("type") == "BFGS"
    assert float(control.findtext("solver/rhoi")) == spec["rhoi"]
    loads = {x.get("name"): x for x in feb.find("Loads")}
    gravity = [float(loads["gravity"].findtext(axis)) for axis in "xyz"]
    assert gravity == pytest.approx([-g for g in spec["gravity"]], abs=1e-12)
    if spec["damping"]:
        assert float(loads["damping"].findtext("C")) == spec["damping"]
    else:
        assert "damping" not in loads
    (must,) = [x for x in feb.iter("load_controller") if x.get("name") == "must_points"]
    assert flat(tuple(float(v) for v in p.text.split(",")) for p in must.iter("pt")) == pytest.approx(
        flat((f / fps, dt) for f in range(t.FRAMES)), abs=1e-12)


def check_plate_curve(feb: ET.Element, spec: dict) -> None:
    """The plate's x curve: K x OFFSET[0] x min(1, f / RAMP) = 0, .25, .5, .75, 1, 1 ... at f / fps; linear between the
    frames, or the monotone cubic Hermite curve with substeps x 4 pieces per frame. Hermite on paper:
    h00 = 2s^3 - 3s^2 + 1, h10 = s^3 - 2s^2 + s, h01 = -2s^3 + 3s^2, h11 = s^3 - s^2, the tangents of the 0 .25 .5 .75 1 1
    ramp (per frame) 0.25 at the start and between, 0 at f = 4 where the slope changes sign to zero. Frame 3 to 4 with
    v0 = .75, v1 = 1, m0 = .25, m1 = 0: s = 1/2 gives .375 + .03125 + .5 = .90625; s = 1/8 gives .78466796875.
    Frame 0 to 1 is a straight line (m0 = m1 = .25): s = 1/2 gives .125. Frame 4 to 5 stays at 1."""
    fps, per = spec["fps"], spec["substeps"] * 4
    ramp = [K * t.OFFSET[0] * min(1.0, f / t.RAMP) for f in range(t.FRAMES)]
    curve = plate_x(feb)
    if spec["interpolation"] == "linear":
        assert all(len(p) == 2 for p in curve)
        assert flat(curve) == pytest.approx(flat((f / fps, v) for f, v in enumerate(ramp)), abs=1e-12)
        return
    assert len(curve) == (t.FRAMES - 1) * per + 1
    times = [p[0] for p in curve]
    assert all(a < b_ for a, b_ in zip(times, times[1:], strict=False))
    for f, v in enumerate(ramp):
        assert list(curve[f * per]) == pytest.approx([f / fps, v], abs=1e-12)
    midway = per // 2
    for f, v in ((0, 0.125), (3, 0.90625), (4, 1.0)):
        assert list(curve[f * per + midway]) == pytest.approx([(f + 0.5) / fps, v], abs=1e-12)
    assert hermite(0.75, 1.0, 0.25, 0.0, 1 / 8) == pytest.approx(0.78466796875, abs=1e-15)  # the docstring's hand value
    k = max(1, per // 8)  # a point a little into frame 3 to 4: s = k / per (1/8 for two substeps, 1/12 for three)
    s = k / per
    assert list(curve[3 * per + k]) == pytest.approx([(3 + s) / fps, hermite(0.75, 1.0, 0.25, 0.0, s)], abs=1e-12)


def hermite(v0: float, v1: float, m0: float, m1: float, s: float) -> float:
    """The cubic Hermite basis of check_plate_curve's docstring, written out by hand."""
    return ((2 * s**3 - 3 * s**2 + 1) * v0 + (s**3 - 2 * s**2 + s) * m0 + (-2 * s**3 + 3 * s**2) * v1
            + (s**3 - s**2) * m1)


# --- hand expectations on what is recorded ---------------------------------------------------------------------------


def check_sources(sources: dict, from_scene: set, from_settings: frozenset = frozenset()) -> None:
    """2.4: `{"from":"settings","pointer":"settings.json#/<key>"}`, `{"from":"scene","pointer":
    "scene.json#/session_defaults/<key>"}` or `{"from":"default"}`. `analysis` stays a scene setting
    (scene.json#/solver/analysis): the page fixes only that it comes from the scene."""
    assert set(sources) == set(values_of(DEFAULT)), sorted(sources)
    for key, entry in sources.items():
        text = json.dumps(entry).lower()
        if key in from_settings:
            assert entry == {"from": "settings", "pointer": f"settings.json#/{key}"}, (key, entry)
        elif key == "analysis" and key in from_scene:
            assert "scene" in text and key in text, f"{key} must say it came from the scene, with the field: {entry}"
        elif key in from_scene:
            assert entry == {"from": "scene", "pointer": f"scene.json#/session_defaults/{key}"}, (key, entry)
        else:
            assert entry == {"from": "default"}, f"{key} must say it is a default: {entry}"


def check_environment(environment: dict, exe: Path, threads: int) -> None:
    """FEBio's program name and SHA-256 (of the stand-in wrapper the run was given), the requested and the actual
    thread count, the thread environment variables."""
    text = json.dumps(environment)
    assert exe.name in text and sha(exe) in text, environment
    requested = {v for k, v in entries(environment) if "request" in k.lower() and isinstance(v, int)}
    effective = {v for k, v in entries(environment) if "effective" in k.lower() and isinstance(v, int)}
    assert requested == {threads} and effective == {min(threads, os.cpu_count() or 1)}, environment
    (variables,) = [v for _, v in entries(environment) if isinstance(v, dict) and "OMP_NUM_THREADS" in v]
    assert variables["OMP_NUM_THREADS"] == str(min(threads, os.cpu_count() or 1))


def check_record(record: dict, spec: dict, from_scene: set, exe: Path, threads: int = 1,
                 from_settings: frozenset = frozenset()) -> None:
    settings = record["solver_settings"]
    assert set(settings) == {"values", "sources", "environment"}, sorted(settings)
    assert settings["values"] == values_of(spec)
    check_sources(settings["sources"], from_scene, from_settings)
    check_environment(settings["environment"], exe, threads)
    assert record["segment_settings"] == {"interpolation": spec["interpolation"], "smooth_samples_per_substep": 4}


def check_result(run: dict, case: dict, spec: dict) -> None:
    manifest = run["manifest"]
    assert manifest["status"]["execution"] == "complete" and manifest["scene"]["revision"] == case["rev"]
    assert manifest["timeline"]["absolute_frames"] == list(range(t.FRAMES)) and manifest["timeline"]["fps"] == spec["fps"]
    assert manifest["timeline"]["seconds"] == pytest.approx([f / spec["fps"] for f in range(t.FRAMES)], abs=1e-12)
    (tissue,) = [o for o in c.ok(c.cli("scene", "inspect", case["rev"], "--store", case["store"]))["objects"]
                 if o["role"] == "tissue"]
    physics = t.load_array(run["folder"], t.stream(manifest, tissue["id"], "physics")["array"])
    assert abs(physics - t.expected_physics(case["v1"]["display"])).max() <= TOL
    assert run["samples"]["fps"] == spec["fps"] and run["samples"]["substeps_per_frame"] == spec["substeps"]
    (evidence,) = [e for e in manifest["evidence"] if e["path"] == "candidate-run.json"]
    assert evidence["sha256"] == sha(run["folder"] / "candidate-run.json"), "the manifest names the run record by digest"


# --- inputs ----------------------------------------------------------------------------------------------------------


def make_case(tmp: Path, tag: str, solver: dict | None, fps: int = t.FPS) -> dict:
    folder = tmp / f"v1_{tag}"
    v1 = t.make_v1(folder, solver=solver)
    motion = t.make_motion(folder, fps=fps)
    store = tmp / f"store_{tag}"
    rev = t.migrate(folder, store)["revision"]
    out = tmp / f"build_{tag}"
    built = t.build(rev, store, out)
    return dict(tmp=tmp, tag=tag, v1=v1, motion=motion, store=store, rev=rev, build=out, built=built,
                record=json.loads((out / "build.json").read_bytes()), store_id=built["store_id"])


def published(case: dict, name: str, env: dict, *more, store: Path | None = None) -> dict:
    proc = t.candidate_run(case["build"], case["motion"], case["tmp"] / f"runs_{name}", env, *more,
                           store=store or case["store"], name=name)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    folder = t.run_folder(proc)
    return dict(proc=proc, folder=folder, manifest=c.ok(c.cli("results", "inspect", folder)),
                record=json.loads((folder / "candidate-run.json").read_bytes()),
                samples=json.loads((folder / "samples.json").read_bytes()), feb=ET.parse(folder / "model.feb").getroot())


@pytest.fixture(scope="module")
def tmp(tmp_path_factory):
    return tmp_path_factory.mktemp("t47_settings")


@pytest.fixture(scope="module")
def env(tmp):
    return t.standin(tmp)


@pytest.fixture(scope="module")
def exe(env):
    return Path(env["ASRP_FEBIO"])


@pytest.fixture(scope="module")
def base(tmp):
    return make_case(tmp, "base", None)


@pytest.fixture(scope="module")
def declared(tmp):
    """Scene A: fps 24, three substeps, rhoi .25, damping .375, other gravity; a motion at 24 frames per second."""
    return make_case(tmp, "a", A_SOLVER, fps=24)


@pytest.fixture(scope="module")
def smooth(tmp):
    """Scene B: two substeps, rhoi -2 (FEBio's Newmark rule), smooth motion between frames."""
    return make_case(tmp, "b", B_SOLVER)


@pytest.fixture(scope="module")
def base_run(base, env):
    return published(base, "base", env, "--expect-store-id", base["store_id"])


@pytest.fixture(scope="module")
def declared_run(declared, env):
    return published(declared, "a", env, "--expect-store-id", declared["store_id"])


@pytest.fixture(scope="module")
def smooth_run(smooth, env):
    return published(smooth, "b", env)


def declare_r1(manifest: dict) -> None:
    """The base revision with its session defaults changed: four substeps, rhoi .5, linear motion between frames
    declared (shapes copied from the substeps entry migration wrote; slice 3: these live in `session_defaults`)."""
    defaults = manifest["session_defaults"]
    defaults["substeps_per_frame"]["value"] = 4
    for key, value in (("numerical_damping_rhoi", 0.5), ("motion_between_frames", "linear")):
        entry = copy.deepcopy(defaults["substeps_per_frame"])
        entry["value"] = value
        entry["source"][0]["pointer"] = f"/solver/{key}/value"
        defaults[key] = entry


@pytest.fixture(scope="module")
def two(base, env, tmp):
    """One store, two revisions: the base one (substeps 1) and a hand-edited one (substeps 4, rhoi .5), each built and
    run against the SAME store."""
    store = shutil.copytree(base["store"], tmp / "store_two")
    rev1 = b.hand_edit(store, base["rev"], declare_r1)
    out = tmp / "build_r1"
    built = t.build(rev1, store, out)
    before = c.snapshot(store)
    first = published(base, "two_r0", env, store=store)
    second = published(dict(base, build=out, rev=rev1, built=built), "two_r1", env, store=store)
    assert c.snapshot(store) == before, "a run changed the store, which must be read only"
    return dict(store=store, rev0=base["rev"], rev1=rev1, built0=base["built"], built1=built, build1=out, r0=first, r1=second)


# --- 1. the build record keeps only what enters the physics -------------------------------------------------------------


def test_the_scan_for_session_settings_flags_the_old_record_and_a_renamed_copy_and_passes_a_clean_one():
    old = {"solver_defaults": {"values": {"substeps_per_frame": 1, "fps": 30}, "max_retries": 8, "opt_iter": 10}}
    assert {"substeps", "max_retries", "opt_iter"} <= set(session_words_in(json.dumps(old)))
    assert session_words_in(json.dumps({"physical": {"substeps": 3}})) == ["substeps"]
    assert session_words_in(json.dumps({"x": {"rhoi_value": 0.25}})) == ["rhoi"]
    clean = {"physical": {"fps": 30, "damping": 0.0, "gravity_mm_per_s2": [0.0, 0.0, -9810.0]}}
    assert session_words_in(json.dumps(clean)) == []


@pytest.mark.parametrize("which, spec", [("base", DEFAULT), ("declared", A), ("smooth", B)])
def test_the_build_is_format_2_and_its_physical_part_has_gravity_damping_and_fps_with_their_sources(
        request, which, spec):
    case = request.getfixturevalue(which)
    record = case["record"]
    assert record["format"] == "asrp-build/2"
    assert "solver_defaults" not in record, "the session settings are still in the build record"
    assert physical_values(record) == {"gravity_mm_per_s2": spec["gravity"], "damping": spec["damping"],
                                       "fps": spec["fps"]}
    text = json.dumps(record["physical"])
    for field in PHYSICAL:
        assert f"/solver/{field}" in text or f"solver.{field}" in text, f"`physical` does not say where {field} came from"
    assert set(record["physical"]) - {"values", "sources"} in (set(), PHYSICAL)


@pytest.mark.parametrize("which", ["base", "declared", "smooth"])
def test_no_session_or_segment_setting_appears_anywhere_in_the_build_folder(request, which):
    """The scenes A and B declare other values than the defaults, so a build that kept them (under any name that holds
    one of the words) would show them; the words are the names of the session table and the segment settings."""
    case = request.getfixturevalue(which)
    assert session_words_in(build_text(case["build"])) == []


# --- 2. the run takes the settings from the scene revision in the store -----------------------------------------------------


def test_with_a_scene_that_declares_nothing_else_the_run_records_and_sends_the_defaults(base, base_run, exe):
    check_model(base_run["feb"], DEFAULT)
    check_plate_curve(base_run["feb"], DEFAULT)
    check_record(base_run["record"], DEFAULT, {"analysis", "substeps_per_frame"}, exe)
    check_result(base_run, base, DEFAULT)


def test_a_scene_that_declares_other_values_shows_them_in_the_solver_input_and_in_the_record(
        declared, declared_run, exe):
    """fps 24, three substeps: 27 time steps of 1/72 s, minimal step 1/18432 s, rhoi .25, damping .375 s^-1, gravity
    -4905 along z (written as +4905); frame f of the plate at f / 24 s."""
    check_model(declared_run["feb"], A)
    check_plate_curve(declared_run["feb"], A)
    check_record(declared_run["record"], A, {"analysis", "substeps_per_frame", "numerical_damping_rhoi"}, exe)
    check_result(declared_run, declared, A)


def test_a_scene_that_declares_smooth_motion_and_newmark_shows_it_in_the_curves_and_in_the_segment_record(
        smooth, smooth_run, exe):
    """Two substeps and four samples per substep: 8 pieces per frame, 73 points; rhoi -2 is FEBio's Newmark value."""
    check_model(smooth_run["feb"], B)
    check_plate_curve(smooth_run["feb"], B)
    check_record(smooth_run["record"], B, {"analysis", "substeps_per_frame", "numerical_damping_rhoi"}, exe)
    check_result(smooth_run, smooth, B)


def test_the_build_names_its_own_revision_so_a_store_with_a_newer_one_does_not_change_the_settings(two, exe):
    """The same store holds the base revision (one substep) and a later hand-edited one (four substeps, rhoi .5): each
    build is run against that store and gets the settings of the revision it names."""
    assert two["rev0"] != two["rev1"]
    assert two["r0"]["manifest"]["scene"]["revision"] == two["rev0"] and two["r1"]["manifest"]["scene"]["revision"] == two["rev1"]
    check_model(two["r0"]["feb"], DEFAULT)
    check_record(two["r0"]["record"], DEFAULT, {"analysis", "substeps_per_frame"}, exe)
    check_model(two["r1"]["feb"], R1)
    check_record(two["r1"]["record"], R1, {"analysis", "substeps_per_frame", "numerical_damping_rhoi"}, exe)


def test_a_candidate_run_with_the_wrong_frame_rate_for_the_build_is_refused_before_a_run_exists(
        declared, tmp, tmp_path):
    other = t.make_motion(tmp / "v1_a", name="motion_30.json")  # 30 frames per second against a scene declared at 24
    err = refuse(declared, tmp_path, motion=other, code="invalid")
    assert err["at"].endswith("#/fps"), err


# --- 3. the store: what is refused, and before what ---------------------------------------------------------------------------


def refuse(case: dict, tmp_path: Path, *, store="case", build=None, motion=None, runs=None, more=(), code: str,
           exit_code: int = 1, watch=None) -> dict:
    """Run the command in a way it must refuse and show the refusal: the error object with `code`, no stdout, no
    run folder (the runs folder was not created or is empty), the solver never started, and `watch` (a store) as it was."""
    marker = tmp_path / "ran"
    env = t.standin(tmp_path / "standin", {"ran_marker": str(marker)})
    store = case["store"] if store == "case" else store
    runs = runs or tmp_path / "runs"
    before = c.snapshot(watch) if watch is not None and Path(watch).is_dir() else None
    args = ["run", build or case["build"], motion or case["motion"], "--candidate-build"]
    if store is not None:
        args += ["--store", store]
    proc = c.cli(*args, "--runs-dir", runs, "--name", "r", "--threads", "1", *more, extra_env=env)
    err = c.error(proc, exit_code)
    assert err["code"] == code, err
    if watch is None or Path(runs) != Path(watch):
        assert not runs.exists() or not any(runs.iterdir()), f"the refused run left {sorted(runs.rglob('*'))}"
    assert not marker.exists(), "the solver was started although the command had to be refused"
    if before is not None:
        assert c.snapshot(watch) == before, "the refusal changed the store"
    return err


def test_the_refusal_harness_lets_a_good_command_through_and_the_solver_starts(base, tmp_path):
    marker = tmp_path / "ran"
    env = t.standin(tmp_path / "standin", {"ran_marker": str(marker)})
    proc = t.candidate_run(base["build"], base["motion"], tmp_path / "runs", env, store=base["store"], name="control")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert marker.read_text(encoding="utf-8") == "ran" and len(list((tmp_path / "runs").iterdir())) == 1


def test_a_missing_store_option_is_a_usage_error_and_nothing_is_created(base, tmp_path):
    err = refuse(base, tmp_path, store=None, code="usage", exit_code=2)
    assert err["at"] in (None, "--store"), err


def test_a_store_with_another_identity_is_refused_as_a_store_mismatch(base, tmp_path):
    other = shutil.copytree(base["store"], tmp_path / "other_store")
    (other / "store.json").write_bytes(c.canonical({"format": "asrp-store/1",
                                                    "store_id": "22222222-2222-4222-8222-222222222222"}))
    assert base["store_id"] != "22222222-2222-4222-8222-222222222222"
    refuse(base, tmp_path, store=other, code="store_mismatch", watch=other)


def test_the_callers_own_expected_identity_is_checked_too(base, tmp_path):
    refuse(base, tmp_path, more=("--expect-store-id", "11111111-1111-4111-8111-111111111111"),
           code="store_mismatch", watch=base["store"])


def test_a_store_that_does_not_have_the_revision_the_build_names_is_missing(base, tmp_path):
    other = shutil.copytree(base["store"], tmp_path / "other_store")
    shutil.rmtree(other / "scenes" / base["rev"])
    refuse(base, tmp_path, store=other, code="missing", watch=other)


def test_a_store_that_is_not_there_is_missing(base, tmp_path):
    refuse(base, tmp_path, store=tmp_path / "no_such_store", code="missing")


def test_a_store_whose_revision_was_altered_is_refused_by_its_digest(base, tmp_path):
    other = shutil.copytree(base["store"], tmp_path / "other_store")
    path = other / "scenes" / base["rev"] / "scene.json"
    manifest = json.loads(path.read_bytes())
    manifest["session_defaults"]["substeps_per_frame"]["value"] = 3  # canonical JSON, not the bytes of its revision
    path.write_bytes(c.canonical(manifest))
    refuse(base, tmp_path, store=other, code="digest_mismatch", watch=other)


@pytest.mark.parametrize("inside", ["runs", ""])
def test_a_runs_folder_inside_the_store_is_refused_and_the_store_is_untouched(base, tmp_path, inside):
    store = shutil.copytree(base["store"], tmp_path / "store")
    target = store / inside if inside else store
    err = refuse(base, tmp_path, store=store, runs=target, code="invalid", watch=store)
    assert err["at"] == "--runs-dir", err
    assert not (store / "runs").exists()


def test_a_scene_that_does_not_declare_its_substeps_is_refused_and_nothing_is_defaulted(base, tmp_path):
    """2.4 (slice 3): the substeps have no default; with neither a `--settings` file nor `session_defaults` giving
    them, the candidate run is refused `invalid` at `--settings` before any run folder, never run with a made-up
    value. The build does not read session settings, so it is made."""
    store = shutil.copytree(base["store"], tmp_path / "store")
    rev = b.hand_edit(store, base["rev"], lambda m: m["session_defaults"].pop("substeps_per_frame"))
    out = tmp_path / "build"
    assert c.ok(c.cli("build", rev, "--store", store, "--profile", "legacy-v1", "--out", out))["revision"] == rev
    err = refuse(dict(base, build=out, rev=rev), tmp_path, store=store, code="invalid", watch=store)
    assert err["at"] == "--settings", err


def test_the_store_is_read_only_for_a_good_run(two):
    """Asserted in the `two` fixture: its snapshot of the store (every file but .stage) before the two runs equals the
    one after. Here the same fact is checked against the files a run could have left."""
    assert not (two["store"] / "runs").exists() and not list(two["store"].glob("**/model.feb"))


# --- 4. the published result no longer needs the store -----------------------------------------------------------------------


def test_a_published_candidate_result_inspects_and_exports_the_same_after_the_store_and_the_build_are_gone(
        base, env, tmp_path):
    store = shutil.copytree(base["store"], tmp_path / "store")
    build = shutil.copytree(base["build"], tmp_path / "build")
    proc = t.candidate_run(build, base["motion"], tmp_path / "runs", env, store=store, name="gone")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    folder = t.run_folder(proc)
    first = c.cli("results", "inspect", folder)
    manifest = c.ok(first)
    (tissue,) = [s for s in manifest["streams"] if s["layer"] == "physics" and s["available"] and s["surface_id"]
                 and any(x["surface_id"] == s["surface_id"] for x in manifest["surfaces"]) and s["producer"] == "tet_embedding"]
    export = ["results", "export-playback", folder, "--object", tissue["object_id"], "--surface", tissue["surface_id"],
              "--layer", "physics", "--out"]
    printed = c.ok(c.cli(*export, tmp_path / "out1"))
    shutil.rmtree(store)
    shutil.rmtree(build)
    second = c.cli("results", "inspect", folder)
    assert second.returncode == 0, second.stderr
    assert second.stdout == first.stdout, "inspecting the result changed once the store and the build were gone"
    assert c.ok(c.cli(*export, tmp_path / "out2")) == printed
    assert tree(tmp_path / "out1") == tree(tmp_path / "out2") and set(tree(tmp_path / "out1")) == {"playback.json", "playback.pc2"}


def test_the_recorded_settings_cannot_be_changed_in_a_published_result_without_the_inspect_noticing(
        base_run, tmp_path):
    copy_of = shutil.copytree(base_run["folder"], tmp_path / "run")
    assert c.ok(c.cli_in_process("results", "inspect", copy_of))["status"]["execution"] == "complete"  # the control
    record = json.loads((copy_of / "candidate-run.json").read_bytes())
    record["solver_settings"]["values"]["substeps_per_frame"] = 5
    (copy_of / "candidate-run.json").write_bytes(c.canonical(record))
    err = c.error(c.cli_in_process("results", "inspect", copy_of))
    assert err["code"] == "digest_mismatch", err


# --- 5. an old-format build ------------------------------------------------------------------------------------------------


def old_format_build(case: dict, dest: Path) -> Path:
    """A build folder as the code before slice 1 wrote it: format asrp-build/1, the session settings in
    `solver_defaults`, no `physical`; the digest matches, so the format is the only fault."""
    shutil.copytree(case["build"], dest)
    record = json.loads((dest / "build.json").read_bytes())
    record.pop("physical")
    record.pop("build_id")
    record["format"] = "asrp-build/1"
    values = dict(fps=30, substeps_per_frame=1, damping=0.0, gravity_mm_per_s2=[0.0, 0.0, -9810.0],
                  numerical_damping_rhoi=0.0, motion_between_frames="linear", analysis="dynamic")
    record["solver_defaults"] = dict(values=values, sources={}, defaults={}, max_retries=8, opt_iter=10,
                                     dtmin_fraction=1 / 256, smooth_samples_per_substep=4)
    record["build_id"] = hashlib.sha256(c.canonical(record)).hexdigest()
    (dest / "build.json").write_bytes(c.canonical(record))
    return dest


def test_an_old_format_build_folder_is_refused_as_unsupported_before_a_run_exists(base, tmp_path):
    old = old_format_build(base, tmp_path / "old_build")
    err = refuse(base, tmp_path, build=old, code="unsupported_format")
    assert err["at"] == "build.json#/format", err


# --- 6. the identity of a build -----------------------------------------------------------------------------------------------


@pytest.mark.parametrize("which", ["base", "declared", "smooth"])
def test_a_reader_recomputes_the_build_id_from_the_record_alone(request, which):
    case = request.getfixturevalue(which)
    raw = (case["build"] / "build.json").read_bytes()
    record = json.loads(raw)
    assert raw == c.canonical(record)
    rest = {k: v for k, v in record.items() if k != "build_id"}
    assert hashlib.sha256(c.canonical(rest)).hexdigest() == record["build_id"] == case["built"]["build_id"]
    changed = copy.deepcopy(rest)
    changed["scene"]["revision"] = "0" * 64
    assert hashlib.sha256(c.canonical(changed)).hexdigest() != record["build_id"]
    changed = copy.deepcopy(rest)  # the physical part is sealed too: any one of its three values changes the identity
    flat = changed["physical"]["values"] if isinstance(changed["physical"].get("values"), dict) else changed["physical"]
    flat["damping"] = {"value": 123.0} if isinstance(flat["damping"], dict) else 123.0
    assert hashlib.sha256(c.canonical(changed)).hexdigest() != record["build_id"]


def test_another_revision_that_differs_in_its_session_defaults_is_a_build_that_differs_only_by_the_revision(
        base, two):
    """The record seals the scene revision, so another revision (here: hand-edited session defaults) is another build;
    the record holds nothing of the session defaults, so once the revision is taken out of it the two builds are the
    same record, member for member. (Slice 3, change (7): to change the substeps a user gives `--settings`, which needs
    no new revision at all; see the next test.)"""
    assert two["built1"]["build_id"] != two["built0"]["build_id"] and two["built1"]["revision"] == two["rev1"]

    def without_revision(case_build, revision):
        record = json.loads((case_build / "build.json").read_bytes())
        record.pop("build_id")
        return json.loads(c.canonical(record).decode("utf-8").replace(revision, "REVISION"))

    first, second = without_revision(base["build"], two["rev0"]), without_revision(two["build1"], two["rev1"])
    assert first == second, "the build records differ in more than the scene revision they name"
    members = {k: v for k, v in tree(base["build"]).items() if k != "build.json"}
    assert members == {k: v for k, v in tree(two["build1"]).items() if k != "build.json"}


def settings_path(folder: Path, name: str = "run_settings.json", **keys) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / name
    path.write_bytes(c.canonical({"format": "asrp-session-settings/1", **keys}))
    return path


SETTINGS_SPEC = dict(DEFAULT, substeps=3, rhoi=-2.0, interpolation="smooth")


def test_a_settings_file_changes_substeps_rhoi_and_interpolation_on_the_same_build_and_is_copied(
        base, env, exe, tmp_path):
    """2.4 (slice 3): the file comes first; three substeps (29 x 3 time steps of 1/90 s), rhoi -2 and smooth motion
    reach the solver on the SAME build, the record says each came from `settings.json`, and the file is copied there
    byte for byte. The base scene declares one substep and nothing else, so every value differs from what it gives."""
    path = settings_path(tmp_path, substeps_per_frame=3, numerical_damping_rhoi=-2.0, motion_between_frames="smooth")
    before = tree(base["build"])
    run = published(base, "with_settings", env, "--settings", path)
    assert tree(base["build"]) == before
    assert run["manifest"]["subject"]["build_id"] == base["built"]["build_id"]
    check_model(run["feb"], SETTINGS_SPEC)
    check_plate_curve(run["feb"], SETTINGS_SPEC)
    check_record(run["record"], SETTINGS_SPEC, {"analysis"}, exe,
                 from_settings=frozenset({"substeps_per_frame", "numerical_damping_rhoi"}))
    check_result(run, base, SETTINGS_SPEC)
    assert (run["folder"] / "settings.json").read_bytes() == path.read_bytes()


def test_a_settings_file_with_only_rhoi_keeps_the_scenes_substeps(base, env, exe, tmp_path):
    spec = dict(DEFAULT, rhoi=0.5)
    run = published(base, "rhoi_only", env, "--settings", settings_path(tmp_path, numerical_damping_rhoi=0.5))
    check_model(run["feb"], spec)
    check_record(run["record"], spec, {"analysis", "substeps_per_frame"}, exe,
                 from_settings=frozenset({"numerical_damping_rhoi"}))


@pytest.mark.parametrize("label, raw, code, pointer", [
    ("missing_file", None, "missing", None),
    ("other_format", c.canonical({"format": "asrp-session-settings/9", "substeps_per_frame": 2}), "unsupported_format",
     "#/format"),
    ("unknown_key", c.canonical({"format": "asrp-session-settings/1", "dtmin": 0.1}), "invalid", "#/dtmin"),
    ("substeps_zero", c.canonical({"format": "asrp-session-settings/1", "substeps_per_frame": 0}), "invalid",
     "#/substeps_per_frame"),
    ("rhoi_out_of_range", c.canonical({"format": "asrp-session-settings/1", "numerical_damping_rhoi": 2.0}), "invalid",
     "#/numerical_damping_rhoi"),
    ("unknown_interpolation", c.canonical({"format": "asrp-session-settings/1", "motion_between_frames": "cubic"}),
     "invalid", "#/motion_between_frames"),
    ("duplicate_key", b'{"format":"asrp-session-settings/1","substeps_per_frame":2,"substeps_per_frame":3}', "invalid",
     ""),
])
def test_a_bad_settings_file_is_refused_by_the_candidate_run_before_a_run_exists(base, tmp_path, label, raw, code,
                                                                                 pointer):
    name = f"bad_{label}.json"
    path = tmp_path / name
    if raw is not None:
        path.write_bytes(raw)
    err = refuse(base, tmp_path, more=("--settings", path), code=code, watch=base["store"])
    if pointer is not None:
        assert err["at"] == name + pointer, err


def test_the_thread_count_of_a_run_changes_the_run_record_and_not_the_build(base, base_run, env, exe, tmp):
    before = tree(base["build"])
    more = published(base, "threads2", env, "--threads", "2")
    assert tree(base["build"]) == before, "a run changed the build folder"
    for run in (base_run, more):
        assert run["manifest"]["subject"]["build_id"] == base["built"]["build_id"]
        assert (run["folder"] / "build" / "build.json").read_bytes() == (base["build"] / "build.json").read_bytes()
    one, two_threads = base_run["record"]["solver_settings"], more["record"]["solver_settings"]
    assert one["values"] == two_threads["values"] == values_of(DEFAULT) and one["sources"] == two_threads["sources"]
    check_environment(one["environment"], exe, 1)
    check_environment(two_threads["environment"], exe, 2)
    if (os.cpu_count() or 1) > 1:
        assert one["environment"] != two_threads["environment"]
