"""T-42 item 2 (R5): `asrp convert-motion --starts-at-rest` converts only a segment that really starts at neutral.

A lab motion file holds offsets from the start of its segment and does not say where that start is (trajectory.py,
docs/03 section 7): the first step of every one of the lab's 84 files is (near) zero, whichever pose it starts from.
What says where a segment starts is the lab's transition table, which names every transition "<from> to <to>" and
points to the job and run folder of its motion file; the Ziva trip carries a copy (probes/inventory.json,
"transitions" -> "deformation_paths"), which is where the card's count of 18 neutral starts out of 84 comes from.

ASSUMPTION of this test (the card does not say where the start is read from; see the report): the command finds the
segment's start in that table, found through tools/local_paths.py (ASRP_ZIVA_TRIP), by the motion file's job and run
folder. The synthetic part builds a small trip folder of that shape, with two files of IDENTICAL content: one listed
as starting at neutral, one as starting at AA, and a third not listed at all. Only the first may be converted.

Real part (needs the trip data, else NOT VERIFIED): every one of the 18 files that start at neutral still converts,
and every one of the other 66 is refused.
"""

import json
import os
import pickle
import re
import subprocess
import sys
from pathlib import Path

import local_paths
import numpy as np
import pytest

from asrp_core import cli, trajectory

REPO = Path(__file__).resolve().parents[1]


def steps(n: int = 4) -> np.ndarray:
    """A made-up lab motion: the first step (near) zero as in the lab's files, the jaw closing to +4.36 degrees as the
    lab's AA-to-neutral file ends, the landmarks moving a little."""
    out = np.zeros((n, trajectory.LAB_STEP_NUMBERS))
    for i in range(1, n):
        out[i, :900] = (np.arange(900) % 7) * 0.01 * i
        out[i, 900] = 4.36 * i / (n - 1)
    return out


def cli_run(*args, trip: Path) -> subprocess.CompletedProcess:
    env = {k: v for k, v in os.environ.items() if not k.startswith("ASRP_")}
    env["ASRP_ZIVA_TRIP"] = str(trip)
    return subprocess.run([sys.executable, "-B", "-m", "asrp_core.cli", *map(str, args)], cwd=REPO, env=env,
                          capture_output=True, text=True, encoding="utf-8")


@pytest.fixture(scope="module")
def scene_path(tmp_path_factory) -> Path:
    out = tmp_path_factory.mktemp("t42_convert") / "scene"
    assert cli.main(["import-asset", str(REPO / "data" / "lab_export"), str(out)]) == 0
    return out / "scene.json"


LISTED = {  # job/run folder -> the transition's name in the table (the lab's own spelling)
    ("job_000001-000001", "000001-000002"): "dataV22_AU0_neutral to dataV22_phoneme_AA",
    ("job_000002-000001", "000002-000002"): "dataV22_phoneme_AA to dataV22_AU0_neutral",
}
UNLISTED = ("job_000003-000001", "000003-000002")


@pytest.fixture
def trip(tmp_path) -> Path:
    """A trip folder of the real one's shape: manifest.json, the transition table, the motion files."""
    root = tmp_path / "trip"
    (root / "probes").mkdir(parents=True)
    (root / "manifest.json").write_text("{}", encoding="utf-8")
    table = {name: {"path": f"//lab-server/share/results/{job}/{run}", "exists": True, "files": []}
             for (job, run), name in LISTED.items()}
    (root / "probes" / "inventory.json").write_text(json.dumps({"transitions": {"deformation_paths": table,
                                                                                "state_map": {}}}), encoding="utf-8")
    data = pickle.dumps([row for row in steps()])
    for job, run in [*LISTED, UNLISTED]:
        folder = root / "lab_motions" / "results" / job / run
        folder.mkdir(parents=True)
        (folder / "combined_checkpoints.pkl").write_bytes(data)  # the same bytes in all three
    return root


def motion(trip: Path, job_run) -> Path:
    return trip / "lab_motions" / "results" / job_run[0] / job_run[1] / "combined_checkpoints.pkl"


def test_the_synthetic_trip_is_what_the_card_describes(trip, monkeypatch):
    """The helper: local_paths finds the made-up trip, and the three files are byte for byte the same."""
    monkeypatch.setenv("ASRP_ZIVA_TRIP", str(trip))
    assert local_paths.ziva_trip() == trip
    contents = {motion(trip, jr).read_bytes() for jr in [*LISTED, UNLISTED]}
    assert len(contents) == 1
    assert trajectory.read_lab_motion(motion(trip, UNLISTED))[0].max() == 0.0


def test_a_segment_listed_as_starting_at_neutral_still_converts(trip, scene_path, tmp_path):  # guard
    out = tmp_path / "aa.json"
    done = cli_run("convert-motion", motion(trip, list(LISTED)[0]), scene_path, out, "--starts-at-rest", trip=trip)
    assert done.returncode == 0 and "convert PASSED" in done.stdout, done.stdout + done.stderr
    assert trajectory.read(out).frames == 15 + 4 + 10


@pytest.mark.parametrize("which", ["starts at AA", "not in the table"])
def test_a_segment_that_does_not_start_at_neutral_is_refused(trip, scene_path, tmp_path, which):
    path = motion(trip, list(LISTED)[1] if which == "starts at AA" else UNLISTED)
    out = tmp_path / "wrong.json"
    done = cli_run("convert-motion", path, scene_path, out, "--starts-at-rest", trip=trip)
    text = done.stdout + done.stderr
    assert done.returncode == 1, f"a segment that {which} was converted:\n{text}"
    assert "convert PASSED" not in text and re.search("neutral|rest", text, re.IGNORECASE), text
    assert not out.exists()


# --- the lab's 84 motion files ------------------------------------------------------------------------------------


def lab_files() -> dict:
    """{motion file: [transition names]} for every motion file of the trip's table that is in the trip data."""
    trip = local_paths.ziva_trip()
    if trip is None or not (trip / "probes" / "inventory.json").is_file():
        return {}
    table = json.loads((trip / "probes" / "inventory.json").read_text(encoding="utf-8"))["transitions"]["deformation_paths"]
    files = {}
    for name, entry in table.items():
        parts = str(entry.get("path") or "").replace("\\", "/").split("/")
        if len(parts) < 2:
            continue
        path = trip / "lab_motions" / "results" / parts[-2] / parts[-1] / "combined_checkpoints.pkl"
        if path.is_file():
            files.setdefault(path, []).append(name)
    return files


def starts_at_neutral(names: list[str]) -> bool:
    """From the table's names alone (independent of the code): every name's <from> part is the neutral pose."""
    return all("neutral" in re.split(r"_to_| to ", n, maxsplit=1)[0].lower() for n in names)


LAB = lab_files()
NEUTRAL = sorted(p for p, n in LAB.items() if starts_at_neutral(n))
OTHER = sorted(p for p, n in LAB.items() if not starts_at_neutral(n))


def test_the_lab_has_18_files_that_start_at_neutral_and_66_that_do_not():
    if not LAB:
        pytest.skip("NOT VERIFIED: the Ziva trip data is not on this machine; " + local_paths.HOW_TO_SET)
    assert (len(NEUTRAL), len(OTHER)) == (18, 66)  # the card's numbers


def convert(path: Path, scene_path: Path, out: Path, capsys) -> tuple[int, str]:
    code = cli.main(["convert-motion", str(path), str(scene_path), str(out), "--starts-at-rest"])
    return code, capsys.readouterr().out


@pytest.mark.parametrize("path", NEUTRAL or [None], ids=lambda p: "none" if p is None else "/".join(p.parts[-3:-1]))
def test_every_lab_file_that_starts_at_neutral_converts(path, scene_path, tmp_path, capsys):  # guard
    if path is None:
        pytest.skip("NOT VERIFIED: the Ziva trip data is not on this machine")
    code, out = convert(path, scene_path, tmp_path / "m.json", capsys)
    assert code == 0 and "convert PASSED" in out, (LAB[path], out)


@pytest.mark.parametrize("path", OTHER or [None], ids=lambda p: "none" if p is None else "/".join(p.parts[-3:-1]))
def test_every_lab_file_that_does_not_start_at_neutral_is_refused(path, scene_path, tmp_path, capsys):
    if path is None:
        pytest.skip("NOT VERIFIED: the Ziva trip data is not on this machine")
    out = tmp_path / "m.json"
    code, text = convert(path, scene_path, out, capsys)
    assert code == 1 and "convert PASSED" not in text, (LAB[path], text)
    assert not out.exists()
