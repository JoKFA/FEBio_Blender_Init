"""Rules of docs/08 that used to be prose and are now checks that fail.

1. `src/asrp_core/` never imports Blender; the add-on imports only the standard library, Blender's own modules
   and its own package (Blender's Python cannot install anything, and the core runs as a subprocess).
2. The version is the same in pyproject.toml, the add-on manifest and asrp_core/__init__.py.
3. No commit on the branch carries an AI attribution line.
"""
import ast
import re
import subprocess
import sys
import tomllib
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
CORE = REPO / "src" / "asrp_core"
ADDON = REPO / "blender_addon" / "asrp_blender"
BLENDER_MODULES = {"bpy", "bpy_extras", "bpy_types", "mathutils", "bmesh", "gpu", "gpu_extras", "blf", "bgl", "idprop",
                   "aud", "freestyle", "imbuf", "addon_utils"}
ATTRIBUTION = re.compile(r"^\s*(co-authored-by:.*\b(claude|anthropic|openai|codex|gemini|copilot)\b"
                         r"|.*generated (with|by) .*\b(claude|codex|gemini|copilot|chatgpt)\b)", re.I | re.M)


def imported_roots(source: str) -> set[str]:
    """Top-level module names a file imports, anywhere in it (inside functions too); relative imports are left out."""
    roots = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            roots.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            roots.add(node.module.split(".")[0])
    return roots


def core_violations(files: dict[str, str]) -> list[str]:
    return sorted(f"{name}: imports {', '.join(sorted(bad))}" for name, text in files.items()
                  if (bad := imported_roots(text) & BLENDER_MODULES))


def addon_violations(files: dict[str, str]) -> list[str]:
    allowed = set(sys.stdlib_module_names) | BLENDER_MODULES
    return sorted(f"{name}: imports {', '.join(sorted(bad))}" for name, text in files.items()
                  if (bad := imported_roots(text) - allowed))


def sources(folder: Path) -> dict[str, str]:
    return {p.relative_to(REPO).as_posix(): p.read_text(encoding="utf-8") for p in sorted(folder.rglob("*.py"))}


def test_the_core_never_imports_blender():
    files = sources(CORE)
    assert len(files) > 20  # the listing works
    assert core_violations(files) == []


def test_the_addon_imports_only_the_standard_library_blender_and_itself():
    files = sources(ADDON)
    assert len(files) > 10 and "mathutils" in set().union(*map(imported_roots, files.values()))
    assert addon_violations(files) == []


def test_the_import_checks_can_fail():
    core = {"a.py": "def f():\n    import bpy\n", "b.py": "from mathutils import Vector\n", "c.py": "import numpy\n"}
    assert core_violations(core) == ["a.py: imports bpy", "b.py: imports mathutils"]
    addon = {"a.py": "import numpy as np\n", "b.py": "from asrp_core import scene\n", "c.py": "def f():\n    import requests\n",
             "d.py": "import json, bpy\nfrom mathutils import Matrix\nfrom . import panels\nfrom .x import y\n"}
    assert addon_violations(addon) == ["a.py: imports numpy", "b.py: imports asrp_core", "c.py: imports requests"]


def versions() -> dict[str, str]:
    init = (CORE / "__init__.py").read_text(encoding="utf-8")
    return {"pyproject.toml": tomllib.loads((REPO / "pyproject.toml").read_text(encoding="utf-8"))["project"]["version"],
            "blender_manifest.toml": tomllib.loads((ADDON / "blender_manifest.toml").read_text(encoding="utf-8"))["version"],
            "asrp_core/__init__.py": re.search(r'^__version__ = "([^"]+)"', init, re.M).group(1)}


def test_the_version_is_the_same_in_all_three_places():
    found = versions()
    assert all(re.fullmatch(r"\d+\.\d+\.\d+", v) for v in found.values()), found
    assert len(set(found.values())) == 1, found


def attributed(messages: list[str]) -> list[str]:
    """The first line of each commit message that carries an AI attribution line."""
    return [m.splitlines()[0] for m in messages if ATTRIBUTION.search(m)]


def branch_messages() -> list[str] | None:
    """Commit messages on this branch since it left main, or None when there is no main to compare with."""
    base = subprocess.run(["git", "merge-base", "HEAD", "origin/main"], cwd=REPO, capture_output=True, text=True)
    if base.returncode:
        return None
    out = subprocess.run(["git", "log", "--format=%B%x00", f"{base.stdout.strip()}..HEAD"], cwd=REPO,
                         capture_output=True, text=True, encoding="utf-8", check=True).stdout
    return [m.strip() for m in out.split("\0") if m.strip()]


def test_no_commit_on_this_branch_carries_an_ai_attribution():
    messages = branch_messages()
    if messages is None:
        return  # no origin/main in this checkout: nothing to compare against
    assert attributed(messages) == []


def test_the_attribution_check_can_fail():
    bad = ["Fix X\n\nCo-Authored-By: Claude <noreply@anthropic.com>", "Add Y\n\nGenerated with Claude Code",
           "Tune Z\n\nco-authored-by: Codex Bot <x@openai.com>"]
    good = ["T-46: build the lips\n\nCo-Authored-By: Lab Member <someone@example.com>",
            "Docs: explain why Claude Docs are not used here"]
    assert attributed(bad) == ["Fix X", "Add Y", "Tune Z"]
    assert attributed(good) == []
