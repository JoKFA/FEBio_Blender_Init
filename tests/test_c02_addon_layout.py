"""T-44 ticket 018 (parts B and C): the add-on registers exactly what it registered before the entry module was split.

Part B. tests/blender_c02_addon_layout.py registers the add-on in a headless Blender and writes an inventory of
what registering did: every operator (bl_idname, bl_label, options, each property's name, type, subtype, default),
every panel (bl_idname, bl_label, bl_parent_id, options, so "closed by default" is in it, space, region, category)
and the ORDER the panels were registered in, the property groups and the add-on preferences, every property that
registering added to a Blender type (Scene, WindowManager, ...), every handler it added to a list of
bpy.app.handlers, the timers and the frame-change handler it arms later, and what is left over after unregister().
The expected inventory is tests/fixtures/addon_layout_before_split.json, taken from the code as it was BEFORE the
split (the card up to ticket 016); this test compares a fresh inventory with it item by item and fails on anything
lost, added, renamed, retyped or reordered. What is NOT compared, because it is the implementer's choice: which module
a class lives in, the Python name of a class that no test or tool reaches through the package (see part C).

Part C. Names that tests (tests/blender_*.py), tools (tools/check_*.py, tools/panel_windowed_check.py,
tools/render_prototype.py) and the add-on's own modules (through `sys.modules[__package__]`) reach through the
package keep resolving through it. The lists below were found by reading the AST of tests/, tools/ and
blender_addon/ for attribute access on the package (asrp_blender.<name>, an alias of it, `_entry().<name>`, ...), and
were each checked to resolve in the code before the split. A test or tool that has to change an import is listed in the
ticket's report, never edited silently.
"""

import json
import os
import subprocess
from pathlib import Path

import pytest

from asrp_core import doctor

REPO = Path(__file__).resolve().parents[1]
DRIVER = REPO / "tests" / "blender_c02_addon_layout.py"
FIXTURE = REPO / "tests" / "fixtures" / "addon_layout_before_split.json"
COMPARED = ("classes", "properties", "handlers", "on_demand", "after_unregister")

# --- part C: the names reached through the package ---------------------------------------------------------------------
# name -> the type of what the package holds under it before the split ("RunSession" is the process tracker's name,
# which ruling 106 keeps). Functions and constants are the ones tests, tools and the add-on's modules use.
PACKAGE_NAMES = {
    "SESSION": "RunSession", "ENDED": "tuple", "TICK_S": "float", "RUN_AGAIN_S": "float", "LOADED_AT": "list",
    "CHECK_KEYS": "tuple", "DOMAIN_COLORS": "dict", "_REPORTS": "dict", "classes": "tuple",
    "register": "function", "unregister": "function", "tick": "function", "compare_tick": "function",
    "ensure_timer": "function", "ensure_compare_timer": "function", "on_load_post": "function",
    "wrapped": "function", "core_project": "function", "core_command": "function", "project_problem": "function",
    "preferences": "function", "preference_project": "function", "set_project_preference": "function",
    "set_ziva_preference": "function", "ziva_folder": "function", "save_preferences": "function",
    "add_run_folder": "function", "all_passed": "function", "asset_open": "function",
    "build_playback_object": "function", "check_label": "function", "check_point_cache": "function",
    "check_rows": "function", "hide_object": "function", "is_live": "function", "landmark_summary": "function",
    "read_report": "function", "remove_entry": "function", "result_groups": "function", "show_entry": "function",
    "shown_entry": "function",
    # the sub-modules that tests reach as asrp_blender.<module>.<function>
    "asset": "module", "blend_ref": "module", "compare": "module", "job_owner": "module", "loading": "module",
    "scene_view": "module",
}
# every panel class (the other drivers find them with dir(package), by the ASRP_PT_ prefix) and the operator
# classes (ruling 106: "the operator and panel classes") that the package held under their own name before the split
PANELS = ["ASRP_PT_advanced", "ASRP_PT_asset", "ASRP_PT_asset_details", "ASRP_PT_checks", "ASRP_PT_compare",
          "ASRP_PT_edit", "ASRP_PT_file_reference", "ASRP_PT_main", "ASRP_PT_motion", "ASRP_PT_results",
          "ASRP_PT_results_source", "ASRP_PT_run", "ASRP_PT_run_files", "ASRP_PT_setup"]
OPERATORS = ["ASRP_OT_attach_result", "ASRP_OT_cancel_run", "ASRP_OT_check_backend", "ASRP_OT_check_setup",
             "ASRP_OT_choose_project", "ASRP_OT_choose_ziva", "ASRP_OT_clear_highlight", "ASRP_OT_compare",
             "ASRP_OT_highlight", "ASRP_OT_load_playback", "ASRP_OT_load_run_folder", "ASRP_OT_open_asset",
             "ASRP_OT_open_scene", "ASRP_OT_pick_motion", "ASRP_OT_remove_result", "ASRP_OT_run",
             "ASRP_OT_run_motion", "ASRP_OT_set_layer", "ASRP_OT_show_result"]


# --- the comparison -----------------------------------------------------------------------------------------------------


def flatten(value, path="") -> dict:
    """A nested inventory as {path: leaf}; a list item's path carries its index, so a reordering shows as a change."""
    if isinstance(value, dict):
        out = {}
        for key, item in value.items():
            out.update(flatten(item, f"{path}/{key}"))
        return out or {path + "/": "<empty dict>"}
    if isinstance(value, list):
        out = {}
        for index, item in enumerate(value):
            out.update(flatten(item, f"{path}[{index}]"))
        return out or {path + "[]": "<empty list>"}
    return {path: value}


def differences(expected, actual) -> list[str]:
    """Every item that was lost, added or changed between two inventories, one line each."""
    old, new = flatten(expected), flatten(actual)
    lines = [f"LOST    {k} (was {old[k]!r})" for k in old if k not in new]
    lines += [f"ADDED   {k} = {new[k]!r}" for k in new if k not in old]
    lines += [f"CHANGED {k}: {old[k]!r} -> {new[k]!r}" for k in old if k in new and old[k] != new[k]]
    return lines


def by_identity(classes: dict) -> dict:
    """The registration table as {panel order, panels by bl_idname, the rest by (kind, bl_idname)}."""
    panels = classes["panels_in_registration_order"]
    return {"panel_order": [p["bl_idname"] for p in panels],
            "panels": {p["bl_idname"]: p for p in panels},
            "others": {f"{o['kind']} {o['bl_idname']}": o for o in classes["others"]}}


# --- the comparison is shown to be able to fail (no Blender) -----------------------------------------------------------

SAMPLE = {"classes": {"panels_in_registration_order": [{"bl_idname": "P1", "bl_label": "One", "bl_options": ["DEFAULT_CLOSED"]},
                                                       {"bl_idname": "P2", "bl_label": "Two", "bl_parent_id": "P1"}],
                      "others": [{"kind": "Operator", "bl_idname": "asrp.a", "bl_label": "A",
                                  "properties": {"n": {"type": "INT", "subtype": "NONE", "default": 0}}},
                                 {"kind": "Operator", "bl_idname": "asrp.b", "bl_label": "B", "properties": {}}]},
          "properties": {"Scene": {"asrp_x": {"type": "STRING", "subtype": "NONE", "default": None}}},
          "handlers": {"load_post": ["on_load_post (persistent)"], "save_pre": ["save_pre"]},
          "on_demand": {"timers": [{"function": "tick", "armed_by": "ensure_timer"}], "handlers": {}},
          "after_unregister": {"properties": {}, "handlers": {}}}


def broken(change) -> dict:
    sample = json.loads(json.dumps(SAMPLE))
    change(sample)
    return sample


def test_the_comparison_passes_an_equal_inventory_and_reports_nothing():
    assert differences(SAMPLE, json.loads(json.dumps(SAMPLE))) == []
    assert by_identity(SAMPLE["classes"]) == by_identity(json.loads(json.dumps(SAMPLE))["classes"])


@pytest.mark.parametrize("change, expect", [
    (lambda s: s["classes"]["others"].pop(0), "LOST"),                                                      # an operator dropped
    (lambda s: s["classes"]["others"].append({"kind": "Operator", "bl_idname": "asrp.c"}), "ADDED"),       # one more
    (lambda s: s["classes"]["others"][0].update(bl_idname="asrp.a2"), "CHANGED"),                            # renamed
    (lambda s: s["classes"]["others"][0]["properties"]["n"].update(type="FLOAT"), "CHANGED"),               # retyped
    (lambda s: s["properties"]["Scene"].pop("asrp_x"), "LOST"),                                              # a Scene property dropped
    (lambda s: s["handlers"].pop("save_pre"), "LOST"),                                                       # a handler dropped
    (lambda s: s["handlers"]["load_post"].append("other"), "ADDED"),                                         # a handler added
    (lambda s: s["on_demand"]["timers"].clear(), "LOST"),                                                    # a timer dropped
    (lambda s: s["classes"]["panels_in_registration_order"][0].update(bl_options=[]), "LOST"),            # no longer closed
    (lambda s: s["classes"]["panels_in_registration_order"].reverse(), "CHANGED"),                            # reordered panels
])
def test_the_comparison_reports_each_kind_of_change(change, expect):
    lines = differences(SAMPLE, broken(change))
    assert lines and any(line.startswith(expect) for line in lines), lines


def test_reordered_panels_change_the_panel_order_of_the_table():
    swapped = broken(lambda s: s["classes"]["panels_in_registration_order"].reverse())
    assert by_identity(swapped["classes"])["panel_order"] == ["P2", "P1"] != by_identity(SAMPLE["classes"])["panel_order"]


# --- the real inventory, in Blender --------------------------------------------------------------------------------------


def blender_exe() -> Path:
    found = doctor.locate("ASRP_BLENDER", ["blender"], doctor.BLENDER_CANDIDATES)
    if found.path is None:
        pytest.skip(f"NOT VERIFIED: no Blender on this machine ({found.how})")
    return found.path


@pytest.fixture(scope="module")
def fresh(tmp_path_factory) -> dict:
    tmp = tmp_path_factory.mktemp("addon_layout")
    result = tmp / "inventory.json"
    # every export goes under this test's temporary folder, never into <repo>/runs
    env = {k: v for k, v in os.environ.items() if not k.startswith("ASRP_")}
    env.update({"ASRP_PROJECT": str(REPO), "ASRP_RUNS_DIR": str(tmp / "asrp_runs"), "PYTHONIOENCODING": "utf-8"})
    done = subprocess.run([str(blender_exe()), "--background", "--factory-startup", "--python-exit-code", "1",
                           "--python", str(DRIVER), "--", str(result), *PACKAGE_NAMES],
                          capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=600, cwd=tmp, env=env)
    assert done.returncode == 0 and result.is_file(), done.stdout[-3000:] + done.stderr[-3000:]
    return json.loads(result.read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def before() -> dict:
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


def test_the_fixture_is_the_inventory_of_the_code_before_the_split(before):
    # a guard on the fixture itself: not empty, in the shape the comparison reads, sorted and LF
    assert set(before) == set(COMPARED)
    table = by_identity(before["classes"])
    assert len(table["panel_order"]) == 14 and table["panel_order"][0] == "ASRP_PT_main"
    assert sum(k.startswith("Operator ") for k in table["others"]) == 21
    assert len(before["properties"]["Scene"]) > 30 and "asrp_status" in before["properties"]["WindowManager"]
    assert set(before["handlers"]) == {"load_post", "save_pre", "save_post", "save_post_fail"}
    assert {t["function"] for t in before["on_demand"]["timers"]} == {"tick", "compare_tick"}
    raw = FIXTURE.read_bytes()
    assert b"\r" not in raw and raw.endswith(b"\n")
    assert raw.decode("utf-8") == json.dumps(before, indent=1, sort_keys=True, ensure_ascii=False) + "\n"


def test_the_panels_are_registered_in_the_same_order(fresh, before):
    assert by_identity(fresh["classes"])["panel_order"] == by_identity(before["classes"])["panel_order"]


def test_every_operator_panel_property_group_and_preference_is_the_same(fresh, before):
    lines = differences(by_identity(before["classes"]), by_identity(fresh["classes"]))
    assert not lines, "\n".join(lines)


@pytest.mark.parametrize("section", ["properties", "handlers", "on_demand", "after_unregister"])
def test_the_registered_properties_handlers_and_timers_are_the_same(fresh, before, section):
    lines = differences(before[section], fresh[section])
    assert not lines, "\n".join(lines)


# --- part C: the names reached through the package ----------------------------------------------------------------------


def test_the_names_tests_and_tools_reach_through_the_package_still_resolve(fresh):
    got = {name: fresh["package"][name] for name in PACKAGE_NAMES}
    wrong = {name: (PACKAGE_NAMES[name], got[name]) for name in PACKAGE_NAMES if got[name] != PACKAGE_NAMES[name]}
    assert not wrong, f"name: (expected type, found) {wrong}"


def test_the_package_holds_every_panel_and_operator_class_under_its_own_name(fresh):
    assert fresh["package_panels_in_dir"] == PANELS  # the drivers find the panels by dir(package)
    for name in PANELS + OPERATORS:
        assert name in fresh["class_names"], f"{name} is not registered any more"
        assert fresh["package_class_identity"][name], f"{name} is not the registered class under that name in the package"


def test_the_lists_of_part_c_agree_with_what_is_registered(fresh):
    # the lists are literals above; this ties them to the registration: every panel is in PANELS, no stale entry
    panels = {c["bl_idname"] for c in fresh["classes"]["panels_in_registration_order"]}
    assert panels == set(PANELS)
