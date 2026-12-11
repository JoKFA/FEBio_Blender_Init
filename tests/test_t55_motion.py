"""T-55 motion commands (ADR-66 point 2; store-and-results-interface.md 2.1 and 3.1): `convert-motion`, `list-motions`,
`set-motion-title`, and the rule that title and source stay out of the state identity. Synthetic scene of
tests/t47_session.py (two hinge drivers, `head` and `plate_drive`, and a blend, `corner_drive`).
Not covered, for lack of a ruling (see the report): a successful `convert-motion`, whose column identity of a scene's
landmarks the pages do not give. Waits for: the three new synopses; title/source in a segment."""

import json
import pickle
import uuid

import c02_support as c
import numpy as np
import pytest
import t47_session as ts
import test_t55_support as sup

STEPS, NUMBERS = 4, 3603  # a lab step: 900 lip + 3 jaw + 3 x 900 numbers (docs/03)
JOB, RUN = "job_000001-000001", "000001-000002"


@pytest.fixture(scope="module")
def w(tmp_path_factory):
    return sup.world(tmp_path_factory)


def lab_table(root, name="dataV22_AU0_neutral to dataV22_phoneme_AA", *, wrapped=False):
    body = {"deformation_paths": {name: f"//lab-server/share/results/{JOB}/{RUN}"}, "state_map": {"rest": "dataV22_AU0_neutral"}}
    path = root / "table.json"
    path.write_text(json.dumps({"transitions": body} if wrapped else body), encoding="utf-8")
    return path


def lab_motion(root):
    folder = root / "lab" / JOB / RUN
    folder.mkdir(parents=True, exist_ok=True)
    steps = np.zeros((STEPS, NUMBERS))
    steps[1:, 900] = [1.0, 2.0, 3.0]  # jaw pitch in degrees
    (folder / "combined_checkpoints.pkl").write_bytes(pickle.dumps([row for row in steps]))
    return folder / "combined_checkpoints.pkl"


def argv(root, w, *, table=None, motion=None, store=None, without=None, extra=()):
    """The synopsis with every option given; `without` removes one option (and its value), `extra` appends."""
    out = ["convert-motion", motion or lab_motion(root), w.revision, root / "out.json", "--store", store or w.store,
           "--transitions", table or lab_table(root), "--starts-at-rest", "--driver", "plate_drive"]
    if without:
        i = out.index(without)
        del out[i:i + (1 if without == "--starts-at-rest" else 2)]
    return [*out, *extra]


def other_job_motion(root):
    folder = root / "lab" / "job_000009-000001" / RUN
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "combined_checkpoints.pkl").write_bytes(lab_motion(root).read_bytes())
    return folder / "combined_checkpoints.pkl"


# case: (how the command differs, documented code or None where the page names none)
ROWS = {
    "no_transitions": (lambda r, w: argv(r, w, without="--transitions"), None),
    "no_starts_at_rest": (lambda r, w: argv(r, w, without="--starts-at-rest"), None),
    "starts_elsewhere": (lambda r, w: argv(r, w, table=lab_table(r, "dataV22_phoneme_AA to dataV22_AU0_neutral")), None),
    "not_in_table": (lambda r, w: argv(r, w, motion=other_job_motion(r)), None),
    "probe_shape_table": (lambda r, w: argv(r, w, table=lab_table(r, wrapped=True)), None),  # R-3
    "two_hinges_no_driver": (lambda r, w: argv(r, w, without="--driver"), "usage"),
    "unknown_driver": (lambda r, w: argv(r, w, without="--driver", extra=["--driver", "nope"]), None),
    "blend_driver": (lambda r, w: argv(r, w, without="--driver", extra=["--driver", "corner_drive"]), None),
    "wrong_store_id": (lambda r, w: argv(r, w, extra=["--expect-store-id", str(uuid.uuid4())]), "store_mismatch"),
    "no_store": (lambda r, w: argv(r, w, store=r / "nowhere"), "missing"),
}


@pytest.mark.parametrize("case", sorted(ROWS))
def test_convert_refusals_name_their_code_and_publish_nothing(w, tmp_path, case):
    build, code = ROWS[case]
    proc = c.cli(*build(tmp_path, w), extra_env=w.env)
    err = sup.refusal(proc, code, proc.returncode if code == "usage" else 1)
    assert "unrecognized arguments" not in err["message"] and not (tmp_path / "out.json").exists(), err
    if case == "starts_elsewhere":
        assert "AA" in json.dumps(err)  # the refusal says where the segment starts


# --- list-motions and set-motion-title on formal segments ---------------------------------------------------------------


def seg(path, start, end, **extra):
    n = end - start + 1
    doc = ts.segment(start, end, landmarks={"lm_a": [[0.0, 0.0, 0.0]] * n}, **extra)
    if start == 0:
        doc["initialization"] = {"kind": "gravity", "settle_until_frame": 1}
    path.write_text(json.dumps(doc), encoding="utf-8")
    return path


def entries(out, names):
    """{file name: the scalar values of its entry}: the pages name the content (file name, title, frame range), not the keys."""
    found = {}

    def scalars(x):
        return [v for y in (x.values() if isinstance(x, dict) else x) for v in scalars(y)] if isinstance(x, (dict, list)) else [x]

    def walk(x):
        if isinstance(x, dict):
            hit = [v.replace("\\", "/").split("/")[-1] for v in x.values() if isinstance(v, str)]
            hit = [h for h in hit if h in names]
            if hit:
                found[hit[0]] = scalars(x)
                return
        for y in (x.values() if isinstance(x, dict) else x if isinstance(x, list) else []):
            walk(y)

    walk(out)
    return found


def test_list_motions_lists_filenames_titles_and_frame_ranges(tmp_path):
    seg(tmp_path / "open.json", 0, 7, title="Open wide")
    seg(tmp_path / "plain.json", 0, 12)
    seg(tmp_path / "child.json", 7, 12, title="Child")
    by = entries(c.ok(c.cli("list-motions", tmp_path)), {"open.json", "plain.json", "child.json"})
    assert set(by) == {"open.json", "plain.json", "child.json"}
    assert "Open wide" in by["open.json"] and "Child" in by["child.json"] and "Open wide" not in by["plain.json"]
    # each entry carries its own first and last frame (the page says "frame range", not the key names)
    assert {0, 7} <= set(by["open.json"]) and {0, 12} <= set(by["plain.json"]) and {7, 12} <= set(by["child.json"])


@pytest.mark.parametrize("case,code", [("trajectory_format", "unsupported_format"), ("broken_json", "invalid"),
                                       ("no_folder", "missing")])
def test_list_motions_refuses_a_damaged_folder_at_the_file(tmp_path, case, code):
    seg(tmp_path / "ok.json", 0, 4)
    if case == "trajectory_format":
        (tmp_path / "old.json").write_text(json.dumps({"format_version": "asrp-trajectory/1", "fps": 30, "frames": 2,
                                                       "drivers": {}}), encoding="utf-8")
    elif case == "broken_json":
        (tmp_path / "old.json").write_text("{not json", encoding="utf-8")
    err = sup.refusal(c.cli("list-motions", tmp_path / ("nowhere" if case == "no_folder" else "")), code)
    assert case == "no_folder" or "old.json" in str(err["at"]) + err["message"]


def test_set_motion_title_changes_the_title_and_nothing_else(tmp_path):
    path = seg(tmp_path / "m.json", 0, 7)
    before = json.loads(path.read_bytes())
    c.ok(c.cli("set-motion-title", path, "Open wide"))
    assert json.loads(path.read_bytes()) == {**before, "title": "Open wide"}
    c.ok(c.cli("set-motion-title", path, "x" * 34))  # 34 characters is the limit


@pytest.mark.parametrize("title", ["x" * 35, "two\nlines"])
def test_set_motion_title_refuses_a_long_or_two_line_title_and_keeps_the_file(tmp_path, title):
    path = seg(tmp_path / "m.json", 0, 7)
    raw = path.read_bytes()
    sup.refusal(c.cli("set-motion-title", path, title), "invalid")
    assert path.read_bytes() == raw


def test_set_motion_title_refuses_a_published_state_file_and_a_non_segment(w, tmp_path):
    s = ts.session(w, "t55motion", chain=("root",))
    published = ts.sd(s, "root") / "segment.json"
    raw = published.read_bytes()
    sup.refusal(c.cli("set-motion-title", published, "Renamed"))
    assert published.read_bytes() == raw  # evidence is never edited
    old = tmp_path / "old.json"
    old.write_text(json.dumps({"format_version": "asrp-trajectory/1"}), encoding="utf-8")
    sup.refusal(c.cli("set-motion-title", old, "T"), "unsupported_format")


def test_a_title_is_not_part_of_the_state_identity(w):
    """3.1 / ADR-66: the same motion with and without a title is one state: the second request reuses the first. An
    identity that hashed the raw file would give two states."""
    s = ts.session(w, "t55title", chain=())
    first, _ = ts.advance_ok(w, s, "root", ts.seg(w, "plain", ts.root_doc()), "plain")
    second, _ = ts.advance_ok(w, s, "root", ts.seg(w, "titled", {**ts.root_doc(), "title": "Named motion"}), "titled")
    assert second["state_id"] == first["state_id"] and second["reused"] is True


# --- every landmark group the scene binds is converted; the others are declared, never dropped silently -----------
# (T-55 acceptance 4 "按场景全部 landmark 绑定"; page 2.1 and 3.1 `unused_columns`). Added by the main session
# 2026-12-11: until the lab's eye and forehead weights are exported no real scene binds them, so the multi-group path
# is checked on the converter's own segment builder. Expected values come from the lab layout alone (docs/03: 300 lip
# landmarks x 3 from column 0, 3 jaw angles from 900, then ooc_l, ooc_r, frontalis, 900 numbers each): the forehead
# columns hold twice the lip numbers, so landmark k of the forehead must move exactly twice landmark k of the lips.

def _groups(*prefixes):
    return {p: [f"{p}_{k}" for k in range(300)] for p in prefixes}


def _build(steps, groups):
    from asrp_core import lab_motion
    from asrp_core.asset import coords
    return lab_motion.segment_of(steps, fps=30, channel="jaw", pivot_mm=[0.0, 0.0, 0.0], groups=groups,
                                 unit=dict(mm_per_scene_unit=10.0, axes_from_source=coords.AXES))


def _lips_and_forehead_motion():
    rng = np.random.default_rng(55)
    steps = np.zeros((STEPS, NUMBERS))
    steps[1:, 0:900] = rng.uniform(-1.0, 1.0, (STEPS - 1, 900))
    steps[1:, 2703:3603] = 2.0 * steps[1:, 0:900]
    return steps


def test_a_bound_forehead_group_is_converted_column_for_column_beside_the_lips():
    doc, bound, unused = _build(_lips_and_forehead_motion(), _groups("oor", "frontalis"))
    lips = np.array([doc["landmarks"][f"oor_{k}"] for k in range(300)])
    forehead = np.array([doc["landmarks"][f"frontalis_{k}"] for k in range(300)])
    assert np.abs(lips).max() > 1.0  # the lips do move (mm), so the comparison below can fail
    assert np.array_equal(forehead, 2.0 * lips)
    assert {u["group"]: u["columns"] for u in unused} == {"ooc_l": [903, 1802], "ooc_r": [1803, 2702]}
    columns = {b["channel"]: b["columns"] for b in bound}
    assert columns["frontalis_0"] == [2703, 2704, 2705] and columns["frontalis_299"] == [3600, 3601, 3602]


def test_an_unbound_group_is_declared_with_its_columns_and_not_written():
    doc, _, unused = _build(_lips_and_forehead_motion(), _groups("oor"))
    assert not any(name.startswith("frontalis_") for name in doc["landmarks"]) and len(doc["landmarks"]) == 300
    assert {"group": "frontalis", "columns": [2703, 3602]} in unused


def test_a_motion_of_only_unbound_groups_is_refused_and_names_them():
    from asrp_core.revision_store import RevisionError
    steps = _lips_and_forehead_motion()
    steps[:, 0:900] = 0.0
    with pytest.raises(RevisionError) as e:
        _build(steps, _groups("oor"))
    assert e.value.details["code"] == "invalid" and e.value.details["actual"] == ["frontalis"]
    assert "no landmark binding for them" in str(e.value) and "frontalis" in str(e.value)  # a missing binding, not a bad file
