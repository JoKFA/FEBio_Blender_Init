"""T-42 item 3 (R6): check (d) bounds every tet's volume / rest volume to [0.5, 2.0] on every frame.

Synthetic arrays with known answers: two separate unit tets, each with its own four nodes. A tet's ratio on a
frame is set by moving its apex along z: the unit tet (0,0,0) (1,0,0) (0,1,0) (0,0,1) has volume 1/6, and with
the apex at (0,0,s) its volume is s/6, so its ratio is exactly s (hand calculation; checked on the helper below).
The bound [0.5, 2.0] and its "both ends included" come from the card (docs/tasks/T-42.md item 3). The second part
checks the volume ratios recorded in the run reports archived under data/preview/ against the card's statement:
the two coarse-lattice runs inside the bound, the two fine-mesh runs (and the earlier prototype run) outside.
"""

import json
import re
from pathlib import Path

import numpy as np
import pytest

from asrp_core import plausibility, tetmesh

REPO = Path(__file__).resolve().parents[1]
PREVIEW = REPO / "data" / "preview"
LOW, HIGH = 0.5, 2.0  # the card's bound, both ends included
UNIT = np.array([[0.0, 0.0, 0.0], [1.0, 0.0, 0.0], [0.0, 1.0, 0.0], [0.0, 0.0, 1.0]])
FRAMES = 50  # more than the archived runs' 47 frames, so their recorded frame numbers fit


def two_tets(ratios_a, ratios_b):
    """rest (8, 3), tets (2, 4), frames (F, 8, 3): tet A takes ratio ratios_a[f] on frame f, tet B ratios_b[f]."""
    rest = np.concatenate([UNIT, UNIT + [10.0, 0.0, 0.0]])
    tets = np.array([[0, 1, 2, 3], [4, 5, 6, 7]])
    frames = np.repeat(rest[None], len(ratios_a), axis=0).copy()
    frames[:, 3, 2] = ratios_a  # apex of A at z = ratio
    frames[:, 7, 2] = ratios_b  # apex of B at z = ratio
    return rest, tets, frames


def ratios(peaks: dict) -> np.ndarray:
    """FRAMES ratios of 1.0 except {frame: ratio}."""
    r = np.ones(FRAMES)
    for f, v in peaks.items():
        r[f] = v
    return r


def test_the_helper_makes_the_ratios_it_says():
    """A broken helper must not make a test pass: the ratios computed straight from the volume formula."""
    rest, tets, frames = two_tets(ratios({3: 0.5, 13: 2.01}), ratios({7: 0.49, 9: 2.0}))
    v0 = tetmesh.signed_volumes(rest, tets)
    assert np.allclose(v0, 1 / 6, rtol=0, atol=1e-15)  # positive orientation, volume 1/6 each
    got = np.stack([tetmesh.signed_volumes(frames[f], tets) / v0 for f in range(FRAMES)])
    assert got[3, 0] == 0.5 and got[9, 1] == 2.0  # powers of two: exact
    assert abs(got[13, 0] - 2.01) < 1e-12 and got[13, 0] > HIGH
    assert abs(got[7, 1] - 0.49) < 1e-12 and got[7, 1] < LOW
    assert got[0].tolist() == [1.0, 1.0]


def check(ratios_a, ratios_b):
    rest, tets, frames = two_tets(ratios_a, ratios_b)
    return plausibility.tet_mesh_valid(rest, tets, frames)


def mentions(message: str, value: str, frame: int) -> bool:
    """The message reports the value (as written, any number of trailing digits) and the frame as a number."""
    return re.search(re.escape(value), message) is not None and re.search(rf"\b{frame}\b", message) is not None


def test_a_ratio_just_above_2_fails_and_the_message_names_the_value_and_the_frame():
    c = check(ratios({}), ratios({13: 2.01}))
    assert c.passed is False, c.message
    assert mentions(c.message, "2.01", 13), c.message
    assert c.numbers["max_volume_ratio"] == pytest.approx(2.01, abs=1e-9)


def test_a_ratio_just_below_half_fails_and_the_message_names_the_value_and_the_frame():
    c = check(ratios({17: 0.49}), ratios({}))
    assert c.passed is False, c.message
    assert mentions(c.message, "0.49", 17), c.message
    assert c.numbers["min_volume_ratio"] == pytest.approx(0.49, abs=1e-9)
    assert c.numbers["min_volume_ratio_frame"] == 17


@pytest.mark.parametrize("a, b", [
    (ratios({}), ratios({5: 2.001})),  # a hair above the upper end
    (ratios({5: 0.499}), ratios({})),  # a hair below the lower end
    (ratios({2: 0.49}), ratios({11: 2.5})),  # both ends out
    (ratios({4: 5.017}), ratios({})),  # the fine mesh's archived worst (neutral to AA jaw run)
])
def test_any_ratio_outside_the_bound_fails(a, b):
    c = check(a, b)
    assert c.passed is False, c.message


def test_ratios_exactly_on_both_ends_pass():
    c = check(ratios({3: 0.5}), ratios({9: 2.0}))
    assert c.passed is True, c.message
    assert c.numbers["min_volume_ratio"] == 0.5 and c.numbers["max_volume_ratio"] == 2.0
    assert c.numbers["min_volume_ratio_frame"] == 3


def test_ratios_inside_the_bound_pass():  # guard: the coarse lattice's archived range 0.880-1.716 is inside
    c = check(ratios({6: 0.880}), ratios({12: 1.716}))
    assert c.passed is True, c.message


def test_an_inverted_tet_still_fails():  # guard: the old rule (ratio <= 0 fails) is kept
    for bad in (-0.1, 0.0):
        c = check(ratios({8: bad}), ratios({}))
        assert c.passed is False and c.numbers["inverted_tets"] >= 1, c.message


# --- the archived run reports -----------------------------------------------------------------------------------

ARCHIVED = {  # the card: coarse runs 0.880-1.716 pass; fine runs 0.716-5.017 fail; the earlier prototype run (3.675) fails
    "prototype_run_coarse_aa.json": True,
    "prototype_run_coarse_jaw.json": True,
    "prototype_run_fine_aa.json": False,
    "prototype_run_fine_jaw.json": False,
    "prototype_run_report.json": False,
}


def recorded_d(name: str) -> dict:
    path = PREVIEW / name
    if not path.is_file():
        pytest.skip(f"NOT VERIFIED: {name} is not in data/preview/")
    report = json.loads(path.read_text(encoding="utf-8"))
    return report["checks"]["d"]["numbers"]


@pytest.mark.parametrize("name, inside", ARCHIVED.items())
def test_the_archived_ratios_are_where_the_card_says(name, inside):
    """The recorded numbers themselves (independent of the code): coarse inside [0.5, 2.0], the others outside."""
    n = recorded_d(name)
    within = LOW <= n["min_volume_ratio"] and n["max_volume_ratio"] <= HIGH
    assert within is inside, (name, n["min_volume_ratio"], n["max_volume_ratio"])


@pytest.mark.parametrize("name, inside", ARCHIVED.items())
def test_check_d_on_the_archived_ratios_gives_the_cards_verdict(name, inside):
    """The archived extremes played back through check (d): one tet takes the recorded smallest ratio on its
    recorded frame, the other the recorded largest. Today (d) passes all five; with the bound the fine runs fail."""
    n = recorded_d(name)
    low_frame = int(n["min_volume_ratio_frame"])
    high_frame = (low_frame + 1) % FRAMES  # the largest ratio's frame is not recorded; any other frame will do
    c = check(ratios({low_frame: n["min_volume_ratio"]}), ratios({high_frame: n["max_volume_ratio"]}))
    assert c.numbers["min_volume_ratio"] == pytest.approx(n["min_volume_ratio"], rel=1e-12)
    assert c.numbers["max_volume_ratio"] == pytest.approx(n["max_volume_ratio"], rel=1e-12)
    assert c.passed is inside, (name, c.message)
