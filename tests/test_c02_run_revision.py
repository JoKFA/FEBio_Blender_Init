"""C02 / T-44 ticket 007: start the whole-motion cold start from a published scene version, and end every new
scene run with a results manifest.

Spec: .local/scratch/t44/spec.md section 2 (the `asrp run R <trajectory> --store S` row, the exit codes and the
error object), section 5 (who publishes results.json and when, scene-binding.json, the results-required marker,
5.1 fields, 5.2 evidence closure and formats) and section 3's last paragraph (a run from an unedited or only
renamed version must give tools/baseline.py's comparator the same inputs, byte for byte).

The scene is tests/fixtures/s1 (the synthetic scene the spec's constants are pinned on) with its own
trajectory; a run takes a few seconds of real FEBio. Without FEBio the run tests skip; the refusals and the
helper checks run anyway.

Two kinds of store are used:
- `asrp scene import-v1` (ticket 001) for the main path, because that is how a researcher gets a version. When
  that command is missing or fails, the tests that need it fail with "SET-UP FAILED (ticket 001)", never with
  an assertion about this ticket.
- a store written here with the standard library by the formats of spec section 1 (store.json, blobs/H,
  scenes/R/scene.json, history/<id>.json). It lets this ticket be tested on its own, and it is the only way to
  get a legal version whose labels repeat (two bones with the same Chinese label) without ticket 003. Its R for
  S1 is checked against the R the spec pins.

How a run is held at a stage (the test-only entry point these tests define for `asrp run`, the same protocol as
tests/test_c02_publish_kill.py of ticket 002, with two new stage names):

    ASRP_TEST_BARRIER       run_started      in on_start: the run folder exists, results-required.json (and, for
                                             a run from a store, scene-binding.json) are on disk, FEBio has not
                                             started.
                            results_pending  the run report and the final provenance.json are on disk; the results
                                             check has not read any evidence yet and results.json does not exist.
    ASRP_TEST_BARRIER_PIPE  an inherited, writable pipe: on Windows the OS handle value, elsewhere the fd number.

At the stage the child writes ONE line to the pipe, JSON and a LF, at least {"stage", "pid", "path"} where pid
is os.getpid() of the process doing the work and path is the absolute run folder. Then it blocks reading one
byte from stdin: one byte, it carries on; end of file, it exits at once without writing anything more. The test
may instead kill `pid` (TerminateProcess / SIGKILL: no finally block runs).

Where expected values come from (never from the product's output): file bytes and SHA-256 by hashlib on the
fixture; R, entity rows and display names by spec section 1's formula, recomputed here (checked against the
constants of section 8); manifest fields by spec 5.1/5.2 from the run folder's own files; physics bytes from a
plain run of the same inputs; the comparator's verdicts from the unmodified tools/baseline.py.
"""

import ctypes
import hashlib
import json
import math
import os
import shutil
import signal
import struct
import subprocess
import sys
import threading
import uuid
from pathlib import Path

import cube_scene as cs
import numpy as np
import pytest
import test_baseline as tb

REPO = Path(__file__).resolve().parents[1]
S1 = REPO / "tests" / "fixtures" / "s1"
TOOL = REPO / "tools" / "baseline.py"
WINDOWS = sys.platform == "win32"
WAIT_S = 300

# --- constants pinned by the spec (section 8), each recomputed from the fixture in the first test ---------------
S1_SCENE_SHA = "f690fbe755c9a566179f260fa1f053806faea12d5e7222b093e68230958e00c3"
S1_REVISION = "dc84936c4a28aeb2c76ffa4cbe7c0f23178764043ecc2915a94000ba60b35c8b"
S1_TET_SHA = "3f44da1fa34bbf8549f0305c2860d62c32ed2b47ca99acff2a5c80c2a9f38600"
S1_TISSUE_FINGERPRINT = "b2a2dfd932a121cd1f3c0a3a4c65e2ae16dfe9f97e63db58b0f8b5b2ab96e680"
CANONICAL_SAMPLE_HEX = "7b2261223a5b312e302c2d302e302c31652d30375d2c227a223a22e59487227d"

# The judge's fixed inventory of S1 (spec section 8), not the product's walk: the four files scene.json refers to.
S1_REFERENCED = ("jaw.obj", "skull.obj", "tissue.obj", "tissue_tet.json")
# What the run folder lists as its inputs today (simulate._inputs plus the generated model.feb): the binding and
# the manifest must add nothing to this (spec 5: "保持旧输入清单和物理输出原样").
S1_RUN_INPUTS = {"model.feb", "scene.json", "trajectory.json", *S1_REFERENCED}
# Files a plain run and a run from a version must hold byte for byte alike (threads 1; two plain runs of S1 agree
# on all of them, see test_C02_plain_run_publishes_results_with_the_marker_and_no_binding).
PHYSICS_FILES = ("model.feb", "physics/positions.json", "physics/positions.npy", "physics/display.json",
                 "physics/display.npy", "playback.json", "playback.pc2")

MARKER = "results-required.json"
MARKER_BYTES = b'{"format":"asrp-results-required/1"}'  # spec 5.1, written out in the spec; it is C of itself
BINDING = "scene-binding.json"
RESULTS = "results.json"
BINDING_KEYS = {"format", "store_id", "revision", "display_names", "scene_input_sha256"}
ERROR_KEYS = {"code", "message", "at", "expected", "actual"}
ERROR_CODES = {"usage", "unsupported_format", "invalid", "missing", "digest_mismatch", "store_mismatch",
               "selection_mismatch", "layer_unavailable", "order_unverified", "conflict", "io"}
ROOT_KEYS = {"format", "subject", "scene", "coordinates", "producer", "evidence", "status", "timeline", "surfaces",
             "streams", "rigid_tracks"}
STREAM_KEYS = {"object_id", "surface_id", "layer", "available", "reason", "producer", "header", "array", "dtype",
               "shape", "first_row"}
COORDINATES = {"length_unit": "mm", "up": "Z", "space": "world", "vertex_order": "source_rows_0_based"}
IDENTITY = [1.0, 0.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0, 1.0]
GROUPS = (("tissue", "soft_tissues"), ("bone", "bones"), ("anchor", "anchors"), ("driver", "drivers"),
          ("attachment", "attachments"))
SAME_LABEL = "下颌 骨"  # two bones get this label (a space and Chinese): labels may repeat (spec section 1)


# --- independent helpers ----------------------------------------------------------------------------------------


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def canonical(value) -> bytes:
    """C of spec section 1, word for word."""
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
                      allow_nan=False).encode("utf-8")


def _pairs(pairs):
    keys = [k for k, _ in pairs]
    if len(keys) != len(set(keys)):
        raise ValueError(f"duplicate key in {keys}")
    return dict(pairs)


def _constant(name):
    raise ValueError(f"non-finite number {name}")


def _finite(text):
    f = float(text)
    if not math.isfinite(f):
        raise ValueError(f"{text} is not finite")
    return f


def strict_loads(data: bytes):
    """Bytes the product wrote: UTF-8 without BOM, no duplicate key, no NaN/Infinity, no overflowing number."""
    assert not data.startswith(b"\xef\xbb\xbf"), "a BOM"
    return json.loads(data.decode("utf-8"), object_pairs_hook=_pairs, parse_constant=_constant, parse_float=_finite)


def blob(data: bytes, purpose: str, fmt: str) -> dict:
    return {"purpose": purpose, "format": fmt, "bytes": len(data), "sha256": sha(data)}


def entities(v1: dict, labels: dict | None = None) -> list[dict]:
    """The entity rows of spec section 1 (group order, v1 order inside a group); labels: id -> display name."""
    rows = []
    for kind, group in GROUPS:
        for row in v1.get(group) or []:
            oid = kind + "." + row["name"]
            rows.append({"id": oid, "kind": kind, "legacy_key": row["name"],
                         "display_name": (labels or {}).get(oid, row["name"]),
                         "surface_id": f"surface.{oid}.rest" if kind in ("tissue", "bone") else None})
    return rows


def closure(folder: Path) -> dict[str, tuple[str, str]]:
    """Logical path -> (purpose, format) of every file scene.json refers to, walked here from the declaration
    (spec section 1: tissue and bone OBJ, the tissue's tet mesh, the landmark weights)."""
    v1 = json.loads((folder / "scene.json").read_bytes())
    refs = {}

    def add(path, purpose, fmt):
        path = path.replace("\\", "/")
        assert refs.setdefault(path, (purpose, fmt)) == (purpose, fmt), path

    for t in v1["soft_tissues"]:
        add(t["mesh"]["path"], "reference_mesh", "obj")
        add(t["tet_mesh"]["path"], "preferred_tet_mesh", "asrp-tetmesh/1")
    for b in v1["bones"]:
        add(b["mesh"]["path"], "reference_mesh", "obj")
    if v1.get("landmarks"):
        w = v1["landmarks"]["weights"]["path"]
        data = json.loads((folder / w).read_bytes())
        add(w, "landmark_binding", "asrp-skin/1" if isinstance(data, dict) and data.get("format") == "asrp-skin/1"
            else "opaque-v1")
    return refs


def manifest(folder: Path, labels: dict | None = None) -> dict:
    """The version manifest asrp-v1-revision/1 of a v1 scene folder (spec section 1)."""
    scene = (folder / "scene.json").read_bytes()
    refs = closure(folder)
    files = [{"path": p, "blob": blob((folder / p).read_bytes(), *refs[p])} for p in sorted(refs)]
    return {"format": "asrp-v1-revision/1", "scene": blob(scene, "scene_declaration", "asrp-scene/1"),
            "files": files, "entities": entities(json.loads(scene), labels)}


def revision(folder: Path, labels: dict | None = None) -> str:
    return sha(canonical(manifest(folder, labels)))


def display_names(folder: Path, labels: dict | None = None) -> dict:
    """The binding's display_names (spec 5): every entity id -> its label in the version."""
    return {r["id"]: r["display_name"] for r in manifest(folder, labels)["entities"]}


def write_store(store: Path, folder: Path, labels: dict | None = None) -> tuple[str, str, str | None]:
    """A store written by hand in the formats of spec sections 1-2: store.json, the blobs, the unedited version
    of `folder` with an import event, and (labels given) a version that only renames, with an edit event whose
    parent is the first. Returns (U, R, R of the renamed version or None)."""
    u = str(uuid.uuid4())
    (store / "blobs").mkdir(parents=True)
    (store / "store.json").write_bytes(canonical({"format": "asrp-store/1", "store_id": u}))
    scene = (folder / "scene.json").read_bytes()
    for p in [*closure(folder), "scene.json"]:
        data = (folder / p).read_bytes()
        (store / "blobs" / sha(data)).write_bytes(data)
    (store / "history").mkdir()

    def publish(names, parent):
        data = canonical(manifest(folder, names))
        r = sha(data)
        (store / "scenes" / r).mkdir(parents=True)
        (store / "scenes" / r / "scene.json").write_bytes(data)
        event = str(uuid.uuid4())
        (store / "history" / f"{event}.json").write_bytes(canonical({
            "event_id": event, "action": "edit" if parent else "import_v1", "parent_revision": parent,
            "revision": r, "time_utc": "2026-12-01T00:00:00Z", "actor": None, "note": "labels" if parent else None,
            "source_hint": None if parent else "s1", "source_json_sha256": None if parent else sha(scene),
            "warnings": []}))
        return r

    r = publish(None, None)
    return u, r, (publish(labels, r) if labels else None)


def read_obj(path: Path) -> tuple[list, list]:
    points, faces = [], []
    for line in path.read_text(encoding="utf-8").splitlines():
        words = line.split()
        if words[:1] == ["v"]:
            points.append([float(x) for x in words[1:4]])
        if words[:1] == ["f"]:
            faces.append([int(x.split("/")[0]) - 1 for x in words[1:]])
    return points, faces


def rest_fingerprint(vertices, faces) -> str:
    """reference_sha256 of spec section 4."""
    def u(n):
        return struct.pack("<Q", n)
    raw = b"ASRP-REST-1\0" + u(len(vertices))
    raw += b"".join(struct.pack("<3d", *((float(x) if x else 0.0) for x in v)) for v in vertices)
    raw += u(len(faces)) + b"".join(u(len(f)) + b"".join(u(int(i)) for i in f) for f in faces)
    return sha(raw)


def file_format(rel: str, data: bytes) -> str:
    """File.format by spec 5.2."""
    suffix = rel.rsplit(".", 1)[-1].lower()
    fixed = {"npy": "npy", "obj": "obj", "pc2": "pc2/1", "feb": "feb"}
    if suffix in fixed:
        return fixed[suffix]
    assert suffix == "json", rel
    d = json.loads(data)
    if isinstance(d, dict):
        if d.get("format") == "asrp-tetmesh":
            return f"asrp-tetmesh/{d['format_version']}"
        for key in ("format", "format_version"):
            if isinstance(d.get(key), str):
                return d[key]
    return "json"


def file_entry(root: Path, rel: str) -> dict:
    data = (root / rel).read_bytes()
    return {"path": rel, "format": file_format(rel, data), "bytes": len(data), "sha256": sha(data)}


def read_json(root: Path, rel: str):
    return json.loads((root / rel).read_bytes())


def files_of(run_dir: Path) -> set[str]:
    return {p.relative_to(run_dir).as_posix() for p in run_dir.rglob("*") if p.is_file()}


def tree(root: Path) -> dict:
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in sorted(root.rglob("*")) if p.is_file()}


# --- what a results manifest must say (spec 5.1 / 5.2), from the run folder's own files ------------------------


def expected_manifest(root: Path, scene: dict) -> dict:
    prov_bytes = (root / "provenance.json").read_bytes()
    prov = json.loads(prov_bytes)
    report = read_json(root, "run_report.json")
    v1 = read_json(root, "scene.json")
    traj = read_json(root, "trajectory.json")
    paths = set(prov["inputs"]) | set(prov["outputs"]) | {"provenance.json"}  # spec 5.2: the run evidence closure
    if (root / BINDING).is_file():
        paths.add(BINDING)
    t, fps = traj["frames"], traj["fps"]
    surfaces, streams, tracks = [], [], []
    for kind, group in (("tissue", "soft_tissues"), ("bone", "bones")):
        for row in v1[group]:
            oid = f"{kind}.{row['name']}"
            fid = f"surface.{oid}.rest"
            verts, faces = read_obj(root / row["mesh"]["path"])
            surfaces.append({"object_id": oid, "surface_id": fid, "reference_sha256": rest_fingerprint(verts, faces),
                             "rest": file_entry(root, row["mesh"]["path"])})
            for layer, producer in (("physics", "v1.embed"), ("final", "v1.landmark_skinning")):
                head, arr = f"{layer}/display.json", f"{layer}/display.npy"
                if kind == "tissue" and arr in prov["outputs"]:
                    shape = list(np.load(root / arr, allow_pickle=False).shape)
                    assert shape == [t, len(verts), 3], shape
                    streams.append({"object_id": oid, "surface_id": fid, "layer": layer, "available": True,
                                    "reason": None, "producer": producer, "header": file_entry(root, head),
                                    "array": file_entry(root, arr), "dtype": "float64", "shape": shape,
                                    "first_row": 0})
                else:
                    streams.append({"object_id": oid, "surface_id": fid, "layer": layer, "available": False,
                                    "producer": None, "header": None, "array": None, "dtype": None, "shape": None,
                                    "first_row": None})
            if kind == "bone":
                motion = traj["drivers"][row["driver"]] if row["motion"] == "prescribed" else [IDENTITY] * t
                tracks.append({"object_id": oid, "surface_id": fid, "producer": "v1.driver_motion",
                               "transforms": motion})
    return {
        "format": "asrp-results/1",
        "subject": {"kind": "legacy_run", "id": "legacy-run." + sha(prov_bytes), "recorded_run_id": prov["run_id"],
                    "session_id": None, "state_id": None, "parent_state_id": None, "build_id": None,
                    "absent_reason": "not_recorded_by_v1", "continuable": False},
        "scene": scene,
        "coordinates": COORDINATES,
        "producer": {"adapter": "asrp-legacy-results/1", "software": prov.get("software")},
        "evidence": [file_entry(root, p) for p in sorted(paths)],
        "execution": prov["status"],
        "passed": report["passed"],
        "timeline": {"fps": fps, "absolute_frames": list(range(t)), "seconds": [i / fps for i in range(t)]},
        "surfaces": surfaces,
        "streams": streams,
        "rigid_tracks": tracks,
    }


def published(root: Path) -> tuple[dict, bytes]:
    """results.json as a reader finds it: canonical bytes (spec 5.1, "物理文件直接写 C"), strict JSON."""
    assert (root / RESULTS).is_file(), f"no {RESULTS} in {root}: {sorted(files_of(root))}"
    data = (root / RESULTS).read_bytes()
    m = strict_loads(data)
    assert isinstance(m, dict) and data == canonical(m), "results.json is not the canonical encoding C"
    return m, data


def check_manifest(m: dict, root: Path, scene: dict, passed: bool = True) -> None:
    exp = expected_manifest(root, scene)
    assert set(m) == ROOT_KEYS, sorted(m)
    for key in ("format", "subject", "scene", "coordinates", "producer", "evidence", "timeline", "rigid_tracks"):
        assert m[key] == exp[key], f"{key}: {m[key]!r}\n!= expected {exp[key]!r}"
    names = [f["path"] for f in m["evidence"]]
    assert RESULTS not in names and MARKER not in names  # spec 5.2: the closure, and no self digest
    st = m["status"]
    assert set(st) == {"execution", "plausibility_passed", "verification_scope", "warnings"}, st
    assert st["execution"] == exp["execution"] == "complete"
    assert st["plausibility_passed"] is exp["passed"] is passed
    assert st["verification_scope"] == "archived_reference"
    assert isinstance(st["warnings"], list) and all(isinstance(w, str) for w in st["warnings"])
    assert [{k: s[k] for k in ("object_id", "surface_id", "reference_sha256", "rest")} for s in m["surfaces"]] \
        == exp["surfaces"]
    assert all(set(x) == STREAM_KEYS for x in m["streams"]), m["streams"]
    assert [{k: v for k, v in x.items() if k != "reason"} for x in m["streams"]] \
        == [{k: v for k, v in x.items() if k != "reason"} for x in exp["streams"]]
    for x in m["streams"]:
        if x["available"]:
            assert x["reason"] is None
        else:
            assert isinstance(x["reason"], str) and x["reason"].strip(), x
        if x["object_id"].startswith("bone."):
            assert x["reason"] == {"physics": "legacy_no_vertex_array", "final": "no_display_postprocess"}[x["layer"]]
    text = json.dumps(m, ensure_ascii=False)  # nothing tied to this machine
    for form in (str(root), root.as_posix(), str(root).replace("\\", "\\\\")):
        assert form not in text


# --- running things ---------------------------------------------------------------------------------------------


def env(extra: dict | None = None) -> dict:
    out = {k: v for k, v in os.environ.items() if not k.startswith("ASRP_TEST_")}
    out.update(extra or {})
    return out


def argv(*args) -> list[str]:
    return [sys.executable, "-B", "-m", "asrp_core.cli", *map(str, args)]


def asrp(*args, cwd: Path, timeout: float = 900) -> subprocess.CompletedProcess:
    cwd.mkdir(parents=True, exist_ok=True)
    return subprocess.run(argv(*args), cwd=cwd, env=env(), capture_output=True, text=True, encoding="utf-8",
                          errors="replace", timeout=timeout)


def said(proc) -> str:
    return f"exit {proc.returncode}\nstdout: {proc.stdout[-3000:]}\nstderr: {proc.stderr[-3000:]}"


def one_folder(runs_dir: Path) -> Path | None:
    folders = sorted(p for p in runs_dir.iterdir() if p.is_dir()) if runs_dir.is_dir() else []
    assert len(folders) <= 1, folders
    return folders[0] if folders else None


def no_run_folder(runs_dir: Path) -> None:
    assert not runs_dir.exists() or not any(runs_dir.iterdir()), \
        f"a refused run left something behind: {sorted(p.name for p in runs_dir.iterdir())}"


def plain_run(scene: Path, motion: Path, runs_dir: Path, *more) -> tuple[subprocess.CompletedProcess, Path | None]:
    proc = asrp("run", scene, motion, "--threads", "1", "--runs-dir", runs_dir, *more, cwd=runs_dir.parent)
    return proc, one_folder(runs_dir)


def bound_args(r: str, motion: Path, store: Path, u: str | None, runs_dir: Path, *more) -> list:
    out = ["run", r, motion, "--store", store]
    if u is not None:
        out += ["--expect-store-id", u]
    return [*out, "--runs-dir", runs_dir, "--threads", "1", *more]


def bound_run(r, motion, store, u, runs_dir, *more) -> tuple[subprocess.CompletedProcess, Path | None]:
    proc = asrp(*bound_args(r, motion, store, u, runs_dir, *more), cwd=runs_dir.parent)
    return proc, one_folder(runs_dir)


def failed_json(proc, exit_code: int = 1) -> dict:
    """Spec section 2: no success output, stderr exactly one JSON object {code,message,at,expected,actual} + LF."""
    assert proc.returncode == exit_code, said(proc)
    assert proc.stdout == "", f"a refused command printed on stdout:\n{said(proc)}"
    assert proc.stderr.endswith("\n") and proc.stderr.count("\n") == 1, said(proc)
    try:
        err = json.loads(proc.stderr)
    except json.JSONDecodeError as e:
        raise AssertionError(f"stderr is not one JSON object ({e}):\n{said(proc)}") from None
    assert isinstance(err, dict) and set(err) == ERROR_KEYS, err
    assert err["code"] in ERROR_CODES, err
    return err


def error_lines(stderr: str) -> list[dict]:
    """The spec's error objects among stderr's lines (a run may print other things there)."""
    out = []
    for line in stderr.splitlines():
        try:
            v = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(v, dict) and set(v) == ERROR_KEYS:
            out.append(v)
    return out


def inspect(target: Path, *extra, cwd: Path) -> subprocess.CompletedProcess:
    return asrp("results", "inspect", target, *extra, cwd=cwd, timeout=600)


def inspect_ok(target: Path, cwd: Path, *extra) -> dict:
    proc = inspect(target, *extra, cwd=cwd)
    assert proc.returncode == 0, said(proc)
    assert proc.stdout.endswith("\n") and proc.stdout.count("\n") == 1, said(proc)
    return strict_loads(proc.stdout.encode("utf-8"))


def reads_as_missing(run_dir: Path, cwd: Path) -> dict:
    """Ticket 007 check 3 / spec 5.1: a folder with the marker and no results.json is reported as a manifest
    not published (missing), never adapted as an old run."""
    err = failed_json(inspect(run_dir, cwd=cwd))
    assert err["code"] == "missing", err
    return err


def tool(*args, cwd: Path) -> subprocess.CompletedProcess:
    cwd.mkdir(parents=True, exist_ok=True)
    return subprocess.run([sys.executable, str(TOOL), *map(str, args)], cwd=cwd, capture_output=True, text=True,
                          encoding="utf-8", errors="replace", timeout=3600)


def compare(label: Path, run_dir: Path, work: Path) -> tuple[subprocess.CompletedProcess, dict]:
    work.mkdir(parents=True, exist_ok=True)
    report = work / f"report_{uuid.uuid4().hex[:8]}.json"
    proc = tool("compare", label, run_dir, "--report", report, cwd=work)
    assert report.is_file(), f"compare wrote no report:\n{said(proc)}"
    return proc, json.loads(report.read_bytes())


class Held:
    """`asrp ...` started as a real process, held at `stage` (see the module docstring)."""

    def __init__(self, args: list, stage: str, cwd: Path):
        self.stage = stage
        self.read_end, write_end = os.pipe()
        if WINDOWS:
            import msvcrt
            handle = msvcrt.get_osfhandle(write_end)
            os.set_handle_inheritable(handle, True)
            value = str(handle)
            extra = {"startupinfo": subprocess.STARTUPINFO(lpAttributeList={"handle_list": [handle]})}
        else:
            os.set_inheritable(write_end, True)
            value = str(write_end)
            extra = {"pass_fds": (write_end,)}
        cwd.mkdir(parents=True, exist_ok=True)
        self.proc = subprocess.Popen(argv(*args), cwd=cwd,
                                     env=env({"ASRP_TEST_BARRIER": stage, "ASRP_TEST_BARRIER_PIPE": value}),
                                     stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, **extra)
        os.close(write_end)

    def report(self) -> dict:
        box = {}

        def read():
            buf = b""
            while not buf.endswith(b"\n"):
                c = os.read(self.read_end, 1)
                if not c:
                    break
                buf += c
            box["line"] = buf

        t = threading.Thread(target=read, daemon=True)
        t.start()
        t.join(WAIT_S)
        if t.is_alive():
            self.proc.kill()
            pytest.fail(f"the child did not reach stage {self.stage} within {WAIT_S} s")
        if not box["line"].endswith(b"\n"):
            out, err = self.proc.communicate(timeout=WAIT_S)
            pytest.fail(f"the child ended without reaching stage {self.stage} (exit {self.proc.returncode})\n"
                        f"stdout: {out.decode('utf-8', 'replace')[-3000:]}\nstderr: {err.decode('utf-8', 'replace')[-3000:]}")
        line = json.loads(box["line"])
        assert line.get("stage") == self.stage and isinstance(line.get("pid"), int) and line.get("path"), line
        return line

    def release(self) -> subprocess.CompletedProcess:
        out, err = self.proc.communicate(input=b"x", timeout=WAIT_S)
        return subprocess.CompletedProcess(self.proc.args, self.proc.returncode, out.decode("utf-8", "replace"),
                                           err.decode("utf-8", "replace"))

    def end_of_file(self) -> int:
        self.proc.communicate(input=b"", timeout=WAIT_S)
        return self.proc.returncode

    def kill(self, pid: int) -> None:
        if WINDOWS:
            k = ctypes.WinDLL("kernel32", use_last_error=True)
            k.OpenProcess.restype = ctypes.c_void_p
            k.OpenProcess.argtypes = (ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32)
            k.TerminateProcess.argtypes = (ctypes.c_void_p, ctypes.c_uint)
            k.WaitForSingleObject.argtypes = (ctypes.c_void_p, ctypes.c_uint32)
            k.CloseHandle.argtypes = (ctypes.c_void_p,)
            h = k.OpenProcess(0x0001 | 0x00100000, False, pid)  # PROCESS_TERMINATE | SYNCHRONIZE
            assert h, f"cannot open process {pid}"
            assert k.TerminateProcess(h, 9)
            k.WaitForSingleObject(h, WAIT_S * 1000)
            k.CloseHandle(h)
        else:
            os.kill(pid, signal.SIGKILL)
        try:
            self.proc.communicate(timeout=WAIT_S)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            self.proc.communicate()


def need_febio():
    if not tb.HAVE_FEBIO:
        pytest.skip("FEBio not installed")


# --- the runs (real FEBio) ---------------------------------------------------------------------------------------


@pytest.fixture(scope="module")
def world(tmp_path_factory) -> dict:
    """S1 copied to a folder of its own and its trajectory kept apart, then: a plain run; a baseline sealed by
    tools/baseline.py capture from a plain run (store outside the repository); the folder imported with
    `asrp scene import-v1` into a store whose path has a space and Chinese; a run from that version; the source
    folder moved away and a second run from the version; and a run from a hand-written store whose version only
    renames two bones to the same label."""
    need_febio()
    root = tmp_path_factory.mktemp("c02_run_revision")
    src = root / "src"
    shutil.copytree(S1, src)
    (root / "motion").mkdir()
    motion = root / "motion" / "trajectory.json"
    shutil.copyfile(S1 / "trajectory.json", motion)
    w = {"root": root, "src": src, "motion": motion}

    w["plain_proc"], w["plain"] = plain_run(src / "scene.json", motion, root / "runs_plain")
    w["plain_proc2"], w["plain2"] = plain_run(src / "scene.json", motion, root / "runs_plain2")
    w["captured"] = tool("capture", "--scene", src / "scene.json", "--motion", motion, "--store", root / "baselines",
                         "--label", "s1", cwd=root)
    w["label"] = root / "baselines" / "s1"

    store = root / "store 库"
    imp = asrp("scene", "import-v1", src, "--store", store, cwd=root)
    w["import_proc"] = imp
    try:
        out = json.loads(imp.stdout) if imp.returncode == 0 else None
    except json.JSONDecodeError:
        out = None
    w["import"] = out
    if out is not None:
        w["store"], w["U"], w["R"] = store, out.get("store_id"), out.get("revision")
        w["b1_proc"], w["b1"] = bound_run(w["R"], motion, store, w["U"], root / "runs_bound1")
        moved = root / "moved_away"
        src.rename(moved)
        w["b2_proc"], w["b2"] = bound_run(w["R"], motion, store, w["U"], root / "runs_bound2")
        moved.rename(src)

    hand = root / "hand store 手写"
    labels = {"bone.skull": SAME_LABEL, "bone.jaw": SAME_LABEL}
    w["hand"], (w["hand_U"], w["hand_R"], w["hand_R2"]) = hand, write_store(hand, S1, labels)
    w["labels"] = labels
    w["b3_proc"], w["b3"] = bound_run(w["hand_R2"], motion, hand, w["hand_U"], root / "runs_bound3")
    return w


def imported(w) -> None:
    """Set-up from ticket 001; its failure is not this ticket's."""
    if w["import"] is None or not isinstance(w.get("R"), str) or not isinstance(w.get("U"), str):
        pytest.fail("SET-UP FAILED (ticket 001, not this ticket): `asrp scene import-v1` did not import S1:\n"
                    + said(w["import_proc"]))


def completed(proc, run_dir) -> Path:
    assert run_dir is not None, f"no run folder\n{said(proc)}"
    assert proc.returncode == 0 and "run COMPLETE" in proc.stdout, said(proc)
    return run_dir


@pytest.fixture
def s1_store(tmp_path) -> dict:
    """A hand-written store holding S1's unedited version (no ticket 001 needed); its path has a space."""
    store = tmp_path / "store s1"
    u, r, _ = write_store(store, S1)
    motion = tmp_path / "motion" / "trajectory.json"
    motion.parent.mkdir()
    shutil.copyfile(S1 / "trajectory.json", motion)
    return {"store": store, "U": u, "R": r, "motion": motion, "runs": tmp_path / "runs", "tmp": tmp_path}


# --- the helpers themselves --------------------------------------------------------------------------------------


def test_C02_run_helpers_reproduce_the_spec_constants_and_write_a_store_in_the_spec_format(tmp_path):
    # spec section 8's pinned values, recomputed from the fixture
    assert sha((S1 / "scene.json").read_bytes()) == S1_SCENE_SHA
    assert sha((S1 / "tissue_tet.json").read_bytes()) == S1_TET_SHA
    assert revision(S1) == S1_REVISION
    assert sorted(closure(S1)) == sorted(S1_REFERENCED)  # the walk finds exactly the judge's inventory
    assert rest_fingerprint(*read_obj(S1 / "tissue.obj")) == S1_TISSUE_FINGERPRINT
    assert canonical(json.loads('{"z":"\\u5507","a":[1.0,-0.0,1e-7]}')).hex() == CANONICAL_SAMPLE_HEX
    assert canonical({"format": "asrp-results-required/1"}) == MARKER_BYTES
    assert file_entry(S1, "tissue_tet.json")["format"] == "asrp-tetmesh/1"
    assert file_entry(S1, "scene.json")["format"] == "asrp-scene/1"
    # a renamed version: only the labels of the two bones change, so R changes and display_names repeat a label
    labels = {"bone.skull": SAME_LABEL, "bone.jaw": SAME_LABEL}
    names = display_names(S1, labels)
    assert names["bone.skull"] == names["bone.jaw"] == SAME_LABEL and names["tissue.tissue"] == "tissue"
    assert set(names) == {r["id"] for r in entities(json.loads((S1 / "scene.json").read_bytes()))}
    assert len(names) == 6  # S1: one tissue, two bones, one driver, two attachments
    assert revision(S1, labels) != S1_REVISION
    # the hand-written store: store.json canonical with a UUIDv4, every blob named by its hash, both versions
    store = tmp_path / "s"
    u, r, r2 = write_store(store, S1, labels)
    assert uuid.UUID(u).version == 4 and (store / "store.json").read_bytes() == canonical(
        {"format": "asrp-store/1", "store_id": u})
    assert r == S1_REVISION and r2 == revision(S1, labels)
    for p in (store / "blobs").iterdir():
        assert sha(p.read_bytes()) == p.name
    assert len(list((store / "blobs").iterdir())) == 5 and len(list((store / "history").iterdir())) == 2
    for rr in (r, r2):
        data = (store / "scenes" / rr / "scene.json").read_bytes()
        assert sha(data) == rr and data == canonical(strict_loads(data))
    # the strict reader refuses what a writer must never produce
    for bad in (b'{"a":1,"a":2}', b'{"a":NaN}', b'{"a":1e999}', b"\xef\xbb\xbf{}"):
        with pytest.raises((ValueError, AssertionError)):
            strict_loads(bad)


# --- the plain run ends with a manifest too ---------------------------------------------------------------------


def test_C02_plain_run_publishes_results_with_the_marker_and_no_binding(world, tmp_path):
    run_dir = completed(world["plain_proc"], world["plain"])
    plain2 = completed(world["plain_proc2"], world["plain2"])
    for f in PHYSICS_FILES:  # guard for the byte comparisons below: two plain runs agree byte for byte
        assert (run_dir / f).read_bytes() == (plain2 / f).read_bytes(), f
    assert (run_dir / MARKER).read_bytes() == MARKER_BYTES  # kept after the run ended (spec 5.1)
    assert not (run_dir / BINDING).exists()  # spec 5 / ticket check 2: U=null, no store binding
    m, data = published(run_dir)
    # spec 5: a plain run can prove R from its archived scene and files; store_id is null
    assert revision(run_dir) == S1_REVISION
    check_manifest(m, run_dir, {"store_id": None, "revision": S1_REVISION, "verification": "archived_v1"})
    prov = read_json(run_dir, "provenance.json")
    assert set(prov["inputs"]) == S1_RUN_INPUTS
    assert not {MARKER, RESULTS, BINDING} & (set(prov["inputs"]) | set(prov["outputs"]))
    # the reader returns the same object; the H a caller holds is the sha256 of the file's bytes
    assert inspect_ok(run_dir, tmp_path) == m
    assert inspect_ok(run_dir / RESULTS, tmp_path, "--expect-sha256", sha(data)) == m
    err = failed_json(inspect(run_dir / RESULTS, "--expect-sha256", "0" * 64, cwd=tmp_path))
    assert err["code"] == "digest_mismatch", err
    print(f"plain run {run_dir} results H {sha(data)} plausibility "
          f"{'PASSED' if m['status']['plausibility_passed'] else 'FAILED'}")


# --- the run from a version ---------------------------------------------------------------------------------------


def test_C02_run_from_a_version_holds_the_imported_bytes_and_compares_with_a_plain_baseline_on_every_verdict(
        world, tmp_path):
    imported(world)
    assert world["captured"].returncode == 0, said(world["captured"])
    assert world["R"] == S1_REVISION  # the version of S1 is the one the spec pins
    for key in ("b1", "b2"):  # b2 ran after the source folder was moved away
        run_dir = completed(world[f"{key}_proc"], world[key])
        for name in ("scene.json", *S1_REFERENCED):  # byte for byte the fixture's files (= the store's blobs)
            assert sha((run_dir / name).read_bytes()) == sha((S1 / name).read_bytes()), name
            assert (world["store"] / "blobs" / sha((S1 / name).read_bytes())).read_bytes() == (run_dir / name).read_bytes()
        assert (run_dir / "trajectory.json").read_bytes() == world["motion"].read_bytes()
        proc, report = compare(world["label"], run_dir, tmp_path / key)
        assert proc.returncode == 0, said(proc)
        for verdict in ("inputs", "geometry", "pc2", "environment"):
            assert report[verdict]["passed"] is True, (verdict, report[verdict])
        assert report["inputs"]["issues"] == []
        m, data = published(run_dir)
        print(f"run from {world['R']} in {world['store']}: {run_dir} results H {sha(data)} plausibility "
              f"{'PASSED' if m['status']['plausibility_passed'] else 'FAILED'}; inputs verdict "
              f"{report['inputs']['passed']}")
    # the comparator can tell: one changed byte in a copied input fails its inputs verdict
    bad = tmp_path / "bad"
    shutil.copytree(world["b1"], bad)
    data = bytearray((bad / "tissue.obj").read_bytes())
    data[-2] = ord("9") if data[-2] != ord("9") else ord("8")
    (bad / "tissue.obj").write_bytes(bytes(data))
    proc, report = compare(world["label"], bad, tmp_path / "bad_report")
    assert proc.returncode != 0 and report["inputs"]["passed"] is False


def test_C02_run_from_a_version_adds_nothing_to_provenance_and_its_physics_bytes_equal_a_plain_run(world):
    imported(world)
    plain = completed(world["plain_proc"], world["plain"])
    run_dir = completed(world["b1_proc"], world["b1"])
    p_prov, b_prov = read_json(plain, "provenance.json"), read_json(run_dir, "provenance.json")
    assert set(b_prov["inputs"]) == S1_RUN_INPUTS == set(p_prov["inputs"])
    assert b_prov["inputs"] == p_prov["inputs"]  # same names, same sha256 and length
    assert set(b_prov["outputs"]) == set(p_prov["outputs"])
    assert not {MARKER, RESULTS, BINDING} & (set(b_prov["inputs"]) | set(b_prov["outputs"]))
    for f in PHYSICS_FILES:
        assert (run_dir / f).read_bytes() == (plain / f).read_bytes(), f
    # the run folder holds what a plain run holds, plus the binding, and nothing else (no private input folder)
    assert files_of(run_dir) - files_of(plain) == {BINDING}
    assert files_of(plain) - files_of(run_dir) == set()
    assert {MARKER, RESULTS} <= files_of(run_dir)
    assert (run_dir / MARKER).read_bytes() == MARKER_BYTES


def test_C02_run_from_a_version_binds_store_and_revision_and_its_manifest_names_them(world, tmp_path):
    imported(world)
    run_dir = completed(world["b1_proc"], world["b1"])
    binding = strict_loads((run_dir / BINDING).read_bytes())
    assert set(binding) == BINDING_KEYS, binding
    assert binding["format"] == "asrp-run-binding/1"
    assert binding["store_id"] == world["U"] and binding["revision"] == world["R"] == S1_REVISION
    assert binding["scene_input_sha256"] == sha((run_dir / "scene.json").read_bytes()) == S1_SCENE_SHA
    assert binding["display_names"] == display_names(S1)
    # the revision is verified against the materialised inputs: the run folder's own files rebuild R
    assert revision(run_dir) == binding["revision"]
    m, data = published(run_dir)
    check_manifest(m, run_dir, {"store_id": world["U"], "revision": world["R"], "verification": "bound_revision"})
    assert BINDING in [f["path"] for f in m["evidence"]]
    assert inspect_ok(run_dir, tmp_path) == m
    assert inspect_ok(run_dir / RESULTS, tmp_path, "--expect-sha256", sha(data)) == m


def test_C02_a_version_that_only_renames_two_bones_to_one_label_runs_and_keeps_the_v1_inputs(world, tmp_path):
    run_dir = completed(world["b3_proc"], world["b3"])
    binding = strict_loads((run_dir / BINDING).read_bytes())
    assert set(binding) == BINDING_KEYS, binding
    assert binding["store_id"] == world["hand_U"] and binding["revision"] == world["hand_R2"]
    assert binding["display_names"] == display_names(S1, world["labels"])  # the full map, the label twice
    assert binding["display_names"]["bone.skull"] == binding["display_names"]["bone.jaw"] == SAME_LABEL
    # labels are not execution names: the declaration in the run folder is S1's, byte for byte
    for name in ("scene.json", *S1_REFERENCED):
        assert (run_dir / name).read_bytes() == (S1 / name).read_bytes(), name
    assert revision(run_dir, world["labels"]) == world["hand_R2"] != revision(run_dir) == S1_REVISION
    m, _ = published(run_dir)
    check_manifest(m, run_dir, {"store_id": world["hand_U"], "revision": world["hand_R2"],
                                "verification": "bound_revision"})
    assert world["captured"].returncode == 0, said(world["captured"])
    proc, report = compare(world["label"], run_dir, tmp_path / "cmp")  # spec 3: renamed version, same inputs
    assert proc.returncode == 0, said(proc)
    assert report["inputs"]["passed"] is True and report["inputs"]["issues"] == []


BINDING_TAMPER = {
    # one label changed in the binding, nothing else: the manifest's evidence digest no longer matches
    "label_changed": ("bytes", None),
    # the binding names another version and the manifest's evidence is re-digested to match it
    "revision_changed_and_redigested": ("redigest", lambda b: b.update(revision="0" * 64)),
    # the labels no longer rebuild R, with the evidence re-digested
    "labels_changed_and_redigested": ("redigest", lambda b: b["display_names"].update({"bone.jaw": "jaw2"})),
}


@pytest.mark.parametrize("case", sorted(BINDING_TAMPER))
def test_C02_a_binding_that_does_not_match_the_run_is_refused_when_the_run_is_read(world, tmp_path, case):
    imported(world)
    run_dir = completed(world["b1_proc"], world["b1"])
    copy = tmp_path / "run"
    shutil.copytree(run_dir, copy)
    how, change = BINDING_TAMPER[case]
    b = strict_loads((copy / BINDING).read_bytes())
    if how == "bytes":
        b["display_names"]["bone.jaw"] = "jaw2"
        (copy / BINDING).write_bytes(json.dumps(b, ensure_ascii=False).encode("utf-8"))
    else:
        change(b)
        (copy / BINDING).write_bytes(json.dumps(b, ensure_ascii=False).encode("utf-8"))
        m = strict_loads((copy / RESULTS).read_bytes())
        m["evidence"] = [file_entry(copy, BINDING) if f["path"] == BINDING else f for f in m["evidence"]]
        (copy / RESULTS).write_bytes(canonical(m))
    before = tree(copy)
    err = failed_json(inspect(copy, cwd=tmp_path))
    assert err["code"] in ({"digest_mismatch"} if how == "bytes" else {"digest_mismatch", "invalid"}), err
    if how == "bytes":
        assert BINDING in json.dumps(err["at"]), err
    assert tree(copy) == before


# --- the stage barriers: when the marker, the binding and the manifest appear -------------------------------------


def test_C02_marker_and_binding_are_written_at_run_start_and_a_cancelled_run_publishes_nothing(s1_store):
    need_febio()
    s = s1_store
    held = Held(bound_args(s["R"], s["motion"], s["store"], s["U"], s["runs"]), "run_started", s["tmp"])
    line = held.report()
    run_dir = Path(line["path"])
    assert run_dir.parent.resolve() == s["runs"].resolve()
    assert (run_dir / MARKER).read_bytes() == MARKER_BYTES
    binding = strict_loads((run_dir / BINDING).read_bytes())
    assert set(binding) == BINDING_KEYS and binding["format"] == "asrp-run-binding/1"
    assert (binding["store_id"], binding["revision"]) == (s["U"], S1_REVISION)
    assert binding["display_names"] == display_names(S1)
    assert binding["scene_input_sha256"] == S1_SCENE_SHA
    assert not (run_dir / "model.log").exists() and not (run_dir / "physics").exists()  # FEBio not started
    (run_dir / "cancel").write_bytes(b"")  # run.CANCEL_FILE: cancel from another process
    proc = held.release()
    assert proc.returncode == 2 and "run CANCELLED" in proc.stdout, said(proc)
    assert read_json(run_dir, "provenance.json")["status"] == "cancelled"
    assert not (run_dir / RESULTS).exists()
    assert (run_dir / MARKER).read_bytes() == MARKER_BYTES
    reads_as_missing(run_dir, s["tmp"])


def test_C02_a_plain_run_writes_the_marker_at_start_and_a_run_stopped_there_reads_as_missing(tmp_path):
    need_febio()
    runs = tmp_path / "runs"
    held = Held(["run", S1 / "scene.json", S1 / "trajectory.json", "--threads", "1", "--runs-dir", runs],
                "run_started", tmp_path)
    run_dir = Path(held.report()["path"])
    assert (run_dir / MARKER).read_bytes() == MARKER_BYTES
    assert not (run_dir / BINDING).exists()
    held.end_of_file()  # the child exits at once
    assert not (run_dir / RESULTS).exists()
    reads_as_missing(run_dir, tmp_path)


def test_C02_a_run_killed_after_its_final_provenance_leaves_the_marker_and_no_manifest(s1_store):
    need_febio()
    s = s1_store
    held = Held(bound_args(s["R"], s["motion"], s["store"], s["U"], s["runs"]), "results_pending", s["tmp"])
    line = held.report()
    run_dir = Path(line["path"])
    prov = read_json(run_dir, "provenance.json")
    assert prov["status"] == "complete" and "run_report.json" in prov["outputs"]  # the final provenance is on disk
    assert not (run_dir / RESULTS).exists()
    reads_as_missing(run_dir, s["tmp"])  # while the child waits: pending is reported as missing, not adapted
    held.kill(line["pid"])
    assert not (run_dir / RESULTS).exists()
    assert (run_dir / MARKER).read_bytes() == MARKER_BYTES
    reads_as_missing(run_dir, s["tmp"])


def test_C02_the_manifest_is_installed_after_the_final_provenance_which_is_not_written_again(s1_store):
    need_febio()
    s = s1_store
    held = Held(bound_args(s["R"], s["motion"], s["store"], s["U"], s["runs"]), "results_pending", s["tmp"])
    run_dir = Path(held.report()["path"])
    at_barrier = {name: (run_dir / name).read_bytes() for name in ("provenance.json", "run_report.json", BINDING)}
    proc = held.release()
    assert proc.returncode == 0 and "run COMPLETE" in proc.stdout, said(proc)
    for name, data in at_barrier.items():
        assert (run_dir / name).read_bytes() == data, f"{name} was written again after the barrier"
    m, _ = published(run_dir)
    check_manifest(m, run_dir, {"store_id": s["U"], "revision": S1_REVISION, "verification": "bound_revision"})
    assert {"path": "provenance.json", "format": "asrp-provenance/1", "bytes": len(at_barrier["provenance.json"]),
            "sha256": sha(at_barrier["provenance.json"])} in m["evidence"]


def test_C02_a_packaging_failure_publishes_nothing_and_is_told_apart_from_a_solver_failure(s1_store):
    need_febio()
    s = s1_store
    held = Held(bound_args(s["R"], s["motion"], s["store"], s["U"], s["runs"]), "results_pending", s["tmp"])
    run_dir = Path(held.report()["path"])
    array = run_dir / "physics" / "display.npy"
    data = bytearray(array.read_bytes())
    data[-1] ^= 0x01  # same length, one bit of the last coordinate: no longer what provenance recorded
    array.write_bytes(bytes(data))
    proc = held.release()
    assert proc.returncode == 1, said(proc)
    # spec 2: a new packaging error is one JSON error object on stderr (the progress lines stay on stdout)
    errors = error_lines(proc.stderr)
    assert len(errors) == 1 and len(proc.stderr.strip().splitlines()) == 1, said(proc)
    assert errors[0]["code"] == "digest_mismatch" and "display.npy" in json.dumps(errors[0]["at"]), errors
    assert "run COMPLETE" not in proc.stdout, said(proc)  # never returned as an attachable success
    assert not (run_dir / RESULTS).exists()
    assert (run_dir / MARKER).read_bytes() == MARKER_BYTES
    reads_as_missing(run_dir, s["tmp"])


@pytest.mark.parametrize("entry", ["plain", "bound"])
def test_C02_a_failed_run_publishes_no_manifest_and_reads_as_missing(s1_store, entry):
    need_febio()
    s = s1_store
    more = ("--timeout", "0.000001")  # an original run option: FEBio is stopped at its first poll -> failed
    if entry == "plain":
        proc, run_dir = plain_run(S1 / "scene.json", s["motion"], s["runs"], *more)
    else:
        proc, run_dir = bound_run(s["R"], s["motion"], s["store"], s["U"], s["runs"], *more)
    assert run_dir is not None, said(proc)
    assert proc.returncode == 1 and "run FAILED" in proc.stdout, said(proc)
    assert error_lines(proc.stderr) == [], "a solver failure must not look like a packaging error"
    assert read_json(run_dir, "provenance.json")["status"] == "failed"
    assert not (run_dir / RESULTS).exists()
    assert (run_dir / MARKER).read_bytes() == MARKER_BYTES
    assert (run_dir / BINDING).exists() is (entry == "bound")
    reads_as_missing(run_dir, s["tmp"])


def test_C02_a_complete_run_whose_plausibility_failed_still_publishes_with_the_failure_visible(tmp_path):
    need_febio()
    # tests/test_baseline.py's cantilever: completes, check (c) fails honestly
    c = cs.write(tmp_path / "beam", size=(20.0, 2.0, 2.0), cells=(10, 1, 1), E=1.0, nu=0.3,
                 attachments=[("root", "skull", "hard", None, lambda v: [i for i, p in enumerate(v) if abs(p[0]) < 1e-9])])
    motion = cs.motion(tmp_path / "beam", cs.still(20), settle=14)
    proc, run_dir = plain_run(c["scene"], motion, tmp_path / "runs")
    assert run_dir is not None and proc.returncode == 1 and "plausibility FAILED" in proc.stdout, said(proc)
    assert read_json(run_dir, "run_report.json")["passed"] is False
    m, data = published(run_dir)
    check_manifest(m, run_dir, {"store_id": None, "revision": revision(run_dir), "verification": "archived_v1"},
                   passed=False)
    assert [x["available"] for x in m["streams"] if x["object_id"] == "tissue.tissue"] == [True, False]
    assert inspect_ok(run_dir / RESULTS, tmp_path, "--expect-sha256", sha(data)) == m


# --- refusals before anything is run ------------------------------------------------------------------------------


def _flip_blob(s):
    path = s["store"] / "blobs" / sha((S1 / "tissue.obj").read_bytes())
    data = bytearray(path.read_bytes())
    data[-2] = ord("9") if data[-2] != ord("9") else ord("8")  # same length
    path.write_bytes(bytes(data))
    return sha((S1 / "tissue.obj").read_bytes()), sha(bytes(data))


def _flip_manifest(s):
    path = s["store"] / "scenes" / s["R"] / "scene.json"
    data = path.read_bytes().replace(b'"display_name":"tissue"', b'"display_name":"tissuX"', 1)
    assert data != path.read_bytes()
    path.write_bytes(data)
    return s["R"], sha(data)


REFUSALS = {
    # name: (argv builder, exit code, code, set-up, check of the error object)
    "wrong_store_id": (lambda s: bound_args(s["R"], s["motion"], s["store"], s["other_U"], s["runs"]), 1,
                       "store_mismatch", None,
                       lambda s, e, x: (e["expected"], e["actual"]) == (s["other_U"], s["U"])),
    "unknown_revision": (lambda s: bound_args("a" * 64, s["motion"], s["store"], s["U"], s["runs"]), 1, "missing",
                         None, lambda s, e, x: "a" * 64 in json.dumps(e)),
    "damaged_blob": (lambda s: bound_args(s["R"], s["motion"], s["store"], s["U"], s["runs"]), 1, "digest_mismatch",
                     # spec 2: the object path, the expected and the measured sha256
                     _flip_blob, lambda s, e, x: (e["expected"], e["actual"]) == x
                     and (x[0] in json.dumps(e["at"]) or "tissue.obj" in json.dumps(e["at"]))),
    "damaged_manifest": (lambda s: bound_args(s["R"], s["motion"], s["store"], s["U"], s["runs"]), 1,
                         "digest_mismatch", _flip_manifest,
                         lambda s, e, x: (e["expected"], e["actual"]) == x and x[0] in json.dumps(e["at"])),
    "missing_store": (lambda s: bound_args(s["R"], s["motion"], s["tmp"] / "no store", s["U"], s["runs"]), 1,
                      "missing", None, lambda s, e, x: not (s["tmp"] / "no store").exists()),
    # ruling H: no --store and no --expect-store-id, so the old text form (code None), not a JSON object
    "revision_without_store": (lambda s: ["run", s["R"], s["motion"], "--runs-dir", s["runs"]], 2, None, None,
                               None),
    "expect_id_without_store": (lambda s: ["run", s["R"], s["motion"], "--expect-store-id", s["U"],
                                           "--runs-dir", s["runs"]], 2, "usage", None, None),
    "feb_with_store": (lambda s: ["run", "--feb", s["feb"], "--store", s["store"], "--runs-dir", s["runs"]], 2,
                       "usage", None, None),
    "feb_with_expect_id": (lambda s: ["run", "--feb", s["feb"], "--expect-store-id", s["U"], "--runs-dir",
                                      s["runs"]], 2, "usage", None, None),
    "feb_with_revision_and_store": (lambda s: bound_args(s["R"], s["motion"], s["store"], s["U"], s["runs"],
                                                         "--feb", s["feb"]), 2, "usage", None, None),
}


@pytest.mark.parametrize("case", sorted(REFUSALS))
def test_C02_a_bad_store_revision_or_option_mix_is_refused_before_anything_runs(s1_store, case):
    s = dict(s1_store, other_U=str(uuid.uuid4()))
    s["feb"] = s["tmp"] / "standin.feb"
    s["feb"].write_bytes(b"<febio_spec/>\n")  # never read: the options are refused first
    make, exit_code, code, setup, check = REFUSALS[case]
    found = setup(s) if setup else None
    before = tree(s["store"])
    proc = asrp(*make(s), cwd=s["tmp"])
    if code is None:  # ruling H: a usage error outside the store form keeps the old `ERROR  ...` text on stdout
        assert proc.returncode == exit_code, said(proc)
        errors = [ln for ln in proc.stdout.splitlines() if ln.startswith("ERROR")]
        assert errors, f"no ERROR line on stdout:\n{said(proc)}"
        assert any("--store" in ln for ln in errors), f"the ERROR line must say --store is needed:\n{said(proc)}"
        assert json_objects(proc.stderr) == [], f"a run without --store printed a JSON error object:\n{said(proc)}"
    else:
        err = failed_json(proc, exit_code)
        assert err["code"] == code, err
        if check is not None:
            assert check(s, err, found), err
    no_run_folder(s["runs"])
    assert tree(s["store"]) == before  # a damaged blob stays as it is; nothing is repaired or added


# --- revision of ticket 007 (REVISION_006r3_007r1, rulings G to I) --------------------------------------------------
# G: a plain run (no --store) keeps the old way of failing to start: an `ERROR  <message>` line and `run NOT STARTED`
# on stdout, exit 1, no JSON object; the file named relative to the scene's folder. The store form of the same four
# inputs keeps the JSON error object (spec section 2). Both forms are side by side below, one case name per input.


def _flip_last_digit(path: Path) -> None:
    data = bytearray(path.read_bytes())
    data[-2] = ord("9") if data[-2] != ord("9") else ord("8")  # same length, another digest
    path.write_bytes(bytes(data))


def _plain_missing_scene(folder: Path) -> tuple[Path, str]:
    return folder / "nope.json", "nope.json"


def _plain_missing_dependency(folder: Path) -> tuple[Path, str]:
    (folder / "jaw.obj").unlink()
    return folder / "scene.json", "jaw.obj"


def _plain_dependency_digest(folder: Path) -> tuple[Path, str]:
    _flip_last_digit(folder / "jaw.obj")
    assert sha((folder / "jaw.obj").read_bytes()) != sha((S1 / "jaw.obj").read_bytes())
    return folder / "scene.json", "jaw.obj"


def _plain_scene_not_json(folder: Path) -> tuple[Path, str]:
    (folder / "scene.json").write_bytes(b"{oops")
    return folder / "scene.json", "scene.json"


PLAIN_NOT_STARTED = {
    "scene_missing": _plain_missing_scene,
    "dependency_missing": _plain_missing_dependency,
    "dependency_digest_differs": _plain_dependency_digest,
    "scene_not_json": _plain_scene_not_json,
}


def json_objects(text: str) -> list:
    """Every line of text that parses as a JSON object."""
    out = []
    for line in text.splitlines():
        try:
            value = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(value, dict):
            out.append(value)
    return out


@pytest.mark.parametrize("case", sorted(PLAIN_NOT_STARTED))
def test_C02_rev_g_a_plain_run_that_cannot_start_says_error_and_not_started(s1_store, case):
    s = s1_store
    folder = s["tmp"] / "scene folder"
    shutil.copytree(S1, folder)
    scene, name = PLAIN_NOT_STARTED[case](folder)
    proc = asrp("run", scene, s["motion"], "--threads", "1", "--runs-dir", s["runs"], cwd=s["tmp"])
    assert proc.returncode == 1, said(proc)
    lines = proc.stdout.splitlines()
    errors = [ln for ln in lines if ln.startswith("ERROR")]
    assert errors, f"no ERROR line on stdout:\n{said(proc)}"
    assert "run NOT STARTED" in lines, said(proc)
    assert json_objects(proc.stderr) == [], f"a plain run printed a JSON error object:\n{said(proc)}"
    assert any(name in ln for ln in errors), f"the ERROR line must name {name}:\n{said(proc)}"
    offending = folder / name
    text = proc.stdout + proc.stderr
    for form in {str(offending), offending.as_posix(), str(offending.resolve()), offending.resolve().as_posix()}:
        assert form.lower() not in text.lower(), f"an absolute path of {name} is printed:\n{said(proc)}"
    no_run_folder(s["runs"])


def _store_unknown_revision(s) -> tuple[str, set]:
    return "b" * 64, {"missing"}


def _store_blob_missing(s) -> tuple[str, set]:
    (s["store"] / "blobs" / sha((S1 / "jaw.obj").read_bytes())).unlink()
    return s["R"], {"missing"}


def _store_blob_damaged(s) -> tuple[str, set]:
    _flip_last_digit(s["store"] / "blobs" / sha((S1 / "jaw.obj").read_bytes()))
    return s["R"], {"digest_mismatch"}


def _store_manifest_not_json(s) -> tuple[str, set]:
    (s["store"] / "scenes" / s["R"] / "scene.json").write_bytes(b"{oops")
    return s["R"], {"digest_mismatch", "invalid"}


STORE_NOT_STARTED = {  # the same four inputs, in the store form where one exists
    "scene_missing": _store_unknown_revision,
    "dependency_missing": _store_blob_missing,
    "dependency_digest_differs": _store_blob_damaged,
    "scene_not_json": _store_manifest_not_json,
}


@pytest.mark.parametrize("case", sorted(STORE_NOT_STARTED))
def test_C02_rev_g_the_same_inputs_through_a_store_keep_the_json_error(s1_store, case):
    s = s1_store
    r, codes = STORE_NOT_STARTED[case](s)
    proc = asrp(*bound_args(r, s["motion"], s["store"], s["U"], s["runs"]), cwd=s["tmp"])
    err = failed_json(proc)
    assert err["code"] in codes, err
    assert "run NOT STARTED" not in proc.stdout
    no_run_folder(s["runs"])


def test_C02_rev_h_a_plain_run_without_a_trajectory_keeps_the_old_error_line(s1_store):
    s = s1_store
    # the old `ERROR  Give ...` line on stdout, exit 2, no JSON object
    proc = asrp("run", S1 / "scene.json", "--runs-dir", s["runs"], cwd=s["tmp"])
    assert proc.returncode == 2, said(proc)
    assert any(ln.startswith("ERROR") for ln in proc.stdout.splitlines()), said(proc)
    assert json_objects(proc.stderr) == [] and json_objects(proc.stdout) == [], said(proc)
    no_run_folder(s["runs"])


def test_C02_rev_h_a_plain_run_with_an_unknown_option_keeps_the_old_text(s1_store):
    s = s1_store
    # the old text (an ERROR line, or the old argument parser's usage error), exit 2, no JSON object
    proc = asrp("run", S1 / "scene.json", s["motion"], "--bogus", "--runs-dir", s["runs"], cwd=s["tmp"])
    assert proc.returncode == 2, said(proc)
    assert json_objects(proc.stderr) == [] and json_objects(proc.stdout) == [], said(proc)
    assert "--bogus" in proc.stdout + proc.stderr, said(proc)
    assert (any(ln.startswith("ERROR") for ln in proc.stdout.splitlines())
            or "error: unrecognized arguments" in proc.stderr), said(proc)
    no_run_folder(s["runs"])


def test_C02_rev_h_with_store_a_usage_error_is_one_json_object(s1_store):
    s = s1_store
    for args in (["run", s["R"], "--store", s["store"], "--runs-dir", s["runs"]],
                 ["run", s["R"], s["motion"], "--bogus", "--store", s["store"], "--runs-dir", s["runs"]]):
        err = failed_json(asrp(*args, cwd=s["tmp"]), 2)
        assert err["code"] == "usage", err
    no_run_folder(s["runs"])


def test_C02_rev_i_a_trajectory_error_in_a_run_from_a_revision_names_the_trajectory(s1_store):
    s = s1_store
    motion = s["tmp"] / "motion" / "zero_fps.json"
    data = json.loads(s["motion"].read_bytes())
    data["fps"] = 0
    motion.write_text(json.dumps(data), encoding="utf-8", newline="\n")
    err = failed_json(asrp(*bound_args(s["R"], motion, s["store"], s["U"], s["runs"]), cwd=s["tmp"]))
    assert err["code"] == "invalid", err
    assert "zero_fps.json" in json.dumps(err["at"]), err
    assert s["R"] not in json.dumps(err["at"]), err
    no_run_folder(s["runs"])


# --- --feb keeps its old meaning -----------------------------------------------------------------------------------


def test_C02_feb_runs_keep_their_old_behaviour_and_publish_no_manifest(tmp_path):
    need_febio()
    proc, plain = plain_run(S1 / "scene.json", S1 / "trajectory.json", tmp_path / "runs_plain")
    assert plain is not None and proc.returncode == 0, said(proc)
    shutil.copyfile(plain / "model.feb", tmp_path / "standin.feb")
    proc = asrp("run", "--feb", tmp_path / "standin.feb", "--threads", "1", "--runs-dir", tmp_path / "runs_feb",
                cwd=tmp_path)
    run_dir = one_folder(tmp_path / "runs_feb")
    assert run_dir is not None and proc.returncode == 0 and "run COMPLETE" in proc.stdout, said(proc)
    # spec 5: --feb has no scene, so it gets no marker, no binding and no manifest
    assert not {MARKER, BINDING, RESULTS} & files_of(run_dir)
