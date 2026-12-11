"""Rules of docs/08 that used to be prose and are now checks that fail.

1. `src/asrp_core/` never imports Blender; the add-on imports only the standard library, Blender's own modules
   and its own package (Blender's Python cannot install anything, and the core runs as a subprocess).
2. The version is the same in pyproject.toml, the add-on manifest and asrp_core/__init__.py.
The check that no commit carries an AI attribution is a process check and lives in tools/close_card.py.
"""
import ast
import re
import sys
import tomllib
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
CORE = REPO / "src" / "asrp_core"
ADDON = REPO / "blender_addon" / "asrp_blender"
BLENDER_MODULES = {"bpy", "bpy_extras", "bpy_types", "mathutils", "bmesh", "gpu", "gpu_extras", "blf", "bgl", "idprop",
                   "aud", "freestyle", "imbuf", "addon_utils"}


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
    assert len(files) >= 3 and "bpy" in set().union(*map(imported_roots, files.values()))  # the thin bridge (T-55)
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

