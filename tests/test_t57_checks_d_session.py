"""T-57 S4, heavy tier: check (d) under policy /2 through the real entries, on a split generated mesh (card T-57 acceptance
5). `scene edit set_tet_mesh` publishes the generated mesh of the committed T-49 sample `mouth` (genus 1; 27 tip tets),
`session create` and `session advance` run it with the stand-in solver, whose `push` moves chosen nodes after a chosen
frame. Names, refusal places and report keys are pinned in E:\\audit\\asrp_t57\\s4\\API_S4.md.

The pushes are found here by hand arithmetic on the committed document (own determinant formula, never the product's
volume code): one that drives only tip tets past 2.0 (publishes, reported `volume_ratio_at_tip`), one that drives a
non-tip tet past 2.0 (refused), one that drives a tet below 0.5 (refused), and on the welded sample `fold` (empty tip
set) one that drives a tet past 2.0 (refused). The push starts at frame 5 of a child segment (frames 4..6), so a frame
named in a result must be absolute: 5 or 6, never a row number. The same displacements through `evaluate` under /1 only
warn, which is how a /1 session judged them (a /1 session cannot be advanced any more).
"""

import itertools
import json
from pathlib import Path
from types import SimpleNamespace

import c02_support as c
import numpy as np
import pytest
import t47_session as ts
import t57_store as s
import test_t57_build as tb

from asrp_core import session_checks
from asrp_core.revision_store import RevisionError

P1, P2 = "asrp-session-checks/1", "asrp-session-checks/2"
FIRST_PUSHED, LAST = 5, 6  # the child segment runs 3..end; the push is on from frame 5 (absolute) to its end
ROOT = ts.segment(0, 3, initialization={"kind": "gravity", "settle_until_frame": 3})
DIRECTIONS = ([1, 0, 0], [-1, 0, 0], [0, 1, 0], [0, -1, 0], [0, 0, 1], [0, 0, -1], [1, 1, 1], [-1, -1, 1])
MAGNITUDES = (1.0, 2.0, 3.0, 4.0, 5.0, 6.0, 8.0, 10.0, 12.0)


# --- hand arithmetic on a document: ratios of every tet after moving some nodes (determinants, not the product's code) --


def ratios(nodes, tets, moved: dict) -> np.ndarray:
    def det(x):
        a = x[tets]
        return np.linalg.det(np.stack([a[:, 1] - a[:, 0], a[:, 2] - a[:, 0], a[:, 3] - a[:, 0]], axis=1))

    after = nodes.copy()
    for n, v in moved.items():
        after[n] = nodes[n] + v
    return det(after) / det(nodes)


def above(r, bound=2.0) -> set:
    return set(np.flatnonzero(r > bound).tolist())


def clear_of_the_bounds(r) -> bool:
    """No tet within 5% of 2.0 or of 0.5, so the arithmetic and the product cannot disagree on a hair."""
    return not (((r > 1.95) & (r <= 2.1)) | ((r > 0.45) & (r < 0.55))).any()


def push_for(doc, kind: str):
    """(moved nodes in mm, tets expected above 2.0, tets expected below 0.5) of the first displacement of the kind:
    `tip` (something above 2.0, only tip tets, nothing below 0.5), `non_tip` (only non-tip tets above 2.0), `any` (a tet
    above 2.0, nothing below 0.5; for a welded mesh), `low` (a tet below 0.5, nothing above 2.0)."""
    nodes, tets, tips = doc.nodes, doc.tets, set(doc.tip_tets.tolist())
    if kind == "tip":
        for t in sorted(tips):
            centre = nodes[tets[t]].mean(axis=0)
            for size in (1, 2):
                for sub in itertools.combinations([int(x) for x in tets[t]], size):
                    for f in (0.5, 0.8, 1.0, 1.5):
                        moved = {n: f * (nodes[n] - centre) for n in sub}
                        r = ratios(nodes, tets, moved)
                        if above(r, 2.1) and above(r) <= tips and r.min() > 0.55 and clear_of_the_bounds(r):
                            return moved, above(r), set()
    for n in range(len(nodes)):
        for d in DIRECTIONS:
            for mag in MAGNITUDES:
                moved = {n: np.array(d, float) / np.linalg.norm(d) * mag}
                r = ratios(nodes, tets, moved)
                if not clear_of_the_bounds(r):
                    continue
                over, under = above(r), set(np.flatnonzero(r < 0.5).tolist())
                if kind == "non_tip" and over and not over & tips and not under:
                    return moved, over, set()
                if kind == "any" and over and not under:
                    return moved, over, set()
                if kind == "low" and under and not over and r.min() > 0.1:
                    return moved, set(), under
    pytest.fail(f"no {kind} displacement found on the committed mesh: the helper search is wrong")


def spec_of(record, moved) -> dict:
    """The stand-in's `push` of the moved nodes (mm -> febio length) from FIRST_PUSHED on; node k is febio id first + k."""
    k = record["physics_length_scale"]
    first = ts.START_ID  # the profile of write_profile numbers nodes and elements from START_ID
    return {"push": {"from_time": ts.frame_time(FIRST_PUSHED),
                     "nodes": {str(first + n): [float(x) * k for x in v] for n, v in moved.items()}}}


class Case:
    """One sample as a published split (or welded) scene with its build record, the stand-in solver and a session maker."""

    def __init__(self, tmp: Path, name: str, split: bool):
        self.tmp = tmp
        self.world = tb.World(tmp, name, split)
        self.doc, _ = s.document(self.world.store, self.world.tissue)
        self.snap, _, _ = self.world.built()
        self.oid = self.world.oid
        self.env = ts.standin(tmp / "febio")
        self.profile = ts.write_profile(tmp / "profile")
        self.counter = 0

    def session(self):
        self.counter += 1
        path = self.tmp / f"s{self.counter}"
        created = c.ok(ts.create(self.world.rev, self.world.store, path, self.env, profile=self.profile))
        seg = ts.write_segment(self.tmp / "seg", f"root{self.counter}.json", ROOT)
        return path, created, c.ok(ts.advance(path, "root", seg, self.env))["state_id"]

    def attempt(self, session: Path, parent: str, moved, tag: str, end: int = LAST):
        """A child advance (frames 4..end) with the push: (process, published states before, current pointer before).
        Each case ends on its own frame: an identical request on the same parent is reused, not run again."""
        before = (ts.published_states(session), ts.current(session))
        env = ts.spec_env(self.env, self.tmp / "specs", spec_of(self.snap.record, moved), tag)
        seg = ts.write_segment(self.tmp / "seg", f"{tag}.json", ts.segment(3, end))
        return ts.advance(session, parent, seg, env), before

    def refused_at_d(self, proc, session: Path, before, allowed: set, end: int = LAST):
        err = c.error(proc)
        assert (err["code"], err["at"]) == ("invalid", f"checks.json#/objects/{self.oid}/checks/d"), err
        assert err["actual"]["tet"] in allowed and err["actual"]["element"] == ts.START_ID + err["actual"]["tet"], err
        assert err["actual"]["frame"] in range(FIRST_PUSHED, end + 1), err  # an absolute frame, not a row number
        assert (ts.published_states(session), ts.current(session)) == before, "nothing was published"


@pytest.fixture(scope="module")
def mouth(tmp_path_factory):
    case = Case(tmp_path_factory.mktemp("s4m"), "mouth", True)
    case.path, case.created, case.root = case.session()
    return case


# --- the real entry -------------------------------------------------------------------------------------------------------


def test_the_split_mesh_is_marked_and_a_new_session_pins_policy_two(mouth):
    info = next(m for m in mouth.snap.record["meshes"] if m["object_id"] == mouth.oid)
    assert info["kind"] == "generated" and info["tip_tets"] == mouth.doc.tip_tets.tolist() and info["tip_tets"], info
    assert json.loads((mouth.path / "session.json").read_bytes())["policy"] == P2
    state = ts.state_dir(mouth.path, mouth.root)
    assert json.loads((state / "state.json").read_bytes())["identity"]["policy"] == P2
    listed = next(e for e in json.loads((state / "results.json").read_bytes())["evidence"] if e["path"] == "checks.json")
    assert listed["format"] == P2


def test_only_tip_tets_past_two_publish_with_the_tip_report_and_survive_inspect_deep_audit_and_export(mouth, tmp_path):
    moved, over, _ = push_for(mouth.doc, "tip")
    assert over and over <= set(mouth.doc.tip_tets.tolist()), "the helper's own arithmetic: only tips are above 2.0"
    proc, _ = mouth.attempt(mouth.path, mouth.root, moved, "tip")
    out = c.ok(proc)
    assert out["warnings"] == ["volume_ratio_at_tip"], out
    state = ts.state_dir(mouth.path, out["state_id"])
    report = json.loads((state / "checks.json").read_bytes())
    (entry,) = [w for w in report["warnings"] if w["code"] == "volume_ratio_at_tip"]
    r = ratios(mouth.doc.nodes, mouth.doc.tets, moved)
    assert entry["tets"] == len(over) and entry["count"] == 2 * len(over)  # frames 5 and 6 carry the same push
    assert entry["worst"]["tet"] == int(np.argmax(r)) and entry["worst"]["element"] == ts.START_ID + int(np.argmax(r))
    assert entry["worst"]["ratio"] == pytest.approx(r.max(), rel=1e-6) and entry["worst"]["frame"] in (FIRST_PUSHED, LAST)
    assert {x["frame"] for x in entry["examples"]} == {FIRST_PUSHED, LAST}
    corners = mouth.doc.nodes[mouth.doc.tets]
    rest = np.linalg.det(corners[:, 1:] - corners[:, :1]) / 6  # own determinant: rest volume of every tet, mm^3
    assert entry["over_limit_rest_volume_mm3"] == pytest.approx(rest[sorted(over)].sum(), rel=1e-6)
    assert report["objects"][mouth.oid]["checks"]["d"]["passed"] is True
    manifest = c.ok(c.cli("results", "inspect", state))
    assert "volume_ratio_at_tip" in [w["code"] for w in manifest["status"]["warnings"]]
    assert c.ok(c.cli("results", "inspect", "--deep", state)) == manifest  # replayed with the policy the state pinned
    pack = tmp_path / "pack"
    c.ok(c.cli("results", "export-state", state, "--out", pack))
    listed = next(e for e in json.loads((pack / "results.json").read_bytes())["evidence"] if e["path"] == "checks.json")
    assert listed["format"] == P2 and c.ok(c.cli("results", "inspect", pack))["subject"]["state_id"] == out["state_id"]


def test_a_non_tip_tet_past_two_is_refused_and_nothing_is_published(mouth):
    moved, over, _ = push_for(mouth.doc, "non_tip")
    assert over and not over & set(mouth.doc.tip_tets.tolist())
    proc, before = mouth.attempt(mouth.path, mouth.root, moved, "non_tip", end=7)
    mouth.refused_at_d(proc, mouth.path, before, over, end=7)


def test_a_tet_below_half_is_refused_even_though_policy_one_only_warned(mouth):
    moved, _, under = push_for(mouth.doc, "low")
    proc, before = mouth.attempt(mouth.path, mouth.root, moved, "low", end=8)
    mouth.refused_at_d(proc, mouth.path, before, under, end=8)


def test_on_a_welded_generated_mesh_every_tet_past_two_is_refused(tmp_path):
    fold = Case(tmp_path, "fold", False)
    assert next(m for m in fold.snap.record["meshes"] if m["object_id"] == fold.oid)["tip_tets"] == []
    moved, over, _ = push_for(fold.doc, "any")
    path, _, root = fold.session()
    proc, before = fold.attempt(path, root, moved, "welded")
    fold.refused_at_d(proc, path, before, over)


@pytest.mark.parametrize("kind", ["non_tip", "low"])
def test_the_same_displacements_only_warn_under_policy_one_and_fail_under_policy_two(mouth, kind):
    """What a /1 session did with these inputs, replayed through `evaluate` with the real build record and mesh (the
    displacement of the refused case above, on frames 0..6 with the push from frame 5)."""
    moved, _, _ = push_for(mouth.doc, kind)
    nodes, oid = mouth.snap.meshes[mouth.oid].nodes, mouth.oid
    frames = list(range(LAST + 1))
    stack = np.repeat(nodes[None], len(frames), axis=0)
    for n, v in moved.items():
        stack[FIRST_PUSHED:, n] += v
    shell = SimpleNamespace(**{**vars(mouth.snap), "embeddings": {oid: {}}, "attachments_by_id": {}})
    args = (shell, dict(initialization=None, landmarks={}), frames, {}, np.zeros((len(frames), 0, 3)), {oid: stack}, {}, {})
    codes = {w["code"] for w in session_checks.evaluate(*args, policy=P1)["warnings"]}
    assert "volume_ratio_out_of_range" in codes and codes.isdisjoint({"volume_ratio_at_tip", "volume_ratio_unmarked_mesh"})
    with pytest.raises(RevisionError) as caught:
        session_checks.evaluate(*args, policy=P2)
    assert caught.value.details["code"] == "invalid" and caught.value.details["at"].endswith(f"{oid}/checks/d")
