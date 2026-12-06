"""The project's check, in levels that each have a time limit (docs/08-engineering-standards.md, section 5).

    uv run python tools/verify.py                   # merge: before a small merge request between cards
    uv run python tools/verify.py --level auto      # docs or fast, picked from the changed files (the editor's hook)
    uv run python tools/verify.py --level release   # a card's merge check, last, after acceptance; before the lab

- docs: the lint check (`ruff check .`; it does not enforce line length and nothing is reformatted), the check that
  no lab or vendor file is tracked by git (`tools/check_no_lab_files.py`), and the tests about the documents and
  about this gate.
- fast: the two checks and the everyday test suite. The heavy tests (a real lip solve, Blender, anything of several
  seconds; listed in tests/tiers.py with the paths each guards) are skipped there with one line that says so.
- merge: fast, then the heavy tests that guard what this branch changed (every heavy test when a changed file under
  src/asrp_core/ is guarded by none, so a module missing from tests/tiers.py cannot hide), then, when the change
  touches the add-on
  or the playback bridge, the Blender smoke: Blender's own validation of the add-on manifest, the add-on round trip
  and the FEBio -> Blender playback check. The Blender scripts load the add-on from source, which skips packaging,
  so only the manifest step would notice an add-on that cannot be built.
- release: fast with every heavy test (ASRP_HEAVY=1, ASRP_SLOW=1), `asrp doctor`, and the Blender smoke.
- panel: the checks of the prototype panel (tests/tiers.py: PANEL, PANEL_SCRIPTS). No other level runs them while
  the foundation is being built; run it by hand when the prototype panel itself is changed.

"What this branch changed" is every file that differs from the merge base with main, plus the uncommitted files.
Blender is found the same way `asrp doctor` finds it ($ASRP_BLENDER, PATH, default install location), so nothing
is tied to one machine. Writes nothing into the repo. Exits non-zero on the first failure. A level that takes longer
than its limit says so at the end; that is a reason to move a test, not a failure.
"""

import os
import subprocess
import sys
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "src"))
sys.path.insert(0, str(REPO / "tests"))

import tiers  # noqa: E402  (tests/tiers.py: which tests are heavy, what they guard, what belongs to the panel)

from asrp_core.doctor import BLENDER_CANDIDATES, locate  # noqa: E402

DOC_TESTS = ["tests/test_docs_references.py", "tests/test_task_cards.py",
             "tests/test_verify_gate.py", "tests/test_no_lab_files.py",
             "tests/test_prototype_page.py",  # the results page is a document too
             "tests/test_one_off_files_gone.py", "tests/test_line_endings.py",
             "tests/test_interface_examples.py",  # interface pages are documents callers copy from
             "tests/test_import_direction.py"]  # a card status change can make an allowed v1 import stale
LEVELS = ("docs", "fast", "merge", "release", "panel")
ALIASES = {"core": "fast", "full": "release"}  # the names these levels had before
BUDGET_S = {"docs": 30, "fast": 60, "merge": 300, "release": 1800}
HEAVY = tiers.HEAVY
PANEL = tiers.PANEL
PANEL_SCRIPTS = tiers.PANEL_SCRIPTS
BRIDGE = tiers.BRIDGE
CORE = "src/asrp_core/"  # a change here that no heavy test guards brings in every heavy test
PYTEST = [sys.executable, "-m", "pytest", "-q", "-rs", "-p", "no:cacheprovider"]  # -rs: say why a test was skipped


def step(name: str, cmd: list[str], extra_env: dict | None = None) -> None:
    print(f"\n=== {name}", flush=True)
    env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1", **(extra_env or {})}
    if subprocess.run(cmd, cwd=REPO, env=env).returncode != 0:
        sys.exit(f"verify FAILED at: {name}")


def git(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["git", *args], cwd=REPO, capture_output=True, text=True, encoding="utf-8")


def main_merge_base() -> str | None:
    for ref in ("origin/main", "main"):
        found = git("merge-base", ref, "HEAD")
        if found.returncode == 0 and found.stdout.strip():
            return found.stdout.strip()
    return None


def report_added_lines() -> None:
    base = main_merge_base()
    if base is None:
        print("Added lines: no main merge base; skipping.", flush=True)
        return
    diff = git("diff", "--numstat", "-z", "--no-renames", base, "HEAD", "--",
               "src/", "blender_addon/", "tools/", "tests/")
    if diff.returncode != 0:
        print("Added lines: git diff failed; skipping.", flush=True)
        return
    production = tests = tools = 0
    for entry in diff.stdout.split("\0"):
        if not entry:
            continue
        added, _, path = entry.split("\t", 2)
        if added == "-" or path.startswith("tests/fixtures/"):
            continue
        if path.startswith("tests/"):
            tests += int(added)
        elif path.startswith("tools/"):
            tools += int(added)
        else:
            production += int(added)
    ratio = tests / production if production else float("inf") if tests else 0
    print(f"Added lines vs main merge base: production {production}, tests {tests}, tools {tools}, "
          f"tests/production {ratio:.2f}", flush=True)
    if ratio > 2:
        print("Warning: check the card's weight tier (tests/production exceeds 2).", flush=True)


def changed_files() -> list[str] | None:
    """What this branch changed: the files that differ from the merge base with main, plus the uncommitted and
    untracked ones, as sorted repo-relative paths. None when there is no main to compare with."""
    def lines(done):
        return [x for x in done.stdout.splitlines() if x.strip()]

    base = main_merge_base()
    if base is None:
        return None
    status = [line[3:].split(" -> ")[-1].strip('"') for line in lines(git("status", "--porcelain"))]
    return sorted(set(status + lines(git("diff", "--name-only", base, "HEAD"))))


def pick_level(files: list[str] | None) -> str:
    """docs when only documents changed, fast otherwise. The hook that calls this after every turn must stay
    short, so it never answers with a longer level."""
    if files and all(f.startswith("docs/") or f.endswith(".md") for f in files):
        return "docs"
    return "fast"


def unguarded(files: list[str] | None) -> list[str]:
    """Changed core files that no heavy test guards: tests/tiers.py missed a module."""
    guards = tuple(path for guarded in HEAVY.values() for path in guarded)
    return [f for f in files or [] if f.startswith(CORE) and not f.startswith(guards)]


def heavy_for(files: list[str] | None) -> list[str]:
    """The heavy tests a change brings into the merge level: those whose own file changed or that guard a changed
    path. Without a list of changes, or with a changed core file that nothing guards, all of them."""
    if unguarded(files):
        files = None
    picked = []
    for key, guarded in HEAVY.items():
        file = key.split("::")[0]
        if not (REPO / file).is_file():
            continue
        if files is None or any(f == file or f.startswith(guarded) for f in files):
            picked.append(key)
    return sorted(picked)


def needs_bridge(files: list[str] | None) -> bool:
    return files is None or any(f.startswith(BRIDGE) for f in files)


def blender_script(blender: str, script: str) -> tuple[str, list[str], None]:
    return (Path(script).name, [blender, "--background", "--factory-startup", "--python-exit-code", "1",
                                "--python", str(REPO / script)], None)


def bridge_steps(blender: str) -> list[tuple]:
    manifest = ("add-on manifest", [blender, "--factory-startup", "--command", "extension", "validate",
                                    str(REPO / "blender_addon" / "asrp_blender")], None)
    return [manifest, blender_script(blender, "tools/check_blender_addon.py"),
            blender_script(blender, "tools/check_playback.py")]


def plan(level: str, files: list[str] | None, blender: str = "blender") -> list[tuple]:
    """The steps of a level as (name, command, extra environment), in order. Runs nothing."""
    steps: list[tuple] = [
             ("lint", [sys.executable, "-m", "ruff", "check", "."], None),
             ("no lab or vendor files in git", [sys.executable, str(REPO / "tools" / "check_no_lab_files.py")], None)]
    if level == "docs":
        return steps + [("tests", PYTEST + DOC_TESTS, None)]
    if level == "panel":
        return (steps + [("panel tests", PYTEST + list(PANEL), None)]
                + [blender_script(blender, script) for script in PANEL_SCRIPTS])
    if level == "release":
        return (steps + [("tests", PYTEST, {"ASRP_SLOW": "1", "ASRP_HEAVY": "1"}),
                         ("asrp doctor", [sys.executable, "-m", "asrp_core.cli", "doctor"], None)]
                + bridge_steps(blender))
    steps.append(("tests", PYTEST, None))
    if level == "merge":
        heavy = heavy_for(files)
        if heavy:
            steps.append(("heavy tests of the changed code", PYTEST + heavy, {"ASRP_SLOW": "1"}))
        if needs_bridge(files):
            steps += bridge_steps(blender)
    return steps


def main(argv: list[str] | None = None) -> None:
    args = sys.argv[1:] if argv is None else argv
    level = "merge"
    if args[:1] == ["--level"] and len(args) == 2 and args[1] in (*LEVELS, *ALIASES, "auto"):
        level = ALIASES.get(args[1], args[1])
    elif args:
        sys.exit(f"usage: verify.py [--level {'|'.join(LEVELS)}|auto]")
    files = changed_files() if level in ("auto", "merge") else None
    if level == "auto":
        level = pick_level(files)
    print(f"verify level: {level}", flush=True)
    if level in ("merge", "release"):  # a card closes with release
        report_added_lines()
    if level == "merge" and unguarded(files):
        print(f"No heavy test guards {', '.join(unguarded(files))}: running every heavy test; "
              "add it to tests/tiers.py", flush=True)
    steps = plan(level, files)
    if any(cmd[0] == "blender" for _, cmd, _ in steps):
        blender = locate("ASRP_BLENDER", ["blender"], BLENDER_CANDIDATES)
        if blender.path is None:
            sys.exit(f"verify FAILED: Blender {blender.how}")
        steps = plan(level, files, str(blender.path))
    started = time.monotonic()
    for name, cmd, env in steps:
        began = time.monotonic()
        step(name, cmd, env)
        print(f"--- {name}: {time.monotonic() - began:.0f} s", flush=True)
    took = time.monotonic() - started
    limit = BUDGET_S.get(level)
    over = f"; over its limit of {limit} s, move a test (docs/08, section 5)" if limit and took > limit else ""
    print(f"\nverify PASSED ({level} level, {took:.0f} s{over})")


if __name__ == "__main__":
    main(sys.argv[1:])
