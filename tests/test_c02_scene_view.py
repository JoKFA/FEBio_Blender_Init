"""C02 / T-44 ticket 003: `asrp scene inspect R --store S [--expect-store-id U]`, the scene view (spec section 4).

The view is computed on every call from the verified revision: the manifest `scenes/R/scene.json` and every blob it
names are checked against their digests, then the v1 declaration and its OBJ / tet files are read from the blobs.
Nothing is written to the store, and the original scene folder is not needed.

The only way to get a revision into a store is `asrp scene import-v1` (ticket 001). Every test here uses it as
set-up through `published()`; when that set-up fails, the test fails with a message that starts with
"SET-UP (ticket 001)", which is not a failure of the view.

Where expected values come from:
- the constants pinned in the spec's section 8 for tests/fixtures/s1 (R, the tissue's 58 vertices, 112 faces and
  reference fingerprint, the tet file's two digests), each recomputed here from the fixture bytes with the standard
  library (`test_the_helpers_reproduce_the_pinned_s1_constants`);
- the v1 scene.json and the OBJ / tet files read in this test with json, hashlib and struct (`expected_*`);
- fixed synthetic scenes built here (`rich_scene`), whose values are written down where they are built.
Nothing expected is taken from the product's own output.
"""

import hashlib
import json
import math
import os
import re
import shutil
import stat
import struct
import subprocess
import sys
import uuid
from pathlib import Path

import cube_scene as cs
import pytest

REPO = Path(__file__).resolve().parents[1]
S1 = REPO / "tests" / "fixtures" / "s1"

# Spec section 8, pinned for tests/fixtures/s1 (recomputed below from the fixture bytes).
S1_SCENE_SHA = "f690fbe755c9a566179f260fa1f053806faea12d5e7222b093e68230958e00c3"
S1_SCENE_BYTES = 4807
S1_R = "dc84936c4a28aeb2c76ffa4cbe7c0f23178764043ecc2915a94000ba60b35c8b"
S1_MANIFEST_BYTES = 1604
S1_TISSUE_VERTICES, S1_TISSUE_FACES = 58, 112
S1_TISSUE_REFERENCE = "b2a2dfd932a121cd1f3c0a3a4c65e2ae16dfe9f97e63db58b0f8b5b2ab96e680"
S1_TET_BYTES = 5002
S1_TET_SHA = "3f44da1fa34bbf8549f0305c2860d62c32ed2b47ca99acff2a5c80c2a9f38600"
S1_TET_CONTENT = "55e30fcd7526f091f326460fb4a15c1dc300b09080f0dab4fe6f1d35904994c7"

GROUPS = (("tissue", "soft_tissues"), ("bone", "bones"), ("anchor", "anchors"), ("driver", "drivers"),
          ("attachment", "attachments"))
ERROR_KEYS = {"code", "message", "at", "expected", "actual"}
COORDINATES = {"length_unit": "mm", "up": "Z", "space": "world", "vertex_order": "source_rows_0_based"}

# Spec section 4: units by physical quantity (MPa, t/mm³, N/mm, s⁻¹, mm/s², fps; dimensionless "1", enumerations
# null). The key is the last part of the v1 field path. UNPINNED: the spec does not name the unit of this field.
UNPINNED = object()
UNITS = {"E_mpa": "MPa", "nu": "1", "density_t_per_mm3": "t/mm³", "mass_t": "t", "stiffness": "N/mm",
         "factor": "1", "physics_length_scale": "1", "fps": "fps", "damping": "s⁻¹", "gravity_mm_per_s2": "mm/s²",
         "numerical_damping_rhoi": "1", "motion_between_frames": None,
         "mm_per_scene_unit": UNPINNED, "substeps_per_frame": UNPINNED}
# Spec section 3: the only editable values are an existing neo-Hookean tissue's three material values and
# solver.damping.
EDITABLE_TISSUE_FIELDS = {"material.E_mpa", "material.nu", "material.density_t_per_mm3"}
# Legacy defaults the view must show with their real value (spec section 4; scene.py and generate.RHOI).
DEFAULTS = {("units", "physics_length_scale"): 1.0, ("solver", "numerical_damping_rhoi"): 0.0,
            ("solver", "motion_between_frames"): "linear"}


# --- independent readers (standard library only) ------------------------------------------------------------------


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def canonical(value) -> bytes:
    """Spec section 1, encoding C."""
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode("utf-8")


def read_obj(path: Path):
    """Vertices (lists of 3 floats) and 0-based faces in file order, as `asset/coords.py:read_obj` interprets an OBJ:
    `v x y z` lines and `f a/b/c ...` lines (texture and normal indices dropped); everything else ignored."""
    points, faces = [], []
    for line in path.read_text(encoding="utf-8").splitlines():
        words = line.split()
        if words[:1] == ["v"]:
            points.append([float(x) for x in words[1:4]])
        elif words[:1] == ["f"]:
            faces.append([int(x.split("/")[0]) - 1 for x in words[1:]])
    return points, faces


def fingerprint(points, faces) -> str:
    """Spec section 4: ASCII ASRP-REST-1, NUL, u64 vertex count, xyz as little-endian f64 per row (-0.0 as 0.0),
    u64 face count, then per face u64 corner count and u64 row per corner. Nothing sorted."""
    def u(n):
        return struct.pack("<Q", n)

    raw = b"ASRP-REST-1\0" + u(len(points))
    raw += b"".join(struct.pack("<3d", *(x if x else 0.0 for x in p)) for p in points)
    raw += u(len(faces)) + b"".join(u(len(f)) + b"".join(map(u, f)) for f in faces)
    return sha(raw)


def s1_manifest() -> bytes:
    """The S1 manifest exactly as the spec's section 8 judge builds it, with its fixed inventory of four files."""
    def blob(data, purpose, fmt):
        return {"purpose": purpose, "format": fmt, "bytes": len(data), "sha256": sha(data)}

    scene = (S1 / "scene.json").read_bytes()
    files = []
    for name in ("jaw.obj", "skull.obj", "tissue.obj", "tissue_tet.json"):
        purpose, fmt = ("preferred_tet_mesh", "asrp-tetmesh/1") if name.endswith(".json") else ("reference_mesh", "obj")
        files.append({"path": name, "blob": blob((S1 / name).read_bytes(), purpose, fmt)})
    return canonical({"format": "asrp-v1-revision/1", "scene": blob(scene, "scene_declaration", "asrp-scene/1"),
                      "files": files, "entities": entities(json.loads(scene))})


def entities(v1: dict) -> list:
    out = []
    for kind, group in GROUPS:
        for row in v1.get(group) or []:
            oid = f"{kind}.{row['name']}"
            out.append({"id": oid, "kind": kind, "legacy_key": row["name"], "display_name": row["name"],
                        "surface_id": f"surface.{oid}.rest" if kind in ("tissue", "bone") else None})
    return out


def params_in(node, prefix=""):
    """(v1 field dot path, PARAM) for every {value, source} object under node; lists are not entered (in v1 the only
    lists holding parameters are the entity groups, which are walked per owner)."""
    if isinstance(node, dict):
        if "value" in node and "source" in node:
            yield prefix, node
            return
        for k, v in node.items():
            if k != "name":
                yield from params_in(v, f"{prefix}.{k}" if prefix else k)


def expected_parameters(v1: dict) -> list:
    """Every v1 parameter plus the legacy defaults the file leaves out, sorted by (owner_id, field) (spec section 4).
    Each: (owner_id, field, value or DEFAULT marker, source, note or None, editable, declared?)."""
    rows = []
    for kind, group in GROUPS:
        for row in v1.get(group) or []:
            owner = f"{kind}.{row['name']}"
            for field, p in params_in(row):
                editable = kind == "tissue" and field in EDITABLE_TISSUE_FIELDS \
                    and row.get("material", {}).get("model") == "neo-Hookean"
                rows.append((owner, field, p, editable, True))
    top = {k: v for k, v in v1.items() if k not in dict(GROUPS).values() and k not in ("landmarks", "origin")}
    for field, p in params_in(top):
        rows.append(("scene", field, p, field == "solver.damping", True))
    for (section, key), value in DEFAULTS.items():
        if key not in v1[section]:
            rows.append(("scene", f"{section}.{key}", {"value": value, "source": "ours"}, False, False))
    return sorted(rows, key=lambda r: (r[0], r[1]))


def surface_expectation(folder: Path, mesh_path: str) -> dict:
    points, faces = read_obj(folder / mesh_path)
    return {"vertices_mm": points, "faces": faces, "vertex_count": len(points),
            "reference_sha256": fingerprint(points, faces)}


# --- the command line ---------------------------------------------------------------------------------------------


def asrp(*args, cwd: Path) -> subprocess.CompletedProcess:
    """The real entry point, as a subprocess; stdout and stderr kept as bytes (they must be UTF-8)."""
    return subprocess.run([sys.executable, "-m", "asrp_core.cli", *map(str, args)], cwd=cwd, capture_output=True,
                          timeout=300)


def show(proc) -> str:
    return (f"exit {proc.returncode}\nstdout: {proc.stdout.decode('utf-8', 'replace')[:2000]}\n"
            f"stderr: {proc.stderr.decode('utf-8', 'replace')[-2000:]}")


def one_object(stream: bytes) -> dict:
    text = stream.decode("utf-8")
    assert text.endswith("\n") and text.count("\n") == 1, f"expected one JSON object and LF, got {text[:300]!r}"
    value = json.loads(text)
    assert isinstance(value, dict)
    return value


def published(folder: Path, store: Path, cwd: Path) -> dict:
    """SET-UP via ticket 001: import the v1 scene in `folder` into `store`. A failure here is a failure of
    `asrp scene import-v1`, NOT of the scene view this file tests."""
    proc = asrp("scene", "import-v1", folder, "--store", store, cwd=cwd)
    if proc.returncode != 0:
        pytest.fail("SET-UP (ticket 001) failed, not the scene view: `asrp scene import-v1` could not publish the "
                    f"scene the view needs.\n{show(proc)}", pytrace=False)
    try:
        out = one_object(proc.stdout)
        uuid.UUID(out["store_id"])
        assert (store / "scenes" / out["revision"] / "scene.json").is_file()
    except Exception as e:  # noqa: BLE001 - any malformed answer is a set-up failure, reported as such
        pytest.fail(f"SET-UP (ticket 001) failed, not the scene view: import-v1 answered {proc.stdout!r} ({e!r})",
                    pytrace=False)
    return out


def inspect(store: Path, revision: str, cwd: Path, *, expect=None) -> subprocess.CompletedProcess:
    args = ["scene", "inspect", revision, "--store", store]
    if expect is not None:
        args += ["--expect-store-id", expect]
    return asrp(*args, cwd=cwd)


def view_of(store: Path, revision: str, cwd: Path, *, expect=None) -> dict:
    proc = inspect(store, revision, cwd, expect=expect)
    assert proc.returncode == 0, show(proc)
    return one_object(proc.stdout)


def assert_error(proc, code: str, exit_code: int = 1) -> dict:
    """Spec section 2: no success output; stderr exactly one JSON object {code,message,at,expected,actual} and LF."""
    assert proc.returncode == exit_code, show(proc)
    assert proc.stdout == b"", f"an error must not print any (partial) success output: {proc.stdout[:300]!r}"
    err = one_object(proc.stderr)
    assert set(err) == ERROR_KEYS, err
    assert err["code"] == code, err
    return err


def tree(root: Path) -> dict:
    """Every file under root with its SHA-256, and every directory (value None)."""
    return {p.relative_to(root).as_posix(): (sha(p.read_bytes()) if p.is_file() else None) for p in root.rglob("*")}


def flip(path: Path, old: bytes, new: bytes) -> bytes:
    """Replace the one occurrence of `old` with `new` of the same length, so exactly one byte changes."""
    data = path.read_bytes()
    assert data.count(old) == 1 and len(old) == len(new)
    changed = data.replace(old, new)
    assert sum(a != b for a, b in zip(data, changed)) == 1
    os.chmod(path, stat.S_IREAD | stat.S_IWRITE)
    path.write_bytes(changed)
    return changed


# --- checking a view against the source, independently ----------------------------------------------------------


def check_view(view: dict, folder: Path, *, store_id: str, revision: str) -> None:
    """The whole view against the v1 scene.json and its files in `folder`, read in this test."""
    v1 = json.loads((folder / "scene.json").read_bytes())
    assert view["format"] == "asrp-scene-view/1"
    assert view["store_id"] == store_id and view["revision"] == revision
    assert view["source_format"] == "asrp-scene/1"
    assert view["coordinates"] == COORDINATES

    # objects: tissues, bones, anchors, each in v1 order
    drivers = {d["name"] for d in v1["drivers"]}
    want = []
    for kind, group in GROUPS[:3]:
        for row in v1.get(group) or []:
            oid = f"{kind}.{row['name']}"
            driver = row.get("driver")
            want.append({"id": oid, "role": kind, "display_name": row["name"],
                         "surface_ids": [f"surface.{oid}.rest"] if kind != "anchor" else [],
                         "motion": row.get("motion") if kind == "bone" else None,
                         "driver_id": f"driver.{driver}" if driver in drivers else None})
    objects = view["objects"]
    assert [o["id"] for o in objects] == [w["id"] for w in want]
    for o, w in zip(objects, want):
        assert {k: o[k] for k in w} == w
        if w["role"] == "tissue":
            row = next(t for t in v1["soft_tissues"] if f"tissue.{t['name']}" == w["id"])
            raw = (folder / row["tet_mesh"]["path"]).read_bytes()
            tet = json.loads(raw)
            assert isinstance(o["tet"]["kind"], str) and o["tet"]["kind"]
            assert o["tet"]["nodes"] == len(tet["nodes"]) and o["tet"]["tets"] == len(tet["tets"])
            assert o["tet"]["blob_sha256"] == sha(raw)
            assert o["tet"]["content_sha256"] == tet["content_sha256"] == row["tet_mesh"]["content_sha256"]
        else:
            assert o["tet"] is None

    # surfaces: one per tissue and bone, from its own OBJ, rows and faces in source order
    surfaces = {s["id"]: s for s in view["surfaces"]}
    assert len(surfaces) == len(view["surfaces"])
    owners = {f"surface.{kind}.{row['name']}.rest": (f"{kind}.{row['name']}", row["mesh"]["path"])
              for kind, group in GROUPS[:2] for row in v1[group]}
    assert set(surfaces) == set(owners)
    for sid, (oid, mesh) in owners.items():
        s = surfaces[sid]
        assert s["object_id"] == oid and s["role"] == "reference_display"
        exp = surface_expectation(folder, mesh)
        assert s["vertex_count"] == exp["vertex_count"] == len(s["vertices_mm"])
        assert s["vertices_mm"] == exp["vertices_mm"], f"{sid}: vertices differ from the OBJ rows"
        assert s["faces"] == exp["faces"], f"{sid}: faces differ from the OBJ polygons (order, first corner, winding)"
        assert s["reference_sha256"] == exp["reference_sha256"], sid

    check_parameters(view["parameters"], v1)

    # attachments, v1 order; participants = declared rows with w > 0, declaration order
    tissues = {t["name"] for t in v1["soft_tissues"]}
    bones = {b["name"] for b in v1["bones"]}
    kind_of = {**{n: "tissue" for n in tissues}, **{n: "bone" for n in bones},
               **{a["name"]: "anchor" for a in v1.get("anchors") or []}}
    atts = view["attachments"]
    assert [a["id"] for a in atts] == [f"attachment.{a['name']}" for a in v1["attachments"]]
    for a, row in zip(atts, v1["attachments"]):
        target = f"{kind_of[row['to']]}.{row['to']}"
        assert a["display_name"] == row["name"]
        assert a["source_object_id"] == f"tissue.{row['from']}"
        assert a["source_surface_id"] == f"surface.tissue.{row['from']}.rest"
        assert a["target_object_id"] == target
        assert a["target_surface_id"] == (None if kind_of[row["to"]] == "anchor" else f"surface.{target}.rest")
        assert a["kind"] == row["kind"]
        assert a["stiffness"]["value"] == row["stiffness"]["value"]
        assert a["stiffness"]["source"] == row["stiffness"]["source"]
        assert a["participants"] == [[i, w] for i, w in row["weights"] if w > 0], a["id"]

    # drivers, v1 order; blend references become IDs
    assert [d["id"] for d in view["drivers"]] == [f"driver.{d['name']}" for d in v1["drivers"]]
    for d, row in zip(view["drivers"], v1["drivers"]):
        assert d["display_name"] == row["name"]
        if row.get("hinge") is None:
            assert d["hinge"] is None
        else:
            assert d["hinge"]["pivot_mm"] == row["hinge"]["pivot_mm"] and d["hinge"]["axis"] == row["hinge"]["axis"]
        if row.get("blend") is None:
            assert d["blend"] is None
        else:
            assert d["blend"]["of"] == f"driver.{row['blend']['of']}"
            rel = row["blend"].get("relative_to")
            assert d["blend"]["relative_to"] == (None if rel is None else f"driver.{rel}")
        assert d["absent_means_rest"] is bool(row.get("absent_means_rest", False))

    assert view["simplifications"] == list(v1.get("simplifications") or [])
    assert isinstance(view["warnings"], list) and all(isinstance(w, str) for w in view["warnings"])
    if v1.get("landmarks") is None:
        assert view["landmark_groups"] == []


def check_parameters(got: list, v1: dict) -> None:
    want = expected_parameters(v1)
    assert [(p["owner_id"], p["field"]) for p in got] == [(o, f) for o, f, *_ in want], \
        "parameters must list every v1 parameter and the legacy defaults, sorted by owner_id then field"
    for p, (owner, field, param, editable, declared) in zip(got, want):
        where = f"{owner} {field}"
        if declared:  # the declared value, type kept (30 stays an integer, null stays null)
            assert canonical(p["value"]) == canonical(param["value"]), where
            assert p["source"] == param["source"], where
            assert p["note"] == param.get("note") or (p["note"] in (None, "") and "note" not in param), where
        else:  # a legacy default: the value the old rules use, ours, with a note that says it is a default
            assert p["value"] == param["value"] and p["source"] == "ours", where
            assert isinstance(p["note"], str) and p["note"].strip(), where
        unit = UNITS[field.rsplit(".", 1)[-1]]
        if unit is not UNPINNED:
            assert p["unit"] == unit, where
        assert p["editable"] is editable, where


# --- synthetic scenes ---------------------------------------------------------------------------------------------

# A bone OBJ with a triangle, a quad and a pentagon, first corners and winding chosen so that any re-ordering,
# rotation of a polygon or triangulation shows; texture/normal lines and v/vt/vn faces that the reader must skip;
# a -0.0 that the fingerprint must treat as 0.0.
PLATE_OBJ = """# plate: mixed n-gons
v 0.0 0.0 0.0
v 2.0 0.0 0.0
v 2.0 2.0 -0.0
vt 0.5 0.5
vn 0.0 0.0 1.0
v 0.0 2.0 0.0
v 1.0 3.0 0.5
v 3.0 1.0 0.25
f 3 1 2
f 1/1 4/1 5/1 3/1
f 2/1/1 6/1/1 3/1/1 5/1/1 4/1/1
"""
PLATE_POINTS = [[0.0, 0.0, 0.0], [2.0, 0.0, 0.0], [2.0, 2.0, 0.0], [0.0, 2.0, 0.0], [1.0, 3.0, 0.5], [3.0, 1.0, 0.25]]
PLATE_FACES = [[2, 0, 1], [0, 3, 4, 2], [1, 5, 2, 4, 3]]
# The same OBJ with one defect each; the view must never be delivered for any of them (spec section 4: finite
# coordinates, at least three distinct vertices per face, indices in range).
BAD_PLATES = {
    "nan coordinate": PLATE_OBJ.replace("v 1.0 3.0 0.5", "v nan 3.0 0.5"),
    "infinite coordinate": PLATE_OBJ.replace("v 1.0 3.0 0.5", "v 1e999 3.0 0.5"),
    "face index past the last row": PLATE_OBJ.replace("f 3 1 2", "f 3 1 7"),
    "face index zero": PLATE_OBJ.replace("f 3 1 2", "f 3 0 2"),
    "face with a repeated vertex": PLATE_OBJ.replace("f 3 1 2", "f 3 1 3"),
    "face with two corners": PLATE_OBJ.replace("f 3 1 2", "f 3 1"),
}


def rich_scene(folder: Path, *, second_tissue=False, plate_obj=PLATE_OBJ) -> Path:
    """The cube scene (tests/cube_scene.py, one hex: 8 surface rows) made into a v1 scene with
    - the bones "skull" and "plate" sharing one OBJ (plate.obj, the n-gons above);
    - an anchor with no mesh, and a spring attachment to it;
    - two spring attachments tissue -> plate on overlapping rows (row 3 in both), and zero weights that must not
      become participants;
    - landmarks with an asrp-skin/1 binding; drivers with a hinge, an absent_means_rest one and a blend;
    - no physics_length_scale, rhoi or motion_between_frames (legacy defaults), a simplification.
    second_tissue: also a tissue "tissue2" on the same OBJ and tet file, so the landmarks have two possible owners."""
    cs.write(folder, cells=(1, 1, 1), write_k=False)
    (folder / "skull.obj").unlink()
    (folder / "plate.obj").write_text(plate_obj, encoding="ascii", newline="\n")
    plate_sha = sha((folder / "plate.obj").read_bytes())
    v1 = json.loads((folder / "scene.json").read_text(encoding="utf-8"))
    for bone in v1["bones"]:
        bone["mesh"] = {"path": "plate.obj", "sha256": plate_sha}
        bone["source_obj"] = {"file": "plate.obj", "sha256": plate_sha}
    v1["anchors"] = [{"name": "chin_anchor", "driver": cs.DRIVER, "note": "no mesh"}]
    v1["drivers"] += [
        {"name": "base", "hinge": None, "absent_means_rest": True},
        {"name": "follower", "hinge": None,
         "blend": {"of": cs.DRIVER, "factor": {"value": 0.5, "source": "ours"}, "relative_to": "base"}},
    ]

    def spring(k):
        return {"value": k, "source": "ours", "note": "N/mm"}

    v1["attachments"] = [
        {"name": "a_hard", "from": "tissue", "to": "skull", "kind": "hard",
         "stiffness": {"value": None, "source": "ours"}, "weights": [[0, 1.0], [1, 0.0], [2, 1.0]]},
        {"name": "a_spring1", "from": "tissue", "to": "plate", "kind": "spring", "stiffness": spring(2.5),
         "weights": [[5, 0.5], [3, 0.25], [4, 0.0]]},
        {"name": "a_spring2", "from": "tissue", "to": "plate", "kind": "spring", "stiffness": spring(4.0),
         "weights": [[3, 1.0], [6, 0.75]]},
        {"name": "a_anchor", "from": "tissue", "to": "chin_anchor", "kind": "spring", "stiffness": spring(1.5),
         "weights": [[7, 1.0], [6, 0.0]]},
    ]
    rows = len(read_obj(folder / "tissue.obj")[0])
    eye = [1.0, 0.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0, 1.0]
    skin = {"format": "asrp-skin/1", "units": "mm", "axes": "test", "convention": "column vectors, row by row",
            "mesh": "tissue", "names": ["lm_a", "lm_b"], "rest_world": [eye, eye], "bind_pre": [eye, eye],
            "geom": eye, "weights": [[[0, 0.75], [1, 0.25]] for _ in range(rows)]}
    (folder / "skin_mm.json").write_text(json.dumps(skin), encoding="utf-8", newline="\n")
    v1["landmarks"] = {"names": ["lm_a", "lm_b"], "rest_positions_mm": [[1.0, 2.0, 3.0], [4.0, 5.0, 6.0]],
                       "weights": {"path": "skin_mm.json", "sha256": sha((folder / "skin_mm.json").read_bytes())},
                       "note": "two test landmarks"}
    v1["simplifications"] = ["this test scene leaves out the teeth"]
    if second_tissue:
        twin = json.loads(json.dumps(v1["soft_tissues"][0]))
        twin["name"] = "tissue2"
        v1["soft_tissues"].append(twin)
    (folder / "scene.json").write_text(json.dumps(v1, indent=2, ensure_ascii=False) + "\n", encoding="utf-8",
                                       newline="\n")
    return folder


# --- tests --------------------------------------------------------------------------------------------------------


def test_the_helpers_reproduce_the_pinned_s1_constants():
    """Guard: the independent readers here agree with the spec's pinned section-8 constants, and the fingerprint
    really depends on order, first corner and -0.0 handling. If this fails, the spec or a helper is wrong."""
    scene = (S1 / "scene.json").read_bytes()
    assert (len(scene), sha(scene)) == (S1_SCENE_BYTES, S1_SCENE_SHA)
    manifest = s1_manifest()
    assert (len(manifest), sha(manifest)) == (S1_MANIFEST_BYTES, S1_R)
    points, faces = read_obj(S1 / "tissue.obj")
    assert (len(points), len(faces), fingerprint(points, faces)) == (S1_TISSUE_VERTICES, S1_TISSUE_FACES,
                                                                      S1_TISSUE_REFERENCE)
    assert points[:3] == [[0.0, 0.0, 0.0], [5.0, 0.0, 0.0], [10.0, 0.0, 0.0]]  # spec section 8
    tet = (S1 / "tissue_tet.json").read_bytes()
    assert (len(tet), sha(tet), json.loads(tet)["content_sha256"]) == (S1_TET_BYTES, S1_TET_SHA, S1_TET_CONTENT)
    # the fingerprint is order- and corner-sensitive and maps -0.0 to 0.0
    assert fingerprint(points, faces) != fingerprint(points, [f[1:] + f[:1] for f in faces])
    assert fingerprint(points, faces) != fingerprint(points[::-1], faces)
    assert fingerprint([[-0.0, 0.0, 0.0]], [[0, 0, 0]]) == fingerprint([[0.0, 0.0, 0.0]], [[0, 0, 0]])


def test_plate_obj_reads_as_hand_written(tmp_path):
    """Guard for the synthetic OBJ: the independent reader gives the hand-written rows and polygons."""
    (tmp_path / "p.obj").write_text(PLATE_OBJ, encoding="ascii", newline="\n")
    assert read_obj(tmp_path / "p.obj") == (PLATE_POINTS, PLATE_FACES)


@pytest.mark.parametrize("variant", ["one tissue", "two tissues", *sorted(BAD_PLATES)])
def test_the_synthetic_scenes_are_valid_v1(tmp_path, variant):
    """Guard: every synthetic input passes the existing `asrp check`, so a refusal by import-v1 is not caused by a
    broken v1 file, and a bad bone polygon is something only the new boundary can catch (v1 checks only its SHA)."""
    folder = rich_scene(tmp_path / "s", second_tissue=variant == "two tissues",
                        plate_obj=BAD_PLATES.get(variant, PLATE_OBJ))
    proc = asrp("check", folder / "scene.json", cwd=tmp_path)
    assert proc.returncode == 0, show(proc)


def test_s1_view_from_two_stores_matches_the_source_files(tmp_path):
    """Ticket 003 check 1: S1 into two stores; the views differ in U only, carry the pinned R, and every object,
    surface (58 rows, 112 faces, pinned fingerprint), parameter, attachment and driver matches the source files."""
    views = []
    for name in ("store one", "库 二"):
        store = tmp_path / name
        out = published(S1, store, tmp_path)
        store_id = json.loads((store / "store.json").read_bytes())["store_id"]
        assert out["revision"] == S1_R, "SET-UP (ticket 001): S1 did not publish as the pinned R"
        view = view_of(store, S1_R, tmp_path, expect=store_id)
        check_view(view, S1, store_id=store_id, revision=S1_R)
        assert view == view_of(store, S1_R, tmp_path), "without --expect-store-id the view is the same"
        views.append(view)
    a, b = views
    assert a["store_id"] != b["store_id"]
    assert {**a, "store_id": None} == {**b, "store_id": None}
    tissue = next(s for s in a["surfaces"] if s["id"] == "surface.tissue.tissue.rest")
    assert (tissue["vertex_count"], len(tissue["faces"]), tissue["reference_sha256"]) == (
        S1_TISSUE_VERTICES, S1_TISSUE_FACES, S1_TISSUE_REFERENCE)
    assert tissue["vertices_mm"][:3] == [[0.0, 0.0, 0.0], [5.0, 0.0, 0.0], [10.0, 0.0, 0.0]]
    tet = next(o for o in a["objects"] if o["id"] == "tissue.tissue")["tet"]
    assert (tet["blob_sha256"], tet["content_sha256"]) == (S1_TET_SHA, S1_TET_CONTENT)
    jaw = next(o for o in a["objects"] if o["id"] == "bone.jaw")
    assert (jaw["motion"], jaw["driver_id"]) == ("prescribed", "driver.jaw_hinge")


def test_inspect_writes_nothing_and_runs_on_a_read_only_store(tmp_path):
    """Ticket 003 check 1: two calls leave every file and its SHA as it was (no view file, no other change); the
    store's files may all be read-only."""
    store = tmp_path / "store"
    out = published(S1, store, tmp_path)
    before = tree(store)
    files = [p for p in store.rglob("*") if p.is_file()]
    for p in files:
        os.chmod(p, stat.S_IREAD)
    try:
        first = view_of(store, out["revision"], tmp_path, expect=out["store_id"])
        second = view_of(store, out["revision"], tmp_path, expect=out["store_id"])
    finally:
        for p in store.rglob("*"):
            os.chmod(p, stat.S_IREAD | stat.S_IWRITE | (stat.S_IEXEC if p.is_dir() else 0))
    assert first == second
    assert tree(store) == before, "inspect changed the store"


def test_the_view_does_not_need_the_original_scene_folder(tmp_path):
    """Spec section 2/4: the caller may move the source folder away; the view comes from the store alone."""
    source = tmp_path / "源 scene"
    shutil.copytree(S1, source)
    store = tmp_path / "store"
    out = published(source, store, tmp_path)
    shutil.rmtree(source)
    check_view(view_of(store, out["revision"], tmp_path), S1, store_id=out["store_id"], revision=out["revision"])


def test_synthetic_scene_anchor_overlapping_edges_ngons_landmarks_and_defaults(tmp_path):
    """Ticket 003 check 2: zero weights are not participants, two edges from one source keep their own overlapping
    rows (not merged), an anchor target has no surface, mixed n-gons keep order, first corner and winding, a shared
    OBJ gives two surfaces, landmarks get one group, legacy defaults show their real value; units and editable as
    sections 3 and 4."""
    folder = rich_scene(tmp_path / "rich")
    store = tmp_path / "store"
    out = published(folder, store, tmp_path)
    view = view_of(store, out["revision"], tmp_path, expect=out["store_id"])
    check_view(view, folder, store_id=out["store_id"], revision=out["revision"])

    # hand-written expectations for this scene (independent of the general walk above)
    surfaces = {s["id"]: s for s in view["surfaces"]}
    for sid in ("surface.bone.skull.rest", "surface.bone.plate.rest"):
        assert surfaces[sid]["vertices_mm"] == PLATE_POINTS and surfaces[sid]["faces"] == PLATE_FACES
        assert surfaces[sid]["reference_sha256"] == fingerprint(PLATE_POINTS, PLATE_FACES)
    assert surfaces["surface.bone.skull.rest"]["object_id"] == "bone.skull"
    assert surfaces["surface.bone.plate.rest"]["object_id"] == "bone.plate"
    anchor = next(o for o in view["objects"] if o["id"] == "anchor.chin_anchor")
    assert anchor["surface_ids"] == [] and anchor["tet"] is None and anchor["driver_id"] == f"driver.{cs.DRIVER}"
    assert not any(s["object_id"] == "anchor.chin_anchor" for s in view["surfaces"])
    atts = {a["id"]: a for a in view["attachments"]}
    assert len(view["attachments"]) == 4
    assert atts["attachment.a_hard"]["participants"] == [[0, 1.0], [2, 1.0]]
    assert atts["attachment.a_spring1"]["participants"] == [[5, 0.5], [3, 0.25]]
    assert atts["attachment.a_spring2"]["participants"] == [[3, 1.0], [6, 0.75]]
    assert atts["attachment.a_anchor"]["participants"] == [[7, 1.0]]
    assert atts["attachment.a_anchor"]["target_object_id"] == "anchor.chin_anchor"
    assert atts["attachment.a_anchor"]["target_surface_id"] is None
    assert atts["attachment.a_spring1"]["stiffness"]["value"] == 2.5
    assert atts["attachment.a_spring2"]["target_surface_id"] == "surface.bone.plate.rest"
    follower = next(d for d in view["drivers"] if d["id"] == "driver.follower")
    assert follower["blend"]["of"] == f"driver.{cs.DRIVER}" and follower["blend"]["relative_to"] == "driver.base"
    assert next(d for d in view["drivers"] if d["id"] == "driver.base")["absent_means_rest"] is True

    params = {(p["owner_id"], p["field"]): p for p in view["parameters"]}
    assert params["scene", "units.physics_length_scale"]["value"] == 1.0
    assert params["scene", "solver.numerical_damping_rhoi"]["value"] == 0.0
    assert params["scene", "solver.motion_between_frames"]["value"] == "linear"
    assert params["scene", "solver.motion_between_frames"]["unit"] is None
    assert params["attachment.a_spring1", "stiffness"]["unit"] == "N/mm"
    assert params["driver.follower", "blend.factor"]["value"] == 0.5
    assert {k for k, p in params.items() if p["editable"]} == {
        ("tissue.tissue", "material.E_mpa"), ("tissue.tissue", "material.nu"),
        ("tissue.tissue", "material.density_t_per_mm3"), ("scene", "solver.damping")}

    skin = (folder / "skin_mm.json").read_bytes()
    assert len(view["landmark_groups"]) == 1
    group = view["landmark_groups"][0]
    assert group["id"] == "landmarks.tissue.tissue"
    assert group["object_id"] == "tissue.tissue" and group["surface_id"] == "surface.tissue.tissue.rest"
    assert group["names"] == ["lm_a", "lm_b"]
    assert group["rest_positions_mm"] == [[1.0, 2.0, 3.0], [4.0, 5.0, 6.0]]
    assert group["binding_sha256"] == sha(skin)


def test_landmarks_with_two_possible_owners_are_not_assigned(tmp_path):
    """Ticket 003 check 2: with two tissues that could own the landmark binding, no group is made by guessing and the
    view says why."""
    folder = rich_scene(tmp_path / "two", second_tissue=True)
    store = tmp_path / "store"
    out = published(folder, store, tmp_path)
    view = view_of(store, out["revision"], tmp_path)
    check_view(view, folder, store_id=out["store_id"], revision=out["revision"])
    assert view["landmark_groups"] == []
    assert any("landmark" in w.lower() for w in view["warnings"]), view["warnings"]


def test_one_changed_byte_in_the_manifest_is_a_digest_mismatch(tmp_path):
    """Ticket 003 check 3: the manifest's bytes are R; one changed byte (still valid, canonical JSON) must stop
    the view, every call, and the bad bytes stay in place."""
    store = tmp_path / "store"
    out = published(S1, store, tmp_path)
    view_of(store, S1_R, tmp_path)  # a good view first: a cached one must not be served afterwards
    manifest = store / "scenes" / S1_R / "scene.json"
    changed = flip(manifest, b'"display_name":"jaw"', b'"display_name":"jbw"')
    err = assert_error(inspect(store, S1_R, tmp_path, expect=out["store_id"]), "digest_mismatch")
    assert err["expected"] == S1_R and err["actual"] == sha(changed), err
    assert manifest.read_bytes() == changed


# each S1 blob, with a one-byte change that leaves geometry, tet content and JSON validity alone (so only the file
# digest can catch it)
S1_BLOB_EDITS = {
    "scene.json": (b"20 kPa", b"21 kPa"),
    "tissue.obj": (b"# S1 soft", b"# S2 soft"),
    "jaw.obj": (b"# S1 rigid", b"# S2 rigid"),
    "skull.obj": (b"# S1 skull", b"# S2 skull"),
    "tissue_tet.json": (b"Kuhn split", b"Kuhm split"),
}


@pytest.mark.parametrize("name", sorted(S1_BLOB_EDITS))
def test_one_changed_byte_in_a_blob_is_a_digest_mismatch(tmp_path, name):
    """Ticket 003 check 3: one changed byte in any blob of the revision gives digest_mismatch with the blob's
    expected and measured SHA, not a view; the bad bytes stay in place."""
    store = tmp_path / "store"
    out = published(S1, store, tmp_path)
    view_of(store, S1_R, tmp_path)
    digest = sha((S1 / name).read_bytes())
    blob = store / "blobs" / digest
    assert blob.is_file(), f"SET-UP (ticket 001): no blob for {name}"
    changed = flip(blob, *S1_BLOB_EDITS[name])
    err = assert_error(inspect(store, S1_R, tmp_path, expect=out["store_id"]), "digest_mismatch")
    assert err["expected"] == digest and err["actual"] == sha(changed), err
    assert blob.read_bytes() == changed


def test_one_changed_byte_in_a_shared_obj_is_a_digest_mismatch(tmp_path):
    """Ticket 003 check 3: the OBJ that two bones share is one blob; one changed byte in it stops the view."""
    folder = rich_scene(tmp_path / "rich")
    store = tmp_path / "store"
    out = published(folder, store, tmp_path)
    view_of(store, out["revision"], tmp_path)
    digest = sha((folder / "plate.obj").read_bytes())
    blob = store / "blobs" / digest
    assert blob.is_file(), "SET-UP (ticket 001): no blob for the shared plate.obj"
    changed = flip(blob, b"mixed n-gons", b"mixed m-gons")
    err = assert_error(inspect(store, out["revision"], tmp_path), "digest_mismatch")
    assert err["expected"] == digest and err["actual"] == sha(changed), err


@pytest.mark.parametrize("name", ["tissue.obj", "tissue_tet.json"])
def test_a_removed_blob_is_reported_missing(tmp_path, name):
    """Ticket 003 check 3: a blob the revision names but the store no longer has gives `missing`, naming it."""
    store = tmp_path / "store"
    out = published(S1, store, tmp_path)
    digest = sha((S1 / name).read_bytes())
    (store / "blobs" / digest).unlink()
    err = assert_error(inspect(store, S1_R, tmp_path, expect=out["store_id"]), "missing")
    assert digest in json.dumps(err) or name in json.dumps(err, ensure_ascii=False), err


def test_store_identity_is_checked(tmp_path):
    """Ticket 003 check 3 and spec section 2: a wrong U is store_mismatch; an expected U with no store is missing;
    no --store is a usage error (exit 2)."""
    store = tmp_path / "store"
    out = published(S1, store, tmp_path)
    other = str(uuid.uuid4())
    assert other != out["store_id"]
    err = assert_error(inspect(store, S1_R, tmp_path, expect=other), "store_mismatch")
    assert out["store_id"] in json.dumps(err) and other in json.dumps(err), err
    assert_error(inspect(tmp_path / "no store here", S1_R, tmp_path, expect=out["store_id"]), "missing")
    assert not (tmp_path / "no store here").exists(), "inspect must not create a store"
    usage = asrp("scene", "inspect", S1_R, cwd=tmp_path)
    assert usage.returncode == 2 and usage.stdout == b"", show(usage)


# The plate with zeros written three negative ways (rows 1, 2, 3 of 0-based rows; columns y, z, x) and positive zeros
# elsewhere. NEG_ZERO_PLACES lists exactly the (row, column) places that carry a negative zero.
NEG_ZERO_OBJ = """# plate: signed zeros
v 0.0 0.0 0.0
v 2.0 -0.0 0.0
v 2.0 2.0 -0
v -0.000000 2.0 0.0
v 1.0 3.0 0.5
v 3.0 1.0 0.25
f 3 1 2
f 1 4 5 3
f 2 6 3 5 4
"""
POS_ZERO_OBJ = NEG_ZERO_OBJ.replace("-0.000000", "0.0").replace("-0.0", "0.0").replace("-0\n", "0.0\n")
NEG_ZERO_PLACES = {(1, 1), (2, 2), (3, 0)}


def test_negative_zero_obj_reads_as_intended(tmp_path):
    """Guard: the two OBJs differ only in the sign of the three zeros, and the reader sees the signs."""
    (tmp_path / "n.obj").write_text(NEG_ZERO_OBJ, encoding="ascii", newline="\n")
    (tmp_path / "p.obj").write_text(POS_ZERO_OBJ, encoding="ascii", newline="\n")
    neg, faces = read_obj(tmp_path / "n.obj")
    pos, pos_faces = read_obj(tmp_path / "p.obj")
    assert faces == pos_faces and neg == pos  # equal by value ...
    signs = {(r, c) for r, row in enumerate(neg) for c, x in enumerate(row) if math.copysign(1.0, x) < 0}
    assert signs == NEG_ZERO_PLACES  # ... but negative exactly at those places
    assert not any(math.copysign(1.0, x) < 0 for row in pos for x in row)
    assert "-" not in POS_ZERO_OBJ


def test_the_view_keeps_negative_zero_and_only_the_fingerprint_folds_it(tmp_path):
    """Spec section 4 (and section 6 step 3, which compares float32 bits from the view): vertices_mm keeps every
    source number bit for bit, a negative zero included; only reference_sha256 folds -0.0 to 0.0, so it equals the
    fingerprint of the same geometry written with positive zeros."""
    views = {}
    for name, obj in (("neg", NEG_ZERO_OBJ), ("pos", POS_ZERO_OBJ)):
        folder = rich_scene(tmp_path / name, plate_obj=obj)
        store = tmp_path / f"store {name}"
        out = published(folder, store, tmp_path)
        views[name] = view_of(store, out["revision"], tmp_path)
    neg_points, faces = read_obj(tmp_path / "neg" / "plate.obj")
    folded = [[x if x else 0.0 for x in p] for p in neg_points]  # every zero positive
    expected = fingerprint(folded, faces)
    for sid in ("surface.bone.skull.rest", "surface.bone.plate.rest"):
        neg = next(s for s in views["neg"]["surfaces"] if s["id"] == sid)
        pos = next(s for s in views["pos"]["surfaces"] if s["id"] == sid)
        signs = {(r, c) for r, row in enumerate(neg["vertices_mm"]) for c, x in enumerate(row)
                 if struct.pack("<d", x) != struct.pack("<d", abs(x))}
        assert signs == NEG_ZERO_PLACES, f"{sid}: negative zeros in the view at {sorted(signs)}"
        assert [struct.pack("<3d", *p) for p in neg["vertices_mm"]] == [struct.pack("<3d", *p) for p in neg_points]
        assert not any(math.copysign(1.0, x) < 0 for row in pos["vertices_mm"] for x in row)
        assert neg["reference_sha256"] == expected == pos["reference_sha256"], sid


# Faces naming one vertex twice while still having three distinct ones (the second face, 0-based index 1, of the
# plate); Blender's mesh.validate() deletes such a face, so the view must refuse it.
REPEATED_CORNER_PLATES = {
    "adjacent repeat": PLATE_OBJ.replace("f 1/1 4/1 5/1 3/1", "f 1 2 2 3"),
    "separated repeat": PLATE_OBJ.replace("f 1/1 4/1 5/1 3/1", "f 1 2 3 2"),
}


@pytest.mark.parametrize("case", sorted(REPEATED_CORNER_PLATES))
def test_a_face_naming_a_vertex_twice_is_invalid(tmp_path, case):
    """Ruling after the Blender 5.2.1 measurement: a face that names one vertex more than once is refused as
    `invalid` wherever the repeat sits, at import or at inspect; no view, nothing published or changed, and the error
    lets a reader find the face (the OBJ or surface, and the face)."""
    assert REPEATED_CORNER_PLATES[case] != PLATE_OBJ
    folder = rich_scene(tmp_path / "bad", plate_obj=REPEATED_CORNER_PLATES[case])
    assert asrp("check", folder / "scene.json", cwd=tmp_path).returncode == 0  # valid v1: only the new boundary
    store = tmp_path / "store"
    imp = asrp("scene", "import-v1", folder, "--store", store, cwd=tmp_path)
    if imp.returncode == 1:
        err = assert_error(imp, "invalid")
        assert not (store / "scenes").exists() or not any((store / "scenes").iterdir()), "nothing may be published"
    else:
        assert imp.returncode == 0, f"SET-UP (ticket 001) failed, not the scene view:\n{show(imp)}"
        out = one_object(imp.stdout)
        before = tree(store)
        err = assert_error(inspect(store, out["revision"], tmp_path), "invalid")
        assert tree(store) == before, "a refused inspect changed the store"
    where = f"{err['at']} {err['message']}"
    assert any(s in where for s in ("plate.obj", "surface.bone.skull.rest", "surface.bone.plate.rest")), err
    # the face: the word and its number, 0-based (1) or 1-based (2), as a number of its own (not inside a digest)
    assert "face" in where.lower() and re.search(r"(?<![0-9A-Za-z])[12](?![0-9A-Za-z])", where), err


@pytest.mark.parametrize("case", sorted(BAD_PLATES))
def test_bad_geometry_never_reaches_a_view(tmp_path, case):
    """Ticket 003 check 3: a new import with a non-finite point or a bad face is refused at the latest before a view
    is delivered: either import-v1 refuses it, or inspect does; whichever refuses prints no (partial) view."""
    assert BAD_PLATES[case] != PLATE_OBJ
    folder = rich_scene(tmp_path / "bad", plate_obj=BAD_PLATES[case])
    store = tmp_path / "store"
    imp = asrp("scene", "import-v1", folder, "--store", store, cwd=tmp_path)
    if imp.returncode == 1:  # refused at import: allowed, if it is a clean `invalid` with no output
        assert_error(imp, "invalid")
        return
    if imp.returncode != 0:
        pytest.fail(f"SET-UP (ticket 001) failed, not the scene view: import-v1 neither published nor refused the "
                    f"input as data.\n{show(imp)}", pytrace=False)
    out = one_object(imp.stdout)
    assert_error(inspect(store, out["revision"], tmp_path), "invalid")



# --- revisions written by hand (spec sections 1 and 3) ------------------------------------------------------------
# The view is what a host trusts, so it must check a revision on its own, including ones import-v1 would refuse or
# could not make (a renamed entity table). These helpers write blobs and a manifest exactly as spec section 1 lays
# them out; `test_a_hand_written_revision_matches_import` checks them against the real import.


def inventory(v1: dict) -> dict:
    """Logical path -> (purpose, format) for every file the v1 declaration references (spec section 1)."""
    out = {}
    for t in v1["soft_tissues"]:
        out[t["mesh"]["path"]] = ("reference_mesh", "obj")
        out[t["tet_mesh"]["path"]] = ("preferred_tet_mesh", "asrp-tetmesh/1")
    for b in v1["bones"]:
        out[b["mesh"]["path"]] = ("reference_mesh", "obj")
    if v1.get("landmarks"):
        out[v1["landmarks"]["weights"]["path"]] = ("landmark_binding", "asrp-skin/1")
    return out


def hand_revision(store: Path, scene: bytes, files: dict, labels=None) -> str:
    """Write the blobs and the manifest of a revision into an existing store; return R. files: path -> bytes.
    labels: entity id -> display name (default: the legacy key)."""
    v1 = json.loads(scene)
    kinds = inventory(v1)

    def blob(data, purpose, fmt):
        target = store / "blobs" / sha(data)
        if not target.exists():
            target.write_bytes(data)
        return {"purpose": purpose, "format": fmt, "bytes": len(data), "sha256": sha(data)}

    rows = [{"path": p, "blob": blob(files[p], *kinds[p])} for p in sorted(kinds)]
    table = [{**e, "display_name": (labels or {}).get(e["id"], e["display_name"])} for e in entities(v1)]
    manifest = canonical({"format": "asrp-v1-revision/1",
                          "scene": blob(scene, "scene_declaration", "asrp-scene/1"), "files": rows, "entities": table})
    revision = sha(manifest)
    (store / "scenes" / revision).mkdir(parents=True, exist_ok=True)
    (store / "scenes" / revision / "scene.json").write_bytes(manifest)
    return revision


def folder_files(folder: Path) -> dict:
    v1 = json.loads((folder / "scene.json").read_bytes())
    return {p: (folder / p).read_bytes() for p in inventory(v1)}


def test_a_hand_written_revision_matches_import(tmp_path):
    """Guard: the hand writer gives the same R as import-v1 for the same scene, so a test built on it inspects a
    revision of the real shape."""
    folder = rich_scene(tmp_path / "rich")
    store = tmp_path / "store"
    out = published(folder, store, tmp_path)
    before = tree(store)
    assert hand_revision(store, (folder / "scene.json").read_bytes(), folder_files(folder)) == out["revision"]
    assert tree(store) == before


def test_display_names_come_from_the_entity_table(tmp_path):
    """A rename-only revision (same scene blob, other display_name values in the entity table, a Chinese label and
    one label shared by two bones) shows those names on objects, attachments and drivers; every id is unchanged and
    nothing else in the view moves."""
    folder = rich_scene(tmp_path / "rich")
    store = tmp_path / "store"
    out = published(folder, store, tmp_path)
    labels = {"tissue.tissue": "下唇 组织", "bone.skull": "颅骨", "bone.plate": "颅骨", "anchor.chin_anchor": "chin pin",
              "driver.plate_drive": "下颌 驱动", "driver.follower": "follower (half)",
              "attachment.a_spring1": "弹簧 一", "attachment.a_anchor": "to the pin"}
    renamed = hand_revision(store, (folder / "scene.json").read_bytes(), folder_files(folder), labels)
    assert renamed != out["revision"]
    old = view_of(store, out["revision"], tmp_path)
    new = view_of(store, renamed, tmp_path, expect=out["store_id"])
    for section in ("objects", "attachments", "drivers"):
        assert [x["id"] for x in new[section]] == [x["id"] for x in old[section]]
        for x in new[section]:
            legacy = x["id"].split(".", 1)[1]
            assert x["display_name"] == labels.get(x["id"], legacy), x["id"]
        strip = [{k: v for k, v in x.items() if k != "display_name"} for x in new[section]]
        assert strip == [{k: v for k, v in x.items() if k != "display_name"} for x in old[section]]
    assert {k: v for k, v in new.items() if k not in ("revision", "objects", "attachments", "drivers")} == \
        {k: v for k, v in old.items() if k not in ("revision", "objects", "attachments", "drivers")}


def test_unknown_v1_fields_are_named_in_the_warnings(tmp_path):
    """Spec section 1: unknown fields of the original JSON are kept and each gets a warning by its field path; the
    view carries those warnings."""
    folder = rich_scene(tmp_path / "rich")
    v1 = json.loads((folder / "scene.json").read_bytes())
    v1["lab_extra"] = {"keep": True}
    v1["soft_tissues"][0]["colour_hint"] = "pink"
    v1["attachments"][1]["priority_hint"] = 3
    scene = (json.dumps(v1, indent=2) + "\n").encode("utf-8")
    store = tmp_path / "store"
    published(S1, store, tmp_path)  # a store; the revision itself is written by hand
    revision = hand_revision(store, scene, folder_files(folder))
    warnings = view_of(store, revision, tmp_path)["warnings"]
    for parent, key in (("", "lab_extra"), ("soft_tissues", "colour_hint"), ("attachments", "priority_hint")):
        assert any(key in w and parent in w for w in warnings), (key, warnings)
    baseline = view_of(store, hand_revision(store, (folder / "scene.json").read_bytes(), folder_files(folder)),
                       tmp_path)["warnings"]
    assert not any(k in w for w in baseline for k in ("lab_extra", "colour_hint", "priority_hint"))


@pytest.mark.parametrize("row", [8, -1])  # the rich scene's tissue has 8 surface rows (cells 1x1x1)
def test_an_attachment_row_outside_its_source_surface_is_invalid(tmp_path, row):
    """A participant (weight > 0) at row = vertex count, or a negative row, cannot be drawn on the source surface;
    the view refuses the revision as invalid and prints nothing."""
    folder = rich_scene(tmp_path / "rich")
    assert len(read_obj(folder / "tissue.obj")[0]) == 8
    v1 = json.loads((folder / "scene.json").read_bytes())
    v1["attachments"][1]["weights"].append([row, 0.5])
    store = tmp_path / "store"
    published(S1, store, tmp_path)
    revision = hand_revision(store, (json.dumps(v1, indent=2) + "\n").encode("utf-8"), folder_files(folder))
    before = tree(store)
    assert_error(inspect(store, revision, tmp_path), "invalid")
    assert tree(store) == before


@pytest.mark.parametrize("where", ["inside the tet file", "declared by the scene"])
def test_a_tet_content_digest_that_does_not_match_is_a_digest_mismatch(tmp_path, where):
    """Every blob digest is right (the blobs are written as they are), but the tet mesh's content digest, inside the
    tet file or as the scene declares it, is not the digest of its nodes and tets: digest_mismatch, with the
    declared value as expected and the real content digest (pinned for S1) as actual."""
    wrong = "0" * 64
    scene = (S1 / "scene.json").read_bytes()
    files = folder_files(S1)
    if where == "inside the tet file":
        old = files["tissue_tet.json"]
        files["tissue_tet.json"] = old.replace(f'"content_sha256": "{S1_TET_CONTENT}"'.encode(),
                                               f'"content_sha256": "{wrong}"'.encode())
        assert files["tissue_tet.json"] != old
    else:
        assert scene.count(S1_TET_CONTENT.encode()) == 1
        scene = scene.replace(S1_TET_CONTENT.encode(), wrong.encode())
    store = tmp_path / "store"
    published(S1, store, tmp_path)
    revision = hand_revision(store, scene, files)
    err = assert_error(inspect(store, revision, tmp_path), "digest_mismatch")
    assert err["expected"] == wrong and err["actual"] == S1_TET_CONTENT, err


def test_material_fields_are_editable_only_for_neo_hookean(tmp_path):
    """Spec section 3: set_material is limited to an existing neo-Hookean tissue; a tissue with another material
    model lists the same three fields, all with editable false (solver.damping stays editable)."""
    v1 = json.loads((S1 / "scene.json").read_bytes())
    v1["soft_tissues"][0]["material"]["model"] = "Mooney-Rivlin"
    store = tmp_path / "store"
    published(S1, store, tmp_path)
    revision = hand_revision(store, (json.dumps(v1, indent=2) + "\n").encode("utf-8"), folder_files(S1))
    params = {(p["owner_id"], p["field"]): p for p in view_of(store, revision, tmp_path)["parameters"]}
    for field in sorted(EDITABLE_TISSUE_FIELDS):
        assert params["tissue.tissue", field]["editable"] is False, field
    assert {k for k, p in params.items() if p["editable"]} == {("scene", "solver.damping")}
