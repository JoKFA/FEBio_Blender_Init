"""Contract tests for the verification gate."""

# Tables: catch missing files or functions, overlapping tiers, and incomplete ticket coverage.
# Collection: catch blanket skips, lost explicit selections, and switches that enable the wrong tier.
# Selection: catch incomplete branch diffs, lost working-tree changes, and incorrect path matching.
# Plans: catch missing, extra, or out-of-order steps and incorrect test targets or environments.
# Command line: catch the wrong default or automatic level, broken aliases, and execution past a failure.

import ast
import re
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import conftest
import pytest
import verify

REPO = Path(__file__).resolve().parents[1]
GATE = "tests/test_verify_gate.py"
FORMATS = "tests/test_t44_formats.py"
TICKET = "tests/test_c02_bundle.py"
PANEL_TICKET = "tests/test_c02_import.py"
PANEL_OTHER = "tests/test_addon_layout.py"
FUNCTION = f"{FORMATS}::test_selected"
MISSING = "tests/test_missing_gate_example.py"
GUARD = "src/guarded/"
BRIDGE = "blender_addon/"
ADDON_CHANGE = f"{BRIDGE}example.py"
PANEL_SCRIPTS = ("tools/check_panel.py", "tools/check_panel_extra.py")
BLENDER = "blender-test-program"


@pytest.fixture(autouse=True)
def no_child_processes(monkeypatch):
    def unexpected_process(*args, **kwargs):
        pytest.fail("A gate test tried to start a child process")

    monkeypatch.setattr(subprocess, "Popen", unexpected_process)


def test_tier_entries_refer_to_existing_files_and_defined_functions():
    import tiers

    for key, prefixes in tiers.HEAVY.items():
        file, separator, function = key.partition("::")
        assert file.startswith("tests/") and file.endswith(".py") and "\\" not in file, key
        assert isinstance(prefixes, tuple) and prefixes and all(prefixes), key
        path = REPO / file
        assert path.is_file(), key
        if separator:
            tree = ast.parse(path.read_bytes(), filename=file)
            assert any(isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == function
                       for node in tree.body), key
    for file in tiers.PANEL:
        assert file.startswith("tests/") and file.endswith(".py") and "\\" not in file, file
        assert (REPO / file).is_file(), file


def test_tickets_are_partitioned_and_everyday_files_are_excluded_from_both_tiers():
    import tiers

    heavy_files = {key.split("::", 1)[0] for key in tiers.HEAVY}
    panel_files = set(tiers.PANEL)
    assert heavy_files.isdisjoint(panel_files)
    assert {GATE, FORMATS}.isdisjoint(heavy_files | panel_files)
    for ticket in sorted((REPO / "tests").glob("test_c02_*.py")):
        file = ticket.relative_to(REPO).as_posix()
        assert (file in tiers.HEAVY) != (file in panel_files), file


@pytest.fixture
def example_tiers(monkeypatch):
    tables = {
        "HEAVY": {
            GATE: ("src/gate/",),
            FUNCTION: ("src/other.py", GUARD),
            TICKET: (GUARD,),
            MISSING: (GUARD,),
        },
        "PANEL": (PANEL_TICKET, PANEL_OTHER),
        "PANEL_SCRIPTS": PANEL_SCRIPTS,
        "BRIDGE": (BRIDGE, "src/playback/"),
    }
    # Patch the table module and any names imported directly by the consumers.
    for module in (sys.modules.get("tiers"), sys.modules.get("tests.tiers"), conftest, verify):
        if module is not None:
            for name, value in tables.items():
                if hasattr(module, name):
                    monkeypatch.setattr(module, name, value)


@pytest.mark.parametrize(("file", "function", "named", "env", "expected"), [
    (FORMATS, "test_other", set(), {}, None),
    ("tests/test_c02_unregistered.py", "test_any", set(), {}, None),
    (FORMATS, "test_selected", set(), {}, "heavy"),
    (TICKET, "test_any", set(), {}, "heavy"),
    (PANEL_TICKET, "test_any", set(), {}, "panel"),
    (FORMATS, "test_selected", {Path(FORMATS).name}, {}, None),
    (TICKET, "test_any", {Path(TICKET).name}, {}, None),
    (PANEL_OTHER, "test_any", {Path(PANEL_OTHER).name}, {}, None),
    (PANEL_OTHER, "test_any", {Path(TICKET).name}, {}, "panel"),
    (FORMATS, "test_selected", set(), {"ASRP_HEAVY": "1"}, None),
    (TICKET, "test_any", set(), {"ASRP_HEAVY": "1"}, None),
    (PANEL_TICKET, "test_any", set(), {"ASRP_HEAVY": "1"}, "panel"),
    (TICKET, "test_any", set(), {"ASRP_C02": "1"}, None),
    (PANEL_TICKET, "test_any", set(), {"ASRP_C02": "1"}, None),
    (PANEL_TICKET, "test_any", set(), {"ASRP_HEAVY": "1", "ASRP_C02": "1"}, None),
    (FORMATS, "test_selected", set(), {"ASRP_C02": "1"}, "heavy"),
    (PANEL_OTHER, "test_any", set(), {"ASRP_C02": "1"}, "panel"),
    (TICKET, "test_any", set(), {"ASRP_SLOW": "1"}, "heavy"),
    (TICKET, "test_any", set(), {"ASRP_HEAVY": "0", "ASRP_C02": "true"}, "heavy"),
    (PANEL_TICKET, "test_any", set(), {"ASRP_C02": "0"}, "panel"),
])
def test_skip_reason(file, function, named, env, expected, example_tiers):
    reason = conftest.skip_reason(file, function, named, env)
    if expected is None:
        assert reason is None
    else:
        assert reason and reason.splitlines() == [reason]
        assert re.search(rf"\b{expected}\b", reason, re.IGNORECASE)
        assert {"heavy": "ASRP_HEAVY", "panel": "--level panel"}[expected] in reason


def test_named_files_from_file_and_parametrized_node_arguments():
    assert conftest.named_files([
        "-q", GATE, f"{REPO / FORMATS}::test_selected[value]", "--maxfail=1", Path(GATE),
    ]) == {Path(GATE).name, Path(FORMATS).name}


@pytest.fixture
def git_history(monkeypatch):
    def install(*, refs=("origin/main", "main"), branch=(), last=(), staged=(), unstaged=(), untracked=()):
        ref_names = {
            "origin/main": "origin/main", "refs/remotes/origin/main": "origin/main",
            "main": "main", "refs/heads/main": "main",
        }
        tips = {"origin/main": "1" * 40, "main": "2" * 40, "HEAD": "3" * 40}
        bases = {"origin/main": "4" * 40, "main": "5" * 40}
        base_by_ref = {name: bases[ref] for ref in refs for name in (ref, tips[ref])}
        branch_by_base = {
            bases[ref]: branch if ref == refs[0] else ("src/local_base_only.py",)
            for ref in refs
        }
        changed_in_tree = (*staged, *unstaged)

        def run(cmd, *args, **kwargs):
            program, action, *options = cmd
            assert program == "git", cmd
            operands = [arg for arg in options if not arg.startswith("-")]
            revisions = [ref_names.get(arg, arg) for arg in operands]
            if action in {"rev-parse", "show-ref"}:
                found = [tips[ref] for ref in revisions if ref == "HEAD" or ref in refs]
                lines, code = found, 0 if found else 1
            elif action == "merge-base":
                found = [base_by_ref[rev] for rev in revisions if rev in base_by_ref]
                lines, code = found, 0 if found else 1
            elif action == "status":
                lines = [*(f"M  {path}" for path in staged), *(f" M {path}" for path in unstaged),
                         *(f"?? {path}" for path in untracked)]
                code = 0
            elif action == "ls-files" and ("--others" in options or "-o" in options):
                lines, code = untracked, 0
            elif action == "diff" and "--numstat" in options:
                lines, code = [], 0
            elif action == "diff":
                lines, code = diff(revisions, options), 0
            else:
                pytest.fail(f"Unexpected git query: {cmd}")
            separator = "\0" if "-z" in options else "\n"
            stdout = "".join(f"{line}{separator}" for line in lines)
            if not (kwargs.get("text") or kwargs.get("encoding") or kwargs.get("universal_newlines")):
                stdout = stdout.encode("utf-8")
            result = subprocess.CompletedProcess(cmd, code, stdout, "")
            if kwargs.get("check"):
                result.check_returncode()
            return result

        def diff(revisions, options):
            if not revisions:
                return staged if {"--cached", "--staged"}.intersection(options) else unstaged
            if revisions == ["HEAD"]:
                return changed_in_tree
            start, *end = revisions
            if "..." in start:
                ref, head = start.split("...", 1)
                if ref in refs and head == "HEAD":
                    return branch_by_base[bases[ref]]
            if ".." in start:
                start, head = start.split("..", 1)
                end = [head]
            if start in branch_by_base:
                paths = branch_by_base[start]
                return paths if end else (*paths, *changed_in_tree)
            if start in {"HEAD~1", "HEAD~", "HEAD^", "HEAD^1"}:
                return last
            if start in refs:
                return ("src/upstream_only.py", *branch)
            pytest.fail(f"Unexpected diff revisions: {revisions}")

        monkeypatch.setattr(verify.subprocess, "run", run)

    return install


@pytest.fixture
def recorded_steps(monkeypatch):
    calls = []

    def record(name, cmd, env=None, *, extra_env=None):
        calls.append((name, cmd, extra_env if extra_env is not None else env))

    monkeypatch.setattr(verify, "step", record)
    if hasattr(verify, "locate"):
        monkeypatch.setattr(verify, "locate", lambda *args, **kwargs: SimpleNamespace(path=Path("blender"), how=""))
    return calls


def test_an_early_branch_commit_selects_its_heavy_tests_in_the_default_merge(
    example_tiers, git_history, recorded_steps,
):
    early = f"{GUARD}early.py"
    latest = "src/unrelated.py"
    git_history(branch=(latest, early), last=(latest,))
    assert verify.changed_files() == [early, latest]
    verify.main([])
    assert len(recorded_steps) == 4
    assert_fast_steps(recorded_steps[:3])
    assert_pytest(recorded_steps[3], [TICKET, FUNCTION], {"ASRP_SLOW": "1"})


def test_auto_uses_fast_for_a_clean_checkout(example_tiers, git_history, recorded_steps):
    git_history()
    assert verify.changed_files() == []
    verify.main(["--level", "auto"])
    assert_fast_steps(recorded_steps)


def test_addon_changes_get_fast_in_auto_and_only_smoke_in_merge(
    example_tiers, monkeypatch, recorded_steps,
):
    monkeypatch.setattr(verify, "changed_files", lambda: [ADDON_CHANGE])
    monkeypatch.setattr(verify, "report_added_lines", lambda: None)
    verify.main(["--level", "auto"])
    assert_fast_steps(recorded_steps)
    steps = verify.plan("merge", [ADDON_CHANGE], blender=BLENDER)
    assert_fast_steps(steps[:3])
    assert_smoke_steps(steps[3:], BLENDER)
    assert_no_panel(steps)


def test_changed_files_falls_back_to_local_main_and_combines_all_changes(git_history):
    git_history(
        refs=("main",),
        branch=("src/z.py", "src/a.py"),
        last=("src/a.py",),
        staged=("src/a.py", "src/staged.py"),
        unstaged=("src/working.py",),
        untracked=("src/new.py",),
    )
    assert verify.changed_files() == ["src/a.py", "src/new.py", "src/staged.py", "src/working.py", "src/z.py"]


def test_changed_files_is_unknown_without_either_main_ref(git_history):
    git_history(refs=(), untracked=("README.md",))
    assert verify.changed_files() is None


@pytest.mark.parametrize(("production", "tests", "ratio", "warn"), [
    (4, 8, "2.00", False),
    (4, 9, "2.25", True),
    (0, 1, "inf", True),
    (0, 0, "0.00", False),
])
def test_merge_reports_added_lines_without_failing(production, tests, ratio, warn, monkeypatch, capsys,
                                                  recorded_steps):
    base = "deadbeef"

    def git(*args):
        if args == ("merge-base", "origin/main", "HEAD"):
            return subprocess.CompletedProcess(args, 1, "")
        if args == ("merge-base", "main", "HEAD"):
            return subprocess.CompletedProcess(args, 0, base + "\n")
        assert args == ("diff", "--numstat", "-z", "--no-renames", base, "HEAD", "--",
                        "src/", "blender_addon/", "tools/", "tests/")
        paths = [f"{production // 2}\t0\tsrc/app.py", f"{production - production // 2}\t90\tblender_addon/app.py",
                 "7\t1\ttools/tool.py", f"{tests}\t2\ttests/test app.py", "-\t-\ttests/image.png",
                 "100\t0\ttests/fixtures/sample.json"]
        return subprocess.CompletedProcess(args, 0, "\0".join(paths) + "\0")

    monkeypatch.setattr(verify, "git", git)
    monkeypatch.setattr(verify, "changed_files", lambda: [])
    verify.main(["--level", "merge"])
    output = capsys.readouterr().out
    assert f"production {production}, tests {tests}, tools 7, tests/production {ratio}" in output
    assert ("tests/production exceeds 2" in output) is warn
    assert "verify PASSED" in output


def test_merge_reports_skip_with_no_main(git_history, capsys):
    git_history(refs=())
    verify.report_added_lines()
    assert "no main merge base; skipping" in capsys.readouterr().out


def test_a_shared_store_change_selects_the_public_workflows_that_read_it():
    picked = verify.heavy_for(["src/asrp_core/revision_store.py"])
    assert {f"tests/test_c02_{name}.py" for name in (
        "import", "scene_view", "scene_edit", "bundle", "archived_run",
        "export_playback", "run_revision", "job_mailbox",
    )} <= set(picked)


@pytest.mark.parametrize(("files", "expected"), [
    (["docs/image.png", "README.md", "src/notes.md"], "docs"),
    (["docs/image.png", "src/example.py"], "fast"),
    (None, "fast"),
])
def test_pick_level(files, expected):
    assert verify.pick_level(files) == expected


@pytest.mark.parametrize(("files", "expected"), [
    ([f"{GUARD}nested/example.py", f"{GUARD}again.py"], [TICKET, FUNCTION]),
    (["src/other.py"], [FUNCTION]),
    ([GATE, FORMATS], [FUNCTION, GATE]),
    ([PANEL_TICKET, "src/guarded_elsewhere.py", "docs/README.md"], []),
    ([], []),
    (None, [TICKET, FUNCTION, GATE]),
])
def test_heavy_for(files, expected, example_tiers):
    assert verify.heavy_for(files) == expected


def test_a_core_file_no_heavy_test_guards_brings_in_every_heavy_test(example_tiers, monkeypatch):
    # A card's merge check runs only the guarded heavy tests, so a module tests/tiers.py forgot must not hide there.
    monkeypatch.setattr(verify, "HEAVY", {**verify.HEAVY, TICKET: (GUARD, "src/asrp_core/build.py")})
    assert verify.unguarded(["src/asrp_core/build.py", "docs/README.md"]) == []
    assert verify.heavy_for(["src/asrp_core/build.py"]) == [TICKET]
    assert verify.unguarded(["src/asrp_core/new_module.py", "src/other.py"]) == ["src/asrp_core/new_module.py"]
    assert verify.heavy_for(["src/asrp_core/new_module.py"]) == [TICKET, FUNCTION, GATE]
    assert verify.heavy_for(["tools/new_tool.py"]) == []  # only the core is held to this


@pytest.mark.parametrize(("files", "expected"), [
    ([ADDON_CHANGE], True),
    (["src/playback/nested/example.py"], True),
    (["blender_addon_backup/example.py", "src/unrelated.py"], False),
    ([], False),
    (None, True),
])
def test_needs_bridge(files, expected, example_tiers):
    assert verify.needs_bridge(files) is expected


def repo_argument(argument):
    path, separator, name = str(argument).partition("::")
    relative = Path(path).as_posix().removeprefix(f"{REPO.as_posix()}/")
    return relative + separator + name


def assert_checks(steps):
    (_, lint, _), (_, lab, _) = steps[:2]
    assert any(Path(part).stem == "ruff" for part in lint[:-2]) and lint[-2:] == ["check", "."]
    assert "tools/check_no_lab_files.py" in map(repo_argument, lab)


def assert_pytest(step, targets, env):
    _, cmd, actual_env = step
    pytest_at = next((index for index, part in enumerate(cmd) if Path(part).stem == "pytest"), None)
    assert pytest_at is not None, cmd
    args = iter(cmd[pytest_at + 1:])
    paths = []
    for part in args:
        assert part.split("=", 1)[0] not in {"-k", "-m", "--deselect", "--ignore", "--ignore-glob"}
        if part in {"-p", "-o", "-c", "--override-ini", "--rootdir", "--maxfail", "--tb", "-r"}:
            next(args)
        elif not part.startswith("-"):
            paths.append(repo_argument(part))
    if targets is None:
        assert paths in ([], ["."], ["tests"])
    else:
        assert paths == targets
    assert not {"-k", "-m", "--deselect", "--ignore"}.intersection(part.split("=")[0] for part in args)
    assert actual_env == env


def assert_fast_steps(steps):
    assert len(steps) == 3
    assert_checks(steps)
    assert_pytest(steps[2], None, None)


def assert_smoke_steps(steps, blender):
    (_, manifest, _), (_, addon, _), (_, playback, _) = steps
    assert [manifest[0], addon[0], playback[0]] == [blender] * 3
    assert "extension" in manifest and manifest[manifest.index("extension") + 1] == "validate"
    assert "tools/check_blender_addon.py" in map(repo_argument, addon)
    assert "tools/check_playback.py" in map(repo_argument, playback)


def assert_no_panel(steps):
    paths = {repo_argument(part).split("::", 1)[0] for _, cmd, _ in steps for part in cmd}
    assert paths.isdisjoint({PANEL_TICKET, PANEL_OTHER, *PANEL_SCRIPTS})


def test_level_names_aliases_and_budgets():
    assert verify.LEVELS == ("docs", "fast", "merge", "release", "panel")
    assert verify.ALIASES == {"core": "fast", "full": "release"}
    assert verify.BUDGET_S == {"docs": 30, "fast": 60, "merge": 300, "release": 1800}


def test_docs_plan_runs_only_document_tests(example_tiers):
    steps = verify.plan("docs", ["README.md"], blender=BLENDER)
    assert len(steps) == 3
    assert_checks(steps)
    assert verify.DOC_TESTS and all((REPO / file).is_file() for file in verify.DOC_TESTS)
    assert_pytest(steps[2], verify.DOC_TESTS, None)
    assert_no_panel(steps)


def test_fast_plan_does_not_expand_even_when_heavy_and_bridge_paths_change(example_tiers):
    steps = verify.plan("fast", [f"{GUARD}example.py", ADDON_CHANGE], blender=BLENDER)
    assert_fast_steps(steps)
    assert_no_panel(steps)


def test_merge_with_unrelated_changes_runs_just_fast(example_tiers):
    steps = verify.plan("merge", ["src/unrelated.py"], blender=BLENDER)
    assert steps == verify.plan("fast", ["src/unrelated.py"], blender=BLENDER)
    assert_fast_steps(steps)


def test_merge_with_unknown_changes_runs_selected_heavy_before_smoke(example_tiers):
    steps = verify.plan("merge", None, blender=BLENDER)
    assert_fast_steps(steps[:3])
    assert_pytest(steps[3], [TICKET, FUNCTION, GATE], {"ASRP_SLOW": "1"})
    assert_smoke_steps(steps[4:], BLENDER)
    assert_no_panel(steps)


def shard_paths(cmd):
    """The test files one pytest command of the release level names; selection flags are not allowed."""
    pytest_at = next(index for index, part in enumerate(cmd) if Path(part).stem == "pytest")
    args = iter(cmd[pytest_at + 1:])
    paths = []
    for part in args:
        assert part.split("=", 1)[0] not in {"-k", "-m", "--deselect", "--ignore", "--ignore-glob"}, cmd
        if part in {"-p", "-o", "-c", "--override-ini", "--rootdir", "--maxfail", "--tb", "-r"}:
            next(args)
        elif not part.startswith("-"):
            paths.append(repo_argument(part))
    return paths


def collected_test_files():
    """Independent of verify.py: the files pytest collects from tests/ by its default pattern, minus the panel."""
    return {p.relative_to(REPO).as_posix() for p in (REPO / "tests").glob("test_*.py")} - {PANEL_TICKET, PANEL_OTHER}


def test_release_plan_runs_heavy_files_two_wide_then_the_rest_three_wide_then_doctor_and_smoke(example_tiers):
    steps = verify.plan("release", [], blender=BLENDER)
    assert_checks(steps)
    env = {"ASRP_SLOW": "1", "ASRP_HEAVY": "1"}
    (_, heavy, heavy_env), (_, rest, rest_env) = steps[2:4]
    assert heavy_env == env and rest_env == env
    assert len(heavy) == 2 and len(rest) == 3
    assert all(shard_paths(cmd) for cmd in heavy + rest), "an empty command would run the whole suite"
    named_heavy = [path for cmd in heavy for path in shard_paths(cmd)]
    named_rest = [path for cmd in rest for path in shard_paths(cmd)]
    named = named_heavy + named_rest
    assert len(named) == len(set(named)), "a file runs twice"
    assert set(named) == collected_test_files() and len(named) > 50
    assert set(named_heavy) == set(verify.tiers.RESOURCE_HEAVY) - {PANEL_TICKET, PANEL_OTHER}
    _, doctor, _ = steps[4]
    assert "doctor" in doctor and any(Path(part).stem == "asrp" or part == "asrp_core.cli" for part in doctor)
    assert_smoke_steps(steps[5:], BLENDER)
    assert_no_panel(steps)


def test_the_files_that_start_real_lip_solves_or_blender_are_registered_as_resource_heavy():
    heavy = set(verify.tiers.RESOURCE_HEAVY)
    assert all((REPO / path).is_file() for path in heavy), heavy
    assert {"tests/test_t46_real.py", "tests/test_baseline.py", "tests/test_prototype.py",
            "tests/test_c02_attach.py", "tests/test_ziva_comparison_report.py"} <= heavy
    assert heavy.isdisjoint(verify.tiers.PANEL)


def test_release_shards_put_the_longest_first_on_the_least_loaded_process():
    files = ["a", "b", "c", "d", "e", "f"]
    seconds = {"a": 100, "b": 60, "c": 50, "d": 40, "e": 30}  # f is not listed: one second
    # a 100 | b 60 | c 50; d joins c (90), e joins b (90); f goes to the first of the two at 90
    assert verify.release_shards(files, seconds, 3) == [["a"], ["b", "e", "f"], ["c", "d"]]
    assert verify.release_shards(["a", "b"], seconds, 3) == [["a"], ["b"]]  # never an empty command
    assert verify.release_shards([], seconds, 2) == []


class FakeProcess:
    codes: list[int] = []

    def __init__(self, cmd, stdout=None, **kwargs):
        self.code = FakeProcess.codes.pop(0)
        stdout.write(f"output of {cmd[-1]}\n".encode())

    def wait(self):
        return self.code

    def poll(self):
        return self.code

    def kill(self):
        pass


def test_a_failing_process_fails_its_step_by_number_after_every_output_is_shown(monkeypatch, capsys):
    monkeypatch.setattr(verify.subprocess, "Popen", FakeProcess)
    cmds = [["pytest", f"tests/test_{n}.py"] for n in "abc"]
    FakeProcess.codes = [0, 1, 0]
    with pytest.raises(SystemExit) as failure:
        verify.step("tests, the rest", cmds)
    assert "tests, the rest" in str(failure.value) and "process 2 of 3" in str(failure.value)
    out = capsys.readouterr().out
    assert all(f"output of tests/test_{n}.py" in out for n in "abc")
    FakeProcess.codes = [0, 0, 0]
    verify.step("tests, the rest", cmds)  # every process passed: no exit


def test_panel_plan_runs_its_test_files_and_every_panel_script(example_tiers):
    steps = verify.plan("panel", [], blender=BLENDER)
    assert_checks(steps)
    assert_pytest(steps[2], [PANEL_TICKET, PANEL_OTHER], None)
    assert len(steps[3:]) == len(PANEL_SCRIPTS)
    for (_, cmd, _), script in zip(steps[3:], PANEL_SCRIPTS, strict=True):
        assert cmd[0] == BLENDER and script in map(repo_argument, cmd)


@pytest.mark.parametrize(("argv", "level", "files"), [
    (["--level", "auto"], "docs", ["README.md"]),
    (["--level", "auto"], "fast", None),
    (["--level", "core"], "fast", [ADDON_CHANGE]),
    (["--level", "full"], "release", []),
])
def test_main_dispatches_auto_and_aliases_in_plan_order(argv, level, files, example_tiers, monkeypatch, recorded_steps):
    monkeypatch.setattr(verify, "changed_files", lambda: files)
    reported = []
    monkeypatch.setattr(verify, "report_added_lines", lambda: reported.append(True))
    verify.main(argv)
    assert recorded_steps == verify.plan(level, files)
    assert bool(reported) == (level != "docs")  # each slice ends with fast, so the line ratio is printed there


@pytest.mark.parametrize("argv", [["--level", "unknown"], ["--level"], ["--level", "fast", "extra"], ["merge"]])
def test_main_rejects_invalid_arguments(argv, recorded_steps, capsys):
    with pytest.raises(SystemExit) as failure:
        verify.main(argv)
    output = capsys.readouterr()
    assert failure.value.code not in (None, 0)
    assert "usage" in f"{failure.value.code} {output.out} {output.err}".lower()
    assert recorded_steps == []


def test_main_stops_at_the_first_failing_step(example_tiers, monkeypatch):
    monkeypatch.setattr(verify, "changed_files", lambda: [])
    monkeypatch.setattr(verify, "report_added_lines", lambda: None)
    calls = []

    def run(cmd, *args, **kwargs):
        calls.append(cmd)
        return subprocess.CompletedProcess(cmd, 0 if len(calls) == 1 else 1)

    monkeypatch.setattr(verify.subprocess, "run", run)
    with pytest.raises(SystemExit) as failure:
        verify.main(["--level", "fast"])
    assert failure.value.code not in (None, 0)
    assert calls == [cmd for _, cmd, _ in verify.plan("fast", [])[:2]]
