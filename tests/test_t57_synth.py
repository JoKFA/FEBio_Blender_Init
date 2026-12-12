"""T-57 (heavy tier): the independent judges of the generator: the S1 reference on the synthetic shapes, the mirror judge, the
tip rule (oracle of t57_support), the own-sheet invariant and the T-49 sample.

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
    # S1 listed every kept region; an opening is now one with a split pair, so a shape whose only region is still fully welded lists none
    cut = mode == "split" and stats["gap_pairs"] > stats.get("gap_pairs_still_welded", 0)
    assert sum(o["pairs"] for o in meta["openings"]) == (stats["gap_pairs"] if cut else 0)
    assert sum(o["welded_pairs"] for o in meta["openings"]) == (stats.get("gap_pairs_still_welded", 0) if cut else 0)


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



# --- tips only on seams the generator cut, the side of a display row, holes, long edges, halving (ADR-64, 07 check (d)) ----------
# Expected values come from `t57_support.seam_expectation` (an oracle written from ADR-64 item 2 and 07, not from tetgen.py), from the
# S1 reference runs and from the input arrays.


def key(openings):
    return [(o["pairs"], o["welded_pairs"], o["welded_tets"]) for o in sorted(openings, key=lambda o: (o["pairs"], o["welded_pairs"], o["welded_tets"]))]


def assert_cut_seams_only(mesh, V, flat, off, cell):
    """The tips and openings of a document are what the oracle derives from its own surface, ownership and tets."""
    want = s.seam_expectation(V, flat, off, cell, mesh.tets, mesh.own_tet)
    assert mesh.tip_tets.tolist() == want["tips"]
    assert key(mesh.meta["openings"]) == key(want["openings"])
    for got, exp in zip(sorted(mesh.meta["openings"], key=lambda o: (o["pairs"], o["welded_pairs"], o["welded_tets"])), want["openings"], strict=True):
        assert got["split_length_mm"] == pytest.approx(exp["split_length_mm"], rel=1e-9, abs=1e-9)
    return want


# --- H2: tips only where the generator cut the seam ----------------------------------------------------------------------------


def test_a_fold_on_the_same_surface_as_an_opening_carries_no_tips_and_no_opening():
    V, flat, off, cell = s.mouth_with_fold()
    mesh = s.gen(V, flat, off, cell, True)
    want = s.seam_expectation(V, flat, off, cell, mesh.tets, mesh.own_tet)
    # the surface really has the two kept regions: the slot (split pairs) and the groove (none split)
    assert sorted(want["regions"]) == [(26, 0), (1524, 1007)]
    # a known-bad rule (every kept region marks tips, the rule before the review) marks more, so this test can tell them apart
    old = s.seam_expectation(V, flat, off, cell, mesh.tets, mesh.own_tet, cut_only=False)
    assert set(want["tips"]) < set(old["tips"]) and len(old["tips"]) - len(want["tips"]) >= 10
    assert_cut_seams_only(mesh, V, flat, off, cell)
    assert len(mesh.meta["openings"]) == 1 and mesh.meta["openings"][0]["pairs"] == 1524
    assert len(mesh.tip_tets) == 61


def test_a_welded_mesh_of_the_same_surface_has_neither():
    V, flat, off, cell = s.mouth_with_fold()
    mesh = s.gen(V, flat, off, cell, False)
    want = s.seam_expectation(V, flat, off, cell, mesh.tets, mesh.own_tet)
    assert sorted(want["regions"]) == [(26, 0), (1524, 0)] and want["tips"] == [] and want["openings"] == []
    assert len(mesh.tip_tets) == 0 and mesh.meta["openings"] == []


@pytest.mark.parametrize("name", ["syn_mouth", "syn_mouth_holes", "syn_sheets", "syn_dumbbell_short", "syn_dumbbell", "syn_fin"])
def test_every_synthetic_shape_in_split_mode_holds_the_tips_the_oracle_derives(name):
    V, flat, off, cell = s.load_synth(name)
    mesh = s.run(name, "split")
    assert_cut_seams_only(mesh, V, flat, off, cell)


@pytest.mark.parametrize("name, tips", [("mouth", True), ("fold", False)])
def test_the_t49_samples_keep_their_tips(name, tips):
    folder = s.FIXTURES / "t49_sample"
    mesh = tetmesh.loads_generated((folder / f"{name}.tetmesh.json").read_bytes())
    z = np.load(folder / f"{name}.surface.npz")
    V, flat, off = np.array(z["V"], np.float64), np.array(z["flat"], np.int64), np.array(z["offsets"], np.int64)
    want = assert_cut_seams_only(mesh, V, flat, off, mesh.meta["params"]["cell_mm"])
    assert (len(want["tips"]) > 0) is tips
    if tips:
        assert len(want["regions"]) == 1 and want["regions"][0][1] == 114  # the one mouth region, 114 split pairs (DESIGN section 12)


# --- H3: the side of a display row ---------------------------------------------------------------------------------------------


def test_a_separate_sheet_with_no_material_of_its_own_is_refused_naming_its_rows():
    """A 0.2 mm plate on a block holds no fine node. Its rows have no owner on their own sheet anywhere: in split mode the generator must
    say so (today the count check `pieces` fires after the rows were given to the block)."""
    V, flat, off, cell, plate = s.thin_plate_on_block(0.2)
    with pytest.raises(tetgen.GenerationError) as err:
        tetgen.generate(V, flat, off, cell, True, material_tolerance=None)
    assert err.value.check == "side_unowned", err.value.check
    rows = err.value.details["rows"]
    assert len(rows) > 0 and rows == sorted(rows) and set(rows) <= set(plate.tolist())
    assert "side" in str(err.value)


@pytest.mark.parametrize("name", ["syn_planeX_grid", "syn_planeX_half", "syn_planeX_zero", "syn_planeY_grid"])
def test_two_touching_boxes_keep_every_row_on_its_own_sheet_when_one_is_moved(name):
    V, flat, off, _ = s.load_synth(name)
    s.assert_rows_on_their_own_sheet(s.run(name, "split"), V, flat, off)


@pytest.mark.parametrize("shape", ["flange", "plate"])
def test_a_flange_without_material_next_to_another_body_and_a_plate_with_some_stay_on_their_own_sheet(shape):
    """The flange rows are nearer to the other body's fine material than to their own (no fine node within 6 steps of its far half);
    the 0.3 mm plate holds a fine plane. Neither may be owned across the contact."""
    if shape == "flange":
        V, flat, off, cell = s.flange_beside_body()
    else:
        V, flat, off, cell, _ = s.thin_plate_on_block(0.3)
    s.assert_rows_on_their_own_sheet(s.gen(V, flat, off, cell, True), V, flat, off)


# --- H4: the volume of a surface with holes -------------------------------------------------------------------------------------


@pytest.mark.parametrize("split", [False, True])
def test_a_surface_with_holes_has_the_same_volume_and_outcome_wherever_it_is(split):
    """syn_mouth_holes (three triangles dropped) moved 100 mm along z, with the default material tolerance: the volume of a component
    with boundary edges is taken about its own centroid, so it cannot depend on the origin."""
    V, flat, off, cell = s.load_synth("syn_mouth_holes")
    here = tetgen.generate(V, flat, off, cell, split)
    there = tetgen.generate(V + [0.0, 0.0, 100.0], flat, off, cell, split)
    assert here.meta["checks"]["surface_mm3"] == pytest.approx(24600.0, rel=0.01)  # the closed shape's volume (S1), less the three dropped triangles' sliver
    assert there.meta["checks"]["surface_mm3"] == pytest.approx(here.meta["checks"]["surface_mm3"], rel=1e-9)


# --- M1: long surface edges ----------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("split", [False, True])
def test_a_box_with_rows_only_at_its_ends_has_no_split_neighbours(split):
    """60 x 10 x 10 mm, cell 10: the surface edges run six cells, and the tets between the two owner cubes are connected."""
    V, flat, off, cell = s.long_box(60.0)
    mesh = s.gen(V, flat, off, cell, split)
    assert mesh.meta["checks"]["split_neighbours"] == 0 and mesh.meta["checks"]["pieces"] == 1
    assert len(mesh.tets) >= 6 * 5  # a bar of at least six cells
    assert np.abs(s.rest_rows(mesh) - V).max() <= 1e-9
    assert s.tet_components(mesh.tets).max() == 0, "one piece"


# --- the seam search is for openings only --------------------------------------------------------------------------------------


def test_a_welded_generation_does_not_run_the_seam_search(monkeypatch):
    V, flat, off, cell = s.load_synth("syn_mouth")
    welded_before = tetmesh.dumps_generated(s.run("syn_mouth", "welded"))
    calls = []
    real = tetgen.dijkstra

    def counting(*a, **k):
        calls.append(1)
        return real(*a, **k)

    monkeypatch.setattr(tetgen, "dijkstra", counting)
    split = s.gen(V, flat, off, cell, True)
    assert calls and len(split.tip_tets) == 61, "a split generation of the same surface does search (and its seam is real)"

    def refuse(*a, **k):
        raise AssertionError("the seam search ran in a welded generation")

    monkeypatch.setattr(tetgen, "dijkstra", refuse)
    assert tetmesh.dumps_generated(s.gen(V, flat, off, cell, False)) == welded_before
    with pytest.raises(AssertionError, match="seam search"):
        s.gen(V, flat, off, cell, True)


# --- acceptance 4: a thin sheet that publishes after a halving ----------------------------------------------------------------


def test_a_thin_neck_is_mended_by_one_halving_and_passes_the_default_material_gate(monkeypatch):
    """Two 30 mm blocks joined by a 0.2 mm neck: at the base spacing 10/24 mm the neck has no fine node, 64 surface neighbours are
    split; one halving (spacing 10/48) mends them, and the kept material is within 1 % of the surface volume (default tolerance)."""
    V, flat, off, cell = s.thin_neck_dumbbell()
    counts, steps = [], []
    real = tetgen._split_pairs

    def counting(*a, **k):
        counts.append(real(*a, **k))
        return counts[-1]

    monkeypatch.setattr(tetgen, "_split_pairs", counting)
    mesh = tetgen.generate(V, flat, off, cell, True, progress=steps.append)
    checks = mesh.meta["checks"]
    assert counts[0] > 0 and counts[-1] == 0 == checks["split_neighbours"] and len(counts) == 2
    assert [x for x in steps if x.startswith("fine layer")] == ["fine layer 24", "fine layer 48"]
    assert mesh.meta["params"]["fine_halvings"] == 1 and mesh.meta["params"]["fine_dx_mm"] == pytest.approx(cell / 48)
    assert checks["surface_mm3"] == pytest.approx(s.surface_volume(V, flat, off), rel=1e-9)
    assert abs(checks["material_mm3"] / checks["surface_mm3"] - 1) <= 0.01
    assert np.abs(s.rest_rows(mesh) - V).max() <= 1e-9 and s.tet_components(mesh.tets).max() == 0


# --- the T-49 sample: the reader that moves display vertices with a tet solution is built against these documents ------------------
# Each claim is re-derived from the surface rows and the document; the displaced positions come from the construction (an affine
# node field moves every row by the same affine map), not from the code that reads the document.


SAMPLE = s.FIXTURES / "t49_sample"
NAMES = ["mouth", "fold"]


def load(name):
    doc_path = SAMPLE / f"{name}.tetmesh.json"
    assert doc_path.is_file(), f"the T-49 sample is not delivered: {doc_path}"
    mesh = tetmesh.loads_generated(doc_path.read_bytes())
    z = np.load(SAMPLE / f"{name}.surface.npz")
    return mesh, np.array(z["V"], np.float64), np.array(z["flat"], np.int64), np.array(z["offsets"], np.int64)


def expect(name):
    path = SAMPLE / "expect.json"
    assert path.is_file(), f"the T-49 sample is not delivered: {path}"
    return json.loads(path.read_text(encoding="utf-8"))[name]


def affine(p):
    M = np.array([[1.10, 0.05, -0.02], [0.03, 0.95, 0.04], [-0.01, 0.02, 1.20]])
    return p @ M.T + np.array([1.5, -2.0, 0.75])


def test_in_the_mouth_the_rows_of_a_coincident_pair_are_owned_by_tets_on_opposite_sides():
    """Owner tets differ, and tets that share no node move independently: pull the nodes of one owner by +d and of the other by -d
    and the two display rows (one place at rest) end up exactly 2d apart."""
    mesh, V, flat, off = load("mouth")
    opposite = 0
    for a, b, shares in expect("mouth")["coincident_pairs"]:
        assert mesh.own_tet[a] != mesh.own_tet[b], (a, b)
        if shares:
            continue
        d = np.array([0.0, 0.0, 0.3])
        shift = np.zeros_like(mesh.nodes)
        shift[mesh.tets[mesh.own_tet[a]]] += d
        shift[mesh.tets[mesh.own_tet[b]]] -= d
        moved = s.displaced_rows(mesh, shift)
        assert np.allclose(moved[a] - V[a], d, atol=1e-12) and np.allclose(moved[b] - V[b], -d, atol=1e-12)
        assert np.linalg.norm(moved[a] - moved[b]) == pytest.approx(0.6, abs=1e-12)
        opposite += 1
    assert opposite >= 1, "guard: the sample has at least one pair of tets that share no node"


def test_in_the_welded_fold_coincident_rows_move_together():
    """Welded mode makes one continuous solid: rows at one place get the same displacement under any per-node field, whichever tet owns
    them."""
    mesh, V, flat, off = load("fold")
    rng = np.random.default_rng(7)
    shift = rng.normal(scale=0.2, size=mesh.nodes.shape)
    moved = s.displaced_rows(mesh, shift)
    pairs = [(a, b) for a, b, _ in expect("fold")["coincident_pairs"]]
    assert pairs
    for a, b in pairs:
        assert np.allclose(moved[a], moved[b], atol=1e-9), (a, b)


@pytest.mark.parametrize("name", NAMES)
def test_one_triangle_has_its_three_rows_in_three_different_tets(name):
    mesh, V, flat, off = load(name)
    i = expect(name)["triangle_face"]
    face = s.faces_of(flat, off)[i]
    assert len(face) == 3
    assert len({int(mesh.own_tet[r]) for r in face}) == 3, "the three corners must be owned by three tets"
    # the triangle is deformed by moving its corners with their own owners: nothing else is needed, no shared tet to look up
    moved = s.displaced_rows(mesh, np.broadcast_to(np.array([0.2, -0.1, 0.4]), mesh.nodes.shape))
    assert np.allclose(moved[face] - V[face], [0.2, -0.1, 0.4], atol=1e-12)


@pytest.mark.parametrize("name", NAMES)
def test_an_extrapolated_row_has_a_negative_weight_and_follows_the_affine_field_exactly(name):
    mesh, V, flat, off = load(name)
    r = expect(name)["extrapolated_row"]
    assert mesh.own_bary[r].min() < -1e-12, "the row is outside its owner tet"
    assert mesh.own_bary[r].sum() == pytest.approx(1.0, abs=1e-12)
    shift = affine(mesh.nodes) - mesh.nodes  # nodes move by an affine map
    moved = s.displaced_rows(mesh, shift)
    assert np.allclose(moved[r], affine(V[r:r + 1])[0], atol=1e-9), "extrapolation, not clamping, from the construction"
    assert np.allclose(moved, affine(V), atol=1e-9)  # and so does every other row
    clamped = np.clip(mesh.own_bary[r], 0, None)
    clamped /= clamped.sum()
    wrong = clamped @ (mesh.nodes[mesh.tets[mesh.own_tet[r]]] + shift[mesh.tets[mesh.own_tet[r]]])
    assert np.linalg.norm(wrong - moved[r]) > 1e-6, "guard: clamping would give another point, so the test can tell"

