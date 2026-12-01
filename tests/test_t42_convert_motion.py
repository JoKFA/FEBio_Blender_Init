"""T-42 item 2 (R5): `asrp convert-motion --starts-at-rest --transitions <table>` converts only a segment that the
lab's transition table lists as starting at neutral.

A lab motion file holds offsets from the start of its segment and does not say where that start is (trajectory.py,
docs/03 section 7): the first step of every one of the lab's 84 files is (near) zero, whichever pose it starts from.
What says where a segment starts is the lab's transition table, which names every transition "<from> to <to>" and
points to the job and run folder of its motion file; the Ziva trip carries a copy (probes/inventory.json,
"transitions" -> "deformation_paths"), which is where the card's count of 18 neutral starts out of 84 comes from.

As the card rules: the table is given on the command line (`--transitions`, required); the core never looks for it
by itself (no ASRP_ZIVA_TRIP, tools/local_paths.py or pointer file). The synthetic part builds a small trip folder
of the real one's shape, with three files of IDENTICAL content: one listed as starting at neutral, one listed as
starting at AA, one not listed. Only the first may be converted; the other two, a run without `--transitions`, and a
run without `--transitions` while ASRP_ZIVA_TRIP points at a trip whose table lists the file as neutral, are refused.

Real part (needs the trip data, else NOT VERIFIED; the TEST finds the trip's table through local_paths and passes
it): every one of the 18 files that start at neutral converts, and every one of the other 66 is refused.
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
NOT_AN_OPTION = "unrecognized arguments"  # argparse's words for an option the command does not have (today: --transitions)


def steps(n: int = 4) -> np.ndarray:
    """A made-up lab motion: the first step (near) zero as in the lab's files, the jaw closing to +4.36 degrees as the
    lab's AA-to-neutral file ends, the landmarks moving a little."""
    out = np.zeros((n, trajectory.LAB_STEP_NUMBERS))
    for i in range(1, n):
        out[i, :900] = (np.arange(900) % 7) * 0.01 * i
        out[i, 900] = 4.36 * i / (n - 1)
    return out


def cli_run(*args, trip_env: Path | None = None) -> subprocess.CompletedProcess:
    """The command as a process. No ASRP_* variable is passed on, except ASRP_ZIVA_TRIP when `trip_env` is given."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("ASRP_")}
    if trip_env is not None:
        env["ASRP_ZIVA_TRIP"] = str(trip_env)
    return subprocess.run([sys.executable, "-B", "-m", "asrp_core.cli", *map(str, args)], cwd=REPO, env=env,
                          capture_output=True, text=True, encoding="utf-8")


@pytest.fixture(scope="module")
def scene_path(tmp_path_factory) -> Path:
    out = tmp_path_factory.mktemp("t42_convert") / "scene"
    assert cli.main(["import-asset", str(REPO / "data" / "lab_export"), str(out)]) == 0
    return out / "scene.json"


NEUTRAL_START = ("job_000001-000001", "000001-000002")
AA_START = ("job_000002-000001", "000002-000002")
UNLISTED = ("job_000003-000001", "000003-000002")
LISTED = {  # job/run folder -> the transition's name in the table (the lab's own spelling)
    NEUTRAL_START: "dataV22_AU0_neutral to dataV22_phoneme_AA",
    AA_START: "dataV22_phoneme_AA to dataV22_AU0_neutral",
}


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


def table_of(trip: Path) -> Path:
    return trip / "probes" / "inventory.json"


def motion(trip: Path, job_run) -> Path:
    return trip / "lab_motions" / "results" / job_run[0] / job_run[1] / "combined_checkpoints.pkl"


def test_the_synthetic_trip_is_what_the_card_describes(trip, monkeypatch):
    """The helper: local_paths finds the made-up trip (for the implicit-lookup case), the three files are byte for
    byte the same, and the table lists two of them."""
    monkeypatch.setenv("ASRP_ZIVA_TRIP", str(trip))
    assert local_paths.ziva_trip() == trip
    contents = {motion(trip, jr).read_bytes() for jr in [*LISTED, UNLISTED]}
    assert len(contents) == 1
    assert trajectory.read_lab_motion(motion(trip, UNLISTED))[0].max() == 0.0
    table = json.loads(table_of(trip).read_text(encoding="utf-8"))["transitions"]["deformation_paths"]
    assert sorted(e["path"].split("/")[-1] for e in table.values()) == sorted([NEUTRAL_START[1], AA_START[1]])


def refused(done: subprocess.CompletedProcess, out: Path) -> str:
    """The checks every refusal shares; returns the printed text for the case's own reason."""
    text = done.stdout + done.stderr
    assert done.returncode != 0, f"converted:\n{text}"
    assert NOT_AN_OPTION not in text, f"refused only because --transitions is not an option yet:\n{text}"
    assert "convert PASSED" not in text and not out.exists(), text
    return text


def test_a_segment_listed_as_starting_at_neutral_converts(trip, scene_path, tmp_path):
    out = tmp_path / "aa.json"
    done = cli_run("convert-motion", motion(trip, NEUTRAL_START), scene_path, out, "--starts-at-rest",
                   "--transitions", table_of(trip))
    assert done.returncode == 0 and "convert PASSED" in done.stdout, done.stdout + done.stderr
    assert trajectory.read(out).frames == 15 + 4 + 10


def test_a_segment_listed_as_starting_elsewhere_is_refused_and_says_where_it_starts(trip, scene_path, tmp_path):
    out = tmp_path / "wrong.json"
    done = cli_run("convert-motion", motion(trip, AA_START), scene_path, out, "--starts-at-rest",
                   "--transitions", table_of(trip))
    text = refused(done, out)
    assert "dataV22_phoneme_AA" in text, f"the reason does not say the segment starts at AA:\n{text}"


def test_a_segment_not_in_the_table_is_refused_and_says_so(trip, scene_path, tmp_path):
    out = tmp_path / "wrong.json"
    done = cli_run("convert-motion", motion(trip, UNLISTED), scene_path, out, "--starts-at-rest",
                   "--transitions", table_of(trip))
    text = refused(done, out)
    assert re.search(r"not (listed|found|in)|no (entry|transition)|unknown|" + UNLISTED[0], text, re.IGNORECASE), \
        f"the reason does not say the file is not in the table:\n{text}"


def test_without_transitions_the_conversion_is_refused(trip, scene_path, tmp_path):
    out = tmp_path / "wrong.json"
    done = cli_run("convert-motion", motion(trip, NEUTRAL_START), scene_path, out, "--starts-at-rest")
    text = refused(done, out)
    assert "--transitions" in text, f"the reason does not name the missing --transitions:\n{text}"


def test_the_table_is_never_found_implicitly(trip, scene_path, tmp_path):
    """ASRP_ZIVA_TRIP points at a trip whose table lists this file as starting at neutral; without --transitions on
    the command line the command must still refuse: the core does not look for the table by itself."""
    out = tmp_path / "wrong.json"
    done = cli_run("convert-motion", motion(trip, NEUTRAL_START), scene_path, out, "--starts-at-rest", trip_env=trip)
    text = refused(done, out)
    assert "--transitions" in text, text


# --- round 2, B1: the transition name is read fail-closed -----------------------------------------------------------
# The review ruling: the separator " to " / "_to_" is matched without regard to case; a name without the shape
# "<from> to <to>" is unknown and refused; "neutral" must be a whole word of the <from> part. Empty path segments in a
# table entry do not match a file.

JOB_RUN = ("job_000009-000001", "000009-000002")


def one_entry_trip(root: Path, name: str, path: str | None = None) -> tuple[Path, Path]:
    """A trip with one motion file at JOB_RUN and a table of one transition `name` (path: to that folder unless given)."""
    (root / "probes").mkdir(parents=True)
    table = {name: {"path": path if path is not None else f"//lab-server/share/results/{JOB_RUN[0]}/{JOB_RUN[1]}", "exists": True,
                    "files": []}}
    (root / "probes" / "inventory.json").write_text(json.dumps({"transitions": {"deformation_paths": table,
                                                                                "state_map": {}}}), encoding="utf-8")
    folder = root / "lab_motions" / "results" / JOB_RUN[0] / JOB_RUN[1]
    folder.mkdir(parents=True)
    (folder / "combined_checkpoints.pkl").write_bytes(pickle.dumps([row for row in steps()]))
    return folder / "combined_checkpoints.pkl", root / "probes" / "inventory.json"


@pytest.mark.parametrize("name", ["AA TO neutral", "AA_TO_neutral", "AA->neutral", "non_neutral to AA",
                                  "neutralish to AA"])
def test_a_name_that_does_not_say_it_starts_at_neutral_is_refused(tmp_path, scene_path, name):
    path, table = one_entry_trip(tmp_path / "trip", name)
    out = tmp_path / "wrong.json"
    done = cli_run("convert-motion", path, scene_path, out, "--starts-at-rest", "--transitions", table)
    refused(done, out)


@pytest.mark.parametrize("name", ["dataV22_AU0_neutral to dataV22_phoneme_AA", "dataV22_AU0_neutral TO dataV22_phoneme_AA",
                                  "dataV22_AU0_neutral_TO_dataV22_phoneme_AA"])
def test_a_name_that_starts_at_neutral_converts_whatever_the_case_of_the_separator(tmp_path, scene_path, name):
    path, table = one_entry_trip(tmp_path / "trip", name)
    out = tmp_path / "aa.json"
    done = cli_run("convert-motion", path, scene_path, out, "--starts-at-rest", "--transitions", table)
    assert done.returncode == 0 and "convert PASSED" in done.stdout, done.stdout + done.stderr


@pytest.mark.parametrize("path", [f"//lab-server/share/results/{JOB_RUN[0]}//{JOB_RUN[1]}",  # an empty segment between
                                  f"//lab-server/share/results//{JOB_RUN[1]}",  # the job folder left empty
                                  "", "/", "//"])
def test_a_table_path_with_empty_segments_does_not_match_the_file(tmp_path, scene_path, path):
    motion_path, table = one_entry_trip(tmp_path / "trip", "dataV22_AU0_neutral to dataV22_phoneme_AA", path)
    out = tmp_path / "wrong.json"
    done = cli_run("convert-motion", motion_path, scene_path, out, "--starts-at-rest", "--transitions", table)
    refused(done, out)


# --- the lab's 84 motion files ------------------------------------------------------------------------------------


def lab_table() -> Path | None:
    """The trip's copy of the lab's transition table, found by the TEST (the core is given it)."""
    trip = local_paths.ziva_trip()
    path = None if trip is None else trip / "probes" / "inventory.json"
    return path if path is not None and path.is_file() else None


def lab_files() -> dict:
    """{motion file: [transition names]} for every motion file of the trip's table that is in the trip data."""
    table_path = lab_table()
    if table_path is None:
        return {}
    trip = table_path.parents[1]
    table = json.loads(table_path.read_text(encoding="utf-8"))["transitions"]["deformation_paths"]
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
    """In process, with the real table on the command line. An argparse refusal (SystemExit) is a nonzero code."""
    try:
        code = cli.main(["convert-motion", str(path), str(scene_path), str(out), "--starts-at-rest",
                         "--transitions", str(lab_table())])
    except SystemExit as e:
        code = e.code if isinstance(e.code, int) else 2
    captured = capsys.readouterr()
    return code, captured.out + captured.err


@pytest.mark.parametrize("path", NEUTRAL or [None], ids=lambda p: "none" if p is None else "/".join(p.parts[-3:-1]))
def test_every_lab_file_that_starts_at_neutral_converts(path, scene_path, tmp_path, capsys):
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
    assert code != 0 and NOT_AN_OPTION not in text and "convert PASSED" not in text, (LAB[path], text)
    assert not out.exists()
