"""T-57 S2: the product generator `asrp_core.tetgen` at the API level, on cheap synthetic inputs (the heavy digest comparisons
are in test_t57_synth.py and test_t57_lab.py). API and check names: E:/audit/asrp_t57/s2/API.md.

Expected values: S1 reference digests and stats (fixtures/t57/synth_expected.json), geometry written out by hand below, and
the independent helpers of tests/t57_support.py. Every `generate` here is on a shape that runs in about a second.
"""

import ast
import importlib.metadata
import json
import re
import subprocess
import sys
import time
import tomllib
import tracemalloc
from pathlib import Path

import numpy as np
import pytest
import t57_support as s
import test_import_direction as direction

pytest.importorskip("asrp_core.tetgen")
from asrp_core import tetgen, tetmesh  # noqa: E402

REPO = Path(__file__).resolve().parents[1]
CHEAP = ["syn_planeX_half", "syn_planeY_grid", "syn_fin"]


def base_input():
    return s.load_synth("syn_planeX_grid")


def refused(check: str, *args, **kwargs):
    with pytest.raises(tetgen.GenerationError) as err:
        tetgen.generate(*args, **kwargs)
    assert err.value.check == check, (err.value.check, str(err.value))
    assert isinstance(err.value.details, dict)
    return err.value


# --- pinned libraries (acceptance 6 of the brief) ----------------------------------------------------------------------


def test_the_generator_records_the_library_versions_it_was_built_against_and_they_are_installed():
    assert tetgen.GENERATOR == "asrp-tetgen/1"
    assert tetgen.LIBRARIES == {"libigl": "2.6.3", "scipy": "1.18.1", "numpy": "2.5.4"}  # the S1 reference environment
    for library, version in tetgen.LIBRARIES.items():
        assert importlib.metadata.version(library) == version, f"{library}: installed differs from the one the generator pins"


def test_pyproject_pins_libigl_and_scipy_exactly():
    deps = tomllib.loads((REPO / "pyproject.toml").read_text(encoding="utf-8"))["project"]["dependencies"]
    flat = {re.sub(r"\s", "", d) for d in deps}
    assert {"libigl==2.6.3", "scipy==1.18.1"} <= flat, flat


# --- layout -----------------------------------------------------------------------------------------------------------


def test_tetgen_imports_no_bpy_and_no_v1_module():
    path = REPO / "src" / "asrp_core" / "tetgen.py"
    source = path.read_text(encoding="utf-8")
    assert direction.v1_imports(source) == set()
    roots = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            roots.update(a.name.split(".")[0] for a in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            roots.add(node.module.split(".")[0])
    assert "bpy" not in roots
    assert roots <= {"numpy", "scipy", "igl", "asrp_core"} | set(sys.stdlib_module_names), roots


def test_tetgen_loads_with_bpy_and_every_v1_module_unimportable():
    assert direction.load_failures(REPO / "src", "asrp_core", direction.V1, ["tetgen"]) == {}
    code = ("import sys; sys.modules['bpy'] = None; import asrp_core.tetgen as t; "
            "assert 'bpy' not in {m for m in sys.modules if sys.modules[m] is not None}")
    done = subprocess.run([sys.executable, "-I", "-c", code], cwd=REPO / "src", capture_output=True, text=True, timeout=120)
    assert done.returncode == 0, done.stderr


# --- input validation: every one of these is refused before any fine layer exists ------------------------------------------


def with_(**changes):
    V, flat, off, cell = base_input()
    args = dict(vertices_mm=V.copy(), flat=flat.copy(), offsets=off.copy(), cell_mm=cell, split_openings=True,
                material_tolerance=None)  # this shape keeps 85 % of its volume in split mode: see CR-4
    args.update(changes)
    return args


def nan_row():
    V = base_input()[0].copy()
    V[3, 1] = np.nan
    return V


def inf_row():
    V = base_input()[0].copy()
    V[0, 0] = np.inf
    return V


BAD_INPUTS = {
    "nan coordinate": with_(vertices_mm=nan_row()),
    "inf coordinate": with_(vertices_mm=inf_row()),
    "two columns": with_(vertices_mm=base_input()[0][:, :2].copy()),
    "int coordinates": with_(vertices_mm=np.zeros((8, 3), np.int64)),
    "cell zero": with_(cell_mm=0.0),
    "cell negative": with_(cell_mm=-1.0),
    "cell nan": with_(cell_mm=float("nan")),
    "cell inf": with_(cell_mm=float("inf")),
    "face index too large": with_(flat=np.r_[base_input()[1][:-1], 10 ** 6]),
    "face index negative": with_(flat=np.r_[-1, base_input()[1][1:]]),
    "face with two corners": with_(flat=np.array([0, 1]), offsets=np.array([0, 2])),
    "offsets not from zero": with_(offsets=base_input()[2] + 1),
    "offsets decreasing": with_(offsets=np.r_[0, 4, 2, base_input()[2][3:]]),
    "offsets end short": with_(offsets=base_input()[2][:-1]),
    "no faces": with_(flat=np.zeros(0, np.int64), offsets=np.zeros(1, np.int64)),
    "switch is an int": with_(split_openings=1),
    "switch is a string": with_(split_openings="true"),
    "switch is numpy bool": with_(split_openings=np.bool_(True)),
}


@pytest.mark.parametrize("label", list(BAD_INPUTS))
def test_an_invalid_input_is_refused_by_name(label):
    start = time.perf_counter()
    err = refused("invalid_input", **BAD_INPUTS[label])
    assert time.perf_counter() - start < 5, "validation must come before the fine layer"
    assert str(err)


def test_the_known_good_input_of_the_table_is_accepted():
    """Guards the table: the base input without a change is valid, so each refusal above comes from its one change."""
    mesh = tetgen.generate(**with_())
    assert len(mesh.tets) > 0 and len(mesh.own_tet) == len(base_input()[0])


# --- size and cap refusals --------------------------------------------------------------------------------------------------


def tetrahedron(extent):
    V = np.array([[0.0, 0, 0], [extent, 0, 0], [0, extent, 0], [0, 0, extent]])
    return V, np.array([0, 2, 1, 0, 1, 3, 0, 3, 2, 1, 2, 3], np.int64), np.array([0, 3, 6, 9, 12], np.int64)


@pytest.mark.parametrize("extent, reason", [(1000.0, "fine nodes above 2**31-1"), (200.0, "memory estimate above 8 GiB")])
@pytest.mark.parametrize("split", [True, False])
def test_an_enormous_extent_is_refused_before_anything_is_allocated(extent, reason, split):
    """Cell 10 mm gives a fine layer of 0.4167 mm: 1000 mm is 1.4e10 nodes, 200 mm is 1.1e8 nodes (10.7 GiB by S1's estimate),
    both arithmetic from the numbers in the S1 report. The refusal must not build them."""
    V, flat, off = tetrahedron(extent)
    tracemalloc.start()
    try:
        start = time.perf_counter()
        err = refused("size_limit", V, flat, off, 10.0, split)
        elapsed = time.perf_counter() - start
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert elapsed < 10 and peak < 300 * 2 ** 20, (reason, elapsed, peak)
    nodes = err.details["fine_nodes"]
    assert (nodes > 2 ** 31 - 1) is (extent == 1000.0), "the index cap decides at 1000 mm, the memory estimate at 200 mm"
    assert nodes == pytest.approx(1.39e10 if extent == 1000.0 else 1.155e8, rel=0.01)  # the S1 estimator on this tetrahedron
    assert err.details["estimate_gib"] > 8


def test_a_plate_the_fine_layer_cannot_follow_hits_the_halving_cap_in_split_mode_only():
    """syn_tp02: two 12 x 8 x 6 mm blocks joined by a 0.02 mm plate. S1: split mode still has 64 split surface neighbours after the
    cap of 2 halvings (the pieces fall apart); welded mode needs no separation and is fine."""
    V, flat, off, cell = s.load_synth("syn_tp02")
    err = refused("halving_cap", V, flat, off, cell, True)
    assert err.details["reason"] in ("split_neighbours", "no_material")
    welded = tetgen.generate(V, flat, off, cell, False)
    want = s.expected_table()["welded"]["syn_tp02"]
    assert s.array_digests(welded)["content_sha256"] == want["content_sha256"]
    assert welded.meta["params"]["fine_halvings"] == 0 and welded.meta["checks"]["pieces"] == 1


# --- checks: the pure functions, with hand-made bad arrays -----------------------------------------------------------------


def corner_tet(scale=10.0):
    """The right-corner tetrahedron and its own four-row surface. Volume scale**3/6; dihedral angles 90, 90, 90 and 3 x arccos(1/sqrt 3)."""
    nodes = np.array([[0.0, 0, 0], [1, 0, 0], [0, 1, 0], [0, 0, 1]]) * scale
    tets = np.array([[0, 1, 2, 3]], np.int64)
    flat = np.array([0, 2, 1, 0, 1, 3, 0, 3, 2, 1, 2, 3], np.int64)
    off = np.array([0, 3, 6, 9, 12], np.int64)
    return dict(vertices_mm=nodes.copy(), flat=flat, offsets=off, nodes=nodes, tets=tets, own_tet=np.zeros(4, np.int64),
                own_bary=np.eye(4), tip_tets=np.zeros(0, np.int64), split_openings=False)


def check(**changes):
    args = corner_tet()
    args.update(changes)
    return tetgen.check_mesh(**args)


def test_check_mesh_on_a_good_mesh_returns_numbers_that_theory_gives():
    out = check()
    assert out["pieces"] == out["surface_pieces"] == 1 and out["extrapolated_rows"] == 0
    assert out["min_volume_mm3"] == pytest.approx(1000.0 / 6, rel=1e-12)
    assert out["min_dihedral_deg"] == pytest.approx(np.degrees(np.arccos(1 / np.sqrt(3))), abs=1e-9)  # 54.7356 degrees
    assert out["min_bary"] == 0.0
    assert set(out) == {"pieces", "surface_pieces", "extrapolated_rows", "min_bary", "min_volume_mm3", "min_dihedral_deg"}


def two_tets_one_face_surface():
    args = corner_tet()
    nodes = np.r_[args["nodes"], args["nodes"] + 100.0]
    return dict(nodes=nodes, tets=np.array([[0, 1, 2, 3], [4, 5, 6, 7]], np.int64))


def sliver():
    nodes = np.array([[0.0, 0, 0], [10, 0, 0], [0, 10, 0], [3, 3, 0.2]])
    return dict(vertices_mm=nodes.copy(), nodes=nodes)


def tiny():
    nodes = np.array([[0.0, 0, 0], [1, 0, 0], [0, 1, 0], [0, 0, 1]]) * 0.05
    return dict(vertices_mm=nodes.copy(), nodes=nodes)


def flipped():
    a = corner_tet()
    tets = a["tets"][:, [0, 2, 1, 3]]
    return dict(tets=tets, own_bary=np.eye(4)[:, [0, 2, 1, 3]])  # same points, orientation reversed


def three_on_a_face():
    a = corner_tet()
    nodes = np.r_[a["nodes"], [[3.0, 3, 5], [2.0, 4, 6]]]
    return dict(nodes=nodes, tets=np.array([[0, 1, 2, 3], [0, 1, 2, 4], [0, 1, 2, 5]], np.int64))


BAD_MESHES = {
    "pieces": two_tets_one_face_surface,
    "unowned_rows": lambda: dict(own_tet=np.array([0, 0, -1, 0])),
    "unowned_rows ": lambda: dict(own_tet=np.array([0, 0, 0, 7])),
    "unowned_rows  ": lambda: dict(own_bary=np.array([[1.0, 0, 0, 0], [0, 1, 0, 0], [0, 0, 1, 0], [np.nan, 0, 0, 1]])),
    "unowned_rows   ": lambda: dict(own_tet=np.zeros(3, np.int64)),
    "ownership_rest": lambda: dict(own_bary=np.array([[0.9, 0.1, 0, 0], [0, 1, 0, 0], [0, 0, 1, 0], [0, 0, 0, 1]])),
    "ownership_rest ": lambda: dict(own_bary=np.array([[1.0, 0, 0, 0], [0, 1, 0, 0], [0, 0, 1, 0], [0, 0, 0, 1.01]])),
    "positive_volume": flipped,
    "min_volume": tiny,
    "min_dihedral": sliver,
    "face_multiplicity": three_on_a_face,
}


@pytest.mark.parametrize("label", list(BAD_MESHES))
def test_check_mesh_names_the_broken_invariant(label):
    changes = BAD_MESHES[label]()
    with pytest.raises(tetgen.GenerationError) as err:
        check(**changes)
    assert err.value.check == label.strip()


def test_the_sliver_and_the_tiny_tet_of_the_table_are_what_they_say():
    """Guards the table with the repo's own quality measure: the sliver has volume above the floor and a dihedral below 5
    degrees; the tiny tet has a good shape and a volume below the floor."""
    for changes, small_volume in ((sliver(), False), (tiny(), True)):
        q = tetmesh.quality(tetmesh.TetMesh(changes["nodes"], corner_tet()["tets"]))
        assert (q.min_tet_volume_mm3 <= tetmesh.MIN_TET_VOLUME_MM3) is small_volume
        assert (q.min_dihedral_deg <= tetmesh.MIN_DIHEDRAL_DEG) is (not small_volume)


def test_face_multiplicity_is_a_welded_rule_only():
    changes = three_on_a_face()
    out = check(**changes, split_openings=True)
    assert out["pieces"] == 1
    with pytest.raises(tetgen.GenerationError) as err:
        check(**changes, split_openings=False)
    assert err.value.check == "face_multiplicity"


@pytest.mark.parametrize("tips, split", [([1, 0], True), ([0, 0], True), ([1], True), ([-1], True), ([0], False)])
def test_check_mesh_refuses_a_bad_tip_set(tips, split):
    with pytest.raises(tetgen.GenerationError) as err:
        check(tip_tets=np.array(tips, np.int64), split_openings=split)
    assert err.value.check == "tip_set"


def test_a_good_tip_set_passes_in_split_mode():
    assert check(tip_tets=np.array([0], np.int64), split_openings=True)["pieces"] == 1


def test_an_extrapolated_row_is_counted_and_never_clipped():
    """Row 3 of the corner tet moved to (0, 0, 15): bary (-0.5, 0, 0, 1.5) reproduces it."""
    args = corner_tet()
    V = args["vertices_mm"].copy()
    V[3, 2] = 15.0
    bary = np.eye(4)
    bary[3] = [-0.5, 0.0, 0.0, 1.5]
    out = check(vertices_mm=V, own_bary=bary)
    assert out["extrapolated_rows"] == 1 and out["min_bary"] == -0.5


@pytest.mark.parametrize("kept, surface", [(98.0, 100.0), (102.0, 100.0), (1.0, 0.0), (1.0, -5.0), (1.0, float("nan")),
                                           (float("nan"), 1.0)])
def test_the_material_volume_check_refuses_more_than_one_percent_off(kept, surface):
    with pytest.raises(tetgen.GenerationError) as err:
        tetgen.check_material_volume(kept, surface)
    assert err.value.check == "material_volume"


@pytest.mark.parametrize("kept, surface", [(100.0, 100.0), (99.5, 100.0), (100.9, 100.0)])
def test_the_material_volume_check_passes_within_one_percent_and_returns_the_ratio(kept, surface):
    assert tetgen.check_material_volume(kept, surface) == pytest.approx(kept / surface, rel=1e-12)


def test_generate_calls_the_checks_with_the_numbers_it_found(monkeypatch):
    """The checks are not dead code: generate hands the fine layer's kept volume and the surface volume (an independent
    divergence-theorem sum) to check_material_volume and the final arrays to check_mesh."""
    V, flat, off, cell = s.load_synth("syn_fin")
    seen = {}
    real_volume, real_mesh = tetgen.check_material_volume, tetgen.check_mesh

    def volume(kept, surface, *rest, **kwargs):
        seen["volume"] = (kept, surface)
        return real_volume(kept, surface, *rest, **kwargs)

    def mesh_check(*args, **kwargs):
        seen["mesh"] = (args, kwargs)
        return real_mesh(*args, **kwargs)
    monkeypatch.setattr(tetgen, "check_material_volume", volume)
    monkeypatch.setattr(tetgen, "check_mesh", mesh_check)
    mesh = tetgen.generate(V, flat, off, cell, True)
    kept, surface = seen["volume"]
    assert surface == pytest.approx(s.surface_volume(V, flat, off), rel=1e-12) and abs(kept / surface - 1) <= 0.01
    assert mesh.meta["checks"]["material_mm3"] == kept and mesh.meta["checks"]["surface_mm3"] == surface
    assert "mesh" in seen
    for key in ("pieces", "surface_pieces", "extrapolated_rows", "min_bary", "min_volume_mm3", "min_dihedral_deg"):
        assert key in mesh.meta["checks"]


@pytest.mark.parametrize("name", ["check_material_volume", "check_mesh"])
def test_a_failing_check_stops_generate_with_that_checks_name(monkeypatch, name):
    def boom(*args, **kwargs):
        raise tetgen.GenerationError("min_dihedral", "forced", value=1.0) if name == "check_mesh" else \
            tetgen.GenerationError("material_volume", "forced", value=1.0)
    monkeypatch.setattr(tetgen, name, boom)
    err = refused("min_dihedral" if name == "check_mesh" else "material_volume", *s.load_synth("syn_fin"), True)
    assert "forced" in str(err)


# --- the material-volume tolerance (CR-4): the check is reachable by input, and S1's shapes need it off ---------------------------


def test_a_shape_that_keeps_82_percent_of_its_volume_is_refused_by_default():
    """syn_planeY_grid in split mode: the reference kept 0.8172 of the surface volume (S1's stats). Default tolerance is 1 %."""
    V, flat, off, cell = s.load_synth("syn_planeY_grid")
    err = refused("material_volume", V, flat, off, cell, True)
    assert err.details["kept"] / err.details["surface"] == pytest.approx(0.8172, abs=5e-4)
    assert err.details["surface"] == pytest.approx(s.surface_volume(V, flat, off), rel=1e-9)


@pytest.mark.parametrize("tolerance, ok", [(0.10, False), (0.19, True), (None, True)])
def test_the_tolerance_is_the_callers_to_widen_or_switch_off(tolerance, ok):
    V, flat, off, cell = s.load_synth("syn_planeY_grid")
    if ok:
        mesh = tetgen.generate(V, flat, off, cell, True, material_tolerance=tolerance)
        assert mesh.meta["checks"]["material_mm3"] / mesh.meta["checks"]["surface_mm3"] == pytest.approx(0.8172, abs=5e-4)
    else:
        refused("material_volume", V, flat, off, cell, True, material_tolerance=tolerance)


@pytest.mark.parametrize("tolerance", [0.0, -0.1, float("nan"), float("inf"), "1 %", True])
def test_a_nonsense_tolerance_is_an_invalid_input(tolerance):
    refused("invalid_input", **with_(material_tolerance=tolerance))


# --- determinism, progress, inputs left alone --------------------------------------------------------------------------------


@pytest.mark.parametrize("name", CHEAP)
@pytest.mark.parametrize("mode", ["split", "welded"])
def test_two_calls_on_the_same_input_give_the_same_bytes(name, mode):
    V, flat, off, cell = s.load_synth(name)
    a = tetmesh.dumps_generated(s.gen(V, flat, off, cell, s.MODES[mode]))
    b = tetmesh.dumps_generated(s.gen(V.copy(), flat.copy(), off.copy(), cell, s.MODES[mode]))
    assert a == b
    text = a.decode("utf-8")
    assert re.search(r"[A-Za-z]:[\\/]|/tmp/|\d{4}-\d\d-\d\dT|[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-", text) is None


def test_the_input_arrays_are_not_modified():
    V, flat, off, cell = s.load_synth("syn_fin")
    before = [a.copy() for a in (V, flat, off)]
    tetgen.generate(V, flat, off, cell, True)
    assert all(np.array_equal(a, b) for a, b in zip((V, flat, off), before, strict=True))


def test_progress_is_called_never_changes_the_result_and_a_cancel_propagates():
    V, flat, off, cell = s.load_synth("syn_fin")
    steps = []
    with_progress = tetgen.generate(V, flat, off, cell, False, progress=steps.append)
    assert steps and all(isinstance(x, str) and x for x in steps)
    assert tetmesh.dumps_generated(with_progress) == tetmesh.dumps_generated(tetgen.generate(V, flat, off, cell, False))

    def cancel(_step):
        raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        tetgen.generate(V, flat, off, cell, False, progress=cancel)


def test_the_returned_document_fields_follow_the_api():
    V, flat, off, cell = s.load_synth("syn_planeX_half")
    mesh = s.gen(V, flat, off, cell, True)
    meta = mesh.meta
    assert (meta["format"], meta["format_version"], meta["kind"], meta["generator"]) == ("asrp-tetmesh", 2, "generated", "asrp-tetgen/1")
    assert (meta["units"], meta["up_axis"], meta["mm_per_scene_unit"]) == ("mm", "z", 1.0)
    from asrp_core import scene_view

    assert meta["source"] == {"surface_reference_sha256": scene_view.reference_sha256(V, s.faces_of(flat, off)),
                              "vertex_count": len(V), "face_count": len(off) - 1}
    assert meta["params"]["cell_mm"] == cell and meta["params"]["split_openings"] is True and meta["params"]["midline_x_mm"] == 0.0
    assert meta["params"]["origin_mm"] == [0.0, V[:, 1].min(), V[:, 2].min()]
    assert set(meta) == {k for k in s.KEYS if k not in ("nodes", "tets", "ownership", "tip_tets")}
    # the digests of the document are the ones the REPORT defines, recomputed here
    assert meta["content_sha256"] == tetmesh.content_sha256(mesh.nodes, mesh.tets)
    assert meta["ownership_sha256"] == s.ownership_sha(mesh.own_tet, mesh.own_bary)
    doc = json.loads(tetmesh.dumps_generated(mesh))
    assert s.seal(json.loads(json.dumps(doc))) == doc  # all three stored digests recompute from the stored fields
    assert tetmesh.loads_generated(tetmesh.dumps_generated(mesh)).meta == meta


# --- mirror equivariance through the product API (acceptance 4, DESIGN 8 / addendum item 6) -----------------------------------


@pytest.mark.parametrize("name", CHEAP)
@pytest.mark.parametrize("mode", ["split", "welded"])
def test_the_mesh_of_the_mirrored_surface_is_the_mirror_of_the_mesh(name, mode):
    a, b = s.run(name, mode), s.run(name, mode, mirror=True)
    result = s.mirror_judge(a, b)
    assert result["verdict"] == "MIRROR", result


def test_the_mirror_judge_rejects_swapped_ownership_of_a_coincident_pair():
    """Known-bad: in split mode two touching boxes have rows at the same coordinates, each owned by its own box's copy. Swapping
    the owners of one such pair in the mirrored mesh keeps the node multiset and the incidence but not the ownership."""
    name = "syn_planeX_grid"
    V = s.load_synth(name)[0]
    a, b = s.run(name, "split"), s.run(name, "split", mirror=True)
    assert s.mirror_judge(a, b)["verdict"] == "MIRROR"
    pairs = [(i, j) for i in range(len(V)) for j in range(i + 1, len(V)) if np.array_equal(V[i], V[j])]
    assert pairs, "guard: the shape has coincident rows"
    i, j = pairs[0]
    assert a.own_tet[i] != a.own_tet[j], "guard: split mode gives the two rows different owners"
    bad = tetmesh.GeneratedMesh(b.nodes, b.tets, b.own_tet.copy(), b.own_bary.copy(), b.tip_tets, b.meta)
    bad.own_tet[[i, j]] = bad.own_tet[[j, i]]
    bad.own_bary[[i, j]] = bad.own_bary[[j, i]]
    assert s.mirror_judge(a, bad)["verdict"] != "MIRROR"


def test_the_mirror_judge_rejects_a_wrong_tip_set_and_a_moved_node():
    a, b = s.run("syn_dumbbell_short", "split"), s.run("syn_dumbbell_short", "split", mirror=True)
    assert len(a.tip_tets) > 0 and s.mirror_judge(a, b)["verdict"] == "MIRROR"
    no_tips = tetmesh.GeneratedMesh(b.nodes, b.tets, b.own_tet, b.own_bary, np.zeros(0, np.int64), b.meta)
    assert s.mirror_judge(a, no_tips)["verdict"] != "MIRROR"
    nodes = b.nodes.copy()
    nodes[0, 1] += 1e-6
    moved = tetmesh.GeneratedMesh(nodes, b.tets, b.own_tet, b.own_bary, b.tip_tets, b.meta)
    assert s.mirror_judge(a, moved)["verdict"] != "MIRROR"
