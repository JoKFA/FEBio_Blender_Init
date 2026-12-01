"""T-43: sealed lips baselines and the independent comparator, tools/baseline.py (docs/tasks/T-43.md, ADR-48).

Every test goes through the tool's command line (`python tools/baseline.py capture | check | compare`) and through
`asrp run` as a command. The synthetic scene is a small box built here (no lab data): a hard group on the fixed
skull, a spring group in N/mm on a turning plate, and a landmark layer, so a run has a physics layer, a final layer
and both PC2 caches, like the lab's lips scenes. Expected numbers come from inputs constructed here (a value put in
on purpose, rows swapped on purpose), never from the tool's own output.

Test C01 (`uv run pytest -s -k C01`): the synthetic sample through the same steps C01 takes on the real ones, and
the three real samples sealed on this machine (tools/local_paths.baselines()); without them C01's real part is
NOT VERIFIED.
"""

import ast
import dataclasses
import hashlib
import json
import os
import re
import shutil
import struct
import subprocess
import sys
import uuid
from pathlib import Path

import cube_scene as cs
import numpy as np
import pytest

from asrp_core import scene as scene_module
from asrp_core import skinning, tetmesh, trajectory
from asrp_core.doctor import febio_exe

REPO = Path(__file__).resolve().parents[1]
TOOL = REPO / "tools" / "baseline.py"
LABEL = "lab-box"
REAL_LABELS = ("lips-ours", "lips-ziva-soft", "lips-material-only")  # fixed by the batch contract

try:
    febio_exe()
    HAVE_FEBIO = True
except FileNotFoundError:
    HAVE_FEBIO = False
needs_febio = pytest.mark.skipif(not HAVE_FEBIO, reason="FEBio not installed")

PIVOT, AXIS = (5.0, -10.0, 10.0), (1.0, 0.0, 0.0)  # cube_scene's plate hinge
NAMES = ["lm_a", "lm_b"]
FRAMES = 8
SPRING_K = 0.37  # N/mm, the "bottom" spring group's stored stiffness
SPRING_K_CHANGED = 0.61
E_MPA = 0.015  # cube_scene's default tissue modulus
E_MPA_CHANGED = 0.021


# --- the synthetic scene ------------------------------------------------------------------------------------


def at_z(z):
    return lambda v: [i for i, p in enumerate(v) if abs(p[2] - z) < 1e-9]


def lip_box(folder: Path, *, k=SPRING_K, E=E_MPA, cells=(3, 3, 3), frames=FRAMES,
            landmarks=True) -> tuple[Path, Path, int]:
    """A box held on the skull at the top, on springs (k N/mm) to a turning plate at the bottom, with two landmarks
    that move (unless landmarks=False: then no final layer): scene.json, motion.json and its display vertex count."""
    c = cs.write(folder, cells=cells, E=E, hinge=(PIVOT, AXIS), attachments=[
        ("top", "skull", "hard", None, at_z(10.0)), ("bottom", "plate", "spring", k, at_z(0.0))])
    v = len(c["display"])
    if not landmarks:
        return c["scene"], cs.motion(folder, cs.turn(frames, 6, -0.1, PIVOT, AXIS)), v
    w = np.random.default_rng(3).uniform(0.1, 1.0, size=(v, len(NAMES)))
    w /= w.sum(axis=1, keepdims=True)
    eye = np.eye(4).ravel().tolist()
    skin = {"format": skinning.FORMAT, "units": "mm", "axes": "test", "convention": "column vectors, row by row",
            "mesh": "tissue", "names": NAMES, "rest_world": [eye] * 2, "bind_pre": [eye] * 2, "geom": eye,
            "weights": [[[j, float(w[i, j])] for j in range(len(NAMES))] for i in range(v)]}
    (folder / "skin_mm.json").write_text(json.dumps(skin), encoding="utf-8", newline="\n")
    s = scene_module.load(c["scene"])
    ref = scene_module.FileRef("skin_mm.json", tetmesh.file_sha256(folder / "skin_mm.json"))
    scene_module.write(c["scene"], dataclasses.replace(s, landmarks=scene_module.Landmarks(NAMES, [[0.0] * 3] * 2, ref)))
    path = cs.motion(folder, cs.turn(frames, 6, -0.1, PIVOT, AXIS))
    t = trajectory.read(path)
    moves = np.zeros((frames, len(NAMES), 3))
    moves[:, 0, 0] = np.linspace(0.0, 2.0, frames)
    moves[:, 1, 2] = np.linspace(0.0, 1.0, frames)
    trajectory.write(path, dataclasses.replace(t, landmarks={"names": NAMES, "translations_mm": moves.tolist()}))
    return c["scene"], path, v


def input_files(scene_folder: Path) -> list[Path]:
    return sorted(p for p in scene_folder.iterdir() if p.is_file())


# --- running things -----------------------------------------------------------------------------------------


def tool(*args, cwd: Path, env: dict | None = None) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, str(TOOL), *map(str, args)], cwd=cwd, capture_output=True, text=True,
                          encoding="utf-8", errors="replace", timeout=3600, env=env)


def said(proc: subprocess.CompletedProcess) -> str:
    return (proc.stdout or "") + (proc.stderr or "")


def asrp_run(scene: Path, motion: Path, runs_dir: Path) -> tuple[subprocess.CompletedProcess, Path | None]:
    """The official entry, `asrp run <scene> <motion> --threads 1`, into a runs folder of its own."""
    proc = subprocess.run([sys.executable, "-m", "asrp_core.cli", "run", str(scene), str(motion), "--threads", "1",
                           "--runs-dir", str(runs_dir)], cwd=runs_dir.parent, capture_output=True, text=True,
                          encoding="utf-8", errors="replace", timeout=3600)
    folders = sorted(runs_dir.iterdir()) if runs_dir.is_dir() else []
    assert len(folders) <= 1, folders
    return proc, (folders[0] if folders else None)


def compare(label_dir: Path, run_dir: Path, work: Path, *extra) -> tuple[subprocess.CompletedProcess, dict]:
    work.mkdir(parents=True, exist_ok=True)
    report = work / f"report_{uuid.uuid4().hex[:8]}.json"
    proc = tool("compare", label_dir, run_dir, "--report", report, *extra, cwd=work)
    assert report.is_file(), f"compare wrote no report (exit {proc.returncode}):\n{said(proc)}"
    return proc, json.loads(report.read_text(encoding="utf-8"))


def copy_run(run_dir: Path, where: Path) -> Path:
    shutil.copytree(run_dir, where)
    return where


# --- reading results without the code under test ------------------------------------------------------------

PC2_HEAD = struct.calcsize("<12siiffi")  # 'POINTCACHE2\0', version, points, start, rate, samples: 32 bytes


def read_pc2(path: Path) -> np.ndarray:
    raw = path.read_bytes()
    magic, version, points, _start, _rate, samples = struct.unpack("<12siiffi", raw[:PC2_HEAD])
    assert magic == b"POINTCACHE2\0" and version == 1
    return np.frombuffer(raw, dtype="<f4", offset=PC2_HEAD).reshape(samples, points, 3)


def layer(run_dir: Path, name: str) -> np.ndarray:
    return np.load(run_dir / name / "display.npy", allow_pickle=False)


def sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def leaves(obj, path=()):
    """Every (key path, value) at the leaves of a JSON value."""
    if isinstance(obj, dict):
        for k, v in obj.items():
            yield from leaves(v, (*path, str(k)))
    elif isinstance(obj, list):
        for i, v in enumerate(obj):
            yield from leaves(v, (*path, i))
    else:
        yield path, obj


def last_key(path) -> str:
    keys = [k for k in path if isinstance(k, str)]
    return keys[-1].lower() if keys else ""


def is_number(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def mentions_number(obj, value: float, tol: float = 1e-12) -> bool:
    """value appears as a number at a leaf, or written inside a string."""
    for _, v in leaves(obj):
        if is_number(v) and abs(v - value) <= tol:
            return True
        if isinstance(v, str) and repr(value) in v:
            return True
    return False


def keyed(obj, key_parts: tuple[str, ...], want) -> bool:
    """A leaf whose own key contains one of key_parts and whose value is `want` (a number, or one of a tuple)."""
    wants = want if isinstance(want, tuple) else (want,)
    return any(any(p in last_key(path) for p in key_parts) and any(v == w and type(v) is not bool for w in wants)
               for path, v in leaves(obj))


def names_layer(obj, name: str) -> bool:
    return any("layer" in last_key(path) and isinstance(v, str) and name in v for path, v in leaves(obj))


def component(c: int) -> tuple:
    return c, "xyz"[c], "XYZ"[c]


def test_helpers_read_and_search_what_they_claim(tmp_path):
    """The helpers do real work; a broken one could make a test below pass, so each is checked here."""
    frames = np.arange(2 * 3 * 3, dtype=np.float64).reshape(2, 3, 3) / 7.0
    path = tmp_path / "a.pc2"
    with path.open("wb") as f:  # written by hand from the format, not by asrp_core.playback
        f.write(struct.pack("<12siiffi", b"POINTCACHE2\0", 1, 3, 0.0, 1.0, 2) + frames.astype("<f4").tobytes())
    assert PC2_HEAD == 32 and np.array_equal(read_pc2(path), frames.astype(np.float32))
    report = {"geometry": {"passed": False, "worst": {"layer": "final", "frame": 5, "vertex": 17, "component": "y",
                                                      "difference_mm": 1.5e-9}}, "note": "sealed 0.37, new 0.61"}
    assert keyed(report, ("frame",), 5) and not keyed(report, ("frame",), 4)
    assert keyed(report, ("vert", "row"), 17) and keyed(report, ("component",), component(1))
    assert not keyed(report, ("component",), component(0))
    assert names_layer(report, "final") and not names_layer(report, "physics")
    assert mentions_number(report, 1.5e-9) and mentions_number(report, 0.37) and not mentions_number(report, 0.38)
    assert not keyed({"passed": True}, ("passed",), 1)  # True is not the number 1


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


# --- capture, check, compare on the synthetic scene ---------------------------------------------------------


@pytest.fixture(scope="module")
def sealed(tmp_path_factory):
    """The box captured into a store outside the repository, and a fresh `asrp run --threads 1` of the same inputs."""
    if not HAVE_FEBIO:
        pytest.skip("FEBio not installed")
    root = tmp_path_factory.mktemp("baseline")
    scene, motion, vertices = lip_box(root / "box")
    store = root / "store"
    captured = tool("capture", "--scene", scene, "--motion", motion, "--label", LABEL, "--store", store, cwd=root)
    rerun_proc, rerun = asrp_run(scene, motion, root / "rerun")
    assert rerun_proc.returncode == 0 and rerun is not None, said(rerun_proc)
    return dict(root=root, scene=scene, motion=motion, vertices=vertices, store=store, label=store / LABEL,
                captured=captured, rerun=rerun)


def sealed_ok(s) -> Path:
    assert s["captured"].returncode == 0, f"capture exit {s['captured'].returncode}:\n{said(s['captured'])}"
    assert (s["label"] / "baseline.json").is_file()
    return s["label"]


def find_array(folder: Path, want: np.ndarray) -> Path | None:
    for p in sorted(folder.rglob("*.npy")):
        try:
            a = np.load(p, allow_pickle=False)
        except (OSError, ValueError):
            continue
        if a.shape == want.shape and np.array_equal(a, want):
            return p
    return None


def find_bytes(folder: Path, want: bytes) -> Path | None:
    return next((p for p in sorted(folder.rglob("*")) if p.is_file() and p.read_bytes() == want), None)


def find_pc2(folder: Path, want: np.ndarray) -> Path | None:
    for p in sorted(folder.rglob("*")):
        if p.is_file() and p.read_bytes()[:12] == b"POINTCACHE2\0":
            if np.array_equal(read_pc2(p), want):
                return p
    return find_array(folder, want)


@needs_febio
def test_capture_seals_arrays_inputs_environment_and_digests_and_check_passes(sealed, tmp_path):
    label = sealed_ok(sealed)
    record = json.loads((label / "baseline.json").read_text(encoding="utf-8"))
    rerun = sealed["rerun"]
    physics, final = layer(rerun, "physics"), layer(rerun, "final")
    # The arrays themselves, not only their digests (1 thread: the capture's run equals this rerun bit for bit).
    assert find_array(label, physics) is not None, "physics display array not sealed"
    assert find_array(label, final) is not None, "final display array not sealed"
    for cache in ("playback.pc2", "playback_final.pc2"):
        assert find_pc2(label, read_pc2(rerun / cache)) is not None, f"{cache} not sealed"
    # Every file the run read, sealed as a copy, with its sha256 recorded.
    text = json.dumps(record)
    for f in input_files(sealed["scene"].parent):
        assert find_bytes(label, f.read_bytes()) is not None, f"input {f.name} not sealed"
        assert sha(f) in text, f"no sha256 for input {f.name} in baseline.json"
    # Environment, counts and asrp run's exit code; the expected values come from the rerun's own record.
    prov = json.loads((rerun / "provenance.json").read_text(encoding="utf-8"))
    assert prov["software"]["febio"] in text and prov["software"]["python"] in text
    assert keyed(record, ("thread",), (1, "1"))
    assert keyed(record, ("frame",), FRAMES) and keyed(record, ("vert",), sealed["vertices"])
    assert keyed(record, ("exit",), 0)
    assert physics.shape == (FRAMES, sealed["vertices"], 3)  # the counts asserted above are the run's real ones
    checked = tool("check", label, cwd=tmp_path)
    assert checked.returncode == 0, said(checked)
    # A sealed baseline does not depend on where it lies: a copy elsewhere checks too.
    moved = tmp_path / "elsewhere" / LABEL
    shutil.copytree(label, moved)
    assert tool("check", moved, cwd=tmp_path).returncode == 0


@needs_febio
def test_a_fresh_rerun_at_one_thread_compares_as_passed_and_the_float32_cache_passes_its_own_verdict(sealed, tmp_path):
    label = sealed_ok(sealed)
    rerun = sealed["rerun"]
    # The PC2 is exactly float32 of the float64 layer and yet far more than 1e-9 mm away from it.
    for cache, name in (("playback.pc2", "physics"), ("playback_final.pc2", "final")):
        pc2, ref = read_pc2(rerun / cache), layer(rerun, name)
        assert np.array_equal(pc2, ref.astype(np.float32))
        assert np.abs(pc2.astype(np.float64) - ref).max() > 1e-7
    assert np.abs(layer(rerun, "final") - layer(rerun, "physics")).max() > 0.5  # two different layers

    proc, report = compare(label, rerun, tmp_path)

    assert proc.returncode == 0, said(proc)
    assert report["passed"] is True
    for verdict in ("inputs", "geometry", "pc2"):
        assert report[verdict]["passed"] is True, report[verdict]
        assert verdict in proc.stdout


def scene_copy_with(src_scene: Path, folder: Path, change) -> Path:
    """The scene folder copied, with scene.json rewritten through the scene module by change(scene)."""
    shutil.copytree(src_scene.parent, folder)
    path = folder / "scene.json"
    scene_module.write(path, change(scene_module.load(path)))
    differ = [f.name for f in input_files(folder) if f.read_bytes() != (src_scene.parent / f.name).read_bytes()]
    assert differ == ["scene.json"], differ  # only the one value changed
    return path


def with_spring(s, k):
    atts = [dataclasses.replace(a, stiffness=dataclasses.replace(a.stiffness, value=k)) if a.name == "bottom" else a
            for a in s.attachments]
    return dataclasses.replace(s, attachments=atts)


def with_modulus(s, E):
    tissue = s.soft_tissues[0]
    params = {**tissue.material.params, "E_mpa": dataclasses.replace(tissue.material.params["E_mpa"], value=E)}
    material = dataclasses.replace(tissue.material, params=params)
    return dataclasses.replace(s, soft_tissues=[dataclasses.replace(tissue, material=material)])


@needs_febio
@pytest.mark.parametrize("item, change, old, new, words", [
    ("spring", lambda s: with_spring(s, SPRING_K_CHANGED), SPRING_K, SPRING_K_CHANGED, ("stiffness",)),
    ("modulus", lambda s: with_modulus(s, E_MPA_CHANGED), E_MPA, E_MPA_CHANGED, ("e_mpa",)),
])
def test_a_changed_input_in_effect_fails_the_inputs_verdict_and_is_named_with_both_values(
        sealed, tmp_path, item, change, old, new, words):
    """Card, must-fail case 1 (one stored spring stiffness in N/mm), and the same rule for a material value."""
    label = sealed_ok(sealed)
    scene = scene_copy_with(sealed["scene"], tmp_path / "box", change)
    loaded = scene_module.load(scene)
    got = (next(a for a in loaded.attachments if a.name == "bottom").stiffness.value if item == "spring"
           else loaded.soft_tissues[0].material.params["E_mpa"].value)
    assert got == new
    proc_run, run_dir = asrp_run(scene, tmp_path / "box" / "motion.json", tmp_path / "runs")
    assert proc_run.returncode == 0, said(proc_run)
    # The value is in effect: the shape really changed (measured here, not by the tool).
    assert np.abs(layer(run_dir, "physics") - layer(sealed["rerun"], "physics")).max() > 1e-3

    proc, report = compare(label, run_dir, tmp_path)

    assert proc.returncode != 0 and report["passed"] is False
    assert report["inputs"]["passed"] is False
    found = json.dumps(report["inputs"]).lower()
    assert all(w in found for w in words), report["inputs"]
    if item == "spring":  # which spring: the group's name, or its place in scene.json
        assert "bottom" in found or re.search(r"attachments\W*1\b", found), report["inputs"]
    assert mentions_number(report["inputs"], old) and mentions_number(report["inputs"], new), report["inputs"]
    assert repr(old) in proc.stdout and repr(new) in proc.stdout, proc.stdout
    assert report["geometry"]["passed"] is False


@needs_febio
def test_two_different_vertex_rows_swapped_at_one_frame_fail_the_geometry_verdict(sealed, tmp_path):
    """Card, must-fail case 2: the rows differ, so a swap is visible; frame and vertex are reported."""
    label = sealed_ok(sealed)
    run_dir = copy_run(sealed["rerun"], tmp_path / "run")
    d = layer(run_dir, "physics")
    f = FRAMES - 1
    rest = d[0]
    free = [i for i in range(len(rest)) if 1e-9 < rest[i, 2] < 10.0 - 1e-9]  # held by neither group: carries load
    moved = np.linalg.norm(d[f] - rest, axis=1)
    i = max(free, key=lambda v: moved[v])
    j = min(free, key=lambda v: moved[v])
    assert moved[i] - moved[j] > 0.05  # their displacements differ
    gap = np.abs(d[f, i] - d[f, j])
    assert gap.max() > 1.0  # and so do the rows themselves
    swapped = d.copy()
    swapped[f, [i, j]] = d[f, [j, i]]
    np.save(run_dir / "physics" / "display.npy", swapped)
    back = layer(run_dir, "physics")  # the helper did what it says: one frame, two rows, nothing else
    assert np.array_equal(back[f, i], d[f, j]) and np.array_equal(back[f, j], d[f, i])
    assert np.count_nonzero(np.any(back != d, axis=2)) == 2

    proc, report = compare(label, run_dir, tmp_path)

    assert proc.returncode != 0 and report["passed"] is False
    g = report["geometry"]
    assert g["passed"] is False and report["inputs"]["passed"] is True
    assert names_layer(g, "physics") and keyed(g, ("frame",), f), g
    assert keyed(g, ("vert", "row"), i) or keyed(g, ("vert", "row"), j), g
    assert keyed(g, ("component",), component(int(np.argmax(gap)))), g
    assert mentions_number(g, float(gap.max()), tol=1e-9), g


def big_coordinate(run_dir: Path, name: str, f: int, skip: int = 0) -> tuple[int, int]:
    """A (vertex, component) at frame f whose value is 5..10 mm, where one float32 step is ~5e-7 mm, so a 1e-9 mm
    change leaves the PC2 as it is. skip: take a later one."""
    a = layer(run_dir, name)[f]
    found = [(v, c) for v in range(1, len(a)) for c in (1, 2, 0) if 5.0 < abs(a[v, c]) < 10.0]
    return found[skip]


def perturb(run_dir: Path, name: str, f: int, v: int, c: int, delta: float) -> float:
    path = run_dir / name / "display.npy"
    a = np.load(path, allow_pickle=False)
    b = a.copy()
    b[f, v, c] += delta
    np.save(path, b)
    back = np.load(path, allow_pickle=False)
    assert np.count_nonzero(back != a) == 1
    actual = float(back[f, v, c] - a[f, v, c])
    assert abs(actual - delta) < 1e-14  # float64 near 10 mm resolves 1e-15 mm
    assert np.float32(back[f, v, c]) == np.float32(a[f, v, c])  # the PC2 of this layer is still float32 of it
    return actual


@needs_febio
def test_a_difference_a_little_above_1e9_mm_fails_and_is_located(sealed, tmp_path):
    label = sealed_ok(sealed)
    run_dir = copy_run(sealed["rerun"], tmp_path / "run")
    f = 5
    v, c = big_coordinate(run_dir, "final", f, skip=7)
    actual = perturb(run_dir, "final", f, v, c, 1.5e-9)  # the card's gate is 1e-9 mm (ADR-48)

    proc, report = compare(label, run_dir, tmp_path)

    g = report["geometry"]
    assert proc.returncode != 0 and report["passed"] is False and g["passed"] is False
    assert names_layer(g, "final") and keyed(g, ("frame",), f) and keyed(g, ("vert", "row"), v), g
    assert keyed(g, ("component",), component(c)), g
    assert mentions_number(g, actual, tol=1e-13), g
    assert report["inputs"]["passed"] is True
    # The same difference under a looser gate passes: the gate is the option, not a fixed zero.
    proc, report = compare(label, run_dir, tmp_path, "--tolerance-mm", "1e-6")
    assert report["geometry"]["passed"] is True, report["geometry"]


@needs_febio
def test_a_difference_well_below_1e9_mm_passes(sealed, tmp_path):
    label = sealed_ok(sealed)
    run_dir = copy_run(sealed["rerun"], tmp_path / "run")
    perturb(run_dir, "final", 5, *big_coordinate(run_dir, "final", 5, skip=7), 1e-10)
    perturb(run_dir, "physics", 3, *big_coordinate(run_dir, "physics", 3, skip=11), -1e-10)

    proc, report = compare(label, run_dir, tmp_path)

    assert proc.returncode == 0 and report["passed"] is True, said(proc)
    assert report["geometry"]["passed"] is True


@needs_febio
@pytest.mark.parametrize("cache", ["playback.pc2", "playback_final.pc2"])
def test_one_wrong_float32_in_a_cache_fails_the_pc2_verdict_while_geometry_passes(sealed, tmp_path, cache):
    label = sealed_ok(sealed)
    run_dir = copy_run(sealed["rerun"], tmp_path / "run")
    path = run_dir / cache
    before = read_pc2(path)
    f, v, c = 3, 9, 2
    raw = bytearray(path.read_bytes())
    at = PC2_HEAD + ((f * before.shape[1] + v) * 3 + c) * 4
    (old,) = struct.unpack("<f", raw[at:at + 4])
    raw[at:at + 4] = struct.pack("<f", float(np.nextafter(np.float32(old), np.float32(np.inf))))  # one float32 step
    path.write_bytes(bytes(raw))
    after = read_pc2(path)
    assert np.count_nonzero(after != before) == 1 and after[f, v, c] != before[f, v, c]

    proc, report = compare(label, run_dir, tmp_path)

    assert proc.returncode != 0 and report["passed"] is False
    assert report["pc2"]["passed"] is False
    assert report["geometry"]["passed"] is True and report["inputs"]["passed"] is True
    p = report["pc2"]
    assert cache in json.dumps(p), p
    assert keyed(p, ("frame",), f) and keyed(p, ("vert", "row"), v), p


def near_float32_midpoint(a: np.ndarray) -> tuple[tuple[int, int, int], float]:
    """The coordinate (frame >= 1) closest to a float32 rounding midpoint, and a float64 value just past that
    midpoint: within far less than 1e-9 mm of the original, yet rounding to the other float32 neighbour."""
    best = None
    for idx in np.ndindex(a.shape):
        x = float(a[idx])
        if idx[0] == 0 or x == 0.0:
            continue
        f = np.float32(x)
        for toward in (np.inf, -np.inf):
            mid = (float(f) + float(np.nextafter(f, np.float32(toward)))) / 2  # exact in float64
            if (mid - x) * (1 if toward > 0 else -1) < 0:
                continue  # x is already past this midpoint (it would round the other way)
            if best is None or abs(mid - x) < best[0]:
                best = (abs(mid - x), idx, float(np.nextafter(mid, toward)))
    return best[1], best[2]


def run_crossing_float32(sealed, tmp_path, name: str, cache: str, pc2_follows_run: bool):
    """A copy of the rerun whose float64 layer differs from the sealed one at one coordinate by far less than 1e-9 mm,
    where the two values round to different float32 values. The run's PC2 holds float32 of its own new value
    (pc2_follows_run) or float32 of the sealed value (that is, the cache as it was)."""
    run_dir = copy_run(sealed["rerun"], tmp_path / "run")
    path = run_dir / name / "display.npy"
    a = np.load(path, allow_pickle=False)
    idx, y = near_float32_midpoint(a)
    x = float(a[idx])
    assert abs(y - x) < 1e-10, (x, y)  # well under the 1e-9 mm gate
    assert np.float32(y) != np.float32(x)  # and yet the two round to different float32 values
    b = a.copy()
    b[idx] = y
    np.save(path, b)
    if pc2_follows_run:
        f, v, c = idx
        raw = bytearray((run_dir / cache).read_bytes())
        at = PC2_HEAD + ((f * a.shape[1] + v) * 3 + c) * 4
        raw[at:at + 4] = struct.pack("<f", float(np.float32(y)))
        (run_dir / cache).write_bytes(bytes(raw))
    pc2, own = read_pc2(run_dir / cache), layer(run_dir, name).astype(np.float32)
    sealed_f32 = a.astype(np.float32)
    if pc2_follows_run:
        assert np.array_equal(pc2, own) and np.count_nonzero(pc2 != sealed_f32) == 1
    else:
        assert np.array_equal(pc2, sealed_f32) and np.count_nonzero(pc2 != own) == 1
    return run_dir


@needs_febio
@pytest.mark.parametrize("name, cache", [("physics", "playback.pc2"), ("final", "playback_final.pc2")])
def test_a_cache_that_is_float32_of_its_own_run_passes_where_the_sealed_value_rounds_differently(
        sealed, tmp_path, name, cache):
    """Ruling on the PC2 reference: a cache is judged against float32 of the same run's float64 layer."""
    label = sealed_ok(sealed)
    run_dir = run_crossing_float32(sealed, tmp_path, name, cache, pc2_follows_run=True)

    proc, report = compare(label, run_dir, tmp_path)

    assert report["geometry"]["passed"] is True and report["pc2"]["passed"] is True, report
    assert proc.returncode == 0 and report["passed"] is True, said(proc)


@needs_febio
@pytest.mark.parametrize("name, cache", [("physics", "playback.pc2"), ("final", "playback_final.pc2")])
def test_a_cache_holding_float32_of_the_sealed_value_instead_of_its_own_run_fails_pc2(sealed, tmp_path, name, cache):
    label = sealed_ok(sealed)
    run_dir = run_crossing_float32(sealed, tmp_path, name, cache, pc2_follows_run=False)

    proc, report = compare(label, run_dir, tmp_path)

    assert report["pc2"]["passed"] is False and report["geometry"]["passed"] is True, report
    assert proc.returncode != 0 and report["passed"] is False
    assert cache in json.dumps(report["pc2"]), report["pc2"]


# --- the generated solver input (ruling "Given inputs and generated solver input are different things") ----------

SAME_WORDS, CHANGED_WORDS = ("same", "identical", "equal", "match", "unchanged"), ("changed", "differ", "modified")


def generated_section(report: dict):
    found = [v for k, v in report.items() if "generated" in str(k).lower()]
    assert len(found) == 1, f"expected one 'generated' section in the report, keys {list(report)}"
    return found[0]


def generated_says(section) -> set[bool]:
    """What the section says about the solver input: {True} same, {False} changed; both or neither is unreadable.
    Read from a yes/no under a key that says same or changed, or from a word standing alone as a value."""
    said_same = set()
    for path, v in leaves(section):
        key = last_key(path)
        if isinstance(v, bool):
            if any(w in key for w in CHANGED_WORDS):
                said_same.add(not v)
            elif any(w in key for w in SAME_WORDS):
                said_same.add(v)
        elif isinstance(v, str):
            word = v.strip().lower()
            if word in ("same", "identical", "unchanged", "byte-identical"):
                said_same.add(True)
            elif word in ("changed", "different", "differs", "modified"):
                said_same.add(False)
    return said_same


def test_the_generated_section_reader_tells_same_from_changed():
    assert generated_says({"file": "model.feb", "identical": True}) == {True}
    assert generated_says({"file": "model.feb", "byte_identical": False}) == {False}
    assert generated_says({"model.feb": {"changed": True}}) == {False}
    assert generated_says({"file": "model.feb", "status": "same"}) == {True}
    assert generated_says({"file": "model.feb", "status": "changed", "same": True}) == {True, False}  # unreadable
    assert generated_says({"file": "model.feb"}) == set()
    assert generated_section({"passed": True, "generated": {"x": 1}}) == {"x": 1}


@needs_febio
@pytest.mark.parametrize("changed", [False, True])
def test_a_changed_generated_solver_input_is_reported_but_does_not_fail_compare(sealed, tmp_path, changed):
    """A later card rewrites the generator: the same given inputs and the same coordinates still pass, and the
    changed model.feb is visible in the report's own section."""
    label = sealed_ok(sealed)
    run_dir = copy_run(sealed["rerun"], tmp_path / "run")
    feb = run_dir / "model.feb"
    before = feb.read_bytes()
    assert find_bytes(label, before) is not None  # the sealed solver input is the rerun's byte for byte
    if changed:
        feb.write_bytes(before + b"<!-- written by another generator -->\n")
        assert feb.read_bytes() != before

    proc, report = compare(label, run_dir, tmp_path)

    assert proc.returncode == 0 and report["passed"] is True, said(proc)
    for verdict in ("inputs", "geometry", "pc2"):
        assert report[verdict]["passed"] is True, report[verdict]
    g = generated_section(report)
    assert "model.feb" in json.dumps(g), g
    assert generated_says(g) == {not changed}, g


@needs_febio
def test_check_fails_naming_the_sealed_solver_input_when_it_changed_or_is_missing(sealed, tmp_path):
    label = sealed_ok(sealed)
    feb = (sealed["rerun"] / "model.feb").read_bytes()
    changed = sealed_copy(label, tmp_path / "changed" / LABEL)
    target = find_bytes(changed, feb)
    assert target is not None, "model.feb not sealed"
    raw = bytearray(target.read_bytes())
    raw[len(raw) // 2] ^= 0x01
    target.write_bytes(bytes(raw))
    proc = tool("check", changed, cwd=tmp_path)
    assert proc.returncode != 0 and named(proc, target, changed), said(proc)

    missing = sealed_copy(label, tmp_path / "missing" / LABEL)
    gone = find_bytes(missing, feb)
    gone.unlink()
    proc = tool("check", missing, cwd=tmp_path)
    assert proc.returncode != 0 and named(proc, gone, missing), said(proc)


def sealed_copy(label: Path, where: Path) -> Path:
    shutil.copytree(label, where)
    return where


def named(proc, path: Path, root: Path) -> bool:
    rel = path.relative_to(root)
    out = said(proc)
    unique_name = sum(1 for p in root.rglob(rel.name)) == 1
    return rel.as_posix() in out or str(rel) in out or (unique_name and rel.name in out)


@needs_febio
def test_check_fails_and_names_the_file_when_a_sealed_byte_changes_or_a_file_is_missing(sealed, tmp_path):
    label = sealed_ok(sealed)
    changed = sealed_copy(label, tmp_path / "changed" / LABEL)
    assert tool("check", changed, cwd=tmp_path).returncode == 0
    target = find_array(changed, layer(sealed["rerun"], "physics"))
    assert target is not None
    raw = bytearray(target.read_bytes())
    raw[-1] ^= 0x01  # one byte of the numbers; the shape in the .npy header is untouched
    target.write_bytes(bytes(raw))
    proc = tool("check", changed, cwd=tmp_path)
    assert proc.returncode != 0 and named(proc, target, changed), said(proc)

    missing = sealed_copy(label, tmp_path / "missing" / LABEL)
    gone = find_bytes(missing, (sealed["scene"].parent / "tissue.obj").read_bytes())
    assert gone is not None
    gone.unlink()
    proc = tool("check", missing, cwd=tmp_path)
    assert proc.returncode != 0 and named(proc, gone, missing), said(proc)


@needs_febio
def test_a_different_frame_count_fails_compare_with_its_reason(sealed, tmp_path):
    label = sealed_ok(sealed)
    scene, motion, _ = lip_box(tmp_path / "box", frames=6)
    proc_run, run_dir = asrp_run(scene, motion, tmp_path / "runs")
    assert proc_run.returncode == 0 and layer(run_dir, "physics").shape[0] == 6, said(proc_run)

    proc, report = compare(label, run_dir, tmp_path)

    assert proc.returncode != 0 and report["passed"] is False and report["geometry"]["passed"] is False
    text = json.dumps(report["geometry"])
    assert "frame" in text.lower() and re.search(r"\b8\b", text) and re.search(r"\b6\b", text), report["geometry"]


@needs_febio
def test_a_different_vertex_count_fails_compare_with_its_reason(sealed, tmp_path):
    label = sealed_ok(sealed)
    scene, motion, vertices = lip_box(tmp_path / "box", cells=(3, 3, 2))
    assert vertices != sealed["vertices"]
    proc_run, run_dir = asrp_run(scene, motion, tmp_path / "runs")
    assert proc_run.returncode == 0 and layer(run_dir, "physics").shape[1] == vertices, said(proc_run)

    proc, report = compare(label, run_dir, tmp_path)

    assert proc.returncode != 0 and report["passed"] is False and report["geometry"]["passed"] is False
    text = json.dumps(report["geometry"])
    assert "vert" in text.lower() and str(vertices) in text and str(sealed["vertices"]) in text, report["geometry"]


@needs_febio
def test_a_missing_layer_fails_compare_with_its_reason(sealed, tmp_path):
    label = sealed_ok(sealed)
    run_dir = copy_run(sealed["rerun"], tmp_path / "run")
    shutil.rmtree(run_dir / "final")
    (run_dir / "playback_final.pc2").unlink()

    proc, report = compare(label, run_dir, tmp_path)

    assert proc.returncode != 0 and report["passed"] is False and report["geometry"]["passed"] is False
    assert "final" in json.dumps(report["geometry"]).lower(), report["geometry"]


@needs_febio
def test_capture_of_a_run_without_results_fails_and_leaves_no_label_folder(tmp_path):
    folder = tmp_path / "bad"
    c = cs.write(folder, cells=(3, 3, 3), hinge=(PIVOT, AXIS), attachments=[
        ("top", "skull", "hard", None, at_z(10.0)), ("bottom", "plate", "hard", None, at_z(0.0))])
    motion = cs.motion(folder, cs.turn(6, 1, -2.5, PIVOT, AXIS))  # the plate jumps 2.5 rad in one frame
    proc_run, run_dir = asrp_run(c["scene"], motion, tmp_path / "runs")
    assert proc_run.returncode != 0 and "no results written" in proc_run.stdout, said(proc_run)
    assert run_dir is not None and not (run_dir / "physics").exists()
    store = tmp_path / "store"

    proc = tool("capture", "--scene", c["scene"], "--motion", motion, "--label", "no-results", "--store", store,
                cwd=tmp_path)

    assert TOOL.is_file() and proc.returncode != 0, said(proc)  # a missing tool also exits nonzero: not a pass
    assert not (store / "no-results").exists()


@needs_febio
def test_capture_refuses_a_store_inside_the_repository(sealed, tmp_path):
    store = REPO / "runs" / f"baseline_refuse_{uuid.uuid4().hex[:8]}"  # runs/ is git-ignored, still the checkout
    try:
        proc = tool("capture", "--scene", sealed["scene"], "--motion", sealed["motion"], "--label", LABEL,
                    "--store", store, cwd=tmp_path)
        assert TOOL.is_file() and proc.returncode != 0, said(proc)
        assert not (store / LABEL).exists()
    finally:
        shutil.rmtree(store, ignore_errors=True)


@needs_febio
def test_capture_seals_a_run_whose_plausibility_failed_and_records_exit_code_1(tmp_path):
    """T-42 makes the fine-mesh lips runs exit 1 with results: capture seals them and records the 1."""
    folder = tmp_path / "beam"
    c = cs.write(folder, size=(20.0, 2.0, 2.0), cells=(10, 1, 1), E=1.0, nu=0.3,
                 attachments=[("root", "skull", "hard", None, lambda v: [i for i, p in enumerate(v) if abs(p[0]) < 1e-9])])
    motion = cs.motion(folder, cs.still(20), settle=14)
    # A horizontal cantilever under gravity bends far more than the hanging-bar estimate check (c) uses, so (c)
    # fails honestly (about 19 times the estimate, the limit is 10) while the run completes and writes results.
    proc_run, run_dir = asrp_run(c["scene"], motion, tmp_path / "runs")
    assert proc_run.returncode == 1 and "plausibility FAILED" in proc_run.stdout, said(proc_run)
    assert (run_dir / "physics" / "display.npy").is_file()
    assert cs.report(run_dir)["checks"]["c"]["passed"] is False
    store = tmp_path / "store"

    proc = tool("capture", "--scene", c["scene"], "--motion", motion, "--label", "beam", "--store", store, cwd=tmp_path)

    assert proc.returncode == 0, said(proc)
    record = json.loads((store / "beam" / "baseline.json").read_text(encoding="utf-8"))
    assert keyed(record, ("exit",), 1), record
    assert tool("check", store / "beam", cwd=tmp_path).returncode == 0
    cmp_proc, report = compare(store / "beam", run_dir, tmp_path)
    assert cmp_proc.returncode == 0 and report["passed"] is True, said(cmp_proc)


# --- round 2 rulings A1-A5 (E:\audit review rulings, section T-43) --------------------------------------------


def section(report: dict, word: str):
    found = [v for k, v in report.items() if word in str(k).lower()]
    assert len(found) == 1, f"expected one '{word}' section in the report, keys {list(report)}"
    return found[0]


def edit_provenance(run_dir: Path, change) -> None:
    """Rewrite a copied run's provenance.json; the recorded input hashes are left as they are (still true)."""
    path = run_dir / "provenance.json"
    record = json.loads(path.read_text(encoding="utf-8"))
    before = json.dumps(record.get("inputs"), sort_keys=True)
    change(record)
    assert json.dumps(record.get("inputs"), sort_keys=True) == before
    path.write_text(json.dumps(record, indent=2), encoding="utf-8", newline="\n")


def recorded(run_dir: Path) -> dict:
    return json.loads((run_dir / "provenance.json").read_text(encoding="utf-8"))


def set_env(var, value):
    return lambda r: r["parameters"]["febio_env"].__setitem__(var, value)


def set_software(key, value):
    return lambda r: r["software"].__setitem__(key, value)


@needs_febio
@pytest.mark.parametrize("item, change, new", [
    ("OMP_NUM_THREADS", set_env("OMP_NUM_THREADS", "7"), "7"),
    ("MKL_NUM_THREADS", set_env("MKL_NUM_THREADS", "7"), "7"),
    ("febio", set_software("febio", "4.99.7"), "4.99.7"),
])
def test_A1_a_run_recorded_in_another_solver_environment_fails_the_environment_verdict(
        sealed, tmp_path, item, change, new):
    label = sealed_ok(sealed)
    run_dir = copy_run(sealed["rerun"], tmp_path / "run")
    prov = recorded(run_dir)
    old = prov["software"]["febio"] if item == "febio" else prov["parameters"]["febio_env"][item]
    assert old != new and (item == "febio" or old == "1")
    edit_provenance(run_dir, change)

    proc, report = compare(label, run_dir, tmp_path)

    env = section(report, "environment")
    assert env["passed"] is False, env
    assert proc.returncode != 0 and report["passed"] is False
    for verdict in ("inputs", "geometry", "pc2"):
        assert report[verdict]["passed"] is True, report[verdict]
    text = json.dumps(env)
    assert item.lower() in text.lower(), env
    assert any(v == old for _, v in leaves(env)) and any(v == new for _, v in leaves(env)), env


@needs_febio
def test_A1_a_different_python_version_is_reported_and_does_not_gate(sealed, tmp_path):
    label = sealed_ok(sealed)
    run_dir = copy_run(sealed["rerun"], tmp_path / "run")
    old = recorded(run_dir)["software"]["python"]
    edit_provenance(run_dir, set_software("python", "3.99.7"))

    proc, report = compare(label, run_dir, tmp_path)

    env = section(report, "environment")
    assert proc.returncode == 0 and report["passed"] is True and env["passed"] is True, said(proc)
    text = json.dumps(env)
    assert old in text and "3.99.7" in text, env


SHIM_CLI = '''"""Test stand-in for asrp_core.cli: runs the real `asrp run`, then alters the run folder as told."""
import json, os, struct, subprocess, sys
from pathlib import Path


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
    mode = os.environ["ASRP_TEST_TAMPER"]
    Path(os.environ["ASRP_TEST_MARK"]).write_text(mode, encoding="utf-8")
    code = subprocess.run([sys.executable, "-m", "asrp_core.cli", *argv], env=env).returncode
    runs = Path(argv[argv.index("--runs-dir") + 1])
    (run,) = list(runs.iterdir())
    prov_path = run / "provenance.json"
    prov = json.loads(prov_path.read_text(encoding="utf-8"))
    if mode == "mkl":
        prov["parameters"]["febio_env"]["MKL_NUM_THREADS"] = "2"
    elif mode == "status":
        prov["status"] = "failed"
    elif mode == "pc2":
        cache = run / "playback.pc2"
        raw = bytearray(cache.read_bytes())
        (old,) = struct.unpack("<f", raw[32 + 40:32 + 44])
        raw[32 + 40:32 + 44] = struct.pack("<f", old + 1.0)
        cache.write_bytes(bytes(raw))
        import hashlib
        if "playback.pc2" in prov.get("outputs", {}):
            prov["outputs"]["playback.pc2"]["sha256"] = hashlib.sha256(bytes(raw)).hexdigest()
    prov_path.write_text(json.dumps(prov, indent=2), encoding="utf-8")
    return code


if __name__ == "__main__":
    sys.exit(main())
'''


def capture_through_shim(sealed, tmp_path: Path, mode: str) -> tuple[subprocess.CompletedProcess, Path, Path]:
    """capture, with an asrp_core.cli stand-in first on PYTHONPATH that runs the real solver and then alters the
    run folder: the only way to hand capture a run that today's asrp never writes."""
    shim = tmp_path / "shim"
    (shim / "asrp_core").mkdir(parents=True)
    (shim / "asrp_core" / "__init__.py").write_text("", encoding="utf-8")
    (shim / "asrp_core" / "cli.py").write_text(SHIM_CLI, encoding="utf-8")
    mark = tmp_path / "shim_ran.txt"
    env = {**os.environ, "PYTHONPATH": str(shim), "ASRP_TEST_TAMPER": mode, "ASRP_TEST_MARK": str(mark)}
    store = tmp_path / "store"
    proc = tool("capture", "--scene", sealed["scene"], "--motion", sealed["motion"], "--label", mode,
                "--store", store, cwd=tmp_path, env=env)
    return proc, store / mode, mark


@needs_febio
def test_A1_A2_A3_the_capture_stand_in_itself_seals_an_untouched_run(sealed, tmp_path):
    """Guards the three refusals below: through the stand-in, an unaltered run is sealed, so a refusal there is
    about the alteration, and the stand-in really ran."""
    proc, label, mark = capture_through_shim(sealed, tmp_path, "none")
    assert mark.is_file(), "the asrp_core.cli stand-in was not used"
    assert proc.returncode == 0 and (label / "baseline.json").is_file(), said(proc)


@needs_febio
@pytest.mark.parametrize("mode", ["mkl", "status", "pc2"])
def test_A1_A2_A3_capture_refuses_a_run_with_another_thread_variable_a_status_not_complete_or_a_wrong_cache(
        sealed, tmp_path, mode):
    """mkl: MKL_NUM_THREADS "2" recorded (A1); status: "failed" recorded although the physics array exists (A2;
    run.py's statuses are complete | failed | cancelled); pc2: one value of playback.pc2 off by 1 mm (A3)."""
    proc, label, mark = capture_through_shim(sealed, tmp_path, mode)
    assert mark.is_file(), "the asrp_core.cli stand-in was not used"
    assert proc.returncode != 0, said(proc)
    assert not label.exists()


@needs_febio
def test_A2_compare_fails_a_run_whose_recorded_status_is_not_complete_and_says_it(sealed, tmp_path):
    label = sealed_ok(sealed)
    run_dir = copy_run(sealed["rerun"], tmp_path / "run")
    assert recorded(run_dir)["status"] == "complete" and (run_dir / "physics" / "display.npy").is_file()
    edit_provenance(run_dir, lambda r: r.__setitem__("status", "cancelled"))  # a real status (asrp_core/run.py)

    proc, report = compare(label, run_dir, tmp_path)

    assert proc.returncode != 0 and report["passed"] is False
    assert "cancelled" in json.dumps(report) and "cancelled" in said(proc), said(proc)


@needs_febio
def test_A3_a_cache_the_run_has_and_the_baseline_does_not_fails_pc2(tmp_path):
    scene, motion, _ = lip_box(tmp_path / "plain", landmarks=False)
    store = tmp_path / "store"
    captured = tool("capture", "--scene", scene, "--motion", motion, "--label", "plain", "--store", store,
                    cwd=tmp_path)
    assert captured.returncode == 0, said(captured)
    proc_run, run_dir = asrp_run(scene, motion, tmp_path / "runs")
    assert proc_run.returncode == 0 and not (run_dir / "playback_final.pc2").exists(), said(proc_run)
    # An extra cache that is exactly float32 of an extra layer: judged against its own layer alone it would pass.
    (run_dir / "final").mkdir()
    shutil.copy2(run_dir / "physics" / "display.npy", run_dir / "final" / "display.npy")
    shutil.copy2(run_dir / "playback.pc2", run_dir / "playback_final.pc2")
    assert np.array_equal(read_pc2(run_dir / "playback_final.pc2"), layer(run_dir, "final").astype(np.float32))

    proc, report = compare(store / "plain", run_dir, tmp_path)

    assert proc.returncode != 0 and report["passed"] is False
    assert report["pc2"]["passed"] is False and "playback_final.pc2" in json.dumps(report["pc2"]), report["pc2"]


RECORD_WORDS = ("record", "provenance")


def issues_about(inputs: dict, name: str) -> list[str]:
    """The inputs section's entries (as text) that mention the file."""
    found = []
    for value in inputs.values():
        if isinstance(value, list):
            found += [json.dumps(v).lower() for v in value if name in json.dumps(v)]
    return found


@needs_febio
def test_A4_an_input_changed_after_the_run_disagrees_with_the_runs_own_record(sealed, tmp_path):
    label = sealed_ok(sealed)
    run_dir = copy_run(sealed["rerun"], tmp_path / "run")
    obj = run_dir / "skull.obj"
    obj.write_bytes(obj.read_bytes() + b"# changed after the run\n")
    assert recorded(run_dir)["inputs"]["skull.obj"]["sha256"] != sha(obj)  # the folder now disagrees with itself

    proc, report = compare(label, run_dir, tmp_path)

    assert proc.returncode != 0 and report["inputs"]["passed"] is False
    about = issues_about(report["inputs"], "skull.obj")
    assert any(any(w in text for w in RECORD_WORDS) for text in about), report["inputs"]


@needs_febio
def test_A4_an_honestly_different_input_is_a_plain_difference_not_a_disagreement_with_the_record(sealed, tmp_path):
    """The other side of A4: a run made from a different skull.obj agrees with its own record; its issue is a
    difference from the baseline only, so the words that mark a self-disagreement do not appear."""
    label = sealed_ok(sealed)
    folder = tmp_path / "box"
    shutil.copytree(sealed["scene"].parent, folder)
    obj = folder / "skull.obj"
    obj.write_bytes(obj.read_bytes() + b"# a different skull file\n")
    s = scene_module.load(folder / "scene.json")
    bones = [dataclasses.replace(b, mesh=scene_module.FileRef("skull.obj", tetmesh.file_sha256(obj)))
             if b.name == "skull" else b for b in s.bones]
    scene_module.write(folder / "scene.json", dataclasses.replace(s, bones=bones))
    proc_run, run_dir = asrp_run(folder / "scene.json", folder / "motion.json", tmp_path / "runs")
    assert proc_run.returncode == 0, said(proc_run)
    assert recorded(run_dir)["inputs"]["skull.obj"]["sha256"] == sha(run_dir / "skull.obj")

    proc, report = compare(label, run_dir, tmp_path)

    assert proc.returncode != 0 and report["inputs"]["passed"] is False
    about = issues_about(report["inputs"], "skull.obj")
    assert about and not any(any(w in text for w in RECORD_WORDS) for text in about), report["inputs"]


@needs_febio
def test_A5_report_into_a_folder_that_does_not_exist_is_written(sealed, tmp_path):
    label = sealed_ok(sealed)
    report = tmp_path / "not" / "yet" / "report.json"
    proc = tool("compare", label, sealed["rerun"], "--report", report, cwd=tmp_path)
    assert proc.returncode == 0, said(proc)
    assert json.loads(report.read_text(encoding="utf-8"))["passed"] is True


@needs_febio
def test_A5_capture_does_not_use_an_asrp_found_on_path(sealed, tmp_path):
    """No folder with an asrp program stays on PATH, and a broken asrp is put first: capture still seals."""
    broken = tmp_path / "broken_bin"
    broken.mkdir()
    (broken / "asrp.exe").write_bytes(b"not a program")
    (broken / "asrp.cmd").write_text("@exit /b 3\n", encoding="utf-8")
    kept = [d for d in os.environ.get("PATH", "").split(os.pathsep)
            if d and not any((Path(d) / f"asrp{ext}").exists() for ext in ("", ".exe", ".cmd", ".bat"))]
    env = {**os.environ, "PATH": os.pathsep.join([str(broken), *kept])}
    store = tmp_path / "store"
    proc = tool("capture", "--scene", sealed["scene"], "--motion", sealed["motion"], "--label", "nopath",
                "--store", store, cwd=tmp_path, env=env)
    assert proc.returncode == 0 and (store / "nopath" / "baseline.json").is_file(), said(proc)


# --- C01 -------------------------------------------------------------------------------------------------


def sealed_inputs(label: Path) -> tuple[Path, Path]:
    """The sealed scene.json and, next to it, the motion it was captured with (an asrp-trajectory file)."""
    scenes = sorted(label.rglob("scene.json"))
    assert len(scenes) == 1, f"expected one sealed scene.json in {label.name}, found {len(scenes)}"
    motions = []
    for p in sorted(scenes[0].parent.glob("*.json")):
        try:
            head = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(head, dict) and str(head.get("format_version", "")).startswith("asrp-trajectory/"):
            motions.append(p)
    assert len(motions) == 1, f"expected one sealed motion next to scene.json, found {[m.name for m in motions]}"
    return scenes[0], motions[0]


def c01(label: Path, work: Path) -> None:
    """check, a fresh `asrp run --threads 1` on the sealed inputs, compare; prints what the card's 正向验收 lists."""
    print(f"\n=== C01 {label.name} ===")
    work.mkdir(parents=True, exist_ok=True)
    checked = tool("check", label, cwd=work)
    print(f"check exit {checked.returncode}: {said(checked).strip()}")
    assert checked.returncode == 0
    scene, motion = sealed_inputs(label)
    for f in sorted(p for p in scene.parent.iterdir() if p.is_file()):
        print(f"input      {f.name}  sha256 {sha(f)}")
    proc_run, run_dir = asrp_run(scene, motion, work / "runs")
    assert run_dir is not None and (run_dir / "physics" / "display.npy").is_file(), said(proc_run)
    prov = json.loads((run_dir / "provenance.json").read_text(encoding="utf-8"))
    print(f"run        exit {proc_run.returncode}, {run_dir.name}")
    print(f"environment FEBio {prov['software']['febio']}, Python {prov['software']['python']}, "
          f"threads {prov['parameters'].get('febio_env')}")
    for name, cache in (("physics", "playback.pc2"), ("final", "playback_final.pc2")):
        if not (run_dir / name / "display.npy").is_file():
            print(f"layer      {name}: none in this run")
            continue
        a = layer(run_dir, name)
        print(f"layer      {name}: {a.shape[0]} frames, {a.shape[1]} vertices, sha256 {sha(run_dir / name / 'display.npy')}")
        if (run_dir / cache).is_file():
            err = float(np.abs(read_pc2(run_dir / cache).astype(np.float64) - a).max())
            print(f"pc2        {cache}: read-back error {err:.3e} mm (float32 of the float64 layer)")
    proc, report = compare(label, run_dir, work)
    print(proc.stdout.strip())
    says = generated_says(generated_section(report))  # reported, not judged (ruling on the generated solver input)
    print(f"generated  solver input {'same' if says == {True} else 'changed' if says == {False} else 'unreadable'}")
    assert proc.returncode == 0 and report["passed"] is True
    for verdict in ("inputs", "geometry", "pc2"):
        assert report[verdict]["passed"] is True


@needs_febio
def test_C01_synthetic_sample_rechecks_reruns_from_sealed_inputs_and_compares(sealed, tmp_path):
    c01(sealed_ok(sealed), tmp_path)


def test_C01_real_lips_baselines(tmp_path):
    import local_paths

    store = local_paths.baselines()
    absent = [n for n in REAL_LABELS if store is None or not (Path(store) / n / "baseline.json").is_file()]
    if absent:
        pytest.skip(f"NOT VERIFIED: sealed baselines not on this machine ({', '.join(absent)}); "
                    "set ASRP_BASELINES or the key baselines in .local/paths.json (tools/local_paths.py)")
    if not HAVE_FEBIO:
        pytest.skip("NOT VERIFIED: FEBio not installed")
    for name in REAL_LABELS:
        c01(Path(store) / name, tmp_path / name)
