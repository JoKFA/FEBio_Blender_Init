"""T-57 S2: the sample T-49 (the reader that moves display vertices with a tet solution) will be built against.

The implementer of S2 delivers `tests/fixtures/t57/t49_sample/` made with the real generator from synthetic inputs (no lab data):

    mouth.tetmesh.json + mouth.surface.npz   a genus-1 mouth, split mode (rows at the same coordinates, owned from both sides, tips)
    fold.tetmesh.json  + fold.surface.npz    a fold, welded mode
    expect.json  {"mouth": {"coincident_pairs": [[rowA, rowB, shares_node], ...], "triangle_face": i, "extrapolated_row": r},
                  "fold":  {"coincident_pairs": [[rowA, rowB, shares_node], ...], "triangle_face": i, "extrapolated_row": r}}
    (npz members `V` (N,3) f8 mm, `flat`, `offsets` int64 in the original row and polygon order)

Nothing in expect.json is trusted: each claim is re-derived below from the surface rows and the document. The expected displaced
positions come from the construction (an affine node field moves every row by the same affine map, because the weights sum to 1 and
a row's rest position is the weighted node sum), not from the code that reads the document. These tests are not skipped when the
sample is missing: they stay red until it is delivered.
"""

import json
from pathlib import Path

import numpy as np
import pytest
import t57_support as s

pytest.importorskip("asrp_core.tetgen")
from asrp_core import scene_view, tetmesh  # noqa: E402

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


def coincident_pairs(V):
    """All pairs of rows with exactly equal coordinates, found without the sample's own list."""
    order = np.lexsort(V.T[::-1])
    out = []
    for a, b in zip(order[:-1], order[1:], strict=True):
        if np.array_equal(V[a], V[b]):
            out.append((int(min(a, b)), int(max(a, b))))
    return sorted(out)


def affine(p):
    M = np.array([[1.10, 0.05, -0.02], [0.03, 0.95, 0.04], [-0.01, 0.02, 1.20]])
    return p @ M.T + np.array([1.5, -2.0, 0.75])


@pytest.mark.parametrize("name", NAMES)
def test_the_sample_surface_and_document_belong_together(name):
    mesh, V, flat, off = load(name)
    src = mesh.meta["source"]
    assert (src["vertex_count"], src["face_count"]) == (len(V), len(off) - 1)
    assert src["surface_reference_sha256"] == scene_view.reference_sha256(V, s.faces_of(flat, off))
    assert len(mesh.own_tet) == len(V) and mesh.own_bary.shape == (len(V), 4)
    assert flat.max() < len(V) and off[0] == 0 and off[-1] == len(flat)
    assert np.abs(s.rest_rows(mesh) - V).max() <= 1e-9
    assert s.surface_volume(V, flat, off) > 0  # outward windings
    assert mesh.meta["params"]["split_openings"] is (name == "mouth")
    assert (len(mesh.tip_tets) > 0) is (name == "mouth") and (mesh.meta["openings"] != []) is (name == "mouth")


def test_the_mouth_is_a_genus_one_surface_with_coincident_rows():
    mesh, V, flat, off = load("mouth")
    pairs = coincident_pairs(V)
    assert len(pairs) >= 4, "guard: the mouth has several coincident row pairs"
    # genus from Euler: V - E + F = 2 - 2g on the welded vertex set (coincident rows count as one vertex)
    key = {}
    ids = np.array([key.setdefault(tuple(r), len(key)) for r in V.tolist()])
    edges = {frozenset((ids[f[i]], ids[f[(i + 1) % len(f)]])) for f in s.faces_of(flat, off) for i in range(len(f))}
    chi = len(set(ids[np.unique(flat)].tolist())) - len(edges) + (len(off) - 1)
    assert chi == 0, f"Euler characteristic {chi}: not genus 1"


@pytest.mark.parametrize("name", NAMES)
def test_every_claimed_coincident_pair_is_one_and_its_flag_is_the_tet_sharing(name):
    mesh, V, flat, off = load(name)
    truth = set(coincident_pairs(V))
    claimed = expect(name)["coincident_pairs"]
    assert claimed, "the sample names at least one coincident pair"
    for a, b, shares in claimed:
        assert (a, b) in truth, f"rows {a},{b} are not at the same coordinates"
        ta, tb = set(mesh.tets[mesh.own_tet[a]].tolist()), set(mesh.tets[mesh.own_tet[b]].tolist())
        assert bool(ta & tb) is bool(shares)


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


def test_the_sample_documents_are_the_generators_own_bytes():
    """The sample is made by the real generator: reading and writing again gives the same bytes."""
    for name in NAMES:
        path = SAMPLE / f"{name}.tetmesh.json"
        assert path.is_file(), f"the T-49 sample is not delivered: {path}"
        data = Path(path).read_bytes()
        assert tetmesh.dumps_generated(tetmesh.loads_generated(data)) == data
