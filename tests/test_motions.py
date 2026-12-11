"""`asrp list-motions` and `asrp set-motion-title` (T-35, switched to formal segments in T-55 slice 3: G-4,
store-and-results-interface.md 2.1). The trajectory-era behaviours the page no longer has (an unreadable file listed
with its error, the panel's group order) are not carried over. The committed trajectory files stay a fixed baseline for
the two test-motion tools, which now write segments."""

import json
from pathlib import Path

import pytest

from asrp_core import cli, motions

EYE = [1.0, 0.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0, 1.0]
REPO = Path(__file__).resolve().parents[1]


def write_motion(folder: Path, name: str, frames: int, *, landmarks=False, title=None) -> None:
    doc = {"format": "asrp-segment/1", "fps": 30, "start_frame": 0, "end_frame": frames - 1,
           "initialization": {"kind": "gravity", "settle_until_frame": 1}, "drivers": {"jaw01": [EYE] * frames},
           "landmarks": {"a": [[0.0, 0.0, 0.0]] * frames} if landmarks else {}}
    if title is not None:
        doc["title"] = title
    (folder / name).write_text(json.dumps(doc, indent=2), encoding="utf-8")


def listed(capsys, folder) -> list:
    assert cli.main(["list-motions", str(folder)]) == 0
    return json.loads(capsys.readouterr().out)["motions"]


def test_lists_each_file_with_its_numbers(tmp_path, capsys):
    write_motion(tmp_path, "b_motion.json", 5, landmarks=True)
    write_motion(tmp_path, "a_motion.json", 3, title="A motion")
    assert listed(capsys, tmp_path) == [
        {"file": "a_motion.json", "title": "A motion", "start_frame": 0, "end_frame": 2},
        {"file": "b_motion.json", "title": None, "start_frame": 0, "end_frame": 4},
    ]


def test_an_unreadable_file_refuses_the_listing_at_that_file(tmp_path, capsys):
    write_motion(tmp_path, "good.json", 2)
    (tmp_path / "broken.json").write_bytes(bytes([0xFF, 0xFE, 0x00, 0x80]))
    assert cli.main(["list-motions", str(tmp_path)]) == 1
    err = json.loads(capsys.readouterr().err.strip().splitlines()[-1])
    assert err["code"] == "invalid" and "broken.json" in str(err["at"])


def test_the_command_says_what_is_wrong_for_a_missing_folder(tmp_path, capsys):
    assert cli.main(["list-motions", str(tmp_path / "missing")]) == 1
    assert json.loads(capsys.readouterr().err.strip().splitlines()[-1])["code"] == "missing"


def test_set_motion_title_changes_only_the_title_and_refuses_a_bad_one(tmp_path, capsys):
    write_motion(tmp_path, "m.json", 3, landmarks=True)
    before = json.loads((tmp_path / "m.json").read_text(encoding="utf-8"))
    assert cli.main(["set-motion-title", str(tmp_path / "m.json"), "Some motion (test motion)"]) == 0
    after = (tmp_path / "m.json").read_text(encoding="utf-8")
    assert json.loads(after) == {**before, "title": "Some motion (test motion)"}
    capsys.readouterr()
    assert cli.main(["set-motion-title", str(tmp_path / "m.json"), "x" * 35]) == 1
    assert json.loads(capsys.readouterr().err.strip().splitlines()[-1])["at"] == "TITLE"
    assert (tmp_path / "m.json").read_text(encoding="utf-8") == after


def test_the_test_motion_tools_write_segments_that_move_as_the_committed_motions(tmp_path):
    """tools/placeholder_jaw_motion.py and tools/head_shake_motion.py now write formal segments from a v2 revision. On the
    frozen lips-ours revision (the lab asset, migrated) each one's driver rows equal those of the committed trajectory
    file the old tool wrote for the same asset (data/lab_export/trajectories, a fixed baseline), frame for frame, and
    list-motions lists them with their titles."""
    import head_shake_motion
    import local_paths
    import numpy as np
    import placeholder_jaw_motion

    root = local_paths.baselines_v2()
    if root is None or not (root / "lips-ours" / "pair.json").is_file():
        pytest.skip("NOT VERIFIED: the frozen v2 baseline lips-ours; " + local_paths.HOW_TO_SET)
    store = root / "lips-ours" / "store"
    revision = json.loads((root / "lips-ours" / "pair.json").read_bytes())["revision"]
    for name, build in (("jaw_open_12deg.json", placeholder_jaw_motion.build), ("head_shake.json", head_shake_motion.build)):
        doc = build(store, revision)
        (tmp_path / name).write_text(json.dumps(doc), encoding="utf-8")
        committed = json.loads((REPO / "data" / "lab_export" / "trajectories" / name).read_bytes())  # plain JSON
        assert sorted(doc["drivers"]) == sorted(committed["drivers"]), name
        for channel, rows in committed["drivers"].items():
            assert np.abs(np.subtract(doc["drivers"][channel], rows)).max() <= 1e-12, (name, channel)
        assert doc["end_frame"] + 1 == committed["frames"] and doc["title"] == committed["title"]
    got = {m["file"]: m for m in motions.list_motions(tmp_path)["motions"]}
    assert got["head_shake.json"]["title"] == "Prototype 2: head shake" and got["jaw_open_12deg.json"]["end_frame"] == 50
