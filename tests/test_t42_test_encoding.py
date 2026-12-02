"""T-42 item 8 (cp936): every text-mode file read or write in tests/ names its encoding.

On a machine whose code page is cp936 (or any other non-UTF-8 one), `open(path)`, `path.read_text()` and
`path.write_text(...)` without `encoding=` use that code page, and the tests that read the repository's UTF-8
files then fail or write files other tools cannot read. The scan reads every .py file under tests/ with the AST
(so comments and strings that mention these names do not count) and lists each call that has no `encoding=`:

    open(...)        the built-in, io.open, or a .open(...) method (Path.open), unless its mode is binary ("b")
    .read_text(...)  always
    .write_text(...) always

A mode the scan cannot read (not a string literal) counts as text mode: only a literal "b" mode is exempt.
"""

import ast
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
TESTS = REPO / "tests"


def _mode(call: ast.Call, position: int):
    """The mode argument: keyword `mode`, else the positional argument at `position`; None if absent."""
    for kw in call.keywords:
        if kw.arg == "mode":
            return kw.value
    return call.args[position] if len(call.args) > position else None


def offending_calls(source: str) -> list[tuple[int, str]]:
    """(line, what) for every open / read_text / write_text call without encoding= in one file's source."""
    found = []
    for node in ast.walk(ast.parse(source)):
        if not isinstance(node, ast.Call):
            continue
        if any(kw.arg == "encoding" for kw in node.keywords):
            continue
        if any(kw.arg is None for kw in node.keywords):  # **kwargs: may carry encoding; cannot be read here
            continue
        f = node.func
        if isinstance(f, ast.Name) and f.id == "open":
            name, position = "open(", 1  # open(file, mode, ...)
        elif isinstance(f, ast.Attribute) and f.attr == "open":
            # io.open(file, mode) / os.fdopen-like; a method call path.open(mode)
            is_module = isinstance(f.value, ast.Name) and f.value.id == "io"
            name, position = ".open(", 1 if is_module else 0
        elif isinstance(f, ast.Attribute) and f.attr in ("read_text", "write_text"):
            found.append((node.lineno, f".{f.attr}("))
            continue
        else:
            continue
        mode = _mode(node, position)
        if isinstance(mode, ast.Constant) and isinstance(mode.value, str) and "b" in mode.value:
            continue  # binary: no encoding applies
        found.append((node.lineno, name))
    return sorted(found)


def test_the_scan_finds_what_it_should_and_nothing_else():
    """The scan itself, on known lines: each bad line found once, each good line not at all."""
    bad = [
        "open(p)",
        "open(p, 'r')",
        "open(p, 'w')",
        "open(p, mode)",
        "p.open()",
        "p.open('w')",
        "io.open(p, 'r')",
        "p.read_text()",
        "p.write_text('x')",
        "json.loads(Path(q).read_text())",
        "x = [line for line in open(p)]",
    ]
    good = [
        "open(p, encoding='utf-8')",
        "open(p, 'w', encoding='utf-8', newline='\\n')",
        "open(p, 'rb')",
        "open(p, mode='wb')",
        "p.open('rb')",
        "p.open('wb')",
        "io.open(p, 'rb')",
        "p.read_text(encoding='utf-8')",
        "p.write_text('x', encoding='utf-8')",
        "p.read_bytes()",
        "p.write_bytes(b'x')",
        "# open(p) in a comment",
        "s = 'p.read_text()'",
        "f(**options)",
        "subprocess.run(['x'], text=True, encoding='utf-8')",
    ]
    for line in bad:
        assert len(offending_calls(line)) == 1, line
    for line in good:
        assert offending_calls(line) == [], line


def test_every_text_file_call_in_tests_names_its_encoding():
    files = sorted(TESTS.rglob("*.py"))
    assert len(files) > 30  # the scan really looks at the test suite
    offenders = []
    for path in files:
        for line, what in offending_calls(path.read_text(encoding="utf-8")):
            offenders.append(f"{path.relative_to(REPO).as_posix()}:{line}: {what} without encoding=")
    assert not offenders, f"{len(offenders)} file call(s) in tests/ without encoding=:\n" + "\n".join(offenders)
