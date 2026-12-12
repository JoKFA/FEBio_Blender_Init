"""Independent writer and readers for the T-45 tests (card T-45: `import-bundle`, `scene migrate-v1`, v2 inspect).

Nothing here imports asrp_core. The writer follows the real exporter's file shapes (tools/ziva_machine_export.py) and the
interface draft's minimal fixture; `Bundle.minimal` writes that fixture byte for byte, and its two pins below
(origin digest, reference fingerprints) are the draft's own, so a wrong writer fails `test_t45_bundle_helper`.
Expected adoption values come from `adopt` (the draft's rules, section 4), never from the product.
"""

import contextlib
import hashlib
import json
import struct
import subprocess
import sys
import time
from pathlib import Path

import c02_support as c

# The draft's fixed handling table, in table order (a `handling` list must be a nonempty, repeat-free subsequence).
TABLE = ("copied", "unit_converted", "asrp_setting", "legacy_exact", "filled_default", "empty_sparse", "not_exported",
         "unreadable", "not_applicable", "uninterpreted_map_slots", "unsupported_sliding", "unsupported_vertex_id",
         "unsupported_no_offset", "unsupported_material_layers", "source_only", "missing_body",
         "missing_fiber_direction")
MINIMAL_ORIGIN = "abcd52df3d295a529877f51d0f698edbf89f85df538caa051c2e7e1f75666efc"
MINIMAL_REFERENCE = {"zGeoSkin": "63b2c8b5f3970b05bd312adc3cd793cccea1ea2044c9ca9115146e69eea6a467",
                     "zGeoBone": "3aef4789029c1c3b543d453d3a945ff93bbdb4a512b6fc964e2799590c323898"}
SCALE = 0.962  # the demo preset, ADR-31: (x, y, z) -> (x, -z, y) * 0.962
MAP = {"default": 1.0, "indices": [2, 1], "values": [0.5, 0.0]}  # the draft fixture's reordered, defaulted map
MODES = {"bone": "zBone", "cloth": "zCloth", "tissue": "zTissue"}
MATERIAL = {"youngsModulus": 12.0, "youngsModulusExp": 3, "poissonsRatio": 0.4, "massDensity": 1060.0}
ATTACHMENT = {"attachmentMode__label": "fixed", "correspondence__label": "worldSpace", "damping": 0.01, "envelope": 1.0,
              "isHard": False, "maintainOffset": True, "stiffness": 1.0, "stiffnessExp": 8}


def save(path, data) -> None:
    Path(path).write_bytes(json.dumps(data, sort_keys=True, separators=(",", ":")).encode("utf-8"))


def load(path):
    return json.loads(Path(path).read_bytes())


def reference_sha256(rows, faces) -> str:
    """Draft section 2 / T-44 section 4: ASRP-REST-1 over the mm Z-up points; -0.0 counts as 0.0; nothing is sorted."""
    return rest_sha256([(x * SCALE, -(z * SCALE), y * SCALE) for x, y, z in rows], faces)


def rest_sha256(points, faces) -> str:
    digest = hashlib.sha256(b"ASRP-REST-1\0" + struct.pack("<Q", len(points)))
    for p in points:
        digest.update(struct.pack("<3d", *(x + 0.0 for x in p)))
    digest.update(struct.pack("<Q", len(faces)))
    for face in faces:
        digest.update(struct.pack(f"<{len(face) + 1}Q", len(face), *face))
    return digest.hexdigest()


def origin_digest(root: Path) -> str:
    """Draft section 4: sha256 of `path TAB sha256 LF` over the seal's entries, sorted by path."""
    files = load(Path(root) / "seal.json")["files"]
    return c.sha("".join(f"{p}\t{files[p]['sha256']}\n" for p in sorted(files)).encode("utf-8"))


def closed_box(z=0.0, size=8.0, n=2):
    """A closed solid for a soft tissue: a box of `size` scene units cut into n x n quads per face (two outward
    triangles each), turned slightly so no grid plane of the mesh generator lies in a face. (rows, faces)."""
    import math
    rows, index = [], {}

    def row(p):
        key = tuple(round(c, 9) for c in p)
        if key not in index:
            index[key] = len(rows)
            rows.append(p)
        return index[key]

    ca, sa, cb, sb = math.cos(0.11), math.sin(0.11), math.cos(0.07), math.sin(0.07)

    def at(axis, side, a, b):
        p = [0.0, 0.0, 0.0]
        p[axis], p[(axis + 1) % 3], p[(axis + 2) % 3] = size * side, size * a / n, size * b / n
        return row(p)

    faces = []
    for axis in range(3):
        for side in (0, 1):
            for i in range(n):
                for j in range(n):
                    q = [at(axis, side, i, j), at(axis, side, i + 1, j), at(axis, side, i + 1, j + 1), at(axis, side, i, j + 1)]
                    q = q[::-1] if side == 0 else q
                    faces += [[q[0], q[1], q[2]], [q[0], q[2], q[3]]]
    turned = []
    for x, y, w in rows:  # Rz(0.11) then Ry(0.07), then a fixed offset
        x, y = ca * x - sa * y, sa * x + ca * y
        x, w = cb * x + sb * w, -sb * x + cb * w
        turned.append((x + 0.31, y + 0.17, w + 0.23 + z))
    return turned, faces


def adopt(table, vertices: int) -> dict:
    """What is adopted from one raw weight table (None = no slot 0), for a source with `vertices` rows.

    Unlisted vertices take `default`, so an empty table is a dense list of `default`, not "nothing": the exporter says so
    (tools/ziva_machine_export.py `weight_maps`, docstring "Vertices that are not listed take the default", and the
    `implicit_default: True` row it writes for an element-less weightList, lines 480-503) and docs/03-asset.md 1.2
    (unlisted elements default 1.0)."""
    if table is None:
        return dict(status="not_exported", handling=["not_exported"], dense=None, listed=0, defaulted=0, positive=0,
                    gradient=False, participants=[])
    dense = [table["default"]] * vertices
    for i, w in zip(table["indices"], table["values"]):
        dense[i] = w
    listed = len(table["indices"])
    positive = [[i, w] for i, w in enumerate(dense) if w > 0]
    empty = not listed
    handling = ["filled_default", "empty_sparse"] if empty else ["filled_default" if listed < vertices else "copied"]
    return dict(status="empty_sparse" if empty else "present", handling=handling, dense=dense, listed=listed,
                defaulted=vertices - listed, positive=len(positive), gradient=any(0 < w < 1 for w in dense),
                participants=positive)


class Bundle:
    """A synthetic static capture on disk. Build with geo/fiber/attach, then `write()`; corrupt with `edit()`."""

    def __init__(self, root, plug: str = "Geo", verts: int = 3):
        self.root, self.plug, self.verts = Path(root), plug, verts
        self.attrs, self.maps, self.geos, self.shapes, self.mat_of = {}, {}, {}, {}, {}
        self.report = {"format": "asrp-ziva-capture/2", "stage": "static", "linear_unit": "cm"}

    @classmethod
    def minimal(cls, root) -> "Bundle":
        """The interface draft's section 4 fixture, byte for byte."""
        b = cls(root, plug="Go")
        b.geo("zGeoSkin", "cloth", "zCloth1", mat="zMat", z=0)
        b.geo("zGeoBone", "bone", "zBone1", z=1)
        b.attach("zAttach1", "zGeoSkin", "zGeoBone", dict(MAP))
        return b.write()

    def node(self, name, kind, attributes=None, weight_maps=None):
        self.attrs[name] = {"type": kind, "attributes": attributes or {}}
        self.maps[name] = {"type": kind, "connections": {"in": [], "out": []}, "weight_maps": weight_maps or {}}

    def wire(self, src, dst, port):
        plug = [f"{src}.o{self.plug}", f"{dst}.{port}"]
        self.maps[src]["connections"]["out"].append(plug)
        self.maps[dst]["connections"]["in"].append(plug)

    def geo(self, name, mode, body, z=0, mat=None, like=None, tet=4.2, shape=None):
        """A geo, its OBJ and (when `body` is a node name) its body; soft bodies also get a tet (tissue) and a material.
        `like` copies another geo's rows and faces (a second geo of identical shape under another name). A tissue is a
        closed box (`closed_box`) unless `shape` = (rows, faces) is given; its `tetSize` is `tet` (None leaves it out)."""
        n = self.verts
        rows = [(0, 0, z), (1, 0, z), (0, 1, z)] + [(i, i % 7, z) for i in range(3, n)]
        flat = (rows, [[i, i + 1, i + 2] for i in range(n - 2)])
        self.shapes[name] = self.shapes[like] if like else shape or (closed_box(z) if mode == "tissue" else flat)
        rows, faces = self.shapes[name]
        self.node(name, "zGeo", {"mode__label": mode})
        self.geos[name] = dict(file=f"{name}.obj", body=body, body_type=MODES[mode] if body else None, scene_mesh=None,
                               vertices=len(rows), faces=len(faces))
        if body is None:
            return
        self.node(body, MODES[mode], {"material__label": "BaraffWitkinZiva" if mode == "cloth" else "StVK"}
                  if mode != "bone" else {})
        self.wire(name, body, f"i{self.plug}")
        if mode == "bone":
            return
        mat = mat or f"zMat_{body}"
        self.mat_of[body] = mat
        self.node(mat, "zMaterial", dict(MATERIAL))
        if mode == "tissue":
            self.node(f"zTet_{body}", "zTet", {} if tet is None else {"tetSize": tet})
            self.wire(body, f"zTet_{body}", "iGeo")
            self.wire(f"zTet_{body}", mat, "iGeo")
        else:
            self.wire(body, mat, "iGeo")

    def stack_material(self, name, after):
        """A second zMaterial fed by an existing one: a body with two material layers."""
        self.node(name, "zMaterial", dict(MATERIAL))
        self.wire(after, name, "iGeo")

    def fiber(self, name, body):
        self.node(name, "zFiber", {}, {"0": {"default": 0.0, "indices": [], "values": []}})
        self.wire(self.mat_of[body], name, "iGeo")

    def attach(self, name, source, target, weights=MAP, **attributes):
        self.node(name, "zAttachment", {**ATTACHMENT, **attributes}, {} if weights is None else {"0": weights})
        self.wire(source, name, "iGeo1")
        self.wire(target, name, "iGeo2")

    def write(self) -> "Bundle":
        (self.root / "ziva_meshes").mkdir(parents=True, exist_ok=True)
        for g, (rows, faces) in self.shapes.items():
            text = "".join(f"v {x} {y} {z}\n" for x, y, z in rows) + "".join(
                "f " + " ".join(str(i + 1) for i in f) + "\n" for f in faces)
            (self.root / "ziva_meshes" / f"{g}.obj").write_bytes(text.encode("ascii"))
        save(self.root / "ziva_attributes.json", self.attrs)
        save(self.root / "ziva_maps.json", self.maps)
        save(self.root / "ziva_meshes.json", {"frame": 0, "geos": self.geos})
        save(self.root / "session_report.json", self.report)
        return self.reseal()

    def reseal(self) -> "Bundle":
        files = {}
        for p in sorted(self.root.rglob("*")):
            rel = p.relative_to(self.root).as_posix()
            if p.is_file() and rel != "seal.json":
                files[rel] = {"bytes": p.stat().st_size, "sha256": c.sha(p.read_bytes())}
        save(self.root / "seal.json", {"files": files})
        return self

    def edit(self, name, change=None, raw=None, seal=True) -> "Bundle":
        """Corrupt one file: `change(json_value)` mutates it, or `raw=(old, new)` replaces text once. Refreshes the seal
        unless `seal` is false (then the file no longer matches its seal entry)."""
        path = self.root / name
        if raw:
            data = path.read_bytes()
            assert raw[0] in data, f"{raw[0]!r} not in {name}"
            path.write_bytes(data.replace(raw[0], raw[1], 1))
        else:
            value = load(path)
            change(value)
            save(path, value)
        return self.reseal() if seal else self

    def table(self, edge):
        return self.maps[edge]["weight_maps"].get("0")


# --- the command line ---------------------------------------------------------------------------------------------


def _root(bundle):
    # pathlib.Path has its own `.root` (the drive separator), so test the type, not the attribute
    return bundle.root if isinstance(bundle, Bundle) else bundle


def bundle_import(bundle, store, *more):
    return c.imported(c.cli("import-bundle", _root(bundle), "--store", store, *more))


def inspect(store, revision, *more):
    return c.cli("scene", "inspect", revision, "--store", store, *more)


def view(store, revision) -> dict:
    return c.ok(inspect(store, revision))


def edge_query(store, revision, edge_id, bundle) -> dict:
    return c.ok(inspect(store, revision, "--edge", edge_id, "--bundle", _root(bundle)))


def edge_id(v: dict, display_name: str) -> str:
    return next(a["id"] for a in v["attachments"] if a["display_name"] == display_name)


def manifest(store, revision) -> dict:
    return load(Path(store) / "scenes" / revision / "scene.json")


def hand_edit(store, revision, change) -> str:
    """Publish a modified copy of a v2 manifest under its own R (blobs stay), as the draft says to test schema checks."""
    m = manifest(store, revision)
    change(m)
    data = c.canonical(m)
    (Path(store) / "scenes" / c.sha(data)).mkdir()
    (Path(store) / "scenes" / c.sha(data) / "scene.json").write_bytes(data)
    return c.sha(data)


def handling_lists(node):
    """Every `handling` value anywhere in a JSON value."""
    if isinstance(node, dict):
        for key, value in node.items():
            if key == "handling":
                yield value
            else:
                yield from handling_lists(value)
    elif isinstance(node, list):
        for value in node:
            yield from handling_lists(value)


def assert_fixed_handling(value) -> int:
    n = 0
    for h in handling_lists(value):
        n += 1
        assert h and len(set(h)) == len(h) and all(x in TABLE for x in h), h
        assert [TABLE.index(x) for x in h] == sorted(TABLE.index(x) for x in h), f"not in table order: {h}"
    return n


def check_migration(folder: Path, store, revision: str) -> None:
    """A migrated v1 folder against its own scene.json read directly: object order, preferred tet, and for every
    attachment its kind, endpoints, stiffness and original pair order (the last through the edge query)."""
    v1 = load(Path(folder) / "scene.json")
    m, v = manifest(store, revision), view(store, revision)
    rows = [(r, role) for g, role in (("soft_tissues", "tissue"), ("bones", "bone"), ("anchors", "anchor"))
            for r in v1.get(g) or []]
    assert [(o["display_name"], o["role"]) for o in m["objects"]] == [(r["name"], role) for r, role in rows]
    assert [o["display_name"] for o in v["objects"]] == [r["name"] for r, _ in rows]
    for o, (r, _) in zip(m["objects"], rows):
        if "tet_mesh" in r:
            assert o["preferred_tet"]["content_sha256"] == r["tet_mesh"]["content_sha256"]
    wanted = [{"id": m["source_to_id"][f"material/soft_tissues/{r['name']}"], "model": r["material"]["model"]}
              for r in v1["soft_tissues"]]
    assert v["materials"] == wanted, "one row per material, the model as the v1 scene.json wrote it"
    assert all(i in {x["id"] for x in v["materials"]} for o in v["objects"] for i in o["material_ids"])
    name = {o["id"]: o["display_name"] for o in m["objects"]}
    owner = {s["id"]: name[s["object_id"]] for s in m["surfaces"]}
    assert [a["display_name"] for a in m["attachments"]] == [a["name"] for a in v1["attachments"]]
    for a, old in zip(m["attachments"], v1["attachments"]):
        assert a["fields"]["kind"]["value"] == old["kind"]
        assert (owner[a["source_surface_id"]], name[a["target_object_id"]]) == (old["from"], old["to"])
        assert a["fields"]["stiffness_n_per_mm"]["value"] == old["stiffness"]["value"]
        got = edge_query(store, revision, a["id"], folder)
        assert got["raw"]["source_weights"] == old["weights"], "the original pairs, in the original order"
        assert got["adopted"]["participants"] == [p for p in old["weights"] if p[1] > 0]


@contextlib.contextmanager
def held_writer(tmp_path, *args):
    """Run `asrp <args>` in a child that stops at the draft's seam `revision_store._install_scene` (the writer lock is
    held, nothing is installed yet) and tell us when it is there. The caller kills it or lets the block end."""
    code = ("import sys, time\nfrom pathlib import Path\nfrom asrp_core import cli, revision_store\n"
            "real = revision_store._install_scene\n"
            "def held(staged, target):\n    Path(sys.argv[1]).write_text('ready')\n    time.sleep(3600)\n"
            "    real(staged, target)\n"
            "revision_store._install_scene = held\nraise SystemExit(cli.main(sys.argv[2:]))\n")
    ready = Path(tmp_path) / "ready"
    child = subprocess.Popen([sys.executable, "-B", "-c", code, str(ready), *map(str, args)], cwd=c.REPO, env=c.env(),
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        deadline = time.time() + 60
        while not ready.exists():
            assert child.poll() is None, "the writer exited before it reached the install seam"
            assert time.time() < deadline, "the writer never reached the install seam"
            time.sleep(0.05)
        yield child
    finally:
        child.kill()
        child.wait()
