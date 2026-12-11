"""T-55 fix round 2, the Blender bridge (FIX2B S8, S9, S10): one headless Blender run (tests/t55_blender_loading.py,
`--background`, never a window) with a fake core that writes the export each case needs. Heavy tier: it starts Blender
(tests/tiers.py). Without a Blender it prints NOT VERIFIED and skips."""

import json
import subprocess

import c02_support as c
import pytest

from asrp_core import doctor

SCRIPT = c.REPO / "tests" / "t55_blender_loading.py"
FLAWS = ["receipt_is_a_list", "wrong_format", "vertices_changed_one_row", "frames_out_of_order", "frames_is_true",
         "frames_is_none", "cache_format_other", "bytes_off_by_one", "pc2_start_10", "pc2_rate_2", "pc2_version_2",
         "pc2_one_nan"]


@pytest.fixture(scope="module")
def blender():
    found = doctor.locate("ASRP_BLENDER", ["blender"], doctor.BLENDER_CANDIDATES)
    if found.path is None:
        print("NOT VERIFIED: a Blender to run headless")
        pytest.skip("no Blender")
    proc = subprocess.run([str(found.path), "--background", "--factory-startup", "--python-exit-code", "1",
                           "--python", str(SCRIPT), "--", str(c.REPO)], capture_output=True, text=True,
                          encoding="utf-8", timeout=600)
    assert proc.returncode == 0, proc.stdout[-3000:] + proc.stderr[-3000:]
    (line,) = [x for x in proc.stdout.splitlines() if x.startswith("RESULT:")]
    return json.loads(line[len("RESULT:"):])


def test_a_second_load_keeps_the_first_previews_live_cache(blender):
    r = blender["second_load"]
    assert r["a_object_alive"] and r["a_cache_survives"] and r["a_folder_survives"] and r["b_cache_survives"], r
    assert r["pin_args"] == [r["digest"]] * 2, r  # each export is pinned to the manifest just inspected


def test_deleting_a_previews_object_removes_only_its_folder_at_the_next_load(blender):
    assert blender["after_delete"] == {"a_folder_removed": True, "b_folder_survives": True,
                                       "third_folder_exists": True}


@pytest.mark.parametrize("flaw", FLAWS)
def test_each_bad_receipt_or_pc2_alone_is_refused_with_the_scene_and_temp_folders_unchanged(blender, flaw):
    r = blender["refused"][flaw]
    assert r["refused"] is True, r  # an AttachRefused, not a crash of another kind
    assert r["unchanged"] is True, r  # objects, meshes, FOLDERS and the temporary folders are as before


def test_a_refused_flaw_is_the_flaw_and_not_a_broken_control(blender):
    # the control: the same builder without a flaw loaded (second_load), so each refusal above is its own flaw's
    assert blender["second_load"]["b_cache_survives"] and set(blender["refused"]) == set(FLAWS)


def test_a_rate_of_zero_negative_infinite_nan_or_bool_is_refused(blender):
    assert blender["display_rate"] == {k: "refused" for k in ("0", "0.0", "-1", "inf", "nan", "True")}


def test_a_failure_after_the_mesh_exists_leaves_no_mesh_or_object(blender):
    assert blender["preview_failure"] == {"raised": "KeyError", "unchanged": True}


def test_a_loaded_preview_is_the_one_selected_and_active_object(blender):
    # the walk: Blender's start-up cube stayed selected, so Frame Selected framed the cube, not the lips
    r = blender["operator_load"]
    assert r["result"] == "FINISHED" and len(r["new"]) == 1, r
    assert r["selected"] == r["new"] and r["active"] == r["new"][0], r


def test_a_core_timeout_cancels_the_operator_and_changes_nothing(blender):
    assert blender["timeout"] == {"result": "CANCELLED", "unchanged": True}


@pytest.mark.parametrize("answer", [
    "empty_object",
    "list_of_int", "no_status"])
def test_a_doctor_answer_that_is_not_a_list_of_name_and_status_cancels(blender, answer):
    assert blender["doctor"][answer] == "CANCELLED"
