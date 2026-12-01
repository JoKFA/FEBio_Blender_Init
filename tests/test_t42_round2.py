"""T-42 round 2, B5 (outside review): smaller things.

- check (d) counts a tet whose rest volume is zero once, as inverted, and not also as out of the [0.5, 2.0] bound;
- tools/prototype_numbers.rejudge_d returns a report whose top-level `passed` agrees with its checks (False as soon
  as one check is False), on the archived run reports in data/preview/;
- the docs and READMEs that show `convert-motion` show `--transitions` (the card made it required). The rule chosen
  from what the pages hold: in README.md, docs/README.md, docs/13-explanations.md, docs/architecture/README.md and
  docs/16-pipeline*.md, (1) every line that shows `--starts-at-rest` also shows `--transitions` (a line that tells
  what the command requires must tell all of it), and (2) every line that writes `convert-motion` followed by an
  argument (`<...>` or `--...`) is a full command line and must show `--transitions`. A bare mention of the command's
  name, or the abbreviation `convert-motion …`, is not a command line.
"""

import json
import re
from pathlib import Path

import numpy as np
import prototype_numbers
import pytest

from asrp_core import plausibility

REPO = Path(__file__).resolve().parents[1]
UNIT = np.array([[0.0, 0.0, 0.0], [1.0, 0.0, 0.0], [0.0, 1.0, 0.0], [0.0, 0.0, 1.0]])


def test_a_tet_with_zero_rest_volume_is_counted_once_as_inverted():
    flat = UNIT.copy()
    flat[3, 2] = 0.0  # the apex in the base plane: rest volume 0
    rest = np.concatenate([flat, UNIT + [10.0, 0.0, 0.0]])
    tets = np.array([[0, 1, 2, 3], [4, 5, 6, 7]])
    frames = np.repeat(rest[None], 5, axis=0).copy()
    frames[:, 3, 2] = 0.5  # the flat tet gets a volume: its ratio is x / 0, not a number
    c = plausibility.tet_mesh_valid(rest, tets, frames)
    assert c.passed is False
    assert c.numbers["inverted_tets"] == 5, c.numbers  # once per frame, the one flat tet
    assert c.numbers.get("out_of_bound_tets", 0) == 0, c.numbers  # not also out of bound


ARCHIVED = ["prototype_run_coarse_aa.json", "prototype_run_coarse_jaw.json", "prototype_run_fine_aa.json",
            "prototype_run_fine_jaw.json", "prototype_run_report.json"]
FAILS_NOW = {"prototype_run_fine_aa.json", "prototype_run_fine_jaw.json", "prototype_run_report.json"}  # the card


@pytest.mark.parametrize("name", ARCHIVED)
def test_rejudge_d_gives_a_top_level_passed_that_agrees_with_the_checks(name):
    path = REPO / "data" / "preview" / name
    if not path.is_file():
        pytest.skip(f"NOT VERIFIED: {name} is not in data/preview/")
    report = prototype_numbers.rejudge_d(json.loads(path.read_text(encoding="utf-8")))
    assert report["checks"]["d"]["passed"] is (name not in FAILS_NOW), report["checks"]["d"]
    any_failed = any(isinstance(c, dict) and c.get("passed") is False for c in report["checks"].values())
    assert report["passed"] is (not any_failed), (name, report["passed"], {k: c.get("passed") for k, c in
                                                                           report["checks"].items()})


PAGES = ["README.md", "docs/README.md", "docs/13-explanations.md", "docs/architecture/README.md",
         "docs/16-pipeline.md", "docs/16-pipeline.en.md"]
COMMAND_LINE = re.compile(r"convert-motion\s+(<|--)")


def offending_lines(text: str) -> list[tuple[int, str]]:
    out = []
    for number, line in enumerate(text.splitlines(), 1):
        if "--transitions" in line:
            continue
        if "--starts-at-rest" in line or COMMAND_LINE.search(line):
            out.append((number, line.strip()[:120]))
    return out


def test_the_rule_on_known_lines():
    assert offending_lines("uv run asrp convert-motion <a> <b> <c> --starts-at-rest --title x")
    assert offending_lines("所以命令要求明说 `--starts-at-rest`；不说就报错")
    assert offending_lines("asrp convert-motion --help")
    assert not offending_lines("uv run asrp convert-motion <a> <b> <c> --starts-at-rest --transitions <t>")
    assert not offending_lines("`uv run asrp convert-motion …`，或用现成的")
    assert not offending_lines("converted with `asrp convert-motion` (T-34)")


@pytest.mark.parametrize("page", PAGES)
def test_every_convert_motion_command_line_in_the_docs_shows_transitions(page):
    path = REPO / page
    assert path.is_file(), page
    found = offending_lines(path.read_text(encoding="utf-8"))
    assert not found, [f"{page}:{n}: {line}" for n, line in found]
