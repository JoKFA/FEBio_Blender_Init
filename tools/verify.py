"""The project's check, in three levels. Before every merge request run the full one (the definition of done):

    uv run python tools/verify.py                 # full
    uv run python tools/verify.py --level auto    # picks a level from the files that changed (the Stop hook uses this)

Levels, each containing the one before:
- docs: the lint check (`ruff check .`; it does not enforce line length and nothing is reformatted), the check that
  no lab or vendor file is tracked by git (`tools/check_no_lab_files.py`), and the tests about the documents and
  about this gate. About ten seconds.
- core: the test suite without the slow real-lip run. About three minutes. The ticket tests of card T-44
  (tests/test_c02_*.py: hundreds of child processes, the solver, Blender) are not part of the suite; from this
  level on, the files of them that guard a changed path (TICKET_TESTS below) run as a step of their own, and
  `ASRP_C02=1` runs all of them, which is what a merge request that touches what they guard needs.
- full: the test suite with ASRP_SLOW=1 (the real-lip run in tests/test_prototype.py), `asrp doctor`, Blender's own
  validation of the add-on manifest, the Blender add-on round trip, the FEBio -> Blender playback check, and the
  panel check (real `asrp run` processes: complete, cannot start, cancelled). The three Blender scripts load the
  add-on from source, which skips packaging, so only the manifest step would notice an add-on that cannot be built.

`auto` looks at the uncommitted files and the files of the last commit: only documents -> docs; anything under
blender_addon/ -> full; otherwise core. It never replaces the full run before a merge request.
Blender is found the same way `asrp doctor` finds it ($ASRP_BLENDER, PATH, default install location), so nothing
is tied to one machine. Writes nothing into the repo. Exits non-zero on the first failure.
"""

import os
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "src"))

from asrp_core.doctor import BLENDER_CANDIDATES, locate  # noqa: E402


def step(name: str, cmd: list[str], extra_env: dict | None = None) -> None:
    print(f"\n=== {name}", flush=True)
    env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1", **(extra_env or {})}
    if subprocess.run(cmd, cwd=REPO, env=env).returncode != 0:
        sys.exit(f"verify FAILED at: {name}")


DOC_TESTS = ["tests/test_docs_references.py", "tests/test_verify_gate.py", "tests/test_no_lab_files.py",
             "tests/test_prototype_page.py",  # the results page is a document too
             "tests/test_one_off_files_gone.py"]
LEVELS = ("docs", "core", "full")
# The ticket tests of card T-44 (tests/test_c02_*.py; see tests/conftest.py) and the code each file guards. A file
# runs when a path that starts with one of its prefixes changed. `ASRP_C02=1` in the environment runs them all.
TICKET_TESTS = {
    "tests/test_c02_import.py": ("src/asrp_core/revision_store.py", "src/asrp_core/v1_revision.py",
                                 "src/asrp_core/scene_cli.py", "src/asrp_core/cli_common.py"),
    "tests/test_c02_publish_kill.py": ("src/asrp_core/revision_store.py", "src/asrp_core/v1_revision.py"),
    "tests/test_c02_scene_view.py": ("src/asrp_core/scene_view.py", "src/asrp_core/scene_cli.py",
                                     "src/asrp_core/revision_store.py", "src/asrp_core/v1_revision.py"),
    "tests/test_c02_scene_edit.py": ("src/asrp_core/scene_edit.py", "src/asrp_core/scene_view.py",
                                     "src/asrp_core/scene_cli.py", "src/asrp_core/v1_revision.py"),
    "tests/test_c02_bundle.py": ("src/asrp_core/results", "src/asrp_core/cli_common.py", "src/asrp_core/playback.py"),
    "tests/test_c02_archived_run.py": ("src/asrp_core/legacy_results.py", "src/asrp_core/results",
                                       "src/asrp_core/v1_revision.py", "src/asrp_core/simulate.py",
                                       "src/asrp_core/playback.py"),
    "tests/test_c02_export_playback.py": ("src/asrp_core/export_playback.py", "src/asrp_core/results",
                                          "src/asrp_core/legacy_results.py", "src/asrp_core/revision_store.py"),
    "tests/test_c02_run_revision.py": ("src/asrp_core/run_revision.py", "src/asrp_core/simulate.py",
                                       "src/asrp_core/cli.py", "src/asrp_core/results", "src/asrp_core/legacy_results.py"),
    "tests/test_c02_job_mailbox.py": ("src/asrp_core/jobs.py", "src/asrp_core/run_revision.py", "src/asrp_core/cli.py"),
    "tests/test_c02_open_view.py": ("blender_addon/", "src/asrp_core/scene_view.py"),
    "tests/test_c02_attach.py": ("blender_addon/", "src/asrp_core/export_playback.py"),
    "tests/test_c02_compare_preview.py": ("blender_addon/", "src/asrp_core/compare"),
    "tests/test_c02_addon_boundary.py": ("blender_addon/",),
    "tests/test_c02_blend_save.py": ("blender_addon/",),
    "tests/test_c02_edit_document.py": ("blender_addon/", "src/asrp_core/scene_edit.py"),
    "tests/test_c02_locate_store.py": ("blender_addon/",),
    "tests/test_c02_job_owner.py": ("blender_addon/", "src/asrp_core/jobs.py", "src/asrp_core/run_revision.py"),
}


def ticket_tests(files: list[str]) -> list[str]:
    """The ticket test files that exist and guard a changed path; a changed ticket test file names itself."""
    picked = [test for test, guarded in TICKET_TESTS.items()
              if (REPO / test).is_file() and any(f == test or f.startswith(guarded) for f in files)]
    return sorted(picked)


def changed_files() -> list[str]:
    """Uncommitted files plus the files of the last commit, as repo-relative paths."""
    def lines(*args):
        done = subprocess.run(["git", *args], cwd=REPO, capture_output=True, text=True, encoding="utf-8")
        return [x for x in done.stdout.splitlines() if x.strip()] if done.returncode == 0 else []
    status = [line[3:].split(" -> ")[-1].strip('"') for line in lines("status", "--porcelain")]
    return sorted(set(status + lines("diff", "--name-only", "HEAD~1", "HEAD")))


def pick_level(files: list[str]) -> str:
    """docs when only documents changed, full when the Blender add-on changed, core otherwise.
    With nothing changed there is nothing to pick from, so the answer is the full run."""
    if not files:
        return "full"
    if any(f.startswith("blender_addon/") for f in files):
        return "full"
    if all(f.startswith("docs/") or f.endswith(".md") for f in files):
        return "docs"
    return "core"


def main(argv: list[str] | None = None) -> None:
    args = list(argv or [])
    level = "full"
    if args[:1] == ["--level"] and len(args) == 2 and args[1] in (*LEVELS, "auto"):
        level = args[1]
    elif args:
        sys.exit("usage: verify.py [--level docs|core|full|auto]")
    if level == "auto":
        level = pick_level(changed_files())
    print(f"verify level: {level}", flush=True)
    pytest = [sys.executable, "-m", "pytest", "-q", "-rs", "-p", "no:cacheprovider"]  # -rs: say why a test was skipped
    step("lint", [sys.executable, "-m", "ruff", "check", "."])
    step("no lab or vendor files in git", [sys.executable, str(REPO / "tools" / "check_no_lab_files.py")])
    if level == "docs":
        step("tests", pytest + DOC_TESTS)
        print("\nverify PASSED (docs level; run the full level before a merge request)")
        return
    touched = ticket_tests(changed_files())
    if level == "core":
        step("tests", pytest)
        if touched:
            step("ticket tests of the changed code", pytest + touched)
        print("\nverify PASSED (core level; run the full level before a merge request)")
        return
    step("tests", pytest, {"ASRP_SLOW": "1"})
    if touched and os.environ.get("ASRP_C02") != "1":  # with the switch the step above ran them all already
        step("ticket tests of the changed code", pytest + touched)
    step("asrp doctor", [sys.executable, "-m", "asrp_core.cli", "doctor"])
    blender = locate("ASRP_BLENDER", ["blender"], BLENDER_CANDIDATES)
    if blender.path is None:
        sys.exit(f"verify FAILED: Blender {blender.how}")
    step("add-on manifest", [str(blender.path), "--factory-startup", "--command", "extension", "validate",
                             str(REPO / "blender_addon" / "asrp_blender")])
    for check in ("check_blender_addon.py", "check_playback.py", "check_panel.py"):
        step(check, [str(blender.path), "--background", "--factory-startup", "--python-exit-code", "1",
                     "--python", str(REPO / "tools" / check)])
    print("\nverify PASSED")


if __name__ == "__main__":
    main(sys.argv[1:])
