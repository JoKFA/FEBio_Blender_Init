"""T-57 S2 (heavy tier, resource heavy): the product generator on the lab's 41 soft tissues, both modes, against the S1 reference.

The inputs are the tissues' surfaces as the product reads them from the Ziva capture (`ziva_static`, found by tools/local_paths.py),
cell size from each object's `tet_size_mm`. Where the S1 inputs exist (`spike/cc_lattice/t57/inputs/<geo>.npz`, git-ignored, this
machine only) they are used instead (faster) and must carry the same surface digest. Expected values are
`tests/fixtures/t57/lab_reference_digests.json`: digests and counts only, no lab coordinates (the lab's data never enter the repo).
When the capture is absent every test here skips with NOT VERIFIED. One tissue: `-k zGeo36`. After S3, the fallback path imports the
bundle with a generating `import-bundle`, which doubles the cost (the import itself generates every tissue).
"""

import json
import subprocess
import sys

import local_paths
import numpy as np
import pytest
import t57_support as s

pytest.importorskip("asrp_core.tetgen")
from asrp_core import scene_view, tetgen, tetmesh  # noqa: E402

TABLE = s.lab_table()
GEOS = sorted((g for g in TABLE if g.startswith("zGeo")), key=lambda g: int(g[4:]))
REPO = s.FIXTURES.parents[2]
SPIKE_INPUTS = REPO / "spike" / "cc_lattice" / "t57" / "inputs"


def test_the_fixture_lists_all_41_tissues_with_both_modes():
    assert len(GEOS) == 41
    for g in GEOS:
        row = TABLE[g]
        assert {"split", "welded"} <= set(row) and row["vertex_count"] > 0 and row["face_count"] > 0
        assert row["split"]["tets"] > 0 and row["welded"]["tets"] > 0 and len(row["surface_reference_sha256"]) == 64


@pytest.fixture(scope="module")
def inputs(tmp_path_factory):
    """geo -> (V, flat, offsets, cell_mm). Skips when neither the S1 inputs nor the capture is on this machine."""
    if SPIKE_INPUTS.is_dir() and len(list(SPIKE_INPUTS.glob("zGeo*.npz"))) == 41:
        out = {}
        for g in GEOS:
            z = np.load(SPIKE_INPUTS / f"{g}.npz")
            out[g] = (np.array(z["V"], np.float64), np.array(z["flat"], np.int64), np.array(z["offsets"], np.int64), float(z["cell_mm"]))
        return out
    trip = local_paths.ziva_trip()
    if trip is None or not (trip / "ziva_static").is_dir():
        pytest.skip("NOT VERIFIED: the Ziva trip's ziva_static capture is not on this machine; " + local_paths.HOW_TO_SET)
    import t45_bundle as t

    from asrp_core import revision_store, scene_v2

    store = tmp_path_factory.mktemp("lab") / "store"
    revision = t.bundle_import(trip / "ziva_static", store)["revision"]
    man = revision_store.read_manifest(store, revision)
    ids = {v: k.split("/", 1)[1] for k, v in man["source_to_id"].items() if k.startswith("object/")}
    surfaces = {sf["id"]: sf for sf in man["surfaces"]}
    out = {}
    raw = {n: t.load(trip / "ziva_static" / f"ziva_{n}.json") for n in ("attributes", "maps", "meshes")}
    tet_size = {}  # source geo -> tetSize, from the zTet nodes' wiring in the raw files (as the S1 inputs were made)
    for name, row in raw["attributes"].items():
        if row["type"] == "zTet":
            for source, dest in raw["maps"][name]["connections"]["in"]:
                if dest.endswith(".iGeo"):
                    tet_size[source.split(".")[0]] = row["attributes"]["tetSize"]
    for o in (o for o in man["objects"] if o["role"] == "tissue"):
        sf = surfaces[o["surface_id"]]
        mesh = scene_v2.read_surface(store, sf, revision_store._read_blob(store, sf["mesh"]))
        faces = mesh["faces"]
        size = tet_size[raw["meshes"]["geos"][ids[o["id"]]]["body"]] * t.SCALE  # the product's own `tet_size_mm` field is not filled
        out[ids[o["id"]]] = (np.asarray(mesh["vertices_mm"], np.float64), np.array([i for f in faces for i in f], np.int64),
                             np.cumsum([0] + [len(f) for f in faces]).astype(np.int64), float(size))
    return out


@pytest.mark.parametrize("mode", ["split", "welded"])
@pytest.mark.parametrize("geo", GEOS)
def test_the_tissue_reproduces_the_reference_arrays_bit_for_bit(inputs, geo, mode):
    V, flat, off, cell = inputs[geo]
    row = TABLE[geo]
    # the input is the one the reference ran on: same rows, polygons and cell size
    assert scene_view.reference_sha256(V, s.faces_of(flat, off)) == row["surface_reference_sha256"], "input differs from S1's"
    assert (len(V), len(off) - 1) == (row["vertex_count"], row["face_count"])
    assert cell == row["cell_mm"]
    mesh = tetgen.generate(V, flat, off, cell, s.MODES[mode])
    want = row[mode]
    got = s.array_digests(mesh)
    for key in ("content_sha256", "ownership_sha256", "tip_sha256", "tets", "nodes", "tip_tets"):
        assert got[key] == want[key], key
    assert mesh.meta["params"]["fine_halvings"] == want["fine_halvings"]
    assert mesh.meta["source"]["surface_reference_sha256"] == row["surface_reference_sha256"]
    # independent of the digests: every row sits where the surface has it, and the document reads back unchanged
    assert np.abs(s.rest_rows(mesh) - V).max() <= 1e-9
    assert s.tet_volumes(mesh.nodes, mesh.tets).min() > 0
    blob = tetmesh.dumps_generated(mesh)
    assert tetmesh.dumps_generated(tetmesh.loads_generated(blob)) == blob
    assert json.loads(blob)["content_sha256"] == want["content_sha256"]


def test_the_entry_point_under_test_is_the_one_the_cli_will_use():
    """Cheap guard that this file's `tetgen.generate` is the product function and not a stand-in (a stub that returned fixed arrays
    would pass the digest tests only by being the reference; here it must come from src/)."""
    assert tetgen.__file__.replace("\\", "/").endswith("src/asrp_core/tetgen.py")
    assert subprocess.run([sys.executable, "-c", "import asrp_core.tetgen"], capture_output=True).returncode == 0
