"""The v2 path survives the deletion of v1 (ADR-63 point 2, card T-55), through the real CLI entry point.

Card T-55 deletes the prototype modules. Nothing that stays may call them, but tests/test_import_direction.py sees
only direct imports and still lets the readers of old v1 data import v1 at the top, so it cannot show that a
researcher keeps a working product once they are gone. This file shows it the way the deletion would: every child
Python process started for a "blocked" command has a sitecustomize (put first on PYTHONPATH) that makes exactly the
eight v1 modules unimportable (a meta-path finder at the head of sys.meta_path that raises ImportError for them).
Through `python -m asrp_core.cli`, unchanged, a blocked process must still:

- build a v2 revision that was migrated from a v1 scene (`asrp build ... --profile legacy-v1`);
- cold-start a motion from that build (`asrp run BUILD MOTION --candidate-build`) on the synthetic stand-in solver;
- inspect the candidate result and export one surface's layer for playback;
- inspect and export a candidate result that an unblocked process produced earlier (the existing result).

Each must give what the same command gives without the blocker. Expected values come from the unblocked run of the
same commands on the same inputs, never from the blocked one; what may differ between two runs is set by
docs/architecture/store-and-results-interface.md (a build is reproducible on one machine) and measured on two
unblocked runs on 2026-12-06: the subject's `cold-start.<uuid>` id and the bytes of `candidate-run.json` and
`checks.json` (and so their evidence entries). Everything else must be identical, bit for bit.

Inputs are made unblocked, as in tests/test_t46_milestone.py: migration needs v1 and is not part of the promise.
Synthetic only (tests/t46_scene.py, tests/t46_standin.py): no FEBio, no data/, no lab file.
"""

import hashlib
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import c02_support as c
import pytest
import t46_scene as t
import test_import_direction as direction

# The modules card T-55 deletes (docs/decisions/ADR-63.md, point 2), written out here, not read from the product.
BLOCKED = ("generate", "simulate", "scene", "v1_revision", "legacy_results", "scene_migration", "run_revision", "jobs")
REPORT_ENV = "T46_WITHOUT_V1_REPORT"
MARKER = "t46-without-v1: blocked v1 module"
# Files of a run folder whose bytes differ between two unblocked runs of the same build and motion (measured).
VOLATILE_FILES = {"candidate-run.json", "checks.json"}

SITECUSTOMIZE = f'''"""Written by tests/test_t46_without_v1.py: the v1 modules cannot be imported in this process."""

import atexit
import importlib.abc
import json
import os
import sys

_BLOCKED = {{"asrp_core." + name for name in {list(BLOCKED)!r}}}
_refused = []


class _NoV1(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        if fullname in _BLOCKED or fullname.rpartition(".")[0] in _BLOCKED:
            _refused.append(fullname)
            raise ImportError(f"{MARKER} {{fullname}}", name=fullname)
        return None


sys.meta_path.insert(0, _NoV1())


def _report():
    folder = os.environ.get({REPORT_ENV!r})
    if not folder:
        return
    record = {{"argv": list(sys.argv), "asrp_core_loaded": "asrp_core" in sys.modules,
               "finder_installed": any(isinstance(f, _NoV1) for f in sys.meta_path),
               "leaked": sorted(n for n in _BLOCKED if sys.modules.get(n) is not None), "refused": _refused}}
    path = os.path.join(folder, f"{{os.getpid()}}.json")
    with open(path, "w", encoding="utf-8", newline="\\n") as f:
        json.dump(record, f)


atexit.register(_report)
'''


def sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def tree(folder: Path) -> dict[str, bytes]:
    return {p.relative_to(folder).as_posix(): p.read_bytes() for p in sorted(folder.rglob("*")) if p.is_file()}


def blocker_env(tmp: Path, tag: str, extra: dict | None = None) -> tuple[dict, Path]:
    """`extra` plus the blocker on PYTHONPATH and a fresh folder for the per-process reports of command `tag`."""
    site = tmp / "no_v1_site"
    if not site.exists():
        site.mkdir(parents=True)
        (site / "sitecustomize.py").write_text(SITECUSTOMIZE, encoding="utf-8", newline="\n")
    reports = tmp / "reports" / tag
    reports.mkdir(parents=True)
    existing = os.environ.get("PYTHONPATH")
    env = {**(extra or {}), "PYTHONPATH": str(site) + (os.pathsep + existing if existing else ""),
           REPORT_ENV: str(reports)}
    return env, reports


def reports_of(folder: Path) -> list[dict]:
    return [json.loads(p.read_text(encoding="utf-8")) for p in sorted(folder.glob("*.json"))]


def assert_really_blocked(proc: subprocess.CompletedProcess, reports: Path) -> list[dict]:
    """The CLI process ran with the blocker in sys.meta_path and ended with no v1 module loaded; no other Python
    process it started loaded one either."""
    seen = reports_of(reports)
    cli_runs = [r for r in seen if r["asrp_core_loaded"] and Path(r["argv"][0]).name == "cli.py"]
    assert cli_runs, ("the blocked CLI process left no report: the blocker did not load, so this run proves nothing\n"
                      f"reports: {seen}\nstdout: {proc.stdout}\nstderr: {proc.stderr}")
    assert all(r["finder_installed"] for r in cli_runs), cli_runs
    leaked = [r for r in seen if r["leaked"]]
    assert not leaked, f"a v1 module was loaded in a blocked process: {leaked}"
    return seen


def blocked_ok(proc: subprocess.CompletedProcess, reports: Path) -> subprocess.CompletedProcess:
    """A blocked command that must succeed: exit 0, and if not, the v1 module it reached is named first."""
    if proc.returncode != 0:
        reached = sorted({n for r in reports_of(reports) for n in r["refused"]})
        raise AssertionError(f"exit {proc.returncode} with the v1 modules unimportable; v1 imports refused: {reached}"
                             f"\nstdout: {proc.stdout}\nstderr: {proc.stderr}")
    assert_really_blocked(proc, reports)
    return proc


def cli_blocked(world, tag: str, *args, extra_env: dict | None = None):
    env, reports = blocker_env(world["tmp"], tag, extra_env)
    return c.cli(*args, extra_env=env), reports


def normalised_manifest(manifest: dict, run: Path) -> dict:
    """The manifest without what two unblocked runs of the same build and motion do not share (module docstring)."""
    out = json.loads(json.dumps(manifest))
    assert out["subject"]["id"].startswith("cold-start.") and out["subject"]["recorded_run_id"] == run.name
    out["subject"]["id"] = out["subject"]["recorded_run_id"] = None
    for e in out["evidence"]:
        if e["path"] in VOLATILE_FILES:
            e["sha256"] = e["bytes"] = None
    return out


def tissue_final(manifest: dict) -> dict:
    """The one stream with an available `final` layer: the tissue with its landmark binding."""
    (s,) = [s for s in manifest["streams"] if s["layer"] == "final" and s["available"]]
    return s


def export(run: Path, s: dict, out: Path) -> list:
    return ["results", "export-playback", run, "--object", s["object_id"], "--surface", s["surface_id"],
            "--layer", s["layer"], "--out", out]


# --- the inputs and the unblocked reference ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def world(tmp_path_factory):
    """A migrated v2 revision, a motion, the stand-in solver, and every command run once WITHOUT the blocker: the
    reference the blocked commands are compared with, and the existing result of the last test."""
    tmp = tmp_path_factory.mktemp("t46_without_v1")
    t.make_v1(tmp / "v1")
    motion = t.make_motion(tmp / "v1")
    store = tmp / "store"
    rev = t.migrate(tmp / "v1", store)["revision"]
    env = t.standin(tmp)
    build_proc = c.cli("build", rev, "--store", store, "--profile", "legacy-v1", "--out", tmp / "ref_build")
    proc = t.candidate_run(tmp / "ref_build", motion, tmp / "ref_runs", env, store=store, name="m")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    run = t.run_folder(proc)
    inspect = c.cli("results", "inspect", run)
    manifest = c.ok(inspect)
    s = tissue_final(manifest)
    exported = c.ok(c.cli(*export(run, s, tmp / "ref_export")))
    return {"tmp": tmp, "motion": motion, "store": store, "rev": rev, "env": env,
            "ref": {"build_proc": build_proc, "built": c.ok(build_proc), "build": tmp / "ref_build", "run": run,
                    "run_proc": proc, "inspect": inspect, "manifest": manifest, "stream": s, "exported": exported,
                    "export": tmp / "ref_export"}}


def test_the_unblocked_reference_runs_and_has_what_the_comparisons_need(world):
    """Positive control: the inputs are good and the unblocked commands succeed, so a blocked failure is the blocker's."""
    ref = world["ref"]
    assert ref["built"]["revision"] == world["rev"] and ref["built"]["warnings"] == []
    assert ref["run_proc"].stdout.splitlines()[-1] == f"run COMPLETE: {t.FRAMES} frames"
    assert ref["manifest"]["subject"]["kind"] == "candidate_cold_start"
    assert ref["manifest"]["subject"]["build_id"] == ref["built"]["build_id"]
    assert ref["stream"]["shape"][0] == t.FRAMES and (ref["export"] / "playback.pc2").is_file()
    assert set(BLOCKED) == direction.V1, "the blocked list and tests/test_import_direction.py disagree on what v1 is"


# --- the blocker itself -----------------------------------------------------------------------------------------------


def test_the_blocker_refuses_exactly_the_v1_modules_and_nothing_else(world):
    code = ("import importlib, json, sys\n"
            "out = {}\n"
            "for name in sys.argv[1:]:\n"
            "    try:\n"
            "        importlib.import_module(name)\n"
            "        out[name] = 'ok'\n"
            "    except ImportError as e:\n"
            "        out[name] = str(e)\n"
            "print(json.dumps(out))\n")
    v1 = [f"asrp_core.{n}" for n in BLOCKED]
    kept = ["asrp_core.trajectory", "asrp_core.tetmesh", "asrp_core.revision_store", "asrp_core.cli"]
    argv = [sys.executable, "-B", "-c", code, *v1, *kept]
    env, reports = blocker_env(world["tmp"], "guard")
    proc = subprocess.run(argv, cwd=c.REPO, env=c.env(env), capture_output=True, text=True, encoding="utf-8",
                          timeout=600)
    assert proc.returncode == 0, proc.stderr
    got = json.loads(proc.stdout)
    for name in v1:
        assert got[name] == f"{MARKER} {name}", (name, got[name])
    for name in kept:
        assert got[name] == "ok", (name, got[name])
    (record,) = reports_of(reports)
    assert record["finder_installed"] and record["leaked"] == [] and sorted(record["refused"]) == sorted(v1)
    # and without the blocker the same process imports v1: the refusals above are the blocker's, not a broken module
    free = subprocess.run(argv, cwd=c.REPO, env=c.env(), capture_output=True, text=True, encoding="utf-8", timeout=600)
    assert free.returncode == 0 and set(json.loads(free.stdout).values()) == {"ok"}, free.stdout + free.stderr


def test_the_sanity_check_fails_on_a_process_that_got_round_the_blocker_and_on_one_that_never_had_it(world, tmp_path):
    """Known-bad cases for assert_really_blocked: a process that removed the finder and then loaded a v1 module (its
    own report says so), and a folder with no report at all (the sitecustomize was never loaded)."""
    env, reports = blocker_env(world["tmp"], "leak")
    code = "import sys; sys.meta_path[:] = [f for f in sys.meta_path if type(f).__name__ != '_NoV1']; import asrp_core.generate"
    proc = subprocess.run([sys.executable, "-B", "-c", code], cwd=c.REPO, env=c.env(env), capture_output=True,
                          text=True, encoding="utf-8", timeout=600)
    assert proc.returncode == 0, proc.stderr
    (record,) = reports_of(reports)
    assert "asrp_core.generate" in record["leaked"] and not record["finder_installed"], record
    # the leaking process is not the CLI; a well-behaved CLI report beside it must not hide the leak
    good = {"argv": [str(c.REPO / "src" / "asrp_core" / "cli.py")], "asrp_core_loaded": True,
            "finder_installed": True, "leaked": [], "refused": []}
    (reports / "1.json").write_text(json.dumps(good), encoding="utf-8")
    with pytest.raises(AssertionError, match="a v1 module was loaded"):
        assert_really_blocked(proc, reports)
    with pytest.raises(AssertionError, match="left no report"):
        assert_really_blocked(proc, tmp_path)


# --- the promise ------------------------------------------------------------------------------------------------------


def test_build_from_a_migrated_v2_revision_works_without_v1_and_is_the_same_build(world):
    out = world["tmp"] / "blocked_build"
    proc, reports = cli_blocked(world, "build", "build", world["rev"], "--store", world["store"], "--profile",
                                "legacy-v1", "--out", out)
    blocked_ok(proc, reports)
    assert c.ok(proc) == world["ref"]["built"] and proc.stdout == world["ref"]["build_proc"].stdout
    assert tree(out) == tree(world["ref"]["build"]) and "build.json" in tree(out)


@pytest.fixture(scope="module")
def blocked_run(world):
    """A blocked candidate run on a copy of the reference build (byte for byte what the blocked build writes, which
    the build test asserts), so this step shows its own failure even while the blocked build still fails."""
    build = shutil.copytree(world["ref"]["build"], world["tmp"] / "blocked_run_build")
    env, reports = blocker_env(world["tmp"], "run", world["env"])
    proc = t.candidate_run(build, world["motion"], world["tmp"] / "blocked_runs", env, store=world["store"], name="m")
    return {"proc": proc, "reports": reports, "build": build}


def test_a_cold_start_from_the_build_runs_without_v1_and_gives_the_same_model_and_arrays(world, blocked_run):
    proc, ref = blocker_ok_run(blocked_run), world["ref"]
    assert proc.stdout.splitlines()[-1] == f"run COMPLETE: {t.FRAMES} frames", proc.stdout
    run = t.run_folder(proc)
    assert (run / "results.json").is_file()
    mine, theirs = tree(run), tree(ref["run"])
    assert set(mine) == set(theirs), sorted(set(mine) ^ set(theirs))
    differ = sorted(k for k in mine if mine[k] != theirs[k])
    assert set(differ) <= VOLATILE_FILES | {"results.json"}, differ
    assert mine["model.feb"] == theirs["model.feb"] and mine["build/build.json"] == theirs["build/build.json"]
    arrays = [k for k in mine if k.startswith("streams/") and k.endswith(".npy")]
    assert len(arrays) >= 3, arrays  # two bone physics layers and the tissue's physics and final
    manifest = json.loads(mine["results.json"])
    assert normalised_manifest(manifest, run) == normalised_manifest(ref["manifest"], ref["run"])


def blocker_ok_run(blocked_run) -> subprocess.CompletedProcess:
    return blocked_ok(blocked_run["proc"], blocked_run["reports"])


def test_the_new_result_inspects_and_exports_without_v1_like_the_reference(world, blocked_run):
    ref = world["ref"]
    run = t.run_folder(blocker_ok_run(blocked_run))
    proc, reports = cli_blocked(world, "inspect_new", "results", "inspect", run)
    blocked_ok(proc, reports)
    manifest = c.ok(proc)
    assert manifest == json.loads((run / "results.json").read_bytes())
    assert normalised_manifest(manifest, run) == normalised_manifest(ref["manifest"], ref["run"])
    s = tissue_final(manifest)
    assert s == ref["stream"]
    out = world["tmp"] / "blocked_export_new"
    proc, reports = cli_blocked(world, "export_new", *export(run, s, out))
    blocked_ok(proc, reports)
    printed = c.ok(proc)
    assert set(printed) == {"manifest", "receipt_sha256", "results_sha256"} and printed["manifest"] == "playback.json"
    assert printed["results_sha256"] == hashlib.sha256(c.canonical(manifest)).hexdigest()
    assert (out / "playback.pc2").read_bytes() == (ref["export"] / "playback.pc2").read_bytes()
    receipt = json.loads((out / "playback.json").read_bytes())
    want = json.loads((ref["export"] / "playback.json").read_bytes())
    differ = sorted(k for k in set(receipt) | set(want) if receipt.get(k) != want.get(k))
    assert set(differ) <= {"results_sha256", "subject_id"}, (differ, receipt, want)


def test_an_existing_candidate_result_opens_without_v1_exactly_as_it_does_with_it(world):
    ref = world["ref"]
    before = tree(ref["run"])
    proc, reports = cli_blocked(world, "inspect_old", "results", "inspect", ref["run"])
    blocked_ok(proc, reports)
    assert proc.stdout == ref["inspect"].stdout and proc.stderr == ref["inspect"].stderr == ""
    out = world["tmp"] / "blocked_export_old"
    proc, reports = cli_blocked(world, "export_old", *export(ref["run"], ref["stream"], out))
    blocked_ok(proc, reports)
    assert c.ok(proc) == ref["exported"]
    assert tree(out) == tree(ref["export"]) and set(tree(out)) == {"playback.json", "playback.pc2"}
    assert tree(ref["run"]) == before, "opening the result changed its run folder"
