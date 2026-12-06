"""The command examples on the interface pages must still be commands the CLI accepts (docs/08, section 5).

An interface page is what callers copy from. When a command or an option is renamed and the page is not, the
example still reads well and fails for the first person who pastes it. Every ```text block on a page under
docs/architecture/ that starts with `-m asrp_core.cli` is run through the real CLI with its paths moved into an empty
temporary folder: the data is not there, so the command must refuse for that reason, never with a usage error
(unknown command, unknown option, missing argument). The output shapes the examples show are covered by each
command's contract tests, not here.
"""

import json
import re
import shlex
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
PAGES = sorted((REPO / "docs" / "architecture").glob("*.md"))
BLOCK = re.compile(r"^```text\n(.*?)^```", re.M | re.S)
PREFIX = ".venv/Scripts/python.exe -m asrp_core.cli"
WINDOWS_PATH = re.compile(r"\b[A-Za-z]:[\\/][^\s\"']*")


def examples(text: str) -> list[str]:
    """Each example command of a page as one line: the block's first line and its indented continuation lines."""
    found = []
    for block in BLOCK.findall(text):
        lines = block.splitlines()
        if not lines or not lines[0].startswith(PREFIX):
            continue
        command = [lines[0]]
        for line in lines[1:]:
            if not line.startswith("  "):
                break
            command.append(line.strip())
        found.append(" ".join(command)[len(PREFIX):].strip())
    return found


def usage_error(command: str, scratch: Path) -> str | None:
    """The CLI's complaint when it does not accept the command's shape, or None when it refused for another reason
    (the example data is not on this machine) or ran."""
    moved = WINDOWS_PATH.sub(lambda m: str(scratch / re.sub(r"[\\/:]+", "_", m.group(0))), command)
    argv = shlex.split(moved.replace("\\", "/"))
    done = subprocess.run([sys.executable, "-m", "asrp_core.cli", *argv], cwd=scratch, capture_output=True,
                          text=True, encoding="utf-8", timeout=120)
    if done.returncode == 2 or "usage:" in done.stderr:
        return done.stderr.strip()
    for line in done.stderr.splitlines():
        try:
            if json.loads(line).get("code") == "usage":
                return line
        except (ValueError, AttributeError):
            continue
    return None


def test_every_command_example_on_the_interface_pages_is_accepted(tmp_path):
    commands = [(page.name, c) for page in PAGES for c in examples(page.read_text(encoding="utf-8"))]
    assert len(commands) >= 7, commands  # the extraction works: the store interface page alone has seven
    rejected = [f"{page}: {c} -> {err}" for page, c in commands if (err := usage_error(c, tmp_path))]
    assert rejected == []


def test_the_example_check_can_fail(tmp_path):
    page = (f"```text\n{PREFIX} results inspect\n  C:\\lab\\r.json\n  --expect-sha265 00\n# exit 0\n```\n"
            f"```text\n{PREFIX} scene inspct x --store C:\\lab\\s\n```\n"
            f"```text\n{PREFIX} jobs list\n```\n")
    commands = examples(page)
    assert commands == ["results inspect C:\\lab\\r.json --expect-sha265 00", "scene inspct x --store C:\\lab\\s",
                        "jobs list"]
    assert all(usage_error(c, tmp_path) for c in commands)
    assert usage_error("results inspect C:\\lab\\r.json", tmp_path) is None
