"""T-47 slices 1 and 3: the session solver settings (everyday level, synthetic stand-in solver).

Promises, from docs/architecture/store-and-results-interface.md 2.3, 2.4, 2.9, 3.2, build-and-attachments.md "五层设置归属",
ADR-47 section 3 and the card's dated changes (5) and (7):
- `build.json` is `asrp-build/2`; `physical` holds gravity, damping and fps with their sources, and no session or
  segment setting; a candidate run needs `--store`, resolves the settings once from the scene revision the build names
  (`--settings` file, then `scene.json#/session_defaults`, then the default; the substeps have no default) and records
  and sends the same values.
- migration and bundle import write substeps, rhoi and interpolation to `session_defaults`, never to `solver`; a scene
  edit leaves them alone; `session create` takes and copies the file.
Expected values are worked out by hand from what each scene declares (frames from tests/t46_scene.py): step size
1 / (fps x substeps), time steps (frames - 1) x substeps, minimal step 1/256 of that, the plate's curve
K x OFFSET[0] x min(1, f / RAMP). The page does not fix the names inside `sources` and `environment`: the helpers look
for the thread counts and the executable by meaning; the values they must find are fixed.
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
import t47_session as ts

K = t.K

# What each scene declares (tests/cube_scene.py: fps 30, one substep, damping 0, gravity -9810 along z).
DEFAULT = dict(fps=30, substeps=1, rhoi=0.0, damping=0.0, gravity=[0.0, 0.0, -9810.0], interpolation="linear")
A_SOLVER = dict(fps=24, substeps_per_frame=3, damping=0.375, gravity_mm_per_s2=[0.0, 0.0, -4905.0],
                numerical_damping_rhoi=0.25, motion_between_frames="smooth")
A = dict(fps=24, substeps=3, rhoi=0.25, damping=0.375, gravity=[0.0, 0.0, -4905.0], interpolation="smooth")
R1 = dict(DEFAULT, substeps=4)  # the hand-edited revision of the two-revision store
SETTINGS_SPEC = dict(DEFAULT, substeps=3, rhoi=-2.0, interpolation="smooth")

SESSION_WORDS = ("substeps", "rhoi", "numerical_damping", "max_retries", "opt_iter", "dtmin", "qn_method",
                 "motion_between_frames", "interpolation", "smooth_samples", "analysis")
PHYSICAL = {"gravity_mm_per_s2", "damping", "fps"}
MOVED = ("substeps_per_frame", "numerical_damping_rhoi", "motion_between_frames")
SOLVER_KEEPS = {"analysis", "fps", "damping", "gravity_mm_per_s2"}
HEAD = {"format": "asrp-session-settings/1"}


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


def flat(points) -> list[float]:
    """The numbers of a list of points, one after the other; pytest.approx does not take nested tuples."""
    return [float(v) for p in points for v in p]


def points(controller: ET.Element) -> list[tuple[float, float]]:
    return [tuple(float(v) for v in p.text.split(",")) for p in controller.iter("pt")]


def plate_x(feb: ET.Element) -> list[tuple[float, float]]:
    (bc,) = [x for x in feb.find("Rigid") if x.get("type") == "rigid_displacement" and x.findtext("rb") == "rb_plate"
             and x.findtext("dof").strip() == "x"]
    lc = int(bc.find("value").get("lc"))
    (controller,) = [x for x in feb.iter("load_controller") if int(x.get("id")) == lc]
    return points(controller)


def hermite(v0: float, v1: float, m0: float, m1: float, s: float) -> float:
    return ((2 * s**3 - 3 * s**2 + 1) * v0 + (s**3 - 2 * s**2 + s) * m0 + (-2 * s**3 + 3 * s**2) * v1
            + (s**3 - s**2) * m1)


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
    assert flat(points(must)) == pytest.approx(flat((f / fps, dt) for f in range(t.FRAMES)), abs=1e-12)


def check_plate_curve(feb: ET.Element, spec: dict) -> None:
    """The plate's x curve: K x OFFSET[0] x min(1, f / RAMP) = 0, .25, .5, .75, 1, 1 ... at f / fps; linear between the
    frames, or the monotone cubic Hermite curve with substeps x 4 pieces per frame (h00 = 2s^3 - 3s^2 + 1,
    h10 = s^3 - 2s^2 + s, h01 = -2s^3 + 3s^2, h11 = s^3 - s^2; tangents per frame .25 on the ramp, 0 at f = 4). Frame
    3 to 4 with v0 = .75, v1 = 1, m0 = .25, m1 = 0: s = 1/2 gives .90625, s = 1/8 gives .78466796875; frame 0 to 1 is
    straight, s = 1/2 gives .125; frame 4 to 5 stays at 1."""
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
    for f, v in ((0, 0.125), (3, 0.90625), (4, 1.0)):
        assert list(curve[f * per + per // 2]) == pytest.approx([(f + 0.5) / fps, v], abs=1e-12)
    assert hermite(0.75, 1.0, 0.25, 0.0, 1 / 8) == pytest.approx(0.78466796875, abs=1e-15)  # the hand value
    k = max(1, per // 8)
    s = k / per
    assert list(curve[3 * per + k]) == pytest.approx([(3 + s) / fps, hermite(0.75, 1.0, 0.25, 0.0, s)], abs=1e-12)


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
    """FEBio's program name and SHA-256 (of the stand-in wrapper), the requested and the actual thread count, the
    thread environment variables."""
    assert exe.name in json.dumps(environment) and sha(exe) in json.dumps(environment), environment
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
    assert manifest["timeline"]["fps"] == spec["fps"] and run["samples"]["substeps_per_frame"] == spec["substeps"]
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
    """Scene A: fps 24, three substeps, rhoi .25, damping .375, other gravity, smooth motion; a motion at 24 fps."""
    return make_case(tmp, "a", A_SOLVER, fps=24)


@pytest.fixture(scope="module")
def base_run(base, env):
    return published(base, "base", env, "--expect-store-id", base["store_id"])


@pytest.fixture(scope="module")
def declared_run(declared, env):
    return published(declared, "a", env, "--expect-store-id", declared["store_id"])


@pytest.fixture(scope="module")
def two(base, env, tmp):
    """One store, two revisions: the base one (one substep) and a hand-edited one (four substeps); the second one is
    built and run against the SAME store, which a run must leave as it was."""
    store = shutil.copytree(base["store"], tmp / "store_two")
    rev1 = b.hand_edit(store, base["rev"], lambda m: m["session_defaults"]["substeps_per_frame"].update(value=4))
    out = tmp / "build_r1"
    built = t.build(rev1, store, out)
    before = c.snapshot(store)
    run = published(dict(base, build=out, rev=rev1, built=built), "two_r1", env, store=store)
    assert c.snapshot(store) == before, "a run changed the store, which must be read only"
    return dict(store=store, rev1=rev1, built1=built, build1=out, run=run)


# --- the build record keeps only what enters the physics -------------------------------------------------------------


@pytest.mark.parametrize("which, spec", [("declared", A)])
def test_the_build_is_format_2_with_gravity_damping_and_fps_and_no_session_or_segment_setting(request, which, spec):
    """Scene A declares other values than the defaults, so a build that kept a session setting (under any name that holds
    one of the words) would show it."""
    case = request.getfixturevalue(which)
    record = case["record"]
    assert record["format"] == "asrp-build/2" and "solver_defaults" not in record
    assert physical_values(record) == {"gravity_mm_per_s2": spec["gravity"], "damping": spec["damping"],
                                       "fps": spec["fps"]}
    text = json.dumps(record["physical"])
    for field in PHYSICAL:
        assert f"/solver/{field}" in text or f"solver.{field}" in text, f"`physical` does not say where {field} came from"
    assert set(record["physical"]) - {"values", "sources"} in (set(), PHYSICAL)
    assert [w for w in SESSION_WORDS if w in build_text(case["build"]).lower()] == []


# --- the run takes the settings from the scene revision in the store -------------------------------------------------


def test_a_scene_that_declares_other_values_shows_them_in_the_solver_input_and_in_the_record(
        declared, declared_run, exe):
    """fps 24, three substeps: 27 time steps of 1/72 s, minimal step 1/18432 s, rhoi .25, damping .375 s^-1, gravity
    -4905 along z (written as +4905), smooth motion with 12 pieces per frame; frame f of the plate at f / 24 s."""
    check_model(declared_run["feb"], A)
    check_plate_curve(declared_run["feb"], A)
    check_record(declared_run["record"], A, {"analysis", "substeps_per_frame", "numerical_damping_rhoi"}, exe)
    check_result(declared_run, declared, A)


def test_a_settings_file_changes_the_settings_on_the_same_build_and_is_copied(base, base_run, env, exe, tmp_path):
    """2.4 (slice 3): three substeps, rhoi -2 and smooth motion reach the solver on the SAME build (a build folder
    untouched, two threads in the run record only), each recorded as from `settings.json`; the file is copied there byte
    for byte. The base scene declares one substep and nothing else, so every value differs from what it gives."""
    path = ts.settings_file(tmp_path, "run_settings.json", raw=c.canonical(
        {**HEAD, "substeps_per_frame": 3, "numerical_damping_rhoi": -2.0, "motion_between_frames": "smooth"}))
    before = tree(base["build"])
    run = published(base, "with_settings", env, "--settings", path, "--threads", "2")
    assert tree(base["build"]) == before, "a run changed the build folder"
    for r in (base_run, run):
        assert r["manifest"]["subject"]["build_id"] == base["built"]["build_id"]
        assert (r["folder"] / "build" / "build.json").read_bytes() == (base["build"] / "build.json").read_bytes()
    check_model(run["feb"], SETTINGS_SPEC)
    check_plate_curve(run["feb"], SETTINGS_SPEC)
    check_record(run["record"], SETTINGS_SPEC, {"analysis"}, exe, threads=2,
                 from_settings=frozenset({"substeps_per_frame", "numerical_damping_rhoi"}))
    check_result(run, base, SETTINGS_SPEC)
    assert (run["folder"] / "settings.json").read_bytes() == path.read_bytes()
    if (os.cpu_count() or 1) > 1:
        assert base_run["record"]["solver_settings"]["environment"] != run["record"]["solver_settings"]["environment"]


def test_a_settings_file_with_only_rhoi_keeps_the_scenes_substeps(base, env, exe, tmp_path):
    """G-44 (restored from 9f097e6^; adapted only to the settings-file helper the fixtures have now): the candidate path's
    guard of G-17. A file that gives only `numerical_damping_rhoi` overrides it and inherits the scene's substeps, each
    recorded with its own source."""
    spec = dict(DEFAULT, rhoi=0.5)
    run = published(base, "rhoi_only", env, "--settings",
                    canonical_settings(tmp_path, "rhoi_only.json", numerical_damping_rhoi=0.5))
    check_model(run["feb"], spec)
    check_record(run["record"], spec, {"analysis", "substeps_per_frame"}, exe,
                 from_settings=frozenset({"numerical_damping_rhoi"}))


def test_the_build_names_its_own_revision_and_another_revision_is_the_same_build_but_for_it(base, two, exe):
    """The store holds the base revision and a later hand-edited one: the build of the later one gets the later
    settings; the record seals the revision, so the two builds differ in nothing else, member for member."""
    assert two["built1"]["build_id"] != base["built"]["build_id"] and two["built1"]["revision"] == two["rev1"]
    assert two["run"]["manifest"]["scene"]["revision"] == two["rev1"]
    check_model(two["run"]["feb"], R1)
    check_record(two["run"]["record"], R1, {"analysis", "substeps_per_frame"}, exe)

    def without_revision(build, revision):
        record = json.loads((build / "build.json").read_bytes())
        record.pop("build_id")
        return json.loads(c.canonical(record).decode("utf-8").replace(revision, "REVISION"))

    assert without_revision(base["build"], base["rev"]) == without_revision(two["build1"], two["rev1"])
    members = lambda folder: {k: v for k, v in tree(folder).items() if k != "build.json"}  # noqa: E731
    assert members(base["build"]) == members(two["build1"])


# --- the store, the file and the build: what is refused, and before what -------------------------------------------------


def refuse(case: dict, tmp_path: Path, *, store="case", build=None, motion=None, runs=None, more=(), code: str,
           exit_code: int = 1, watch=None) -> dict:
    """Run the command in a way it must refuse and show the refusal: the error object with `code`, no stdout, no
    run folder, the solver never started, and `watch` (a store) as it was."""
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


def copy_store(base: dict, tmp_path: Path) -> Path:
    return shutil.copytree(base["store"], tmp_path / "other_store")


def refused_case(kind: str, base: dict, declared: dict, tmp_path: Path):
    """(kwargs for `refuse`, the pointer the error must end with or a tuple of the allowed ones or None)."""
    if kind == "no_store_option":
        return dict(store=None, code="usage", exit_code=2), (None, "--store")
    if kind == "other_identity":
        other = copy_store(base, tmp_path)
        (other / "store.json").write_bytes(c.canonical({"format": "asrp-store/1",
                                                        "store_id": "22222222-2222-4222-8222-222222222222"}))
        return dict(store=other, code="store_mismatch", watch=other), None
    if kind == "missing_revision":
        other = copy_store(base, tmp_path)
        shutil.rmtree(other / "scenes" / base["rev"])
        return dict(store=other, code="missing", watch=other), None
    if kind == "altered_revision":
        other = copy_store(base, tmp_path)
        path = other / "scenes" / base["rev"] / "scene.json"
        manifest = json.loads(path.read_bytes())
        manifest["session_defaults"]["substeps_per_frame"]["value"] = 3  # canonical JSON, not its revision's bytes
        path.write_bytes(c.canonical(manifest))
        return dict(store=other, code="digest_mismatch", watch=other), None
    if kind == "runs_inside_store":
        store = copy_store(base, tmp_path)
        return dict(store=store, runs=store / "runs", code="invalid", watch=store), "--runs-dir"
    if kind == "substeps_nowhere":  # 2.4: the substeps have no default; the build does not read them, so it is made
        store = copy_store(base, tmp_path)
        rev = b.hand_edit(store, base["rev"], lambda m: m["session_defaults"].pop("substeps_per_frame"))
        out = tmp_path / "build"
        assert c.ok(c.cli("build", rev, "--store", store, "--profile", "legacy-v1", "--out", out))["revision"] == rev
        return dict(case=dict(base, build=out, rev=rev), store=store, code="invalid", watch=store), "--settings"
    if kind == "substeps_float":  # G-34: 2.0 would be written as <time_steps>2.0</time_steps>; refused like the file
        store = copy_store(base, tmp_path)
        rev = b.hand_edit(store, base["rev"], lambda m: m["session_defaults"]["substeps_per_frame"].update(value=2.0))
        out = tmp_path / "build"
        assert c.ok(c.cli("build", rev, "--store", store, "--profile", "legacy-v1", "--out", out))["revision"] == rev
        return (dict(case=dict(base, build=out, rev=rev), store=store, code="invalid", watch=store),
                "scene.json#/session_defaults/substeps_per_frame")
    if kind == "substeps_float_with_a_valid_file":  # G-42: the declaration is refused although the file wins
        store = copy_store(base, tmp_path)
        rev = b.hand_edit(store, base["rev"], lambda m: m["session_defaults"]["substeps_per_frame"].update(value=2.0))
        out = tmp_path / "build"
        assert c.ok(c.cli("build", rev, "--store", store, "--profile", "legacy-v1", "--out", out))["revision"] == rev
        path = canonical_settings(tmp_path, "three.json", substeps_per_frame=3)
        return (dict(case=dict(base, build=out, rev=rev), store=store, more=("--settings", path), code="invalid",
                     watch=store), "scene.json#/session_defaults/substeps_per_frame")
    if kind == "old_format_build":
        return dict(build=old_format_build(base, tmp_path / "old_build"), code="unsupported_format"), "build.json#/format"
    if kind == "wrong_frame_rate":  # a 30 fps motion against a scene declared at 24
        other = t.make_motion(declared["tmp"] / "v1_a", name="motion_30.json")
        return dict(case=declared, motion=other, code="invalid"), "#/fps"
    assert kind == "bad_settings_file"
    path = tmp_path / "bad.json"
    path.write_bytes(c.canonical({**HEAD, "dtmin": 0.1}))
    return dict(more=("--settings", path), code="invalid", watch=base["store"]), "bad.json#/dtmin"


@pytest.mark.parametrize("kind", ["no_store_option", "other_identity", "missing_revision",
                                  "altered_revision", "runs_inside_store", "substeps_nowhere", "substeps_float",
                                  "substeps_float_with_a_valid_file", "old_format_build", "wrong_frame_rate", "bad_settings_file"])
def test_a_candidate_run_that_the_store_the_file_or_the_build_forbids_is_refused_before_a_run_exists(
        base, declared, tmp_path, kind):
    kwargs, at = refused_case(kind, base, declared, tmp_path)
    err = refuse(kwargs.pop("case", base), tmp_path, **kwargs)
    if isinstance(at, tuple):
        assert err["at"] in at, err
    elif at is not None:
        assert err["at"].endswith(at), err
    if kind == "runs_inside_store":
        assert not (kwargs["store"] / "runs").exists()


def test_a_published_candidate_result_needs_neither_the_store_nor_the_build_and_the_solver_starts_in_a_good_run(
        base, tmp_path):
    """Also the control of `refuse`: the same command, given good input, writes the marker the refusals must not."""
    marker = tmp_path / "ran"
    marked = t.standin(tmp_path / "standin", {"ran_marker": str(marker)})
    store = shutil.copytree(base["store"], tmp_path / "store")
    build = shutil.copytree(base["build"], tmp_path / "build")
    proc = t.candidate_run(build, base["motion"], tmp_path / "runs", marked, store=store, name="gone")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert marker.read_text(encoding="utf-8") == "ran"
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


# --- session defaults: where migration and import put them, and what `session create` does with them ---------------


@pytest.fixture(scope="module")
def world(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("t47s3_settings")
    v1 = ts.make_v1(tmp / "v1", holds="hanging")  # declares substeps 2 and rhoi .25 (tests/t47_session.py)
    store = tmp / "store"
    revision = ts.migrate(v1["folder"], store)
    return dict(tmp=tmp, v1=v1, store=store, revision=revision, profile=ts.write_profile(tmp),
                env=ts.standin(tmp / "standin"), counter=[0])


def fresh(w) -> Path:
    w["counter"][0] += 1
    return w["tmp"] / "s" / f"{w['counter'][0]:03d}"  # short: 2.9 refuses an --out longer than 100 characters


def manifest(store: Path, revision: str) -> dict:
    return json.loads((Path(store) / "scenes" / revision / "scene.json").read_bytes())


def canonical_settings(folder: Path, name: str = "my_settings.json", **keys) -> Path:
    return ts.settings_file(folder, name, raw=c.canonical({**HEAD, **keys}))


def locked(session: Path) -> dict:
    return json.loads((Path(session) / "session.json").read_bytes())["solver_settings"]


def scene_source(key: str) -> dict:
    return {"from": "scene", "pointer": f"scene.json#/session_defaults/{key}"}


def settings_source(key: str) -> dict:
    return {"from": "settings", "pointer": f"settings.json#/{key}"}


def test_migration_writes_the_declared_session_settings_into_session_defaults_and_none_into_solver(tmp_path):
    declared = {"substeps_per_frame": 3, "numerical_damping_rhoi": -2.0, "motion_between_frames": "smooth"}
    v1 = ts.make_v1(tmp_path / "v1", solver=declared)
    store = tmp_path / "store"
    m = manifest(store, ts.migrate(v1["folder"], store))
    assert set(m["solver"]) <= SOLVER_KEEPS and not set(MOVED) & set(m["solver"]), sorted(m["solver"])
    defaults = m["session_defaults"]
    assert {k: v["value"] for k, v in defaults.items()} == declared
    fps = m["solver"]["fps"]
    for key in declared:
        assert set(defaults[key]) == set(fps), (key, defaults[key])  # "和其他参数同一形状"
        assert defaults[key]["source"] == [{**fps["source"][0], "pointer": f"/solver/{key}/value"}], defaults[key]


def test_bundle_import_writes_the_ziva_solvers_substeps_into_session_defaults(tmp_path):
    bundle = b.Bundle(tmp_path / "bundle", plug="Go")
    bundle.geo("zGeoSkin", "cloth", "zCloth1", mat="zMat", z=0)
    bundle.geo("zGeoBone", "bone", "zBone1", z=1)
    bundle.attach("zAttach1", "zGeoSkin", "zGeoBone", dict(b.MAP))
    bundle.node("zSolver1", "zSolver", {"framesPerSecond": 30, "substeps": 3, "massDamping": 0.0})
    bundle.write()
    store = tmp_path / "store"
    m = manifest(store, b.bundle_import(bundle, store)["revision"])
    assert "substeps_per_frame" not in m["solver"] and m["solver"]["fps"]["value"] == 30
    (entry,) = m["session_defaults"].values()
    assert list(m["session_defaults"]) == ["substeps_per_frame"] and entry["value"] == 3
    assert entry["source"] == [{"path": "ziva_attributes.json", "pointer": "/zSolver1/attributes/substeps"}], entry


def test_scene_edit_cannot_change_session_defaults_and_an_allowed_edit_carries_them_over(world, tmp_path):
    w = world
    store = shutil.copytree(w["store"], tmp_path / "store")
    before = sorted(p.name for p in (store / "scenes").iterdir())

    def edit(ops):
        path = tmp_path / f"patch_{len(list(tmp_path.glob('patch_*')))}.json"
        path.write_bytes(json.dumps({"format": "asrp-scene-patch/1", "ops": ops}).encode())
        return c.cli("scene", "edit", w["revision"], "--store", store, "--patch", path)

    err = c.error(edit([{"op": "set_session_default", "field": "substeps_per_frame", "value": 4}]))
    assert err["code"] == "invalid", err
    assert sorted(p.name for p in (store / "scenes").iterdir()) == before
    child = c.ok(edit([{"op": "set_mass_damping", "value": 0.5}]))["revision"]  # the control
    assert manifest(store, child)["session_defaults"] == manifest(store, w["revision"])["session_defaults"]


RESOLVE = {
    # label: (bytes of the --settings file or None, substeps and its source, rhoi and its source)
    "no_file": (None, (2, "scene"), (0.25, "scene")),
    "substeps_by_hand": (b'{\n  "format": "asrp-session-settings/1",\n  "substeps_per_frame": 4\n}\n',  # any key order
                         (4, "settings"), (0.25, "scene")),
    "rhoi_zero": (c.canonical({**HEAD, "numerical_damping_rhoi": 0.0}), (2, "scene"), (0.0, "settings")),
}


@pytest.mark.parametrize("label", sorted(RESOLVE))
def test_session_create_takes_each_setting_from_the_file_then_the_scene_and_copies_the_file(world, tmp_path, label):
    w = world
    raw, (substeps, s_from), (rhoi, r_from) = RESOLVE[label]
    out = fresh(w)
    more = ()
    if raw is not None:
        path = ts.settings_file(tmp_path, raw=raw)
        more = ("--settings", path)
    c.ok(ts.create(w["revision"], w["store"], out, w["env"], profile=w["profile"], more=more))
    settings = locked(out)
    assert settings["values"] == {**ts.LOCKED, "substeps_per_frame": substeps, "numerical_damping_rhoi": rhoi}
    for key, origin in (("substeps_per_frame", s_from), ("numerical_damping_rhoi", r_from)):
        want = settings_source(key) if origin == "settings" else scene_source(key)
        assert settings["sources"][key] == want, (key, settings["sources"][key])
    for key in ("max_retries", "opt_iter", "dtmin_fraction", "qn_method"):
        assert settings["sources"][key] == {"from": "default"}, key
    assert settings["sources"]["analysis"]["from"] == "scene"
    if raw is None:
        assert not (out / "settings.json").exists()
    else:
        assert (out / "settings.json").read_bytes() == raw  # the copy the pointers name, as written


def test_substeps_declared_nowhere_is_refused_at_settings_and_a_file_that_gives_them_is_enough(world, tmp_path):
    """Neither substeps nor rhoi in the scene: a file with only rhoi still lacks the substeps; a file with the substeps
    is enough, and the rhoi nobody gives is the default and says so."""
    w = world
    store = shutil.copytree(w["store"], tmp_path / "store")

    def strip(m):
        m["session_defaults"].pop("substeps_per_frame")
        m["session_defaults"].pop("numerical_damping_rhoi")

    revision = b.hand_edit(store, w["revision"], strip)
    before = c.snapshot(store)
    out = tmp_path / "s1"
    for more in ((), ("--settings", canonical_settings(tmp_path, "rhoi.json", numerical_damping_rhoi=0.5))):
        err = c.error(ts.create(revision, store, out, w["env"], profile=w["profile"], more=more))
        assert err["code"] == "invalid" and err["at"] == "--settings", err
        assert not out.exists() and c.snapshot(store) == before
    path = canonical_settings(tmp_path, substeps_per_frame=5)
    c.ok(ts.create(revision, store, out, w["env"], profile=w["profile"], more=("--settings", path)))
    settings = locked(out)
    assert settings["values"]["substeps_per_frame"] == 5 and settings["values"]["numerical_damping_rhoi"] == 0.0
    assert settings["sources"]["substeps_per_frame"] == settings_source("substeps_per_frame")
    assert settings["sources"]["numerical_damping_rhoi"] == {"from": "default"}


def test_a_scene_default_of_2_0_is_refused_by_session_create_even_when_the_settings_file_gives_an_integer(world, tmp_path):
    """G-42 (2.4): `scene.json#/session_defaults/substeps_per_frame: 2.0` is an invalid declaration, refused at that
    pointer whether or not `--settings` supplies its own (integer) value; the refusal leaves no session and does not
    touch the store."""
    w = world
    store = shutil.copytree(w["store"], tmp_path / "store")
    revision = b.hand_edit(store, w["revision"],
                           lambda m: m["session_defaults"]["substeps_per_frame"].update(value=2.0))
    before = c.snapshot(store)
    three = canonical_settings(tmp_path, "three.json", substeps_per_frame=3)
    for k, more in enumerate(((), ("--settings", three))):
        out = tmp_path / f"s{k}"
        err = c.error(ts.create(revision, store, out, w["env"], profile=w["profile"], more=more))
        assert (err["code"], err["at"]) == ("invalid", "scene.json#/session_defaults/substeps_per_frame"), (k, err)
        assert not out.exists() and c.snapshot(store) == before


def bad(**keys):
    return c.canonical({**HEAD, **keys})


SETTINGS_REFUSALS = {
    # label: (file bytes or None for a file that does not exist, code, pointer after the file name or None for any)
    "missing_file": (None, "missing", None),
    "other_format": (c.canonical({"format": "asrp-session-settings/2", "substeps_per_frame": 2}), "unsupported_format",
                     "#/format"),
    "unknown_key": (bad(substeps=2), "invalid", "#/substeps"),
    "substeps_zero": (bad(substeps_per_frame=0), "invalid", "#/substeps_per_frame"),
    "rhoi_above_one": (bad(numerical_damping_rhoi=1.5), "invalid", "#/numerical_damping_rhoi"),
    "rhoi_between": (bad(numerical_damping_rhoi=-0.5), "invalid", "#/numerical_damping_rhoi"),
    "interpolation_for_a_session": (bad(motion_between_frames="linear"), "invalid", "#/motion_between_frames"),
    "duplicate_key": (b'{"format":"asrp-session-settings/1","substeps_per_frame":2,"substeps_per_frame":2}', "invalid",
                      ""),
}


@pytest.mark.parametrize("label", sorted(SETTINGS_REFUSALS))
def test_a_bad_settings_file_is_refused_by_session_create_before_anything_is_written(world, tmp_path, label):
    w = world
    raw, code, pointer = SETTINGS_REFUSALS[label]
    name = f"set_{label}.json"
    path = tmp_path / name
    if raw is not None:
        path.write_bytes(raw)
    out = tmp_path / "s"
    before = c.snapshot(w["store"])
    err = c.error(ts.create(w["revision"], w["store"], out, w["env"], profile=w["profile"], more=("--settings", path)))
    assert err["code"] == code, (label, err)
    if pointer is not None:
        assert err["at"] == name + pointer, (label, err)
    assert not out.exists(), f"{label}: the refusal left the session folder"
    assert c.snapshot(w["store"]) == before


# --- a revision that still has a session setting under `solver` --------------------------------------------------------


def old_placement(store: Path, revision: str, key: str) -> str:
    """The revision with `key` under `solver` again (the shape of the fps entry), as a revision made before slice 3
    would have it; for the substeps, also without the session_defaults entry."""
    value = {"substeps_per_frame": 2, "numerical_damping_rhoi": 0.25, "motion_between_frames": "smooth"}[key]

    def change(m):
        entry = copy.deepcopy(m["solver"]["fps"])
        entry["value"] = value
        entry["source"][0]["pointer"] = f"/solver/{key}/value"
        m["solver"][key] = entry
        if key == "substeps_per_frame":
            m["session_defaults"].pop(key)

    return b.hand_edit(store, revision, change)


def repointed_build(case: dict, revision: str, dest: Path) -> Path:
    """The build record re-pointed at `revision` (build_id recomputed), to reach the candidate run's own refusal: the
    two revisions differ only in `solver`, so the members are the same files."""
    shutil.copytree(case["build"], dest)
    record = json.loads((dest / "build.json").read_bytes())
    record.pop("build_id")
    record["scene"]["revision"] = revision
    record["result_seed"]["scene"]["revision"] = revision  # build.load checks the seed against the scene too
    record["build_id"] = ts.sha(c.canonical(record))
    (dest / "build.json").write_bytes(c.canonical(record))
    return dest


def test_a_revision_with_a_session_setting_still_under_solver_is_refused_by_build_candidate_run_and_session_create(
        base, tmp_path):
    store = shutil.copytree(base["store"], tmp_path / "store")
    marker = tmp_path / "ran"
    env = t.standin(tmp_path, {"ran_marker": str(marker)})
    revs = {key: old_placement(store, base["rev"], key) for key in MOVED}
    for key, bad_rev in revs.items():  # every moved key is named by the build's refusal
        err = c.error(c.cli("build", bad_rev, "--store", store, "--profile", "legacy-v1", "--out", tmp_path / "build"))
        assert (err["code"], err["at"]) == ("invalid", f"scene.json#/solver/{key}"), err
        assert not (tmp_path / "build").exists()
    bad_rev = revs[MOVED[0]]
    at = f"scene.json#/solver/{MOVED[0]}"
    before = c.snapshot(store)

    err = c.error(c.cli("session", "create", bad_rev, "--store", store, "--profile", "legacy-v1", "--out",
                        tmp_path / "session", "--threads", "1", extra_env=env))
    assert (err["code"], err["at"]) == ("invalid", at), err
    assert not (tmp_path / "session").exists()

    build = repointed_build(base, bad_rev, tmp_path / "build_repointed")
    err = c.error(t.candidate_run(build, base["motion"], tmp_path / "runs", env, store=store, name="old"))
    assert (err["code"], err["at"]) == ("invalid", at), err
    assert not (tmp_path / "runs").exists() or not any((tmp_path / "runs").iterdir())
    assert not marker.exists() and c.snapshot(store) == before
