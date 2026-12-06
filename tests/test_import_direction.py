"""No module of the new foundation imports a module that card T-55 deletes with v1.

The owner's rule (2026-12-06): v1 code may be rewritten or copied into a new module, but nothing that stays may call
a module that will be deleted. T-46 broke it: its build, FEBio writer and checks called generate.py and simulate.py,
and through them the v1 scene reader, so T-55 could not delete v1 without rewriting T-46 first, and no test noticed.

Every module of src/asrp_core that is not itself v1 counts as foundation, so a new module is covered without being
listed. A direct import of a v1 module (at the top or inside a function) is allowed only when ALLOWED lists the pair
with the active card that removes it. An entry whose card is done fails, so a card cannot close while it still
leans on v1; an entry that no longer matches an import fails, so the list only shrinks.
"""

import ast
import re
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
SRC = REPO / "src" / "asrp_core"

# The v1 modules: the prototype scene, generator and runner, the v1 revision and legacy-run readers, and migration.
V1 = {"generate", "simulate", "scene", "v1_revision", "legacy_results", "scene_migration", "run_revision", "jobs"}

# (importer, v1 module) -> the active card that removes the import, and why it is still there.
ALLOWED = {
    # Readers of v1 revisions and legacy runs still in the store; they go with the v1 formats.
    ("revision_store", "v1_revision"): "T-55: the store still reads frozen v1 revisions",
    ("results", "legacy_results"): "T-55: results inspect still reads legacy run folders",
    ("scene_edit", "v1_revision"): "T-55: edits of v1 revisions",
    ("scene_view", "v1_revision"): "T-55: views of v1 revisions",
    ("edge_provenance", "scene_migration"): "T-55: edge provenance of migrated v1 scenes",
    ("scene_cli", "v1_revision"): "T-55: the v1 import and migrate options",
    ("scene_cli", "scene_migration"): "T-55: the v1 import and migrate options",
    ("cli", "scene"): "T-55: plain `asrp run` on a v1 scene",
    ("cli", "simulate"): "T-55: plain `asrp run` on a v1 scene",
    ("cli", "jobs"): "T-55: plain `asrp run` jobs",
    ("cli", "run_revision"): "T-55: plain `asrp run` on a revision",
    ("ziva_compare", "scene"): "T-55: compare reads the new results manifest",
    ("ziva_compare", "simulate"): "T-55: compare reads the new results manifest",
    ("asset.lab", "scene"): "T-55: the prototype's lab asset loader",
    ("final_shape", "scene"): "T-55: the landmark geometry it shares with compare leaves the v1 scene",
}

STATUS = re.compile(r"^(?:- \*\*状态\*\*：|\| \*\*状态\*\* \|)[ \t]*(.*)$", re.M)  # as in tools/close_card.py


def module_name(path: Path) -> str:
    return ".".join(path.relative_to(SRC).with_suffix("").parts)


def v1_imports(source: str) -> set[str]:
    """The v1 modules this source imports directly, as `from asrp_core import x`, `from asrp_core.x import y`,
    `from . import x`, `from .x import y` or `import asrp_core.x`."""
    found = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.ImportFrom):
            module = node.module or ""
            if node.level == 0 and module != "asrp_core" and not module.startswith("asrp_core."):
                continue
            base = module.removeprefix("asrp_core").lstrip(".")
            if base.split(".")[0] in V1:
                found.add(base.split(".")[0])
            elif not base:
                found.update(a.name for a in node.names if a.name in V1)
        elif isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name.startswith("asrp_core.") and alias.name.split(".")[1] in V1:
                    found.add(alias.name.split(".")[1])
    return found


def edges() -> set[tuple[str, str]]:
    pairs = set()
    for path in SRC.rglob("*.py"):
        name = module_name(path)
        if name not in V1:
            pairs.update((name, v1) for v1 in v1_imports(path.read_text(encoding="utf-8")))
    return pairs


def card_is_active(card: str) -> bool:
    path = REPO / "docs" / "tasks" / f"{card}.md"
    if not path.is_file():
        return False
    status = STATUS.search(path.read_text(encoding="utf-8"))
    return bool(status) and not status[1].strip("| ").startswith(("✅", "已完成"))


def problems(found: set[tuple[str, str]], allowed: dict[tuple[str, str], str], active) -> list[str]:
    out = [f"{a} imports v1 module {b}: copy or rewrite what it uses instead (see this file's docstring)"
           for a, b in sorted(found - set(allowed))]
    out += [f"ALLOWED lists {a} -> {b}, which no longer exists: delete the entry" for a, b in sorted(set(allowed) - found)]
    for pair, reason in sorted(allowed.items()):
        card = re.match(r"(T-\d+[A-Za-z]?):", reason)
        if not card:
            out.append(f"ALLOWED entry {pair} must start with the card that removes it, e.g. 'T-55: ...'")
        elif not active(card[1]):
            out.append(f"ALLOWED entry {pair} names {card[1]}, which is done or missing: remove the import")
    return out


def test_no_foundation_module_imports_v1_outside_the_allowed_list():
    assert problems(edges(), ALLOWED, card_is_active) == []


# The scan above sees only direct imports. The T-46 cross-card review (2026-12-06) found ziva_bundle importing two
# constants from asset.lab, which loads the v1 scene, so T-55 deleting scene.py would have broken the Ziva import.
# This check loads every foundation module with the v1 modules made unimportable, as after T-55.
LOADER = r"""
import importlib, importlib.abc, json, sys
sys.path.insert(0, sys.argv[4])
package, v1, modules = sys.argv[1], set(json.loads(sys.argv[2])), json.loads(sys.argv[3])

class Removed(importlib.abc.MetaPathFinder):
    def find_spec(self, name, path=None, target=None):
        parts = name.split(".")
        if parts[0] == package and len(parts) > 1 and parts[1] in v1:
            raise ImportError("removed with v1: " + name)

sys.meta_path.insert(0, Removed())
failures = {}
for module in modules:
    try:
        importlib.import_module(package + "." + module)
    except Exception as exc:
        failures[module] = f"{type(exc).__name__}: {exc}"
print(json.dumps(failures))
"""


def load_failures(src: Path, package: str, v1: set[str], modules: list[str]) -> dict[str, str]:
    """Import each module in a fresh interpreter whose v1 modules are unimportable; module -> why it failed."""
    import json
    import subprocess
    import sys

    proc = subprocess.run([sys.executable, "-I", "-c", LOADER, package, json.dumps(sorted(v1)), json.dumps(modules),
                           str(src)], cwd=src, capture_output=True, text=True, timeout=120)
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout.strip().splitlines()[-1])


def load_problems(failures: dict[str, str], allowed: dict[tuple[str, str], str]) -> list[str]:
    """A module may fail to load without v1 only if ALLOWED lists it as an importer; anything else that fails reaches
    v1 through a listed module, which the direct scan cannot see."""
    def excused(module: str, why: str) -> bool:  # only the v1 import ALLOWED lists for it, nothing else
        return any(importer == module and re.search(rf"removed with v1: \w+\.{v1}$", why)
                   for importer, v1 in allowed)
    return [f"{module} cannot load once v1 is deleted ({why}); copy what it uses instead of importing it"
            for module, why in sorted(failures.items()) if not excused(module, why)]


def foundation_modules(src: Path, package: str, v1: set[str]) -> list[str]:
    root = src / package
    names = (".".join(p.relative_to(root).with_suffix("").parts) for p in root.rglob("*.py"))
    return sorted(n.removesuffix(".__init__") for n in names
                  if n.split(".")[-1] != "__main__" and n != "__init__" and n.split(".")[0] not in v1)


def test_every_foundation_module_still_loads_with_the_v1_modules_deleted():
    modules = foundation_modules(SRC.parent, "asrp_core", V1)
    assert len(modules) > 30 and "build" in modules and "ziva_bundle" in modules
    assert load_problems(load_failures(SRC.parent, "asrp_core", V1, modules), ALLOWED) == []


def test_the_load_check_catches_an_import_of_v1_through_a_listed_module(tmp_path):
    pkg = tmp_path / "pkg"
    pkg.mkdir()
    (pkg / "__init__.py").write_text("", encoding="utf-8")
    (pkg / "generate.py").write_text("X = 1\n", encoding="utf-8")
    (pkg / "lab.py").write_text("from pkg import generate\nSCALE = 0.67\n", encoding="utf-8")      # listed: its card removes it
    (pkg / "bundle.py").write_text("from pkg.lab import SCALE\n", encoding="utf-8")               # not listed: reaches v1 via lab
    (pkg / "clean.py").write_text("SCALE = 0.67\n", encoding="utf-8")
    modules = foundation_modules(tmp_path, "pkg", {"generate"})
    assert modules == ["bundle", "clean", "lab"]
    failures = load_failures(tmp_path, "pkg", {"generate"}, modules)
    assert set(failures) == {"bundle", "lab"}
    found = load_problems(failures, {("lab", "generate"): "T-55: x"})
    assert len(found) == 1 and found[0].startswith("bundle cannot load")
    # A listed module is excused only for the v1 import it is listed for, not for any other failure.
    assert load_problems({"lab": "ImportError: removed with v1: pkg.simulate"}, {("lab", "generate"): "T-55: x"})
    assert load_problems({"lab": "ModuleNotFoundError: No module named 'x'"}, {("lab", "generate"): "T-55: x"})


def test_the_check_can_fail():
    assert v1_imports("from asrp_core import generate, trajectory\n") == {"generate"}
    assert v1_imports("def f():\n    from asrp_core.simulate import _physics_checks\n") == {"simulate"}
    assert v1_imports("from . import scene\nfrom .legacy_results import read_npy\nimport asrp_core.jobs\n") == {
        "scene", "legacy_results", "jobs"}
    assert v1_imports("from asrp_core import scene_v2, scene_view\nimport numpy\nfrom generate import x\n") == set()
    always = lambda card: True  # noqa: E731
    assert problems({("build", "generate")}, {}, always)                                   # unlisted import
    assert problems(set(), {("build", "generate"): "T-55: x"}, always)                    # stale entry
    assert problems({("build", "generate")}, {("build", "generate"): "later"}, always)    # no card
    assert problems({("build", "generate")}, {("build", "generate"): "T-46: x"}, lambda card: False)  # done card
    assert problems({("build", "generate")}, {("build", "generate"): "T-55: x"}, always) == []
    assert not card_is_active("T-45") and card_is_active("T-55")
