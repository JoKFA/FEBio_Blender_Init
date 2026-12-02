"""tools/verify.py is the definition of done, so it must run the real-lip tests (audit item 15)."""

import importlib.util
from pathlib import Path
from types import SimpleNamespace

REPO = Path(__file__).resolve().parents[1]


def load_verify(changed=()):
    """The gate, with the list of changed files fixed so that its steps do not depend on this checkout's git state."""
    spec = importlib.util.spec_from_file_location("verify_tool", REPO / "tools" / "verify.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module.changed_files = lambda: list(changed)
    return module


def test_the_verify_gate_runs_the_test_suite_with_the_slow_real_lip_tests_switched_on(monkeypatch):
    verify = load_verify()
    seen = []
    monkeypatch.setattr(verify, "step", lambda name, cmd, extra_env=None: seen.append((name, cmd, extra_env)))
    monkeypatch.setattr(verify, "locate", lambda *a, **k: SimpleNamespace(path=Path("blender.exe"), how=""))
    verify.main()
    [(name, cmd, env)] = [s for s in seen if s[0] == "tests"]
    assert env == {"ASRP_SLOW": "1"} and "pytest" in cmd
    assert all(s[2] is None for s in seen if s[0] != "tests")  # and nothing else gets it


def test_the_verify_gate_starts_with_the_ruff_lint_check(monkeypatch):
    verify = load_verify()
    seen = []
    monkeypatch.setattr(verify, "step", lambda name, cmd, extra_env=None: seen.append((name, cmd)))
    monkeypatch.setattr(verify, "locate", lambda *a, **k: SimpleNamespace(path=Path("blender.exe"), how=""))
    verify.main()
    name, cmd = seen[0]
    assert name == "lint" and cmd[1:] == ["-m", "ruff", "check", "."]


def test_step_passes_the_extra_environment_to_the_child(monkeypatch):
    verify = load_verify()
    captured = {}

    def fake_run(cmd, cwd, env):
        captured["env"] = env
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(verify.subprocess, "run", fake_run)
    verify.step("x", ["true"], {"ASRP_SLOW": "1"})
    assert captured["env"]["ASRP_SLOW"] == "1"


def test_the_verify_gate_checks_that_no_lab_or_vendor_file_is_tracked(monkeypatch):
    verify = load_verify()
    seen = []
    monkeypatch.setattr(verify, "step", lambda name, cmd, extra_env=None: seen.append((name, cmd)))
    monkeypatch.setattr(verify, "locate", lambda *a, **k: SimpleNamespace(path=Path("blender.exe"), how=""))
    verify.main()
    assert [cmd[-1] for name, cmd in seen if name == "no lab or vendor files in git"] == [
        str(REPO / "tools" / "check_no_lab_files.py")]


def run_level(monkeypatch, level):
    verify = load_verify()
    seen = []
    monkeypatch.setattr(verify, "step", lambda name, cmd, extra_env=None: seen.append((name, cmd, extra_env)))
    monkeypatch.setattr(verify, "locate", lambda *a, **k: SimpleNamespace(path=Path("blender.exe"), how=""))
    verify.main(["--level", level])
    return verify, seen


def test_the_docs_level_runs_lint_the_guard_and_only_the_document_tests(monkeypatch):
    verify, seen = run_level(monkeypatch, "docs")
    assert [name for name, _, _ in seen] == ["lint", "no lab or vendor files in git", "tests"]
    name, cmd, env = seen[-1]
    assert cmd[-len(verify.DOC_TESTS):] == verify.DOC_TESTS and env is None
    assert all((REPO / path).is_file() for path in verify.DOC_TESTS)


def test_the_core_level_runs_the_whole_suite_without_the_slow_switch_and_without_blender(monkeypatch):
    _, seen = run_level(monkeypatch, "core")
    assert [name for name, _, _ in seen] == ["lint", "no lab or vendor files in git", "tests"]
    assert seen[-1][2] is None and not any(str(part).startswith("tests/") for part in seen[-1][1])


def test_the_full_level_is_what_no_argument_gives(monkeypatch):
    _, full = run_level(monkeypatch, "full")
    verify = load_verify()
    plain = []
    monkeypatch.setattr(verify, "step", lambda name, cmd, extra_env=None: plain.append((name, cmd, extra_env)))
    monkeypatch.setattr(verify, "locate", lambda *a, **k: SimpleNamespace(path=Path("blender.exe"), how=""))
    verify.main()
    assert plain == full and len(full) == 8 and full[2][2] == {"ASRP_SLOW": "1"}


def test_auto_picks_the_level_from_the_changed_files():
    verify = load_verify()
    assert verify.pick_level(["docs/09-roadmap-and-tasks.md", "README.md"]) == "docs"
    assert verify.pick_level(["docs/09-roadmap-and-tasks.md", "src/asrp_core/skinning.py"]) == "core"
    assert verify.pick_level(["tools/verify.py"]) == "core"
    assert verify.pick_level(["docs/06-ui.md", "blender_addon/asrp_blender/__init__.py"]) == "full"
    assert verify.pick_level([]) == "full"


# --- the ticket tests of card T-44 are outside the everyday suite (tests/conftest.py) -----------------------------

def test_a_changed_path_brings_the_ticket_tests_that_guard_it():
    verify = load_verify()
    store = verify.ticket_tests(["src/asrp_core/revision_store.py"])
    assert {"tests/test_c02_import.py", "tests/test_c02_publish_kill.py"} <= set(store)
    assert "tests/test_c02_open_view.py" not in store  # the add-on did not change
    assert "tests/test_c02_open_view.py" in verify.ticket_tests(["blender_addon/asrp_blender/asset.py"])
    assert verify.ticket_tests(["docs/06-ui.md", "src/asrp_core/skinning.py"]) == []
    assert verify.ticket_tests(["tests/test_c02_bundle.py"]) == ["tests/test_c02_bundle.py"]  # a changed test file
    assert all(test.startswith("tests/test_c02_") for test in verify.TICKET_TESTS)


def test_a_ticket_test_file_that_does_not_exist_is_not_picked():
    verify = load_verify()
    verify.TICKET_TESTS = {"tests/test_c02_not_written_yet.py": ("src/",)}
    assert verify.ticket_tests(["src/asrp_core/cli.py"]) == []


def test_the_gate_runs_the_ticket_tests_of_changed_code_as_their_own_step(monkeypatch):
    for level, switch in (("core", None), ("full", {"ASRP_SLOW": "1"})):
        verify = load_verify(changed=["src/asrp_core/scene_view.py"])
        seen = []
        monkeypatch.setattr(verify, "step", lambda name, cmd, extra_env=None, seen=seen: seen.append((name, cmd, extra_env)))
        monkeypatch.setattr(verify, "locate", lambda *a, **k: SimpleNamespace(path=Path("blender.exe"), how=""))
        monkeypatch.delenv("ASRP_C02", raising=False)
        verify.main(["--level", level])
        names = [name for name, _, _ in seen]
        at = names.index("ticket tests of the changed code")
        assert names[at - 1] == "tests" and seen[at - 1][2] == switch
        assert "tests/test_c02_scene_view.py" in seen[at][1] and "tests/test_c02_open_view.py" in seen[at][1]


def run_pytest(*args, env=None):
    import os
    import subprocess
    import sys
    done = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", *args], cwd=REPO,
                          capture_output=True, text=True, encoding="utf-8",
                          env={**{k: v for k, v in os.environ.items() if k != "ASRP_C02"}, **(env or {})})
    return done.stdout.strip().splitlines()[-1]


def test_a_ticket_test_is_skipped_in_the_suite_and_runs_when_named_or_switched_on():
    one = "test_C02_the_windows_name_lists_are_what_they_claim"  # a ticket test that needs no child process
    assert "1 skipped" in run_pytest("tests", "-k", one)
    assert "1 passed" in run_pytest("tests/test_c02_bundle.py", "-k", one)
    assert "1 passed" in run_pytest(f"tests/test_c02_bundle.py::{one}")
    assert "1 passed" in run_pytest("tests", "-k", one, env={"ASRP_C02": "1"})
