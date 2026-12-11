"""T-43: sealed lips baselines and the independent comparator, tools/baseline.py (docs/tasks/T-43.md, ADR-48).

What it tests now: (1) the tool's independence: `tools/baseline.py` imports nothing from `asrp_core` (the judge must not
share code with what it judges), and the import scan that decides that is itself shown to catch every way in; (2) that
`tools/local_paths.py` finds the sealed baselines and their frozen v2 inputs from the environment, the paths file or not at
all; (3) C01, the only test that runs the tool's command line (`python tools/baseline.py check | compare --pair`) and the
plain `asrp run` as a command. The former synthetic box scene is gone with v1.

Test C01 (`uv run pytest -s -k C01`): the three real samples sealed on this machine (tools/local_paths.baselines()), rerun
from their frozen v2 input (tools/local_paths.baselines_v2()) with a plain `asrp run` and judged against the seal; without
them C01 is NOT VERIFIED. Expected numbers come from the seal, never from the tool's own output.
"""

import ast
import json
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import uuid
from pathlib import Path

import pytest

from asrp_core.doctor import febio_exe

REPO = Path(__file__).resolve().parents[1]
TOOL = REPO / "tools" / "baseline.py"
REAL_LABELS = ("lips-ours", "lips-ziva-soft", "lips-material-only")  # fixed by the batch contract

try:
    febio_exe()
    HAVE_FEBIO = True
except FileNotFoundError:
    HAVE_FEBIO = False
needs_febio = pytest.mark.skipif(not HAVE_FEBIO, reason="FEBio not installed")


def tool(*args, cwd: Path, env: dict | None = None) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, str(TOOL), *map(str, args)], cwd=cwd, capture_output=True, text=True,
                          encoding="utf-8", errors="replace", timeout=3600, env=env)


def said(proc: subprocess.CompletedProcess) -> str:
    return (proc.stdout or "") + (proc.stderr or "")


def compare(label_dir: Path, run_dir: Path, work: Path, *extra) -> tuple[subprocess.CompletedProcess, dict]:
    work.mkdir(parents=True, exist_ok=True)
    report = work / f"report_{uuid.uuid4().hex[:8]}.json"
    proc = tool("compare", label_dir, run_dir, "--report", report, *extra, cwd=work)
    assert report.is_file(), f"compare wrote no report (exit {proc.returncode}):\n{said(proc)}"
    return proc, json.loads(report.read_text(encoding="utf-8"))


# --- reading results without the code under test ------------------------------------------------------------

PC2_HEAD = struct.calcsize("<12siiffi")  # 'POINTCACHE2\0', version, points, start, rate, samples: 32 bytes


# --- the independence rule and local_paths.baselines() (no FEBio needed) ---------------------------------------


def asrp_core_imports(source: str) -> list[str]:
    """Imports of asrp_core in a module's source: import / from-import statements and import calls by name."""
    found = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            found += [a.name for a in node.names if a.name.split(".")[0] == "asrp_core"]
        elif isinstance(node, ast.ImportFrom) and node.module and node.module.split(".")[0] == "asrp_core":
            found.append(node.module)
        elif isinstance(node, ast.Call) and node.args and isinstance(node.args[0], ast.Constant) \
                and isinstance(node.args[0].value, str) and node.args[0].value.split(".")[0] == "asrp_core":
            found.append(node.args[0].value)  # __import__("asrp_core..."), importlib.import_module("asrp_core...")
    return found


def local_tool_imports(source: str) -> set[str]:
    """Modules this source imports that are files in tools/ (they run in the same process, so they count too)."""
    names = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            names |= {a.name.split(".")[0] for a in node.names}
        elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
            names.add(node.module.split(".")[0])
    return {n for n in names if (REPO / "tools" / f"{n}.py").is_file()}


def test_the_import_scan_catches_every_way_in():
    assert asrp_core_imports("from asrp_core import run") == ["asrp_core"]
    assert asrp_core_imports("import asrp_core.playback as p") == ["asrp_core.playback"]
    assert asrp_core_imports("import importlib\nm = importlib.import_module('asrp_core.run')") == ["asrp_core.run"]
    assert asrp_core_imports("x = __import__('asrp_core')") == ["asrp_core"]
    assert asrp_core_imports("import json, subprocess\nfrom pathlib import Path") == []
    assert local_tool_imports("import local_paths, json") == {"local_paths"}


def test_baseline_tool_imports_nothing_from_asrp_core():
    """The judge of later migrations must not share code with what it judges (batch contract, T-43 interface)."""
    assert TOOL.is_file(), "tools/baseline.py does not exist"
    seen, todo = set(), [TOOL]
    while todo:
        path = todo.pop()
        if path in seen:
            continue
        seen.add(path)
        source = path.read_text(encoding="utf-8")
        assert asrp_core_imports(source) == [], f"{path.name} imports asrp_core"
        todo += [REPO / "tools" / f"{n}.py" for n in local_tool_imports(source)]
    # And at run time: loading the module brings no asrp_core module into the process.
    code = ("import importlib.util, sys\n"
            f"sys.path.insert(0, {str(REPO / 'tools')!r})\n"
            f"spec = importlib.util.spec_from_file_location('baseline_under_test', {str(TOOL)!r})\n"
            "module = importlib.util.module_from_spec(spec)\n"
            "spec.loader.exec_module(module)\n"
            "print(sorted(m for m in sys.modules if m.split('.')[0] == 'asrp_core'))\n")
    proc = subprocess.run([sys.executable, "-I", "-c", code], capture_output=True, text=True, encoding="utf-8",
                          timeout=120)
    assert proc.returncode == 0, said(proc)
    assert proc.stdout.strip().splitlines()[-1] == "[]", proc.stdout


def baselines_in_a_copy(tmp_path: Path, paths_json: dict | None, env_value: str | None):
    """tools/local_paths.py copied into a fake checkout with its own .local/paths.json; baselines() asked there."""
    fake = tmp_path / "checkout"
    (fake / "tools").mkdir(parents=True)
    shutil.copy2(REPO / "tools" / "local_paths.py", fake / "tools" / "local_paths.py")
    if paths_json is not None:
        (fake / ".local").mkdir()
        (fake / ".local" / "paths.json").write_text(json.dumps(paths_json), encoding="utf-8")
    env = {k: v for k, v in os.environ.items() if k != "ASRP_BASELINES"}
    if env_value is not None:
        env["ASRP_BASELINES"] = env_value
    code = (f"import json, sys\nsys.path.insert(0, {str(fake / 'tools')!r})\nimport local_paths\n"
            "b = local_paths.baselines()\nprint(json.dumps(None if b is None else str(b)))\n")
    proc = subprocess.run([sys.executable, "-I", "-c", code], capture_output=True, text=True, encoding="utf-8",
                          env=env, timeout=120)
    assert proc.returncode == 0, said(proc)
    value = json.loads(proc.stdout.strip().splitlines()[-1])
    return None if value is None else Path(value)


def test_local_paths_baselines_from_the_environment_the_paths_file_or_unknown(tmp_path):
    env_store, file_store = str(tmp_path / "from_env"), str(tmp_path / "from_file")
    assert baselines_in_a_copy(tmp_path / "a", {"baselines": file_store}, env_store) == Path(env_store)
    assert baselines_in_a_copy(tmp_path / "b", {"baselines": file_store}, None) == Path(file_store)
    assert baselines_in_a_copy(tmp_path / "c", {"lab_data": file_store}, None) is None
    assert baselines_in_a_copy(tmp_path / "d", None, None) is None


# --- the generated solver input (ruling "Given inputs and generated solver input are different things") ----------

SAME_WORDS, CHANGED_WORDS = ("same", "identical", "equal", "match", "unchanged"), ("changed", "differ", "modified")


# --- round 2 rulings A1-A5 (E:\audit review rulings, section T-43) --------------------------------------------


# --- C01 -------------------------------------------------------------------------------------------------


def c01(label: Path, frozen: Path, work: Path, request) -> None:
    """check the seal; a fresh plain `asrp run` of the frozen v2 input (its store copied, its segment, the legacy-v1
    profile, one thread); then `compare --pair` against the seal. Prints what the card's 正向验收 lists."""
    print(f"\n=== C01 {label.name} ===")
    work.mkdir(parents=True, exist_ok=True)
    checked = tool("check", label, cwd=work)
    print(f"check exit {checked.returncode}: {said(checked).strip()}")
    assert checked.returncode == 0
    pair = json.loads((frozen / "pair.json").read_bytes())
    store = work / "store"
    shutil.copytree(frozen / "store", store)  # the frozen store is read-only
    runs = Path(tempfile.mkdtemp(prefix="c01_"))  # short: 2.9 refuses a session folder longer than 100 characters,
    request.addfinalizer(lambda: shutil.rmtree(runs, ignore_errors=True))  # which pytest's own tmp_path can exceed
    proc_run = subprocess.run([sys.executable, "-B", "-m", "asrp_core.cli", "run", pair["revision"],
                               str(frozen / "segment.json"), "--store", str(store), "--expect-store-id",
                               pair["store_id"], "--profile", "legacy-v1", "--runs-dir", str(runs),
                               "--threads", "1"], cwd=work, capture_output=True, text=True, encoding="utf-8",
                              errors="replace")
    assert proc_run.returncode == 0, said(proc_run)
    out = json.loads(proc_run.stdout)
    live = Path(out["results"]) if Path(out["results"]).is_absolute() else Path(out["session"]) / out["results"]
    print(f"run        exit {proc_run.returncode}, session {out['session_id']}, state {out['state_id']}")
    proc, report = compare(label, live, work, "--pair", frozen / "pair.json")
    print(proc.stdout.strip())
    assert proc.returncode == 0 and report["passed"] is True
    for verdict in ("identity", "drive", "environment", "geometry"):
        assert report[verdict]["passed"] is True


@pytest.mark.parametrize("name", REAL_LABELS)
def test_C01_real_lips_baselines(tmp_path, name, request):
    import local_paths

    store, frozen = local_paths.baselines(), local_paths.baselines_v2()
    if store is None or not (Path(store) / name / "baseline.json").is_file():
        pytest.skip(f"NOT VERIFIED: sealed baseline {name} not on this machine; " + local_paths.HOW_TO_SET)
    if frozen is None or not (Path(frozen) / name / "pair.json").is_file():
        pytest.skip(f"NOT VERIFIED: the frozen v2 input of {name} not on this machine; " + local_paths.HOW_TO_SET)
    if not HAVE_FEBIO:
        pytest.skip("NOT VERIFIED: FEBio not installed")
    c01(Path(store) / name, Path(frozen) / name, tmp_path / name, request)
