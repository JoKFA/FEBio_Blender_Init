"""T-55 session tree and joined playback (store-and-results-interface.md 2.9 `session list-states`, 2.6
`export-playback --with-ancestors`; sessions-and-results.md section 1). The chain is tests/t47_session.py's
root (frames 0-8) -> A (9-13) -> B (14-16): a child publishes parent_end + 1 .. end_frame, the parent's last frame stays
the parent's. Waits for: `session list-states` and `--with-ancestors`."""

import shutil

import c02_support as c
import numpy as np
import pytest
import t47_session as ts
import test_t55_support as sup

SPANS = {"root": (0, ts.ROOT_END), "a": (ts.ROOT_END + 1, ts.A_END), "b": (ts.A_END + 1, ts.B_END)}


@pytest.fixture(scope="module")
def w(tmp_path_factory):
    return sup.world(tmp_path_factory)


@pytest.fixture(scope="module")
def chain(w):
    return ts.session(w, "t55tree", chain=("root", "a", "b"))


def listing(s):
    return c.ok(c.cli("session", "list-states", s.path))


def test_list_states_gives_the_tree_with_published_frames_sorted_by_state_id(w, chain):
    out = listing(chain)
    assert out["session_id"] == chain.id and out["current_state_id"] == chain.states["b"]
    ids = {n: chain.states[n] for n in SPANS}
    assert [e["state_id"] for e in out["states"]] == sorted(ids.values())
    by_id = {e["state_id"]: e for e in out["states"]}
    parents = {"root": None, "a": "root", "b": "a"}
    for name, (start, end) in SPANS.items():  # the child's start is NOT its segment's start_frame (the seam frame is the parent's)
        e = by_id[ids[name]]
        assert (e["parent_state_id"], e["start_frame"], e["end_frame"]) == (
            ids[parents[name]] if parents[name] else None, start, end), name
    assert out.get("missing_parent_ids", []) == []


def test_an_empty_session_lists_no_states(w):
    path = sup.short(w, "e")
    c.ok(ts.create(w.revision, w.store, path, w.env, profile=w.profile))
    out = c.ok(c.cli("session", "list-states", path))
    assert out["states"] == [] and out["current_state_id"] is None


def test_a_missing_parent_is_listed_by_its_id_not_refused(w, chain):
    copy = sup.copy_session(w, chain)
    shutil.rmtree(ts.sd(copy, "root"))
    out = listing(copy)
    assert out["missing_parent_ids"] == [chain.states["root"]]
    by_id = {e["state_id"]: e for e in out["states"]}
    assert set(by_id) == {chain.states["a"], chain.states["b"]}
    assert by_id[chain.states["a"]]["parent_state_id"] == chain.states["root"]  # the original parent id, kept


def test_the_listing_needs_no_continuation_cache(w, chain):
    copy = sup.copy_session(w, chain)
    for name in SPANS:
        c.ok(ts.clear(copy, name, w.env))
    assert listing(copy) == listing(chain)


def test_listing_refusals(w, chain):
    sup.refusal(c.cli("session", "list-states", w.tmp / "nowhere"), "missing")
    sup.refusal(c.cli("session", "list-states"), "usage", 2)


# --- the joined playback ----------------------------------------------------------------------------------------------


def playback(w, s, name, out, *more):
    arr, surface = sup.array_of(s, name, w.ids[ts.TISSUE], "final")
    proc = c.cli("results", "export-playback", sup.results_path(s, name), "--object", w.ids[ts.TISSUE],
                 "--surface", surface, "--layer", "final", "--out", out, *more)
    return proc, surface


def test_with_ancestors_joins_root_to_leaf_with_each_seam_frame_once(w, chain):
    out = sup.short(w, "p")
    proc, _ = playback(w, chain, "b", out, "--with-ancestors")
    res = c.ok(proc)
    assert {"manifest", "receipt_sha256", "results_sha256"} <= set(res)
    header, data = sup.read_pc2(out / "playback.pc2")
    want = np.concatenate([sup.array_of(chain, n, w.ids[ts.TISSUE], "final")[0] for n in ("root", "a", "b")])
    # 17 frames, not 19: the parent's last frame belongs to the parent. A joiner that kept both copies of a seam,
    # dropped a segment, or reordered them (children first) differs in count or in rows.
    assert (header["samples"], header["points"], header["start"], header["rate"]) == (17, want.shape[1], 0.0, 1.0)
    assert data.shape == want.shape and np.array_equal(data, want.astype("<f4"))
    assert res["results_sha256"] == c.sha(sup.results_path(chain, "b").read_bytes())
    receipt = (out / "playback.json").read_text(encoding="utf-8")
    assert '"lineage"' in receipt
    at = [receipt.index(chain.states[n]) for n in ("root", "a", "b")]
    assert at == sorted(at), "lineage runs from the root to the leaf"
    for n in ("root", "a", "b"):
        assert c.sha(sup.results_path(chain, n).read_bytes()) in receipt


def test_without_the_flag_a_state_exports_its_own_frames_and_needs_no_parent(w, chain):
    copy = sup.copy_session(w, chain)
    shutil.rmtree(ts.sd(copy, "root"))
    shutil.rmtree(ts.sd(copy, "a"))
    out = sup.short(w, "p")
    c.ok(playback(w, copy, "b", out)[0])
    header, data = sup.read_pc2(out / "playback.pc2")
    assert header["samples"] == 3 and np.array_equal(data, sup.array_of(chain, "b", w.ids[ts.TISSUE], "final")[0].astype("<f4"))
    with_flag, _ = playback(w, copy, "b", sup.short(w, "p"), "--with-ancestors")
    sup.refusal(with_flag, "missing")  # a parent that is gone is named, not skipped


def test_with_ancestors_refuses_a_state_package(w, chain):
    package = sup.short(w, "x")
    c.ok(c.cli("results", "export-state", sup.results_path(chain, "b"), "--out", package))
    arr, surface = sup.array_of(chain, "b", w.ids[ts.TISSUE], "final")
    out = sup.short(w, "p")
    proc = c.cli("results", "export-playback", package / "results.json", "--object", w.ids[ts.TISSUE],
                 "--surface", surface, "--layer", "final", "--out", out, "--with-ancestors")
    sup.refusal(proc)  # the page: the input must be a live state; the code is not named
    assert not (out / "playback.pc2").exists()
