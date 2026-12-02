"""Which tests the everyday suite runs.

The acceptance tests of the tickets of card T-44 (tests/test_c02_*.py) start hundreds of child processes, the
solver and Blender. They are not part of the everyday suite. A file of them runs when:

- it is named on the command line (`pytest tests/test_c02_import.py`), which is how a ticket is worked on;
- the code it guards changed (`tools/verify.py` names it then);
- `ASRP_C02=1` is set, which runs all of them (before a merge request that touches what they guard).

Otherwise its tests are skipped with one line that says so. What always runs is the acceptance of the card as a
whole and the tests of the formats other cards depend on, which do not carry this prefix.
"""

import os
from pathlib import Path

import pytest

TICKET_PREFIX = "test_c02_"
SWITCH = "ASRP_C02"
REASON = ("a ticket test of T-44: runs when its file is named, when the code it guards changed (tools/verify.py), "
          "or with ASRP_C02=1")


def named_files(args) -> set[str]:
    """The test files named on the command line, by file name (`tests/test_x.py::test_y` names `test_x.py`)."""
    return {Path(str(arg).split("::")[0]).name for arg in args if not str(arg).startswith("-")}


def pytest_collection_modifyitems(config, items):
    if os.environ.get(SWITCH) == "1":
        return
    named = named_files(config.invocation_params.args)
    skip = pytest.mark.skip(reason=REASON)
    for item in items:
        name = Path(str(item.fspath)).name
        if name.startswith(TICKET_PREFIX) and name not in named:
            item.add_marker(skip)
