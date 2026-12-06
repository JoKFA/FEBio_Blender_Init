"""T-46 against the real lips, the sealed T-43 baselines, the real FEBio 4.13 and a headless Blender (HEAVY).

Without the sealed baselines, FEBio or Blender a test prints `NOT VERIFIED: <what is missing>` and skips; the delivery machine
may not skip these. Nothing here copies lab data into the repo: everything is read from where it lives.

What is judged, and against what (no number comes from the new code):
- M-1 (lips-ours, lips-ziva-soft) and M-1b (lips-material-only): each sealed `inputs/` scene -> `scene migrate-v1` ->
  `build` -> `run --candidate-build --threads 1` with the sealed `trajectory.json` -> `results inspect` -> both layers of
  the lips from the manifest -> max |difference| to the sealed `physics/display.npy` and `final/display.npy`, at most 1e-9 mm,
  the worst layer/frame/row/component printed; the PC2 of each exported layer bit-equal to THIS run's float64 layer cast to float32
  (tools/baseline.py `judge_cache`); the inputs judge of RULINGS weight item 1 (motion bytes; normalised model.feb).
- M-1b is the card's route: the ziva-soft revision with E edited to the sealed material-only scene's own E.
- Acceptance 4: for ours and ziva-soft, at 1 thread and at the default thread count: the ordinary `asrp run` of the sealed v1 scene
  (the fixed skull) against the candidate (prescribed zero) and the candidate against a repeat of itself, both layers, 1e-9 mm.
- Acceptance 5: the official FEBio TestSuite problem dy01 against the implementer's tet4 rewrite (tests/t46_official.py).
- The judges are shown to fail: a 2e-9 nudge, a row swap, a flipped PC2 bit, a changed spring, a perturbed official file, a
  Blender comparison against swapped rows.
"""

import json
import os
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
    def __init__(self, tmp: Path, case: str, edit_E_from: str | None = None):
        self.tmp, self.case = tmp, case
        self.root = baseline_root(case)
        self.inputs = self.root / "inputs"
        self.motion = self.inputs / "trajectory.json"
        self.store = tmp / "store"
        self.revision = c.imported(cli("scene", "migrate-v1", self.inputs, "--store", self.store))["revision"]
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
        proc = cli("run", self.build_dir, self.motion, "--candidate-build", "--runs-dir", self.tmp / "runs", "--name", name, *more)
        print(f"[{self.case}] candidate {name} threads={threads}: exit {proc.returncode}, "
              f"{time.perf_counter() - started:.0f} s; last line: {proc.stdout.splitlines()[-1] if proc.stdout else proc.stderr[-200:]}")
        assert proc.returncode == 0, proc.stdout[-1500:] + proc.stderr[-1500:]
        return folder_of(proc), proc

    def fixed(self, name: str, threads: int | None):
        more = ["--threads", str(threads)] if threads else []
        proc = cli("run", self.inputs / "scene.json", self.motion, "--runs-dir", self.tmp / "runs", "--name", name, *more)
        assert "run COMPLETE" in proc.stdout, proc.stdout[-1500:] + proc.stderr[-1500:]  # exit 1 is the known check (d) of ours
        return folder_of(proc), proc

    def layers(self, run: Path) -> dict[str, np.ndarray]:
        manifest = c.ok(cli("results", "inspect", run))
        out = {}
        for layer in ("physics", "final"):
            found = [s for s in manifest["streams"] if s["layer"] == layer and s["available"] and s["object_id"] == self.tissue]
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
def cases(tmp_path_factory, febio):
    """M-1 for ours and ziva-soft: migrate, build, run at one thread. Shared by the milestone and the pair tests."""
    out = {}
    for case in ("lips-ours", "lips-ziva-soft"):
        p = Pipeline(tmp_path_factory.mktemp(case.replace("-", "_")), case)
        p.build()
        p.run_1, p.proc_1 = p.candidate("t1", 1)
        out[case] = p
    return out


@pytest.mark.parametrize("case", ["lips-ours", "lips-ziva-soft"])
def test_m1_from_the_sealed_scene_matches_the_sealed_arrays_to_1e9_mm(cases, case):
    p = cases[case]
    layers = p.layers(p.run_1)
    maxima = compare_sealed(p.root, layers, case)
    assert max(maxima.values()) <= TOL, maxima
    inputs_judge(p.root, p.run_1, layers["manifest"], case)
    pc2_judge(p.run_1, layers, p.tmp, p.tissue, case)
    exit_code = json.loads((p.root / "baseline.json").read_text(encoding="utf-8"))["asrp_exit_code"]
    warned = [w for w in layers["manifest"]["status"]["warnings"] if w["code"] == "volume_ratio_out_of_range"]
    assert bool(warned) == (exit_code == 1), (exit_code, len(warned))  # ours was sealed with check (d) failing; ziva-soft was not
    sub = layers["manifest"]["subject"]
    assert sub["kind"] == "candidate_cold_start" and sub["build_id"] == p.built["build_id"]


def test_m1b_the_ziva_soft_scene_with_the_new_E_matches_the_sealed_material_only_arrays(cases, tmp_path_factory, febio):
    root = baseline_root("lips-material-only")
    sealed_scene = json.loads((root / "inputs" / "scene.json").read_text(encoding="utf-8"))
    new_E = sealed_scene["soft_tissues"][0]["material"]["E_mpa"]["value"]  # the sealed scene's own value, exact
    p = cases["lips-ziva-soft"]
    old_E = json.loads((p.inputs / "scene.json").read_text(encoding="utf-8"))["soft_tissues"][0]["material"]["E_mpa"]["value"]
    assert new_E != old_E
    q = Pipeline.__new__(Pipeline)
    q.tmp, q.case, q.root = tmp_path_factory.mktemp("material_only"), "lips-material-only", root
    q.inputs, q.motion, q.store = root / "inputs", root / "inputs" / "trajectory.json", p.store
    q.revision, q.tissue = p.revision, p.tissue
    q.edit_E(new_E)
    assert q.revision != p.revision
    q.build()
    assert q.built["build_id"] != p.built["build_id"]
    run, _ = q.candidate("t1", 1)
    layers = q.layers(run)
    maxima = compare_sealed(root, layers, "lips-material-only (M-1b)")
    assert max(maxima.values()) <= TOL, maxima
    inputs_judge(root, run, layers["manifest"], "lips-material-only")
    pc2_judge(run, layers, q.tmp, q.tissue, "m1b")
    # the stored spring N/mm of the old build are untouched: the two models differ in the tissue E line alone
    a = (p.run_1 / "model.feb").read_text(encoding="iso-8859-1").splitlines()
    b = (run / "model.feb").read_text(encoding="iso-8859-1").splitlines()
    changed = [(x, y) for x, y in zip(a, b, strict=True) if x != y]
    assert len(a) == len(b) and len(changed) == 1 and "<E>" in changed[0][0], changed[:3]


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


def blender_check(tmp: Path, receipt: Path, expected: np.ndarray, name: str) -> dict:
    exe = need_blender()
    spec, result, array = tmp / f"{name}_spec.json", tmp / f"{name}_result.json", tmp / f"{name}_expected.npy"
    np.save(array, expected)
    spec.write_text(json.dumps({"receipt": str(receipt), "expected": str(array), "result": str(result), "tolerance": 1e-4}),
                    encoding="utf-8")
    env = {k: v for k, v in os.environ.items() if not k.startswith("ASRP_")}
    done = subprocess.run([str(exe), "--background", "--factory-startup", "--python-exit-code", "1", "--python",
                           str(BLENDER_SCRIPT), "--", str(spec)], capture_output=True, text=True, encoding="utf-8",
                          errors="replace", timeout=1800, env=env)
    assert done.returncode == 0 and result.is_file(), done.stdout[-3000:] + done.stderr[-3000:]
    return json.loads(result.read_text(encoding="utf-8"))


def test_blender_plays_both_exported_layers_of_the_lips_frame_by_frame_and_refuses_swapped_rows(cases):
    p = cases["lips-ours"]
    layers = p.layers(p.run_1)
    for layer in ("physics", "final"):
        out = p.tmp / f"pb_lips-ours_{layer}"
        if not out.exists():
            pc2_judge(p.run_1, layers, p.tmp, p.tissue, "lips-ours")
        verdict = blender_check(p.tmp, out / "playback.json", layers[layer], f"good_{layer}")
        print(f"[blender {layer}] {verdict}")
        assert verdict["passed"] and verdict["frames"] == layers[layer].shape[0] and verdict["moved_mm"] > 1.0, verdict
    swapped = layers["final"].copy()
    swapped[:, [100, 5000]] = swapped[:, [5000, 100]]
    bad = blender_check(p.tmp, p.tmp / "pb_lips-ours_final" / "playback.json", swapped, "swapped")
    print(f"[blender, rows 100 and 5000 swapped in the expectation] {bad}")
    assert not bad["passed"] and bad["worst_mm"] > 1e-4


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


def official_reference(tmp: Path, exe: Path) -> Path:
    if not official.official_digest_ok():
        not_verified("the official dy01.feb (ASRP_OFFICIAL_EXAMPLES or official_examples in .local/paths.json), or its SHA-256 changed")
    return official.run(official.OFFICIAL.read_text(encoding="iso-8859-1"), tmp / "reference", exe, "dy01")


def test_the_official_judge_passes_a_good_tet4_rewrite_and_fails_wrong_loads(tmp_path, febio):
    ref = official_reference(tmp_path, febio)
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


def test_the_new_writers_tet4_rewrite_of_dy01_matches_the_official_run_at_all_eight_corners(tmp_path, febio):
    ref = official_reference(tmp_path, febio)
    feb = tmp_path / "candidate" / "dy01_tet4.feb"
    feb.parent.mkdir()
    write_official_dy01(feb)
    text = feb.read_text(encoding="iso-8859-1")
    assert 'type="tet4"' in text and 'type="hex8"' not in text and "rigid body" not in text
    ours = official.run(text, tmp_path / "candidate_run", febio, "dy01_tet4")
    maximum, where = official.compare(ref, ours)
    print(f"[official] tet4 rewrite vs the official run, nodes 1..8, every step: max |difference| {maximum:.2e} at {where}")
    assert maximum <= OFFICIAL_TOL
