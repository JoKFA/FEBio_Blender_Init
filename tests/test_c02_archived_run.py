"""C02 / T-44 ticket 006: `asrp results inspect <run folder>` on a complete run folder of today's `asrp run`.

The command must return the results manifest of SPEC section 5 for an archived v1 run (subject kind legacy_run,
order scope archived_reference), say truthfully what an old run does not have (no build, no session, no parent
state, not continuable), and change nothing in the folder. A known point must be found again by (object, surface,
layer, absolute frame) by following the manifest (SPEC 5.1, last paragraph).

The run folders are made by the real command, `asrp run <scene.json> <motion.json>`, on the small synthetic box of
tests/test_baseline.py (a hard group on the fixed skull, a spring group on a turning plate, a landmark layer), so a
run has both layers and both PC2 caches. No lab data is needed; without FEBio the run tests skip.

Where expected values come from (never from the product's output):
- every File (length, sha256) from hashlib on the bytes on disk; formats by the rules of SPEC 5.2;
- the subject id from hashlib on provenance.json (SPEC 5.1); the revision R from the archived scene.json and the
  files it refers to, by the formula of SPEC section 1 (the helper is checked against the R the spec pins on S1);
- frames, fps, shapes and values from trajectory.json (json), the .npy arrays (numpy, allow_pickle=False) and the
  PC2 caches (struct); rest geometry from the archived OBJ parsed here; the fingerprint by the formula of SPEC
  section 4 (checked against the constant pinned on S1);
- rigid tracks from trajectory.json's own driver matrices (a fixed bone: identity);
- the controlled run: a real run whose arrays are replaced here by values chosen here (absolute frame 1, row 2:
  physics z = 2 mm, final z = 5 mm; frame 0 row 2 moved off the rest OBJ), caches rewritten with struct and the
  provenance digests resealed here, so the records agree and only the values are ours.

Today's run folders have no results.json. Once a later ticket makes `asrp run` publish results.json and the
results-required marker, `historical` strips those two files, so the folder is again what a run made before this
card looks like, and the tests keep testing the read-only adapter.
"""

import hashlib
import json
import math
import os
import shutil
import struct
import subprocess
import sys
from pathlib import Path

import cube_scene as cs
import numpy as np
import pytest
import test_baseline as tb

REPO = Path(__file__).resolve().parents[1]
S1 = REPO / "tests" / "fixtures" / "s1"
ERROR_CODES = {"usage", "unsupported_format", "invalid", "missing", "digest_mismatch", "store_mismatch",
               "selection_mismatch", "layer_unavailable", "order_unverified", "conflict", "io"}
PC2_HEAD = "<12siiffi"  # SPEC section 6 / playback.write_pc2
IDENTITY = [1.0, 0.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0, 1.0]
ROOT_KEYS = {"format", "subject", "scene", "coordinates", "producer", "evidence", "status", "timeline", "surfaces",
             "streams", "rigid_tracks"}  # SPEC 5.1 table
STREAM_KEYS = {"object_id", "surface_id", "layer", "available", "reason", "producer", "header", "array", "dtype",
               "shape", "first_row"}
COORDINATES = {"length_unit": "mm", "up": "Z", "space": "world", "vertex_order": "source_rows_0_based"}  # SPEC 4
TISSUE, TISSUE_SURFACE = "tissue.tissue", "surface.tissue.tissue.rest"  # SPEC 1: kind + "." + key; surface.<id>.rest
ROW, FRAME = 2, 1  # the known point of ticket 006 check 2


# --- independent helpers ----------------------------------------------------------------------------------


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def canonical(value) -> bytes:
    """C of SPEC section 1."""
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode("utf-8")


def read_obj(path: Path) -> tuple[list, list]:
    """Vertices (source rows) and polygons (0-based) of an OBJ, as SPEC 4 reads it."""
    points, faces = [], []
    for line in path.read_text(encoding="utf-8").splitlines():
        words = line.split()
        if words[:1] == ["v"]:
            points.append([float(x) for x in words[1:4]])
        if words[:1] == ["f"]:
            faces.append([int(x.split("/")[0]) - 1 for x in words[1:]])
    return points, faces


def rest_fingerprint(vertices, faces) -> str:
    """reference_sha256 of SPEC section 4."""
    def u(n):
        return struct.pack("<Q", n)
    raw = b"ASRP-REST-1\0" + u(len(vertices))
    raw += b"".join(struct.pack("<3d", *((float(x) if x else 0.0) for x in v)) for v in vertices)
    raw += u(len(faces)) + b"".join(u(len(f)) + b"".join(u(int(i)) for i in f) for f in faces)
    return sha(raw)


def blob(data: bytes, purpose: str, fmt: str) -> dict:
    return {"purpose": purpose, "format": fmt, "bytes": len(data), "sha256": sha(data)}


GROUPS = (("tissue", "soft_tissues"), ("bone", "bones"), ("anchor", "anchors"), ("driver", "drivers"),
          ("attachment", "attachments"))


def revision(root: Path) -> str:
    """R of SPEC section 1 for the scene.json in root and the files it refers to (tissue and bone OBJ, the tissue's
    tet mesh, the landmark weights), computed here from the bytes."""
    scene = (root / "scene.json").read_bytes()
    v1 = json.loads(scene)
    entities = []
    for kind, group in GROUPS:
        for row in v1.get(group) or []:
            oid = kind + "." + row["name"]
            entities.append({"id": oid, "kind": kind, "legacy_key": row["name"], "display_name": row["name"],
                             "surface_id": f"surface.{oid}.rest" if kind in ("tissue", "bone") else None})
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
        data = json.loads((root / w).read_bytes())
        add(w, "landmark_binding", "asrp-skin/1" if isinstance(data, dict) and data.get("format") == "asrp-skin/1"
            else "opaque-v1")
    files = [{"path": p, "blob": blob((root / p).read_bytes(), *refs[p])} for p in sorted(refs)]
    manifest = {"format": "asrp-v1-revision/1", "scene": blob(scene, "scene_declaration", "asrp-scene/1"),
                "files": files, "entities": entities}
    return sha(canonical(manifest))


def file_format(rel: str, data: bytes) -> str:
    """File.format by SPEC 5.2."""
    suffix = rel.rsplit(".", 1)[-1].lower()
    fixed = {"npy": "npy", "obj": "obj", "pc2": "pc2/1", "feb": "feb"}
    if suffix in fixed:
        return fixed[suffix]
    assert suffix == "json", rel  # nothing else is recorded by a v1 run
    d = json.loads(data)
    if isinstance(d, dict):
        if d.get("format") == "asrp-tetmesh":
            version = d["format_version"]  # compared by value, as the writer does: 1.0 is version 1 (ruling A)
            if isinstance(version, float) and version.is_integer():
                version = int(version)
            return f"asrp-tetmesh/{version}"
        for key in ("format", "format_version"):
            if isinstance(d.get(key), str):
                return d[key]
    return "json"


def file_entry(root: Path, rel: str) -> dict:
    """File={path,format,bytes,sha256} of SPEC 5.1."""
    data = (root / rel).read_bytes()
    return {"path": rel, "format": file_format(rel, data), "bytes": len(data), "sha256": sha(data)}


def pc2_bytes(frames: np.ndarray) -> bytes:
    """A PC2 written with struct: 32-byte header, then float32 frame by frame, row by row, xyz."""
    t, v, _ = frames.shape
    flat = np.asarray(frames, dtype=np.float64).ravel().tolist()
    return struct.pack(PC2_HEAD, b"POINTCACHE2\0", 1, v, 0.0, 1.0, t) + struct.pack(f"<{len(flat)}f", *flat)


def load(root: Path, rel: str) -> np.ndarray:
    return np.load(root / rel, allow_pickle=False)


def save(root: Path, rel: str, array: np.ndarray) -> None:
    with (root / rel).open("wb") as f:
        np.save(f, array, allow_pickle=False)


def read_json(root: Path, rel: str):
    return json.loads((root / rel).read_text(encoding="utf-8"))


def edit_json(root: Path, rel: str, change) -> None:
    d = read_json(root, rel)
    change(d)
    (root / rel).write_text(json.dumps(d, indent=2) + "\n", encoding="utf-8", newline="\n")


def reseal(root: Path) -> None:
    """Make provenance.json's recorded digests true again after a file was changed on purpose, so that only the
    check under test can find the change."""
    def change(prov):
        for group in ("inputs", "outputs"):
            for name in prov[group]:
                data = (root / name).read_bytes()
                prov[group][name] = {"sha256": sha(data), "bytes": len(data)}
    edit_json(root, "provenance.json", change)


def tree(root: Path) -> dict:
    """Every file's bytes and every directory under root, to show that nothing was written."""
    return {p.relative_to(root).as_posix(): (p.read_bytes() if p.is_file() else "<dir>") for p in sorted(root.rglob("*"))}


def historical(run_dir: Path) -> Path:
    """A run folder as a run made before this card leaves it (see the module docstring)."""
    for name in ("results.json", "results-required.json"):
        (run_dir / name).unlink(missing_ok=True)
    return run_dir


# --- running things -----------------------------------------------------------------------------------------


def inspect(target: Path, *extra, cwd: Path, env: dict | None = None) -> subprocess.CompletedProcess:
    """The real entry point, `asrp results inspect`, as a subprocess, from a working folder of its own."""
    cwd.mkdir(parents=True, exist_ok=True)
    return subprocess.run([sys.executable, "-m", "asrp_core.cli", "results", "inspect", str(target), *map(str, extra)],
                          cwd=cwd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=600,
                          env=env)


def said(proc: subprocess.CompletedProcess) -> str:
    return f"exit {proc.returncode}\nstdout: {proc.stdout[-3000:]}\nstderr: {proc.stderr[-3000:]}"


def succeeded(proc: subprocess.CompletedProcess) -> dict:
    """SPEC section 2: exit 0, stdout is one UTF-8 JSON object and a LF."""
    assert proc.returncode == 0, said(proc)
    assert proc.stdout.endswith("\n") and proc.stdout.count("\n") == 1, said(proc)
    manifest = json.loads(proc.stdout)
    assert isinstance(manifest, dict)
    return manifest


def refused(proc: subprocess.CompletedProcess, codes, where=None, exit_code: int = 1, root: Path | None = None) -> dict:
    """SPEC section 2: no success output; stderr is exactly one JSON object {code,message,at,expected,actual} + LF.
    where: a name (or names) of which one must be in `at`, the file the error is about.
    root: the run folder, whose absolute path must not appear in `at` or `message` (revision 1, ruling 10)."""
    codes = {codes} if isinstance(codes, str) else set(codes)
    assert proc.returncode == exit_code, said(proc)
    assert proc.stdout == "", said(proc)
    assert proc.stderr.endswith("\n") and proc.stderr.count("\n") == 1, said(proc)  # one object, no traceback
    err = json.loads(proc.stderr)
    assert set(err) == {"code", "message", "at", "expected", "actual"}, err
    assert err["code"] in ERROR_CODES and err["code"] in codes, err
    if where is not None:
        names = [where] if isinstance(where, str) else list(where)
        assert any(n in str(err["at"]) for n in names), f"the error must point at one of {names}: {err}"
    if root is not None:
        text = str(err["at"]) + "\n" + str(err["message"])
        for form in {str(root), root.as_posix(), str(root.resolve()), root.resolve().as_posix()}:
            assert form.lower() not in text.lower(), f"an absolute path of the run folder leaks: {err}"
    return err


def real_run(scene: Path, motion: Path, runs_dir: Path, exit_code: int = 0) -> Path:
    proc, run_dir = tb.asrp_run(scene, motion, runs_dir)
    assert run_dir is not None, tb.said(proc)
    if exit_code == 0:
        assert proc.returncode == 0, tb.said(proc)
    return historical(run_dir)


def copy_run(run_dir: Path, where: Path) -> Path:
    shutil.copytree(run_dir, where)
    return where


# --- the run folders (real `asrp run`) ----------------------------------------------------------------------


def _need_febio():
    if not tb.HAVE_FEBIO:
        pytest.skip("FEBio not installed")


@pytest.fixture(scope="module")
def two_layers(tmp_path_factory) -> Path:
    """The box with a landmark layer: physics and final arrays and both PC2 caches."""
    _need_febio()
    root = tmp_path_factory.mktemp("c02_two_layers")
    scene, motion, _ = tb.lip_box(root / "box")
    return real_run(scene, motion, root / "runs")


@pytest.fixture(scope="module")
def physics_only(tmp_path_factory) -> Path:
    """The same box without a landmark layer: no final layer is produced."""
    _need_febio()
    root = tmp_path_factory.mktemp("c02_physics_only")
    scene, motion, _ = tb.lip_box(root / "box", landmarks=False)
    return real_run(scene, motion, root / "runs")


@pytest.fixture(scope="module")
def failed_check(tmp_path_factory) -> Path:
    """A run that completes with a failed plausibility check (status complete, passed false); the cantilever of
    tests/test_baseline.py, whose check (c) fails honestly."""
    _need_febio()
    root = tmp_path_factory.mktemp("c02_failed_check")
    c = cs.write(root / "beam", size=(20.0, 2.0, 2.0), cells=(10, 1, 1), E=1.0, nu=0.3,
                 attachments=[("root", "skull", "hard", None, lambda v: [i for i, p in enumerate(v) if abs(p[0]) < 1e-9])])
    motion = cs.motion(root / "beam", cs.still(20), settle=14)
    proc, run_dir = tb.asrp_run(c["scene"], motion, root / "runs")
    assert proc.returncode == 1 and "plausibility FAILED" in proc.stdout, tb.said(proc)
    return historical(run_dir)


@pytest.fixture(scope="module")
def failed_run(tmp_path_factory) -> Path:
    """A run that fails (the plate jumps 2.5 rad in one frame): no results are written."""
    _need_febio()
    root = tmp_path_factory.mktemp("c02_failed_run")
    c = cs.write(root / "bad", cells=(3, 3, 3), hinge=(tb.PIVOT, tb.AXIS), attachments=[
        ("top", "skull", "hard", None, tb.at_z(10.0)), ("bottom", "plate", "hard", None, tb.at_z(0.0))])
    motion = cs.motion(root / "bad", cs.turn(6, 1, -2.5, tb.PIVOT, tb.AXIS))
    proc, run_dir = tb.asrp_run(c["scene"], motion, root / "runs")
    assert proc.returncode != 0 and run_dir is not None and not (run_dir / "physics").exists(), tb.said(proc)
    return historical(run_dir)


def controlled(run_dir: Path, where: Path) -> Path:
    """A copy of a real two-layer run whose values at the known point are chosen here (ticket 006 check 2):
    absolute frame 1, row 2 is (1,1,2) mm in physics and (1,1,5) mm in final; on frame 0 row 2 sits 0.5 mm above the
    rest OBJ in both layers, so the first displayed frame is not the rest surface. Caches follow the arrays
    (float32 by struct); provenance digests are resealed."""
    root = copy_run(run_dir, where)
    rest, _ = read_obj(root / "tissue.obj")
    off = np.array(rest[ROW]) + [0.0, 0.0, 0.5]
    for layer, z, cache in (("physics", 2.0, "playback.pc2"), ("final", 5.0, "playback_final.pc2")):
        a = load(root, f"{layer}/display.npy").copy()
        a[0, ROW] = off
        a[FRAME, ROW] = [1.0, 1.0, z]
        save(root, f"{layer}/display.npy", a)
        (root / cache).write_bytes(pc2_bytes(a))
    reseal(root)
    return root


# --- what the manifest must say -----------------------------------------------------------------------------


def expected(root: Path) -> dict:
    """The manifest's checkable content, from the run folder's own files only."""
    prov_bytes = (root / "provenance.json").read_bytes()
    prov = json.loads(prov_bytes)
    report = read_json(root, "run_report.json")
    v1 = read_json(root, "scene.json")
    traj = read_json(root, "trajectory.json")
    closure = set(prov["inputs"]) | set(prov["outputs"]) | {"provenance.json"}  # SPEC 5.2: run evidence closure
    if (root / "scene-binding.json").is_file():
        closure.add("scene-binding.json")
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
                    shape = list(load(root, arr).shape)
                    assert shape == [t, len(verts), 3], shape
                    streams.append({"object_id": oid, "surface_id": fid, "layer": layer, "available": True,
                                    "reason": None, "producer": producer, "header": file_entry(root, head),
                                    "array": file_entry(root, arr), "dtype": "float64", "shape": shape,
                                    "first_row": 0})
                else:  # fixed reason codes (SPEC 5.1 for bones; coordinator ruling for a layer not applied)
                    reason = ({"physics": "legacy_no_vertex_array", "final": "no_display_postprocess"}[layer]
                              if kind == "bone" else "landmark_layer_not_applied")
                    streams.append({"object_id": oid, "surface_id": fid, "layer": layer, "available": False,
                                    "reason": reason, "producer": None, "header": None, "array": None, "dtype": None, "shape": None,
                                    "first_row": None})
            if kind == "bone":
                motion = (traj["drivers"][row["driver"]] if row["motion"] == "prescribed" else [IDENTITY] * t)
                tracks.append({"object_id": oid, "surface_id": fid, "producer": "v1.driver_motion",
                               "transforms": motion})
    return {
        "subject": {"kind": "legacy_run", "id": "legacy-run." + sha(prov_bytes), "recorded_run_id": prov["run_id"],
                    "session_id": None, "state_id": None, "parent_state_id": None, "build_id": None,
                    "absent_reason": "not_recorded_by_v1", "continuable": False},
        "scene": {"store_id": None, "revision": revision(root), "verification": "archived_v1"},
        "producer": {"adapter": "asrp-legacy-results/1", "software": prov.get("software")},
        "evidence": [file_entry(root, p) for p in sorted(closure)],
        "execution": prov["status"],
        "passed": report["passed"],
        "timeline": {"fps": fps, "absolute_frames": list(range(t)), "seconds": [i / fps for i in range(t)]},
        "surfaces": surfaces,
        "streams": streams,
        "rigid_tracks": tracks,
    }


def check_run_manifest(m: dict, root: Path):
    """Everything ticket 006 and SPEC 5.1/5.2 pin for a complete archived v1 run."""
    exp = expected(root)
    assert set(m) == ROOT_KEYS, sorted(m)
    assert m["format"] == "asrp-results/1"
    assert m["subject"] == exp["subject"]  # no invented build/session/state/parent id, not continuable
    assert m["scene"] == exp["scene"]
    assert m["coordinates"] == COORDINATES
    assert m["producer"] == exp["producer"]
    assert m["evidence"] == exp["evidence"]

    st = m["status"]
    assert set(st) == {"execution", "plausibility_passed", "verification_scope", "warnings"}
    assert st["execution"] == exp["execution"] == "complete"
    assert st["plausibility_passed"] is exp["passed"]
    assert st["verification_scope"] == "archived_reference"
    assert isinstance(st["warnings"], list) and all(isinstance(w, str) for w in st["warnings"])

    tl = m["timeline"]
    assert set(tl) == {"fps", "absolute_frames", "seconds"}
    assert tl == exp["timeline"]  # explicit absolute frames 0..T-1 and binary64 i/fps, exactly
    assert all(math.isfinite(x) for x in tl["seconds"]) and tl["fps"] > 0

    assert [{k: s[k] for k in ("object_id", "surface_id", "reference_sha256", "rest")} for s in m["surfaces"]] \
        == exp["surfaces"]
    for s in m["surfaces"]:
        assert set(s) == {"object_id", "surface_id", "reference_sha256", "rest", "order_scope"}
        assert s["order_scope"] in {"archived_reference", "bundle_only", "unverified"}
    assert m["surfaces"][0]["object_id"] == TISSUE and m["surfaces"][0]["order_scope"] == "archived_reference"

    streams = m["streams"]
    assert all(set(x) == STREAM_KEYS for x in streams), streams
    keys = [(x["object_id"], x["surface_id"], x["layer"]) for x in streams]
    assert len(set(keys)) == len(keys)  # no key twice
    assert streams == exp["streams"]  # every field, reason included
    for x in streams:
        if x["available"]:
            assert x["reason"] is None
        else:
            assert isinstance(x["reason"], str) and x["reason"].strip(), x  # a stated reason
        if x["object_id"].startswith("bone."):  # SPEC 5.1: bones have no vertex array and no display post-process
            assert x["reason"] == {"physics": "legacy_no_vertex_array", "final": "no_display_postprocess"}[x["layer"]]

    for track in m["rigid_tracks"]:
        assert set(track) == {"object_id", "surface_id", "producer", "transforms"}
    assert m["rigid_tracks"] == exp["rigid_tracks"]
    assert all(len(x) == 16 for track in m["rigid_tracks"] for x in track["transforms"])

    text = json.dumps(m, ensure_ascii=False)  # nothing tied to this machine or this opening
    for form in (str(root), root.as_posix(), str(root).replace("\\", "\\\\")):
        assert form not in text


def lookup(m: dict, root: Path, obj: str, surface: str, layer: str, frame: int):
    """The look-up of SPEC 5.1, done here by following the manifest: the surface must belong to the object, the
    frame is found exactly in the timeline (never the nearest, never clamped), the array File must match the bytes
    on disk, and the row is array[first_row + j]. None when the stream is not available."""
    assert [s for s in m["surfaces"] if s["object_id"] == obj and s["surface_id"] == surface], (obj, surface)
    hits = [x for x in m["streams"] if (x["object_id"], x["surface_id"], x["layer"]) == (obj, surface, layer)]
    assert len(hits) == 1, hits
    x = hits[0]
    if not x["available"]:
        return None
    frames = m["timeline"]["absolute_frames"]
    assert frames.count(frame) == 1
    j = frames.index(frame)
    data = (root / x["array"]["path"]).read_bytes()
    assert len(data) == x["array"]["bytes"] and sha(data) == x["array"]["sha256"]
    array = load(root, x["array"]["path"])
    assert array.dtype == np.float64 and list(array.shape) == x["shape"]
    return array[x["first_row"] + j]


# --- the helpers themselves ---------------------------------------------------------------------------------


def test_C02_archived_helpers_reproduce_the_constants_the_spec_pins_on_s1():
    # SPEC section 8: S1's revision R, tissue fingerprint and canonical sample
    assert revision(S1) == "dc84936c4a28aeb2c76ffa4cbe7c0f23178764043ecc2915a94000ba60b35c8b"
    points, faces = read_obj(S1 / "tissue.obj")
    assert (len(points), len(faces)) == (58, 112)
    assert rest_fingerprint(points, faces) == "b2a2dfd932a121cd1f3c0a3a4c65e2ae16dfe9f97e63db58b0f8b5b2ab96e680"
    sample = canonical(json.loads('{"z":"\\u5507","a":[1.0,-0.0,1e-7]}'))
    assert sample.hex() == "7b2261223a5b312e302c2d302e302c31652d30375d2c227a223a22e59487227d"
    assert file_entry(S1, "tissue_tet.json")["format"] == "asrp-tetmesh/1"
    assert file_entry(S1, "tissue_tet.json")["sha256"] == "3f44da1fa34bbf8549f0305c2860d62c32ed2b47ca99acff2a5c80c2a9f38600"
    assert file_entry(S1, "scene.json")["format"] == "asrp-scene/1"


def test_C02_archived_helpers_reseal_and_cache_writer_hold_on_a_real_run(two_layers, physics_only, failed_check,
                                                                          tmp_path):
    root = copy_run(two_layers, tmp_path / "run")
    prov = read_json(root, "provenance.json")
    # the struct cache writer gives the real producer's caches byte for byte (float32 of the float64 arrays)
    for layer, cache in (("physics", "playback.pc2"), ("final", "playback_final.pc2")):
        assert pc2_bytes(load(root, f"{layer}/display.npy")) == (root / cache).read_bytes()
    # reseal makes a changed file's record true again and leaves the others as they were
    a = load(root, "physics/display.npy").copy()
    a[3, 0, 0] += 1.0
    save(root, "physics/display.npy", a)
    reseal(root)
    after = read_json(root, "provenance.json")
    assert after["outputs"]["physics/display.npy"]["sha256"] == sha((root / "physics/display.npy").read_bytes()) \
        != prov["outputs"]["physics/display.npy"]["sha256"]
    assert {k: v for k, v in after["outputs"].items() if k != "physics/display.npy"} == \
        {k: v for k, v in prov["outputs"].items() if k != "physics/display.npy"}
    assert after["inputs"] == prov["inputs"]
    # the expectation builder works on the real runs and finds what the run folder holds
    for run, layers in ((two_layers, 2), (physics_only, 1), (failed_check, 1)):
        exp = expected(run)
        t = read_json(run, "trajectory.json")["frames"]
        assert len(exp["streams"]) == 6 and sum(x["available"] for x in exp["streams"]) == layers
        assert exp["timeline"]["absolute_frames"] == list(range(t)) and len(exp["rigid_tracks"]) == 2
        assert "provenance.json" in [f["path"] for f in exp["evidence"]] and len(exp["scene"]["revision"]) == 64
        assert [len(track["transforms"]) for track in exp["rigid_tracks"]] == [t, t]
    assert exp["passed"] is False and expected(two_layers)["passed"] is True
    # the controlled run holds the values chosen for it
    c = controlled(two_layers, tmp_path / "controlled")
    assert load(c, "physics/display.npy")[FRAME, ROW].tolist() == [1.0, 1.0, 2.0]
    assert load(c, "final/display.npy")[FRAME, ROW].tolist() == [1.0, 1.0, 5.0]
    assert load(c, "physics/display.npy")[0, ROW].tolist() != read_obj(c / "tissue.obj")[0][ROW]


# --- the manifest of a complete run -------------------------------------------------------------------------


def test_C02_a_real_two_layer_run_gives_the_archived_manifest_and_writes_nothing(two_layers, tmp_path):
    root = copy_run(two_layers, tmp_path / "run")
    before = tree(tmp_path)
    first = inspect(root, cwd=tmp_path / "work")
    m = succeeded(first)
    check_run_manifest(m, root)
    assert [x["available"] for x in m["streams"]] == [True, True, False, False, False, False]
    assert [s["object_id"] for s in m["surfaces"]] == [TISSUE, "bone.skull", "bone.plate"]
    # the two bones share their OBJ bytes; they stay two objects told apart by their ids
    assert m["surfaces"][1]["reference_sha256"] == m["surfaces"][2]["reference_sha256"]
    second = inspect(root, cwd=tmp_path / "work")
    assert second.stdout == first.stdout  # the same object, the same bytes
    after = tree(tmp_path)
    assert after.pop("work") == "<dir>" and after == before  # no results.json, no store, no cache, anywhere


def test_C02_a_known_point_is_read_back_by_object_surface_layer_and_absolute_frame(two_layers, tmp_path):
    root = copy_run(two_layers, tmp_path / "run")
    m = succeeded(inspect(root, cwd=tmp_path / "work"))
    physics, final = load(root, "physics/display.npy"), load(root, "final/display.npy")
    for frame in range(physics.shape[0]):
        assert lookup(m, root, TISSUE, TISSUE_SURFACE, "physics", frame).tobytes() == physics[frame].tobytes()
        assert lookup(m, root, TISSUE, TISSUE_SURFACE, "final", frame).tobytes() == final[frame].tobytes()
    assert not np.array_equal(physics[FRAME], final[FRAME])  # the two layers really differ, so a swap would show


def test_C02_the_controlled_run_reads_back_z_2_and_5_mm_and_keeps_the_obj_as_rest(two_layers, tmp_path):
    root = controlled(two_layers, tmp_path / "run")
    before = tree(root)
    m = succeeded(inspect(root, cwd=tmp_path / "work"))
    check_run_manifest(m, root)
    assert lookup(m, root, TISSUE, TISSUE_SURFACE, "physics", FRAME)[ROW].tolist() == [1.0, 1.0, 2.0]
    assert lookup(m, root, TISSUE, TISSUE_SURFACE, "final", FRAME)[ROW].tolist() == [1.0, 1.0, 5.0]
    rest, faces = read_obj(root / "tissue.obj")
    shown0 = lookup(m, root, TISSUE, TISSUE_SURFACE, "physics", 0)
    assert shown0[ROW].tolist() == (np.array(rest[ROW]) + [0.0, 0.0, 0.5]).tolist() != rest[ROW]
    # the rest surface is the archived OBJ, never the first displayed frame
    tissue = m["surfaces"][0]
    assert tissue["rest"] == file_entry(root, "tissue.obj")
    assert tissue["reference_sha256"] == rest_fingerprint(rest, faces) != rest_fingerprint(shown0.tolist(), faces)
    # the subject id follows provenance.json's bytes, which were resealed
    assert m["subject"]["id"] == "legacy-run." + sha((root / "provenance.json").read_bytes())
    assert m["subject"]["id"] != "legacy-run." + sha((two_layers / "provenance.json").read_bytes())
    assert tree(root) == before


def test_C02_moving_the_run_folder_keeps_the_manifest_and_its_digest(two_layers, tmp_path):
    root = copy_run(two_layers, tmp_path / "run")
    first = inspect(root, cwd=tmp_path / "work")
    m = succeeded(first)
    h = sha(canonical(m))  # SPEC section 2: a folder is checked by the H of its virtual manifest, C-encoded
    moved = tmp_path / "moved 运行" / "elsewhere"
    moved.parent.mkdir()
    shutil.move(str(root), str(moved))
    again = inspect(moved, cwd=tmp_path / "work")
    assert succeeded(again) == m and again.stdout == first.stdout
    check_run_manifest(m, moved)
    # the archived run id stays the recorded one, not the folder's new name
    assert m["subject"]["recorded_run_id"] == two_layers.name != moved.name
    assert succeeded(inspect(moved, "--expect-sha256", h, cwd=tmp_path / "work")) == m
    wrong = "0" * 64
    before = tree(moved)
    err = refused(inspect(moved, "--expect-sha256", wrong, cwd=tmp_path / "work"), "digest_mismatch")
    assert err["expected"] == wrong and err["actual"] == h
    assert tree(moved) == before


def test_C02_a_run_without_a_landmark_layer_states_why_final_is_unavailable(physics_only, tmp_path):
    root = copy_run(physics_only, tmp_path / "run")
    assert read_json(root, "run_report.json")["landmark_layer"]["applied"] is False
    before = tree(root)
    m = succeeded(inspect(root, cwd=tmp_path / "work"))
    check_run_manifest(m, root)
    final = m["streams"][1]
    assert (final["object_id"], final["layer"], final["available"]) == (TISSUE, "final", False)
    assert not any("final" in f["path"] for f in m["evidence"])
    # the final query fails explicitly; physics is never served in its place
    assert lookup(m, root, TISSUE, TISSUE_SURFACE, "final", FRAME) is None
    assert lookup(m, root, TISSUE, TISSUE_SURFACE, "physics", FRAME).tobytes() == \
        load(root, "physics/display.npy")[FRAME].tobytes()
    assert tree(root) == before


def test_C02_a_complete_run_whose_checks_failed_still_plays_and_says_so(failed_check, tmp_path):
    root = copy_run(failed_check, tmp_path / "run")
    report = read_json(root, "run_report.json")
    assert report["status"] == "complete" and report["passed"] is False  # the fixture is what it claims
    before = tree(root)
    m = succeeded(inspect(root, cwd=tmp_path / "work"))
    check_run_manifest(m, root)
    assert m["status"]["execution"] == "complete" and m["status"]["plausibility_passed"] is False
    assert m["streams"][0]["available"] is True
    assert m["subject"]["continuable"] is False
    assert tree(root) == before


def test_C02_a_failed_run_publishes_nothing(failed_run, tmp_path):
    root = copy_run(failed_run, tmp_path / "run")
    assert read_json(root, "provenance.json")["status"] == "failed"
    before = tree(tmp_path)
    proc = inspect(root, cwd=tmp_path / "work")
    refused(proc, ERROR_CODES - {"usage"}, where=("provenance.json", "run_report.json"))
    assert "legacy-run." not in proc.stderr
    after = tree(tmp_path)
    after.pop("work", None)
    assert after == before


# --- refusals: a record says a file exists, the file is missing, changed or contradicts another record --------


def _swap(root: Path, a: str, b: str):
    da, db = (root / a).read_bytes(), (root / b).read_bytes()
    (root / a).write_bytes(db)
    (root / b).write_bytes(da)


def _with_array(root: Path, layer: str, change, header=None, cache: bool = True):
    """Replace a layer's array (and its header and cache to match, unless told otherwise)."""
    a = change(load(root, f"{layer}/display.npy").copy())
    save(root, f"{layer}/display.npy", a)
    if header:
        edit_json(root, f"{layer}/display.json", header)
    if cache:
        (root / {"physics": "playback.pc2", "final": "playback_final.pc2"}[layer]).write_bytes(pc2_bytes(a))


def _nan(a):
    a[5, 3, 1] = np.nan
    return a


def _bump_pc2(root: Path):
    """One float32 in the last frame of the final cache moved by one unit in the last place."""
    raw = bytearray((root / "playback_final.pc2").read_bytes())
    _, _, v, _, _, t = struct.unpack(PC2_HEAD, raw[:32])
    at = 32 + 12 * ((t - 1) * v + ROW) + 8
    x = np.float32(struct.unpack("<f", raw[at:at + 4])[0])
    raw[at:at + 4] = struct.pack("<f", float(np.nextafter(x, np.float32(np.inf))))
    (root / "playback_final.pc2").write_bytes(bytes(raw))


def _drop_final(root: Path):
    """Remove the final layer from disk and from every record except the report, which still says it was applied."""
    shutil.rmtree(root / "final")
    (root / "playback_final.pc2").unlink()
    edit_json(root, "playback.json", lambda d: d.pop("versions"))
    edit_json(root, "provenance.json", lambda d: [d["outputs"].pop(k) for k in
                                                  ("final/display.json", "final/display.npy", "playback_final.pc2")])


LAYER_FILES = ("physics/display.npy", "final/display.npy", "playback.pc2", "playback_final.pc2")
FPS_FILES = ("physics/display.json", "final/display.json", "playback.json", "trajectory.json", "scene.json")

# name: (change made to a copy of the two-layer run, reseal provenance afterwards, allowed codes, `at` names one of)
CORRUPT = {
    "layer_arrays_swapped": (lambda r: _swap(r, "physics/display.npy", "final/display.npy"), False,
                             "digest_mismatch", LAYER_FILES[:2]),
    "layer_arrays_swapped_and_resealed": (lambda r: _swap(r, "physics/display.npy", "final/display.npy"), True,
                                          {"invalid", "order_unverified"}, LAYER_FILES),
    "layer_caches_swapped_and_resealed": (lambda r: _swap(r, "playback.pc2", "playback_final.pc2"), True,
                                          {"invalid", "order_unverified"}, LAYER_FILES),
    "header_fps_changed": (lambda r: edit_json(r, "physics/display.json", lambda d: d.update(fps=25.0)), True,
                           "invalid", FPS_FILES),
    "playback_fps_changed": (lambda r: edit_json(r, "playback.json", lambda d: d.update(fps=25.0)), True,
                             "invalid", FPS_FILES),
    "trajectory_fps_changed": (lambda r: edit_json(r, "trajectory.json", lambda d: d.update(fps=25)), True,
                               "invalid", FPS_FILES),
    "header_frame_count_changed": (lambda r: edit_json(r, "final/display.json", lambda d: d.update(frames=9)), True,
                                   "invalid", ("final/display.json", "final/display.npy", "trajectory.json")),
    "playback_frame_count_changed": (lambda r: edit_json(r, "playback.json", lambda d: d.update(frame_count=9)),
                                     True, "invalid", ("playback.json", "trajectory.json")),
    "report_moved_away": (lambda r: (r / "run_report.json").unlink(), False, "missing", "run_report.json"),
    "landmark_binding_moved_away": (lambda r: (r / "skin_mm.json").unlink(), False, "missing", "skin_mm.json"),
    "final_array_moved_away": (lambda r: (r / "final/display.npy").unlink(), False, "missing", "final/display.npy"),
    "physics_cache_moved_away": (lambda r: (r / "playback.pc2").unlink(), False, "missing", "playback.pc2"),
    "bone_obj_moved_away": (lambda r: (r / "skull.obj").unlink(), False, "missing", "skull.obj"),
    "header_mesh_changed": (lambda r: edit_json(r, "final/display.json", lambda d: d.update(mesh="skull.obj")), True,
                            "invalid", "final/display.json"),
    "playback_point_order_swapped": (
        lambda r: edit_json(r, "playback.json", lambda d: d.update(vertices=[d["vertices"][1], d["vertices"][0],
                                                                             *d["vertices"][2:]])),
        True, {"invalid", "order_unverified"}, ("playback.json", "tissue.obj")),
    "array_truncated": (lambda r: (r / "physics/display.npy").write_bytes((r / "physics/display.npy").read_bytes()[:-100]),
                        True, "invalid", "physics/display.npy"),
    "array_not_finite": (lambda r: _with_array(r, "physics", _nan), True, "invalid",
                         ("physics/display.npy", "playback.pc2")),
    "array_float32": (lambda r: _with_array(r, "physics", lambda a: a.astype(np.float32)), True, "invalid",
                      "physics/display.npy"),  # its cache is unchanged: float32 of float32 values is the same
    "array_extra_frame": (lambda r: _with_array(r, "final", lambda a: np.concatenate([a, a[-1:]]),
                                                lambda d: d.update(frames=9, shape=[9, d["vertex_count"], 3])),
                          True, "invalid", ("final/display", "trajectory.json", "playback_final.pc2")),
    "array_vertex_dropped": (lambda r: _with_array(r, "physics", lambda a: a[:, :-1],
                                                   lambda d: d.update(vertex_count=d["vertex_count"] - 1,
                                                                      shape=[d["frames"], d["vertex_count"] - 1, 3])),
                             True, "invalid", ("physics/display", "playback.pc2", "tissue.obj")),
    "array_header_shape_lies": (lambda r: _with_array(r, "physics", lambda a: a[:, :-1], cache=False), True,
                                "invalid", ("physics/display", "playback.pc2")),
    "cache_one_float32_off": (_bump_pc2, True, "invalid", "playback_final.pc2"),
    # playback.json's source.feb_sha256: revision 1, ruling 9 (its own test below, digest_mismatch)
    "report_status_failed": (lambda r: edit_json(r, "run_report.json", lambda d: d.update(status="failed")), True,
                             "invalid", ("run_report.json", "provenance.json")),
    "report_run_id_other": (lambda r: edit_json(r, "run_report.json", lambda d: d.update(run_id="another-run")), True,
                            "invalid", ("run_report.json", "provenance.json")),
    "provenance_mode_stand_in": (lambda r: edit_json(r, "provenance.json", lambda d: d.update(mode="stand-in")), False,
                                 {"invalid", "unsupported_format"}, "provenance.json"),
    "final_recorded_by_report_but_gone": (_drop_final, True, {"invalid", "missing"},
                                          ("run_report.json", "final/display", "playback_final.pc2")),
    "results_required_marker_without_results": (
        lambda r: (r / "results-required.json").write_bytes(canonical({"format": "asrp-results-required/1"})), False,
        "missing", "results-required.json"),  # revision 1, ruling 10: `at` is the marker
}


@pytest.mark.parametrize("case", list(CORRUPT))
def test_C02_a_broken_or_contradicting_run_folder_is_refused_and_left_as_it_is(two_layers, tmp_path, case):
    change, do_reseal, codes, where = CORRUPT[case]
    root = copy_run(two_layers, tmp_path / "run")
    change(root)
    if do_reseal:
        reseal(root)
    before = tree(root)
    proc = inspect(root, cwd=tmp_path / "work")
    refused(proc, codes, where, root=root)
    assert "legacy_bundle" not in proc.stderr  # a broken complete run is not quietly read as a package
    assert tree(root) == before  # the bad bytes stay; nothing is repaired, re-exported or published


def test_C02_one_changed_byte_names_the_file_and_both_digests(two_layers, tmp_path):
    root = copy_run(two_layers, tmp_path / "run")
    recorded = read_json(root, "provenance.json")["outputs"]["final/display.npy"]["sha256"]
    raw = bytearray((root / "final/display.npy").read_bytes())
    raw[-1] ^= 0x01  # the last byte of the last float64: same length, still a valid array
    (root / "final/display.npy").write_bytes(bytes(raw))
    actual = sha(bytes(raw))
    before = tree(root)
    err = refused(inspect(root, cwd=tmp_path / "work"), "digest_mismatch", "final/display.npy")
    assert recorded in json.dumps(err["expected"]) and actual in json.dumps(err["actual"]), err
    assert tree(root) == before


@pytest.mark.parametrize("status", ["failed", "cancelled", "running"])
def test_C02_a_run_recorded_as_not_complete_publishes_nothing(two_layers, tmp_path, status):
    # SPEC 5: failed, cancelled and running runs never publish results, even if result files are still there
    root = copy_run(two_layers, tmp_path / "run")
    edit_json(root, "provenance.json", lambda d: d.update(status=status))
    before = tree(root)
    proc = inspect(root, cwd=tmp_path / "work")
    refused(proc, ERROR_CODES - {"usage"}, "provenance.json")
    assert "legacy-run." not in proc.stderr and "legacy_bundle" not in proc.stderr
    assert tree(root) == before


def test_C02_final_files_present_while_the_report_says_no_layer_is_refused(physics_only, two_layers, tmp_path):
    # SPEC 5.1: final is published only when the binding, run_report.landmark_layer.applied, final/display.* and the
    # cache agree; files that exist and contradict the records are damage, not a quieter manifest
    root = copy_run(physics_only, tmp_path / "run")
    shutil.copytree(two_layers / "final", root / "final")
    shutil.copyfile(two_layers / "playback_final.pc2", root / "playback_final.pc2")
    before = tree(root)
    refused(inspect(root, cwd=tmp_path / "work"), {"invalid"}, ("final/display", "playback_final.pc2", "run_report.json"))
    assert tree(root) == before


# --- revision 1 of ticket 006 (the coordinator's REVISION_006 rulings 1 to 11) -----------------------------
# Built as the reviewer built them: a real run folder, exactly one thing changed, the affected provenance digests
# resealed with hashlib so the digest check is not what refuses it, then the real command.


def refuse_case(root: Path, work: Path, codes, where, env=None) -> dict:
    """Run the command on a prepared folder: refused as given, the folder byte for byte as it was."""
    before = tree(root)
    proc = inspect(root, cwd=work, env=env)
    err = refused(proc, codes, where, root=root)
    assert "Traceback" not in proc.stderr and "legacy_bundle" not in proc.stderr
    assert tree(root) == before
    return err


def set_skin(root: Path, data: bytes) -> None:
    """Replace the landmark weights and the digest scene.json declares for them, so the declaration still holds."""
    (root / "skin_mm.json").write_bytes(data)
    edit_json(root, "scene.json", lambda d: d["landmarks"]["weights"].update(sha256=sha(data)))


def _skin(root: Path, change) -> bytes:
    skin = read_json(root, "skin_mm.json")
    change(skin)
    return json.dumps(skin).encode("utf-8")


RULING_1 = {
    # name: (change, the record that is missing or wrong)
    "no_landmark_motion": (lambda r: edit_json(r, "trajectory.json", lambda d: d.pop("landmarks")), "trajectory.json"),
    "unknown_landmark_name": (
        lambda r: edit_json(r, "trajectory.json", lambda d: d["landmarks"]["names"].__setitem__(1, "lm_unknown")),
        "trajectory.json"),
    "one_weights_row_missing": (lambda r: set_skin(r, _skin(r, lambda s: s["weights"].pop())), "skin_mm.json"),
    "weights_file_empty_object": (lambda r: set_skin(r, b"{}"), "skin_mm.json"),
    "weights_names_in_another_order": (lambda r: set_skin(r, _skin(r, lambda s: s["names"].reverse())),
                                       ("skin_mm.json", "scene.json")),
}


@pytest.mark.parametrize("case", list(RULING_1))
def test_C02_rev1_r1_final_needs_what_the_writer_needs(two_layers, tmp_path, case):
    change, where = RULING_1[case]
    root = copy_run(two_layers, tmp_path / "run")
    change(root)
    reseal(root)
    assert read_json(root, "run_report.json")["landmark_layer"]["applied"] is True
    refuse_case(root, tmp_path / "work", "invalid", where)


RULING_2 = {
    # name: (change to playback.json, allowed codes)
    "top_level_topology": (lambda d: d.update(topology="fixed topology note"), "unsupported_format"),
    "material_named_after_a_bone": (lambda d: d.update(materials=["skull"]), "invalid"),
    "node_ids_filled_with_solver_nodes": (lambda d: d.update(node_ids=list(range(1, len(d["vertices"]) + 1))),
                                          "invalid"),
    "face_material_index_off": (lambda d: d.update(face_materials=[1] * len(d["faces"])), "invalid"),
}


@pytest.mark.parametrize("case", list(RULING_2))
def test_C02_rev1_r2_playback_json_is_the_one_the_writer_writes(two_layers, tmp_path, case):
    change, codes = RULING_2[case]
    root = copy_run(two_layers, tmp_path / "run")
    edit_json(root, "playback.json", change)
    reseal(root)
    refuse_case(root, tmp_path / "work", codes, "playback.json")


@pytest.mark.parametrize("output", ["physics/positions.json", "physics/positions.npy"])
def test_C02_rev1_r3_an_output_the_writer_always_records_must_be_recorded(two_layers, tmp_path, output):
    root = copy_run(two_layers, tmp_path / "run")
    edit_json(root, "provenance.json", lambda d: d["outputs"].pop(output))
    assert (root / output).is_file()  # the file is still there; only its record is gone
    refuse_case(root, tmp_path / "work", "invalid", "provenance.json")


def test_C02_rev1_r3_a_one_frame_run_is_refused(two_layers, tmp_path):
    # the writer refuses a one-frame trajectory (generate.build), so such a run folder cannot be a real one
    root = copy_run(two_layers, tmp_path / "run")

    def one_frame(d):
        d["frames"] = 1
        d["drivers"] = {k: v[:1] for k, v in d["drivers"].items()}
        d["landmarks"]["translations_mm"] = d["landmarks"]["translations_mm"][:1]
    edit_json(root, "trajectory.json", one_frame)
    for layer in ("physics", "final"):
        _with_array(root, layer, lambda a: a[:1], lambda d: d.update(frames=1, shape=[1, d["vertex_count"], 3]))
    edit_json(root, "playback.json", lambda d: d.update(frame_count=1))
    reseal(root)
    refuse_case(root, tmp_path / "work", "invalid",
                ("trajectory.json", "physics/display", "final/display", "playback"))


def test_C02_rev1_r4_a_driven_body_whose_first_frame_is_not_the_rest_pose_is_refused(two_layers, tmp_path):
    # the plate is driven and holds the spring attachment "bottom"; generate.build refuses frame 0 off identity
    root = copy_run(two_layers, tmp_path / "run")
    moved = list(IDENTITY)
    moved[3] = 1.0  # 1 mm along x, row-major translation
    edit_json(root, "trajectory.json", lambda d: d["drivers"]["plate_drive"].__setitem__(0, moved))
    reseal(root)
    refuse_case(root, tmp_path / "work", "invalid", "trajectory.json")


# TICKET-007-REPLACE: ruling 5 holds only until ticket 007 teaches the reader to verify scene-binding.json. The
# author of ticket 007's tests replaces this test with the real check of the binding.
@pytest.mark.parametrize("content", [
    canonical({"format": "asrp-run-binding/1", "store_id": None, "revision": "0" * 64, "display_names": {},
               "scene_input_sha256": "0" * 64}),
    b"{oops"], ids=["well_formed", "broken"])
def test_C02_rev1_r5_TICKET_007_REPLACE_a_scene_binding_is_never_accepted_unread(two_layers, tmp_path, content):
    root = copy_run(two_layers, tmp_path / "run")
    (root / "scene-binding.json").write_bytes(content)
    refuse_case(root, tmp_path / "work", "unsupported_format", "scene-binding.json")


def test_C02_rev1_r6_a_recorded_failure_beside_complete_is_refused(two_layers, tmp_path):
    root = copy_run(two_layers, tmp_path / "run")
    edit_json(root, "provenance.json", lambda d: d.update(failure={"frame": None, "message": "FEBio stopped"}))
    refuse_case(root, tmp_path / "work", "invalid", "provenance.json")


def _flip_check(d):
    d["checks"]["b"]["passed"] = False  # passed stays true: the writer's rule makes it false


def _flip_passed(d):
    assert all(c["passed"] is not False for c in d["checks"].values()) and d["checks"]["a"]["passed"] is True
    d["passed"] = False  # every check is true or not run: the writer's rule makes it true


@pytest.mark.parametrize("change", [_flip_check, _flip_passed], ids=["one_check_failed", "passed_flipped"])
def test_C02_rev1_r6_passed_must_follow_the_checks_by_the_writers_rule(two_layers, tmp_path, change):
    root = copy_run(two_layers, tmp_path / "run")
    edit_json(root, "run_report.json", change)
    reseal(root)
    refuse_case(root, tmp_path / "work", "invalid", "run_report.json")


@pytest.mark.parametrize("field", ["start_nan", "rate_infinite"])
def test_C02_rev1_r7_a_cache_header_with_a_non_finite_number_is_an_error_not_a_traceback(two_layers, tmp_path, field):
    # ruling 7 through a run folder (the package file belongs to another author): start at byte 20, rate at 24
    root = copy_run(two_layers, tmp_path / "run")
    raw = bytearray((root / "playback.pc2").read_bytes())
    at, value = (20, float("nan")) if field == "start_nan" else (24, float("inf"))
    raw[at:at + 4] = struct.pack("<f", value)
    (root / "playback.pc2").write_bytes(bytes(raw))
    assert not math.isfinite(struct.unpack(PC2_HEAD, bytes(raw[:32]))[3 if at == 20 else 4])
    reseal(root)
    refuse_case(root, tmp_path / "work", "invalid", "playback.pc2")


def test_C02_rev1_r8a_reading_writes_no_temporary_file(two_layers, tmp_path):
    root = copy_run(two_layers, tmp_path / "run")
    temp = tmp_path / "temp"
    temp.mkdir()
    env = {**os.environ, "TEMP": str(temp), "TMP": str(temp), "TMPDIR": str(temp)}
    control = tmp_path / "control"  # the write-time check below can see a file made and removed again
    control.mkdir()
    was = control.stat().st_mtime_ns
    subprocess.run([sys.executable, "-c", "import tempfile; tempfile.TemporaryDirectory().cleanup()"], check=True,
                   env={**env, "TEMP": str(control), "TMP": str(control), "TMPDIR": str(control)})
    assert list(control.iterdir()) == [] and control.stat().st_mtime_ns != was
    before = tree(root)
    stamp = temp.stat().st_mtime_ns  # a folder's write time moves when an entry is made in it, even if removed again
    check_run_manifest(succeeded(inspect(root, cwd=tmp_path / "work", env=env)), root)
    assert list(temp.iterdir()) == []  # nothing left behind
    assert temp.stat().st_mtime_ns == stamp, "a temporary file or folder was made and removed while reading"
    assert tree(root) == before


def test_C02_rev1_r8b_reading_does_not_run_todays_import_check(two_layers, tmp_path):
    # scene.check refuses a name outside ASCII letters, digits, _ - . (it goes into the FEBio input); an attachment's
    # name is only a label in a finished run, and no file, digest or format the reader checks depends on it
    root = copy_run(two_layers, tmp_path / "run")
    edit_json(root, "scene.json", lambda d: d["attachments"][0].update(name="top hold"))
    reseal(root)
    before = tree(root)
    m = succeeded(inspect(root, cwd=tmp_path / "work"))
    check_run_manifest(m, root)  # R from the archived bytes as they are, by the import's formula
    assert tree(root) == before


def test_C02_rev1_r9_the_playback_model_digest_is_a_digest_mismatch_with_both_values(two_layers, tmp_path):
    root = copy_run(two_layers, tmp_path / "run")
    edit_json(root, "playback.json", lambda d: d["source"].update(feb_sha256="0" * 64))
    reseal(root)
    err = refuse_case(root, tmp_path / "work", "digest_mismatch", "playback.json")
    assert err["expected"] == "0" * 64 and err["actual"] == sha((root / "model.feb").read_bytes()), err


def test_C02_rev1_r9_the_declared_tet_content_digest_is_a_digest_mismatch_with_both_values(two_layers, tmp_path):
    root = copy_run(two_layers, tmp_path / "run")
    real = read_json(root, "tissue_tet.json")["content_sha256"]  # what the tet file records for its content
    declared = "1" * 64
    edit_json(root, "scene.json", lambda d: d["soft_tissues"][0]["tet_mesh"].update(content_sha256=declared))
    reseal(root)
    err = refuse_case(root, tmp_path / "work", "digest_mismatch", "scene.json")
    assert err["expected"] == declared and err["actual"] == real, err


def test_C02_rev1_r10_a_reversed_face_points_at_faces(two_layers, tmp_path):
    root = copy_run(two_layers, tmp_path / "run")
    edit_json(root, "playback.json", lambda d: d["faces"][0].reverse())
    reseal(root)
    err = refuse_case(root, tmp_path / "work", "invalid", "playback.json")
    assert "faces" in str(err["at"]) and "vertices" not in str(err["at"]), err


def test_C02_rev1_r10_an_unknown_trajectory_version_is_unsupported(two_layers, tmp_path):
    root = copy_run(two_layers, tmp_path / "run")
    edit_json(root, "trajectory.json", lambda d: d.update(format_version="asrp-trajectory/9"))
    reseal(root)
    refuse_case(root, tmp_path / "work", "unsupported_format", "trajectory.json")


def test_C02_rev1_r10_a_number_no_float_can_hold_in_the_trajectory_is_invalid(two_layers, tmp_path):
    root = copy_run(two_layers, tmp_path / "run")
    edit_json(root, "trajectory.json", lambda d: d["landmarks"]["translations_mm"][3][0].__setitem__(0, 123456.25))
    text = (root / "trajectory.json").read_text(encoding="utf-8")
    assert text.count("123456.25") == 1
    (root / "trajectory.json").write_text(text.replace("123456.25", "1e999"), encoding="utf-8", newline="\n")
    reseal(root)
    refuse_case(root, tmp_path / "work", "invalid", "trajectory.json")


def test_C02_rev1_r10_a_display_header_of_another_version_is_reported_before_its_files(two_layers, tmp_path):
    # an older or newer layout has other files; the version is what is wrong, not the array it does not have
    root = copy_run(two_layers, tmp_path / "run")
    edit_json(root, "physics/display.json", lambda d: d.update(format="asrp-display/3"))
    (root / "physics/display.npy").unlink()
    edit_json(root, "provenance.json", lambda d: d["outputs"].pop("physics/display.npy"))
    reseal(root)
    refuse_case(root, tmp_path / "work", "unsupported_format", "physics/display.json")


def test_C02_rev1_r10_an_empty_folder_is_missing_at_the_folder_given(tmp_path):
    (tmp_path / "empty").mkdir()
    # given as a relative name, so `at` can name it without an absolute path
    proc = inspect(Path("empty"), cwd=tmp_path)
    err = refused(proc, "missing", "empty", root=tmp_path / "empty")
    assert list((tmp_path / "empty").iterdir()) == []
    assert err["at"] in ("empty", "empty/", "./empty"), err


@pytest.mark.skipif(sys.platform != "win32", reason="an exclusive open is a Windows sharing mode")
def test_C02_rev1_r10_a_member_held_open_exclusively_is_io_with_its_relative_name(two_layers, tmp_path):
    import ctypes
    from ctypes import wintypes

    root = copy_run(two_layers, tmp_path / "run")
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateFileW.restype = wintypes.HANDLE
    kernel32.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
                                     wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
    generic_read, no_sharing, open_existing = 0x80000000, 0, 3
    handle = kernel32.CreateFileW(str(root / "run_report.json"), generic_read, no_sharing, None, open_existing, 0, None)
    assert handle not in (None, wintypes.HANDLE(-1).value), ctypes.get_last_error()
    try:
        with pytest.raises(PermissionError):  # the hold is real: this process cannot read it either
            (root / "run_report.json").read_bytes()
        refused(inspect(root, cwd=tmp_path / "work"), "io", "run_report.json", root=root)
    finally:
        kernel32.CloseHandle(handle)


def _respell(old: str, new: str):
    def change(d):
        d["outputs"] = {(new if k == old else k): v for k, v in d["outputs"].items()}
    return change


def test_C02_rev1_r11_an_output_name_with_a_backslash_is_invalid(two_layers, tmp_path):
    root = copy_run(two_layers, tmp_path / "run")
    edit_json(root, "provenance.json", _respell("physics/display.json", "physics\\display.json"))
    refuse_case(root, tmp_path / "work", "invalid", "provenance.json")


def test_C02_rev1_r11_one_file_listed_under_two_spellings_is_invalid(two_layers, tmp_path):
    root = copy_run(two_layers, tmp_path / "run")
    edit_json(root, "provenance.json", lambda d: d["outputs"].update({"PLAYBACK.json": d["outputs"]["playback.json"]}))
    refuse_case(root, tmp_path / "work", "invalid", "provenance.json")


# --- breakages the verifier made one at a time that the tests above did not catch ------------------------------


def test_C02_rev1_v1_the_recorded_length_is_checked_on_its_own(two_layers, tmp_path):
    root = copy_run(two_layers, tmp_path / "run")
    edit_json(root, "provenance.json", lambda d: d["outputs"]["playback.json"].update(
        bytes=d["outputs"]["playback.json"]["bytes"] + 1))  # sha256 left right
    refuse_case(root, tmp_path / "work", "invalid", ("provenance.json", "playback.json"))


def test_C02_rev1_v2_the_trajectory_fps_must_equal_the_scene_solver_fps(two_layers, tmp_path):
    root = copy_run(two_layers, tmp_path / "run")
    edit_json(root, "trajectory.json", lambda d: d.update(fps=25))
    reseal(root)
    refuse_case(root, tmp_path / "work", "invalid", "trajectory.json")


def test_C02_rev1_v3_a_two_layer_run_whose_playback_lost_versions_is_refused(two_layers, tmp_path):
    root = copy_run(two_layers, tmp_path / "run")
    edit_json(root, "playback.json", lambda d: d.pop("versions"))
    reseal(root)
    refuse_case(root, tmp_path / "work", "invalid", "playback.json")


def test_C02_rev1_v3_a_physics_only_run_whose_playback_gained_versions_is_refused(physics_only, tmp_path):
    root = copy_run(physics_only, tmp_path / "run")
    edit_json(root, "playback.json", lambda d: d.update(versions={"physics": "playback.pc2",
                                                                  "final": "playback_final.pc2"}))
    reseal(root)
    refuse_case(root, tmp_path / "work", "invalid", "playback.json")


def test_C02_rev1_v4_bytes_after_the_end_of_an_array_are_refused(two_layers, tmp_path):
    root = copy_run(two_layers, tmp_path / "run")
    path = root / "physics/display.npy"
    path.write_bytes(path.read_bytes() + b"\0" * 24)  # the array itself and its cache still agree
    assert np.array_equal(np.load(path, allow_pickle=False), load(two_layers, "physics/display.npy"))
    reseal(root)
    refuse_case(root, tmp_path / "work", "invalid", "physics/display.npy")


def test_C02_rev1_v5_timeline_fps_is_a_float_even_when_the_trajectory_wrote_an_integer(two_layers, tmp_path):
    root = copy_run(two_layers, tmp_path / "run")
    assert type(read_json(root, "trajectory.json")["fps"]) is int  # the real run's trajectory says 30, not 30.0
    proc = inspect(root, cwd=tmp_path / "work")
    m = succeeded(proc)
    assert type(m["timeline"]["fps"]) is float and '"fps":30.0' in proc.stdout.replace(" ", ""), proc.stdout[:300]
    # the digest computed here with a float fps (ruling 15) is the one the command accepts
    mine = json.loads(json.dumps(m))
    mine["timeline"]["fps"] = float(read_json(root, "trajectory.json")["fps"])
    assert canonical(mine).count(b'"fps":30.0') == 1
    succeeded(inspect(root, "--expect-sha256", sha(canonical(mine)), cwd=tmp_path / "work"))


def test_C02_rev1_v6_a_scene_file_the_run_did_not_record_as_an_input_is_named(two_layers, tmp_path):
    root = copy_run(two_layers, tmp_path / "run")
    edit_json(root, "provenance.json", lambda d: d["inputs"].pop("skull.obj"))
    assert (root / "skull.obj").is_file()  # still on disk; only the record is gone
    err = refuse_case(root, tmp_path / "work", "invalid", None)
    assert "skull.obj" in json.dumps(err), err


# --- revision 2: three defects found on real runs in the reviewer's second round ---------------------------


def _add_bone(root: Path, name: str, mesh: str, data: bytes) -> None:
    """Add a fixed bone to the archived scene with its own OBJ, recorded as an input (digest filled in by reseal)."""
    (root / mesh).write_bytes(data)
    edit_json(root, "scene.json", lambda d: d["bones"].append({
        "name": name, "mesh": {"path": mesh, "sha256": sha(data)}, "source_obj": {"file": mesh, "sha256": "0"},
        "mass_t": {"value": None, "source": "ours", "note": "test"}, "motion": "fixed"}))
    edit_json(root, "provenance.json", lambda d: d["inputs"].update({mesh: {"sha256": "", "bytes": 0}}))


def _wrong_rest_with_a_bone(two_layers: Path, root: Path, bone_name: str) -> Path:
    """The tissue's own OBJ gets one face reversed; a bone carries the original tissue OBJ. playback.json still holds
    the original faces, so it contradicts the tissue's rest whatever the bone is called."""
    copy_run(two_layers, root)
    original = (root / "tissue.obj").read_bytes()
    _add_bone(root, bone_name, "bone_rest.obj", original)
    lines = original.decode("utf-8").splitlines()
    first = next(i for i, ln in enumerate(lines) if ln.startswith("f "))
    lines[first] = "f " + " ".join(reversed(lines[first].split()[1:]))
    changed = ("\n".join(lines) + "\n").encode("utf-8")
    assert changed != original and len(changed) == len(original)
    (root / "tissue.obj").write_bytes(changed)
    edit_json(root, "scene.json", lambda d: d["soft_tissues"][0]["mesh"].update(sha256=sha(changed)))
    reseal(root)
    return root


@pytest.mark.parametrize("bone_name", ["tissue_twin", "tissue"], ids=["different_name", "same_name_as_the_tissue"])
def test_C02_rev2_d1_a_bone_named_like_the_tissue_does_not_lend_the_tissue_its_rest(two_layers, tmp_path, bone_name):
    root = _wrong_rest_with_a_bone(two_layers, tmp_path / "run", bone_name)
    assert read_json(root, "scene.json")["soft_tissues"][0]["name"] == "tissue"
    err = refuse_case(root, tmp_path / "work", "invalid", "playback.json")
    assert "faces" in str(err["at"]), err


def test_C02_rev2_d1_control_a_bone_named_like_the_tissue_with_its_own_obj_reads(two_layers, tmp_path):
    root = copy_run(two_layers, tmp_path / "run")
    _add_bone(root, "tissue", "twin.obj", b"v 0.0 0.0 0.0\nv 2.0 0.0 0.0\nv 0.0 2.0 0.0\nf 1 2 3\n")
    reseal(root)
    before = tree(root)
    m = succeeded(inspect(root, cwd=tmp_path / "work"))
    check_run_manifest(m, root)
    assert [s["object_id"] for s in m["surfaces"]] == [TISSUE, "bone.skull", "bone.plate", "bone.tissue"]
    assert m["surfaces"][0]["rest"]["path"] == "tissue.obj" and m["surfaces"][3]["rest"]["path"] == "twin.obj"
    assert tree(root) == before


@pytest.fixture(scope="module")
def two_spellings(tmp_path_factory) -> Path:
    """A real run whose scene refers to one bone mesh as meshes/bone.obj and as meshes\\bone.obj."""
    _need_febio()
    root = tmp_path_factory.mktemp("c02_two_spellings")
    scene, motion, _ = tb.lip_box(root / "box", landmarks=False)
    (scene.parent / "meshes").mkdir()
    shutil.copyfile(scene.parent / "skull.obj", scene.parent / "meshes" / "bone.obj")

    def respell(d):
        d["bones"][0]["mesh"]["path"] = "meshes/bone.obj"
        d["bones"][1]["mesh"]["path"] = "meshes\\bone.obj"
    edit_json(scene.parent, "scene.json", respell)
    run_dir = real_run(scene, motion, root / "runs")
    inputs = read_json(run_dir, "provenance.json")["inputs"]
    assert inputs["meshes/bone.obj"] == inputs["meshes\\bone.obj"]  # the writer records both, with one record
    return run_dir


def test_C02_rev2_d2_one_input_written_two_ways_is_a_legitimate_run(two_spellings, tmp_path):
    root = copy_run(two_spellings, tmp_path / "run")
    before = tree(root)
    m = succeeded(inspect(root, cwd=tmp_path / "work"))
    assert tree(root) == before
    paths = [f["path"] for f in m["evidence"]]
    assert paths.count("meshes/bone.obj") == 1 and not any("\\" in p for p in paths), paths
    closure = sorted({p.replace("\\", "/") for p in read_json(root, "provenance.json")["inputs"]}
                     | set(read_json(root, "provenance.json")["outputs"]) | {"provenance.json"})
    assert m["evidence"] == [file_entry(root, p) for p in closure]
    assert m["scene"]["revision"] == revision(root)
    # the revision an import gives for the same folder (import into a store of its own, on another copy)
    other = copy_run(two_spellings, tmp_path / "import_copy")
    proc = subprocess.run([sys.executable, "-m", "asrp_core.cli", "scene", "import-v1", str(other), "--store",
                           str(tmp_path / "store")], cwd=tmp_path, capture_output=True, text=True, encoding="utf-8",
                          errors="replace", timeout=600)
    assert proc.returncode == 0, said(proc)
    assert json.loads(proc.stdout)["revision"] == m["scene"]["revision"]


def test_C02_rev2_d2_two_spellings_of_an_input_with_different_records_are_refused(two_spellings, tmp_path):
    root = copy_run(two_spellings, tmp_path / "run")
    edit_json(root, "provenance.json", lambda d: d["inputs"]["meshes\\bone.obj"].update(
        bytes=d["inputs"]["meshes\\bone.obj"]["bytes"] + 1))
    refuse_case(root, tmp_path / "work", {"invalid", "digest_mismatch"}, ("provenance.json", "meshes"))


def test_C02_rev2_d2_one_output_under_a_second_spelling_is_still_refused(two_layers, tmp_path):
    root = copy_run(two_layers, tmp_path / "run")
    edit_json(root, "provenance.json", lambda d: d["outputs"].update({"Physics/display.json":
                                                                      d["outputs"]["physics/display.json"]}))
    refuse_case(root, tmp_path / "work", "invalid", "provenance.json")


HUGE = "1" + "0" * 400  # an integer no binary64 can hold


@pytest.fixture(scope="module")
def unused_huge_field(tmp_path_factory) -> Path:
    """A real run from a motion file with an extra top-level field holding HUGE; the writer ignores it."""
    _need_febio()
    root = tmp_path_factory.mktemp("c02_unused_field")
    scene, motion, _ = tb.lip_box(root / "box", landmarks=False)
    text = motion.read_text(encoding="utf-8")
    assert text.lstrip().startswith("{")
    motion.write_text(text.replace("{", '{\n  "lab_counter": ' + HUGE + ",", 1), encoding="utf-8", newline="\n")
    return real_run(scene, motion, root / "runs")


def test_C02_rev2_d3_a_huge_number_in_a_field_the_reader_does_not_use_reads(unused_huge_field, tmp_path):
    root = copy_run(unused_huge_field, tmp_path / "run")
    assert HUGE in (root / "trajectory.json").read_text(encoding="utf-8")  # the run kept it
    before = tree(root)
    m = succeeded(inspect(root, cwd=tmp_path / "work"))
    check_run_manifest(m, root)
    assert tree(root) == before


def _huge_at(root: Path, change) -> None:
    sentinel = 987654.125
    edit_json(root, "trajectory.json", lambda d: change(d, sentinel))
    text = (root / "trajectory.json").read_text(encoding="utf-8")
    assert text.count("987654.125") == 1
    (root / "trajectory.json").write_text(text.replace("987654.125", HUGE), encoding="utf-8", newline="\n")


@pytest.mark.parametrize("field", ["fps", "driver_matrix", "landmark_translation"])
def test_C02_rev2_d3_a_huge_number_in_a_field_the_reader_uses_is_refused(two_layers, tmp_path, field):
    root = copy_run(two_layers, tmp_path / "run")
    _huge_at(root, {
        "fps": lambda d, s: d.update(fps=s),
        "driver_matrix": lambda d, s: d["drivers"]["plate_drive"][4].__setitem__(3, s),
        "landmark_translation": lambda d, s: d["landmarks"]["translations_mm"][2][1].__setitem__(2, s),
    }[field])
    reseal(root)
    refuse_case(root, tmp_path / "work", "invalid", "trajectory.json")


# --- revision 3 of ticket 006 (REVISION_006r3_007r1, rulings A to F) ----------------------------------------------
# Built as before: a real run folder, one thing changed, resealed where needed, then the real command.


def _replace_once(path: Path, old: str, new: str) -> None:
    """Change one spelling in a text file in place, keeping every other byte (the tet file's own layout)."""
    text = path.read_text(encoding="utf-8")
    assert text.count(old) == 1, (path.name, old)
    path.write_text(text.replace(old, new), encoding="utf-8", newline="\n")


@pytest.fixture(scope="module")
def tet_version_one_point_zero(tmp_path_factory) -> tuple[subprocess.CompletedProcess, Path | None]:
    """The real command on a scene whose tet file writes format_version 1.0. The tet loader compares by value
    (tetmesh.load: 1.0 == 1), so the writer runs it; ruling A asks the reader to accept the run it made."""
    _need_febio()
    root = tmp_path_factory.mktemp("c02_tet_1_0")
    scene, motion, _ = tb.lip_box(root / "box", landmarks=False)
    _replace_once(scene.parent / "tissue_tet.json", '"format_version": 1,', '"format_version": 1.0,')
    proc, run_dir = tb.asrp_run(scene, motion, root / "runs")
    return proc, (historical(run_dir) if run_dir is not None else None)


def test_C02_rev3_a_a_tet_file_of_format_version_1_0_reads_as_version_1(tet_version_one_point_zero, tmp_path):
    proc, run_dir = tet_version_one_point_zero
    assert run_dir is not None and proc.returncode == 0, \
        f"ruling A: format_version 1.0 is version 1, the run must start and complete:\n{said(proc)}"
    root = copy_run(run_dir, tmp_path / "run")
    assert read_json(root, "tissue_tet.json")["format_version"] == 1.0  # the run kept the bytes it was given
    assert '"format_version": 1.0,' in (root / "tissue_tet.json").read_text(encoding="utf-8")
    assert read_json(root, "provenance.json")["status"] == "complete"
    before = tree(root)
    m = succeeded(inspect(root, cwd=tmp_path / "work"))
    check_run_manifest(m, root)
    tet = [f for f in m["evidence"] if f["path"] == "tissue_tet.json"]
    assert tet == [{"path": "tissue_tet.json", "format": "asrp-tetmesh/1", "bytes": len(before["tissue_tet.json"]),
                    "sha256": sha(before["tissue_tet.json"])}], tet
    assert tree(root) == before


def _check_passed(name: str, value):
    def change(d):
        d["checks"][name]["passed"] = value
    return change


def _check_without_passed(d):
    del d["checks"]["b2"]["passed"]  # b2: a name `at` cannot hold by accident


def _check_a_and_total_false(d):
    d["checks"]["a"]["passed"] = False
    d["passed"] = False  # the writer's rule gives false, so only ruling B can find it


RULING_B = {
    # name: (change to run_report.json, a text `at` must hold besides run_report.json)
    "passed_is_the_integer_1": (_check_passed("b", 1), None),
    "a_check_without_passed": (_check_without_passed, "b2"),
    "check_a_false_and_total_false": (_check_a_and_total_false, None),
}


@pytest.mark.parametrize("case", list(RULING_B))
def test_C02_rev3_b_the_reports_checks_are_read_strictly(two_layers, tmp_path, case):
    change, also = RULING_B[case]
    root = copy_run(two_layers, tmp_path / "run")
    edit_json(root, "run_report.json", change)
    reseal(root)
    err = refuse_case(root, tmp_path / "work", "invalid", "run_report.json")
    if also is not None:
        assert also in str(err["at"]), err


def test_C02_rev3_b_control_another_check_false_with_the_total_false_reads(two_layers, tmp_path):
    root = copy_run(two_layers, tmp_path / "run")

    def change(d):
        d["checks"]["b"]["passed"] = False
        d["passed"] = False
    edit_json(root, "run_report.json", change)
    reseal(root)
    before = tree(root)
    m = succeeded(inspect(root, cwd=tmp_path / "work"))
    check_run_manifest(m, root)
    assert m["status"]["plausibility_passed"] is False
    assert tree(root) == before


@pytest.fixture(scope="module")
def landmarks_not_moved(tmp_path_factory) -> tuple[Path, dict]:
    """A real run of the box whose scene has landmarks but whose motion has no landmarks section: the writer reports
    the layer not applied. Returned with the landmarks section the motion had before it was taken out."""
    _need_febio()
    root = tmp_path_factory.mktemp("c02_landmarks_not_moved")
    scene, motion, _ = tb.lip_box(root / "box")
    section = read_json(motion.parent, motion.name)["landmarks"]
    edit_json(motion.parent, motion.name, lambda d: d.pop("landmarks"))
    run_dir = real_run(scene, motion, root / "runs")
    assert read_json(run_dir, "scene.json")["landmarks"] is not None
    assert read_json(run_dir, "run_report.json")["landmark_layer"]["applied"] is False
    return run_dir, section


def test_C02_rev3_c_landmark_motion_beside_a_layer_reported_not_applied_is_refused(landmarks_not_moved, tmp_path):
    run_dir, section = landmarks_not_moved
    control = copy_run(run_dir, tmp_path / "control")  # as the writer left it, the run reads
    check_run_manifest(succeeded(inspect(control, cwd=tmp_path / "work")), control)
    root = copy_run(run_dir, tmp_path / "run")
    assert any(any(any(x) for x in frame) for frame in section["translations_mm"])  # it moves the landmarks
    edit_json(root, "trajectory.json", lambda d: d.update(landmarks=section))
    reseal(root)
    err = refuse_case(root, tmp_path / "work", "invalid", ("trajectory.json", "run_report.json"))
    text = json.dumps(err).lower()
    assert "trajectory" in text and "report" in text, f"the error must name both sides of the contradiction: {err}"


def test_C02_rev3_d_playback_json_without_node_ids_is_refused(two_layers, tmp_path):
    root = copy_run(two_layers, tmp_path / "run")
    edit_json(root, "playback.json", lambda d: d.pop("node_ids"))
    reseal(root)
    refuse_case(root, tmp_path / "work", "invalid", "playback.json")


def test_C02_rev3_d_a_settled_shape_marked_available_without_a_frame_is_refused(two_layers, tmp_path):
    root = copy_run(two_layers, tmp_path / "run")
    edit_json(root, "run_report.json", lambda d: d["settled_shape"].update(available=True, frame=None))
    reseal(root)
    refuse_case(root, tmp_path / "work", "invalid", "run_report.json")


def test_C02_rev3_d_a_header_of_another_version_is_reported_before_its_recorded_array_is_missed(two_layers, tmp_path):
    root = copy_run(two_layers, tmp_path / "run")
    edit_json(root, "physics/display.json", lambda d: d.update(format="asrp-display/3"))
    reseal(root)
    (root / "physics/display.npy").unlink()  # still recorded in provenance.json
    assert "physics/display.npy" in read_json(root, "provenance.json")["outputs"]
    refuse_case(root, tmp_path / "work", "unsupported_format", "physics/display.json")


def _scene_check(root: Path, work: Path) -> subprocess.CompletedProcess:
    """Today's loader on a copy of the archived scene (`asrp check`), to show the field changed is one it checks."""
    copy = copy_run(root, work / "checked")
    work.mkdir(parents=True, exist_ok=True)
    return subprocess.run([sys.executable, "-m", "asrp_core.cli", "check", str(copy / "scene.json")], cwd=work,
                          capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=600)


RULING_E = {
    # name: (the tet file's spelling changed, what today's loader says about it)
    "source_sha256": (lambda tet: ('"sha256": "' + tet["source"]["sha256"] + '"', '"sha256": "' + "0" * 64 + '"'),
                      "another surface"),
    "mm_per_scene_unit": (lambda tet: ('"mm_per_scene_unit": 1.0,', '"mm_per_scene_unit": 2.0,'),
                          "mm_per_scene_unit"),
}


@pytest.mark.parametrize("case", list(RULING_E))
def test_C02_rev3_e_a_tet_file_that_does_not_belong_to_its_scene_is_refused(two_layers, tmp_path, case):
    # The scene declares the tet file by path and content digest only; the content digest covers nodes and tets, so
    # it stays true. The changed bytes are resealed in provenance.json; nothing but the scene-against-tet check can
    # find them.
    spelling, says = RULING_E[case]
    control = _scene_check(two_layers, tmp_path / "control")
    assert control.returncode == 0, said(control)
    root = copy_run(two_layers, tmp_path / "run")
    old, new = spelling(read_json(root, "tissue_tet.json"))
    _replace_once(root / "tissue_tet.json", old, new)
    reseal(root)
    loader = _scene_check(root, tmp_path / "loader")
    assert loader.returncode != 0 and says in loader.stdout, said(loader)  # the loader refuses this scene
    refuse_case(root, tmp_path / "work", {"invalid", "digest_mismatch"}, ("tissue_tet.json", "scene.json"))


def _row_of_three(s):
    s["weights"][0] = [[0, 0.5, 0.5]]


def _row_not_a_list(s):
    s["weights"][0] = 0.5


@pytest.mark.parametrize("change", [_row_of_three, _row_not_a_list], ids=["pair_of_three", "row_not_a_list"])
def test_C02_rev3_f_a_malformed_sparse_weights_row_is_invalid_at_the_weights_file(two_layers, tmp_path, change):
    root = copy_run(two_layers, tmp_path / "run")
    set_skin(root, _skin(root, change))
    reseal(root)
    refuse_case(root, tmp_path / "work", "invalid", "skin_mm.json")
