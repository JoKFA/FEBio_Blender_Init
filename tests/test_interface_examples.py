"""The command examples on the interface pages must still be commands the CLI accepts (docs/08, section 5).

An interface page is what callers copy from. When a command or an option is renamed and the page is not, the
example still reads well and fails for the first person who pastes it. Every command in a ```text block on a page
under docs/architecture/ is handed to the real CLI parser, in process, with its paths moved into an empty temporary
folder. A command is a line that starts with `.venv/Scripts/python.exe -m asrp_core.cli` (with its indented
continuation lines) or with `asrp ` (a synopsis: optional parts in brackets are kept, the brackets dropped, capital
placeholders become missing relative paths). The data is not there, so the command must refuse for that reason,
never with a usage error (unknown command, unknown option, missing argument) and never with a crash. The output
shapes the examples show are covered by each command's contract tests, not here.
"""

import contextlib
import io
import json
import re
import shlex
from pathlib import Path

from asrp_core import cli

REPO = Path(__file__).resolve().parents[1]
PAGES = sorted((REPO / "docs" / "architecture").glob("*.md"))
BLOCK = re.compile(r"^```text\n(.*?)^```", re.M | re.S)
PREFIXES = (".venv/Scripts/python.exe -m asrp_core.cli ", "asrp ")
WINDOWS_PATH = re.compile(r"\b[A-Za-z]:[\\/][^\s\"']*")


def examples(text: str) -> list[str]:
    """Each example command of a page as one line, without its prefix."""
    found = []
    for block in BLOCK.findall(text):
        lines = block.splitlines()
        for i, line in enumerate(lines):
            prefix = next((p for p in PREFIXES if line.startswith(p)), None)
            if prefix is None:
                continue
            command = [line[len(prefix):]]
            for more in lines[i + 1:]:
                if not more.startswith("  "):
                    break
                command.append(more.strip())
            found.append(" ".join(command).replace("[", "").replace("]", "").strip())
    return found


def usage_error(command: str, scratch: Path) -> str | None:
    """The CLI's complaint when it does not accept the command's shape or crashes on it, or None when it refused for
    another reason (the example data is not on this machine) or ran."""
    moved = WINDOWS_PATH.sub(lambda m: str(scratch / re.sub(r"[\\/:]+", "_", m.group(0))), command)
    argv = shlex.split(moved.replace("\\", "/"))
    out, err = (io.TextIOWrapper(io.BytesIO(), encoding="utf-8", write_through=True) for _ in range(2))
    with contextlib.chdir(scratch), contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        try:
            code = cli.main(argv)
        except SystemExit as e:
            code = e.code
        except Exception as e:  # a crash is not a refusal
            return f"crashed: {type(e).__name__}: {e}"
    stderr = (err.buffer.getvalue() + out.buffer.getvalue()).decode("utf-8", "replace")
    if code == 2 or "usage:" in stderr:
        return stderr.strip() or f"exit {code}"
    for line in stderr.splitlines():
        try:
            if json.loads(line).get("code") == "usage":
                return line
        except (ValueError, AttributeError):
            continue
    return None


def test_every_command_example_on_the_interface_pages_is_accepted(tmp_path):
    commands = [(page.name, c) for page in PAGES for c in examples(page.read_text(encoding="utf-8"))]
    # the extraction works: the store interface page alone has seven full commands and three v2 synopses
    assert len(commands) >= 10, commands
    assert any(c.startswith("import-bundle ") for _, c in commands), commands
    rejected = [f"{page}: {c} -> {err}" for page, c in commands if (err := usage_error(c, tmp_path))]
    assert rejected == []


def test_the_example_check_can_fail(tmp_path):
    page = (f"```text\n{PREFIXES[0]}results inspect\n  C:\\lab\\r.json\n  --expect-sha265 00\n# exit 0\n```\n"
            f"```text\n{PREFIXES[0]}scene inspct x --store C:\\lab\\s\n```\n"
            f"```text\n{PREFIXES[0]}jobs list\n```\n"
            "```text\nasrp import-bundle BUNDLE --store STORE [--expect-store-id U]\n"
            "asrp scene inspect R --store STORE [--edge ID --bundel DIR]\n```\n")
    commands = examples(page)
    assert commands == ["results inspect C:\\lab\\r.json --expect-sha265 00", "scene inspct x --store C:\\lab\\s",
                        "jobs list", "import-bundle BUNDLE --store STORE --expect-store-id U",
                        "scene inspect R --store STORE --edge ID --bundel DIR"]
    assert [bool(usage_error(c, tmp_path)) for c in commands] == [True, True, True, False, True]
    assert usage_error("results inspect C:\\lab\\r.json", tmp_path) is None
