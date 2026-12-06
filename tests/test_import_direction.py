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
    # T-46's own borrowings; its fix round copies or rewrites what they use and deletes these lines.
    ("backends.febio", "generate"): "T-46: FEBio XML writer functions and _feb",
    ("build", "generate"): "T-46: node numbering, attachment grouping, Body/Group, constants",
    ("checks", "simulate"): "T-46: _physics_checks",
    ("candidate_run", "simulate"): "T-46: _surface_health",
    ("export_playback", "legacy_results"): "T-46: read_npy",
    ("scene_v2", "scene"): "T-46: MATERIAL_PARAMS, MOTION_BETWEEN_FRAMES, NEWMARK_RHOI",
    ("scene_view", "generate"): "T-46: RHOI",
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
    ("final_shape", "scene"): "T-52: the shared landmark geometry leaves the v1 scene",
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
