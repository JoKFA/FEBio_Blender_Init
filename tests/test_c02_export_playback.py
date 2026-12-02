"""C02 / T-44 ticket 008: `asrp results export-playback SRC --object O --surface F --layer L --out D`.

One selected stream of a results source (a results.json, an old run folder, or a stand-alone old package) is
exported with all its published absolute frames as `D/playback.pc2` plus a receipt `D/playback.json` of format
asrp-playback/2 (SPEC section 6, first part), so that a host can check the identity of what it attaches. Which
streams exist and which are refused is SPEC section 5.

Where expected values come from (never from the export command's own output):
- the PC2 header fields, the file length 32+12*T*V and every float32 are computed here with struct, each float32
  being the rounding of the float64 source value (`struct.pack("<f", x)`), or the old float32 cache's own bytes;
- every digest is hashlib over bytes on disk; the receipt digest is SHA256(C(playback.json)), C from SPEC section 1;
- the subject id of an old run is "legacy-run." + SHA256(provenance.json bytes) and of a package
  "legacy-bundle." + SHA256(C(sorted package File list)) (SPEC 5.1, 5.2 item 3), recomputed here;
- the revision R of an old run is recomputed here from its sealed scene.json and files (SPEC section 1), and the
  rest-geometry fingerprint from the OBJ / playback.json (SPEC section 4); both helpers are checked against the
  constants the spec pins on S1 (section 8);
- the old run is made by the real `asrp run` on a small synthetic box (both layers), the package is written here
  with json and struct; the values of row 2 at frames 0/1 (z = 0, 2, 5 mm) are put in on purpose;
- `results_sha256` and the manifest's own fields are read from `asrp results inspect` (the reader of tickets 005
  and 006): the receipt must carry exactly what the verified manifest says. A failure of that reader, or of
  `asrp run`, is reported as "SET-UP FAILED", so it cannot be mistaken for a failure of the export;
- a hand-written results.json (`hand_results`) starts from that verified manifest, changes one thing, and has every
  File entry and the subject id recomputed here from the bytes on disk, so it is consistent everywhere except the
  one change; its control (the same hand-written file without the change) must export.

The reader of a published results.json (ticket 007) derives the manifest again from the run's evidence and refuses
any field that differs, so a timeline or a stream row offset that no v1 run can have is refused there before the
export's own rule is reached. The tests pin what the caller sees either way: `invalid`, an error that points at the
timeline or the stream, and nothing written.
"""

import copy
import dataclasses
import hashlib
import json
import os
import shutil
import struct
import subprocess
import sys
import time
from pathlib import Path

import cube_scene as cs
import numpy as np
import pytest

from asrp_core import playback, skinning, tetmesh, trajectory
from asrp_core import scene as scene_module
from asrp_core.doctor import febio_exe

REPO = Path(__file__).resolve().parents[1]
S1 = REPO / "tests" / "fixtures" / "s1"
ERROR_CODES = {"usage", "unsupported_format", "invalid", "missing", "digest_mismatch", "store_mismatch",
               "selection_mismatch", "layer_unavailable", "order_unverified", "conflict", "io"}  # SPEC section 2
PC2_HEAD = "<12siiffi"  # SPEC section 6 / playback.write_pc2: magic, version, points, start, rate, samples
RECEIPT_KEYS = {"format", "results_sha256", "subject_kind", "subject_id", "store_id", "revision", "object_id",
                "surface_id", "layer", "producer", "order_scope", "reference_sha256", "vertices_mm", "faces",
                "coordinates", "fps", "absolute_frames", "seconds", "source_array_sha256", "shape", "cache"}
COORDINATES = {"length_unit": "mm", "up": "Z", "space": "world", "vertex_order": "source_rows_0_based"}  # SPEC 4

try:
    febio_exe()
    HAVE_FEBIO = True
except FileNotFoundError:
    HAVE_FEBIO = False
needs_febio = pytest.mark.skipif(not HAVE_FEBIO, reason="FEBio not installed: the old run cannot be made")

# The synthetic run (SPEC 5 ids: entity id = kind + "." + v1 name, surface id = "surface." + id + ".rest")
TISSUE, TISSUE_SURFACE = "tissue.tissue", "surface.tissue.tissue.rest"
SKULL, SKULL_SURFACE = "bone.skull", "surface.bone.skull.rest"
PLATE, PLATE_SURFACE = "bone.plate", "surface.bone.plate.rest"
PIVOT, AXIS = (5.0, -10.0, 10.0), (1.0, 0.0, 0.0)  # cube_scene's plate hinge
FRAMES = 3

# The package of ticket 008 check 1 (SPEC section 8, third row): four points, two frames, two triangles. Row 2 is
# (1,1,0) on frame 0, physics (1,1,2) and final (1,1,5) on frame 1, in mm.
REST = [[0.0, -0.0, 0.0], [2.0, 0.0, 0.0], [1.0, 1.0, 0.0], [0.0, 2.0, 0.0]]
FACES = [[0, 1, 2], [0, 2, 3]]
FPS = 24.0
BUNDLE_O, BUNDLE_F = "bundle.object", "bundle.surface"
CACHE_OF = {"physics": "playback.pc2", "final": "playback_final.pc2"}


# --- independent helpers ----------------------------------------------------------------------------------


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def canonical(value) -> bytes:
    """C of SPEC section 1."""
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode("utf-8")


def rest_fingerprint(vertices, faces) -> str:
    """reference_sha256 of SPEC section 4."""
    def u(n):
        return struct.pack("<Q", n)
    raw = b"ASRP-REST-1\0" + u(len(vertices))
    raw += b"".join(struct.pack("<3d", *((float(x) if x else 0.0) for x in v)) for v in vertices)
    raw += u(len(faces)) + b"".join(u(len(f)) + b"".join(u(int(i)) for i in f) for f in faces)
    return sha(raw)


def read_obj(path: Path):
    """Ordered vertices and zero-based faces, read as the spec's own judge script does (SPEC section 8)."""
    points, faces = [], []
    for line in path.read_text(encoding="utf-8").splitlines():
        words = line.split()
        if words[:1] == ["v"]:
            points.append([float(x) for x in words[1:4]])
        if words[:1] == ["f"]:
            faces.append([int(x.split("/")[0]) - 1 for x in words[1:]])
    return points, faces


def v1_revision(folder: Path) -> str:
    """R of SPEC section 1 for a v1 scene folder: the C-encoded revision manifest of the scene's raw bytes, the
    files the declaration collects (tissue and bone OBJ, tissue tet, landmark weights) by logical path in code-point
    order, and the entity rows (tissue, bone, anchor, driver, attachment groups, each in v1 order)."""
    def blob(data, purpose, fmt):
        return {"purpose": purpose, "format": fmt, "bytes": len(data), "sha256": sha(data)}
    raw = (folder / "scene.json").read_bytes()
    v1 = json.loads(raw)
    entities = []
    for kind, group in (("tissue", "soft_tissues"), ("bone", "bones"), ("anchor", "anchors"),
                        ("driver", "drivers"), ("attachment", "attachments")):
        for row in v1.get(group) or []:
            obj = kind + "." + row["name"]
            surface = "surface." + obj + ".rest" if kind in ("tissue", "bone") else None
            entities.append({"id": obj, "kind": kind, "legacy_key": row["name"], "display_name": row["name"],
                             "surface_id": surface})
    roles = {}
    for t in v1.get("soft_tissues") or []:
        roles[t["mesh"]["path"]] = ("reference_mesh", "obj")
        roles[t["tet_mesh"]["path"]] = ("preferred_tet_mesh", "asrp-tetmesh/1")
    for b in v1.get("bones") or []:
        roles[b["mesh"]["path"]] = ("reference_mesh", "obj")
    if v1.get("landmarks"):
        roles[v1["landmarks"]["weights"]["path"]] = ("landmark_binding", "asrp-skin/1")
    files = [{"path": p, "blob": blob((folder / p).read_bytes(), *roles[p])} for p in sorted(roles)]
    manifest = {"format": "asrp-v1-revision/1", "scene": blob(raw, "scene_declaration", "asrp-scene/1"),
                "files": files, "entities": entities}
    return sha(canonical(manifest))


def f32(x: float) -> float:
    """The float32 a float64 rounds to (struct, round to nearest)."""
    return struct.unpack("<f", struct.pack("<f", float(x)))[0]


def f32_payload(frames) -> bytes:
    """Frame by frame, row by row, xyz little-endian float32: each the rounding of its float64 source value."""
    return b"".join(struct.pack("<3f", *(float(c) for c in row)) for frame in frames for row in frame)


def pc2_bytes(frames, start=0.0, rate=1.0, points=None, samples=None) -> bytes:
    points = len(frames[0]) if points is None else points
    samples = len(frames) if samples is None else samples
    return struct.pack(PC2_HEAD, b"POINTCACHE2\0", 1, points, start, rate, samples) + f32_payload(frames)


def read_pc2(raw: bytes) -> dict:
    magic, version, points, start, rate, samples = struct.unpack(PC2_HEAD, raw[:32])
    values = struct.unpack(f"<{points * samples * 3}f", raw[32:32 + 12 * points * samples])
    frames = [[list(values[(f * points + p) * 3:(f * points + p) * 3 + 3]) for p in range(points)]
              for f in range(samples)]
    return {"magic": magic, "version": version, "points": points, "start": start, "rate": rate,
            "samples": samples, "frames": frames, "length": len(raw)}


def tree(root: Path) -> dict:
    """Every file's bytes and every directory under root (root itself absent: None)."""
    if not root.exists():
        return {"<absent>": True}
    if root.is_file():
        return {"<file>": root.read_bytes()}
    return {p.relative_to(root).as_posix(): (p.read_bytes() if p.is_file() else "<dir>") for p in sorted(root.rglob("*"))}


# --- running the commands -----------------------------------------------------------------------------------


def cli(*args, cwd: Path) -> subprocess.CompletedProcess:
    cwd.mkdir(parents=True, exist_ok=True)
    return subprocess.run([sys.executable, "-m", "asrp_core.cli", *map(str, args)], cwd=cwd, capture_output=True,
                          text=True, encoding="utf-8", errors="replace", timeout=600)


def export_args(src, o, f, layer, out, *extra) -> list:
    return ["results", "export-playback", str(src), "--object", o, "--surface", f, "--layer", layer,
            "--out", str(out), *map(str, extra)]


def export(src, o, f, layer, out, *extra, cwd: Path) -> subprocess.CompletedProcess:
    """The real entry point, `asrp results export-playback`, as a subprocess."""
    return cli(*export_args(src, o, f, layer, out, *extra), cwd=cwd)


def said(proc) -> str:
    return f"exit {proc.returncode}\nstdout: {proc.stdout}\nstderr: {proc.stderr}"


def succeeded(proc) -> dict:
    """SPEC section 2: exit 0, stdout one UTF-8 JSON object plus LF."""
    assert proc.returncode == 0, "the export failed:\n" + said(proc)
    assert proc.stdout.endswith("\n") and proc.stdout.count("\n") == 1, said(proc)
    out = json.loads(proc.stdout)
    assert isinstance(out, dict)
    return out


def refused(proc, codes, exit_code: int = 1, mentions=()) -> dict:
    """SPEC section 2: no success output; stderr exactly one JSON object {code,message,at,expected,actual} + LF."""
    codes = {codes} if isinstance(codes, str) else set(codes)
    assert proc.returncode == exit_code, said(proc)
    assert proc.stdout == "", said(proc)
    assert proc.stderr.endswith("\n") and proc.stderr.count("\n") == 1, said(proc)
    err = json.loads(proc.stderr)
    assert set(err) == {"code", "message", "at", "expected", "actual"}, err
    assert err["code"] in ERROR_CODES and err["code"] in codes, err
    for fact in mentions:  # the error names the key / file it is about
        assert fact in proc.stderr, f"the error must name {fact!r}: {err}"
    return err


def refused_any(proc, mentions=()) -> dict:
    """Refused with some data error (exit 1) where the spec names no code."""
    return refused(proc, ERROR_CODES - {"usage"}, mentions=mentions)


def inspect_manifest(src: Path, cwd: Path) -> dict:
    """The verified manifest from the reader of tickets 005/006. Its failure is a set-up failure of this file."""
    proc = cli("results", "inspect", str(src), cwd=cwd)
    if proc.returncode != 0:
        pytest.fail("SET-UP FAILED (the results reader of tickets 005/006, not the export): `asrp results inspect "
                    f"{src.name}` did not succeed:\n{said(proc)}")
    return json.loads(proc.stdout)


# --- expected exports, computed here -------------------------------------------------------------------------


def expected_from_bundle(folder: Path, layer: str) -> dict:
    pb = json.loads((folder / "playback.json").read_text(encoding="utf-8"))
    layers = {"physics": pb.get("versions", {}).get("physics", pb["cache"])}
    if "final" in pb.get("versions", {}):
        layers["final"] = pb["versions"]["final"]
    names = sorted({"playback.json", *layers.values()})
    files = []
    for n in names:
        data = (folder / n).read_bytes()
        fmt = "pc2/1" if n.endswith(".pc2") else json.loads(data.decode("utf-8"))["format"]
        files.append({"path": n, "format": fmt, "bytes": len(data), "sha256": sha(data)})
    cache = (folder / layers[layer]).read_bytes()
    head = read_pc2(cache)
    t, v = head["samples"], head["points"]
    return {
        "receipt": {
            "format": "asrp-playback/2", "subject_kind": "legacy_bundle",
            "subject_id": "legacy-bundle." + sha(canonical(files)), "store_id": None, "revision": None,
            "object_id": BUNDLE_O, "surface_id": BUNDLE_F, "layer": layer, "producer": "legacy.pc2",
            "order_scope": "bundle_only", "reference_sha256": rest_fingerprint(pb["vertices"], pb["faces"]),
            "vertices_mm": pb["vertices"], "faces": pb["faces"], "coordinates": COORDINATES, "fps": pb["fps"],
            "absolute_frames": list(range(t)), "seconds": [i / pb["fps"] for i in range(t)],
            "source_array_sha256": sha(cache), "shape": [t, v, 3]},
        "payload": cache[32:],  # a float32 source is copied value for value
        "frames": head["frames"], "T": t, "V": v,
    }


def expected_from_run(run_dir: Path, layer: str) -> dict:
    arr = np.load(run_dir / layer / "display.npy", allow_pickle=False)
    assert arr.dtype == np.float64 and arr.ndim == 3 and arr.shape[2] == 3, "SET-UP: unexpected display array"
    head = json.loads((run_dir / layer / "display.json").read_text(encoding="utf-8"))
    fps = head["fps"]
    t, v = arr.shape[0], arr.shape[1]
    verts, faces = read_obj(run_dir / head["mesh"])
    return {
        "receipt": {
            "format": "asrp-playback/2", "subject_kind": "legacy_run",
            "subject_id": "legacy-run." + sha((run_dir / "provenance.json").read_bytes()),
            "store_id": None, "revision": v1_revision(run_dir),
            "object_id": TISSUE, "surface_id": TISSUE_SURFACE, "layer": layer,
            "producer": {"physics": "v1.embed", "final": "v1.landmark_skinning"}[layer],
            "order_scope": "archived_reference", "reference_sha256": rest_fingerprint(verts, faces),
            "vertices_mm": verts, "faces": faces, "coordinates": COORDINATES, "fps": fps,
            "absolute_frames": list(range(t)), "seconds": [i / fps for i in range(t)],
            "source_array_sha256": sha((run_dir / layer / "display.npy").read_bytes()), "shape": [t, v, 3]},
        "payload": f32_payload(arr.tolist()),
        "frames": [[[f32(c) for c in row] for row in frame] for frame in arr.tolist()], "T": t, "V": v,
    }


def check_export(proc, out_dir: Path, exp: dict) -> tuple[dict, dict]:
    """Everything SPEC section 6 pins on D, checked against values computed independently."""
    out = succeeded(proc)
    assert sorted(p.name for p in out_dir.iterdir()) == ["playback.json", "playback.pc2"], list(out_dir.iterdir())
    assert all(p.is_file() for p in out_dir.iterdir())
    raw = (out_dir / "playback.pc2").read_bytes()
    t, v = exp["T"], exp["V"]
    head = read_pc2(raw)
    assert (head["magic"], head["version"], head["points"], head["start"], head["rate"], head["samples"]) == (
        b"POINTCACHE2\0", 1, v, 0.0, 1.0, t)
    assert len(raw) == 32 + 12 * t * v
    assert raw[32:] == exp["payload"], "the float32 values are not the rounding of the selected source stream"

    rec = json.loads((out_dir / "playback.json").read_text(encoding="utf-8"))
    assert set(rec) == RECEIPT_KEYS, set(rec) ^ RECEIPT_KEYS  # receipt_sha256 is never written into itself
    for key, want in exp["receipt"].items():
        assert rec[key] == want, (key, rec[key], want)
    assert rec["cache"] == {"path": "playback.pc2", "format": "pc2/1", "bytes": len(raw), "sha256": sha(raw)}
    assert isinstance(rec["results_sha256"], str) and len(rec["results_sha256"]) == 64
    assert set(out) == {"manifest", "receipt_sha256", "results_sha256"}, out
    assert out["manifest"] == "playback.json"
    assert out["receipt_sha256"] == sha(canonical(rec))
    assert out["results_sha256"] == rec["results_sha256"]
    return out, rec


def check_against_manifest(rec: dict, src: Path, cwd: Path) -> dict:
    """The receipt's selection fields are those of the verified manifest (SPEC 6), and its results_sha256 is the
    manifest's H (SPEC 2: physical files are C, virtual manifests are hashed as C)."""
    m = inspect_manifest(src, cwd)
    assert rec["results_sha256"] == sha(canonical(m))
    assert rec["subject_kind"] == m["subject"]["kind"] and rec["subject_id"] == m["subject"]["id"]
    assert rec["store_id"] == m["scene"]["store_id"] and rec["revision"] == m["scene"]["revision"]
    assert rec["coordinates"] == m["coordinates"]
    assert rec["fps"] == m["timeline"]["fps"] and rec["absolute_frames"] == m["timeline"]["absolute_frames"]
    assert rec["seconds"] == m["timeline"]["seconds"]
    surf = [s for s in m["surfaces"] if (s["object_id"], s["surface_id"]) == (rec["object_id"], rec["surface_id"])]
    assert len(surf) == 1 and surf[0]["reference_sha256"] == rec["reference_sha256"]
    assert surf[0]["order_scope"] == rec["order_scope"]
    streams = [s for s in m["streams"]
               if (s["object_id"], s["surface_id"], s["layer"]) == (rec["object_id"], rec["surface_id"], rec["layer"])]
    assert len(streams) == 1 and streams[0]["available"] is True
    assert streams[0]["producer"] == rec["producer"] and streams[0]["shape"] == rec["shape"]
    assert streams[0]["array"]["sha256"] == rec["source_array_sha256"]
    return m


# --- the package --------------------------------------------------------------------------------------------


def hand_frames():
    frame0 = [list(r) for r in REST]
    physics1 = [list(r) for r in REST]
    physics1[2] = [1.0, 1.0, 2.0]
    final1 = [list(r) for r in REST]
    final1[2] = [1.0, 1.0, 5.0]
    return [frame0, physics1], [frame0, final1]


def hand_package(folder: Path, layers: int = 2, physics=None, final=None, **pc2_head) -> Path:
    """An asrp-playback/1 package written with json and struct only, fields as the old writer puts them."""
    folder.mkdir(parents=True, exist_ok=True)
    p, f = hand_frames()
    physics = p if physics is None else physics
    final = f if final is None else final
    pb = {"format": "asrp-playback/1", "units": "mm", "fps": FPS, "frame_count": len(physics), "node_ids": None,
          "vertices": REST, "faces": FACES, "face_materials": [0, 0], "materials": ["tissue"],
          "cache": "playback.pc2", "source": {"feb": "model.feb", "feb_sha256": "0" * 64, "surface": "tissue.obj"}}
    if layers == 2:
        pb["versions"] = {"physics": "playback.pc2", "final": "playback_final.pc2"}
        (folder / "playback_final.pc2").write_bytes(pc2_bytes(final))
    (folder / "playback.pc2").write_bytes(pc2_bytes(physics, **pc2_head))
    (folder / "playback.json").write_bytes(json.dumps(pb, indent=1).encode("utf-8"))
    return folder


# --- the old run --------------------------------------------------------------------------------------------


def at_z(z):
    return lambda v: [i for i, p in enumerate(v) if abs(p[2] - z) < 1e-9]


def make_run(root: Path, landmarks: bool) -> Path:
    """A box on the fixed skull (hard) and on springs to a turning plate, with a landmark layer unless told not
    to, run by the real `asrp run`; returns the run folder."""
    folder = root / "scene"
    c = cs.write(folder, cells=(2, 2, 2), hinge=(PIVOT, AXIS), attachments=[
        ("top", "skull", "hard", None, at_z(10.0)), ("bottom", "plate", "spring", 0.37, at_z(0.0))])
    motion = cs.motion(folder, cs.turn(FRAMES, 2, -0.1, PIVOT, AXIS))
    if landmarks:
        names, v = ["lm_a", "lm_b"], len(c["display"])
        w = np.random.default_rng(3).uniform(0.1, 1.0, size=(v, 2))
        w /= w.sum(axis=1, keepdims=True)
        eye = np.eye(4).ravel().tolist()
        skin = {"format": skinning.FORMAT, "units": "mm", "axes": "test", "convention": "column vectors, row by row",
                "mesh": "tissue", "names": names, "rest_world": [eye] * 2, "bind_pre": [eye] * 2, "geom": eye,
                "weights": [[[j, float(w[i, j])] for j in range(2)] for i in range(v)]}
        (folder / "skin_mm.json").write_text(json.dumps(skin), encoding="utf-8", newline="\n")
        s = scene_module.load(c["scene"])
        ref = scene_module.FileRef("skin_mm.json", tetmesh.file_sha256(folder / "skin_mm.json"))
        scene_module.write(c["scene"], dataclasses.replace(s, landmarks=scene_module.Landmarks(names, [[0.0] * 3] * 2, ref)))
        t = trajectory.read(motion)
        moves = np.zeros((FRAMES, 2, 3))
        moves[:, 0, 0] = np.linspace(0.0, 2.0, FRAMES)
        moves[:, 1, 2] = np.linspace(0.0, 1.0, FRAMES)
        trajectory.write(motion, dataclasses.replace(t, landmarks={"names": names, "translations_mm": moves.tolist()}))
    runs = root / "runs"
    proc = subprocess.run([sys.executable, "-m", "asrp_core.cli", "run", str(c["scene"]), str(motion), "--threads", "1",
                           "--runs-dir", str(runs)], cwd=root, capture_output=True, text=True, encoding="utf-8",
                          errors="replace", timeout=1800)
    folders = sorted(runs.iterdir()) if runs.is_dir() else []
    if proc.returncode != 0 or len(folders) != 1:
        pytest.fail(f"SET-UP FAILED (`asrp run`, not the export):\n{said(proc)}")
    run_dir = folders[0]
    want = ["physics", "final"] if landmarks else ["physics"]
    for layer in want:
        if not (run_dir / layer / "display.npy").is_file() or not (run_dir / CACHE_OF[layer]).is_file():
            pytest.fail(f"SET-UP FAILED: the run has no {layer} layer: {sorted(p.name for p in run_dir.iterdir())}")
    return run_dir


@pytest.fixture(scope="module")
def two_layer_run(tmp_path_factory):
    if not HAVE_FEBIO:
        pytest.skip("FEBio not installed")
    return make_run(tmp_path_factory.mktemp("run2"), landmarks=True)


@pytest.fixture(scope="module")
def physics_only_run(tmp_path_factory):
    if not HAVE_FEBIO:
        pytest.skip("FEBio not installed")
    return make_run(tmp_path_factory.mktemp("run1"), landmarks=False)


def copy_run(run_dir: Path, where: Path) -> Path:
    shutil.copytree(run_dir, where)
    return where


def as_old_run(run_dir: Path) -> None:
    """Make a run folder an old one before its bytes are edited on purpose: a results.json (and its marker) a newer
    `asrp run` may have published would otherwise name the edited files' old digests and be refused first."""
    for name in ("results.json", "results-required.json"):
        (run_dir / name).unlink(missing_ok=True)


def reseal(run_dir: Path) -> None:
    """Rewrite provenance.json's recorded digests and lengths of every listed output from the bytes on disk, so
    the run is self-consistent again after an edit made on purpose."""
    prov = json.loads((run_dir / "provenance.json").read_text(encoding="utf-8"))
    for name, entry in prov["outputs"].items():
        data = (run_dir / name).read_bytes()
        entry["sha256"], entry["bytes"] = sha(data), len(data)
    (run_dir / "provenance.json").write_text(json.dumps(prov, indent=2) + "\n", encoding="utf-8", newline="\n")


def set_layer(run_dir: Path, layer: str, arr: np.ndarray, cache: bytes | None = None) -> None:
    np.save(run_dir / layer / "display.npy", np.ascontiguousarray(arr, dtype=np.float64), allow_pickle=False)
    (run_dir / CACHE_OF[layer]).write_bytes(pc2_bytes(arr.tolist()) if cache is None else cache)


def layer_array(run_dir: Path, layer: str) -> np.ndarray:
    return np.load(run_dir / layer / "display.npy", allow_pickle=False)


def resign(manifest: dict, run_dir: Path) -> dict:
    """Recompute, from the bytes on disk, every digest a results manifest records: bytes and sha256 of each File
    (evidence, surfaces[].rest, streams[].header and .array) and the subject id "legacy-run." + SHA256(provenance
    bytes) (SPEC 5.1). Fields that are not digests are left as they are."""
    def fresh(ref):
        data = (run_dir / ref["path"]).read_bytes()
        ref["bytes"], ref["sha256"] = len(data), sha(data)
    for ref in manifest["evidence"]:
        fresh(ref)
    for surface in manifest["surfaces"]:
        fresh(surface["rest"])
    for stream in manifest["streams"]:
        for key in ("header", "array"):
            if stream[key] is not None:
                fresh(stream[key])
    manifest["subject"]["id"] = "legacy-run." + sha((run_dir / "provenance.json").read_bytes())
    return manifest


def hand_results(run_dir: Path, cwd: Path, edit=None) -> Path:
    """Write run_dir/results.json by hand: the verified manifest of the untouched run (set-up, the reader of
    tickets 005 to 007), then `edit(manifest, run_dir)` (which may also change files in the run), then every
    recorded digest recomputed from disk by `resign`, written as C (SPEC 5.1: a physical manifest is C)."""
    manifest = copy.deepcopy(inspect_manifest(run_dir, cwd))
    if edit is not None:
        edit(manifest, run_dir)
    path = run_dir / "results.json"
    path.write_bytes(canonical(resign(manifest, run_dir)))
    return path


def stream_of(manifest: dict, object_id: str, layer: str) -> dict:
    (stream,) = [s for s in manifest["streams"] if (s["object_id"], s["layer"]) == (object_id, layer)]
    return stream


def ltree(root: Path) -> dict:
    """Every entry under root without following links: a link or junction is recorded by its target, a regular file
    by its bytes, a folder by its own entries."""
    out = {}
    for entry in sorted(os.scandir(root), key=lambda e: e.name):
        path = Path(entry.path)
        if os.path.islink(path) or os.path.isjunction(path):
            out[entry.name] = ("link", os.readlink(path))
        elif entry.is_dir(follow_symlinks=False):
            out[entry.name] = ("dir", ltree(path))
        else:
            out[entry.name] = ("file", path.read_bytes())
    return out


# --- the helpers themselves ---------------------------------------------------------------------------------


def test_C02_export_helpers_reproduce_the_constants_the_spec_pins_on_s1(tmp_path):
    points, faces = read_obj(S1 / "tissue.obj")
    assert (len(points), len(faces)) == (58, 112)  # SPEC section 8
    assert rest_fingerprint(points, faces) == "b2a2dfd932a121cd1f3c0a3a4c65e2ae16dfe9f97e63db58b0f8b5b2ab96e680"
    assert rest_fingerprint([[0.0, -0.0, 0.0]], []) == rest_fingerprint([[0.0, 0.0, 0.0]], [])
    sample = canonical(json.loads('{"z":"\\u5507","a":[1.0,-0.0,1e-7]}'))
    assert sample.hex() == "7b2261223a5b312e302c2d302e302c31652d30375d2c227a223a22e59487227d"
    # the generic revision helper gives the R the spec pins on S1, and one extra byte changes it
    assert v1_revision(S1) == "dc84936c4a28aeb2c76ffa4cbe7c0f23178764043ecc2915a94000ba60b35c8b"
    copy = tmp_path / "s1"
    shutil.copytree(S1, copy)
    (copy / "scene.json").write_bytes((S1 / "scene.json").read_bytes() + b" ")
    assert v1_revision(copy) != v1_revision(S1)
    # the struct PC2 writer equals the product's existing writer, and float32 rounding is to nearest
    physics, _ = hand_frames()
    playback.write_pc2(tmp_path / "w.pc2", physics)
    assert (tmp_path / "w.pc2").read_bytes() == pc2_bytes(physics)
    assert f32(0.1) != 0.1 and f32(0.1) == float(np.float32(0.1))
    assert f32_payload([[[0.1, 0.2, 0.3]]]) == np.array([0.1, 0.2, 0.3], dtype="<f4").tobytes()
    head = read_pc2(pc2_bytes(physics, start=3.0))
    assert (head["start"], head["points"], head["samples"], head["frames"][1][2]) == (3.0, 4, 2, [1.0, 1.0, 2.0])


# --- a stand-alone package ----------------------------------------------------------------------------------


@pytest.mark.parametrize("layer, z1", [("physics", 2.0), ("final", 5.0)])
def test_C02_export_of_a_package_layer_reads_back_the_ticket_values(tmp_path, layer, z1):
    src = hand_package(tmp_path / "pkg")
    before = tree(src)
    out_dir = tmp_path / "out 导出" / "D"
    out_dir.parent.mkdir()
    exp = expected_from_bundle(src, layer)
    out, rec = check_export(export(src, BUNDLE_O, BUNDLE_F, layer, out_dir, cwd=tmp_path / "work"), out_dir, exp)
    frames = read_pc2((out_dir / "playback.pc2").read_bytes())["frames"]
    assert frames[0][2] == [1.0, 1.0, 0.0] and frames[1][2] == [1.0, 1.0, z1]  # absolute frame 1, row 2
    # the package domain and its float32 source are kept: the cache is the package's own bytes
    assert (out_dir / "playback.pc2").read_bytes() == (src / CACHE_OF[layer]).read_bytes()
    assert tree(src) == before  # nothing written into the source
    assert [p.name for p in out_dir.parent.iterdir()] == ["D"]  # no staging folder left beside D
    check_against_manifest(rec, src, tmp_path / "work")


def test_C02_export_of_final_from_a_physics_only_package_is_layer_unavailable(tmp_path):
    src = hand_package(tmp_path / "pkg", layers=1)
    before = tree(src)
    out_dir = tmp_path / "D"
    refused(export(src, BUNDLE_O, BUNDLE_F, "final", out_dir, cwd=tmp_path / "work"), "layer_unavailable",
            mentions=["final"])
    assert not out_dir.exists() and tree(src) == before  # never answered with the physics stream
    check_export(export(src, BUNDLE_O, BUNDLE_F, "physics", out_dir, cwd=tmp_path / "work"), out_dir,
                 expected_from_bundle(src, "physics"))  # guard: the package itself is fine


@pytest.mark.parametrize("case", ["layers_swapped", "frames_swapped"])
def test_C02_two_packages_that_look_alike_are_told_apart_by_the_receipt(tmp_path, case):
    # ticket 008 check 3: same point count, same header; only the source digest and the results H can tell
    good = hand_package(tmp_path / "good")
    physics, final = hand_frames()
    if case == "layers_swapped":
        bad = hand_package(tmp_path / "bad", physics=final, final=physics)
    else:
        bad = hand_package(tmp_path / "bad", physics=[physics[1], physics[0]])
    assert read_pc2((bad / "playback.pc2").read_bytes())["points"] == 4  # same shape as the good one
    _, rec_good = check_export(export(good, BUNDLE_O, BUNDLE_F, "physics", tmp_path / "Dg", cwd=tmp_path / "work"),
                               tmp_path / "Dg", expected_from_bundle(good, "physics"))
    _, rec_bad = check_export(export(bad, BUNDLE_O, BUNDLE_F, "physics", tmp_path / "Db", cwd=tmp_path / "work"),
                              tmp_path / "Db", expected_from_bundle(bad, "physics"))
    assert rec_bad["source_array_sha256"] != rec_good["source_array_sha256"]
    assert rec_bad["results_sha256"] != rec_good["results_sha256"]
    assert rec_bad["subject_id"] != rec_good["subject_id"]
    # a host holding the good selection's H is refused the look-alike
    before = tree(bad)
    err = refused(export(bad, BUNDLE_O, BUNDLE_F, "physics", tmp_path / "Dx", "--expect-sha256",
                         rec_good["results_sha256"], cwd=tmp_path / "work"), "digest_mismatch")
    assert err["expected"] == rec_good["results_sha256"] and err["actual"] == rec_bad["results_sha256"]
    assert not (tmp_path / "Dx").exists() and tree(bad) == before


@pytest.mark.parametrize("head", [{"start": 1.0}, {"rate": 2.0}], ids=["start_1", "rate_2"])
def test_C02_a_package_cache_with_a_wrong_start_or_rate_is_not_exported(tmp_path, head):
    src = hand_package(tmp_path / "pkg", **head)
    before = tree(src)
    refused(export(src, BUNDLE_O, BUNDLE_F, "physics", tmp_path / "D", cwd=tmp_path / "work"), "invalid",
            mentions=["playback.pc2"])
    assert not (tmp_path / "D").exists() and tree(src) == before


@pytest.mark.parametrize("o, f", [(BUNDLE_O, TISSUE_SURFACE), (TISSUE, TISSUE_SURFACE), (TISSUE, BUNDLE_F)],
                         ids=["foreign_surface", "scene_ids_on_a_package", "foreign_object"])
def test_C02_a_package_refuses_a_selection_outside_its_own_domain(tmp_path, o, f):
    src = hand_package(tmp_path / "pkg")
    before = tree(src)
    refused(export(src, o, f, "physics", tmp_path / "D", cwd=tmp_path / "work"), {"selection_mismatch", "missing"})
    assert not (tmp_path / "D").exists() and tree(src) == before


# --- an old run ---------------------------------------------------------------------------------------------


@needs_febio
@pytest.mark.parametrize("layer", ["physics", "final"])
def test_C02_export_of_an_old_run_layer_carries_its_identity_and_float32_values(two_layer_run, tmp_path, layer):
    src = copy_run(two_layer_run, tmp_path / "run")
    before = tree(src)
    out_dir = tmp_path / "out" / "D"
    out_dir.parent.mkdir()
    exp = expected_from_run(src, layer)
    out, rec = check_export(export(src, TISSUE, TISSUE_SURFACE, layer, out_dir, cwd=tmp_path / "work"), out_dir, exp)
    # the two layers really differ, so a stream taken from the other layer cannot pass
    other = "final" if layer == "physics" else "physics"
    assert expected_from_run(src, other)["payload"] != exp["payload"]
    # the old writer's cache is the same float32 rounding: the export may copy it, and it agrees
    assert (src / CACHE_OF[layer]).read_bytes()[32:] == exp["payload"]
    assert tree(src) == before
    assert [p.name for p in out_dir.parent.iterdir()] == ["D"]
    check_against_manifest(rec, src, tmp_path / "work")


@needs_febio
def test_C02_an_old_run_with_the_ticket_values_reads_back_z_0_2_5(two_layer_run, tmp_path):
    # SPEC section 8: frame 0 row 2 z = 0 mm, frame 1 row 2 z = 2 mm (physics) and 5 mm (final). Put in on purpose,
    # caches rewritten as the float32 of the arrays and provenance resealed, so the run stays self-consistent.
    src = copy_run(two_layer_run, tmp_path / "run")
    as_old_run(src)
    for layer, z in (("physics", 2.0), ("final", 5.0)):
        arr = layer_array(src, layer)
        arr[0, 2, 2], arr[1, 2, 2] = 0.0, z
        set_layer(src, layer, arr)
    reseal(src)
    for layer, z in (("physics", 2.0), ("final", 5.0)):
        out_dir = tmp_path / f"D_{layer}"
        _, rec = check_export(export(src, TISSUE, TISSUE_SURFACE, layer, out_dir, cwd=tmp_path / "work"), out_dir,
                              expected_from_run(src, layer))
        frames = read_pc2((out_dir / "playback.pc2").read_bytes())["frames"]
        assert frames[0][2][2] == 0.0 and frames[1][2][2] == z
        check_against_manifest(rec, src, tmp_path / "work")


@needs_febio
def test_C02_a_results_json_given_by_path_exports_the_same_receipt(two_layer_run, tmp_path):
    src = copy_run(two_layer_run, tmp_path / "run")
    exp = expected_from_run(src, "final")
    _, rec_dir = check_export(export(src, TISSUE, TISSUE_SURFACE, "final", tmp_path / "Ddir", cwd=tmp_path / "work"),
                              tmp_path / "Ddir", exp)
    results = src / "results.json"
    if not results.exists():  # an old run: publish its manifest as a formal file (physical files are C)
        results.write_bytes(canonical(inspect_manifest(src, tmp_path / "work")))
    before = tree(src)
    _, rec_file = check_export(export(results, TISSUE, TISSUE_SURFACE, "final", tmp_path / "Dfile",
                                      cwd=tmp_path / "work"), tmp_path / "Dfile", exp)
    assert rec_file == rec_dir and rec_file["results_sha256"] == sha(results.read_bytes())
    assert tree(src) == before


@needs_febio
@pytest.mark.parametrize("o, f, layer", [
    (SKULL, TISSUE_SURFACE, "physics"),          # a surface of another object
    (TISSUE, SKULL_SURFACE, "final"),            # the tissue with a bone's surface
    (TISSUE, PLATE_SURFACE, "physics"),
], ids=["bone_with_tissue_surface", "tissue_with_skull_surface", "tissue_with_plate_surface"])
def test_C02_a_surface_that_is_not_the_objects_is_selection_mismatch(two_layer_run, tmp_path, o, f, layer):
    src = copy_run(two_layer_run, tmp_path / "run")
    before = tree(src)
    refused(export(src, o, f, layer, tmp_path / "D", cwd=tmp_path / "work"), "selection_mismatch", mentions=[o])
    assert not (tmp_path / "D").exists() and tree(src) == before


@needs_febio
@pytest.mark.parametrize("o, f", [
    ("tissue.nobody", "surface.tissue.nobody.rest"),  # no such entity
    ("tissue", TISSUE_SURFACE),                      # the v1 key instead of the whole id
    (TISSUE, "tissue.obj"),                          # a file name instead of the surface id
    (TISSUE, "surface.tissue.tissue"),               # a prefix of the surface id
], ids=["unknown_object", "legacy_key", "file_name", "id_prefix"])
def test_C02_an_unknown_object_or_surface_is_refused_not_guessed(two_layer_run, tmp_path, o, f):
    src = copy_run(two_layer_run, tmp_path / "run")
    before = tree(src)
    refused(export(src, o, f, "physics", tmp_path / "D", cwd=tmp_path / "work"), {"selection_mismatch", "missing"})
    assert not (tmp_path / "D").exists() and tree(src) == before


@needs_febio
@pytest.mark.parametrize("layer", ["both", "Physics", "rest", ""])
def test_C02_a_layer_name_outside_physics_and_final_is_refused(two_layer_run, tmp_path, layer):
    src = copy_run(two_layer_run, tmp_path / "run")
    proc = export(src, TISSUE, TISSUE_SURFACE, layer, tmp_path / "D", cwd=tmp_path / "work")
    # argparse choices give a usage error (exit 2); a data-level check gives selection_mismatch (exit 1)
    if proc.returncode == 2:
        refused(proc, "usage", exit_code=2)
    else:
        refused(proc, {"selection_mismatch", "layer_unavailable"})
    assert not (tmp_path / "D").exists()


@needs_febio
@pytest.mark.parametrize("o, f", [(SKULL, SKULL_SURFACE), (PLATE, PLATE_SURFACE)], ids=["skull", "plate"])
@pytest.mark.parametrize("layer", ["physics", "final"])
def test_C02_a_bone_has_no_vertex_stream_layer_unavailable(two_layer_run, tmp_path, o, f, layer):
    # SPEC 5.2: a bone's physics is legacy_no_vertex_array, its final no_display_postprocess; its rigid_track is
    # not a vertex stream, and the tissue's stream must not be handed out in its place
    src = copy_run(two_layer_run, tmp_path / "run")
    before = tree(src)
    refused(export(src, o, f, layer, tmp_path / "D", cwd=tmp_path / "work"), "layer_unavailable",
            mentions=[o, layer])
    assert not (tmp_path / "D").exists() and tree(src) == before


@needs_febio
def test_C02_final_of_a_run_without_a_landmark_layer_is_layer_unavailable(physics_only_run, tmp_path):
    src = copy_run(physics_only_run, tmp_path / "run")
    before = tree(src)
    refused(export(src, TISSUE, TISSUE_SURFACE, "final", tmp_path / "D", cwd=tmp_path / "work"),
            "layer_unavailable", mentions=["final"])
    assert not (tmp_path / "D").exists() and tree(src) == before
    _, rec = check_export(export(src, TISSUE, TISSUE_SURFACE, "physics", tmp_path / "D", cwd=tmp_path / "work"),
                          tmp_path / "D", expected_from_run(src, "physics"))  # guard: physics still exports
    check_against_manifest(rec, src, tmp_path / "work")


@needs_febio
def test_C02_expect_sha256_gates_the_export(two_layer_run, tmp_path):
    src = copy_run(two_layer_run, tmp_path / "run")
    before = tree(src)
    _, rec0 = check_export(export(src, TISSUE, TISSUE_SURFACE, "physics", tmp_path / "D0", cwd=tmp_path / "work"),
                           tmp_path / "D0", expected_from_run(src, "physics"))
    h = sha(canonical(inspect_manifest(src, tmp_path / "work")))
    assert rec0["results_sha256"] == h
    for wrong in ("0" * 64, h[:-1] + ("0" if h[-1] != "0" else "1")):
        err = refused(export(src, TISSUE, TISSUE_SURFACE, "physics", tmp_path / "D", "--expect-sha256", wrong,
                             cwd=tmp_path / "work"), "digest_mismatch")
        assert err["expected"] == wrong and err["actual"] == h
        assert not (tmp_path / "D").exists()
    _, rec = check_export(export(src, TISSUE, TISSUE_SURFACE, "physics", tmp_path / "D", "--expect-sha256", h,
                                 cwd=tmp_path / "work"), tmp_path / "D", expected_from_run(src, "physics"))
    assert rec["results_sha256"] == h
    assert tree(src) == before


@needs_febio
@pytest.mark.parametrize("name, layer", [
    ("physics/display.npy", "physics"), ("playback.pc2", "physics"),
    ("final/display.npy", "final"), ("playback_final.pc2", "final"),
])
def test_C02_one_changed_byte_in_a_source_stream_stops_the_export(two_layer_run, tmp_path, name, layer):
    src = copy_run(two_layer_run, tmp_path / "run")
    as_old_run(src)
    raw = bytearray((src / name).read_bytes())
    raw[-2] ^= 0x01  # inside the last value, same length; provenance still names the old digest
    (src / name).write_bytes(bytes(raw))
    before = tree(src)
    refused(export(src, TISSUE, TISSUE_SURFACE, layer, tmp_path / "D", cwd=tmp_path / "work"),
            {"digest_mismatch", "invalid"}, mentions=[name.split("/")[-1]])
    assert not (tmp_path / "D").exists()
    assert tree(src) == before  # the bad byte stays where it is; nothing is repaired or re-exported over it


@needs_febio
@pytest.mark.parametrize("head", [{"start": 1.0}, {"rate": 2.0}], ids=["start_1", "rate_2"])
def test_C02_an_old_run_cache_with_a_wrong_start_or_rate_is_not_exported(two_layer_run, tmp_path, head):
    src = copy_run(two_layer_run, tmp_path / "run")
    as_old_run(src)
    arr = layer_array(src, "physics")
    (src / "playback.pc2").write_bytes(pc2_bytes(arr.tolist(), **head))
    reseal(src)  # only the header is wrong
    before = tree(src)
    refused(export(src, TISSUE, TISSUE_SURFACE, "physics", tmp_path / "D", cwd=tmp_path / "work"), "invalid",
            mentions=["playback.pc2"])
    assert not (tmp_path / "D").exists() and tree(src) == before


@needs_febio
@pytest.mark.parametrize("case", ["layers_swapped", "frames_swapped"])
def test_C02_an_old_run_with_streams_moved_is_refused_unless_resealed_and_then_told_apart(two_layer_run, tmp_path,
                                                                                          case):
    # ticket 008 check 3, on a run: the moved bytes keep every shape and point count
    good = copy_run(two_layer_run, tmp_path / "good")
    exp_good = expected_from_run(good, "physics")
    _, rec_good = check_export(export(good, TISSUE, TISSUE_SURFACE, "physics", tmp_path / "D0", cwd=tmp_path / "work"),
                               tmp_path / "D0", exp_good)
    h_good = rec_good["results_sha256"]

    def move(run_dir: Path):
        as_old_run(run_dir)
        p, f = layer_array(run_dir, "physics"), layer_array(run_dir, "final")
        if case == "layers_swapped":
            set_layer(run_dir, "physics", f)
            set_layer(run_dir, "final", p)
        else:
            set_layer(run_dir, "physics", p[[1, 0, *range(2, p.shape[0])]])

    stale = copy_run(two_layer_run, tmp_path / "stale")
    move(stale)  # provenance still names the old digests
    before = tree(stale)
    refused(export(stale, TISSUE, TISSUE_SURFACE, "physics", tmp_path / "D1", cwd=tmp_path / "work"),
            {"digest_mismatch", "invalid"})
    assert not (tmp_path / "D1").exists() and tree(stale) == before

    resealed = copy_run(two_layer_run, tmp_path / "resealed")
    move(resealed)
    reseal(resealed)  # self-consistent but not the run the host selected
    proc = export(resealed, TISSUE, TISSUE_SURFACE, "physics", tmp_path / "D2", cwd=tmp_path / "work")
    if proc.returncode == 0:  # if exported at all, the receipt must show it is other bytes
        _, rec = check_export(proc, tmp_path / "D2", expected_from_run(resealed, "physics"))
        assert rec["source_array_sha256"] != exp_good["receipt"]["source_array_sha256"]
        assert rec["results_sha256"] != h_good
    else:
        refused_any(proc)
    refused(export(resealed, TISSUE, TISSUE_SURFACE, "physics", tmp_path / "D3", "--expect-sha256", h_good,
                   cwd=tmp_path / "work"), {"digest_mismatch", "invalid"})
    assert not (tmp_path / "D3").exists()


@needs_febio
def test_C02_a_value_beyond_float32_is_refused_not_written_as_infinity(two_layer_run, tmp_path):
    src = copy_run(two_layer_run, tmp_path / "run")
    as_old_run(src)
    arr = layer_array(src, "final")
    arr[1, 2, 2] = 1e39  # finite in float64, beyond float32's largest value
    with np.errstate(over="ignore"):
        cache = struct.pack(PC2_HEAD, b"POINTCACHE2\0", 1, arr.shape[1], 0.0, 1.0, arr.shape[0]) + \
            arr.astype("<f4").tobytes()  # what a naive writer would produce: +inf
    with pytest.raises(OverflowError):
        struct.pack("<f", 1e39)  # the independent rounding refuses it too
    set_layer(src, "final", arr, cache)
    reseal(src)
    out_parent = tmp_path / "out"
    out_parent.mkdir()
    before = tree(src)
    refused_any(export(src, TISSUE, TISSUE_SURFACE, "final", out_parent / "D", cwd=tmp_path / "work"))
    assert tree(out_parent) == {}  # neither D nor a half-written staging folder
    assert tree(src) == before


@needs_febio
@pytest.mark.parametrize("case", ["frames_not_contiguous", "seconds_not_even"])
def test_C02_a_timeline_one_pc2_cannot_carry_is_refused(two_layer_run, tmp_path, case):
    # SPEC 6: the export needs contiguous absolute frames and evenly spaced seconds; it never fills or shifts.
    # An old run always has [0..T-1], so the case is a hand-written results.json with that one change. No File
    # digest depends on the timeline, so `resign` rewrites nothing; only the results H itself changes, and no file
    # records it.
    work = tmp_path / "work"
    control = copy_run(two_layer_run, tmp_path / "control")
    results = hand_results(control, work)  # control: the same hand-written results without the change
    _, rec = check_export(export(results, TISSUE, TISSUE_SURFACE, "physics", tmp_path / "D0", cwd=work),
                          tmp_path / "D0", expected_from_run(control, "physics"))
    assert rec["results_sha256"] == sha(results.read_bytes())  # the export read this file, not a fallback

    def change(m, _run_dir):
        tl = m["timeline"]
        t = len(tl["absolute_frames"])
        assert tl["absolute_frames"] == list(range(t)) and t >= 3  # SET-UP: an old run's [0..T-1]
        if case == "frames_not_contiguous":
            tl["absolute_frames"] = [0, *range(2, t + 1)]  # one gap; still strictly increasing, same length
        else:
            tl["seconds"] = [*tl["seconds"][:-1], tl["seconds"][-1] + 0.25 / tl["fps"]]  # last step 1.25/fps

    src = copy_run(two_layer_run, tmp_path / "run")
    results = hand_results(src, work, change)
    out_parent = tmp_path / "out"
    out_parent.mkdir()
    before = tree(src)
    err = refused(export(results, TISSUE, TISSUE_SURFACE, "physics", out_parent / "D", cwd=work), "invalid")
    assert "timeline" in str(err["at"]), err  # the refusal is about the timeline, not some other damage
    assert tree(out_parent) == {} and tree(src) == before


def _first_row_1(m, _run_dir):
    # only results.json changes: no File digest depends on first_row
    stream_of(m, TISSUE, "physics")["first_row"] = 1


def _more_rows_than_the_timeline(m, run_dir):
    # The physics array gains one row (the last frame moved 1 mm in z), its cache is the float32 of the new array,
    # its header and the stream state the new shape, and provenance is resealed; the timeline keeps T frames.
    # Digests rewritten (by reseal and `resign`): physics/display.npy, physics/display.json, playback.pc2,
    # provenance.json, the stream's header and array Files and the subject id.
    arr = layer_array(run_dir, "physics")
    longer = np.concatenate([arr, arr[-1:] + np.array([0.0, 0.0, 1.0])])
    set_layer(run_dir, "physics", longer)
    head_path = run_dir / "physics" / "display.json"
    head = json.loads(head_path.read_text(encoding="utf-8"))
    head["shape"] = list(longer.shape)
    head_path.write_text(json.dumps(head, indent=1), encoding="utf-8", newline="\n")
    reseal(run_dir)
    stream_of(m, TISSUE, "physics")["shape"] = list(longer.shape)
    assert longer.shape[0] == len(m["timeline"]["absolute_frames"]) + 1


@needs_febio
@pytest.mark.parametrize("edit", [_first_row_1, _more_rows_than_the_timeline], ids=["first_row_1", "more_rows"])
def test_C02_a_stream_not_starting_at_row_0_or_longer_than_the_timeline_is_invalid(two_layer_run, tmp_path, edit):
    # ruling 50: never rows 0..T-1 under a receipt that says otherwise; `invalid`, nothing written
    work = tmp_path / "work"
    control = copy_run(two_layer_run, tmp_path / "control")
    results = hand_results(control, work)  # control: the same hand-written results without the change
    check_export(export(results, TISSUE, TISSUE_SURFACE, "physics", tmp_path / "D0", cwd=work), tmp_path / "D0",
                 expected_from_run(control, "physics"))
    src = copy_run(two_layer_run, tmp_path / "run")
    results = hand_results(src, work, edit)
    out_parent = tmp_path / "out"
    out_parent.mkdir()
    before = tree(src)
    err = refused(export(results, TISSUE, TISSUE_SURFACE, "physics", out_parent / "D", cwd=work), "invalid")
    assert any(k in str(err["at"]) for k in ("streams", "display")), err  # about the stream, its header or array
    assert tree(out_parent) == {} and tree(src) == before


@needs_febio
def test_C02_hand_written_results_helper_rewrites_exactly_the_recorded_digests(two_layer_run, tmp_path):
    src = copy_run(two_layer_run, tmp_path / "run")
    m = copy.deepcopy(inspect_manifest(src, tmp_path / "work"))
    assert resign(copy.deepcopy(m), src) == m  # the untouched run: every recomputed digest equals the reader's
    raw = bytearray((src / "physics" / "display.npy").read_bytes())
    raw[-1] ^= 0x01
    (src / "physics" / "display.npy").write_bytes(bytes(raw))
    changed = resign(copy.deepcopy(m), src)
    assert changed != m and stream_of(changed, TISSUE, "physics")["array"]["sha256"] == sha(bytes(raw))


# --- the output folder --------------------------------------------------------------------------------------


def test_C02_the_same_request_to_the_same_folder_reuses_the_export(tmp_path):
    src = hand_package(tmp_path / "pkg")
    out_dir = tmp_path / "D"
    first = export(src, BUNDLE_O, BUNDLE_F, "final", out_dir, cwd=tmp_path / "work")
    check_export(first, out_dir, expected_from_bundle(src, "final"))
    files = tree(out_dir)
    second = export(src, BUNDLE_O, BUNDLE_F, "final", out_dir, cwd=tmp_path / "work")
    assert succeeded(second) == succeeded(first) and second.stdout == first.stdout
    assert tree(out_dir) == files
    assert [p.name for p in tmp_path.iterdir() if p.name not in ("pkg", "work")] == ["D"]


def _other_layer(src, tmp_path, out_dir):
    return export(src, BUNDLE_O, BUNDLE_F, "physics", out_dir, cwd=tmp_path / "work")


def _other_source(src, tmp_path, out_dir):
    physics, _ = hand_frames()
    physics[1][2] = [1.0, 1.0, 3.0]
    other = hand_package(tmp_path / "other", physics=physics)
    return export(other, BUNDLE_O, BUNDLE_F, "final", out_dir, cwd=tmp_path / "work")


@pytest.mark.parametrize("request_", [_other_layer, _other_source], ids=["other_layer", "other_source"])
def test_C02_a_folder_holding_another_stream_is_a_conflict_and_left_alone(tmp_path, request_):
    src = hand_package(tmp_path / "pkg")
    out_dir = tmp_path / "D"
    check_export(export(src, BUNDLE_O, BUNDLE_F, "final", out_dir, cwd=tmp_path / "work"), out_dir,
                 expected_from_bundle(src, "final"))
    files = tree(out_dir)
    refused(request_(src, tmp_path, out_dir), "conflict")
    assert tree(out_dir) == files


def _only(name):
    def make(out_dir: Path):
        (out_dir / ("playback.pc2" if name == "playback.json" else "playback.json")).unlink()
    return make


def _extra_file(out_dir: Path):
    (out_dir / "notes.txt").write_bytes(b"mine")


def _flip_cache_byte(out_dir: Path):
    raw = bytearray((out_dir / "playback.pc2").read_bytes())
    raw[-1] ^= 0x01
    (out_dir / "playback.pc2").write_bytes(bytes(raw))


def _flip_receipt_byte(out_dir: Path):
    raw = (out_dir / "playback.json").read_bytes()
    assert raw.count(b"bundle.surface") == 1
    (out_dir / "playback.json").write_bytes(raw.replace(b"bundle.surface", b"bundle.surfacf"))


def _cache_of_other_layer(out_dir: Path):
    # same header, same length: the physics values under the final receipt
    physics, _ = hand_frames()
    (out_dir / "playback.pc2").write_bytes(pc2_bytes(physics))


@pytest.mark.parametrize("spoil", [_only("playback.json"), _only("playback.pc2"), _extra_file],
                         ids=["only_receipt", "only_cache", "extra_file"])
def test_C02_a_folder_with_partial_or_extra_files_is_a_conflict_and_left_alone(tmp_path, spoil):
    src = hand_package(tmp_path / "pkg")
    out_dir = tmp_path / "D"
    check_export(export(src, BUNDLE_O, BUNDLE_F, "final", out_dir, cwd=tmp_path / "work"), out_dir,
                 expected_from_bundle(src, "final"))
    spoil(out_dir)
    files = tree(out_dir)
    refused(export(src, BUNDLE_O, BUNDLE_F, "final", out_dir, cwd=tmp_path / "work"), "conflict")
    assert tree(out_dir) == files


@pytest.mark.parametrize("spoil", [_flip_cache_byte, _flip_receipt_byte, _cache_of_other_layer],
                         ids=["cache_byte", "receipt_byte", "cache_of_other_layer"])
def test_C02_an_existing_export_with_changed_bytes_is_an_error_not_replaced(tmp_path, spoil):
    src = hand_package(tmp_path / "pkg")
    out_dir = tmp_path / "D"
    check_export(export(src, BUNDLE_O, BUNDLE_F, "final", out_dir, cwd=tmp_path / "work"), out_dir,
                 expected_from_bundle(src, "final"))
    spoil(out_dir)
    files = tree(out_dir)
    refused(export(src, BUNDLE_O, BUNDLE_F, "final", out_dir, cwd=tmp_path / "work"), {"conflict", "digest_mismatch"})
    assert tree(out_dir) == files  # the damaged export is reported, never silently rewritten


@pytest.mark.parametrize("kind", ["empty_folder", "a_file"])
def test_C02_an_out_path_that_exists_but_is_no_export_is_refused(tmp_path, kind):
    src = hand_package(tmp_path / "pkg")
    out_dir = tmp_path / "D"
    if kind == "empty_folder":
        out_dir.mkdir()  # SPEC 6: D must not exist, or hold exactly this export
    else:
        out_dir.write_bytes(b"not a folder")
    before = tree(out_dir)
    refused(export(src, BUNDLE_O, BUNDLE_F, "final", out_dir, cwd=tmp_path / "work"), {"conflict", "io"})
    assert tree(out_dir) == before


def test_C02_concurrent_identical_requests_end_with_one_complete_export(tmp_path):
    src = hand_package(tmp_path / "pkg")
    parent = tmp_path / "out"
    parent.mkdir()
    out_dir = parent / "D"
    work = tmp_path / "work"
    work.mkdir()
    procs = [subprocess.Popen([sys.executable, "-m", "asrp_core.cli", *export_args(src, BUNDLE_O, BUNDLE_F, "final",
                                                                                   out_dir)],
                              cwd=work, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8",
                              errors="replace") for _ in range(4)]
    results = []
    for p in procs:
        stdout, stderr = p.communicate(timeout=600)
        results.append(subprocess.CompletedProcess(p.args, p.returncode, stdout, stderr))
    for r in results:  # every racer either won or found exactly this export and reused it
        succeeded(r)
    assert len({r.stdout for r in results}) == 1
    check_export(results[0], out_dir, expected_from_bundle(src, "final"))
    assert [p.name for p in parent.iterdir()] == ["D"]


def test_C02_an_export_killed_at_any_moment_never_leaves_a_partial_folder_under_its_name(tmp_path):
    # SPEC 6: written in a private sibling, verified, then renamed: at every instant D is absent or complete
    src = hand_package(tmp_path / "pkg")
    exp = expected_from_bundle(src, "physics")
    work = tmp_path / "work"
    work.mkdir()
    for i, delay in enumerate((0.05, 0.15, 0.3, 0.45, 0.6, 0.8, 1.0, 1.3, 1.7)):
        out_dir = tmp_path / f"out{i}" / "D"
        out_dir.parent.mkdir()
        p = subprocess.Popen([sys.executable, "-m", "asrp_core.cli", *export_args(src, BUNDLE_O, BUNDLE_F, "physics",
                                                                                  out_dir)],
                             cwd=work, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        time.sleep(delay)
        p.kill()
        p.communicate(timeout=60)
        if out_dir.exists():
            assert sorted(x.name for x in out_dir.iterdir()) == ["playback.json", "playback.pc2"], (delay, os.listdir(out_dir))
            assert (out_dir / "playback.pc2").read_bytes()[32:] == exp["payload"]
            json.loads((out_dir / "playback.json").read_text(encoding="utf-8"))
        # whatever the kill left, the same request afterwards completes or reuses
        check_export(export(src, BUNDLE_O, BUNDLE_F, "physics", out_dir, cwd=work), out_dir, exp)


@pytest.mark.parametrize("drop", ["--out", "--layer", "--object", "--surface"])
def test_C02_export_without_a_required_argument_is_a_usage_error(tmp_path, drop):
    src = hand_package(tmp_path / "pkg")
    args = export_args(src, BUNDLE_O, BUNDLE_F, "physics", tmp_path / "D")
    i = args.index(drop)
    del args[i:i + 2]
    refused(cli(*args, cwd=tmp_path / "work"), "usage", exit_code=2)
    assert not (tmp_path / "D").exists()


# --- review round: damaged exports, links at D, nothing left behind -----------------------------------------


@pytest.mark.parametrize("damaged", ["cache", "receipt"])
def test_C02_a_damaged_existing_export_names_the_file_and_both_digests(tmp_path, damaged):
    # coordinator ruling 1: expected/actual are the two digests of the damaged file, `at` names that file
    src = hand_package(tmp_path / "pkg")
    out_dir = tmp_path / "D"
    check_export(export(src, BUNDLE_O, BUNDLE_F, "final", out_dir, cwd=tmp_path / "work"), out_dir,
                 expected_from_bundle(src, "final"))
    good_receipt = (out_dir / "playback.json").read_bytes()
    if damaged == "cache":
        _flip_cache_byte(out_dir)
        name = "playback.pc2"
        want = json.loads(good_receipt)["cache"]["sha256"]  # what the receipt records
    else:
        # one byte that leaves the receipt disagreeing with itself (no longer JSON), not one that could read as
        # a self-consistent receipt of another request
        assert good_receipt.endswith(b"}")
        (out_dir / "playback.json").write_bytes(good_receipt[:-1] + b"]")
        name = "playback.json"
        want = sha(good_receipt)  # the receipt this request builds (the first export wrote exactly it)
    files = tree(out_dir)
    err = refused(export(src, BUNDLE_O, BUNDLE_F, "final", out_dir, cwd=tmp_path / "work"), "digest_mismatch")
    assert err["expected"] == want, err
    assert err["actual"] == sha((out_dir / name).read_bytes()) != want, err
    assert str(err["at"]).replace("\\", "/").endswith(name), err
    assert tree(out_dir) == files


def _make_link(link: Path, target: Path, kind: str) -> None:
    if kind == "junction":
        if sys.platform != "win32":
            pytest.skip("a junction is a Windows reparse point; this machine is not Windows")
        proc = subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)], capture_output=True, text=True,
                              encoding="utf-8", errors="replace")
        if proc.returncode != 0 or not link.exists():
            pytest.skip(f"this machine cannot create a junction: {proc.stdout} {proc.stderr}")
    else:
        try:
            os.symlink(target, link, target_is_directory=True)
        except (OSError, NotImplementedError) as e:
            pytest.skip(f"this machine cannot create a directory symlink (needs the privilege): {e}")


@pytest.mark.parametrize("kind", ["junction", "symlink"])
@pytest.mark.parametrize("target_holds", ["this_export", "nothing"])
def test_C02_a_link_at_d_is_a_conflict_and_nothing_is_written_through_it(tmp_path, kind, target_holds):
    # coordinator ruling 2: D must be a real folder
    src = hand_package(tmp_path / "pkg")
    target = tmp_path / "target"
    if target_holds == "this_export":
        check_export(export(src, BUNDLE_O, BUNDLE_F, "final", target, cwd=tmp_path / "work"), target,
                     expected_from_bundle(src, "final"))
    else:
        target.mkdir()
    out_dir = tmp_path / "out" / "D"
    out_dir.parent.mkdir()
    _make_link(out_dir, target, kind)
    held = tree(target)
    refused(export(src, BUNDLE_O, BUNDLE_F, "final", out_dir, cwd=tmp_path / "work"), "conflict")
    assert tree(target) == held
    assert os.path.lexists(out_dir) and [p.name for p in out_dir.parent.iterdir()] == ["D"]


def _not_a_file(kind: str, name: str):
    """Replace D/name (a verified export's file) by something that is not a regular file inside D; returns the
    folder outside D whose contents must stay untouched (None when there is none)."""
    def make(out_dir: Path, outside: Path):
        member = out_dir / name
        if kind == "folder":
            member.unlink()
            member.mkdir()
            return None
        outside.mkdir()
        if kind == "symlink":  # a file link whose target holds exactly the right bytes
            member.rename(outside / name)
            try:
                os.symlink(outside / name, member)
            except (OSError, NotImplementedError) as e:
                (outside / name).rename(member)
                pytest.skip(f"this machine cannot create a file symlink (needs the privilege): {e}")
        else:  # a junction (folder link) of that name, to a folder that holds the right file
            (outside / name).write_bytes(member.read_bytes())
            member.unlink()
            _make_link(member, outside, "junction")
        return outside
    return make


@pytest.mark.parametrize("name", ["playback.json", "playback.pc2"])
@pytest.mark.parametrize("kind", ["folder", "symlink", "junction"])
def test_C02_an_export_name_that_is_not_a_regular_file_in_d_is_a_conflict(tmp_path, kind, name):
    # SPEC 6 / ruling 52: only a real folder holding exactly this export's two regular files is reused; a folder,
    # link or junction under an export name is `conflict` (not `io`), and nothing in D or at a target changes
    src = hand_package(tmp_path / "pkg")
    out_dir = tmp_path / "D"
    check_export(export(src, BUNDLE_O, BUNDLE_F, "final", out_dir, cwd=tmp_path / "work"), out_dir,
                 expected_from_bundle(src, "final"))  # the right bytes, checked independently
    right = (out_dir / name).read_bytes()
    outside = _not_a_file(kind, name)(out_dir, tmp_path / "outside")
    if kind == "symlink":  # through the link, D/name reads exactly the verified export's bytes
        assert (out_dir / name).read_bytes() == right
    if kind == "junction":
        assert (out_dir / name / name).read_bytes() == right
    held, held_outside = ltree(out_dir), (tree(outside) if outside else None)
    refused(export(src, BUNDLE_O, BUNDLE_F, "final", out_dir, cwd=tmp_path / "work"), "conflict")
    assert ltree(out_dir) == held
    if outside:
        assert tree(outside) == held_outside


DEEP_REFUSALS = {
    # name: (selection, --out below a fresh folder); the first three fail after the parents could be made
    "bad_char_in_a_parent": ((BUNDLE_O, BUNDLE_F, "physics"), "n1/n2/x?y/D"),
    "stream_name_in_d": ((BUNDLE_O, BUNDLE_F, "physics"), "n1/n2/n3/D:alt"),
    "over_long_parent": ((BUNDLE_O, BUNDLE_F, "physics"), "n1/n2/" + "a" * 300 + "/D"),
    "selection_mismatch": ((TISSUE, TISSUE_SURFACE, "physics"), "n1/n2/n3/D"),
    "layer_unavailable": ((BUNDLE_O, BUNDLE_F, "final"), "n1/n2/n3/D"),
}


@pytest.mark.parametrize("case", sorted(DEEP_REFUSALS))
def test_C02_a_refusal_leaves_no_new_folder_outside_d(tmp_path, case):
    # coordinator ruling 3: no folder that did not exist before the call exists after it
    src = hand_package(tmp_path / "pkg", layers=1)
    (o, f, layer), rel = DEEP_REFUSALS[case]
    base = tmp_path / "base"
    base.mkdir()
    refused_any(export(src, o, f, layer, base / rel, cwd=tmp_path / "work"))
    assert tree(base) == {}, sorted(tree(base))
