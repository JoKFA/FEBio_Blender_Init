"""T-46 against the real lips, the sealed T-43 baselines, the real FEBio 4.13 and a headless Blender (HEAVY).

Without the sealed baselines, FEBio or Blender a test prints `NOT VERIFIED: <what is missing>` and skips; the delivery machine
may not skip these. Nothing here copies lab data into the repo: everything is read from where it lives.

What is judged, and against what (no number comes from the new code):
- M-1 (lips-ours, lips-ziva-soft) and M-1b (lips-material-only): frozen v2 scene and root segment -> `session create` ->
  `session advance` at one thread -> `results inspect` -> both layers of
  the lips from the manifest -> max |difference| to the sealed `physics/display.npy` and `final/display.npy`, at most 1e-9 mm,
  the worst layer/frame/row/component printed; the PC2 of each exported layer bit-equal to THIS run's float64 layer cast to float32
  (tools/baseline.py `judge_cache`). The candidate tests retain the legacy input-byte and model judges.
- M-1b is the card's route: the ziva-soft revision with E edited to the sealed material-only scene's own E.
- Acceptance 4: for ours and ziva-soft, at 1 thread and at the default thread count: the ordinary `asrp run` of the sealed v1 scene
  (the fixed skull) against the candidate (prescribed zero) and the candidate against a repeat of itself, both layers, 1e-9 mm.
- Acceptance 5: the official FEBio TestSuite problem dy01 against the implementer's tet4 rewrite (tests/t46_official.py).
- The judges are shown to fail: a 2e-9 nudge, a row swap, a flipped PC2 bit, a changed spring, a perturbed official file, a
  Blender comparison against swapped rows.
"""

import json
import os
import shutil
import subprocess
import time
from pathlib import Path

import baseline as sealed_tool
import c02_support as c
import local_paths
import numpy as np
import pytest
import t46_official as official
import t46_scene as t
from test_t47_baseline_root import frozen_case

from asrp_core import doctor

TOL = 1e-9
SEALED_CASES = ("lips-ours", "lips-ziva-soft", "lips-material-only")
BLENDER_SCRIPT = c.REPO / "tests" / "t46_blender_playback.py"


def not_verified(what: str):
    print(f"NOT VERIFIED: {what}")
    pytest.skip(f"NOT VERIFIED: {what}; " + local_paths.HOW_TO_SET)


def baseline_root(case: str) -> Path:
    root = local_paths.baselines()
    if root is None or not (root / case / "baseline.json").is_file():
        not_verified(f"the sealed baseline {case}")
    return root / case


def need_febio() -> Path:
    try:
        return doctor.febio_exe()
    except FileNotFoundError:
        not_verified("FEBio 4.13 (febio4.exe)")


def need_blender() -> Path:
    found = doctor.locate("ASRP_BLENDER", ["blender"], doctor.BLENDER_CANDIDATES)
    if found.path is None:
        not_verified("a Blender to run headless")
    return found.path


def cli(*args, **kw):
    return c.cli(*args, timeout=3600, **kw)


def folder_of(proc) -> Path:
    return t.run_folder(proc)


# --- one candidate pipeline per sealed case ----------------------------------------------------------------------------


class Pipeline:
    def __init__(self, tmp: Path, case: str):
        self.tmp, self.case = tmp, case
        self.root = baseline_root(case)
        self.inputs = self.root / "inputs"
        self.motion = self.inputs / "trajectory.json"
        self.store, self.segment, pair = frozen_case(case, self.root)
        self.revision, self.store_id = pair["revision"], pair["store_id"]
        self.tissue = t.tissue_id(self.revision, self.store)

    def edit_E(self, value: float) -> str:
        patch = self.tmp / "edit.json"
        patch.write_text(json.dumps({"format": "asrp-scene-patch/1", "ops": [
            {"op": "set_material", "id": self.tissue, "field": "E_mpa", "value": value}]}), encoding="utf-8")
        self.revision = c.ok(cli("scene", "edit", self.revision, "--store", self.store, "--patch", patch))["revision"]
        return self.revision

    def build(self, name="build") -> dict:
        self.built = t.build(self.revision, self.store, self.tmp / name)
        self.build_dir = self.tmp / name
        return self.built

    def candidate(self, name: str, threads: int | None = 1):
        more = ["--threads", str(threads)] if threads else []
        started = time.perf_counter()
        proc = cli("run", self.build_dir, self.motion, "--candidate-build", "--store", self.store, "--runs-dir",
                   self.tmp / "runs", "--name", name, *more)
        print(f"[{self.case}] candidate {name} threads={threads}: exit {proc.returncode}, "
              f"{time.perf_counter() - started:.0f} s; last line: {proc.stdout.splitlines()[-1] if proc.stdout else proc.stderr[-200:]}")
        assert proc.returncode == 0, proc.stdout[-1500:] + proc.stderr[-1500:]
        return folder_of(proc), proc

    def session_root(self) -> Path:
        session = self.tmp / "s"
        self.built = c.ok(cli("session", "create", self.revision, "--store", self.store, "--expect-store-id",
                              self.store_id, "--profile", "legacy-v1", "--out", session, "--threads", "1"))
        self.build_dir = session / "build"
        out = c.ok(cli("session", "advance", session, "--parent", "root", "--segment", self.segment))
        return (session / out["results"]).parent

    def fixed(self, name: str, threads: int | None):
        more = ["--threads", str(threads)] if threads else []
        proc = cli("run", self.inputs / "scene.json", self.motion, "--runs-dir", self.tmp / "runs", "--name", name, *more)
        assert "run COMPLETE" in proc.stdout, proc.stdout[-1500:] + proc.stderr[-1500:]  # exit 1 is the known check (d) of ours
        return folder_of(proc), proc

    def layers(self, run: Path) -> dict[str, np.ndarray]:
        manifest = c.ok(cli("results", "inspect", run))
        out = {}
        scene = json.loads((self.store / "scenes" / self.revision / "scene.json").read_bytes())
        surface = next(obj["surface_id"] for obj in scene["objects"] if obj["id"] == self.tissue)
        for layer in ("physics", "final"):
            found = [s for s in manifest["streams"] if (s["object_id"], s["surface_id"], s["layer"]) ==
                     (self.tissue, surface, layer) and s["available"]]
            assert len(found) == 1, (layer, [s["object_id"] for s in found])
            out[layer] = sealed_tool.read_display(run / found[0]["array"]["path"])
            out[layer + ":stream"] = found[0]
        return {**out, "manifest": manifest}


def compare_sealed(root: Path, layers: dict, label: str):
    """Max |difference| per layer against the sealed arrays, the worst place printed; returns the maxima."""
    maxima = {}
    for layer in ("physics", "final"):
        sealed = sealed_tool.read_display(root / sealed_tool.display_path(layer))
        assert sealed.shape == layers[layer].shape, f"{label} {layer}: shape {layers[layer].shape} vs sealed {sealed.shape}"
        maximum, worst = sealed_tool.worst_difference(sealed, layers[layer])
        print(f"[{label}] {layer}: max |new - sealed| = {maximum:.3e} mm  worst {worst}")
        maxima[layer] = maximum
    return maxima


def inputs_judge(root: Path, run: Path, manifest: dict, label: str):
    """RULINGS weight item 1: (a) the motion bytes are the sealed ones, (b) the model is the sealed model after the one
    documented change. Any other difference is named."""
    sealed_motion = (root / "inputs" / "trajectory.json").read_bytes()
    digests = {e["sha256"] for e in manifest["evidence"]}
    assert sealed_tool.sha256(root / "inputs" / "trajectory.json") in digests, "the run's evidence does not hold the sealed motion"
    assert any((run / e["path"]).read_bytes() == sealed_motion for e in manifest["evidence"] if e["sha256"] in digests
               and e["bytes"] == len(sealed_motion))
    sealed_feb = (root / "inputs" / "model.feb").read_text(encoding="iso-8859-1")
    mine = (run / "model.feb").read_text(encoding="iso-8859-1")
    diff = t.first_difference(mine, t.normalise(sealed_feb))
    print(f"[{label}] inputs: motion bytes equal; model.feb vs normalised sealed model.feb: {diff or 'identical'}")
    assert diff is None, diff


def pc2_judge(run: Path, layers: dict, tmp: Path, tissue: str, label: str):
    for layer in ("physics", "final"):
        stream = layers[layer + ":stream"]
        out = tmp / f"pb_{label}_{layer}"
        c.ok(cli("results", "export-playback", run, "--object", tissue, "--surface", stream["surface_id"], "--layer", layer,
                 "--out", out))
        verdict = sealed_tool.judge_cache(out / "playback.pc2", layers[layer])
        print(f"[{label}] pc2 {layer}: {verdict}")
        assert verdict["passed"], verdict


@pytest.fixture(scope="module")
def febio():
    return need_febio()


@pytest.fixture(scope="module")
def built_case(tmp_path_factory):
    """Build each sealed case on first use, including when only one seam node is selected."""
    builds = {}

    def get(case):
        if case not in builds:
            p = Pipeline(tmp_path_factory.mktemp(case.replace("-", "_")), case)
            p.build()
            builds[case] = p
        return builds[case]

    return get


@pytest.fixture(scope="module")
def cases(built_case, febio):
    """Historical candidate comparison runs, at one thread."""
    out = {}
    for case in ("lips-ours", "lips-ziva-soft"):
        p = built_case(case)
        p.run_1, p.proc_1 = p.candidate("t1", 1)
        inputs_judge(p.root, p.run_1, p.layers(p.run_1)["manifest"], case)
        out[case] = p
    return out


@pytest.fixture(scope="module")
def session_case(tmp_path_factory, febio):
    roots = {}

    def get(case):
        if case not in roots:
            p = Pipeline(tmp_path_factory.mktemp(case.replace("-", "_") + "_session"), case)
            p.run_1 = p.session_root()
            roots[case] = p
        return roots[case]

    return get


@pytest.mark.parametrize("case", ["lips-ours", "lips-ziva-soft"])
def test_m1_from_the_sealed_scene_matches_the_sealed_arrays_to_1e9_mm(session_case, case):
    p = session_case(case)
    layers = p.layers(p.run_1)
    maxima = compare_sealed(p.root, layers, case)
    assert max(maxima.values()) <= TOL, maxima
    pc2_judge(p.run_1, layers, p.tmp, p.tissue, case)
    exit_code = json.loads((p.root / "baseline.json").read_text(encoding="utf-8"))["asrp_exit_code"]
    warned = [w for w in layers["manifest"]["status"]["warnings"] if w["code"] == "volume_ratio_out_of_range"]
    assert bool(warned) == (exit_code == 1), (exit_code, len(warned))  # ours was sealed with check (d) failing; ziva-soft was not
    sub = layers["manifest"]["subject"]
    assert sub["kind"] == "session_state" and sub["build_id"] == p.built["build_id"]


def edited_case(p, tmp):
    q = Pipeline(tmp, "lips-material-only")
    sealed_scene = json.loads((q.inputs / "scene.json").read_bytes())
    new_E = sealed_scene["soft_tissues"][0]["material"]["E_mpa"]["value"]  # the sealed scene's own value, exact
    old_E = json.loads((p.inputs / "scene.json").read_text(encoding="utf-8"))["soft_tissues"][0]["material"]["E_mpa"]["value"]
    assert new_E != old_E
    q.store = shutil.copytree(p.store, tmp / "store")
    q.revision, q.tissue, q.store_id = p.revision, p.tissue, p.store_id
    q.edit_E(new_E)
    assert q.revision != p.revision
    return q


def test_m1b_the_ziva_soft_scene_with_the_new_E_matches_the_sealed_material_only_arrays(session_case, tmp_path_factory):
    p = session_case("lips-ziva-soft")
    q = edited_case(p, tmp_path_factory.mktemp("material_only"))
    run = q.session_root()
    assert q.built["build_id"] != p.built["build_id"]
    layers = q.layers(run)
    maxima = compare_sealed(q.root, layers, "lips-material-only (M-1b)")
    assert max(maxima.values()) <= TOL, maxima
    pc2_judge(run, layers, q.tmp, q.tissue, "m1b")
    # the stored spring N/mm of the old build are untouched: the two models differ in the tissue E line alone
    a = (p.run_1 / "model.feb").read_text(encoding="iso-8859-1").splitlines()
    b = (run / "model.feb").read_text(encoding="iso-8859-1").splitlines()
    changed = [(x, y) for x, y in zip(a, b, strict=True) if x != y]
    assert len(a) == len(b) and len(changed) == 1 and "<E>" in changed[0][0], changed[:3]


def test_candidate_material_edit_retains_the_sealed_input_judge(built_case, tmp_path_factory, febio):
    q = edited_case(built_case("lips-ziva-soft"), tmp_path_factory.mktemp("candidate_edit"))
    q.build()
    run, _ = q.candidate("t1", 1)
    inputs_judge(q.root, run, q.layers(run)["manifest"], q.case)


@pytest.mark.parametrize("case", ["lips-ours", "lips-ziva-soft"])
def test_acceptance_4_fixed_against_prescribed_zero_against_a_repeat_at_one_and_default_threads(cases, case):
    p = cases[case]
    rows, worst_all = [], 0.0
    for label, threads in (("1 thread", 1), ("default threads", None)):
        fixed, _ = p.fixed(f"fixed_{threads}", threads)
        a, b = (p.run_1, p.candidate("rep_1", 1)[0]) if threads == 1 else (p.candidate("d_a", None)[0], p.candidate("d_b", None)[0])
        la, lb = p.layers(a), p.layers(b)
        lf = {layer: sealed_tool.read_display(fixed / sealed_tool.display_path(layer)) for layer in ("physics", "final")}
        for layer in ("physics", "final"):
            for name, x, y in (("fixed vs prescribed-zero", lf[layer], la[layer]),
                               ("prescribed-zero vs its repeat", la[layer], lb[layer])):
                assert x.shape == y.shape
                maximum, worst = sealed_tool.worst_difference(x, y)
                rows.append(f"[{case}] {label:<16} {layer:<8} {name:<30} max {maximum:.3e} mm  at {worst}")
                worst_all = max(worst_all, maximum)
    print("\n".join(rows))
    assert worst_all <= TOL, "\n".join(rows)


# --- Blender ------------------------------------------------------------------------------------------------------------


def blender_check(tmp: Path, layers: dict, controls: dict, rest: Path) -> dict:
    """Check both receipts against the run's independent layer arrays and sealed rest mesh."""
    exe = need_blender()
    spec, result = tmp / "blender_spec.json", tmp / "blender_result.json"
    spec.write_text(json.dumps({"layers": layers, "controls": controls, "rest": str(rest), "result": str(result),
                                "tolerance": 1e-4}), encoding="utf-8", newline="\n")
    env = {k: v for k, v in os.environ.items() if not k.startswith("ASRP_")}
    done = subprocess.run([str(exe), "--background", "--factory-startup", "--python-exit-code", "1", "--python",
                           str(BLENDER_SCRIPT), "--", str(spec)], capture_output=True, text=True, encoding="utf-8",
                          errors="replace", timeout=1800, env=env)
    assert done.returncode == 0 and result.is_file(), done.stdout[-3000:] + done.stderr[-3000:]
    return json.loads(result.read_text(encoding="utf-8"))


def test_blender_plays_both_exported_layers_of_the_lips_frame_by_frame_and_refuses_swapped_rows(session_case):
    p = session_case("lips-ours")
    layers = p.layers(p.run_1)
    assert max(compare_sealed(p.root, layers, "lips-ours Blender input").values()) <= TOL
    rest = p.build_dir / "surfaces" / layers["physics:stream"]["surface_id"] / "rest.json"
    assert rest.is_file()
    playback = {}
    package = p.tmp / "package"
    c.ok(cli("results", "export-state", p.run_1, "--out", package))
    pc2_judge(package, layers, p.tmp, p.tissue, "blender")
    for layer in ("physics", "final"):
        out = p.tmp / f"pb_blender_{layer}"
        array = p.tmp / f"{layer}_expected.npy"
        np.save(array, layers[layer])
        playback[layer] = {"receipt": str(out / "playback.json"), "expected": str(array)}
    swapped = layers["final"].copy()
    swapped[:, [100, 5000]] = swapped[:, [5000, 100]]
    swapped_file = p.tmp / "swapped_expected.npy"
    np.save(swapped_file, swapped)
    controls = {"swapped": {"expected": str(swapped_file)}}
    # the rest mesh is judged too: an expectation whose vertex or face differs fails with the cache itself correct
    sealed = json.loads(rest.read_text(encoding="utf-8"))
    moved = {**sealed, "vertices_mm": [list(v) for v in sealed["vertices_mm"]]}
    moved["vertices_mm"][7][0] += 0.01
    flipped = {**sealed, "faces": [list(f) for f in sealed["faces"]]}
    flipped["faces"][3] = flipped["faces"][3][::-1]
    for name, doc in (("moved_vertex", moved), ("flipped_face", flipped)):
        wrong = p.tmp / f"rest_{name}.json"
        wrong.write_text(json.dumps(doc), encoding="utf-8", newline="\n")
        controls[name] = {"rest": str(wrong)}
    verdicts = blender_check(p.tmp, playback, controls, rest)
    for layer in ("physics", "final"):
        verdict = verdicts[layer]
        print(f"[blender {layer}] {verdict}")
        assert verdict["passed"] and verdict["frames"] == layers[layer].shape[0] and verdict["moved_mm"] > 1.0, verdict
        assert verdict["faces"] > 1000 and verdict["faces_equal"] and verdict["rest_worst_mm"] < 1e-9, verdict
    bad = verdicts["swapped"]
    print(f"[blender, rows 100 and 5000 swapped in the expectation] {bad}")
    assert not bad["passed"] and bad["worst_mm"] > 1e-4
    for name in ("moved_vertex", "flipped_face"):
        verdict = verdicts[name]
        print(f"[blender, rest mesh with a {name}] {verdict}")
        assert not verdict["passed"] and verdict["worst_mm"] < 1e-4, verdict
        assert (verdict["rest_worst_mm"] > 1e-3) if name == "moved_vertex" else (not verdict["faces_equal"]), verdict


@pytest.mark.parametrize("case", ["lips-ours", "lips-ziva-soft"])
def test_the_lip_seam_rule_is_recorded_as_required_for_ours_and_not_applicable_for_ziva_soft(built_case, case):
    p = built_case(case)
    record = json.loads((p.build_dir / "build.json").read_text(encoding="utf-8"))
    (mesh,) = record["profile"]["effective"]["meshes"].values()
    expected = {"lips-ours": "required", "lips-ziva-soft": "not_applicable"}[case]
    print(f"[{case}] lip seam separation recorded as {mesh['separation']!r}")
    assert mesh["separation"] == expected


def test_acceptance_4_premise_holds_for_lips_ours_gravity_is_on_a_settled_window_exists_and_motion_follows(cases):
    """Acceptance 4 compares 'fixed' with 'prescribed zero'. That says something about the settle only if the scene has
    gravity, the run has a settled window (the bones were still until settle_until_frame) and the bones move after it."""
    p = cases["lips-ours"]
    scene = json.loads((p.inputs / "scene.json").read_text(encoding="utf-8"))
    gravity = scene["solver"]["gravity_mm_per_s2"]["value"]
    assert np.linalg.norm(gravity) > 0.0, gravity
    motion = json.loads(p.motion.read_text(encoding="utf-8"))
    settle = motion["settle_until_frame"]
    assert settle is not None and settle >= 1
    eye = np.eye(4).ravel()
    moved_after = [name for name, rows in motion["drivers"].items()
                   if any(np.abs(np.array(row) - eye).max() > 1e-6 for row in rows[settle + 1:])]
    assert moved_after, "no driver leaves the identity after the settle frame"
    still_before = all(np.abs(np.array(row) - eye).max() < 1e-6 for rows in motion["drivers"].values()
                       for row in rows[:settle + 1])
    assert still_before, "a driver moves during the gravity-only settle"
    checks = json.loads((p.run_1 / "checks.json").read_text(encoding="utf-8"))
    assert checks["settled_shape"]["available"] is True and checks["settled_shape"]["frame"] == settle
    assert checks["checks"]["c"]["passed"] is True, "the gravity-sag check ran on the settled window"


# --- the judges fail on bad cases (they need the sealed arrays, not a solver) ----------------------------------------


def test_the_geometry_pc2_and_model_judges_each_fail_a_bad_copy_of_the_sealed_values(tmp_path):
    root = baseline_root("lips-ours")
    physics = sealed_tool.read_display(root / sealed_tool.display_path("physics"))
    nudged = physics.copy()
    nudged[20, 4000, 1] += 2e-9
    maximum, worst = sealed_tool.worst_difference(physics, nudged)
    print(f"[judge self-test] a 2e-9 mm nudge reads as {maximum:.3e} at {worst}")
    assert maximum > TOL and (worst["frame"], worst["vertex"], worst["component"]) == (20, 4000, "y")
    moving = np.abs(physics[30] - physics[0]).sum(axis=1)
    a, b = (int(i) for i in np.argsort(moving)[[-1, len(moving) // 2]])
    swapped = physics.copy()
    swapped[30, [a, b]] = swapped[30, [b, a]]
    assert sealed_tool.worst_difference(physics, swapped)[0] > TOL
    pc2 = sealed_tool.read_pc2(root / "playback.pc2")
    assert sealed_tool.judge_cache(root / "playback.pc2", physics)["passed"]  # the sealed pair agrees with itself
    flipped = tmp_path / "flipped.pc2"  # a copy: nothing is ever written next to the sealed files
    raw = bytearray((root / "playback.pc2").read_bytes())
    raw[-1] ^= 0x01
    flipped.write_bytes(bytes(raw))
    verdict = sealed_tool.judge_cache(flipped, physics)
    print(f"[judge self-test] one flipped PC2 bit: {verdict['passed']} {verdict['worst']}")
    assert not verdict["passed"]
    assert pc2.shape == physics.shape
    sealed_feb = (root / "inputs" / "model.feb").read_text(encoding="iso-8859-1")
    good = t.normalise(sealed_feb)
    assert t.first_difference(good, good) is None
    spring = next(ln for ln in good.splitlines() if "<E>" in ln and ln != next(x for x in good.splitlines() if "<E>" in x))
    bad = good.replace(spring, spring.replace("<E>", "<E>1"), 1)
    assert t.first_difference(good, bad) is not None and "<E>1" in t.first_difference(good, bad)


# --- acceptance 5: the official dy01 example ----------------------------------------------------------------------------


def write_official_dy01(path: Path):
    """The adapter (change request CR-T6): the implementer's tet4 rewrite of FEBio TestSuite Verify/dy01, written by the new
    FEBio writer to `path` (a .feb file). Expected name and place: asrp_core.backends.febio.write_official_dy01."""
    from asrp_core.backends.febio import write_official_dy01 as write

    write(Path(path))


OFFICIAL_TOL = 1e-11  # FEBio prints 12 significant digits (step 1e-12 for |x| < 10); the measured good rewrite differs by 2e-12


@pytest.fixture(scope="module")
def official_reference(tmp_path_factory, febio) -> Path:
    if not official.official_digest_ok():
        not_verified("the official dy01.feb (ASRP_OFFICIAL_EXAMPLES or official_examples in .local/paths.json), or its SHA-256 changed")
    tmp = tmp_path_factory.mktemp("official_dy01")
    return official.run(official.OFFICIAL.read_text(encoding="iso-8859-1"), tmp / "reference", febio, "dy01")


def test_the_official_judge_passes_a_good_tet4_rewrite_and_fails_wrong_loads(tmp_path, febio, official_reference):
    ref = official_reference
    text = official.OFFICIAL.read_text(encoding="iso-8859-1")
    good = official.run(official.split_to_tet4(text), tmp_path / "good", febio, "good")
    maximum, where = official.compare(ref, good)
    print(f"[official judge self-test] test writer's own tet4 split: max |difference| {maximum:.2e} mm at {where}")
    assert maximum <= OFFICIAL_TOL
    for kind in ("gravity_sign", "curve"):
        bad = official.run(official.split_to_tet4(official.perturb(text, kind)), tmp_path / kind, febio, kind)
        maximum, where = official.compare(ref, bad)
        print(f"[official judge self-test] perturbed {kind}: max |difference| {maximum:.2e} at {where}")
        assert maximum > 1000 * OFFICIAL_TOL
    # density and rhoi cannot be told apart by this problem: a free body under a uniform body acceleration moves the same
    # whatever its density. The sealed lips baselines judge those; this is recorded so nobody relies on it (TESTS_PLAN.md).
    same = official.run(official.split_to_tet4(official.perturb(text, "density")), tmp_path / "density", febio, "density")
    assert official.compare(ref, same)[0] <= OFFICIAL_TOL


def test_the_new_writers_tet4_rewrite_of_dy01_matches_the_official_run_at_all_eight_corners(tmp_path, febio, official_reference):
    ref = official_reference
    feb = tmp_path / "candidate" / "dy01_tet4.feb"
    feb.parent.mkdir()
    write_official_dy01(feb)
    text = feb.read_text(encoding="iso-8859-1")
    assert 'type="tet4"' in text and 'type="hex8"' not in text and "rigid body" not in text
    ours = official.run(text, tmp_path / "candidate_run", febio, "dy01_tet4")
    maximum, where = official.compare(ref, ours)
    print(f"[official] tet4 rewrite vs the official run, nodes 1..8, every step: max |difference| {maximum:.2e} at {where}")
    assert maximum <= OFFICIAL_TOL
