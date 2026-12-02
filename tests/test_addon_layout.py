"""T-44 ticket 018, part A (ruling 106): the add-on's entry module only registers.

`blender_addon/asrp_blender/__init__.py` holds imports, metadata such as `bl_info`, the table of classes, `register`
and `unregister` and what those two need, and nothing else: no class that subclasses a Blender type (Operator, Panel,
PropertyGroup, and also AddonPreferences, Menu, Header, UIList, which would put UI into the entry just as well), none by
any spelling of the base (`bpy.types.Operator`, an imported `Operator`, an alias, an alias of an alias, a local base
class that is itself one), no function or method named draw, execute, invoke or modal, no statement at module level
that is not an import, a plain assignment or a def of `register`, `unregister` or a `_private` helper of theirs
(an `if` or `try` around such statements is fine: the reload idiom of add-ons), and at most 150 lines.

Standard library `ast` only, no Blender, so it belongs to the everyday suite (the comparison of what is registered
is tests/test_c02_addon_layout.py and needs Blender). The check (`violations`) is shown to work before it is used on
the real module: samples that must be reported (an operator class put back in each spelling, a draw method, logic at
module level, 151 lines) and samples that must pass.

Today the real check fails because the module is not split yet: 1,682 lines; 33 classes (operators, panels, property
groups and the preferences) are defined in it, with 34 draw/execute/invoke methods, and 43 module-level statements are
logic (functions such as tick, on_load_post, wrapped, ...).
"""

import ast
from pathlib import Path

import pytest

ENTRY = Path(__file__).resolve().parents[1] / "blender_addon" / "asrp_blender" / "__init__.py"
BLENDER_TYPES = {"Operator", "Panel", "PropertyGroup", "AddonPreferences", "Menu", "Header", "UIList"}
FORBIDDEN_METHODS = {"draw", "execute", "invoke", "modal"}
ALLOWED_DEFS = {"register", "unregister"}
MAX_LINES = 150


def base_is_blender_type(node: ast.expr, bad_names: set[str]) -> bool:
    """A class base that is a Blender type, by its dotted spelling (any root: bpy.types.X, b.types.X, types.X),
    by a name (imported, imported `as` something, assigned from one) or by a local class that is one."""
    if isinstance(node, ast.Attribute):
        return node.attr in BLENDER_TYPES
    if isinstance(node, ast.Name):
        return node.id in bad_names
    return False


def blender_type_names(tree: ast.Module) -> set[str]:
    """Every name in the module that stands for a Blender type or a class derived from one, found to a fixed point:
    `from bpy.types import Operator`, `... import Operator as Op`, `Op2 = Op`, `Base = bpy.types.Operator`,
    `class Base(Op): ...`."""
    names = set(BLENDER_TYPES)
    changed = True
    while changed:
        changed = False
        for node in ast.walk(tree):
            targets = []
            if isinstance(node, ast.ImportFrom) and node.module and node.module.split(".")[0] == "bpy":
                targets = [a.asname for a in node.names if a.name in BLENDER_TYPES and a.asname]
            elif isinstance(node, ast.Assign) and base_is_blender_type(node.value, names):
                targets = [t.id for t in node.targets if isinstance(t, ast.Name)]
            elif isinstance(node, ast.ClassDef) and any(base_is_blender_type(b, names) for b in node.bases):
                targets = [node.name]
            for name in targets:
                if name not in names:
                    names.add(name)
                    changed = True
    return names


def statement_problem(node: ast.stmt, inside_if: bool) -> str | None:
    """Why a statement may not stand in the entry module, or None."""
    if isinstance(node, ast.Import | ast.ImportFrom | ast.Assign | ast.AnnAssign | ast.AugAssign):
        return None
    if isinstance(node, ast.ClassDef):
        return None  # reported as CLASS
    if isinstance(node, ast.FunctionDef):
        if node.name in ALLOWED_DEFS or node.name.startswith("_"):
            return None
        return f"line {node.lineno}: def {node.name}() is logic; only register, unregister and their _private helpers may stay"
    if isinstance(node, ast.If | ast.Try):
        bodies = [node.body, node.orelse] if isinstance(node, ast.If) else [node.body, node.orelse, node.finalbody]
        bodies += [h.body for h in node.handlers] if isinstance(node, ast.Try) else []
        for body in bodies:
            for child in body:
                problem = statement_problem(child, True)
                if problem:
                    return problem
        return None
    if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant) and isinstance(node.value.value, str):
        return None  # the docstring
    if isinstance(node, ast.Expr) and inside_if and isinstance(node.value, ast.Call):
        return None  # importlib.reload(...) under `if "x" in locals():`
    return f"line {node.lineno}: a {type(node).__name__} statement at module level is not an import, a table or a registration"


def violations(source: str) -> list[str]:
    """Everything in the module text that the entry module may not hold; each item starts with a code:
    CLASS (a subclass of a Blender type, or any class), METHOD (draw/execute/invoke/modal), STATEMENT, LENGTH."""
    tree = ast.parse(source)
    bad = blender_type_names(tree)
    found = []
    for node in ast.walk(tree):
        if isinstance(node, ast.ClassDef):
            kind = ("a subclass of a Blender type" if any(base_is_blender_type(b, bad) for b in node.bases)
                    else "a class (the entry module defines none)")
            found.append(f"CLASS line {node.lineno}: {node.name} is {kind}")
        elif isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef) and node.name in FORBIDDEN_METHODS:
            found.append(f"METHOD line {node.lineno}: {node.name}()")
        elif isinstance(node, ast.Assign) and any(
                (isinstance(t, ast.Name) and t.id in FORBIDDEN_METHODS)
                or (isinstance(t, ast.Attribute) and t.attr in FORBIDDEN_METHODS) for t in node.targets):
            found.append(f"METHOD line {node.lineno}: a draw/execute/invoke/modal attribute is assigned")
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "type" and len(node.args) == 3:
            found.append(f"CLASS line {node.lineno}: a class made with type(name, bases, body)")
        elif isinstance(node, ast.ImportFrom) and any(a.name == "*" for a in node.names):
            found.append(f"STATEMENT line {node.lineno}: a star import hides what the entry module holds")
    found += [f"STATEMENT {problem}" for problem in filter(None, (statement_problem(n, False) for n in tree.body))]
    lines = len(source.splitlines())
    if lines > MAX_LINES:
        found.append(f"LENGTH {lines} lines, at most {MAX_LINES}")
    return found


# --- the check is shown to work -------------------------------------------------------------------------------------------

GOOD = '''"""ASRP Blender add-on: registration only."""

import importlib

import bpy

from . import panels, session
from .operators import ASRP_OT_run
from .panels import ASRP_PT_main  # noqa: F401  found by name in this package

bl_info = {"name": "ASRP", "blender": (5, 2, 0), "category": "Physics"}

if "panels" in locals():
    importlib.reload(panels)

classes = (ASRP_OT_run, ASRP_PT_main, *panels.CLASSES)
_exit_handler = None


def _helper_of_register():
    return len(classes)


def register():
    global _exit_handler
    for cls in classes:
        bpy.utils.register_class(cls)
    session.start()


def unregister():
    for cls in reversed(classes):
        bpy.utils.unregister_class(cls)
'''

BAD_CLASSES = {
    "bpy.types.Operator": "class ASRP_OT_x(bpy.types.Operator):\n    bl_idname = 'asrp.x'\n",
    "bpy.types.Panel": "class ASRP_PT_x(bpy.types.Panel):\n    bl_label = 'x'\n",
    "bpy.types.PropertyGroup": "class ASRP_G(bpy.types.PropertyGroup):\n    pass\n",
    "bpy.types.AddonPreferences": "class ASRP_Preferences(bpy.types.AddonPreferences):\n    bl_idname = __package__\n",
    "imported name": "from bpy.types import Operator\nclass ASRP_OT_x(Operator):\n    bl_idname = 'asrp.x'\n",
    "import alias": "from bpy.types import Panel as P\nclass ASRP_PT_x(P):\n    bl_label = 'x'\n",
    "module alias": "import bpy as b\nclass ASRP_OT_x(b.types.Operator):\n    bl_idname = 'asrp.x'\n",
    "types module": "from bpy import types\nclass ASRP_G(types.PropertyGroup):\n    pass\n",
    "alias by assignment": "Op = bpy.types.Operator\nclass ASRP_OT_x(Op):\n    bl_idname = 'asrp.x'\n",
    "alias of an alias": "from bpy.types import Operator as A\nB = A\nclass ASRP_OT_x(B):\n    bl_idname = 'asrp.x'\n",
    "local base class": "class Base(bpy.types.Operator):\n    pass\n\n\nclass ASRP_OT_x(Base):\n    bl_idname = 'asrp.x'\n",
    "second base": "class ASRP_OT_x(object, bpy.types.Operator):\n    bl_idname = 'asrp.x'\n",
    "made with type()": "ASRP_OT_x = type('ASRP_OT_x', (bpy.types.Operator,), {'bl_idname': 'asrp.x'})\n",
}


def with_extra(extra: str) -> str:
    """The good module with `extra` put in before `register`."""
    head, tail = GOOD.split("\n\ndef register():", 1)
    return head + "\n\n" + extra + "\n\ndef register():" + tail


def test_the_good_sample_passes():
    assert violations(GOOD) == []
    assert len(GOOD.splitlines()) < MAX_LINES


@pytest.mark.parametrize("spelling", sorted(BAD_CLASSES))
def test_an_operator_panel_or_group_put_back_is_reported(spelling):
    found = violations(with_extra(BAD_CLASSES[spelling]))
    assert any(item.startswith("CLASS") for item in found), found


@pytest.mark.parametrize("method", ["draw", "execute", "invoke", "modal"])
def test_a_method_of_that_name_is_reported_even_on_a_plain_class_or_function(method):
    on_class = violations(with_extra(f"class Helper:\n    def {method}(self, context):\n        pass\n"))
    on_function = violations(with_extra(f"def {method}(context):\n    pass\n"))
    assert any(item.startswith("METHOD") for item in on_class), on_class
    assert any(item.startswith("METHOD") for item in on_function), on_function


@pytest.mark.parametrize("extra", [
    "def tick():\n    return None\n",                     # logic of the add-on left behind
    "@persistent\ndef on_load_post(*args):\n    pass\n",  # a handler left behind
    "for cls in classes:\n    print(cls)\n",              # a loop at module level
    "print('loaded')\n",                                  # a call at module level
    "from asrp_blender_x import *\n",                     # a star import
    "with open('f') as fh:\n    pass\n",                  # anything else
])
def test_logic_left_at_module_level_is_reported(extra):
    found = violations(with_extra(extra))
    assert any(item.startswith(("STATEMENT", "METHOD")) for item in found), found


def test_a_module_of_151_lines_is_reported_and_one_of_150_is_not():
    padding = "x = 1\n"
    base = len(GOOD.splitlines())
    ok = GOOD + padding * (MAX_LINES - base)
    too_long = GOOD + padding * (MAX_LINES + 1 - base)
    assert len(ok.splitlines()) == 150 and violations(ok) == []
    assert len(too_long.splitlines()) == 151
    assert [item for item in violations(too_long) if item.startswith("LENGTH")]


def test_one_class_in_the_real_text_of_a_split_module_would_be_caught():
    # the failing real check below must be able to see what it is looking for: the same module text with the
    # smallest operator put back in front of register()
    found = violations(with_extra("class ASRP_OT_back(bpy.types.Operator):\n    bl_idname = 'asrp.back'\n    def execute(self, context):\n        return {'FINISHED'}\n"))
    assert [item.split()[0] for item in found] == ["CLASS", "METHOD"]


# --- the real entry module -------------------------------------------------------------------------------------------------


@pytest.fixture(scope="module")
def entry_source() -> str:
    text = ENTRY.read_text(encoding="utf-8")
    assert text.strip(), "the entry module is empty"
    return text


def of_kind(source: str, code: str) -> list[str]:
    return [item for item in violations(source) if item.startswith(code)]


def test_the_entry_module_defines_no_operator_panel_or_property_group(entry_source):
    found = of_kind(entry_source, "CLASS")
    assert not found, f"{len(found)} classes are still defined in {ENTRY.name}: " + "; ".join(found[:5]) + " ..."


def test_the_entry_module_has_no_draw_execute_invoke_or_modal(entry_source):
    found = of_kind(entry_source, "METHOD")
    assert not found, f"{len(found)} of them are still in {ENTRY.name}: " + "; ".join(found[:5]) + " ..."


def test_the_entry_module_holds_only_imports_tables_and_registration(entry_source):
    found = of_kind(entry_source, "STATEMENT")
    assert not found, f"{len(found)} statements are logic: " + "; ".join(found[:5]) + " ..."


def test_the_entry_module_is_at_most_150_lines(entry_source):
    assert len(entry_source.splitlines()) <= MAX_LINES, f"{ENTRY.name} has {len(entry_source.splitlines())} lines"


def test_the_entry_module_still_registers():
    # a split must not end in an empty entry: it still defines register and unregister
    tree = ast.parse(ENTRY.read_text(encoding="utf-8"))
    defined = {n.name for n in tree.body if isinstance(n, ast.FunctionDef)}
    assert ALLOWED_DEFS <= defined
