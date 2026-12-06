"""T-45 against the real full-face capture and the lab's lips (heavy; skipped with NOT VERIFIED when the data is absent).

The capture is the folder `ziva_static` of the Ziva trip (tools/local_paths.py); the lips come from data/lab_export through
`asrp import-asset` into a temp folder. Counts are the ones tests/test_lab_facts.py reads from the raw files, plus the one
the card adds (one bodyless reference geo), each also derived below from the raw files read directly. No lab value is
copied into this file. Expected values never come from the product's output.
"""

import json
import shutil
import time
from pathlib import Path

import c02_support as c
import local_paths
import pytest
import t45_bundle as t

LAB_EXPORT = c.REPO / "data" / "lab_export"
ORBICULARIS = LAB_EXPORT / "mesh_middleres_OrbicularisOris.obj"
COUNTS = {"anchor": 0, "attachments": 140, "bone": 10, "fibers": 18, "gradient_attachments": 49, "reference_only": 1,
          "skin": 2, "tissue": 41}


def missing(what: str):
    pytest.skip(f"NOT VERIFIED: {what} is not on this machine; " + local_paths.HOW_TO_SET)


@pytest.fixture(scope="module")
def real(tmp_path_factory):
    trip = local_paths.ziva_trip()
    if trip is None or not (trip / "ziva_static").is_dir():
        missing("the Ziva trip's ziva_static capture")
    bundle = trip / "ziva_static"
    store = tmp_path_factory.mktemp("real") / "store"
    out = t.bundle_import(bundle, store)
    raw = {n: t.load(bundle / f"ziva_{n}.json") for n in ("attributes", "maps", "meshes")}
    return bundle, store, out["revision"], raw


def read_obj(path: Path):
    """Vertex rows and 0-based face corners, in file order."""
    rows, faces = [], []
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.startswith("v "):
            rows.append([float(x) for x in line.split()[1:4]])
        elif line.startswith("f "):
            faces.append([int(x.split("/")[0]) - 1 for x in line.split()[1:]])
    return rows, faces


def source_vertices(raw, edge: str) -> int:
    """The vertex count of an attachment's source geo, from the wiring in the raw files."""
    (source,) = [s.split(".")[0] for s, d in raw["maps"][edge]["connections"]["in"] if d.endswith(".iGeo1")]
    return raw["meshes"]["geos"][source]["vertices"]


def test_the_whole_face_imports_and_inspects_with_the_cards_counts(real):
    bundle, store, revision, raw = real
    start = time.perf_counter()
    proc = t.inspect(store, revision)
    seconds, v = time.perf_counter() - start, c.ok(proc)
    print(f"\nwhole-face inspect: {seconds:.2f} s wall (process start to exit), {len(proc.stdout.encode())} bytes on stdout")
    assert v["counts"] == COUNTS
    geos = raw["meshes"]["geos"]
    assert sum(1 for g in geos.values() if g["body"] is None) == COUNTS["reference_only"], "derived from the raw files"
    edges = [n for n, row in raw["attributes"].items() if row["type"] == "zAttachment"]
    gradients = sum(t.adopt(raw["maps"][e]["weight_maps"].get("0"), source_vertices(raw, e))["gradient"] for e in edges)
    assert (len(edges), gradients) == (COUNTS["attachments"], COUNTS["gradient_attachments"])
    assert len(v["fibers"]) == 18 and all("source_only" in f["handling"] for f in v["fibers"])
    assert sum(a["gradient"] for a in v["attachments"]) == 49
    assert [o for o in v["objects"] if o["role"] == "reference_only"] and "vertices_mm" not in proc.stdout
    assert t.assert_fixed_handling(v) > 0


def test_the_imported_lip_muscle_surface_matches_the_earlier_maya_export(real):
    bundle, store, revision, raw = real
    if not ORBICULARIS.is_file():
        missing("data/lab_export/mesh_middleres_OrbicularisOris.obj")
    (geo,) = [g for g, row in raw["meshes"]["geos"].items() if row["scene_mesh"] == "middleres_OrbicularisOris"][:1]
    raw_rows, raw_faces = read_obj(bundle / "ziva_meshes" / raw["meshes"]["geos"][geo]["file"])
    old_rows, _ = read_obj(ORBICULARIS)
    if len(raw_rows) != len(old_rows):  # decided from the two originals, not from the product
        missing("a vertex count in the earlier export that agrees with the capture's")
    m = t.manifest(store, revision)
    surface = next(s for s in m["surfaces"] if s["id"] == m["source_to_id"][f"surface/{geo}"])
    mesh = t.load(store / "blobs" / surface["mesh"]["sha256"])
    assert len(mesh["vertices_mm"]) == len(old_rows) == surface["vertex_count"], "no vertex dropped"
    want = [[x * 0.962, -z * 0.962, y * 0.962] for x, y, z in old_rows]  # (x, -z, y) * 0.962, ADR-31, in file order
    assert max(abs(a - b) for row, ref in zip(mesh["vertices_mm"], want) for a, b in zip(row, ref)) < 1e-4
    assert mesh["faces"] == raw_faces, "face corners in the capture's order"


def test_the_edge_query_returns_the_bundles_own_arrays_for_a_gradient_edge_and_an_empty_one(real, tmp_path):
    """The real gradient tables list every vertex in file order, so the sparse, reordered case is synthetic only."""
    bundle, store, revision, raw = real
    edges = [n for n, row in raw["attributes"].items() if row["type"] == "zAttachment"]
    tables = {n: raw["maps"][n]["weight_maps"].get("0") for n in edges}
    sparse = next(n for n, tb in tables.items() if t.adopt(tb, source_vertices(raw, n))["gradient"])
    empty = next(n for n, tb in tables.items() if tb is not None and not tb["indices"])
    v = t.view(store, revision)
    moved = tmp_path / "moved"
    shutil.copytree(bundle, moved)
    for name, where in ((sparse, bundle), (empty, bundle), (sparse, moved)):
        got = t.edge_query(store, revision, t.edge_id(v, name), where)
        assert got["raw"]["source_weights"] == tables[name], name
        assert got["adopted"]["source_weights"] == t.adopt(tables[name], source_vertices(raw, name))["dense"], name
        assert got["raw"]["attributes"] == raw["attributes"][name]["attributes"]
        assert t.assert_fixed_handling(got["edge"]) > 0


def test_the_23_empty_weight_tables_all_weigh_every_source_vertex(real):
    """Each empty table (raw ziva_maps.json) has default 1.0, so positive_count is the raw source vertex count."""
    bundle, store, revision, raw = real
    m = t.manifest(store, revision)
    empty = [n for n, row in raw["maps"].items() if row["type"] == "zAttachment"
             and (row["weight_maps"].get("0") or {"indices": [0]})["indices"] == []]
    assert len(empty) == 23 and {raw["maps"][n]["weight_maps"]["0"]["default"] for n in empty} == {1.0}
    sw = {a["id"]: a["source_weights"] for a in m["attachments"]}
    for name in empty:
        got = sw[m["source_to_id"][f"attachment/{name}"]]
        assert (got["status"], got["positive_count"]) == ("empty_sparse", source_vertices(raw, name)), name


@pytest.fixture(scope="module", params=["ours", "ziva-soft"])
def lips(request, tmp_path_factory):
    if not ORBICULARIS.is_file():
        missing("data/lab_export")
    folder = tmp_path_factory.mktemp(request.param.replace("-", "_")) / "scene"
    more = ["--attachments", request.param] if request.param == "ziva-soft" else []
    proc = c.cli("import-asset", LAB_EXPORT, folder, *more)
    assert proc.returncode == 0, proc.stderr
    return request.param, folder


def test_both_lips_migrate_with_their_order_tet_and_four_attachments(lips, tmp_path):
    name, folder = lips
    store = tmp_path / "store"
    out = c.imported(c.cli("scene", "migrate-v1", folder, "--store", store))
    t.check_migration(folder, store, out["revision"])
    v1 = json.loads(Path(folder, "scene.json").read_bytes())
    assert any("tet_mesh" in r for r in v1["soft_tissues"]), "the preferred tet is checked, not skipped"
    kinds = sorted(a["fields"]["kind"]["value"] for a in t.manifest(store, out["revision"])["attachments"])
    assert kinds == (["hard", "spring", "spring", "spring"] if name == "ours" else ["spring"] * 4)
