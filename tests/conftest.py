"""Which tests the everyday run leaves out.

Two kinds of test are skipped in a plain `pytest` run, each with one line that says how to run it
(docs/08-engineering-standards.md, section 5; the lists are in tests/tiers.py):

- heavy tests: a real lip solve, Blender, the ticket tests of a card. They run when their file is named on the
  command line, with `ASRP_HEAVY=1` (all of them), or when `tools/verify.py` finds that the code they guard changed;
- tests bound to the prototype panel. They run when their file is named, or through `tools/verify.py --level panel`.

`ASRP_C02=1` still runs every ticket test of card T-44 (tests/test_c02_*.py), heavy or panel.
"""

import os
from pathlib import Path

import pytest
import tiers

TICKET_PREFIX = "test_c02_"
HEAVY_REASON = "a heavy test: runs when its file is named, with ASRP_HEAVY=1, or when tools/verify.py sees its code changed"
PANEL_REASON = ("bound to the prototype panel: runs when its file is named or with tools/verify.py --level panel "
                "(a heavy run, ASRP_HEAVY=1, does not include it)")
TESTS = Path(__file__).resolve().parent


def named_files(args) -> set[str]:
    """The test files named on the command line, by file name (`tests/test_x.py::test_y` names `test_x.py`)."""
    return {Path(str(arg).split("::")[0]).name for arg in args if not str(arg).startswith("-")}


def skip_reason(file: str, function: str, named: set[str], env) -> str | None:
    """Why a test is left out of this run, or None when it runs. `file` is repo-relative with forward slashes."""
    heavy = file in tiers.HEAVY or f"{file}::{function}" in tiers.HEAVY
    panel = file in tiers.PANEL
    name = Path(file).name
    if not (heavy or panel) or name in named:
        return None
    if name.startswith(TICKET_PREFIX) and env.get("ASRP_C02") == "1":
        return None
    if panel:
        return PANEL_REASON
    return None if env.get("ASRP_HEAVY") == "1" else HEAVY_REASON


def pytest_collection_modifyitems(config, items):
    named = named_files(config.invocation_params.args)
    for item in items:
        file = "tests/" + Path(str(item.fspath)).resolve().relative_to(TESTS).as_posix()
        function = getattr(item, "originalname", None) or item.name.split("[")[0]
        reason = skip_reason(file, function, named, os.environ)
        if reason:
            item.add_marker(pytest.mark.skip(reason=reason))
