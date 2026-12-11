"""T-42 item 2 (R5), on the T-55 command (ADR-66 point 2, R-9): `asrp convert-motion MOTION REVISION OUT --store STORE
--starts-at-rest --transitions TABLE` converts only a segment that the lab's transition table lists as starting at
neutral.

A lab motion file holds offsets from the start of its segment and does not say where that start is (docs/03 section 7):
the first step of every one of the lab's 84 files is (near) zero, whichever pose it starts from. What says where a
segment starts is the lab's transition table (the controller's deformation_path_db.json, R-3: "deformation_paths" maps
"<from> to <to>" to the path of the job and run folder of the motion file), which is where the card's count of 18
neutral starts out of 84 comes from.

As the card rules: the table is given on the command line (`--transitions`); the core never looks for it by itself (no
ASRP_ZIVA_TRIP, tools/local_paths.py or pointer file). The synthetic part builds a small trip folder of the real one's
shape, with three files of IDENTICAL content: one listed as starting at neutral, one listed as starting at AA, one not
listed, and a v2 revision with the lab's 300 lip landmarks and one hinge about world X. Only the first may be converted;
the other two, a run without `--transitions`, and a run without `--transitions` while ASRP_ZIVA_TRIP points at a trip
whose table lists the file as neutral, are refused.

Real part (needs the trip data, the lab's table and the frozen lips-ours revision, else NOT VERIFIED; the TEST finds the
table under the trip or the lab data folder and passes it): every one of the 18 files that start at neutral converts,
and every one of the other 66 is refused.
"""

import json
import os
import pickle
import re
import subprocess
import sys
from pathlib import Path

import cube_scene as cs
import local_paths
import numpy as np
import pytest
import t47_session as ts

from asrp_core import cli, lab_motion, segment
from asrp_core.asset import coords

REPO = Path(__file__).resolve().parents[1]
NOT_AN_OPTION = "unrecognized arguments"  # argparse's words for an option the command does not have
LIPS = [f"oor_{i:03d}" for i in range(lab_motion.LAB_LIP_LANDMARKS)]


def steps(n: int = 4) -> np.ndarray:
    """A made-up lab motion: the first step (near) zero as in the lab's files, the jaw closing to +4.36 degrees as the
    lab's AA-to-neutral file ends, the landmarks moving a little."""
    out = np.zeros((n, lab_motion.LAB_STEP_NUMBERS))
    for i in range(1, n):
        out[i, :900] = (np.arange(900) % 7) * 0.01 * i
        out[i, 900] = 4.36 * i / (n - 1)
    return out


def lab_store(folder: Path, *, pivot=(0.0, 0.0, 0.0), mm=0.962, groups=(LIPS,)) -> tuple[Path, str]:
    """A v2 revision shaped like the lab asset where convert-motion looks: the lab's source axes and unit, one hinge
    `jaw` about world X through `pivot`, and one display binding per name group (the lab's 300 lip names by default)."""
    store = folder / "store"
    data = cs.cube_mesh(folder / "cube")
    solver = dict(analysis="dynamic", fps=ts.FPS, damping=0.0, gravity_mm_per_s2=ts.GRAVITY)
    fixture = cs.LegacyFixture(store, data, k=ts.K, solver=solver)
    fixture.manifest["coordinates"].update(axes_from_source=coords.AXES, mm_per_scene_unit=cs.fixture_field(mm))
    fixture.tissue(ts.TISSUE, data, E=ts.E_MPA, density=ts.DENSITY)
    jaw = fixture.driver("jaw", pivot=list(pivot), axis=[1.0, 0.0, 0.0])
    fixture.object("jawbone", "bone", 0, [[0.0, 0.0, 0.0], [1.0, 0.0, 0.0], [0.0, 1.0, 0.0]], [[0, 1, 2]], driver=jaw,
                   motion="prescribed")
    for names in groups:
        fixture.binding(ts.TISSUE, list(names), [[1.0] + [0.0] * (len(names) - 1)] * len(data["display"]))
    return store, fixture.publish()


def cli_run(*args, trip_env: Path | None = None) -> subprocess.CompletedProcess:
    """The command as a process. No ASRP_* variable is passed on, except ASRP_ZIVA_TRIP when `trip_env` is given."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("ASRP_")}
    if trip_env is not None:
        env["ASRP_ZIVA_TRIP"] = str(trip_env)
    return subprocess.run([sys.executable, "-B", "-m", "asrp_core.cli", *map(str, args)], cwd=REPO, env=env,
                          capture_output=True, text=True, encoding="utf-8")


@pytest.fixture(scope="module")
def scene(tmp_path_factory) -> tuple[Path, str]:
    return lab_store(tmp_path_factory.mktemp("t42_convert"))


def convert_argv(motion_path, scene, out, *more):
    store, revision = scene
    return ["convert-motion", motion_path, revision, out, "--store", store, *more]


NEUTRAL_START = ("job_000001-000001", "000001-000002")
AA_START = ("job_000002-000001", "000002-000002")
UNLISTED = ("job_000003-000001", "000003-000002")
LISTED = {  # job/run folder -> the transition's name in the table (the lab's own spelling)
    NEUTRAL_START: "dataV22_AU0_neutral to dataV22_phoneme_AA",
    AA_START: "dataV22_phoneme_AA to dataV22_AU0_neutral",
}


def write_table(path: Path, paths: dict) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"deformation_paths": paths, "state_map": {"rest": "dataV22_AU0_neutral"}}),
                    encoding="utf-8")
    return path


@pytest.fixture
def trip(tmp_path) -> Path:
    """A trip folder of the real one's shape: manifest.json, the lab's transition table, the motion files."""
    root = tmp_path / "trip"
    (root / "probes").mkdir(parents=True)
    (root / "manifest.json").write_text("{}", encoding="utf-8")
    write_table(table_of(root), {name: f"//lab-server/share/results/{job}/{run}" for (job, run), name in LISTED.items()})
    data = pickle.dumps([row for row in steps()])
    for job, run in [*LISTED, UNLISTED]:
        folder = root / "lab_motions" / "results" / job / run
        folder.mkdir(parents=True)
        (folder / "combined_checkpoints.pkl").write_bytes(data)  # the same bytes in all three
    return root


def table_of(trip: Path) -> Path:
    return trip / "lab" / "deformation_path_db.json"


def motion(trip: Path, job_run) -> Path:
    return trip / "lab_motions" / "results" / job_run[0] / job_run[1] / "combined_checkpoints.pkl"


def test_the_synthetic_trip_is_what_the_card_describes(trip, monkeypatch):
    """The helper: local_paths finds the made-up trip (for the implicit-lookup case), the three files are byte for
    byte the same, and the table lists two of them."""
    monkeypatch.setenv("ASRP_ZIVA_TRIP", str(trip))
    assert local_paths.ziva_trip() == trip
    contents = {motion(trip, jr).read_bytes() for jr in [*LISTED, UNLISTED]}
    assert len(contents) == 1
    assert lab_motion.read_lab_motion(motion(trip, UNLISTED))[0].max() == 0.0
    table = json.loads(table_of(trip).read_text(encoding="utf-8"))["deformation_paths"]
    assert sorted(p.split("/")[-1] for p in table.values()) == sorted([NEUTRAL_START[1], AA_START[1]])


def refused(done: subprocess.CompletedProcess, out: Path) -> str:
    """The checks every refusal shares; returns the printed text for the case's own reason."""
    text = done.stdout + done.stderr
    assert done.returncode != 0, f"converted:\n{text}"
    assert NOT_AN_OPTION not in text, f"refused only because an option is not known:\n{text}"
    assert done.stdout == "" and not out.exists(), text
    return text


def converted(done: subprocess.CompletedProcess, out: Path) -> dict:
    assert done.returncode == 0, done.stdout + done.stderr
    receipt = json.loads(done.stdout)
    assert receipt["segment"] == str(out.absolute())
    return segment.outline(out.read_bytes(), out.name)


def test_a_segment_listed_as_starting_at_neutral_converts(trip, scene, tmp_path):
    out = tmp_path / "aa.json"
    done = cli_run(*convert_argv(motion(trip, NEUTRAL_START), scene, out, "--starts-at-rest",
                                 "--transitions", table_of(trip)))
    doc = converted(done, out)
    assert doc["end_frame"] - doc["start_frame"] + 1 == 15 + 4 + 10


def test_a_segment_listed_as_starting_elsewhere_is_refused_and_says_where_it_starts(trip, scene, tmp_path):
    out = tmp_path / "wrong.json"
    done = cli_run(*convert_argv(motion(trip, AA_START), scene, out, "--starts-at-rest", "--transitions", table_of(trip)))
    text = refused(done, out)
    assert "dataV22_phoneme_AA" in text, f"the reason does not say the segment starts at AA:\n{text}"


def test_a_segment_not_in_the_table_is_refused_and_says_so(trip, scene, tmp_path):
    out = tmp_path / "wrong.json"
    done = cli_run(*convert_argv(motion(trip, UNLISTED), scene, out, "--starts-at-rest", "--transitions", table_of(trip)))
    text = refused(done, out)
    assert re.search(r"not (listed|found|in)|no (entry|transition)|unknown|" + UNLISTED[0], text, re.IGNORECASE), \
        f"the reason does not say the file is not in the table:\n{text}"


def test_without_transitions_the_conversion_is_refused(trip, scene, tmp_path):
    out = tmp_path / "wrong.json"
    done = cli_run(*convert_argv(motion(trip, NEUTRAL_START), scene, out, "--starts-at-rest"))
    text = refused(done, out)
    assert "--transitions" in text, f"the reason does not name the missing --transitions:\n{text}"


def test_the_table_is_never_found_implicitly(trip, scene, tmp_path):
    """ASRP_ZIVA_TRIP points at a trip whose table lists this file as starting at neutral; without --transitions on
    the command line the command must still refuse: the core does not look for the table by itself."""
    out = tmp_path / "wrong.json"
    done = cli_run(*convert_argv(motion(trip, NEUTRAL_START), scene, out, "--starts-at-rest"), trip_env=trip)
    text = refused(done, out)
    assert "--transitions" in text, text


# --- round 2, B1: the transition name is read fail-closed -----------------------------------------------------------
# The review ruling: the separator " to " / "_to_" is matched without regard to case; a name without the shape
# "<from> to <to>" is unknown and refused; "neutral" must be a whole word of the <from> part. Empty path segments in a
# table entry do not match a file.

JOB_RUN = ("job_000009-000001", "000009-000002")


def one_entry_trip(root: Path, name: str, path: str | None = None) -> tuple[Path, Path]:
    """A trip with one motion file at JOB_RUN and a table of one transition `name` (path: to that folder unless given)."""
    table = write_table(root / "lab" / "deformation_path_db.json", {
        name: path if path is not None else f"//lab-server/share/results/{JOB_RUN[0]}/{JOB_RUN[1]}"})
    folder = root / "lab_motions" / "results" / JOB_RUN[0] / JOB_RUN[1]
    folder.mkdir(parents=True)
    (folder / "combined_checkpoints.pkl").write_bytes(pickle.dumps([row for row in steps()]))
    return folder / "combined_checkpoints.pkl", table


@pytest.mark.parametrize("name", ["AA TO neutral", "AA_TO_neutral", "AA->neutral", "non_neutral to AA",
                                  "neutralish to AA"])
def test_a_name_that_does_not_say_it_starts_at_neutral_is_refused(tmp_path, scene, name):
    path, table = one_entry_trip(tmp_path / "trip", name)
    out = tmp_path / "wrong.json"
    refused(cli_run(*convert_argv(path, scene, out, "--starts-at-rest", "--transitions", table)), out)


@pytest.mark.parametrize("name", ["dataV22_AU0_neutral to dataV22_phoneme_AA", "dataV22_AU0_neutral TO dataV22_phoneme_AA",
                                  "dataV22_AU0_neutral_TO_dataV22_phoneme_AA"])
def test_a_name_that_starts_at_neutral_converts_whatever_the_case_of_the_separator(tmp_path, scene, name):
    path, table = one_entry_trip(tmp_path / "trip", name)
    out = tmp_path / "aa.json"
    converted(cli_run(*convert_argv(path, scene, out, "--starts-at-rest", "--transitions", table)), out)


@pytest.mark.parametrize("path", [f"//lab-server/share/results/{JOB_RUN[0]}//{JOB_RUN[1]}",  # an empty segment between
                                  f"//lab-server/share/results//{JOB_RUN[1]}",  # the job folder left empty
                                  "", "/", "//"])
def test_a_table_path_with_empty_segments_does_not_match_the_file(tmp_path, scene, path):
    motion_path, table = one_entry_trip(tmp_path / "trip", "dataV22_AU0_neutral to dataV22_phoneme_AA", path)
    out = tmp_path / "wrong.json"
    refused(cli_run(*convert_argv(motion_path, scene, out, "--starts-at-rest", "--transitions", table)), out)


# --- the lab's 84 motion files ------------------------------------------------------------------------------------


def lab_table() -> Path | None:
    """The lab's own transition table (R-3), found by the TEST under the trip or the lab data folder (the core is given it)."""
    roots = [r for r in (local_paths.ziva_trip(), local_paths.lab_data()) if r is not None and r.is_dir()]
    found = [p for r in roots for p in r.rglob("deformation_path_db.json")]
    return found[0] if found else None


def lab_scene() -> tuple[Path, str] | None:
    """The frozen lips-ours revision: the lab asset as a v2 scene."""
    root = local_paths.baselines_v2()
    if root is None or not (root / "lips-ours" / "pair.json").is_file():
        return None
    return root / "lips-ours" / "store", json.loads((root / "lips-ours" / "pair.json").read_bytes())["revision"]


def lab_files() -> dict:
    """{motion file: [transition names]} for every motion file of the lab's table that is in the trip data."""
    table_path, trip = lab_table(), local_paths.ziva_trip()
    if table_path is None or trip is None:
        return {}
    files = {}
    for name, text in json.loads(table_path.read_bytes())["deformation_paths"].items():
        parts = text.replace("\\", "/").split("/")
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
        pytest.skip("NOT VERIFIED: the Ziva trip data or the lab's table is not on this machine; " + local_paths.HOW_TO_SET)
    assert (len(NEUTRAL), len(OTHER)) == (18, 66)  # the card's numbers


def convert(path: Path, out: Path, capsys) -> tuple[int, str]:
    """In process, with the lab's table on the command line. An argparse refusal (SystemExit) is a nonzero code."""
    store, revision = lab_scene()
    try:
        code = cli.main(["convert-motion", str(path), revision, str(out), "--store", str(store), "--starts-at-rest",
                         "--transitions", str(lab_table())])
    except SystemExit as e:
        code = e.code if isinstance(e.code, int) else 2
    captured = capsys.readouterr()
    return code, captured.out + captured.err


def need_lab(path):
    if path is None or lab_scene() is None:
        pytest.skip("NOT VERIFIED: the trip data, the lab's table or the frozen lips-ours revision is not on this machine")


def moves_lips_or_jaw(path: Path) -> bool:
    """From the raw file alone (the lab's layout: 300 lip landmarks x 3, then 3 jaw angles, then eyes and forehead):
    does any lip or jaw number leave zero? The lips-ours scene binds only these; a motion that moves nothing it binds
    is refused (page 2.1: "只动未绑定列 ... invalid"). Measured 2026-12-11: 13 of the 18 neutral starts move lips or
    jaw; AU2L, AU2R, AU2, AU4 and AU7 move only the eyes and forehead."""
    return bool(np.abs(lab_motion.read_lab_motion(path)[:, :903]).max() > 0)


def test_13_neutral_starts_move_the_lips_or_jaw_and_5_only_the_eyes_and_forehead():
    if not NEUTRAL:
        pytest.skip("NOT VERIFIED: the Ziva trip data or the lab's table is not on this machine; " + local_paths.HOW_TO_SET)
    assert sum(map(moves_lips_or_jaw, NEUTRAL)) == 13


@pytest.mark.parametrize("path", NEUTRAL or [None], ids=lambda p: "none" if p is None else "/".join(p.parts[-3:-1]))
def test_every_lab_file_that_starts_at_neutral_converts_unless_it_moves_nothing_the_scene_binds(path, tmp_path, capsys):
    need_lab(path)
    out = tmp_path / "m.json"
    code, text = convert(path, out, capsys)
    if moves_lips_or_jaw(path):
        assert code == 0 and json.loads(text)["segment"], (LAB[path], text)
    else:
        err = json.loads(text.strip().splitlines()[-1])
        assert code == 1 and err["code"] == "invalid" and not out.exists(), (LAB[path], text)


@pytest.mark.parametrize("path", OTHER or [None], ids=lambda p: "none" if p is None else "/".join(p.parts[-3:-1]))
def test_every_lab_file_that_does_not_start_at_neutral_is_refused(path, tmp_path, capsys):
    need_lab(path)
    out = tmp_path / "m.json"
    code, text = convert(path, out, capsys)
    assert code != 0 and NOT_AN_OPTION not in text and '"segment"' not in text, (LAB[path], text)
    assert not out.exists()
