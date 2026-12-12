"""T-57 S2 (heavy tier): the product generator against the S1 reference on the synthetic shapes.

Expected values: `tests/fixtures/t57/synth_expected.json`, written from the S1 reference runs
(`spike/cc_lattice/t57/synth_runs/ref_{split,welded}/digests.json` and `stats_*.json`; REPORT.md section 5 defines the digests).
The shapes are `tests/fixtures/t57/synth/*.npz` (the 11 of S1 plus four made for this test: syn_tp02, syn_through, syn_mouth_tri,
syn_mouth_holes). The product must give the same bytes as the reference: any difference is a wrong port (owner rule 2026-12-11).
"""

import json

import numpy as np
import pytest
import t57_support as s

pytest.importorskip("asrp_core.tetgen")
from asrp_core import scene_view, tetgen, tetmesh  # noqa: E402

TABLE = s.expected_table()
S1_SHAPES = ["syn_dumbbell", "syn_dumbbell_short", "syn_fin", "syn_mouth", "syn_planeX_grid", "syn_planeX_grid_m1e-12",
             "syn_planeX_grid_p1e-12", "syn_planeX_half", "syn_planeX_zero", "syn_planeY_grid", "syn_sheets"]
MODES = ["split", "welded"]


def test_the_table_has_what_the_tests_below_index_into():
    """Guard: 11 shapes x 2 (original and mirror) x 2 modes of S1, plus the extra shapes; not an empty parametrisation."""
    for mode in MODES:
        for name in S1_SHAPES:
            assert name in TABLE[mode] and name + "_m" in TABLE[mode]
        assert {"syn_tp02", "syn_through", "syn_mouth_holes"} <= set(TABLE[mode])
    assert sum(1 for m in MODES for n in TABLE[m] if n.endswith("_m")) == 22


def assert_digests(mesh, want):
    got = s.array_digests(mesh)
    for key in ("content_sha256", "ownership_sha256", "tip_sha256", "tets", "nodes", "tip_tets"):
        assert got[key] == want[key], key


def mesh_of(name, mode):
    """generate() on a shape (a name ending `_m` is the mirror run of the shape before it)."""
    mirror = name.endswith("_m") and name.removesuffix("_m") in S1_SHAPES
    return s.run(name.removesuffix("_m") if mirror else name, mode, mirror)


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize("name", S1_SHAPES)
def test_the_eleven_synthetic_shapes_reproduce_the_reference_arrays_bit_for_bit(name, mode):
    assert_digests(mesh_of(name, mode), TABLE[mode][name])


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize("name", S1_SHAPES)
def test_the_mirror_runs_reproduce_the_reference_arrays_bit_for_bit(name, mode):
    assert_digests(mesh_of(name + "_m", mode), TABLE[mode][name + "_m"])


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize("name", S1_SHAPES)
def test_the_two_runs_of_a_shape_are_mirror_images_by_an_independent_judge(name, mode):
    verdict = s.mirror_judge(mesh_of(name, mode), mesh_of(name + "_m", mode))
    assert verdict["verdict"] == "MIRROR", verdict


def test_the_judge_can_tell_two_unrelated_shapes_apart():
    assert s.mirror_judge(mesh_of("syn_fin", "split"), mesh_of("syn_sheets", "split"))["verdict"] != "MIRROR"


def test_a_row_on_the_midline_of_the_welded_plane_shape_is_the_only_one_allowed_to_pick_either_image():
    result = s.mirror_judge(mesh_of("syn_planeX_zero", "welded"), mesh_of("syn_planeX_zero_m", "welded"))
    assert result["verdict"] == "MIRROR" and result["on_plane_rows"] == 8  # S1 judge on the same two runs
    assert s.mirror_judge(mesh_of("syn_planeX_zero", "split"), mesh_of("syn_planeX_zero_m", "split"))["on_plane_rows"] == 0


# --- the document of each run: S1's own numbers (independent of the code under test) -----------------------------------------


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize("name", S1_SHAPES)
def test_the_document_fields_equal_what_the_reference_measured(name, mode):
    want = TABLE[mode][name]
    stats = want["stats"]
    mesh = mesh_of(name, mode)
    meta = mesh.meta
    assert meta["params"]["fine_dx_mm"] == stats["fine_dx_mm"] and meta["params"]["fine_halvings"] == stats["fine_halvings"]
    assert meta["params"]["origin_mm"] == want["lattice_origin_mm"]
    if mode == "split":
        assert meta["params"]["tip_divisor"] == stats["tip_divisor"] and meta["params"]["tip_mm"] == stats["tip_cell_mm"]
    else:
        assert meta["params"]["tip_divisor"] is None and meta["params"]["tip_mm"] is None
        assert meta["openings"] == [] and len(mesh.tip_tets) == 0
    checks = meta["checks"]
    assert checks["pieces"] == stats["node_components"] and checks["surface_pieces"] == stats["surface_components"]
    assert 0 <= checks["extrapolated_rows"] <= stats["vertices_outside_their_element"]  # S1 counts rows needing its fallback
    assert checks["fallback_rows"] == stats["vertices_outside_their_element"]
    assert checks["min_bary"] == pytest.approx(stats["bary_min"], abs=1e-12)
    assert checks["material_mm3"] == pytest.approx(stats["material_kept_mm3"], rel=1e-12)
    assert checks["surface_mm3"] == pytest.approx(stats["surface_volume_mm3"], rel=1e-12)
    assert checks["min_volume_mm3"] == pytest.approx(stats["min_volume_mm3"], rel=1e-12)
    assert checks["min_dihedral_deg"] == pytest.approx(stats["min_dihedral_deg"], abs=1e-9)
    assert checks["split_neighbours"] == 0
    assert sum(o["pairs"] for o in meta["openings"]) == (stats["gap_pairs"] if mode == "split" else 0)
    assert sum(o["welded_pairs"] for o in meta["openings"]) == (stats.get("gap_pairs_still_welded", 0) if mode == "split" else 0)


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize("name", S1_SHAPES)
def test_every_row_is_owned_at_rest_and_the_numbers_of_the_document_follow_from_the_arrays(name, mode):
    """Recomputed from the arrays and the input, never from the generator's own `checks`."""
    V, flat, off, cell = s.load_synth(name)
    mesh = mesh_of(name, mode)
    assert mesh.own_tet.shape == (len(V),) and mesh.own_bary.shape == (len(V), 4)
    assert np.abs(s.rest_rows(mesh) - V).max() <= 1e-9
    assert np.abs(mesh.own_bary.sum(1) - 1).max() <= 1e-9
    assert s.tet_volumes(mesh.nodes, mesh.tets).min() > 0
    assert mesh.meta["checks"]["min_bary"] == mesh.own_bary.min()
    assert mesh.meta["checks"]["extrapolated_rows"] == int((mesh.own_bary.min(1) < -1e-12).sum())
    assert mesh.meta["checks"]["pieces"] == len(set(s.tet_components(mesh.tets).tolist()))
    assert mesh.meta["checks"]["surface_mm3"] == pytest.approx(s.surface_volume(V, flat, off), rel=1e-9)
    assert mesh.meta["checks"]["material_mm3"] / mesh.meta["checks"]["surface_mm3"] == pytest.approx(TABLE[mode][name]["stats"]["material_kept_mm3"] / TABLE[mode][name]["stats"]["surface_volume_mm3"], rel=1e-12)
    assert mesh.meta["source"]["surface_reference_sha256"] == scene_view.reference_sha256(V, s.faces_of(flat, off))
    assert mesh.meta["params"]["cell_mm"] == cell
    # welded mode: every tet face is shared by at most two tets (the mesh is a manifold solid)
    if mode == "welded":
        faces = np.sort(mesh.tets[:, [[0, 1, 2], [0, 1, 3], [0, 2, 3], [1, 2, 3]]].reshape(-1, 3), axis=1)
        _, counts = np.unique(faces, axis=0, return_counts=True)
        assert counts.max() <= 2


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize("name", S1_SHAPES)
def test_the_document_round_trips_and_its_digests_are_the_ones_reported_by_s1(name, mode):
    mesh = mesh_of(name, mode)
    blob = tetmesh.dumps_generated(mesh)
    back = tetmesh.loads_generated(blob)
    assert tetmesh.dumps_generated(back) == blob
    doc = json.loads(blob)
    want = TABLE[mode][name]
    assert doc["content_sha256"] == want["content_sha256"] and doc["ownership_sha256"] == want["ownership_sha256"]
    assert doc["tip_tets"] == sorted(set(doc["tip_tets"])) and len(doc["tip_tets"]) == want["tip_tets"]
    assert s.seal(json.loads(blob)) == doc


# --- shapes made for S2 -----------------------------------------------------------------------------------------------


@pytest.mark.parametrize("mode", MODES)
def test_holes_in_the_surface_change_nothing_and_unreferenced_rows_are_still_owned(mode):
    """syn_mouth_holes is syn_mouth with three of its fan triangles dropped; their rows stay in the array (no face uses them). S1: both
    meshes and both ownership arrays have the same digests; the material volume is within 1 % either way."""
    holes = s.run("syn_mouth_holes", mode)
    assert_digests(holes, TABLE[mode]["syn_mouth_holes"])
    plain = s.run("syn_mouth", mode)
    assert s.array_digests(holes)["content_sha256"] == s.array_digests(plain)["content_sha256"]
    assert s.array_digests(holes)["ownership_sha256"] == s.array_digests(plain)["ownership_sha256"]
    V, flat, off, _ = s.load_synth("syn_mouth_holes")
    unused = np.setdiff1d(np.arange(len(V)), flat)
    assert len(unused) >= 3, "guard: the shape has rows that no face uses"
    assert np.abs(s.rest_rows(holes)[unused] - V[unused]).max() <= 1e-9
    assert holes.meta["source"]["face_count"] == len(off) - 1 < len(s.fan_triangles(*s.load_synth("syn_mouth")[1:3]))


def test_a_surface_that_passes_through_itself_is_measured_by_winding_not_by_union():
    """syn_through: box A [0,24]x[0,16]x[0,16] through box B [16,40]x[4,12]x[4,12] (both turned in space, so no face lies on a
    grid plane). Divergence-theorem volume 6144 + 1536 = 7680 counts the overlap (512) twice; the solid the generator keeps is that
    winding-weighted one, and the two pieces of split mode are the two boxes; welded mode sees one."""
    V, flat, off, cell = s.load_synth("syn_through")
    assert s.surface_volume(V, flat, off) == pytest.approx(7680.0, rel=1e-9)
    split, welded = s.run("syn_through", "split"), s.run("syn_through", "welded")
    assert_digests(split, TABLE["split"]["syn_through"])
    assert_digests(welded, TABLE["welded"]["syn_through"])
    for mesh in (split, welded):
        assert mesh.meta["checks"]["surface_mm3"] == pytest.approx(7680.0, rel=1e-9)
        assert mesh.meta["checks"]["material_mm3"] == pytest.approx(7680.0, rel=0.01)
        assert mesh.meta["checks"]["surface_pieces"] == 2
    assert (split.meta["checks"]["pieces"], welded.meta["checks"]["pieces"]) == (2, 1)


def test_a_plate_the_fine_layer_cannot_resolve_is_fine_when_welded_and_refused_when_split():
    welded = s.run("syn_tp02", "welded")
    assert_digests(welded, TABLE["welded"]["syn_tp02"])
    assert TABLE["split"]["syn_tp02"]["stats"]["halving_cap_reached_with_split_pairs"] is True  # the reference only warns
    V, flat, off, cell = s.load_synth("syn_tp02")
    with pytest.raises(tetgen.GenerationError) as err:
        tetgen.generate(V, flat, off, cell, True)
    assert err.value.check == "halving_cap"


@pytest.mark.parametrize("mode", MODES)
def test_the_triangulated_mouth_is_the_same_surface_as_the_polygon_mouth(mode):
    """Fan-triangulating every polygon of syn_mouth changes no row and no solid, so the meshes and the ownership are equal (S1 ran
    the same two inputs: identical digests)."""
    V, flat, off, cell = s.load_synth("syn_mouth")
    tri = [(f[0], f[k], f[k + 1]) for f in s.faces_of(flat, off) for k in range(1, len(f) - 1)]
    tflat = np.array(tri, np.int64).ravel()
    toff = np.arange(0, len(tflat) + 1, 3, dtype=np.int64)
    a = s.gen(V, tflat, toff, cell, s.MODES[mode])
    b = s.run("syn_mouth", mode)
    assert_digests(a, TABLE[mode]["syn_mouth"])
    assert s.array_digests(a)["content_sha256"] == s.array_digests(b)["content_sha256"]
    assert s.array_digests(a)["ownership_sha256"] == s.array_digests(b)["ownership_sha256"]
    assert a.meta["source"]["surface_reference_sha256"] != b.meta["source"]["surface_reference_sha256"]  # other faces, other key
    assert a.meta["key_sha256"] != b.meta["key_sha256"]


def test_the_key_digest_follows_cell_mode_and_surface():
    V, flat, off, cell = s.load_synth("syn_planeX_half")
    base = s.run("syn_planeX_half", "split").meta["key_sha256"]
    assert s.run("syn_planeX_half", "welded").meta["key_sha256"] != base
    other = s.gen(V, flat, off, cell * 1.25, True)
    assert other.meta["key_sha256"] != base
    moved = s.gen(V + [0.0, 0.0, 0.5], flat, off, cell, True)
    assert moved.meta["key_sha256"] != base
    assert s.run("syn_planeX_half", "split").meta["key_sha256"] == base  # and equal inputs, equal key (cached run vs fresh)
    assert s.gen(V.copy(), flat.copy(), off.copy(), cell, True).meta["key_sha256"] == base


# --- the golden documents are what the generator writes ----------------------------------------------------------------------


@pytest.mark.parametrize("golden, name, mode", [("split", "syn_dumbbell_short", "split"), ("welded", "syn_planeX_grid", "welded")])
def test_the_product_writes_the_same_arrays_the_hand_sealed_golden_holds(golden, name, mode):
    """The goldens are sealed by the tests' own writer from S1's reference arrays. Digests, fields (except the opening detail S1 does not
    measure: split_length_mm and welded_tets) and arrays must be equal."""
    doc = json.loads(tetmesh.dumps_generated(s.run(name, mode)))
    gold = s.golden(golden)
    for key in ("format", "format_version", "kind", "units", "up_axis", "generator", "params", "source", "key_sha256",
                "content_sha256", "ownership_sha256", "nodes", "tets", "ownership", "tip_tets"):
        assert doc[key] == gold[key], key
    assert [(o["pairs"], o["welded_pairs"]) for o in doc["openings"]] == [(o["pairs"], o["welded_pairs"]) for o in gold["openings"]]
    for key in ("pieces", "surface_pieces", "extrapolated_rows"):
        assert doc["checks"][key] == gold["checks"][key], key
