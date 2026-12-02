"""C02 / T-44 ticket 005: `asrp results inspect <folder>` on a stand-alone old playback package.

A stand-alone package is a folder with a playback.json of format asrp-playback/1 and the PC2 caches it names,
and no run records. The command must return the results manifest of SPEC section 5 with the limited scope of
section 5.2 item 3 (subject kind legacy_bundle, order scope bundle_only, float32 streams from the PC2 files),
read only: nothing in the folder is created or changed.

Where expected values come from:
- the package is written by hand in this file with json and struct (ticket 005, check 1), and once more by the
  existing writer `playback.write_surface_bundle`, so the old writer's real output is covered too;
- frames, points, header fields and values are read back from the PC2 bytes with struct, here, not by the product;
- lengths and sha256 of each file come from hashlib on the bytes on disk;
- the bundle id, the canonical encoding C and the rest-geometry fingerprint are recomputed here from the formulas
  in SPEC sections 1, 4 and 5.2; the two helpers are checked against the constants the spec pins on S1 (section 8);
- field values pinned by the spec text (kinds, scopes, null fields, dtype, producer) are quoted from it.
"""

import hashlib
import json
import math
import shutil
import struct
import subprocess
import sys
from pathlib import Path

import numpy as np
import pytest
from test_t44_formats import bound_source as bound_source
from test_t44_formats import run_case as run_case

from asrp_core import playback

REPO = Path(__file__).resolve().parents[1]
S1 = REPO / "tests" / "fixtures" / "s1"
ERROR_CODES = {"usage", "unsupported_format", "invalid", "missing", "digest_mismatch", "store_mismatch",
               "selection_mismatch", "layer_unavailable", "order_unverified", "conflict", "io"}
PC2_HEAD = "<12siiffi"  # SPEC section 6 / playback.write_pc2: magic, version, points, start, rate, samples

# The hand-made package of ticket 005 check 1 (and SPEC section 8, third row): four points, two frames, two
# layers; the rest surface is two triangles. Row 2 is (1,1,0) on frame 0, physics (1,1,2) and final (1,1,5) on
# frame 1, in mm. Row 0 carries a negative zero, which the rest fingerprint must fold to +0 (SPEC section 4).
REST = [[0.0, -0.0, 0.0], [2.0, 0.0, 0.0], [1.0, 1.0, 0.0], [0.0, 2.0, 0.0]]
FACES = [[0, 1, 2], [0, 2, 3]]
FPS = 24.0


# --- independent helpers ----------------------------------------------------------------------------------


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def canonical(value) -> bytes:
    """C of SPEC section 1."""
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode("utf-8")


def rest_fingerprint(vertices, faces) -> str:
    """reference_sha256 of SPEC section 4: 'ASRP-REST-1' NUL, u64 V, f64 xyz per row (-0 -> +0), u64 F, per face
    u64 corner count and u64 rows; nothing sorted."""
    def u(n):
        return struct.pack("<Q", n)
    raw = b"ASRP-REST-1\0" + u(len(vertices))
    raw += b"".join(struct.pack("<3d", *((float(x) if x else 0.0) for x in v)) for v in vertices)
    raw += u(len(faces)) + b"".join(u(len(f)) + b"".join(u(int(i)) for i in f) for f in faces)
    return sha(raw)


def pc2_bytes(frames, start=0.0, rate=1.0, points=None, samples=None, version=1, magic=b"POINTCACHE2\0") -> bytes:
    """A PC2 file written with struct only; header fields can be forced to wrong values."""
    flat = [c for frame in frames for row in frame for c in row]
    points = len(frames[0]) if points is None else points
    samples = len(frames) if samples is None else samples
    return struct.pack(PC2_HEAD, magic, version, points, start, rate, samples) + struct.pack(f"<{len(flat)}f", *flat)


def read_pc2(path: Path) -> dict:
    """Header and float32 values of a PC2 file, read with struct."""
    raw = path.read_bytes()
    magic, version, points, start, rate, samples = struct.unpack(PC2_HEAD, raw[:32])
    values = struct.unpack(f"<{points * samples * 3}f", raw[32:32 + 12 * points * samples])
    frames = [[list(values[(f * points + p) * 3:(f * points + p) * 3 + 3]) for p in range(points)] for f in range(samples)]
    return {"magic": magic, "version": version, "points": points, "start": start, "rate": rate,
            "samples": samples, "frames": frames, "length": len(raw)}


def file_entry(folder: Path, name: str) -> dict:
    """File={path,format,bytes,sha256} of SPEC section 5.1, format by the rules of section 5.2."""
    data = (folder / name).read_bytes()
    if name.endswith(".pc2"):
        fmt = "pc2/1"
    else:
        fmt = json.loads(data.decode("utf-8"))["format"]  # JSON: its own format string
    return {"path": name, "format": fmt, "bytes": len(data), "sha256": sha(data)}


def expected(folder: Path) -> dict:
    """What the manifest of a stand-alone package must say, computed from the package's bytes only."""
    pb = json.loads((folder / "playback.json").read_text(encoding="utf-8"))
    layers = {"physics": pb.get("versions", {}).get("physics", pb["cache"])}
    if "versions" in pb and "final" in pb["versions"]:
        layers["final"] = pb["versions"]["final"]
    names = sorted({"playback.json", *layers.values()})  # package evidence: playback.json plus the declared caches
    files = [file_entry(folder, n) for n in names]
    heads = {layer: read_pc2(folder / name) for layer, name in layers.items()}
    t = heads["physics"]["samples"]
    v = heads["physics"]["points"]
    return {
        "pb": pb,
        "layers": layers,
        "files": files,
        "by_path": {f["path"]: f for f in files},
        "bundle_id": "legacy-bundle." + sha(canonical(files)),  # SPEC 5.2 item 3
        "T": t,
        "V": v,
        "heads": heads,
        "fps": pb["fps"],
        "reference_sha256": rest_fingerprint(pb["vertices"], pb["faces"]),
    }


def tree(root: Path) -> dict:
    """Every file's bytes and every directory under root, to show that nothing was written."""
    return {p.relative_to(root).as_posix(): (p.read_bytes() if p.is_file() else "<dir>") for p in sorted(root.rglob("*"))}


# --- packages -----------------------------------------------------------------------------------------------


def hand_frames():
    frame0 = [list(r) for r in REST]
    physics1 = [list(r) for r in REST]
    physics1[2] = [1.0, 1.0, 2.0]
    final1 = [list(r) for r in REST]
    final1[2] = [1.0, 1.0, 5.0]
    return [frame0, physics1], [frame0, final1]


def hand_package(folder: Path, layers: int = 2, **overrides) -> Path:
    """The ticket's package, written with json and struct only (no product writer). Fields mirror what the old
    writer (`write_surface_bundle`) puts in an asrp-playback/1 playback.json."""
    folder.mkdir(parents=True, exist_ok=True)
    physics, final = hand_frames()
    pb = {"format": "asrp-playback/1", "units": "mm", "fps": FPS, "frame_count": 2, "node_ids": None,
          "vertices": REST, "faces": FACES, "face_materials": [0, 0], "materials": ["tissue"],
          "cache": "playback.pc2",
          "source": {"feb": "model.feb", "feb_sha256": "0" * 64, "surface": "tissue.obj"}}
    if layers == 2:
        pb["versions"] = {"physics": "playback.pc2", "final": "playback_final.pc2"}
        (folder / "playback_final.pc2").write_bytes(pc2_bytes(final))
    pb.update(overrides)
    (folder / "playback.pc2").write_bytes(pc2_bytes(physics))
    # indent=1 on purpose: the evidence covers the raw bytes, not a re-encoding
    (folder / "playback.json").write_bytes(json.dumps(pb, indent=1).encode("utf-8"))
    return folder


def writer_package(folder: Path, tmp: Path, final: bool) -> Path:
    """A package from the old writer itself: four points, one quad, three frames at 30 fps."""
    folder.mkdir(parents=True)
    feb = tmp / "writer_model.feb"  # outside the package: a stand-alone package has no run inputs
    feb.write_text("<febio_spec/>", encoding="utf-8")
    verts = [[0.0, 0.0, 0.0], [3.0, 0.0, 0.0], [3.0, 3.0, 0.0], [0.0, 3.0, 0.0]]
    frames = np.array([verts] * 3, dtype=float)
    frames[1:, 2, 2] = [0.5, 1.25]
    finals = frames + np.array([0.0, 0.0, 4.0]) if final else None
    playback.write_surface_bundle(folder, verts, [[0, 1, 2, 3]], frames, 30.0, feb, "lips", "lips.obj", finals)
    return folder


# --- running the command ------------------------------------------------------------------------------------


def inspect(target: Path, *extra, cwd: Path) -> subprocess.CompletedProcess:
    """The real entry point, `asrp results inspect`, as a subprocess, from a working folder of its own."""
    cwd.mkdir(parents=True, exist_ok=True)
    return subprocess.run([sys.executable, "-m", "asrp_core.cli", "results", "inspect", str(target), *map(str, extra)],
                          cwd=cwd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=300)


def said(proc: subprocess.CompletedProcess) -> str:
    return f"exit {proc.returncode}\nstdout: {proc.stdout}\nstderr: {proc.stderr}"


def succeeded(proc: subprocess.CompletedProcess) -> dict:
    """SPEC section 2: exit 0, stdout is one UTF-8 JSON object and a LF, nothing on stderr's error channel."""
    assert proc.returncode == 0, said(proc)
    assert proc.stdout.endswith("\n") and proc.stdout.count("\n") == 1, said(proc)
    manifest = json.loads(proc.stdout)
    assert isinstance(manifest, dict)
    return manifest


def refused(proc: subprocess.CompletedProcess, codes, where: str | None = None, exit_code: int = 1) -> dict:
    """SPEC section 2: no success output; stderr is exactly one JSON object {code,message,at,expected,actual} + LF."""
    codes = {codes} if isinstance(codes, str) else set(codes)
    assert proc.returncode == exit_code, said(proc)
    assert proc.stdout == "", said(proc)
    assert proc.stderr.endswith("\n") and proc.stderr.count("\n") == 1, said(proc)
    err = json.loads(proc.stderr)
    assert set(err) == {"code", "message", "at", "expected", "actual"}, err
    assert err["code"] in ERROR_CODES and err["code"] in codes, err
    assert "legacy_bundle" not in proc.stderr
    if where is not None:
        assert where in str(err["at"]), f"the error must point at {where}: {err}"
    return err


def check_bundle_manifest(m: dict, exp: dict, folder: Path):
    """Everything ticket 005 and SPEC 5.1/5.2 item 3 pin for a stand-alone package."""
    assert m["format"] == "asrp-results/1"
    s = m["subject"]
    assert s["kind"] == "legacy_bundle"
    assert s["id"] == exp["bundle_id"]
    for unknown in ("recorded_run_id", "session_id", "state_id", "parent_state_id", "build_id"):
        assert unknown in s and s[unknown] is None, (unknown, s)  # unknown fields explicitly null, not left out
    assert s["continuable"] is False
    # scene identity cannot be rebuilt from a package: null (5.2 item 3); 'unavailable' from the 5.1 enum
    assert m["scene"] == {"store_id": None, "revision": None, "verification": "unavailable"}
    # SPEC 5.1: coordinates as in the scene view (section 4)
    assert m["coordinates"] == {"length_unit": "mm", "up": "Z", "space": "world", "vertex_order": "source_rows_0_based"}
    assert m["producer"]["software"] is None  # no provenance in a package: missing, explicitly null

    assert m["evidence"] == exp["files"]  # playback.json plus its declared caches, by path, hashlib-checked

    st = m["status"]
    assert st["execution"] == "unknown" and st["plausibility_passed"] is None
    assert st["verification_scope"] == "bundle_only"
    assert isinstance(st["warnings"], list) and all(isinstance(w, str) for w in st["warnings"])

    t = exp["T"]
    tl = m["timeline"]
    assert tl["fps"] == exp["fps"]
    assert tl["absolute_frames"] == list(range(t))
    assert tl["seconds"] == [i / exp["fps"] for i in range(t)]  # binary64 i/fps, exactly
    assert all(math.isfinite(x) for x in tl["seconds"])

    rest = exp["by_path"]["playback.json"]
    assert m["surfaces"] == [{"object_id": "bundle.object", "surface_id": "bundle.surface",
                              "reference_sha256": exp["reference_sha256"], "rest": rest,
                              "order_scope": "bundle_only"}]

    streams = m["streams"]
    assert [(x["object_id"], x["surface_id"], x["layer"]) for x in streams] == [
        ("bundle.object", "bundle.surface", "physics"), ("bundle.object", "bundle.surface", "final")]
    for x in streams:
        name = exp["layers"].get(x["layer"])
        if name is None:
            assert x["available"] is False
            assert isinstance(x["reason"], str) and x["reason"].strip(), x  # a stated reason, not silence
            for field in ("producer", "header", "array", "dtype", "shape", "first_row"):
                assert x[field] is None, (field, x)
            continue
        head = exp["heads"][x["layer"]]
        assert x["available"] is True and x["reason"] is None
        assert x["producer"] == "legacy.pc2"
        assert x["header"] == rest
        assert x["array"] == exp["by_path"][name]  # this layer's own cache, never the other layer's
        assert x["dtype"] == "float32"
        assert x["shape"] == [head["samples"], head["points"], 3] == [t, exp["V"], 3]
        assert x["first_row"] == 0
    assert m["rigid_tracks"] == []  # a package has no bones

    # nothing tied to this machine or this opening (5.2: no absolute paths in warnings)
    text = json.dumps(m, ensure_ascii=False)
    for form in (str(folder), folder.as_posix(), str(folder).replace("\\", "\\\\")):
        assert form not in text


# --- the helpers themselves ---------------------------------------------------------------------------------


def test_C02_helpers_reproduce_the_constants_the_spec_pins_on_s1():
    # SPEC section 8: tissue.obj has 58 vertices, 112 faces and this fingerprint
    points, faces = [], []
    for line in (S1 / "tissue.obj").read_text(encoding="utf-8").splitlines():
        words = line.split()
        if words[:1] == ["v"]:
            points.append([float(x) for x in words[1:4]])
        if words[:1] == ["f"]:
            faces.append([int(x.split("/")[0]) - 1 for x in words[1:]])
    assert (len(points), len(faces)) == (58, 112)
    assert rest_fingerprint(points, faces) == "b2a2dfd932a121cd1f3c0a3a4c65e2ae16dfe9f97e63db58b0f8b5b2ab96e680"
    sample = canonical(json.loads('{"z":"\\u5507","a":[1.0,-0.0,1e-7]}'))
    assert sample.hex() == "7b2261223a5b312e302c2d302e302c31652d30375d2c227a223a22e59487227d"
    assert rest_fingerprint([[0.0, -0.0, 0.0]], []) == rest_fingerprint([[0.0, 0.0, 0.0]], [])
    assert rest_fingerprint([[0.0, 0.0, 1.0]], []) != rest_fingerprint([[0.0, 0.0, 0.0]], [])


def test_C02_the_hand_made_package_holds_the_ticket_values(tmp_path):
    folder = hand_package(tmp_path / "pkg")
    physics, final = read_pc2(folder / "playback.pc2"), read_pc2(folder / "playback_final.pc2")
    for head in (physics, final):
        assert (head["magic"], head["version"], head["points"], head["start"], head["rate"], head["samples"]) == (
            b"POINTCACHE2\0", 1, 4, 0.0, 1.0, 2)
        assert head["length"] == 32 + 12 * 2 * 4
        assert head["frames"][0][2] == [1.0, 1.0, 0.0]
    assert physics["frames"][1][2] == [1.0, 1.0, 2.0] and final["frames"][1][2] == [1.0, 1.0, 5.0]
    # the struct writer and the product's PC2 writer agree byte for byte on these frames
    playback.write_pc2(tmp_path / "w.pc2", physics["frames"])
    assert (tmp_path / "w.pc2").read_bytes() == (folder / "playback.pc2").read_bytes()


# --- the manifest of a good package -------------------------------------------------------------------------


def test_C02_a_two_layer_package_gives_a_bundle_only_manifest_and_writes_nothing(tmp_path):
    folder = hand_package(tmp_path / "pkg")
    before = tree(tmp_path)
    first = inspect(folder, cwd=tmp_path / "work")
    m = succeeded(first)
    check_bundle_manifest(m, expected(folder), folder)
    second = inspect(folder, cwd=tmp_path / "work")
    assert succeeded(second) == m and second.stdout == first.stdout  # same object, same bytes, twice
    after = tree(tmp_path)
    assert after.pop("work") == "<dir>" and before == after  # no store, no results.json, no cache, anywhere


def test_C02_a_physics_only_package_states_why_final_is_missing(tmp_path):
    folder = hand_package(tmp_path / "pkg", layers=1)
    before = tree(folder)
    m = succeeded(inspect(folder, cwd=tmp_path / "work"))
    exp = expected(folder)
    assert set(exp["layers"]) == {"physics"} and [f["path"] for f in exp["files"]] == ["playback.json", "playback.pc2"]
    check_bundle_manifest(m, exp, folder)
    assert m["streams"][1]["available"] is False
    assert tree(folder) == before


@pytest.mark.parametrize("final", [False, True], ids=["physics_only", "physics_and_final"])
def test_C02_a_package_from_the_old_writer_is_read(tmp_path, final):
    folder = writer_package(tmp_path / "pkg", tmp_path, final)
    before = tree(folder)
    m = succeeded(inspect(folder, cwd=tmp_path / "work"))
    exp = expected(folder)
    assert (exp["T"], exp["V"], exp["fps"]) == (3, 4, 30.0)  # read back with struct and json, not from the product
    check_bundle_manifest(m, exp, folder)
    assert [x["available"] for x in m["streams"]] == [True, final]
    assert tree(folder) == before


def test_C02_the_bundle_id_and_the_manifest_survive_moving_the_folder(tmp_path):
    folder = hand_package(tmp_path / "pkg")
    m = succeeded(inspect(folder, cwd=tmp_path / "work"))
    h = sha(canonical(m))  # SPEC section 2: a folder is checked by the H of its virtual manifest, C-encoded
    moved = tmp_path / "moved here 旧包" / "x"
    moved.parent.mkdir()
    shutil.move(str(folder), str(moved))
    again = succeeded(inspect(moved, cwd=tmp_path / "work"))
    assert again == m and again["subject"]["id"] == expected(moved)["bundle_id"]
    check_bundle_manifest(again, expected(moved), moved)
    succeeded(inspect(moved, "--expect-sha256", h, cwd=tmp_path / "work"))


def test_C02_a_different_cache_value_is_a_different_bundle(tmp_path):
    # a hard-coded id or evidence list would not notice; the id must follow the bytes
    a = hand_package(tmp_path / "a")
    b = hand_package(tmp_path / "b")
    physics, _ = hand_frames()
    physics[1][2] = [1.0, 1.0, 3.0]
    (b / "playback.pc2").write_bytes(pc2_bytes(physics))
    ma = succeeded(inspect(a, cwd=tmp_path / "work"))
    mb = succeeded(inspect(b, cwd=tmp_path / "work"))
    assert ma["subject"]["id"] != mb["subject"]["id"]
    check_bundle_manifest(mb, expected(b), b)


# --- --expect-sha256 ----------------------------------------------------------------------------------------


def test_C02_expect_sha256_passes_for_the_same_bytes_and_refuses_a_changed_file(tmp_path):
    folder = hand_package(tmp_path / "pkg")
    m = succeeded(inspect(folder, cwd=tmp_path / "work"))
    h = sha(canonical(m))
    assert succeeded(inspect(folder, "--expect-sha256", h, cwd=tmp_path / "work")) == m

    # change one value in the final cache, keeping it a valid PC2 of the same size
    _, final = hand_frames()
    final[1][2] = [1.0, 1.0, 6.0]
    (folder / "playback_final.pc2").write_bytes(pc2_bytes(final))
    before = tree(folder)
    err = refused(inspect(folder, "--expect-sha256", h, cwd=tmp_path / "work"), "digest_mismatch")
    assert err["expected"] == h
    now = succeeded(inspect(folder, cwd=tmp_path / "work"))
    assert err["actual"] == sha(canonical(now)) != h
    assert tree(folder) == before  # the changed bytes stay as they are; nothing is rewritten

    refused(inspect(folder, "--expect-sha256", "0" * 64, cwd=tmp_path / "work"), "digest_mismatch")


# --- refusals: the caches -----------------------------------------------------------------------------------


def _frames():
    physics, final = hand_frames()
    return physics, final


BAD_CACHES = {
    # name: (which file, bytes)
    "cut_short": ("playback.pc2", lambda: pc2_bytes(_frames()[0])[:-4]),
    "trailing_bytes": ("playback.pc2", lambda: pc2_bytes(_frames()[0]) + b"\0\0\0\0"),
    "start_not_zero": ("playback.pc2", lambda: pc2_bytes(_frames()[0], start=1.0)),
    "rate_not_one": ("playback_final.pc2", lambda: pc2_bytes(_frames()[1], rate=2.0)),
    "three_points_for_four_vertices": ("playback.pc2", lambda: pc2_bytes([f[:3] for f in _frames()[0]])),
    "one_sample_for_two_frames": ("playback_final.pc2", lambda: pc2_bytes(_frames()[1][:1])),
    "header_count_lies": ("playback.pc2", lambda: pc2_bytes(_frames()[0], samples=3)),
    "version_2": ("playback.pc2", lambda: pc2_bytes(_frames()[0], version=2)),
    "final_shorter_than_physics": ("playback_final.pc2", lambda: pc2_bytes(_frames()[1])[:40]),
}


@pytest.mark.parametrize("case", sorted(BAD_CACHES))
def test_C02_a_bad_cache_is_refused_and_named(tmp_path, case):
    folder = hand_package(tmp_path / "pkg")
    name, make = BAD_CACHES[case]
    (folder / name).write_bytes(make())
    before = tree(folder)
    refused(inspect(folder, cwd=tmp_path / "work"), "invalid", where=name)
    assert tree(folder) == before


@pytest.mark.parametrize("case", ["nan_in_physics", "infinity_in_final"])
def test_C02_a_cache_holding_a_non_finite_value_is_refused(tmp_path, case):
    # coordinator ruling on open point 6: NaN or an infinite float32 in a cache is `invalid`, naming the file.
    # The bad value sits on frame 1, not frame 0, so a check of the first frame alone does not catch it.
    folder = hand_package(tmp_path / "pkg")
    physics, final = hand_frames()
    if case == "nan_in_physics":
        name, frames = "playback.pc2", physics
        frames[1][1][0] = float("nan")
    else:
        name, frames = "playback_final.pc2", final
        frames[1][3][2] = float("inf")
    (folder / name).write_bytes(pc2_bytes(frames))
    value = read_pc2(folder / name)["frames"][1][1 if case == "nan_in_physics" else 3]
    assert not all(math.isfinite(c) for c in value)  # the struct writer really put the bad float32 there
    before = tree(folder)
    refused(inspect(folder, cwd=tmp_path / "work"), "invalid", where=name)
    assert tree(folder) == before


def test_C02_a_cache_with_a_wrong_magic_is_refused(tmp_path):
    folder = hand_package(tmp_path / "pkg")
    (folder / "playback.pc2").write_bytes(pc2_bytes(_frames()[0], magic=b"POINTCACHE3\0"))
    # SPEC does not say whether a foreign magic is 'invalid' or 'unsupported_format'; either names the file
    refused(inspect(folder, cwd=tmp_path / "work"), {"invalid", "unsupported_format"}, where="playback.pc2")


# --- refusals: playback.json --------------------------------------------------------------------------------


def test_C02_a_damaged_playback_json_is_refused(tmp_path):
    folder = hand_package(tmp_path / "pkg")
    raw = (folder / "playback.json").read_bytes()
    (folder / "playback.json").write_bytes(raw[: len(raw) // 2])
    before = tree(folder)
    refused(inspect(folder, cwd=tmp_path / "work"), "invalid", where="playback.json")
    assert tree(folder) == before


@pytest.mark.parametrize("cache", ["playback.pc2", "playback_final.pc2"])
def test_C02_a_declared_cache_that_is_missing_is_reported_missing(tmp_path, cache):
    folder = hand_package(tmp_path / "pkg")
    (folder / cache).unlink()
    before = tree(folder)
    refused(inspect(folder, cwd=tmp_path / "work"), "missing", where=cache)
    assert tree(folder) == before  # no cache is rebuilt in its place


@pytest.mark.parametrize("fps", [0, -24.0, "24", None], ids=["zero", "negative", "string", "null"])
def test_C02_a_wrong_fps_is_refused(tmp_path, fps):
    folder = hand_package(tmp_path / "pkg", fps=fps)
    refused(inspect(folder, cwd=tmp_path / "work"), "invalid", where="playback.json")


def test_C02_a_frame_count_that_disagrees_with_the_caches_is_refused(tmp_path):
    folder = hand_package(tmp_path / "pkg", frame_count=3)
    refused(inspect(folder, cwd=tmp_path / "work"), "invalid")


def test_C02_a_face_index_outside_the_vertices_is_refused(tmp_path):
    folder = hand_package(tmp_path / "pkg", faces=[[0, 1, 2], [0, 2, 4]])
    refused(inspect(folder, cwd=tmp_path / "work"), "invalid", where="playback.json")


@pytest.mark.parametrize("where", ["parent", "absolute"])
def test_C02_a_cache_path_outside_the_package_is_refused(tmp_path, where):
    outside = tmp_path / "outside.pc2"
    outside.write_bytes(pc2_bytes(_frames()[1]))  # a valid cache, so only the bounds check can refuse it
    target = "../outside.pc2" if where == "parent" else outside.as_posix()
    folder = hand_package(tmp_path / "pkg", versions={"physics": "playback.pc2", "final": target})
    before = tree(tmp_path)
    refused(inspect(folder, cwd=tmp_path / "work"), "invalid", where="playback.json")
    after = tree(tmp_path)
    after.pop("work", None)
    assert after == before


@pytest.mark.parametrize("field", ["fps", "vertex"])
def test_C02_a_number_too_large_for_a_float_is_invalid_not_a_crash(tmp_path, field):
    # review finding: 10**400 is valid JSON (an integer) but no binary64 holds it; float() raises OverflowError.
    # It must come back as the error object, not a traceback.
    huge = 10**400
    if field == "fps":
        folder = hand_package(tmp_path / "pkg", fps=huge)
    else:
        vertices = [list(r) for r in REST]
        vertices[1][0] = huge
        folder = hand_package(tmp_path / "pkg", vertices=vertices)
    assert str(huge) in (folder / "playback.json").read_text(encoding="utf-8")  # the literal really is in the file
    before = tree(folder)
    proc = inspect(folder, cwd=tmp_path / "work")
    assert "Traceback" not in proc.stderr, said(proc)
    refused(proc, "invalid", where="playback.json")
    assert tree(folder) == before


# Windows names that do not mean what they say: an 8.3 short-name form, which can alias another file, and reserved
# device names in the forms ntpath.isreserved knows (case, extension, trailing dot or space). They are checked here
# against the standard library so the list cannot hold a name that is not actually reserved or short.
SHORT_NAMES = ["PLAYBA~1.PC2", "sub/PLAYBA~2/playback_final.pc2"]
DEVICE_NAMES = ["COM1.pc2", "con.pc2", "NUL", "aux.PC2", "sub/lpt1.pc2", "CON .pc2"]


def test_C02_the_windows_name_lists_are_what_they_claim():
    import ntpath
    import re
    for name in DEVICE_NAMES:
        assert any(ntpath.isreserved(part) for part in name.split("/")), name
    for name in SHORT_NAMES:
        assert any(re.search(r"~\d", part) for part in name.split("/")), name


@pytest.mark.parametrize("name", SHORT_NAMES + DEVICE_NAMES)
def test_C02_a_cache_name_that_is_a_short_name_or_a_device_is_refused(tmp_path, name):
    # review finding: cache names follow the same path rules as scene references (SPEC 5.2 last paragraph, section 1).
    # The file is not created (a device name cannot be, and a short name might alias the real cache).
    folder = hand_package(tmp_path / "pkg", versions={"physics": "playback.pc2", "final": name})
    before = tree(tmp_path)
    refused(inspect(folder, cwd=tmp_path / "work"), "invalid", where="playback.json")
    after = tree(tmp_path)
    after.pop("work", None)
    assert after == before


def test_C02_timeline_fps_is_a_float_even_when_playback_json_holds_an_integer(tmp_path):
    # coordinator ruling: timeline.fps is always a float. C tells 30 from 30.0 (SPEC section 8: "canonical 1 differs
    # from 1.0"), so a reader that kept the integer would publish a different H for the same package.
    folder = hand_package(tmp_path / "pkg", fps=30)
    assert '"fps": 30,' in (folder / "playback.json").read_text(encoding="utf-8")  # an integer in the source
    before = tree(folder)
    proc = inspect(folder, cwd=tmp_path / "work")
    m = succeeded(proc)
    marked = json.loads(proc.stdout, parse_int=lambda s: ("int", s), parse_float=lambda s: ("float", s))
    kind, text = marked["timeline"]["fps"]
    assert kind == "float" and float(text) == 30.0, marked["timeline"]["fps"]  # the stdout bytes hold a float
    exp = expected(folder)
    exp["fps"] = 30.0
    check_bundle_manifest(m, exp, folder)

    as_float = json.loads(json.dumps(m))
    as_float["timeline"]["fps"] = 30.0
    as_int = json.loads(json.dumps(m))
    as_int["timeline"]["fps"] = 30
    h_float, h_int = sha(canonical(as_float)), sha(canonical(as_int))
    assert h_float != h_int
    assert succeeded(inspect(folder, "--expect-sha256", h_float, cwd=tmp_path / "work")) == m
    refused(inspect(folder, "--expect-sha256", h_int, cwd=tmp_path / "work"), "digest_mismatch")
    assert tree(folder) == before


@pytest.mark.parametrize("face", [[0, 1, 1, 2], [0, 1, 2, 1]], ids=["repeat_adjacent", "repeat_apart"])
def test_C02_a_rest_face_that_names_one_vertex_twice_is_invalid(tmp_path, face):
    # SPEC section 4: every face has at least three different vertices; a repeated corner is not a polygon
    folder = hand_package(tmp_path / "pkg", faces=[face, [0, 2, 3]])
    before = tree(folder)
    refused(inspect(folder, cwd=tmp_path / "work"), "invalid", where="playback.json")
    assert tree(folder) == before


@pytest.mark.parametrize("name", ["playback_final.pc2.", "playback_final.pc2 ", "sub./playback_final.pc2",
                                  "sub /playback_final.pc2"])
def test_C02_a_cache_name_with_a_segment_ending_in_a_dot_or_space_is_refused(tmp_path, name):
    # Windows strips a trailing dot or space from each segment, so these names open playback_final.pc2 or
    # sub/playback_final.pc2, which exist and are well-formed here: only a name rule can refuse them.
    # Stripped of the trailing dot or space, no segment is a device name. (ntpath.isreserved itself also calls a
    # segment ending in a dot or space reserved, so a device check built on it refuses these names as well.)
    import ntpath
    assert not any(ntpath.isreserved(part.rstrip(". ")) for part in name.split("/"))
    assert "~" not in name and ":" not in name and "\\" not in name and ".." not in name.split("/")
    folder = hand_package(tmp_path / "pkg", versions={"physics": "playback.pc2", "final": name})
    (folder / "sub").mkdir()
    shutil.copyfile(folder / "playback_final.pc2", folder / "sub" / "playback_final.pc2")
    before = tree(tmp_path)
    refused(inspect(folder, cwd=tmp_path / "work"), "invalid", where="playback.json")
    after = tree(tmp_path)
    after.pop("work", None)
    assert after == before


def test_C02_cache_and_versions_physics_must_name_the_same_file(tmp_path):
    # "cache" is always the physics version (playback.py docstring); here versions swaps the two layers.
    # Both files exist and are valid PC2s of the right shape, so nothing else refuses the package.
    folder = hand_package(tmp_path / "pkg", versions={"physics": "playback_final.pc2", "final": "playback.pc2"})
    pb = json.loads((folder / "playback.json").read_text(encoding="utf-8"))
    assert pb["cache"] == "playback.pc2" != pb["versions"]["physics"]
    for name in ("playback.pc2", "playback_final.pc2"):
        head = read_pc2(folder / name)
        assert (head["points"], head["samples"], head["start"], head["rate"]) == (4, 2, 0.0, 1.0)
    before = tree(folder)
    refused(inspect(folder, cwd=tmp_path / "work"), "invalid", where="playback.json")
    assert tree(folder) == before


def test_C02_an_unknown_playback_format_is_unsupported(tmp_path):
    folder = hand_package(tmp_path / "pkg", format="asrp-playback/9")
    refused(inspect(folder, cwd=tmp_path / "work"), "unsupported_format", where="playback.json")


def test_C02_a_bare_pc2_without_playback_json_is_refused(tmp_path):
    folder = tmp_path / "bare"
    folder.mkdir()
    (folder / "playback.pc2").write_bytes(pc2_bytes(_frames()[0]))
    before = tree(folder)
    # no rest surface can be confirmed (5.2 item 3); the spec does not name the code: missing or unsupported
    refused(inspect(folder, cwd=tmp_path / "work"), {"missing", "unsupported_format"})
    refused(inspect(folder / "playback.pc2", cwd=tmp_path / "work"), {"missing", "unsupported_format", "invalid"})
    assert tree(folder) == before


# --- what is not a stand-alone package ----------------------------------------------------------------------


def _reference_content():
    verts = [[0.0, 0.0, 0.0], [3.0, 0.0, 0.0], [3.0, 3.0, 0.0], [0.0, 3.0, 0.0]]
    frames = np.array([verts] * 3, dtype=float)
    frames[1:, 2, 2] = [0.5, 1.25]
    return verts, [[0, 1, 2], [0, 2, 3]], frames, frames + np.array([0.0, 0.0, 4.0])


def test_C02_an_external_reference_package_is_unsupported_not_a_bundle(tmp_path):
    # Coordinator ruling on open point 5. What marks such a package: `write_reference_bundle` always writes a
    # top-level "topology" key (topology_note is a required argument; its one caller, ziva_compare.write_ziva_package,
    # passes TOPOLOGY_NOTE), and neither `write_surface_bundle` nor `write_bundle` ever writes that key.
    # source["kind"] is the caller's free choice, so it is not relied on here: the source below has only "feb".
    folder = tmp_path / "ziva_like"
    folder.mkdir()
    verts, faces, frames, finals = _reference_content()
    playback.write_reference_bundle(folder, verts, faces, frames, 30.0, {"feb": "ziva_x"}, "fixed topology note",
                                    final_frames=finals)
    assert "topology" in json.loads((folder / "playback.json").read_text(encoding="utf-8"))
    before = tree(folder)
    err = refused(inspect(folder, cwd=tmp_path / "work"), "unsupported_format")
    assert "reference" in err["message"].lower(), err  # says it is an external reference package
    assert tree(folder) == before


def test_C02_the_same_content_from_the_surface_writer_is_still_a_bundle(tmp_path):
    # guard for the rule above: same vertices, faces, frames and layers, written by the run writer, no "topology"
    folder = tmp_path / "ours"
    folder.mkdir()
    feb = tmp_path / "ziva_x"
    feb.write_text("<febio_spec/>", encoding="utf-8")
    verts, faces, frames, finals = _reference_content()
    playback.write_surface_bundle(folder, verts, faces, frames, 30.0, feb, "ziva", "lips.obj", finals)
    assert "topology" not in json.loads((folder / "playback.json").read_text(encoding="utf-8"))
    m = succeeded(inspect(folder, cwd=tmp_path / "work"))
    check_bundle_manifest(m, expected(folder), folder)


def test_C02_an_explicit_results_json_that_does_not_exist_is_missing(tmp_path):
    folder = hand_package(tmp_path / "pkg")
    refused(inspect(folder / "results.json", cwd=tmp_path / "work"), "missing", where="results.json")
    assert not (folder / "results.json").exists()


@pytest.mark.parametrize("content", [b"{not json", b"{}", b'{"format":"asrp-results/1"}'],
                         ids=["broken", "empty_object", "format_only"])
def test_C02_a_damaged_results_json_beside_a_package_is_not_read_as_a_package(tmp_path, content):
    folder = hand_package(tmp_path / "pkg")
    (folder / "results.json").write_bytes(content)
    before = tree(folder)
    refused(inspect(folder, cwd=tmp_path / "work"), "invalid", where="results.json")  # strict read, no fall-back
    assert tree(folder) == before


def test_C02_a_results_manifest_with_an_overflowing_integer_is_refused(tmp_path, run_case):
    """Ruling 92: change only one integer in a published manifest with verified evidence."""
    folder = tmp_path / "run"
    shutil.copytree(run_case.run, folder)
    path = folder / "results.json"
    work = tmp_path / "work"
    manifest = succeeded(inspect(path, cwd=work))
    assert canonical(manifest) == canonical(run_case.published)
    manifest["timeline"]["absolute_frames"][1] = 10**400
    path.write_bytes(canonical(manifest))

    before = tree(tmp_path)
    refused(inspect(path, cwd=work), "invalid", where="results.json")
    assert tree(tmp_path) == before


def test_C02_a_results_json_of_an_unknown_format_is_unsupported(tmp_path):
    folder = hand_package(tmp_path / "pkg")
    (folder / "results.json").write_bytes(canonical({"format": "asrp-results/99"}))
    refused(inspect(folder, cwd=tmp_path / "work"), "unsupported_format", where="results.json")


def test_C02_a_results_required_marker_without_results_json_is_missing(tmp_path):
    folder = hand_package(tmp_path / "pkg")
    (folder / "results-required.json").write_bytes(canonical({"format": "asrp-results-required/1"}))
    before = tree(folder)
    refused(inspect(folder, cwd=tmp_path / "work"), "missing")  # 5.1: not yet published / missing, never a bundle
    assert tree(folder) == before


@pytest.mark.parametrize("content", [b"{oops", b'{"format":"asrp-results-required/7"}'], ids=["broken", "wrong_format"])
def test_C02_a_damaged_results_required_marker_is_invalid(tmp_path, content):
    folder = hand_package(tmp_path / "pkg")
    (folder / "results-required.json").write_bytes(content)
    refused(inspect(folder, cwd=tmp_path / "work"), "invalid", where="results-required.json")


@pytest.mark.parametrize("record", ["provenance.json", "run_report.json"])
def test_C02_a_partial_run_record_beside_a_package_is_not_a_package(tmp_path, record):
    # 5.2: run records are looked at before a stand-alone /1 package; a partial one is reported, not downgraded.
    # Which code belongs to the legacy-run reader (another ticket); this ticket owns only "not a package".
    folder = hand_package(tmp_path / "pkg")
    (folder / record).write_bytes(canonical({"status": "complete"}))
    before = tree(folder)
    refused(inspect(folder, cwd=tmp_path / "work"), ERROR_CODES - {"usage"})
    assert tree(folder) == before


def test_C02_a_run_report_without_provenance_is_reported_at_a_file_that_exists(tmp_path):
    # review finding: the error must point at something present in the folder, not at the absent provenance.json
    folder = hand_package(tmp_path / "pkg")
    (folder / "run_report.json").write_bytes(canonical({"status": "complete"}))
    err = refused(inspect(folder, cwd=tmp_path / "work"), ERROR_CODES - {"usage"})
    at = err["at"]
    assert isinstance(at, str) and at, err
    named = Path(at) if Path(at).is_absolute() else folder / at
    assert named.is_file(), f"`at` names {at!r}, which is not a file in the folder: {err}"
    assert named.resolve().parent == folder.resolve()


def test_C02_inspect_without_a_target_is_a_usage_error(tmp_path):
    proc = subprocess.run([sys.executable, "-m", "asrp_core.cli", "results", "inspect"], cwd=tmp_path,
                          capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=300)
    refused(proc, "usage", exit_code=2)
