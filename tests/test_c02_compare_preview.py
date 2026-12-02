"""C02 / T-44 ticket 011: every hand-driven load, the old-package preview, Compare with Ziva, the heat map and the
highlight in the Blender add-on go through the one attach check of spec section 6 (spec sections 5 to 7).

The add-on is driven in a headless Blender (tests/blender_c02_guard.py) through its own operators and callbacks:
Advanced "Load run folder" and "Load result", the Results layer buttons (`asrp.set_layer`), the frame-change handler
(`scene.frame_set`), the Compare panel's button and its two check boxes (their update callbacks), the highlight
operator and `asset.follow_lips`. Every observation is read back from Blender's data, never from what the add-on says.
Without Blender or FEBio the tests skip with NOT VERIFIED.

ASSUMED ENTRY POINTS (each is one line in the driver; another name is a one-line change request):
- Open: `bpy.ops.asrp.open_scene(store=, revision=, store_id=)` (rulings 20); attach: `bpy.ops.asrp.attach_result(
  results=, object_id=, surface_id=, layer=)` (ruling 26), which also takes an old stand-alone package folder as
  `results`, with the package's own ids `bundle.object` / `bundle.surface` (spec 5.2 item 3).
- `asrp.load_run_folder(directory=<archived run>)` attaches that run's default layer (final when the run has one, as
  "Final shape when the run produced one" does today) to the bound instance of the run's object in the open scene,
  through the same check; `asrp.load_playback(directory=<run>, version=L)` attaches layer L the same way. On an old
  stand-alone package `asrp.load_playback` builds the package's own preview mesh (spec 5.2 item 3).
- `asrp.set_layer(layer=)` switches the selected result's layer; `asrp.compare()` compares the selected result with
  the Ziva folder of the session, and the scene properties `asrp_show_ziva` / `asrp_show_heat` (the Compare panel's
  check boxes) show Ziva's lips / the difference colours. The heat colours are a point colour attribute of the shown
  tissue's mesh on the panel's fixed scale "Blue 0 mm, red 5 mm or more": the test's distances are only 0 or 6 mm, so
  the colours are pure blue or pure red whatever the scale does in between.
- A refused step is the operator reporting an error (CANCELLED), or for a callback (frame change, check box, follow)
  not changing what is shown.

Set-up (tests/c02_guard_support.py): a real old run of a four-row, two-frame tissue whose two layers hold the ticket's
values, R and a rename-only R' in a store written by hand, synthetic Ziva exports (with and without a usable final
stream) whose distance to ours is 0 or 6 mm per vertex, and hand-written asrp-playback/1 packages.
Where expected values come from: see that module's docstring.
"""

import json
import math
import re
import shutil
import struct
import subprocess
import sys
from pathlib import Path

import c02_guard_support as g
import numpy as np
import pytest
from c02_guard_support import (
    F_B,
    F_P,
    F_T,
    FACES,
    FINAL,
    O_B,
    O_P,
    O_T,
    PHYSICS,
    PLATE,
    PRODUCER,
    REST,
    caches,
    done,
    f32,
    f32_hex,
    ok,
    one,
    pc2_bytes,
    refused,
    run_blender,
)

SCALE = 0.001  # mesh values are mm, objects are scaled 0.001 (spec section 4)
NEAR = 1e-6  # m: world positions are float32 mm x 0.001
COLOUR_TOL = 1e-4  # a distance of 6e-8 mm (float32 of the half-way value) is not exactly 0


# --- guards: helpers and inputs -----------------------------------------------------------------------------------


def test_the_helpers_reproduce_the_pinned_s1_constants():
    assert g.sha(g.manifest(g.S1, g.S1_INVENTORY)) == g.S1_R
    points, faces = g.read_obj(g.S1 / "tissue.obj")
    assert (len(points), len(faces), g.fingerprint(points, faces)) == (58, 112, g.S1_TISSUE_H)
    assert g.canonical(json.loads(r'{"z":"唇","a":[1.0,-0.0,1e-7]}')).hex() == \
        "7b2261223a5b312e302c2d302e302c31652d30375d2c227a223a22e59487227d"


def test_the_bundle_id_helper_follows_the_spec_formula(tmp_path):
    """Guard: the id is legacy-bundle. + sha256 of C of the sorted File list (playback.json and its declared caches,
    nothing else in the folder), and one changed byte of a cache changes it."""
    a = g.bundle_package(tmp_path / "a", REST, FACES, PHYSICS, FINAL)
    (a / "notes.txt").write_text("not evidence", encoding="utf-8")
    files = []
    for name in ("playback.json", "playback.pc2", "playback_final.pc2"):
        data = (a / name).read_bytes()
        fmt = "asrp-playback/1" if name.endswith(".json") else "pc2/1"
        files.append({"path": name, "format": fmt, "bytes": len(data), "sha256": g.sha(data)})
    raw = json.dumps(files, sort_keys=True, separators=(",", ":")).encode("utf-8")
    assert g.bundle_id(a) == "legacy-bundle." + g.sha(raw)
    before = g.bundle_id(a)
    data = bytearray((a / "playback_final.pc2").read_bytes())
    data[-1] ^= 1
    (a / "playback_final.pc2").write_bytes(bytes(data))
    assert g.bundle_id(a) != before
    one_layer = g.bundle_package(tmp_path / "b", PLATE, FACES, [PLATE, PLATE])
    data = {n: (one_layer / n).read_bytes() for n in ("playback.json", "playback.pc2")}
    files = [{"path": "playback.json", "format": "asrp-playback/1", "bytes": len(data["playback.json"]),
              "sha256": g.sha(data["playback.json"])},
             {"path": "playback.pc2", "format": "pc2/1", "bytes": len(data["playback.pc2"]),
              "sha256": g.sha(data["playback.pc2"])}]
    raw = json.dumps(files, sort_keys=True, separators=(",", ":")).encode("utf-8")
    assert g.bundle_id(one_layer) == "legacy-bundle." + g.sha(raw)


def test_the_heat_and_ziva_values_are_what_they_claim():
    """Guard: Ziva = ours + 0 or 6 mm on z, so each distance is exactly that; the four colour patterns differ."""
    for layer, ours in (("physics", PHYSICS), ("final", FINAL)):
        z = g.ziva_mm(layer)
        for f in range(2):
            d = [math.dist(a, b) for a, b in zip(ours[f], z[f])]
            assert d == [float(x) for x in g.DISTANCES[layer][f]]
    patterns = [g.heat_colours(layer, f) for layer in ("physics", "final") for f in range(2)]
    assert len({json.dumps(p) for p in patterns}) == 4
    assert g.ziva_pc2("final") != g.ziva_pc2("physics") and len(g.ziva_pc2("final")) == len(g.ziva_pc2("physics"))


def test_the_producer_really_cuts_its_second_frame_another_way():
    def edges(faces):
        return {tuple(sorted((f[i], f[(i + 1) % len(f)]))) for f in faces for i in range(len(f))}

    f0, f1 = PRODUCER
    assert f0["faces"] == FACES and f0["positions"] == REST
    assert edges(f1["faces"]) != edges(f0["faces"]) and (1, 3) in edges(f1["faces"]) and (1, 3) not in edges(FACES)
    assert f1["positions"] != REST and len(f1["positions"]) == len(REST)


@pytest.fixture(scope="module")
def archive(tmp_path_factory) -> dict:
    tmp = tmp_path_factory.mktemp("c02_guard_archive")
    a = g.make_archive(tmp)
    a["ziva"] = g.make_ziva_export(tmp / "ziva_AA_full")
    a["ziva_no_final"] = g.make_ziva_export(tmp / "ziva_AA_no_final", final=False)
    damaged = g.copy_run(a, tmp / "damaged")
    arr = bytearray((damaged / "final" / "display.npy").read_bytes())
    arr[-1] ^= 0x01  # one bit of the last float of the final layer; provenance still names the old digest
    (damaged / "final" / "display.npy").write_bytes(bytes(arr))
    a["damaged"] = damaged
    return a


def test_the_archive_and_the_ziva_exports_are_what_the_tests_need(archive, tmp_path):
    """Guard: both layers hold the ticket's values; `asrp compare` (the core, outside Blender) gives exactly the
    designed distances for both layers with the full export, and says final is unavailable with the other; the
    reference package it writes holds Ziva's float32 frames; the damaged copy really differs from its provenance."""
    run = archive["run"]
    for layer, frames in (("physics", PHYSICS), ("final", FINAL)):
        assert np.load(run / layer / "display.npy", allow_pickle=False).tolist() == frames
        assert (run / g.CACHE_OF[layer]).read_bytes() == pc2_bytes(frames)
    for name, final in (("ziva", True), ("ziva_no_final", False)):
        out = tmp_path / name
        proc = subprocess.run([sys.executable, "-m", "asrp_core.cli", "compare", str(run), str(archive[name]),
                               "--out", str(out)], cwd=tmp_path, capture_output=True, text=True, encoding="utf-8",
                              errors="replace", timeout=600)
        assert proc.returncode == 0, proc.stdout + proc.stderr
        layers = json.loads((out / "heatmap.json").read_text(encoding="utf-8"))["layers"]
        for layer in ("physics", "final") if final else ("physics",):
            heat = np.fromfile(out / layers[layer]["file"], dtype="<f4").reshape(2, 4)
            assert np.allclose(heat, g.DISTANCES[layer], atol=1e-6), (layer, heat.tolist())
            pc2 = out / "ziva_playback" / g.CACHE_OF[layer]
            assert pc2.read_bytes() == g.ziva_pc2(layer)
        if not final:
            assert layers["final"].get("available") is False and not (out / "ziva_playback" / "playback_final.pc2").exists()
    prov = json.loads((archive["damaged"] / "provenance.json").read_text(encoding="utf-8"))
    assert prov["outputs"]["final/display.npy"]["sha256"] != g.sha((archive["damaged"] / "final" / "display.npy").read_bytes())


# --- reading the dumps --------------------------------------------------------------------------------------------

KEEP = ("name", "type", "mesh_name", "marks", "attributes", "rows", "co_f32_hex", "polygons", "modifiers", "animation",
        "matrix_world", "eval_local_f32_hex", "eval_polygons", "colours", "visible", "points")


def state(dump: dict) -> dict:
    """What a refused step must leave as it was: every object (mesh, marks, rows, modifiers and the bytes of the files
    they point at, animation, colours, visibility, evaluated rows and points) and the frame and frame range."""
    return {"frame": [dump["frame"], dump["frame_start"], dump["frame_end"], dump["fps"], dump["fps_base"]],
            "objects": [{k: o.get(k) for k in KEEP} for o in dump["objects"]]}


def playing(obj: dict, want_pc2: bytes, frame_values) -> None:
    """One Mesh Cache, first in the stack, on a file that is want_pc2 bit for bit, the evaluated rows that frame."""
    mods = caches(obj)
    assert len(mods) == 1, f"{obj['name']} has {len(mods)} Mesh Cache modifiers: {obj['modifiers']}"
    assert obj["modifiers"].index(mods[0]) == 0, "the cache modifier is not first in the stack"
    assert (mods[0]["frame_start"], mods[0]["frame_scale"]) == (0.0, 1.0), mods[0]
    assert mods[0]["file"]["exists"] and mods[0]["file"]["hex"] == want_pc2.hex(), f"{obj['name']} plays another file"
    assert obj["eval_local_f32_hex"] == f32_hex(frame_values), "the evaluated rows are not this frame's float32"


def tissue_playing(dump: dict, archive: dict, revision: str, layer: str, frame: int) -> dict:
    t = one(dump, O_T)
    assert t["marks"].get("asrp_revision") == revision and t["marks"].get("asrp_reference_sha256") == archive["H"]
    assert t["rows"] == [0, 1, 2, 3] and t["co_f32_hex"] == f32_hex(REST) and t["polygons"] == FACES
    frames = PHYSICS if layer == "physics" else FINAL
    playing(t, pc2_bytes(frames), frames[frame])
    r = caches(t)[0]["file"]["receipt"]
    assert isinstance(r, dict) and r.get("layer") == layer and r.get("revision") == archive["R"], r
    return t


def reference_objects(dump: dict, visible_only=True) -> list:
    """Objects that play a reference (Ziva) package: their cache's playback.json carries a topology note."""
    return [o for o in dump["objects"] if any(m["file"].get("reference_package") for m in caches(o))
            and (o["visible"] or not visible_only)]


def heat(obj: dict) -> list:
    """The point colour attributes of a mesh whose values are all pure blue or pure red (the difference colours)."""
    found = []
    for c in obj.get("colours") or []:
        if c["domain"] == "POINT" and c["values"] and all(
                any(all(abs(a - b) < COLOUR_TOL for a, b in zip(v, ref)) for ref in (g.BLUE, g.RED)) for v in c["values"]):
            found.append(c["values"])
    return found


def shows(values, layer: str, frame: int) -> bool:
    want = g.heat_colours(layer, frame)
    return len(values) == len(want) and all(all(abs(a - b) < COLOUR_TOL for a, b in zip(v, w)) for v, w in zip(values, want))


def compare_texts(panel: dict) -> list:
    assert not panel["errors"], panel["errors"]
    return [t["text"] for t in panel["texts"] if t["panel"].startswith("ASRP_PT_compare")]


def results_selection(panel: dict) -> dict:
    assert not panel["errors"], panel["errors"]
    return {"ops": [o for o in panel["ops"] if o["panel"].startswith("ASRP_PT_results")],
            "props": [p for p in panel["props"] if p["panel"].startswith("ASRP_PT_results")]}


def session(archive: dict, tmp, named_steps: list) -> dict:
    out = run_blender(tmp, [s for _, s in named_steps])
    return {k: v for (k, _), v in zip(named_steps, out, strict=True)}


def open_step(archive: dict, revision: str) -> dict:
    return {"do": "open", "store": str(archive["store"]), "revision": revision, "store_id": archive["store_id"]}


RECUT = [[0, 1, 3], [1, 2, 3]]  # the rest's other diagonal: same rows, same polygon and corner counts
DECOY = [REST, [[x, y, z + 9.0] for x, y, z in REST]]  # a same-size cache that is no layer of the archive


# --- check 1: one session through every path, then a mesh that no longer matches ---------------------------------


@pytest.fixture(scope="module")
def paths(archive, tmp_path_factory) -> dict:
    """R' (both objects labelled 嘴唇, Blender names swapped so the plate carries the tissue's name); Load run folder
    (final); the layer buttons; Compare with the full Ziva export, both check boxes on, frames 1, 0, 5; the highlight
    of attachment "hold". Then the tissue's rest diagonal is cut the other way in place (same rows, same counts) and
    every path is tried again: layer button, frame change, highlight, the heat check box off and on, Load run folder."""
    a = archive
    tmp = tmp_path_factory.mktemp("c02_guard_paths")
    run = g.copy_run(a, tmp / "run")
    steps = [("bystander", {"do": "bystander", "name": "Bystander"}), ("open", open_step(a, a["R2"])),
             ("swap", {"do": "swap_names", "a": O_T, "b": O_P}),
             ("load", {"do": "load_run_folder", "directory": str(run)}), ("f1", {"do": "frame", "frame": 1}),
             ("d_load", {"do": "dump"}),
             ("to_phys", {"do": "set_layer", "layer": "physics"}), ("d_phys", {"do": "dump"}),
             ("to_final", {"do": "set_layer", "layer": "final"}), ("d_final", {"do": "dump"}),
             ("to_phys2", {"do": "set_layer", "layer": "physics"}),
             ("zf", {"do": "ziva_folder", "folder": str(a["ziva"])}), ("compare", {"do": "compare"}),
             ("show_ziva", {"do": "prop", "name": "asrp_show_ziva", "value": True}),
             ("show_heat", {"do": "prop", "name": "asrp_show_heat", "value": True}),
             ("c_f1", {"do": "frame", "frame": 1}), ("d_c1", {"do": "dump"}), ("panel_c1", {"do": "panel"}),
             ("c_f0", {"do": "frame", "frame": 0}), ("d_c0", {"do": "dump"}),
             ("c_final", {"do": "set_layer", "layer": "final"}), ("cf_f1", {"do": "frame", "frame": 1}),
             ("d_cf1", {"do": "dump"}),
             ("f5", {"do": "frame", "frame": 5}), ("d_f5", {"do": "dump"}), ("back1", {"do": "frame", "frame": 1}),
             ("hl", {"do": "highlight", "target": "attachment.hold"}), ("d_hl", {"do": "dump"}),
             ("follow", {"do": "follow"}), ("d_follow", {"do": "dump"}), ("panel_hl", {"do": "panel"}),
             # the mesh no longer matches
             ("tamper", {"do": "tamper", "object_id": O_T, "how": "faces_in_place", "faces": RECUT}),
             ("d_t", {"do": "dump"}),
             ("r_layer", {"do": "set_layer", "layer": "physics"}), ("d_r_layer", {"do": "dump"}),
             ("panel_r_layer", {"do": "panel"}),
             ("r_f0", {"do": "frame", "frame": 0}), ("d_r_f0", {"do": "dump"}),
             ("r_hl", {"do": "highlight", "target": "attachment.hold"}), ("d_r_hl", {"do": "dump"}),
             ("r_follow", {"do": "follow"}), ("d_r_follow", {"do": "dump"}),
             ("r_heat_off", {"do": "prop", "name": "asrp_show_heat", "value": False}),
             ("r_heat_on", {"do": "prop", "name": "asrp_show_heat", "value": True}), ("d_r_heat", {"do": "dump"}),
             ("r_load", {"do": "load_run_folder", "directory": str(run)}), ("d_r_load", {"do": "dump"})]
    return session(a, tmp, steps)


def test_load_run_folder_attaches_the_default_layer_to_the_bound_instance_by_id(archive, paths):
    """Check 1 (first load): Load run folder puts the run's final cache on the instance marked tissue.tissue (R', the
    plate now carries the tissue's Blender name), bit for bit, row 2 at z = 5 mm on frame 1; nothing else in the
    scene gets a cache and no extra object is built from the run's playback.json."""
    done(paths["open"], "Open R'")
    done(paths["load"], "Load run folder")
    dump = ok(paths["d_load"])["dump"]
    tissue_playing(dump, archive, archive["R2"], "final", 1)
    plate = one(dump, O_P)
    assert not caches(plate) and plate["eval_local_f32_hex"] == f32_hex(PLATE)
    others = [o["name"] for o in dump["objects"] if caches(o) and o.get("marks", {}).get("asrp_object_id") != O_T]
    assert not others, f"objects other than the tissue play a cache: {others}"


def test_the_layer_buttons_switch_through_the_check(archive, paths):
    """Check 1 (switch from an existing modifier): physics then final again, each the layer's PC2 on the same
    instance, row 2 at 2 / 5 mm on frame 1."""
    done(paths["to_phys"], "switching to physics")
    tissue_playing(ok(paths["d_phys"])["dump"], archive, archive["R2"], "physics", 1)
    done(paths["to_final"], "switching to final")
    tissue_playing(ok(paths["d_final"])["dump"], archive, archive["R2"], "final", 1)


def test_compare_shows_zivas_layer_and_the_heat_of_the_selected_layer_and_frame(archive, paths):
    """Check 1 (compare, frame change): with physics selected, Ziva's lips play Ziva's physics PC2 and the tissue's
    difference colours are the physics distances of frames 1 and 0 (the frame-change handler); after switching to
    final, Ziva's final and the final distances. The plate (same row count, carries the tissue's name) gets no
    colours."""
    done(paths["compare"], "Compare")
    d1 = ok(paths["d_c1"])["dump"]
    tissue_playing(d1, archive, archive["R2"], "physics", 1)
    [z] = reference_objects(d1)
    playing(z, g.ziva_pc2("physics"), g.ziva_mm("physics")[1])
    t_heat = heat(one(d1, O_T))
    assert len(t_heat) == 1 and shows(t_heat[0], "physics", 1), f"the tissue's colours: {one(d1, O_T)['colours']}"
    assert not one(d1, O_P)["colours"], "the plate, which now carries the tissue's name, was coloured"
    d0 = ok(paths["d_c0"])["dump"]
    assert shows(heat(one(d0, O_T))[0], "physics", 0)
    done(paths["c_final"], "switching to final with the comparison shown")
    df = ok(paths["d_cf1"])["dump"]
    tissue_playing(df, archive, archive["R2"], "final", 1)
    [z] = reference_objects(df)
    playing(z, g.ziva_pc2("final"), g.ziva_mm("final")[1])
    assert shows(heat(one(df, O_T))[0], "final", 1)


def test_the_heat_does_not_clamp_a_frame_outside_the_timeline(archive, paths):
    """Check 1 (frame change; spec 5.1: no nearest frame, no clamp): at frame 5 of a two-frame result the colours are
    not the last frame's (which is also what a handler that did nothing would leave)."""
    done(paths["c_final"], "switching to final with the comparison shown")
    d5 = ok(paths["d_f5"])["dump"]
    assert d5["frame"] == 5
    assert not [v for v in heat(one(d5, O_T)) if shows(v, "final", 1)], "frame 5 shows frame 1's colours"


def test_the_highlight_follows_the_checked_cache(archive, paths):
    """Check 1 (highlight): the highlight of "hold" sits on the tissue's rows 0 and 1 of the final layer at frame 1
    (world positions of its points = float32 mm x 0.001), also after follow_lips."""
    done(paths["hl"], "highlight")
    for key in ("d_hl", "d_follow"):
        dump = ok(paths[key])["dump"]
        [hl] = g.highlights(dump)
        want = [[f32(c) * SCALE for c in FINAL[1][r]] for r in g.HOLD_ROWS]
        got = sorted(hl["points"])
        assert len(got) == len(want) and all(math.dist(p, q) < NEAR for p, q in zip(got, sorted(want))), (key, got, want)


def test_a_layer_switch_on_a_mesh_that_no_longer_matches_is_refused(archive, paths):
    """Check 1: the tissue's rest diagonal cut the other way (same rows, same counts, marks kept); switching to
    physics is refused; the final cache, frame, Ziva's lips, the colours, the highlight and the selected layer stay."""
    done(paths["c_final"], "switching to final with the comparison shown")
    ok(paths["tamper"])
    changed = ok(paths["d_t"])["dump"]
    assert one(changed, O_T)["polygons"] == RECUT, "the test's change did not take"
    refused(paths["r_layer"], "switching layer on a changed mesh")
    assert state(ok(paths["d_r_layer"])["dump"]) == state(changed), "a refused layer switch changed the scene"
    assert results_selection(ok(paths["panel_r_layer"])) == results_selection(ok(paths["panel_hl"]))


def test_a_frame_change_does_not_colour_a_mesh_that_no_longer_matches(archive, paths):
    """Check 1 (frame change): after the change, going to frame 0 does not write frame 0's colours onto the tissue
    (the heat handler checks the target before it colours)."""
    done(paths["open"], "Open R'")
    ok(paths["tamper"])
    d0 = ok(paths["d_r_f0"])["dump"]
    assert d0["frame"] == 0
    assert not [v for v in heat(one(d0, O_T)) if shows(v, "final", 0)], "frame 0's colours were written on the changed mesh"


def test_the_heat_check_box_does_not_colour_a_mesh_that_no_longer_matches(archive, paths):
    """Check 1 (compare toggle): turning the colours off and on again with the changed mesh colours nothing with
    the current frame's distances."""
    done(paths["open"], "Open R'")
    ok(paths["tamper"])
    d = ok(paths["d_r_heat"])["dump"]
    assert not [v for v in heat(one(d, O_T)) if shows(v, "final", d["frame"])], "the changed mesh was coloured"


def test_a_highlight_does_not_carry_the_cache_onto_a_mesh_that_no_longer_matches(archive, paths):
    """Check 1 (highlight follow): highlighting again, and follow_lips, after the change either is refused (nothing
    changes) or makes a highlight that carries no cache: the checked cache is never put on a copy of a mesh that no
    longer matches it."""
    done(paths["open"], "Open R'")
    ok(paths["tamper"])
    before = ok(paths["d_r_f0"])["dump"]
    step = paths["r_hl"]
    assert "exception" not in step, step["exception"]
    after = ok(paths["d_r_hl"])["dump"]
    if step["finished"]:
        assert all(not caches(h) for h in g.highlights(after)), "the highlight copy plays the cache"
    else:
        assert state(after) == state(before)
    followed = ok(paths["d_r_follow"])["dump"]
    assert all(not caches(h) for h in g.highlights(followed)) or state(followed) == state(after)


def test_load_run_folder_onto_a_mesh_that_no_longer_matches_is_refused(archive, paths):
    done(paths["open"], "Open R'")
    ok(paths["tamper"])
    before = ok(paths["d_r_heat"])["dump"]
    refused(paths["r_load"], "Load run folder on a changed mesh")
    assert state(ok(paths["d_r_load"])["dump"]) == state(before)


# --- check 1: first loads that must be refused, and a damaged run that must not fall back ------------------------


@pytest.fixture(scope="module")
def first_loads(archive, tmp_path_factory) -> dict:
    a = archive
    tmp = tmp_path_factory.mktemp("c02_guard_first")
    run = g.copy_run(a, tmp / "run")
    steps = [("open", open_step(a, a["R"])),
             ("tamper", {"do": "tamper", "object_id": O_T, "how": "faces_in_place", "faces": RECUT}),
             ("d0", {"do": "dump"}),
             ("lrf", {"do": "load_run_folder", "directory": str(run)}), ("d1", {"do": "dump"}),
             ("lpb", {"do": "load_playback", "directory": str(run), "version": "final"}), ("d2", {"do": "dump"}),
             ("open2", open_step(a, a["R"])),
             ("tamper2", {"do": "tamper", "object_id": O_T, "how": "co", "row": 2, "axis": 2, "value": 0.5}),
             ("d3", {"do": "dump"}), ("lrf2", {"do": "load_run_folder", "directory": str(run)}), ("d4", {"do": "dump"}),
             ("open3", open_step(a, a["R"])), ("d5", {"do": "dump"}),
             ("lrf_dmg", {"do": "load_run_folder", "directory": str(a["damaged"])}), ("d6", {"do": "dump"}),
             ("lpb_dmg", {"do": "load_playback", "directory": str(a["damaged"]), "version": "physics"}),
             ("d7", {"do": "dump"}),
             ("lpb_ok", {"do": "load_playback", "directory": str(run), "version": "physics"}),
             ("f1", {"do": "frame", "frame": 1}), ("d8", {"do": "dump"})]
    return session(a, tmp, steps)


@pytest.mark.parametrize("key,dump_before,dump_after", [("lrf", "d0", "d1"), ("lpb", "d0", "d2"), ("lrf2", "d3", "d4")])
def test_a_first_load_onto_a_mesh_that_does_not_match_is_refused(archive, first_loads, key, dump_before, dump_after):
    """Check 1 (first load): Load run folder / Load result of an archived run onto the tissue whose rest diagonal is cut
    the other way, or whose row 2 moved, is refused; nothing in the scene changes (no cache, no new object)."""
    done(first_loads["open"], "Open R")
    before = ok(first_loads[dump_before])["dump"]
    refused(first_loads[key], key)
    assert state(ok(first_loads[dump_after])["dump"]) == state(before)


@pytest.mark.parametrize("key,dump_after", [("lrf_dmg", "d6"), ("lpb_dmg", "d7")])
def test_a_damaged_run_is_refused_and_not_previewed_as_a_package(archive, first_loads, key, dump_after):
    """Check 1 / spec 5.2: a run folder whose final array no longer matches its provenance is refused (damage does
    not fall back to its playback.json as a package); no object and no cache is added."""
    done(first_loads["open3"], "Open R")
    refused(first_loads[key], key)
    assert state(ok(first_loads[dump_after])["dump"]) == state(ok(first_loads["d5"])["dump"])


def test_load_result_of_an_archived_run_attaches_the_chosen_layer(archive, first_loads):
    """Check 1 (first load, positive): Load result with version physics on the untouched mesh plays physics."""
    done(first_loads["lpb_ok"], "Load result (physics) of the run")
    tissue_playing(ok(first_loads["d8"])["dump"], archive, archive["R"], "physics", 1)


# --- check 1: a wrong layer handed back on a layer switch ---------------------------------------------------------


@pytest.fixture(scope="module")
def wrong_layer(archive, tmp_path_factory) -> dict:
    a = archive
    tmp = tmp_path_factory.mktemp("c02_guard_wrong_layer")
    run = g.copy_run(a, tmp / "run")
    decoy = tmp / "decoy.pc2"
    decoy.write_bytes(pc2_bytes(DECOY))
    steps = [("open", open_step(a, a["R"])),
             ("att", {"do": "attach", "results": str(run), "object_id": O_T, "surface_id": F_T, "layer": "physics"}),
             ("f1", {"do": "frame", "frame": 1}), ("d0", {"do": "dump"}), ("p0", {"do": "panel"}),
             ("bad", {"do": "set_layer", "layer": "final", "fault": "other_layer"}), ("d1", {"do": "dump"}),
             ("p1", {"do": "panel"}),
             ("good", {"do": "set_layer", "layer": "final"}), ("d2", {"do": "dump"}),
             # a cache nobody checked, put on the tissue's modifier by hand, must not reach the highlight
             ("hl", {"do": "highlight", "target": "attachment.hold"}),
             ("decoy", {"do": "decoy_cache", "object_id": O_T, "pc2": str(decoy)}),
             ("follow", {"do": "follow"}), ("d3", {"do": "dump"}),
             ("hl2", {"do": "highlight", "target": "attachment.hold"}), ("d4", {"do": "dump"})]
    return session(a, tmp, steps)


def test_a_layer_switch_that_gets_the_other_layer_back_is_refused(archive, wrong_layer):
    """Check 1 (wrong layer): switching to final while the export hands back a whole, self-consistent export of
    physics is refused; the physics cache, frame and selected layer stay; the same switch without the fault plays
    final."""
    done(wrong_layer["att"], "attaching physics")
    before = ok(wrong_layer["d0"])["dump"]
    tissue_playing(before, archive, archive["R"], "physics", 1)
    step = refused(wrong_layer["bad"], "switching to final with the other layer handed back")
    assert step["fault_hits"] >= 1, f"no `results export-playback` ran, so the fault never hit: {step['spawned']}"
    assert state(ok(wrong_layer["d1"])["dump"]) == state(before)
    assert results_selection(ok(wrong_layer["p1"])) == results_selection(ok(wrong_layer["p0"]))
    done(wrong_layer["good"], "switching to final")
    tissue_playing(ok(wrong_layer["d2"])["dump"], archive, archive["R"], "final", 1)


def test_the_highlight_never_follows_a_cache_nobody_checked(archive, wrong_layer):
    """Check 1 / spec 6 step 4 (highlight follow): the tissue's modifier is pointed by hand at another PC2 of the same
    size; follow_lips and a new highlight do not put that file on the highlight."""
    done(wrong_layer["hl"], "highlight")
    ok(wrong_layer["decoy"])
    for key in ("d3", "d4"):
        for h in g.highlights(ok(wrong_layer[key])["dump"]):
            assert all(m["file"].get("hex") != pc2_bytes(DECOY).hex() for m in caches(h)), \
                f"{key}: the highlight plays the unchecked cache"


# --- check 1: Ziva without a final layer; a Ziva package changed after the comparison ----------------------------


@pytest.fixture(scope="module")
def ziva_no_final(archive, tmp_path_factory) -> dict:
    a = archive
    tmp = tmp_path_factory.mktemp("c02_guard_ziva_no_final")
    run = g.copy_run(a, tmp / "run")
    steps = [("open", open_step(a, a["R"])), ("load", {"do": "load_run_folder", "directory": str(run)}),
             ("zf", {"do": "ziva_folder", "folder": str(a["ziva_no_final"])}), ("compare", {"do": "compare"}),
             ("show_ziva", {"do": "prop", "name": "asrp_show_ziva", "value": True}),
             ("show_heat", {"do": "prop", "name": "asrp_show_heat", "value": True}),
             ("f1", {"do": "frame", "frame": 1}), ("d_final", {"do": "dump"}), ("p_final", {"do": "panel"}),
             ("to_phys", {"do": "set_layer", "layer": "physics"}), ("f1b", {"do": "frame", "frame": 1}),
             ("d_phys", {"do": "dump"})]
    return session(a, tmp, steps)


def test_without_zivas_final_the_overlay_is_hidden_and_said_and_the_heat_borrows_nothing(archive, ziva_no_final):
    """Check 1: our final shown, Ziva's export has no usable final: no Ziva object is visible (its physics is not
    shown in final's place), the Compare panel says final has no Ziva counterpart, and the tissue carries no colours
    of the physics distances; switching to physics shows Ziva's physics and the physics colours."""
    done(ziva_no_final["load"], "Load run folder")
    done(ziva_no_final["compare"], "Compare")
    d = ok(ziva_no_final["d_final"])["dump"]
    tissue_playing(d, archive, archive["R"], "final", 1)
    shown = reference_objects(d)
    assert not shown, f"a Ziva object is visible while ours shows final: {[o['name'] for o in shown]} " \
                      f"plays {[caches(o)[0]['file']['path'] for o in shown]}"
    texts = compare_texts(ok(ziva_no_final["p_final"]))
    assert [t for t in texts if "final" in t.lower()], f"the Compare panel does not say what is missing: {texts}"
    for f in (0, 1):
        assert not [v for v in heat(one(d, O_T)) if shows(v, "physics", f)], "the physics colours were borrowed"
    done(ziva_no_final["to_phys"], "switching to physics")
    dp = ok(ziva_no_final["d_phys"])["dump"]
    [z] = reference_objects(dp)
    playing(z, g.ziva_pc2("physics"), g.ziva_mm("physics")[1])
    assert shows(heat(one(dp, O_T))[0], "physics", 1)


@pytest.fixture(scope="module")
def ziva_changed(archive, tmp_path_factory) -> dict:
    a = archive
    tmp = tmp_path_factory.mktemp("c02_guard_ziva_changed")
    run = g.copy_run(a, tmp / "run")
    steps = [("open", open_step(a, a["R"])), ("load", {"do": "load_run_folder", "directory": str(run)}),
             ("to_phys", {"do": "set_layer", "layer": "physics"}),
             ("zf", {"do": "ziva_folder", "folder": str(a["ziva"])}), ("compare", {"do": "compare"}),
             ("show_ziva", {"do": "prop", "name": "asrp_show_ziva", "value": True}),
             ("f1", {"do": "frame", "frame": 1}), ("d0", {"do": "dump"}),
             ("swap", {"do": "swap_reference_final"}),
             ("to_final", {"do": "set_layer", "layer": "final"}), ("f1b", {"do": "frame", "frame": 1}),
             ("d1", {"do": "dump"})]
    return session(a, tmp, steps)


def test_a_ziva_package_changed_after_the_comparison_is_not_played(archive, ziva_changed):
    """Check 1 (compare switch): Ziva's playback_final.pc2 is overwritten with its physics bytes (same size, same
    header) after the comparison; switching our layer to final either is refused (nothing changes) or leaves no
    visible Ziva object playing anything but Ziva's real final frames."""
    done(ziva_changed["compare"], "Compare")
    before = ok(ziva_changed["d0"])["dump"]
    [z] = reference_objects(before)
    playing(z, g.ziva_pc2("physics"), g.ziva_mm("physics")[1])
    ok(ziva_changed["swap"])
    step = ziva_changed["to_final"]
    assert "exception" not in step, step["exception"]
    after = ok(ziva_changed["d1"])["dump"]
    if not step["finished"]:
        assert state(after) == state(before)
        return
    tissue_playing(after, archive, archive["R"], "final", 1)
    for z in reference_objects(after):
        assert caches(z)[0]["file"]["hex"] == g.ziva_pc2("final").hex(), \
            f"{z['name']} plays a Ziva cache that is not Ziva's final"


# --- check 2: the old package preview -----------------------------------------------------------------------------

B_FRAMES = [PLATE, [[x, y, z + 1.0] for x, y, z in PLATE]]


@pytest.fixture(scope="module")
def packages(archive, tmp_path_factory) -> dict:
    tmp = tmp_path_factory.mktemp("c02_guard_packages")
    a_pkg = g.bundle_package(tmp / "pkg_a", REST, FACES, PHYSICS, FINAL)  # the tissue's own rest rows and faces
    b_pkg = g.bundle_package(tmp / "pkg_b", PLATE, FACES, B_FRAMES)  # same size, other rest
    q_pkg = g.bundle_package(tmp / "pkg_q", REST, FACES, [f["positions"] for f in PRODUCER])  # re-cut source
    bare = tmp / "bare"
    bare.mkdir()
    shutil.copyfile(a_pkg / "playback.pc2", bare / "playback.pc2")
    return {"tmp": tmp, "A": a_pkg, "B": b_pkg, "Q": q_pkg, "bare": bare,
            "idA": g.bundle_id(a_pkg), "idB": g.bundle_id(b_pkg), "idQ": g.bundle_id(q_pkg)}


@pytest.fixture(scope="module")
def preview(archive, packages, tmp_path_factory) -> dict:
    a, p = archive, packages
    tmp = tmp_path_factory.mktemp("c02_guard_preview")

    def attach(results, oid, sid):
        return {"do": "attach", "results": str(results), "object_id": oid, "surface_id": sid, "layer": "physics"}

    steps = [("bystander", {"do": "bystander", "name": "Bystander"}), ("d_empty", {"do": "dump"}),
             ("lpA", {"do": "load_playback", "directory": str(p["A"]), "version": "physics"}),
             ("panelA", {"do": "panel"}), ("f1", {"do": "frame", "frame": 1}), ("dA1", {"do": "dump"}),
             ("attB", attach(p["B"], O_B, F_B)), ("dAB", {"do": "dump"}),
             ("markB", {"do": "tamper", "object_id": O_B, "bundle": p["idA"], "how": "mark", "key": "asrp_bundle_id",
                        "value": p["idB"]}), ("dmk", {"do": "dump"}),
             ("attB2", attach(p["B"], O_B, F_B)), ("dAB2", {"do": "dump"}),
             ("bare_file", attach(p["bare"] / "playback.pc2", O_B, F_B)), ("d_bare1", {"do": "dump"}),
             ("bare_dir", {"do": "load_playback", "directory": str(p["bare"]), "version": "physics"}),
             ("d_bare2", {"do": "dump"}),
             ("open", open_step(a, a["R"])), ("dR", {"do": "dump"}),
             ("attA_T", attach(p["A"], O_T, F_T)), ("dR2", {"do": "dump"}),
             ("lpA2", {"do": "load_playback", "directory": str(p["A"]), "version": "physics"}),
             ("f1b", {"do": "frame", "frame": 1}), ("dR3", {"do": "dump"}),
             ("lpQ", {"do": "load_playback", "directory": str(p["Q"]), "version": "physics"}),
             ("f1q", {"do": "frame", "frame": 1}), ("dQ1", {"do": "dump"}), ("f0q", {"do": "frame", "frame": 0}),
             ("dQ0", {"do": "dump"})]
    return session(a, tmp, steps)


def previews(dump: dict, bid: str) -> list:
    return [o for o in dump["objects"] if o["type"] == "MESH" and o.get("points") is None
            and o.get("marks", {}).get("asrp_bundle_id") == bid]


def the_preview(dump: dict, bid: str) -> dict:
    found = previews(dump, bid)
    seen = sorted({o.get("marks", {}).get("asrp_bundle_id", "<none>") for o in dump["objects"] if o["type"] == "MESH"})
    assert len(found) == 1, f"{len(found)} meshes are marked with bundle id {bid}; bundle ids seen: {seen}"
    return found[0]


def check_preview(obj: dict, rest, faces, pc2: bytes, frame_values) -> None:
    assert obj["rows"] == list(range(len(rest))), obj["rows"]
    assert obj["co_f32_hex"] == f32_hex(rest) and obj["polygons"] == faces
    for key in ("asrp_store_id", "asrp_revision"):  # spec 6: an unavailable U/R is not written as a made-up string
        assert obj["marks"].get(key) in (None, ""), (key, obj["marks"])
    assert obj["marks"].get("asrp_order_scope") in (None, "bundle_only"), obj["marks"]
    playing(obj, pc2, frame_values)


def test_a_package_preview_is_built_from_its_own_rest_and_marked_with_its_bundle_id(archive, packages, preview):
    """Check 2: Load result of an old package builds one preview mesh from the package's rest rows and faces (float32
    bits, -0.0 and the half-way value included), rows 0..3, marked with the package's bundle id (spec 5.2 item 3,
    recomputed here), no made-up store or revision; it plays the package's physics PC2, row 2 at z = 2 mm on frame 1;
    the panel says "Bundle only ... point order unverified" within the 34-character lines."""
    done(preview["lpA"], "Load result of package A")
    d = ok(preview["dA1"])["dump"]
    obj = the_preview(d, packages["idA"])
    check_preview(obj, REST, FACES, pc2_bytes(PHYSICS), PHYSICS[1])
    assert d["fps"] / d["fps_base"] == 24.0
    panel = ok(preview["panelA"])
    assert not panel["errors"], panel["errors"]
    joined = " ".join(" ".join(t["text"] for t in panel["texts"]).split())
    assert "Bundle only" in joined and "point order unverified" in joined, joined
    long = [t["text"] for t in panel["texts"] if len(t["text"].rstrip()) > 34]
    assert not long, f"lines longer than 34 characters: {long}"


def test_another_package_of_the_same_size_is_refused_on_the_preview(archive, packages, preview):
    """Check 2: package B (same size, other rest) on A's preview is refused; with A's preview given B's bundle id it is
    still refused (its rows are A's rest, not B's); A's preview keeps A's cache."""
    done(preview["lpA"], "Load result of package A")
    before = ok(preview["dA1"])["dump"]
    refused(preview["attB"], "package B on A's preview")
    assert state(ok(preview["dAB"])["dump"]) == state(before)
    ok(preview["markB"])
    marked = ok(preview["dmk"])["dump"]
    assert previews(marked, packages["idB"]), "the test's mark did not take"
    refused(preview["attB2"], "package B on A's preview carrying B's bundle id")
    assert state(ok(preview["dAB2"])["dump"]) == state(marked)


def test_a_bare_pc2_is_refused(archive, packages, preview):
    """Check 2 / spec 5.2: a lone PC2 has no rest surface: attaching it, or loading a folder that holds only it, is
    refused and adds nothing."""
    before = ok(preview["dAB2"])["dump"]
    refused(preview["bare_file"], "a bare PC2")
    assert state(ok(preview["d_bare1"])["dump"]) == state(before)
    refused(preview["bare_dir"], "a folder with only a PC2")
    assert state(ok(preview["d_bare2"])["dump"]) == state(before)


def test_a_package_never_covers_a_scene_tissue_even_with_the_same_rest(archive, packages, preview):
    """Check 2: package A has exactly the tissue's rest rows and faces; attaching it to tissue.tissue of the opened
    scene is refused and changes nothing; Load result of it while the scene is open builds its own preview and puts
    no cache on the tissue."""
    done(preview["open"], "Open R")
    before = ok(preview["dR"])["dump"]
    refused(preview["attA_T"], "package A on the scene tissue")
    assert state(ok(preview["dR2"])["dump"]) == state(before)
    done(preview["lpA2"], "Load result of package A with the scene open")
    d = ok(preview["dR3"])["dump"]
    assert not caches(one(d, O_T)), "the package's cache went onto the scene tissue"
    assert one(d, O_T)["marks"].get("asrp_bundle_id") in (None, ""), "the scene tissue was stamped with a bundle id"
    assert previews(d, packages["idA"]), "no preview of package A"


def test_a_package_whose_source_recut_its_second_frame_plays_on_the_rest_connectivity(archive, packages, preview):
    """Check 2: the source re-triangulated frame 1 (proved by a guard), the package carries one rest connectivity
    and fixed rows: the preview plays frame 1's rows and frame 0's, its polygons stay the rest's."""
    done(preview["lpQ"], "Load result of the re-cut package")
    for key, frame in (("dQ1", 1), ("dQ0", 0)):
        d = ok(preview[key])["dump"]
        obj = the_preview(d, packages["idQ"])
        check_preview(obj, REST, FACES, pc2_bytes([f["positions"] for f in PRODUCER]), PRODUCER[frame]["positions"])
        assert obj["eval_polygons"] == FACES
    print(json.dumps({"evidence": "ticket 011 re-cut package", "source_faces": [f["faces"] for f in PRODUCER],
                      "rest_faces": FACES, "frame1_rows": PRODUCER[1]["positions"]}))


# --- ruling 72: a bone that is another surface in the open scene is a note on every entry; a malformed view refuses ----

PLATE3 = [[x, y, z + 1.0] for x, y, z in PLATE]  # the open scene's plate: same rows and faces, another rest shape
NEGATION = re.compile(r"\b(no|not|cannot|can't|isn't|off|hidden|unavailable|missing|damaged)\b|cut off", re.IGNORECASE)


def plate_moved_revision(archive: dict, root) -> str:
    """R3: the archived run's revision with only plate.obj moved up 1 mm (scene.json's digests of it follow), published
    into the same store. Its tissue is R's surface; its bone.plate is another surface than the result's (ruling 72)."""
    folder = root / "scene_plate3"
    folder.mkdir(parents=True)
    for name in [*g.INVENTORY, "scene.json"]:
        shutil.copyfile(archive["run"] / name, folder / name)
    (folder / "plate.obj").write_text("".join(f"v {x!r} {y!r} {z!r}\n" for x, y, z in PLATE3)
                                      + "".join("f " + " ".join(str(i + 1) for i in f) + "\n" for f in FACES),
                                      encoding="ascii", newline="\n")
    digest = g.sha((folder / "plate.obj").read_bytes())
    v1 = json.loads((folder / "scene.json").read_text(encoding="utf-8"))
    [plate] = [b for b in v1["bones"] if b["name"] == "plate"]
    plate["mesh"]["sha256"] = plate["source_obj"]["sha256"] = digest
    (folder / "scene.json").write_text(json.dumps(v1, indent=2, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n")
    store_id, revision = g.publish(archive["store"], folder, g.INVENTORY)
    assert store_id == archive["store_id"]
    return revision


@pytest.fixture(scope="module")
def plate_moved(archive, tmp_path_factory) -> dict:
    """Open R3; attach physics with `asrp.attach_result`; Load result (final); the layer button (physics); Load run
    folder; then the same attach with the result's view of bone.plate malformed (no reference digest); then Open R (the
    result's own revision, every bone the same) and Load run folder."""
    a = archive
    tmp = tmp_path_factory.mktemp("c02_guard_plate_moved")
    run = g.copy_run(a, tmp / "run")
    r3 = plate_moved_revision(a, tmp)
    att = {"do": "attach", "results": str(run), "object_id": O_T, "surface_id": F_T, "layer": "physics"}
    steps = [("open", open_step(a, r3)),
             ("att", att), ("f_att", {"do": "frame", "frame": 1}), ("d_att", {"do": "dump"}), ("p_att", {"do": "panel"}),
             ("lpb", {"do": "load_playback", "directory": str(run), "version": "final"}),
             ("f_lpb", {"do": "frame", "frame": 1}), ("d_lpb", {"do": "dump"}), ("p_lpb", {"do": "panel"}),
             ("lay", {"do": "set_layer", "layer": "physics"}),
             ("f_lay", {"do": "frame", "frame": 1}), ("d_lay", {"do": "dump"}), ("p_lay", {"do": "panel"}),
             ("lrf", {"do": "load_run_folder", "directory": str(run)}),
             ("f_lrf", {"do": "frame", "frame": 1}), ("d_lrf", {"do": "dump"}), ("p_lrf", {"do": "panel"}),
             ("bad", {**att, "fault": "view_no_reference", "fault_revision": a["R"], "fault_object": O_P}),
             ("d_bad", {"do": "dump"}), ("p_bad", {"do": "panel"}),
             ("open_r", open_step(a, a["R"])), ("lrf_r", {"do": "load_run_folder", "directory": str(run)}),
             ("f_r", {"do": "frame", "frame": 1}), ("d_r", {"do": "dump"}), ("p_r", {"do": "panel"})]
    out = session(a, tmp, steps)
    out["R3"] = r3
    return out


def test_the_plate_moved_revision_differs_from_the_result_only_in_the_plate(archive, tmp_path):
    """Guard: R3's plate fingerprint is not R's, its tissue fingerprint is; the run's manifest has a rigid track for
    bone.plate (so the result does carry that bone's motion)."""
    r3 = plate_moved_revision(archive, tmp_path)
    views = {}
    for rev in (archive["R"], r3):
        proc = subprocess.run([sys.executable, "-m", "asrp_core.cli", "scene", "inspect", rev, "--store",
                               str(archive["store"])], cwd=tmp_path, capture_output=True, text=True, encoding="utf-8",
                              errors="replace", timeout=600)
        assert proc.returncode == 0, proc.stdout + proc.stderr
        views[rev] = {s["object_id"]: s["reference_sha256"] for s in json.loads(proc.stdout)["surfaces"]}
    assert views[archive["R"]][O_P] == archive["H_plate"] and views[r3][O_P] == g.fingerprint(PLATE3, FACES)
    assert views[r3][O_P] != views[archive["R"]][O_P] and views[r3][O_T] == views[archive["R"]][O_T] == archive["H"]
    proc = subprocess.run([sys.executable, "-m", "asrp_core.cli", "results", "inspect", str(archive["run"])],
                          cwd=tmp_path, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=600)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    tracks = json.loads(proc.stdout)["rigid_tracks"]
    assert [t["surface_id"] for t in tracks if t["object_id"] == O_P] == [F_P], tracks


def plate_lines(panel: dict) -> list:
    """Lines of the Results panel (at most 34 characters) that name the plate and say it does not move."""
    assert not panel["errors"], panel["errors"]
    return [t["text"] for t in panel["texts"] if t["panel"].startswith("ASRP_PT_results")
            and len(t["text"].rstrip()) <= 34 and "plate" in t["text"]
            and re.search(r"animat|motion|mov", t["text"], re.IGNORECASE) and NEGATION.search(t["text"])]


ENTRIES = [("att", "d_att", "p_att", "physics"), ("lpb", "d_lpb", "p_lpb", "final"), ("lay", "d_lay", "p_lay", "physics"),
           ("lrf", "d_lrf", "p_lrf", "final")]


@pytest.mark.parametrize("key,dump_key,panel_key,layer", ENTRIES, ids=[e[0] for e in ENTRIES])
def test_a_bone_that_is_another_surface_is_left_at_rest_and_said_on_every_entry(archive, plate_moved, key, dump_key,
                                                                                panel_key, layer):
    """Ruling 72: the open scene R3's bone.plate is another surface than the result's (R) while the tissue is the same.
    Through the attach operator, Load result, a layer button and Load run folder: the tissue's cache is attached, the
    plate has no animation, and the Results panel draws a line of at most 34 characters naming the plate and saying it
    is not animated."""
    done(plate_moved["open"], "Open R3")
    done(plate_moved[key], key)
    dump = ok(plate_moved[dump_key])["dump"]
    tissue_playing(dump, archive, plate_moved["R3"], layer, 1)
    assert one(dump, O_P)["animation"] == [], "the plate of another surface was animated with the result's track"
    texts = [t["text"] for t in ok(plate_moved[panel_key])["texts"] if t["panel"].startswith("ASRP_PT_results")]
    assert plate_lines(ok(plate_moved[panel_key])), f"{key}: no Results line says the plate is not animated: {texts}"


def test_with_every_bone_the_same_the_plate_moves_and_no_such_line_is_drawn(archive, plate_moved):
    """Ruling 72 (control): Open R, the result's own revision; Load run folder animates the plate with its track and the
    Results panel has no line about a bone that is not animated."""
    done(plate_moved["open_r"], "Open R")
    done(plate_moved["lrf_r"], "Load run folder on R")
    dump = ok(plate_moved["d_r"])["dump"]
    tissue_playing(dump, archive, archive["R"], "final", 1)
    assert one(dump, O_P)["animation"], "with the same plate the result's track was not keyed"
    assert not plate_lines(ok(plate_moved["p_r"]))


def test_a_result_view_malformed_about_a_bone_refuses_the_attach(archive, plate_moved):
    """Ruling 72: the result's scene view (`asrp scene inspect R`, what the add-on asks the core) has bone.plate's
    surface entry without its reference digest: the attach is refused and nothing in the scene or the panel changes."""
    done(plate_moved["lrf"], "Load run folder on R3")
    step = refused(plate_moved["bad"], "the attach with a malformed result view")
    assert step["fault_hits"] >= 1, f"no `scene inspect` of R ran, so the fault never hit: {step['spawned']}"
    assert state(ok(plate_moved["d_bad"])["dump"]) == state(ok(plate_moved["d_lrf"])["dump"])
    assert results_selection(ok(plate_moved["p_bad"])) == results_selection(ok(plate_moved["p_lrf"]))


# --- ruling 73: only a mesh that really shows the verified cache is followed; the heat map survives a cut file ------


def compare_says_no_heat(panel: dict) -> list:
    """Lines of the Compare panel that say the difference colours are not shown (not the check box or the scale)."""
    return [t for t in compare_texts(panel) if re.search(r"colou?r|heat|difference", t, re.IGNORECASE)
            and NEGATION.search(t)]


def highlight_at(dump: dict, rows_mm) -> bool:
    hls = g.highlights(dump)
    if len(hls) != 1:
        return False
    want = sorted([f32(c) * SCALE for c in rows_mm[r]] for r in g.HOLD_ROWS)
    got = sorted(hls[0]["points"])
    return len(got) == len(want) and all(math.dist(p, q) < NEAR for p, q in zip(got, want))


HAND = "Hand cache"
DISPLACE = "Hand displace"


@pytest.fixture(scope="module")
def stack(archive, tmp_path_factory) -> dict:
    """Open R, Load run folder (final), Compare with the full Ziva export, the colours on, the highlight of "hold"
    following at frame 1. Then (a) a hand-made Mesh Cache after the attached one, (b) the attached modifier's frame
    start -1 (frame 0 then shows the deformed frame 1), (c) a Displace in front of it; each is undone again. Then
    the comparison's heatmap_*.f32 cut to half: a frame change (handlers trapped), and an attach."""
    a = archive
    tmp = tmp_path_factory.mktemp("c02_guard_stack")
    run = g.copy_run(a, tmp / "run")
    decoy = tmp / "decoy.pc2"
    decoy.write_bytes(pc2_bytes(DECOY))

    def look(tag, there, frame):  # leave the frame, come back (the handlers run), follow, read everything
        return [(f"{tag}_away", {"do": "frame", "frame": there}), (f"{tag}_f", {"do": "frame", "frame": frame}),
                (f"{tag}_follow", {"do": "follow"}), (f"d_{tag}", {"do": "dump"}), (f"p_{tag}", {"do": "panel"})]

    steps = [("open", open_step(a, a["R"])), ("load", {"do": "load_run_folder", "directory": str(run)}),
             ("zf", {"do": "ziva_folder", "folder": str(a["ziva"])}), ("compare", {"do": "compare"}),
             ("show_heat", {"do": "prop", "name": "asrp_show_heat", "value": True}),
             ("f1", {"do": "frame", "frame": 1}), ("hl", {"do": "highlight", "target": "attachment.hold"}),
             *look("ok", 0, 1),
             ("a", {"do": "mod_add", "object_id": O_T, "type": "MESH_CACHE", "name": HAND, "pc2": str(decoy)}),
             *look("a", 0, 1), ("a_undo", {"do": "mod_remove", "object_id": O_T, "name": HAND}), *look("a_back", 0, 1),
             ("b", {"do": "mod_set", "object_id": O_T, "prop": "frame_start", "value": -1.0}), *look("b", 1, 0),
             ("b_undo", {"do": "mod_set", "object_id": O_T, "prop": "frame_start", "value": 0.0}), *look("b_back", 0, 1),
             ("c", {"do": "mod_add", "object_id": O_T, "type": "DISPLACE", "name": DISPLACE, "index": 0}),
             *look("c", 0, 1), ("c_undo", {"do": "mod_remove", "object_id": O_T, "name": DISPLACE}),
             *look("c_back", 0, 1),
             ("cut", {"do": "truncate", "folder": str(run / "compare"), "pattern": "heatmap_*.f32"}),
             ("t_frame", {"do": "frame", "frame": 0, "trap": True}), ("d_t_frame", {"do": "dump"}),
             ("p_t_frame", {"do": "panel"}),
             ("t_att", {"do": "attach", "results": str(run), "object_id": O_T, "surface_id": F_T, "layer": "final"}),
             ("f_t_att", {"do": "frame", "frame": 1, "trap": True}), ("d_t_att", {"do": "dump"}),
             ("p_t_att", {"do": "panel"})]
    return session(a, tmp, steps)


def test_the_stack_set_up_follows_and_colours_before_any_change(archive, stack):
    """Ruling 73 (control): after the verified attach the highlight sits on final frame 1's rows 0 and 1 and the
    tissue carries final frame 1's colours."""
    done(stack["load"], "Load run folder")
    done(stack["compare"], "Compare")
    d = ok(stack["d_ok"])["dump"]
    tissue_playing(d, archive, archive["R"], "final", 1)
    assert highlight_at(d, FINAL[1]), g.highlights(d)
    assert [v for v in heat(one(d, O_T)) if shows(v, "final", 1)], one(d, O_T)["colours"]


STACK_CASES = [("a", 1, "a second, hand-made Mesh Cache after the attached one"),
               ("b", 0, "the attached modifier's frame start changed to -1"),
               ("c", 1, "a Displace modifier in front of the attached one")]


@pytest.mark.parametrize("tag,frame,what", STACK_CASES, ids=[c[0] for c in STACK_CASES])
def test_a_stack_that_no_longer_shows_the_verified_cache_is_not_followed(archive, stack, tag, frame, what):
    """Ruling 73: with the stack changed at a deformed frame (the evaluated tissue is not at rest), the highlight stays
    at rest and the colours of that frame are not written: they are off, or the Compare panel says why."""
    ok(stack[tag])
    d = ok(stack[f"d_{tag}"])["dump"]
    assert d["frame"] == frame
    t = one(d, O_T)
    assert t["eval_local_f32_hex"] != f32_hex(REST), f"set-up: frame {frame} is not deformed with {what}"
    assert highlight_at(d, REST), f"{what}: the highlight is not at rest: {g.highlights(d)}"
    assert not [v for v in heat(t) if shows(v, "final", frame)], f"{what}: frame {frame}'s colours were written"
    assert not heat(t) or compare_says_no_heat(ok(stack[f"p_{tag}"])), \
        f"{what}: colours are on the tissue and the Compare panel does not say why: {compare_texts(ok(stack[f'p_{tag}']))}"


@pytest.mark.parametrize("tag", ["a_back", "b_back", "c_back"])
def test_restoring_the_stack_makes_the_highlight_and_the_colours_work_again(archive, stack, tag):
    """Ruling 73 (control): the hand-made change undone, at frame 1 the highlight follows final frame 1 and the tissue
    carries final frame 1's colours."""
    ok(stack[tag.replace("_back", "_undo")])
    d = ok(stack[f"d_{tag}"])["dump"]
    tissue_playing(d, archive, archive["R"], "final", 1)
    assert highlight_at(d, FINAL[1]), g.highlights(d)
    assert [v for v in heat(one(d, O_T)) if shows(v, "final", 1)], one(d, O_T)["colours"]


def test_a_cut_heat_file_breaks_neither_the_frame_handler_nor_the_attach(archive, stack):
    """The comparison's heatmap_*.f32 cut to half its bytes: a frame change raises nothing in any frame-change handler,
    an attach finishes with no exception leaving the operator and its cache is installed; after each the Compare panel
    says there is no difference colour map."""
    ok(stack["cut"])
    step = ok(stack["t_frame"])
    assert not step["handler_errors"], f"a frame-change handler raised: {step['handler_errors']}"
    assert compare_says_no_heat(ok(stack["p_t_frame"])), compare_texts(ok(stack["p_t_frame"]))
    att = stack["t_att"]
    assert "exception" not in att, att["exception"]
    assert att["finished"] and "Traceback" not in att["error"], f"the attach did not finish cleanly: {att['error']}"
    assert not ok(stack["f_t_att"])["handler_errors"], stack["f_t_att"]["handler_errors"]
    tissue_playing(ok(stack["d_t_att"])["dump"], archive, archive["R"], "final", 1)
    assert compare_says_no_heat(ok(stack["p_t_att"])), compare_texts(ok(stack["p_t_att"]))


# --- ruling 73: verified again when a file is loaded ------------------------------------------------------------------


@pytest.fixture(scope="module")
def reloaded(archive, tmp_path_factory) -> dict:
    """Process 1: Open R, attach final, the highlight of "hold" following at frame 1, save. Process 2: load the file,
    frame 1. Then the cache file is replaced by DECOY's bytes (same length). Process 3: load the file, frame 1. All three
    use the same runs folder, so the export folder the attach recorded is where it was."""
    a = archive
    tmp = tmp_path_factory.mktemp("c02_guard_reloaded")
    run = g.copy_run(a, tmp / "run")
    blend = tmp / "attached.blend"
    first = session(a, tmp, [("open", open_step(a, a["R"])),
                             ("att", {"do": "attach", "results": str(run), "object_id": O_T, "surface_id": F_T,
                                      "layer": "final"}),
                             ("f1", {"do": "frame", "frame": 1}), ("hl", {"do": "highlight", "target": "attachment.hold"}),
                             ("follow", {"do": "follow"}), ("d", {"do": "dump"}), ("save", {"do": "save", "path": str(blend)})])
    reopen = [("load", {"do": "load", "path": str(blend)}), ("f1", {"do": "frame", "frame": 1}), ("d", {"do": "dump"})]
    same = session(a, tmp, reopen)
    cache = None
    if "dump" in first["d"]:
        [mod] = caches(one(first["d"]["dump"], O_T))
        cache = Path(mod["file"]["path"])
        replaced = pc2_bytes(DECOY)
        assert len(replaced) == cache.stat().st_size and replaced != cache.read_bytes()
        cache.write_bytes(replaced)
    changed = session(a, tmp, reopen)
    return {"first": first, "same": same, "changed": changed, "cache": cache}


def test_a_saved_attach_is_followed_again_after_loading(archive, reloaded):
    """Ruling 73 (control): saved with the highlight following, loaded in a new Blender with the cache untouched: the
    highlight sits on final frame 1's rows."""
    first = reloaded["first"]
    done(first["att"], "attach")
    assert highlight_at(ok(first["d"])["dump"], FINAL[1])
    done(first["save"], "save")
    done(reloaded["same"]["load"], "load")
    d = ok(reloaded["same"]["d"])["dump"]
    assert d["frame"] == 1 and highlight_at(d, FINAL[1]), g.highlights(d)


def test_a_cache_replaced_on_disk_is_not_followed_after_loading(archive, reloaded):
    """Ruling 73: the attached cache file replaced by other bytes of the same length while the file was closed; loaded
    in a new Blender, the highlight does not follow the replaced cache (it is at rest, or gone)."""
    done(reloaded["changed"]["load"], "load")
    d = ok(reloaded["changed"]["d"])["dump"]
    assert d["frame"] == 1
    hls = g.highlights(d)
    assert not highlight_at(d, DECOY[1]), "the highlight follows the replaced cache"
    assert not hls or highlight_at(d, REST), f"the highlight is not at rest: {hls}"


def test_the_driver_uses_the_float32_of_the_values():
    """Guard: f32 and struct agree on the half-way value and on -0.0."""
    assert struct.pack("<f", f32(g.TIE)) == struct.pack("<f", g.TIE)
    assert struct.pack("<f", -0.0) == b"\x00\x00\x00\x80"
