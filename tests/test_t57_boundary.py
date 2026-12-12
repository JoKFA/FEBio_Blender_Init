"""T-57 S3, the boundary of the generator and the frozen libraries (everyday level: no generation, no solver).

* Only the scene layer (`asrp_core.scene_tet`) and `tetgen` itself reach the generator; the build, the session and the
  results code cannot call it, because they cannot import it (acceptance 3, DESIGN section 9).
* The names the other S3 tests patch exist (so a test that patches a missing name cannot pass by never firing).
* The three frozen v2 libraries still validate and their `SHA256SUMS` still match (Q1: the change is additive). Without
  the libraries this is NOT VERIFIED, not passed.
"""

import ast
import hashlib
import importlib
import re
from pathlib import Path

import local_paths
import pytest

SRC = Path(__file__).resolve().parents[1] / "src"
ALLOWED = {"asrp_core.scene_tet"}
CASES = ("lips-ours", "lips-ziva-soft", "lips-material-only")


def reaches_tetgen(source: str, module: str) -> bool:
    """Does this module import `asrp_core.tetgen` by any static or dynamic route a reader can see?"""
    tree = ast.parse(source)
    package = module.rsplit(".", 1)[0] if "." in module else ""
    for node in ast.walk(tree):
        if isinstance(node, ast.Import) and any(a.name.split(".")[-1] == "tetgen" and "asrp_core" in a.name for a in node.names):
            return True
        if isinstance(node, ast.ImportFrom):
            base = node.module or ""
            if node.level:
                base = ".".join(filter(None, [package if node.level == 1 else package.rsplit(".", node.level - 1)[0], base]))
            if base.split(".")[-1] == "tetgen" and "asrp_core" in base:
                return True
            if base in ("asrp_core", "") and any(a.name == "tetgen" for a in node.names):
                return True
        if isinstance(node, ast.Call):
            name = getattr(node.func, "id", None) or getattr(node.func, "attr", None)
            if name in ("import_module", "__import__") and any(
                    isinstance(a, ast.Constant) and isinstance(a.value, str) and "tetgen" in a.value for a in node.args):
                return True
    return False


def modules():
    for path in sorted((SRC / "asrp_core").rglob("*.py")):
        parts = path.relative_to(SRC).with_suffix("").parts
        yield ".".join(p for p in parts if p != "__init__"), path


def test_the_rule_can_fail_on_every_way_of_reaching_the_generator():
    for text in ("from asrp_core import tetgen", "from asrp_core.tetgen import generate", "import asrp_core.tetgen as g",
                 "from . import tetgen", "from .tetgen import generate", "import importlib\nimportlib.import_module('asrp_core.tetgen')",
                 "__import__('asrp_core.tetgen')"):
        assert reaches_tetgen(text, "asrp_core.build"), text
    for text in ("from asrp_core import tetmesh", "import numpy", "from asrp_core.tetmesh import load", "x = 'tetgen'"):
        assert not reaches_tetgen(text, "asrp_core.build"), text


def test_only_the_scene_tet_module_and_the_generator_itself_import_the_generator():
    found = {name for name, path in modules() if name != "asrp_core.tetgen" and reaches_tetgen(path.read_text(encoding="utf-8"), name)}
    assert found == ALLOWED, f"importers of tetgen: {sorted(found)}, expected exactly {sorted(ALLOWED)}"


def test_the_one_product_function_calls_the_generator_through_the_module_attribute():
    """The other S3 tests patch `asrp_core.tetgen.generate`; a `from ... import generate` binding would dodge the patch."""
    source = (SRC / "asrp_core" / "scene_tet.py").read_text(encoding="utf-8")
    assert "tetgen.generate(" in source and not re.search(r"from\s+(asrp_core\.|\.)?tetgen\s+import", source)
    scene_tet = importlib.import_module("asrp_core.scene_tet")
    assert callable(scene_tet.generate_tissue_mesh) and callable(scene_tet.write_cache_entry)
    revision_store = importlib.import_module("asrp_core.revision_store")
    assert callable(revision_store._install_scene) and callable(revision_store._install_event)


def test_the_frozen_libraries_still_validate_and_their_sums_still_match():
    from asrp_core import revision_store, scene_v2

    root = local_paths.baselines_v2()
    if root is None or not all((root / case / "SHA256SUMS").is_file() for case in CASES):
        print("NOT VERIFIED: the frozen v2 libraries are not on this machine")
        pytest.skip("NOT VERIFIED: the frozen v2 libraries (baselines_v2) are not on this machine; " + local_paths.HOW_TO_SET)
    listed = [(m.group(1), f"{case}/{m.group(2)}") for case in CASES
              for m in (re.fullmatch(r"([0-9a-f]{64}) [ *](.+)", line)
                        for line in (root / case / "SHA256SUMS").read_text(encoding="utf-8").splitlines() if line.strip())
              if m]
    assert len(listed) >= 40, "the sums files list the frozen files"
    wrong = [name for digest, name in listed if hashlib.sha256((root / name).read_bytes()).hexdigest() != digest]
    assert wrong == [], f"files that no longer match SHA256SUMS: {wrong}"
    for case in CASES:
        import json
        pair = json.loads((root / case / "pair.json").read_bytes())
        store = root / case / "store"
        manifest = revision_store.read_manifest(store, pair["revision"])
        scene_v2.validate(manifest, admit=False)
        assert len(list(scene_v2.verified_blobs(store, manifest))) > 0, case
