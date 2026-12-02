"""C02 / T-44 ticket 009: the Blender add-on opens a scene from the core's scene view and highlights one attachment by
its id (spec section 4, the part of section 6 on what is written onto a Blender mesh datablock, section 7's first
paragraph and its panel rules).

The add-on is driven in a headless Blender (tests/blender_c02_open_view.py), the way tests/test_t42_panel.py does it;
without Blender on this machine the tests skip with NOT VERIFIED. Everything is read back from Blender's own data
(the mesh datablocks, the objects, the depsgraph's evaluated geometry), never from what the add-on reports.

ASSUMPTIONS (the spec does not name the host's entry points; each is one line in the Blender script, so a different
name is a one-line change request):
- Open of revision R of store S with the expected store id U is the operator
  `bpy.ops.asrp.open_scene(store=S, revision=R, store_id=U)`; Open that first imports a v1 scene folder is
  `bpy.ops.asrp.open_scene(source=<folder>, store=S)`. A second Open in the same Blender Scene replaces the objects
  of the first (as Open asset does today); a refused Open changes nothing.
- Highlighting is the panel's existing operator `bpy.ops.asrp.highlight(kind="attachment", target=<attachment id>)`;
  the target is now the attachment's full id (spec section 1: references resolve by the whole id string). Following a
  deformed frame is `asrp_blender.asset.follow_lips(scene)` (named in spec section 7).
- A highlight shows its rows as the points of an evaluated point cloud (what the add-on draws today); the test maps
  every point back to a row of the source surface by its world position, so it does not depend on how the overlay
  is built.
- `asrp_order_scope` is absent on a freshly opened scene mesh (ruling 46: it appears only with an attached result).

Rulings 44, 45, 46 and 48 (`.local/scratch/t44/rulings.md`) are tested at the end of this file: a "Press <label>" in
a refusal names a button a panel draws; Open asset's own store `runs/_store` that cannot be used is refused in
English, naming the folder, with the scene unchanged, and `_store` is never loaded as a run (these drive Open asset,
which needs the lab export: without data/lab_export they skip with NOT VERIFIED); follow re-checks the instance it
follows each time.

Set-up: the stores are written here, byte for byte as spec section 1 defines them (store.json, blobs/H,
scenes/R/scene.json; a rename-only revision reuses the scene blob and changes only the entity rows, spec section 3),
so these tests depend on no other ticket's command except `asrp scene inspect` (ticket 003), which the add-on itself
must call. The one test of Open-with-import needs `asrp scene import-v1` (ticket 001) from the add-on.

Where expected values come from: the fixture files read here with json, hashlib and struct (rows, polygons,
participants, the reference fingerprint of spec section 4, the float32 of each coordinate), the constants pinned in
spec section 8 for tests/fixtures/s1 (recomputed in a guard), and the synthetic scenes built here. Never from the
add-on or the core.
"""

import hashlib
import json
import math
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

from asrp_core import doctor, tetmesh

REPO = Path(__file__).resolve().parents[1]
S1 = REPO / "tests" / "fixtures" / "s1"
SCRIPT = REPO / "tests" / "blender_c02_open_view.py"

# spec section 8, pinned for tests/fixtures/s1
S1_R = "dc84936c4a28aeb2c76ffa4cbe7c0f23178764043ecc2915a94000ba60b35c8b"
S1_MANIFEST_BYTES = 1604
S1_TISSUE = (58, 112, "b2a2dfd932a121cd1f3c0a3a4c65e2ae16dfe9f97e63db58b0f8b5b2ab96e680")
S1_TETS = 144  # len(tests/fixtures/s1/tissue_tet.json "tets"), recomputed in a guard

REF, TET, SKIN = ("reference_mesh", "obj"), ("preferred_tet_mesh", "asrp-tetmesh/1"), ("landmark_binding", "asrp-skin/1")
S1_INVENTORY = {"jaw.obj": REF, "skull.obj": REF, "tissue.obj": REF, "tissue_tet.json": TET}
GROUPS = (("tissue", "soft_tissues"), ("bone", "bones"), ("anchor", "anchors"), ("driver", "drivers"),
          ("attachment", "attachments"))
SCALE = struct.unpack("<f", struct.pack("<f", 0.001))[0]  # the objects' scale 0.001, as Blender stores it (float32)
NEAR_M = 1e-8  # two world positions (metres, mathutils works in float32) are one point; rows here are >= 0.25 mm apart
CJK = re.compile("[　-ヿ㐀-䶿一-鿿가-힯＀-￯]")


# --- independent readers (standard library) -----------------------------------------------------------------------


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def canonical(value) -> bytes:
    """Spec section 1, encoding C."""
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode("utf-8")


def read_obj(path: Path):
    """Rows and 0-based polygons in file order, as asset/coords.py:read_obj reads an OBJ (v and f lines only)."""
    points, faces = [], []
    for line in path.read_text(encoding="utf-8").splitlines():
        words = line.split()
        if words[:1] == ["v"]:
            points.append([float(x) for x in words[1:4]])
        elif words[:1] == ["f"]:
            faces.append([int(x.split("/")[0]) - 1 for x in words[1:]])
    return points, faces


def fingerprint(points, faces) -> str:
    """Spec section 4: ASRP-REST-1 NUL, u64 V, xyz little-endian f64 per row (-0.0 as 0.0), u64 face count, per face
    u64 corner count and u64 rows."""
    def u(n):
        return struct.pack("<Q", n)

    raw = b"ASRP-REST-1\0" + u(len(points))
    raw += b"".join(struct.pack("<3d", *(x if x else 0.0 for x in p)) for p in points)
    raw += u(len(faces)) + b"".join(u(len(f)) + b"".join(map(u, f)) for f in faces)
    return sha(raw)


def f32_hex(points) -> str:
    """The float32 bytes Blender must hold for these rows: struct.pack('<f') of each binary64 (spec section 6 step 3)."""
    flat = [x for p in points for x in p]
    return struct.pack(f"<{len(flat)}f", *flat).hex()


def entities(v1: dict, names: dict | None = None) -> list:
    """The entity rows of spec section 1; `names` overrides display names (a rename-only edit, spec section 3)."""
    out = []
    for kind, group in GROUPS:
        for row in v1.get(group) or []:
            oid = f"{kind}.{row['name']}"
            out.append({"id": oid, "kind": kind, "legacy_key": row["name"], "display_name": (names or {}).get(oid, row["name"]),
                        "surface_id": f"surface.{oid}.rest" if kind in ("tissue", "bone") else None})
    return out


def manifest(folder: Path, inventory: dict, names: dict | None = None) -> bytes:
    def blob(data, purpose, fmt):
        return {"purpose": purpose, "format": fmt, "bytes": len(data), "sha256": sha(data)}

    scene = (folder / "scene.json").read_bytes()
    files = [{"path": n, "blob": blob((folder / n).read_bytes(), *inventory[n])} for n in sorted(inventory)]
    return canonical({"format": "asrp-v1-revision/1", "scene": blob(scene, "scene_declaration", "asrp-scene/1"),
                      "files": files, "entities": entities(json.loads(scene), names)})


def publish(store: Path, folder: Path, inventory: dict, names: dict | None = None) -> tuple[str, str]:
    """Write one revision of `folder` into `store` exactly as spec section 1 lays a store out; (U, R)."""
    store.mkdir(parents=True, exist_ok=True)
    meta = store / "store.json"
    if not meta.exists():
        meta.write_bytes(canonical({"format": "asrp-store/1", "store_id": str(uuid.uuid4())}))
    store_id = json.loads(meta.read_bytes())["store_id"]
    (store / "blobs").mkdir(exist_ok=True)
    for name in [*inventory, "scene.json"]:
        data = (folder / name).read_bytes()
        (store / "blobs" / sha(data)).write_bytes(data)
    data = manifest(folder, inventory, names)
    revision = sha(data)
    (store / "scenes" / revision).mkdir(parents=True, exist_ok=True)
    (store / "scenes" / revision / "scene.json").write_bytes(data)
    return store_id, revision


def expected(folder: Path) -> dict:
    """What a view of this v1 folder must give the host, read here: per object id its surface id, rows, polygons and
    fingerprint; per attachment id its source object, surface and participant rows (w > 0, declared order)."""
    v1 = json.loads((folder / "scene.json").read_text(encoding="utf-8"))
    surfaces, objects = {}, []
    for kind, group in GROUPS[:3]:
        for row in v1.get(group) or []:
            oid = f"{kind}.{row['name']}"
            objects.append(oid)
            if kind != "anchor":
                points, faces = read_obj(folder / row["mesh"]["path"])
                surfaces[oid] = {"surface_id": f"surface.{oid}.rest", "points": points, "faces": faces,
                                 "fingerprint": fingerprint(points, faces)}
    attachments = {}
    for a in v1.get("attachments") or []:
        attachments[f"attachment.{a['name']}"] = {"source": f"tissue.{a['from']}",
                                                  "rows": [int(r) for r, w in a["weights"] if w > 0]}
    anchors = [f"anchor.{a['name']}" for a in v1.get("anchors") or []]
    return {"v1": v1, "surfaces": surfaces, "objects": objects, "attachments": attachments, "anchors": anchors}


# --- synthetic scenes ---------------------------------------------------------------------------------------------

# A bone with a triangle, a quad and a pentagon (first corners and winding such that any re-ordering, rotation or
# triangulation shows) and one -0.0 coordinate; placed away from every other mesh so a world position names one row.
PLATE_OBJ = """# plate: mixed n-gons, one negative zero
v 50.0 0.0 0.0
v 52.0 0.0 0.0
v 52.0 2.0 -0.0
v 50.0 2.0 0.0
v 51.0 3.0 0.5
v 53.0 1.0 0.25
f 3 1 2
f 1/1 4/1 5/1 3/1
f 2/1/1 6/1/1 3/1/1 5/1/1 4/1/1
"""
SKULL_OBJ = "v 60.0 0.0 0.0\nv 61.0 0.0 0.0\nv 60.0 1.0 0.0\nf 1 2 3\n"
TISSUE2_OFFSET = (30.0, 0.0, 0.0)
TWINS_INVENTORY = {"tissue.obj": REF, "tissue_tet.json": TET, "tissue2.obj": REF, "tissue2_tet.json": TET,
                   "skull.obj": REF, "plate.obj": REF}
# Attachments of the twins scene (rows of an 8-row tissue). Same end points twice (t2_plate_a, t2_plate_b share
# tissue2 -> plate and row 3); the same row numbers on the other tissue (t1_plate); zero weights that are not
# participants; an anchor target with no mesh.
TWINS_ATTACHMENTS = [
    ("t1_skull", "tissue", "skull", "hard", None, [[0, 1.0], [1, 1.0], [2, 0.0]]),
    ("t1_plate", "tissue", "plate", "spring", 3.0, [[5, 1.0], [3, 1.0], [6, 1.0]]),
    ("t2_plate_a", "tissue2", "plate", "spring", 2.5, [[5, 0.5], [3, 0.25], [4, 0.0]]),
    ("t2_plate_b", "tissue2", "plate", "spring", 4.0, [[3, 1.0], [6, 0.75], [1, 0.0]]),
    ("t2_anchor", "tissue2", "chin_anchor", "spring", 1.5, [[7, 1.0], [0, 0.0]]),
]
RENAMES = {"tissue.tissue": "嘴唇", "tissue.tissue2": "嘴唇", "bone.plate": "下颌 板"}  # two equal labels, Chinese


def tissue_files(folder: Path, stem: str, size, offset) -> tuple[str, str]:
    """A one-hex box tissue (8 surface rows) at `offset`: <stem>.obj and <stem>_tet.json; (obj sha, tet content sha)."""
    nodes, tets = cs.box(size, (1, 1, 1))
    nodes = nodes + np.asarray(offset, dtype=float)
    faces = tetmesh.boundary_faces(tets)
    used = sorted({int(n) for n in faces.ravel()})
    index = {n: i for i, n in enumerate(used)}
    cs._obj(folder / f"{stem}.obj", nodes[used], [[index[int(n)] for n in f] for f in faces])
    obj_sha = tetmesh.file_sha256(folder / f"{stem}.obj")
    content = tetmesh.save(folder / f"{stem}_tet.json", tetmesh.TetMesh(nodes, tets), {
        "units": "mm", "up_axis": "Z", "axes_from_maya": "none: a test box", "mm_per_scene_unit": 1.0,
        "source": {"path": f"{stem}.obj", "sha256": obj_sha}, "params": {"tool": "tests/test_c02_open_view.py"}})
    return obj_sha, content


def twins_scene(folder: Path) -> Path:
    """Two tissues with the same number of rows (8) but other positions, a fixed bone, an n-gon bone with -0.0, an
    anchor without a mesh, and TWINS_ATTACHMENTS."""
    cs.write(folder, cells=(1, 1, 1), write_k=False)
    obj2, content2 = tissue_files(folder, "tissue2", (12.0, 11.0, 9.0), TISSUE2_OFFSET)
    (folder / "plate.obj").write_text(PLATE_OBJ, encoding="ascii", newline="\n")
    (folder / "skull.obj").write_text(SKULL_OBJ, encoding="ascii", newline="\n")
    v1 = json.loads((folder / "scene.json").read_text(encoding="utf-8"))
    for bone in v1["bones"]:
        digest = sha((folder / bone["mesh"]["path"]).read_bytes())
        bone["mesh"]["sha256"] = digest
        bone["source_obj"] = {"file": bone["mesh"]["path"], "sha256": digest}
    twin = json.loads(json.dumps(v1["soft_tissues"][0]))
    twin["name"] = "tissue2"
    twin["mesh"] = {"path": "tissue2.obj", "sha256": obj2}
    twin["source_obj"] = {"file": "tissue2.obj", "sha256": obj2}
    twin["tet_mesh"] = {"path": "tissue2_tet.json", "content_sha256": content2}
    v1["soft_tissues"].append(twin)
    v1["anchors"] = [{"name": "chin_anchor", "driver": cs.DRIVER, "note": "no mesh"}]
    v1["attachments"] = [{"name": n, "from": f, "to": t, "kind": k,
                          "stiffness": {"value": s, "source": "ours", "note": "test"}, "weights": w}
                         for n, f, t, k, s, w in TWINS_ATTACHMENTS]
    (folder / "scene.json").write_text(json.dumps(v1, indent=2, ensure_ascii=False) + "\n", encoding="utf-8",
                                       newline="\n")
    return folder


LANDMARKS = {"names": ["lm_a", "lm_b", "lm_c"], "rest_positions_mm": [[1.0, 2.0, 3.0], [4.0, 5.5, 6.0], [7.0, 8.0, 9.25]]}


def landmark_scene(folder: Path) -> Path:
    """One tissue, its landmark binding (asrp-skin/1) and three landmarks."""
    cs.write(folder, cells=(1, 1, 1), write_k=False)
    rows = len(read_obj(folder / "tissue.obj")[0])
    eye = [1.0, 0.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0, 1.0]
    skin = {"format": "asrp-skin/1", "units": "mm", "axes": "test", "convention": "column vectors, row by row",
            "mesh": "tissue", "names": LANDMARKS["names"], "rest_world": [eye] * 3, "bind_pre": [eye] * 3,
            "geom": eye, "weights": [[[0, 0.5], [1, 0.25], [2, 0.25]] for _ in range(rows)]}
    (folder / "skin_mm.json").write_text(json.dumps(skin), encoding="utf-8", newline="\n")
    v1 = json.loads((folder / "scene.json").read_text(encoding="utf-8"))
    v1["landmarks"] = {**LANDMARKS, "weights": {"path": "skin_mm.json", "sha256": sha((folder / "skin_mm.json").read_bytes())},
                       "note": "three test landmarks"}
    (folder / "scene.json").write_text(json.dumps(v1, indent=2, ensure_ascii=False) + "\n", encoding="utf-8",
                                       newline="\n")
    return folder


LANDMARK_INVENTORY = {"tissue.obj": REF, "tissue_tet.json": TET, "skull.obj": REF, "plate.obj": REF,
                      "skin_mm.json": SKIN}


def pc2(path: Path, frames: list) -> Path:
    """A point cache as playback.write_pc2 writes it (spec section 6): <12siiffi header, then f32 per frame/row/xyz."""
    data = struct.pack("<12siiffi", b"POINTCACHE2\0", 1, len(frames[0]), 0.0, 1.0, len(frames))
    data += b"".join(struct.pack("<3f", *p) for frame in frames for p in frame)
    path.write_bytes(data)
    return path


def lifted(points, frames: int, how) -> list:
    return [[how(f, r, p) for r, p in enumerate(points)] for f in range(frames)]


def real_motion(f, r, p):  # tissue2's cache: row r rises (r + 1) * 0.5 mm per frame
    return [p[0], p[1], p[2] + f * (r + 1) * 0.5]


def decoy_motion(f, r, p):  # the other 8-row tissue's cache: everything slides 2 mm per frame in x
    return [p[0] + 2.0 * f, p[1], p[2]]


# --- running the add-on -------------------------------------------------------------------------------------------


def blender_exe() -> Path:
    found = doctor.locate("ASRP_BLENDER", ["blender"], doctor.BLENDER_CANDIDATES)
    if found.path is None:
        pytest.skip(f"NOT VERIFIED: no Blender on this machine ({found.how})")
    return found.path


def run_blender(tmp: Path, steps: list[dict]) -> list[dict]:
    spec = tmp / "steps.json"
    result = tmp / "result.json"
    spec.write_text(json.dumps({"result": str(result), "steps": steps}, ensure_ascii=False), encoding="utf-8")
    env = {k: v for k, v in os.environ.items() if not k.startswith("ASRP_")}
    # every export (an attached result's playback) goes under this test's temporary folder, never into <repo>/runs
    env.update({"ASRP_PROJECT": str(REPO), "ASRP_RUNS_DIR": str(tmp / "asrp_runs"), "PYTHONIOENCODING": "utf-8"})
    done = subprocess.run([str(blender_exe()), "--background", "--factory-startup", "--python-exit-code", "1",
                           "--python", str(SCRIPT), "--", str(spec)], capture_output=True, text=True,
                          encoding="utf-8", errors="replace", timeout=900, cwd=tmp, env=env)
    assert done.returncode == 0 and result.is_file(), done.stdout[-4000:] + done.stderr[-4000:]
    out = json.loads(result.read_text(encoding="utf-8"))["steps"]
    assert len(out) == len(steps)
    return out


def ok(step: dict) -> dict:
    assert "exception" not in step, step["exception"]
    return step


def opened(step: dict) -> dict:
    assert "exception" not in step, step["exception"]
    assert step["finished"], f"Open was refused or failed: {step['error']}"
    return step


def refused(step: dict) -> dict:
    assert "exception" not in step, step["exception"]
    assert not step["finished"] and step["error"], f"expected a refusal, got {step}"
    assert "could not be found" not in step["error"], f"the operator does not exist: {step['error']}"
    return step


def instances(dump: dict, object_id: str) -> list:
    """Objects of the dumped scene whose mesh is marked object_id, highlights (point clouds) left out."""
    return [o for o in dump["objects"] if o["type"] == "MESH" and o.get("marks", {}).get("asrp_object_id") == object_id
            and o["points"] is None]


def one(dump: dict, object_id: str) -> dict:
    found = instances(dump, object_id)
    assert len(found) == 1, f"{len(found)} objects of scene {dump['scene']} are marked {object_id}: {[o['name'] for o in found]}"
    return found[0]


def by_name(dump: dict, name: str) -> dict:
    [obj] = [o for o in dump["objects"] if o["name"] == name]
    return obj


def check_opened(dump: dict, exp: dict, store_id: str, revision: str, names: dict | None = None) -> None:
    """Every surface of the view is one Blender mesh of this scene, read back from obj.data: the marks of spec
    section 6, a POINT/INT asrp_source_row equal to the row index, each coordinate the float32 of the source row bit
    for bit (negative zero included), the polygons in source order with their first corner and winding, scale 0.001
    and no other transform; an anchor has no mesh."""
    for oid, s in exp["surfaces"].items():
        o = one(dump, oid)
        want = {"asrp_store_id": store_id, "asrp_revision": revision, "asrp_object_id": oid,
                "asrp_surface_id": s["surface_id"], "asrp_reference_sha256": s["fingerprint"]}
        assert {k: o["marks"].get(k) for k in want} == want, (oid, o["marks"])
        assert {"name": "asrp_source_row", "domain": "POINT", "data_type": "INT"} in o["attributes"], (oid, o["attributes"])
        assert o["vertex_count"] == len(s["points"]), oid
        assert o["rows"] == list(range(len(s["points"]))), (oid, o["rows"])
        assert o["co_f32_hex"] == f32_hex(s["points"]), f"{oid}: the coordinates are not the float32 of the source rows"
        assert o["polygons"] == s["faces"], f"{oid}: polygons differ from the source (order, first corner, winding)"
        assert o["scale"] == [SCALE] * 3, (oid, o["scale"])
        diagonal = [SCALE, 0, 0, 0, 0, SCALE, 0, 0, 0, 0, SCALE, 0, 0, 0, 0, 1]
        assert all(abs(a - b) < 1e-15 for a, b in zip(o["matrix_world"], diagonal)), (oid, o["matrix_world"])
        assert o["mode"] == "OBJECT", oid
        label = (names or {}).get(oid, oid.split(".", 1)[1])
        assert label in o["name"], f"{oid}: the object is called {o['name']!r}, its display name is {label!r}"
    for aid in exp["anchors"]:
        assert not [o for o in dump["objects"] if o.get("marks", {}).get("asrp_object_id") == aid], f"{aid} got a mesh"


def same_objects(before: dict, after: dict) -> None:
    """Nothing of the scene changed: names, meshes, marks, rows, coordinates, polygons, transforms."""
    keys = ("name", "type", "mesh_name", "marks", "rows", "co_f32_hex", "polygons", "matrix_world", "modifiers")
    view = [{k: o.get(k) for k in keys} for o in before["objects"]]
    assert [{k: o.get(k) for k in keys} for o in after["objects"]] == view


def highlighted_rows(dump: dict, source_id: str) -> list[int]:
    """Every point of every point cloud in the scene, mapped by world position to the one row of the source
    instance it sits on (evaluated, so at the current frame); a point on no row of the source fails."""
    source = one(dump, source_id)["world"]
    rows = []
    for obj in dump["objects"]:
        for p in obj["points"] or []:
            hits = [r for r, q in enumerate(source) if math.dist(p, q) < NEAR_M]
            assert len(hits) == 1, f"a highlight point at {p} (object {obj['name']}) is on {len(hits)} rows of {source_id}"
            rows.extend(hits)
    return sorted(rows)


def points_of(dump: dict) -> list:
    return sorted(p for o in dump["objects"] for p in (o["points"] or []))


# --- guards: the helpers and the inputs ---------------------------------------------------------------------------


def test_the_helpers_reproduce_the_pinned_s1_constants():
    data = manifest(S1, S1_INVENTORY)
    assert (len(data), sha(data)) == (S1_MANIFEST_BYTES, S1_R)
    points, faces = read_obj(S1 / "tissue.obj")
    assert (len(points), len(faces), fingerprint(points, faces)) == S1_TISSUE
    assert len(json.loads((S1 / "tissue_tet.json").read_text(encoding="utf-8"))["tets"]) == S1_TETS
    # the fingerprint sees order and first corner, and maps -0.0 to 0.0; f32_hex keeps the sign of zero
    assert fingerprint(points, faces) != fingerprint(points, [f[1:] + f[:1] for f in faces])
    assert fingerprint([[-0.0, 1.0, 2.0]], [[0, 0, 0]]) == fingerprint([[0.0, 1.0, 2.0]], [[0, 0, 0]])
    assert f32_hex([[-0.0, 0.0, 0.1]]) == "00000080" + "00000000" + "cdcccc3d"


def test_the_store_writer_lays_out_spec_section_1(tmp_path):
    store_id, revision = publish(tmp_path / "s", S1, S1_INVENTORY)
    assert revision == S1_R and uuid.UUID(store_id).version == 4
    meta = (tmp_path / "s" / "store.json").read_bytes()
    assert meta == canonical({"format": "asrp-store/1", "store_id": store_id})
    for blob in (tmp_path / "s" / "blobs").iterdir():
        assert sha(blob.read_bytes()) == blob.name
    assert sorted(p.name for p in (tmp_path / "s" / "blobs").iterdir()) == sorted(
        {sha((S1 / n).read_bytes()) for n in [*S1_INVENTORY, "scene.json"]})
    # a rename-only revision: same scene blob, other entity rows, other R, same U
    store2, renamed = publish(tmp_path / "s", S1, S1_INVENTORY, {"bone.jaw": "下颌"})
    assert store2 == store_id and renamed != revision
    rows = json.loads((tmp_path / "s" / "scenes" / renamed / "scene.json").read_bytes())["entities"]
    assert next(r for r in rows if r["id"] == "bone.jaw")["display_name"] == "下颌"


@pytest.mark.parametrize("build", [twins_scene, landmark_scene])
def test_the_synthetic_scenes_are_valid_v1(tmp_path, build):
    """Guard: `asrp check` (the existing v1 check) accepts them, so a refusal later is not a broken input."""
    folder = build(tmp_path / "s")
    proc = subprocess.run([sys.executable, "-m", "asrp_core.cli", "check", str(folder / "scene.json")], cwd=tmp_path,
                          capture_output=True, text=True, encoding="utf-8", timeout=300)
    assert proc.returncode == 0, proc.stdout + proc.stderr


def test_the_twins_scene_is_what_the_highlight_tests_need(tmp_path):
    """Guard: two tissues with the same row count, every rest position of every surface distinct (so a world position
    names one row of one object), participants as written, and the cache helper writes what it says."""
    exp = expected(twins_scene(tmp_path / "t"))
    s = exp["surfaces"]
    assert len(s["tissue.tissue"]["points"]) == len(s["tissue.tissue2"]["points"]) == 8
    everything = [tuple(p) for x in s.values() for p in x["points"]]
    assert len(set(everything)) == len(everything) == 8 + 8 + 3 + 6
    assert exp["attachments"]["attachment.t2_plate_a"] == {"source": "tissue.tissue2", "rows": [5, 3]}
    assert exp["attachments"]["attachment.t2_plate_b"] == {"source": "tissue.tissue2", "rows": [3, 6]}
    assert exp["attachments"]["attachment.t1_plate"]["rows"] == [5, 3, 6]
    assert exp["anchors"] == ["anchor.chin_anchor"]
    frames = lifted(s["tissue.tissue2"]["points"], 3, real_motion)
    data = pc2(tmp_path / "c.pc2", frames).read_bytes()
    assert len(data) == 32 + 12 * 3 * 8
    assert struct.unpack_from("<3f", data, 32 + 12 * (2 * 8 + 5)) == tuple(frames[2][5])
    assert frames[2][5] != s["tissue.tissue2"]["points"][5]


def test_the_add_on_is_english_only():
    """Guard (tools/check_panel.py case 9): no CJK character in the add-on's own files; user labels are data."""
    files = sorted((REPO / "blender_addon").rglob("*.py")) + sorted((REPO / "blender_addon").rglob("*.toml"))
    assert len(files) >= 2
    found = [f"{f.name}:{n}" for f in files for n, line in enumerate(f.read_text(encoding="utf-8").splitlines(), 1)
             if CJK.search(line)]
    assert not found, found
    assert CJK.search("嘴唇") and not CJK.search("Open scene")


# --- check 1: Open builds the view's meshes, marked, from the store alone -----------------------------------------


@pytest.fixture(scope="module")
def s1_run(tmp_path_factory) -> dict:
    """S1 copied to a folder with a Chinese name, published, the copy deleted; then in Blender: a bystander, Open,
    Open again (re-open from R), a wrong U, an unknown R, a store whose tissue blob lost one byte."""
    tmp = tmp_path_factory.mktemp("c02_open_s1")
    source = tmp / "源 场景"
    shutil.copytree(S1, source)
    store = tmp / "库 store"
    store_id, revision = publish(store, source, S1_INVENTORY)
    bad = tmp / "bad store"
    shutil.copytree(store, bad)
    blob = bad / "blobs" / sha((S1 / "tissue.obj").read_bytes())
    blob.write_bytes(blob.read_bytes()[:-1])
    shutil.rmtree(source)
    other = str(uuid.uuid4())
    steps = [
        {"do": "bystander", "name": "Bystander"},
        {"do": "dump"},
        {"do": "open", "store": str(store), "revision": revision, "store_id": store_id},
        {"do": "dump"},
        {"do": "panel"},
        {"do": "open", "store": str(store), "revision": revision, "store_id": store_id},
        {"do": "dump"},
        {"do": "open", "store": str(store), "revision": revision, "store_id": other},
        {"do": "dump"},
        {"do": "open", "store": str(store), "revision": "0" * 64, "store_id": store_id},
        {"do": "dump"},
        {"do": "open", "store": str(bad), "revision": revision, "store_id": store_id},
        {"do": "dump"},
    ]
    out = run_blender(tmp, steps)
    keys = ["bystander", "before", "open", "after", "panel", "reopen", "after_reopen", "wrong_u", "after_wrong_u",
            "unknown_r", "after_unknown_r", "bad_blob", "after_bad_blob"]
    return {"store": store, "store_id": store_id, "revision": revision, "other": other, **dict(zip(keys, out, strict=True))}


def test_open_builds_s1_from_the_view_with_its_marks(s1_run):
    """Check 1: every surface of S1 is one mesh read back row by row and face by face: marks U/R/O/F/H, POINT/INT
    asrp_source_row, float32 coordinates, polygons, scale 0.001; the pinned 58 rows / 112 faces / fingerprint."""
    opened(s1_run["open"])
    dump = ok(s1_run["after"])["dump"]
    exp = expected(S1)
    check_opened(dump, exp, s1_run["store_id"], S1_R)
    tissue = one(dump, "tissue.tissue")
    assert (tissue["vertex_count"], len(tissue["polygons"]), tissue["marks"]["asrp_reference_sha256"]) == S1_TISSUE


def test_open_reads_no_scene_json_and_asks_the_core_for_the_view(s1_run):
    """Check 1 and spec section 2/7: the source folder is gone before Blender starts; while Open runs the add-on
    opens no scene.json and no file of the store's versions or blobs, and asks `asrp scene inspect R --store S
    --expect-store-id U`."""
    step = opened(s1_run["open"])
    store = str(s1_run["store"])
    bad = [p for p in step["reads"] if Path(p).name.lower() == "scene.json"
           or os.path.normcase(p).startswith(os.path.normcase(os.path.join(store, "scenes")))
           or os.path.normcase(p).startswith(os.path.normcase(os.path.join(store, "blobs")))]
    assert not bad, f"the add-on read these files itself: {bad}"
    asks = [a for a in step["spawned"] if "inspect" in a and "scene" in a]
    assert asks, f"Open started no `asrp scene inspect`: {step['spawned']}"
    a = asks[0]
    assert s1_run["revision"] in a and a[a.index("--store") + 1] == store, a
    assert a[a.index("--expect-store-id") + 1] == s1_run["store_id"], a


def test_reopening_from_the_revision_replaces_the_objects_and_keeps_the_bystander(s1_run):
    """Check 1: Open of the same R again (source folder long gone) gives the same marked meshes, one per object, and
    leaves the unrelated object as it was."""
    opened(s1_run["reopen"])
    dump = ok(s1_run["after_reopen"])["dump"]
    check_opened(dump, expected(S1), s1_run["store_id"], S1_R)
    before = by_name(ok(s1_run["before"])["dump"], "Bystander")
    after = by_name(dump, "Bystander")
    keys = ("mesh_name", "co_f32_hex", "polygons", "matrix_world", "marks")
    assert {k: after[k] for k in keys} == {k: before[k] for k in keys}


@pytest.mark.parametrize("case", ["wrong_u", "unknown_r", "bad_blob"])
def test_a_refused_open_changes_nothing(s1_run, case):
    """Check 3: a wrong U, an R the store does not have, or a damaged blob (the core's inspect refuses) is refused;
    the scene opened before, its marks and the bystander stay exactly as they were."""
    refused(s1_run[case])
    before = ok(s1_run["after_reopen" if case == "wrong_u" else {"unknown_r": "after_wrong_u",
                                                                  "bad_blob": "after_unknown_r"}[case]])["dump"]
    same_objects(before, ok(s1_run[f"after_{case}"])["dump"])
    check_opened(ok(s1_run[f"after_{case}"])["dump"], expected(S1), s1_run["store_id"], S1_R)


def test_the_setup_panel_comes_from_the_view_and_fits(s1_run):
    """Check 1 (setup rows) and the limits of tools/check_panel.py: the Physics setup shows the tet count of the
    tissue (144, from the tet file), one highlight button per attachment by its id; every drawn line fits 34
    characters, every fixed text is English, the default layout up to Results is at most 650 px."""
    opened(s1_run["open"])
    p = ok(s1_run["panel"])
    assert not p["errors"], p["errors"]
    setup = " ".join(t["text"] for t in p["texts"] if t["panel"] == "ASRP_PT_setup")
    assert re.search(rf"(?<!\d){S1_TETS}(?!\d)", setup), f"the tet count {S1_TETS} is not in the Physics setup: {setup}"
    targets = [o["props"].get("target") for o in p["ops"]
               if o["idname"] == "asrp.highlight" and o["props"].get("kind") == "attachment"]
    assert targets == list(expected(S1)["attachments"]), targets
    check_panel_limits(p, labels=[])


def check_panel_limits(p: dict, labels: list[str]) -> None:
    long = [t["text"] for t in p["texts"] if len(t["text"].rstrip()) > 34]
    assert not long, f"lines longer than 34 characters: {long}"
    for t in p["texts"]:
        text = t["text"]
        for label in labels:
            text = text.replace(label, "")
        assert not CJK.search(text), f"a fixed text that is not English: {t}"
    assert {"ASRP_PT_main", "ASRP_PT_setup", "ASRP_PT_results"} <= set(p["panels"]), p["panels"]
    assert p["height_px"] <= 650, f"the default layout is {p['height_px']} px to the Results buttons"


# --- check 2: highlight by attachment id, on the right object, through renames and caches -------------------------


@pytest.fixture(scope="module")
def twins(tmp_path_factory) -> dict:
    tmp = tmp_path_factory.mktemp("c02_twins")
    folder = twins_scene(tmp / "twins")
    exp = expected(folder)
    store = tmp / "store"
    store_id, revision = publish(store, folder, TWINS_INVENTORY)
    store2, renamed = publish(store, folder, TWINS_INVENTORY, RENAMES)
    assert store2 == store_id
    real = pc2(tmp / "tissue2.pc2", lifted(exp["surfaces"]["tissue.tissue2"]["points"], 3, real_motion))
    decoy = pc2(tmp / "tissue.pc2", lifted(exp["surfaces"]["tissue.tissue"]["points"], 3, decoy_motion))
    return {"tmp": tmp, "folder": folder, "exp": exp, "store": store, "store_id": store_id, "revision": revision,
            "renamed": renamed, "real": real, "decoy": decoy}


ATTACHMENT_IDS = [f"attachment.{a[0]}" for a in TWINS_ATTACHMENTS]


@pytest.fixture(scope="module")
def twins_run(twins, tmp_path_factory) -> dict:
    """Open the twins scene; the panel; highlight every attachment in turn; then swap the Blender names of the two
    tissues and call the plate after one of them, highlight again. (The follow at a deformed frame has its own
    session, twins_follow.)"""
    tmp = tmp_path_factory.mktemp("c02_twins_run")
    t = twins
    steps = [{"do": "bystander", "name": "Bystander"},
             {"do": "open", "store": str(t["store"]), "revision": t["revision"], "store_id": t["store_id"]},
             {"do": "dump"}, {"do": "panel"}]
    steps += [{"do": "highlight", "target": a} for a in ATTACHMENT_IDS]
    steps += [{"do": "panel"},
              {"do": "swap_names", "a": "tissue.tissue", "b": "tissue.tissue2"},
              {"do": "rename_like", "object_id": "bone.plate", "like": "tissue.tissue2"},
              {"do": "highlight", "target": "attachment.t2_plate_a"}]
    out = run_blender(tmp, steps)
    n = len(ATTACHMENT_IDS)
    return {"open": out[1], "after": out[2], "panel": out[3], "highlights": dict(zip(ATTACHMENT_IDS, out[4:4 + n])),
            "panel_lit": out[4 + n], "renamed_hl": out[7 + n]}


# Ticket 011 (rulings 40): a highlight follows only a cache that went through the attach check (spec section 6 step
# 4), so the follow test's caches are attached results, not hand-made Mesh Cache modifiers. Each is a real old run
# (`asrp run`, FEBio) of a one-tissue v1 scene whose tissue has the twins' id and OBJ bytes (so the same O, F and
# fingerprint), its display array then set to real_motion / decoy_motion and its provenance resealed (as
# tests/c02_guard_support.py builds the ticket 010/011 archives); its revision is published into the twins' store, so
# the result of that revision attaches to the twins' mesh of the same surface (spec section 6, step 2).


def one_tissue_run(root: Path, stem: str, motion) -> tuple[Path, dict]:
    """(run folder, its inventory) of an old run whose only tissue is `stem` ("tissue" or "tissue2" of the twins)."""
    from c02_guard_support import as_old_run, reseal

    folder = root / f"scene_{stem}"
    cs.write(folder, cells=(1, 1, 1), write_k=False)
    if stem == "tissue2":
        obj2, content2 = tissue_files(folder, "tissue2", (12.0, 11.0, 9.0), TISSUE2_OFFSET)
        v1 = json.loads((folder / "scene.json").read_text(encoding="utf-8"))
        tissue = v1["soft_tissues"][0]
        tissue["name"] = "tissue2"
        tissue["mesh"] = {"path": "tissue2.obj", "sha256": obj2}
        tissue["source_obj"] = {"file": "tissue2.obj", "sha256": obj2}
        tissue["tet_mesh"] = {"path": "tissue2_tet.json", "content_sha256": content2}
        (folder / "scene.json").write_text(json.dumps(v1, indent=2, ensure_ascii=False) + "\n", encoding="utf-8",
                                           newline="\n")
    moving = cs.motion(folder, cs.still(3))
    runs = root / f"runs_{stem}"
    proc = subprocess.run([sys.executable, "-m", "asrp_core.cli", "run", str(folder / "scene.json"), str(moving),
                           "--threads", "1", "--runs-dir", str(runs)], cwd=root, capture_output=True, text=True,
                          encoding="utf-8", errors="replace", timeout=1800)
    found = sorted(runs.iterdir()) if runs.is_dir() else []
    if proc.returncode != 0 or len(found) != 1:
        pytest.fail(f"SET-UP FAILED (`asrp run`, not the add-on):\nstdout: {proc.stdout}\nstderr: {proc.stderr}")
    run_dir = found[0]
    as_old_run(run_dir)
    points, _ = read_obj(run_dir / f"{stem}.obj")
    frames = lifted(points, 3, motion)
    np.save(run_dir / "physics" / "display.npy", np.asarray(frames, dtype=np.float64), allow_pickle=False)
    pc2(run_dir / "playback.pc2", frames)
    reseal(run_dir)
    inventory = {f"{stem}.obj": REF, f"{stem}_tet.json": TET, "skull.obj": REF, "plate.obj": REF}
    return run_dir, inventory


@pytest.fixture(scope="module")
def twins_results(twins, tmp_path_factory) -> dict:
    """Two verified results in the twins' store: tissue2 rising (real_motion), the other 8-row tissue sliding
    (decoy_motion); {"real": run folder, "decoy": run folder}."""
    try:
        doctor.febio_exe()
    except FileNotFoundError:
        pytest.skip("NOT VERIFIED: FEBio is not installed, the attached results (real old runs) cannot be made")
    tmp = tmp_path_factory.mktemp("c02_twins_results")
    t = twins
    real, real_inv = one_tissue_run(tmp, "tissue2", real_motion)
    decoy, decoy_inv = one_tissue_run(tmp, "tissue", decoy_motion)
    for run_dir, inventory, oid in ((real, real_inv, "tissue.tissue2"), (decoy, decoy_inv, "tissue.tissue")):
        stem = oid.split(".")[1]
        assert (run_dir / f"{stem}.obj").read_bytes() == (t["folder"] / f"{stem}.obj").read_bytes()  # same O, F, H
        store_id, _ = publish(t["store"], run_dir, inventory)
        assert store_id == t["store_id"]
    return {"real": real, "decoy": decoy}


def attach_step(run_dir, oid) -> dict:
    return {"do": "attach", "results": str(run_dir), "object_id": oid, "surface_id": f"surface.{oid}.rest",
            "layer": "physics"}


@pytest.fixture(scope="module")
def twins_follow(twins, twins_results, tmp_path_factory) -> dict:
    """Open the twins scene, swap the tissues' Blender names and call the plate after one of them (as before), attach
    both verified results, highlight t2_plate_b, follow at frames 2 and 0."""
    tmp = tmp_path_factory.mktemp("c02_twins_follow")
    t = twins
    real, decoy = twins_results["real"], twins_results["decoy"]
    attach = attach_step
    steps = [{"do": "open", "store": str(t["store"]), "revision": t["revision"], "store_id": t["store_id"]},
             {"do": "swap_names", "a": "tissue.tissue", "b": "tissue.tissue2"},
             {"do": "rename_like", "object_id": "bone.plate", "like": "tissue.tissue2"},
             attach(real, "tissue.tissue2"), attach(decoy, "tissue.tissue"),
             {"do": "highlight", "target": "attachment.t2_plate_b"},
             {"do": "follow", "frame": 2},
             {"do": "follow", "frame": 0}]
    out = run_blender(tmp, steps)
    return dict(zip(["open", "swap", "rename", "attach_real", "attach_decoy", "cached_hl", "frame2", "frame0"], out,
                    strict=True))


def test_open_builds_the_twins_with_ngons_negative_zero_and_no_anchor_mesh(twins, twins_run):
    """Check 1/2: two tissues of the same row count, the n-gon bone with -0.0 (float32 sign bit kept), the anchor
    without a mesh."""
    opened(twins_run["open"])
    dump = ok(twins_run["after"])["dump"]
    check_opened(dump, twins["exp"], twins["store_id"], twins["revision"])
    plate = one(dump, "bone.plate")
    assert bytes.fromhex(plate["co_f32_hex"])[8 * 4:9 * 4] == b"\x00\x00\x00\x80", "row 2's z is -0.0 in the OBJ"


@pytest.mark.parametrize("attachment", ATTACHMENT_IDS)
def test_highlight_touches_exactly_the_rows_the_view_lists(twins, twins_run, attachment):
    """Check 2: highlighting an attachment by its id shows exactly its participant rows (w > 0) on its own source
    surface, and nothing else in the scene, also when another attachment shares end points and rows with it or uses
    the same row numbers on the other tissue; the source mesh itself is not changed."""
    opened(twins_run["open"])
    step = ok(twins_run["highlights"][attachment])
    assert step["finished"], f"highlight {attachment} failed: {step['error']}"
    want = twins["exp"]["attachments"][attachment]
    assert highlighted_rows(step["dump"], want["source"]) == sorted(set(want["rows"])), attachment
    before = one(ok(twins_run["after"])["dump"], want["source"])
    now = one(step["dump"], want["source"])
    assert (now["co_f32_hex"], now["rows"], now["polygons"]) == (before["co_f32_hex"], before["rows"], before["polygons"])


def test_highlighting_an_anchor_attachment_leaves_the_anchor_without_a_mesh(twins, twins_run):
    opened(twins_run["open"])
    step = ok(twins_run["highlights"]["attachment.t2_anchor"])
    assert step["finished"], step["error"]
    assert not [o for o in step["dump"]["objects"] if o.get("marks", {}).get("asrp_object_id") == "anchor.chin_anchor"]
    assert not [o for o in step["dump"]["objects"] if "chin_anchor" in o["name"]], "an object was made for the anchor"


def test_highlight_reaches_the_object_by_id_after_renaming_in_blender(twins, twins_run):
    """Check 2: the two tissues' Blender names swapped and the plate given a tissue's old name; the highlight still
    lands on tissue2's rows (found by id, not by name)."""
    opened(twins_run["open"])
    step = ok(twins_run["renamed_hl"])
    assert step["finished"], step["error"]
    names = {oid: one(step["dump"], oid)["name"] for oid in ("tissue.tissue", "tissue.tissue2", "bone.plate")}
    first = {oid: one(ok(twins_run["after"])["dump"], oid)["name"] for oid in ("tissue.tissue", "tissue.tissue2")}
    assert names["bone.plate"].startswith(first["tissue.tissue"]) and names["bone.plate"] != first["tissue.tissue"]
    assert names["tissue.tissue"] == first["tissue.tissue2"] and names["tissue.tissue2"] == first["tissue.tissue"]
    assert highlighted_rows(step["dump"], "tissue.tissue2") == [3, 5]


def test_the_highlight_follows_its_own_source_at_a_deformed_frame(twins, twins_follow):
    """Check 2: with an attached result on tissue2 and a different one on the other 8-row tissue, follow_lips at frame
    2 puts the highlight on tissue2's deformed rows 3 and 6 (not the decoy's, not the rest positions); at frame 0 on
    the rest."""
    twins_run = twins_follow
    opened(twins_run["open"])
    for key in ("attach_real", "attach_decoy"):
        assert ok(twins_run[key])["finished"], f"{key}: {twins_run[key]['error']}"
    assert ok(twins_run["cached_hl"])["finished"], twins_run["cached_hl"]["error"]
    frame2 = ok(twins_run["frame2"])["dump"]
    source = one(frame2, "tissue.tissue2")["world"]
    # the helper's cache really moved tissue2: the evaluated rows are the cache's float32 values (mm) * 0.001
    moved = lifted(twins["exp"]["surfaces"]["tissue.tissue2"]["points"], 3, real_motion)[2]
    assert all(math.dist(q, [struct.unpack("<f", struct.pack("<f", c))[0] * SCALE for c in m]) < NEAR_M
               for q, m in zip(source, moved))
    assert highlighted_rows(frame2, "tissue.tissue2") == [3, 6]
    frame0 = ok(twins_run["frame0"])["dump"]
    rest = [[c * SCALE for c in p] for p in twins["exp"]["surfaces"]["tissue.tissue2"]["points"]]
    assert all(math.dist(q, r) < NEAR_M for q, r in zip(one(frame0, "tissue.tissue2")["world"], rest))
    assert highlighted_rows(frame0, "tissue.tissue2") == [3, 6]


def test_the_setup_panel_lists_the_attachments_by_id_and_fits(twins, twins_run):
    opened(twins_run["open"])
    for key in ("panel", "panel_lit"):
        p = ok(twins_run[key])
        assert not p["errors"], p["errors"]
        targets = [o["props"].get("target") for o in p["ops"]
                   if o["idname"] == "asrp.highlight" and o["props"].get("kind") == "attachment"]
        assert targets == ATTACHMENT_IDS, targets
        check_panel_limits(p, labels=[])


@pytest.fixture(scope="module")
def renamed_run(twins, tmp_path_factory) -> dict:
    """The rename-only revision: both tissues labelled 嘴唇, the plate 下颌 板. Open, highlight, panel."""
    tmp = tmp_path_factory.mktemp("c02_renamed")
    t = twins
    out = run_blender(tmp, [{"do": "open", "store": str(t["store"]), "revision": t["renamed"], "store_id": t["store_id"]},
                            {"do": "dump"},
                            {"do": "highlight", "target": "attachment.t2_plate_a"},
                            {"do": "highlight", "target": "attachment.t1_plate"},
                            {"do": "panel"}])
    return dict(zip(["open", "after", "hl_t2", "hl_t1", "panel"], out, strict=True))


def test_two_objects_with_one_chinese_display_name_stay_apart(twins, renamed_run):
    """Check 2: two objects labelled 嘴唇 (Blender suffixes one name) are each the right mesh by its marks, the
    Chinese labels survive in the object names, and highlighting reaches each by id."""
    opened(renamed_run["open"])
    dump = ok(renamed_run["after"])["dump"]
    check_opened(dump, twins["exp"], twins["store_id"], twins["renamed"], RENAMES)
    a, b = one(dump, "tissue.tissue")["name"], one(dump, "tissue.tissue2")["name"]
    assert a != b and "嘴唇" in a and "嘴唇" in b
    assert ok(renamed_run["hl_t2"])["finished"], renamed_run["hl_t2"]["error"]
    assert highlighted_rows(renamed_run["hl_t2"]["dump"], "tissue.tissue2") == [3, 5]
    assert ok(renamed_run["hl_t1"])["finished"], renamed_run["hl_t1"]["error"]
    assert highlighted_rows(renamed_run["hl_t1"]["dump"], "tissue.tissue") == [3, 5, 6]


def test_the_panel_with_chinese_labels_still_fits(twins, renamed_run):
    opened(renamed_run["open"])
    p = ok(renamed_run["panel"])
    assert not p["errors"], p["errors"]
    check_panel_limits(p, labels=sorted(set(RENAMES.values()), key=len, reverse=True))


@pytest.fixture(scope="module")
def two_scenes_run(twins, twins_results, tmp_path_factory) -> dict:
    """The same R opened in Blender Scene "Scene" and in a second Scene "B" (Blender suffixes every name of the second
    set); only B's tissue2 gets a cache, an attached, verified result (ticket 011, rulings 40; attach_result acts on
    the instance of O in the current Blender Scene, B); highlight and follow in B; then a look at Scene."""
    tmp = tmp_path_factory.mktemp("c02_two_scenes")
    t = twins
    opener = {"do": "open", "store": str(t["store"]), "revision": t["revision"], "store_id": t["store_id"]}
    out = run_blender(tmp, [opener, {"do": "dump"},
                            {"do": "new_scene", "name": "B"}, dict(opener), {"do": "dump"},
                            attach_step(twins_results["real"], "tissue.tissue2"),
                            {"do": "highlight", "target": "attachment.t2_plate_b"},
                            {"do": "follow", "frame": 2},
                            {"do": "switch_scene", "name": "Scene"}, {"do": "dump"}])
    return dict(zip(["open_a", "a", "new", "open_b", "b", "cache", "hl", "frame2", "switch", "a_after"], out, strict=True))


def test_each_scene_highlights_its_own_instance(twins, two_scenes_run):
    """Check 2: with the same object ids in two Blender Scenes (names suffixed .001), the highlight in B follows B's
    tissue2 (the one with the cache) at frame 2, and Scene's objects are untouched."""
    r = two_scenes_run
    opened(r["open_a"])
    opened(r["open_b"])
    a, b = ok(r["a"])["dump"], ok(r["b"])["dump"]
    check_opened(b, twins["exp"], twins["store_id"], twins["revision"])
    assert one(a, "tissue.tissue2")["name"] != one(b, "tissue.tissue2")["name"], "the scenario needs a suffixed name"
    assert ok(r["cache"])["finished"], f"attaching the result in B: {r['cache']['error']}"
    assert ok(r["hl"])["finished"], r["hl"]["error"]
    frame2 = ok(r["frame2"])["dump"]
    assert frame2["scene"] == "B"
    assert highlighted_rows(frame2, "tissue.tissue2") == [3, 6]
    rest = f32_hex(twins["exp"]["surfaces"]["tissue.tissue2"]["points"])
    assert one(frame2, "tissue.tissue2")["world"][6] != [c * SCALE for c in twins["exp"]["surfaces"]["tissue.tissue2"]["points"][6]]
    a_after = ok(r["a_after"])["dump"]
    same_objects(a, a_after)
    assert one(a_after, "tissue.tissue2")["co_f32_hex"] == rest and not points_of(a_after)


# --- check 3: refusals --------------------------------------------------------------------------------------------


@pytest.fixture(scope="module")
def refusals_run(twins, tmp_path_factory) -> dict:
    """Open the twins; highlight t2_plate_b (the highlight that must survive every refusal); then: an unknown id, the
    attachment's bare v1 key, a second instance of tissue2 in the scene, tissue2 deleted, the other tissue's marks
    stripped (an old unmarked mesh)."""
    tmp = tmp_path_factory.mktemp("c02_refusals")
    t = twins
    steps = [{"do": "bystander", "name": "Bystander"},
             {"do": "open", "store": str(t["store"]), "revision": t["revision"], "store_id": t["store_id"]},
             {"do": "highlight", "target": "attachment.t2_plate_b"},
             {"do": "highlight", "target": "attachment.nope"},
             {"do": "highlight", "target": "t2_plate_a"},
             {"do": "duplicate", "object_id": "tissue.tissue2"},
             {"do": "highlight", "target": "attachment.t2_plate_a"},
             {"do": "dump"}]
    out = run_blender(tmp, steps)
    steps2 = [{"do": "open", "store": str(t["store"]), "revision": t["revision"], "store_id": t["store_id"]},
              {"do": "highlight", "target": "attachment.t1_plate"},
              {"do": "delete", "object_id": "tissue.tissue2"},
              {"do": "dump"},
              {"do": "highlight", "target": "attachment.t2_plate_a"},
              {"do": "strip_marks", "object_id": "tissue.tissue"},
              {"do": "dump"},
              {"do": "highlight", "target": "attachment.t1_plate"},
              {"do": "dump"}]
    out2 = run_blender(tmp_path_factory.mktemp("c02_refusals2"), steps2)
    return {"open": out[1], "good": out[2], "unknown": out[3], "bare_key": out[4], "dup": out[5], "ambiguous": out[6],
            "after_ambiguous": out[7], "open2": out2[0], "good2": out2[1], "after_delete": out2[3], "deleted": out2[4],
            "stripped_before": out2[6], "stripped": out2[7], "after_stripped": out2[8]}


@pytest.mark.parametrize("case", ["unknown", "bare_key"])
def test_a_wrong_attachment_id_is_refused_and_changes_nothing(refusals_run, case):
    """Check 3: an id the view does not list, or the attachment's v1 key without "attachment." (ids resolve as whole
    strings), is refused; the earlier highlight, the scene and the bystander stay as they were."""
    r = refusals_run
    opened(r["open"])
    good = ok(r["good"])
    assert good["finished"], good["error"]
    assert highlighted_rows(good["dump"], "tissue.tissue2") == [3, 6]
    step = refused(r[case])
    same_objects(good["dump"], step["dump"])
    assert points_of(step["dump"]) == points_of(good["dump"])


def test_two_instances_of_one_object_in_the_scene_are_refused(refusals_run):
    """Check 3 / spec section 6: a second instance of tissue2 (marks copied) in the same scene cannot be told apart;
    highlighting from it is refused, the earlier highlight stays."""
    r = refusals_run
    opened(r["open"])
    assert ok(r["good"])["finished"], r["good"]["error"]
    ok(r["dup"])
    step = refused(r["ambiguous"])
    assert points_of(step["dump"]) == points_of(r["good"]["dump"])
    assert len(instances(step["dump"], "tissue.tissue2")) == 2


def test_highlighting_from_a_deleted_object_is_refused(refusals_run):
    r = refusals_run
    opened(r["open2"])
    assert ok(r["good2"])["finished"], r["good2"]["error"]
    before = ok(r["after_delete"])["dump"]
    assert not instances(before, "tissue.tissue2")
    step = refused(r["deleted"])
    same_objects(before, step["dump"])
    assert not instances(step["dump"], "tissue.tissue2"), "the deleted object was brought back without an Open"


def test_an_unmarked_old_mesh_is_refused_and_not_given_rows(refusals_run):
    """Check 3 / spec section 6: a mesh without the marks (as an old .blend has) is not certified on the spot: the
    highlight is refused and the mesh still has no asrp_source_row and no asrp_* property."""
    r = refusals_run
    opened(r["open2"])
    before = ok(r["stripped_before"])["dump"]
    step = refused(r["stripped"])
    after = ok(r["after_stripped"])["dump"]
    for dump in (step["dump"], after):
        same_objects(before, dump)
    name = one(ok(r["after_delete"])["dump"], "tissue.tissue")["name"]  # the tissue, still marked, before the strip
    old = by_name(after, name)
    assert not old["marks"] and old["rows"] is None, old["marks"]
    assert "asrp_source_row" not in [a["name"] for a in old["attributes"]]


# --- Open that imports first, and landmarks -----------------------------------------------------------------------


@pytest.fixture(scope="module")
def import_run(tmp_path_factory) -> dict:
    """Open given a v1 folder and an empty store location: the add-on imports (`asrp scene import-v1`, ticket 001)
    and opens the new revision; then the landmark scene the same way, and S1 (no landmarks)."""
    tmp = tmp_path_factory.mktemp("c02_import")
    twins = twins_scene(tmp / "twins 源")
    marks = landmark_scene(tmp / "lm")
    out = run_blender(tmp, [{"do": "open_source", "source": str(twins), "store": str(tmp / "new store")},
                            {"do": "dump"},
                            {"do": "open_source", "source": str(marks), "store": str(tmp / "new store")},
                            {"do": "dump"},
                            {"do": "open_source", "source": str(S1), "store": str(tmp / "new store")},
                            {"do": "dump"}])
    return {"tmp": tmp, "twins": twins, "lm": marks, "store": tmp / "new store",
            **dict(zip(["open", "after", "open_lm", "after_lm", "open_s1", "after_s1"], out, strict=True))}


def test_open_imports_a_v1_folder_then_opens_its_revision(import_run):
    """Ticket summary (Open goes through import-v1 and inspect): the meshes carry the U of the store the add-on
    made and the R of the folder's bytes (computed here from spec section 1)."""
    r = import_run
    opened(r["open"])
    store_id = json.loads((r["store"] / "store.json").read_bytes())["store_id"]
    revision = sha(manifest(r["twins"], TWINS_INVENTORY))
    check_opened(ok(r["after"])["dump"], expected(r["twins"]), store_id, revision)


def test_open_makes_one_dot_per_landmark_of_the_view(import_run):
    """Check 1 (landmark count): the landmark scene gets its three dots, each centred on its rest position; S1, which
    has no landmarks, gets none."""
    r = import_run
    opened(r["open_lm"])
    dump = ok(r["after_lm"])["dump"]
    assert dump["landmarks"], "Open made no landmark dots for a scene with three landmarks"
    lm = by_name(dump, dump["landmarks"])
    co = struct.unpack(f"<{3 * lm['vertex_count']}f", bytes.fromhex(lm["co_f32_hex"]))
    rest = LANDMARKS["rest_positions_mm"]
    per = lm["vertex_count"] // len(rest)
    assert per >= 4 and per * len(rest) == lm["vertex_count"], lm["vertex_count"]
    for i, p in enumerate(rest):
        centre = [sum(co[3 * (i * per + k) + a] for k in range(per)) / per for a in range(3)]
        assert math.dist(centre, p) < 1e-5, (i, centre, p)
    opened(r["open_s1"])
    assert ok(r["after_s1"])["dump"]["landmarks"] is None


# --- ruling 46: no made-up order scope on a freshly opened mesh -----------------------------------------------------


def test_a_freshly_opened_mesh_has_no_order_scope(twins, twins_run):
    """Ruling 46: `asrp_order_scope` appears only with an attached result; Open writes none."""
    opened(twins_run["open"])
    dump = ok(twins_run["after"])["dump"]
    for oid in twins["exp"]["surfaces"]:
        assert "asrp_order_scope" not in one(dump, oid)["marks"], (oid, one(dump, oid)["marks"])


# --- ruling 44: a "Press <label>" names a button a panel draws -------------------------------------------------------

PRESS = re.compile(r"\b[Pp]ress (.+?)(?= again\b| first\b| to\b|[.,;:!?]|$)")
OLD_SETUP = json.dumps({"tissues": [{"name": "tissue", "line": "tissue: 6 tets, fine mesh", "material": "neo-Hookean"}],
                        "bones": [{"name": "plate", "line": "plate: follows plate_drive"}],
                        "attachments": [{"name": "t1_plate", "line": "tissue to plate: 3 vertices, spring 3 N/mm"}]})


def test_the_press_matcher():
    assert PRESS.findall("x is gone. Press Open asset again.") == ["Open asset"]
    assert PRESS.findall("No scene is open. Press Open scene first.") == ["Open scene"]
    assert PRESS.findall("Press Run again if you want another one.") == ["Run"]
    assert PRESS.findall("Delete the copies or press Open asset.") == ["Open asset"]
    assert PRESS.findall("Nothing to do here.") == []


@pytest.fixture(scope="module")
def press_run(twins, tmp_path_factory) -> dict:
    """The refusals a user can reach, each in its own Blender Scene, each followed by drawing every panel: the source
    object deleted; a second instance of it; an unmarked mesh; a Physics setup as a .blend from before this ticket
    holds it (no binding); a Scene where nothing was opened."""
    tmp = tmp_path_factory.mktemp("c02_press")
    t = twins
    opener = {"do": "open", "store": str(t["store"]), "revision": t["revision"], "store_id": t["store_id"]}
    cases = {
        "deleted": [dict(opener), {"do": "delete", "object_id": "tissue.tissue2"},
                    {"do": "highlight", "target": "attachment.t2_plate_a"}],
        "two instances": [dict(opener), {"do": "duplicate", "object_id": "tissue.tissue2"},
                          {"do": "highlight", "target": "attachment.t2_plate_a"}],
        "unmarked": [dict(opener), {"do": "strip_marks", "object_id": "tissue.tissue"},
                     {"do": "highlight", "target": "attachment.t1_plate"}],
        "old blend": [{"do": "set_setup", "value": OLD_SETUP}, {"do": "highlight", "target": "attachment.t1_plate"}],
        "nothing open": [{"do": "highlight", "target": "attachment.t1_plate"}],
    }
    steps, where = [], {}
    for i, (name, case) in enumerate(cases.items()):
        steps.append({"do": "new_scene", "name": f"case{i}"})
        steps += case
        where[name] = len(steps) - 1
        steps.append({"do": "panel"})
    out = run_blender(tmp, steps)
    return {name: {"open": out[k - len(cases[name]) + 1], "refusal": out[k], "panel": out[k + 1]}
            for name, k in where.items()}


@pytest.mark.parametrize("case", ["deleted", "two instances", "unmarked", "old blend", "nothing open"])
def test_a_refusal_names_only_buttons_a_panel_draws(press_run, case):
    """Ruling 44: every "Press <label>" in the message of a refusal the user can reach is the label of an operator
    button that one of the add-on's panels draws in that state (the wording is otherwise free)."""
    r = press_run[case]
    if case not in ("old blend", "nothing open"):
        opened(r["open"])
    message = refused(r["refusal"])["error"]
    panel = ok(r["panel"])
    assert not panel["errors"], panel["errors"]
    drawn = {o["label"] for o in panel["ops"] if o["label"]}
    assert drawn, "no button was drawn: the panel walk saw nothing"
    asked = PRESS.findall(message)
    missing = [label for label in asked if label not in drawn]
    assert not missing, f"the message asks for {missing}, which no panel draws ({sorted(drawn)}): {message}"


# --- ruling 48: follow re-checks the instance it follows each time ---------------------------------------------------


@pytest.fixture(scope="module")
def follow_check_run(twins, twins_results, tmp_path_factory) -> dict:
    """Open, the verified real result attached to tissue2 (ticket 011, rulings 40), highlight t2_plate_b, follow at
    frame 2; then two of tissue2's row numbers swapped, follow; swapped back, follow; its revision mark changed,
    follow; restored, follow."""
    tmp = tmp_path_factory.mktemp("c02_follow_check")
    t = twins
    swap = {"do": "swap_rows", "object_id": "tissue.tissue2", "a": 3, "b": 6}
    follow = {"do": "follow", "frame": 2}
    out = run_blender(tmp, [
        {"do": "open", "store": str(t["store"]), "revision": t["revision"], "store_id": t["store_id"]},
        attach_step(twins_results["real"], "tissue.tissue2"),
        {"do": "highlight", "target": "attachment.t2_plate_b"}, dict(follow),
        dict(swap), dict(follow), dict(swap), dict(follow),
        {"do": "set_mark", "object_id": "tissue.tissue2", "key": "asrp_revision", "value": "0" * 64}, dict(follow),
        {"do": "restore_mark", "object_id": "tissue.tissue2", "key": "asrp_revision"}, dict(follow)])
    return dict(zip(["open", "cache", "highlight", "good", "swap", "swapped", "unswap", "unswapped", "mark", "marked",
                     "restore", "restored"], out, strict=True))


def rows_at(dump: dict, positions_m: list, what: str) -> list[int]:
    """Every point of every point cloud, mapped to the one of `positions_m` (world, metres) it sits on."""
    rows = []
    for obj in dump["objects"]:
        for p in obj["points"] or []:
            hits = [r for r, q in enumerate(positions_m) if math.dist(p, q) < NEAR_M]
            assert len(hits) == 1, f"{what}: a highlight point at {p} is on {len(hits)} of the expected positions"
            rows.extend(hits)
    return sorted(rows)


@pytest.mark.parametrize("change", ["swapped", "marked"])
def test_follow_stays_at_rest_when_the_instance_no_longer_checks_out(twins, follow_check_run, change):
    """Ruling 48: with the highlight in place, two of the source's row numbers swapped (or its revision mark changed)
    make follow at a deformed frame leave the points on the rest rows instead of following the cache; once restored,
    follow follows again."""
    r = follow_check_run
    opened(r["open"])
    assert ok(r["cache"])["finished"], f"set-up: attaching the result: {r['cache']['error']}"
    assert ok(r["highlight"])["finished"], r["highlight"]["error"]
    points = twins["exp"]["surfaces"]["tissue.tissue2"]["points"]
    rest = [[c * SCALE for c in p] for p in points]
    moved = [[struct.unpack("<f", struct.pack("<f", c))[0] * SCALE for c in p] for p in lifted(points, 3, real_motion)[2]]
    assert rows_at(ok(r["good"])["dump"], moved, "set-up, before the change: following") == [3, 6]
    ok(r["swap" if change == "swapped" else "mark"])
    assert rows_at(ok(r[change])["dump"], rest, f"{change}: expected at rest, it still follows an instance that fails its check") == [3, 6]
    after = "unswapped" if change == "swapped" else "restored"
    assert rows_at(ok(r[after])["dump"], moved, f"restored after {change}: expected to follow again") == [3, 6]


# --- ruling 45: Open asset's own store, runs/_store ------------------------------------------------------------------

LAB_EXPORT = REPO / "data" / "lab_export"
LATTICE = REPO / "data" / "tetmesh" / "lips_lattice.json"


@pytest.fixture(scope="module")
def asset_store_run(twins, tmp_path_factory) -> dict:
    """Open asset (the lab export, coarse lattice) with runs/_store a file, then a folder holding something that is
    not a store, each after a scene was opened and a bystander made; then with a fresh runs folder, where it works,
    and Load run folder / Load result pointed at the new runs/_store."""
    if not (LAB_EXPORT / "joints.json").is_file() or not LATTICE.is_file():
        pytest.skip("NOT VERIFIED: Open asset needs data/lab_export and data/tetmesh/lips_lattice.json")
    tmp = tmp_path_factory.mktemp("c02_asset_store")
    blocked_file = tmp / "runs file"
    blocked_file.mkdir()
    (blocked_file / "_store").write_bytes(b"not a store\n")
    blocked_dir = tmp / "runs other"
    (blocked_dir / "_store").mkdir(parents=True)
    (blocked_dir / "_store" / "notes.txt").write_bytes(b"someone else's notes\n")
    fresh = tmp / "runs fresh"
    t = twins
    out = run_blender(tmp, [
        {"do": "bystander", "name": "Bystander"},
        {"do": "open", "store": str(t["store"]), "revision": t["revision"], "store_id": t["store_id"]},
        {"do": "env", "name": "ASRP_RUNS_DIR", "value": str(blocked_file)}, {"do": "dump"},
        {"do": "open_asset"}, {"do": "dump"},
        {"do": "env", "name": "ASRP_RUNS_DIR", "value": str(blocked_dir)},
        {"do": "open_asset"}, {"do": "dump"},
        {"do": "env", "name": "ASRP_RUNS_DIR", "value": str(fresh)},
        {"do": "open_asset"},
        {"do": "load_run_folder", "directory": str(fresh / "_store")},
        {"do": "load_playback", "directory": str(fresh / "_store")}])
    return {"tmp": tmp, "blocked_file": blocked_file, "blocked_dir": blocked_dir, "fresh": fresh,
            **dict(zip(["bystander", "open", "env1", "before", "file", "after_file", "env2", "dir", "after_dir", "env3",
                        "good", "load_run", "load_playback"], out, strict=True))}


def english(message: str) -> bool:
    return all(32 <= ord(c) < 127 for c in message.strip())


@pytest.mark.parametrize("case", ["file", "dir"])
def test_open_asset_refuses_a_store_folder_it_cannot_use(asset_store_run, case):
    """Ruling 45: runs/_store a file, or a folder holding something that is not a store: Open asset is refused with an
    English message (printable ASCII, no localised operating-system text) that names the folder; the scene and what
    is in the way stay exactly as they were."""
    r = asset_store_run
    opened(r["open"])
    message = refused(r[case])["error"]
    assert english(message), f"the message is not plain English: {message!r}"
    assert "_store" in message, f"the message does not name the store folder: {message}"
    before = ok(r["before"])["dump"]
    same_objects(before, ok(r[f"after_{case}"])["dump"])
    assert (r["blocked_file"] / "_store").read_bytes() == b"not a store\n"
    assert sorted(p.name for p in (r["blocked_dir"] / "_store").iterdir()) == ["notes.txt"]
    assert (r["blocked_dir"] / "_store" / "notes.txt").read_bytes() == b"someone else's notes\n"


def test_the_asset_store_is_never_loaded_as_a_run(asset_store_run):
    """Ruling 45: after a working Open asset, runs/_store exists; Load run folder and Load result on it are refused
    and add no result."""
    r = asset_store_run
    assert ok(r["good"])["finished"], f"set-up: Open asset with a fresh runs folder failed: {r['good']['error']}"
    assert (r["fresh"] / "_store" / "store.json").is_file(), "set-up: Open asset made no store at runs/_store"
    for key in ("load_run", "load_playback"):
        step = refused(r[key])
        assert step["results_added"] == 0, (key, step)


# --- the instance check: object mode and the real per-point integer row attribute -----------------------------------


@pytest.fixture(scope="module")
def instance_check_run(twins, twins_results, tmp_path_factory) -> dict:
    """Open, the verified real result attached to tissue2 (ticket 011, rulings 40), at frame 2. (a) tissue2 in edit mode: highlight refused, follow stays at rest; back in
    object mode both work. (b) tissue2's asrp_source_row replaced by a FLOAT point attribute holding 0, 1, 2, ...:
    highlight refused; the real attribute back, it works."""
    tmp = tmp_path_factory.mktemp("c02_instance_check")
    t = twins
    a, b = ({"do": "highlight", "target": f"attachment.{x}"} for x in ("t2_plate_a", "t2_plate_b"))
    follow = {"do": "follow", "frame": 2}
    restore = {"do": "restore_rows", "object_id": "tissue.tissue2"}
    steps = [{"do": "open", "store": str(t["store"]), "revision": t["revision"], "store_id": t["store_id"]},
             attach_step(twins_results["real"], "tissue.tissue2"), dict(follow),
             dict(b), dict(follow),
             {"do": "edit_mode", "object_id": "tissue.tissue2", "on": True}, dict(a), dict(follow),
             {"do": "edit_mode", "object_id": "tissue.tissue2", "on": False}, dict(follow), dict(a)]
    names = ["open", "cache", "frame", "b", "b_follow", "edit_on", "edit_a", "edit_follow", "edit_off", "off_follow",
             "off_a"]
    steps += [dict(b), {"do": "replace_rows", "object_id": "tissue.tissue2", "domain": "POINT", "data_type": "FLOAT"},
              dict(a), dict(restore), dict(a)]
    names += ["float_b", "float_replace", "float_a", "float_restore", "float_fixed_a"]
    return dict(zip(names, run_blender(tmp, steps), strict=True))


def moved_tissue2(twins) -> list:
    points = twins["exp"]["surfaces"]["tissue.tissue2"]["points"]
    return [[struct.unpack("<f", struct.pack("<f", c))[0] * SCALE for c in p] for p in lifted(points, 3, real_motion)[2]]


def test_a_source_in_edit_mode_is_refused_and_not_followed(twins, instance_check_run):
    """Spec section 6 step 2 (edit mode: synchronise or refuse): with tissue2 in edit mode, highlighting from it is
    refused and the earlier highlight stays; follow at a deformed frame leaves the points at rest; back in object mode
    follow follows and the highlight works."""
    r = instance_check_run
    opened(r["open"])
    rest = [[c * SCALE for c in p] for p in twins["exp"]["surfaces"]["tissue.tissue2"]["points"]]
    moved = moved_tissue2(twins)
    assert ok(r["cache"])["finished"], f"set-up: attaching the result: {r['cache']['error']}"
    assert ok(r["b"])["finished"], r["b"]["error"]
    assert rows_at(ok(r["b_follow"])["dump"], moved, "set-up: in object mode the highlight follows") == [3, 6]
    assert ok(r["edit_on"])["mode"] == "EDIT", f"set-up: background Blender did not enter edit mode: {r['edit_on']}"
    step = refused(r["edit_a"])
    assert points_of(step["dump"]) == points_of(r["b_follow"]["dump"]), "the refusal changed the highlight"
    assert rows_at(ok(r["edit_follow"])["dump"], rest, "in edit mode: expected at rest, it follows") == [3, 6]
    assert ok(r["edit_off"])["mode"] == "OBJECT", r["edit_off"]
    assert rows_at(ok(r["off_follow"])["dump"], moved, "back in object mode: expected to follow again") == [3, 6]
    assert ok(r["off_a"])["finished"], r["off_a"]["error"]
    assert rows_at(r["off_a"]["dump"], moved, "back in object mode: highlight of t2_plate_a") == [3, 5]


TETRA_INVENTORY = {"tissue.obj": REF, "tissue_tet.json": TET, "skull.obj": REF, "plate.obj": REF}
TETRA_NODES = [[0.0, 0.0, 0.0], [10.0, 0.0, 0.0], [0.0, 10.0, 0.0], [0.0, 0.0, 10.0]]


def tetra_scene(folder: Path) -> Path:
    """A tissue of one tet: 4 surface rows and 4 faces, so an attribute on faces has exactly one value per point (a
    check of the attribute's length alone cannot tell the domains apart). Attachments t_a (row 0), t_b (rows 2, 3)."""
    cs.write(folder, cells=(1, 1, 1), write_k=False)
    nodes, tets = np.array(TETRA_NODES), np.array([[0, 1, 2, 3]], dtype=np.int64)
    assert tetmesh.signed_volumes(nodes, tets)[0] > 0
    faces = tetmesh.boundary_faces(tets)
    cs._obj(folder / "tissue.obj", nodes, faces.tolist())
    obj_sha = tetmesh.file_sha256(folder / "tissue.obj")
    content = tetmesh.save(folder / "tissue_tet.json", tetmesh.TetMesh(nodes, tets), {
        "units": "mm", "up_axis": "Z", "axes_from_maya": "none: a test tet", "mm_per_scene_unit": 1.0,
        "source": {"path": "tissue.obj", "sha256": obj_sha}, "params": {"tool": "tests/test_c02_open_view.py"}})
    v1 = json.loads((folder / "scene.json").read_text(encoding="utf-8"))
    tissue = v1["soft_tissues"][0]
    tissue["mesh"]["sha256"] = obj_sha
    tissue["source_obj"]["sha256"] = obj_sha
    tissue["tet_mesh"]["content_sha256"] = content
    v1["attachments"] = [{"name": n, "from": "tissue", "to": "plate", "kind": "spring",
                          "stiffness": {"value": 2.0, "source": "ours", "note": "test"}, "weights": w}
                         for n, w in (("t_a", [[0, 1.0]]), ("t_b", [[2, 1.0], [3, 0.5]]))]
    (folder / "scene.json").write_text(json.dumps(v1, indent=2, ensure_ascii=False) + "\n", encoding="utf-8",
                                       newline="\n")
    return folder


def test_the_tetra_scene_has_as_many_faces_as_rows(tmp_path):
    """Guard: the one-tet tissue has 4 rows and 4 faces and passes `asrp check`."""
    folder = tetra_scene(tmp_path / "t")
    points, faces = read_obj(folder / "tissue.obj")
    assert len(points) == len(faces) == 4
    proc = subprocess.run([sys.executable, "-m", "asrp_core.cli", "check", str(folder / "scene.json")], cwd=tmp_path,
                          capture_output=True, text=True, encoding="utf-8", timeout=300)
    assert proc.returncode == 0, proc.stdout + proc.stderr


@pytest.fixture(scope="module")
def face_rows_run(tmp_path_factory) -> dict:
    """The one-tet scene: open, highlight t_b; asrp_source_row replaced by an INT face attribute holding 0..3; highlight
    t_a; the real attribute back; highlight t_a."""
    tmp = tmp_path_factory.mktemp("c02_face_rows")
    folder = tetra_scene(tmp / "tetra")
    store_id, revision = publish(tmp / "store", folder, TETRA_INVENTORY)
    out = run_blender(tmp, [
        {"do": "open", "store": str(tmp / "store"), "revision": revision, "store_id": store_id},
        {"do": "highlight", "target": "attachment.t_b"},
        {"do": "replace_rows", "object_id": "tissue.tissue", "domain": "FACE", "data_type": "INT"},
        {"do": "highlight", "target": "attachment.t_a"},
        {"do": "restore_rows", "object_id": "tissue.tissue"},
        {"do": "highlight", "target": "attachment.t_a"}])
    return dict(zip(["open", "b", "replace", "a", "restore", "fixed_a"], out, strict=True))


def test_the_row_attribute_must_be_integer_on_points(twins, instance_check_run, face_rows_run):
    """Spec section 6: asrp_source_row is a real POINT/INT attribute. The same name as FLOAT on points holding the same
    numbers, or as INT on faces holding 0..3 on a mesh of 4 points and 4 faces, is refused and the earlier highlight
    stays; with the real attribute back, it works."""
    r = instance_check_run
    opened(r["open"])
    assert ok(r["cache"])["finished"], f"set-up: attaching the result: {r['cache']['error']}"
    assert ok(r["float_b"])["finished"], r["float_b"]["error"]
    replaced = ok(r["float_replace"])
    assert (replaced["domain"], replaced["data_type"], replaced["count"]) == ("POINT", "FLOAT", 8)
    step = refused(r["float_a"])
    assert points_of(step["dump"]) == points_of(r["float_b"]["dump"]), "float: the refusal changed the highlight"
    ok(r["float_restore"])
    fixed = ok(r["float_fixed_a"])
    assert fixed["finished"], fixed["error"]
    assert rows_at(fixed["dump"], moved_tissue2(twins), "float: highlight with the real attribute back") == [3, 5]

    f = face_rows_run
    opened(f["open"])
    assert ok(f["b"])["finished"], f["b"]["error"]
    assert highlighted_rows(f["b"]["dump"], "tissue.tissue") == [2, 3]
    replaced = ok(f["replace"])
    assert (replaced["domain"], replaced["data_type"], replaced["count"]) == ("FACE", "INT", 4)
    step = refused(f["a"])
    assert points_of(step["dump"]) == points_of(f["b"]["dump"]), "face: the refusal changed the highlight"
    ok(f["restore"])
    fixed = ok(f["fixed_a"])
    assert fixed["finished"], fixed["error"]
    assert highlighted_rows(fixed["dump"], "tissue.tissue") == [0]
