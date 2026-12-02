"""T-42 items 4 (R9) and 5 (P3): the add-on refuses a cut-off point cache and says clearly what is wrong with a
damaged playback.json; the panel's run time is the measured one, not a fixed number.

Both are tested on the add-on itself in a headless Blender (tests/blender_t42_panel.py), the way the existing
add-on tests do; without Blender on this machine they skip with NOT VERIFIED. The packages are made here with the
core's own writer (asrp_core.playback), so a good package is what a run writes.

Item 5, the measured time: a complete old run folder (since T-44: a copy of a real `asrp run` archive, made by
tests/c02_guard_support.py, with its run report's "timing" block replaced and provenance resealed) says how long the
run took; it is loaded with Load run folder onto its scene opened from the store. ASSUMPTION (the card does
not define "the run's measured time"): it is the whole run, generate_s + febio_s + post_s; the card's 3.3-3.6 s for
the coarse lattice is that sum (the archived coarse AA run: 0.917 + 1.144 + 1.579 = 3.64 s). The panel may round it to
whole seconds or to tenths. Two runs with different times must each show their own, so a fixed number cannot pass.
The fixed phrases the card lists must be gone from what the panel draws and from the panel's source and the docs.
"""

import hashlib
import json
import os
import re
import shutil
import struct
import subprocess
from pathlib import Path

import numpy as np
import pytest

from asrp_core import cli, doctor, playback

REPO = Path(__file__).resolve().parents[1]
SCRIPT = REPO / "tests" / "blender_t42_panel.py"
PHRASES = ["About 1 s per run", "About 30 s per run", "时间是写死的说法", "一两秒", "after about two seconds"]
PAGES = ["docs/06-ui.md", "docs/15-prototype.md", "docs/15-prototype.en.md"]


def blender_exe() -> Path:
    found = doctor.locate("ASRP_BLENDER", ["blender"], doctor.BLENDER_CANDIDATES)
    if found.path is None:
        pytest.skip(f"NOT VERIFIED: no Blender on this machine ({found.how})")
    return found.path


def run_blender(tmp: Path, jobs: list[dict]) -> list[dict]:
    spec = tmp / "jobs.json"
    result = tmp / "result.json"
    spec.write_text(json.dumps({"result": str(result), "jobs": jobs}), encoding="utf-8")
    # every export goes under this test's temporary folder, never into <repo>/runs
    env = {**os.environ, "ASRP_RUNS_DIR": str(tmp / "asrp_runs")}
    done = subprocess.run([str(blender_exe()), "--background", "--factory-startup", "--python-exit-code", "1",
                           "--python", str(SCRIPT), "--", str(spec)], capture_output=True, text=True,
                          encoding="utf-8", errors="replace", timeout=600, cwd=REPO, env=env)
    assert done.returncode == 0 and result.is_file(), done.stdout[-3000:] + done.stderr[-3000:]
    return json.loads(result.read_text(encoding="utf-8"))["jobs"]


def package(folder: Path, frames: int = 4) -> Path:
    """A playback package as a run writes it: a quad of 4 vertices, `frames` frames, physics and final versions."""
    folder.mkdir(parents=True)
    feb = folder / "model.feb"
    feb.write_text("<febio_spec/>\n", encoding="utf-8")
    vertices = [[0.0, 0.0, 0.0], [10.0, 0.0, 0.0], [10.0, 10.0, 0.0], [0.0, 10.0, 0.0]]
    moved = [[[x, y, z + f] for x, y, z in vertices] for f in range(frames)]
    playback.write_surface_bundle(folder, vertices, [[0, 1, 2, 3]], moved, 30.0, feb, "lips", "lips.obj",
                                  final_frames=[[[x, y, z + 0.5] for x, y, z in frame] for frame in moved])
    return folder


def test_the_package_helper_writes_a_whole_package(tmp_path):
    folder = package(tmp_path / "p")
    manifest = json.loads((folder / "playback.json").read_text(encoding="utf-8"))
    assert manifest["frame_count"] == 4 and manifest["cache"] == "playback.pc2"
    assert playback.read_pc2(folder / "playback.pc2").shape == (4, 4, 3)


# --- item 4: loading ----------------------------------------------------------------------------------------------


@pytest.fixture(scope="module")
def loads(tmp_path_factory) -> dict:
    tmp = tmp_path_factory.mktemp("t42_load")
    package(tmp / "good")
    cut = package(tmp / "cut")
    data = (cut / "playback.pc2").read_bytes()
    (cut / "playback.pc2").write_bytes(data[: len(data) - 24])  # the last two points of the last frame are gone
    no_cache = package(tmp / "no_cache")
    manifest = json.loads((no_cache / "playback.json").read_text(encoding="utf-8"))
    del manifest["cache"], manifest["versions"]
    (no_cache / "playback.json").write_text(json.dumps(manifest), encoding="utf-8")
    broken = package(tmp / "broken")
    text = (broken / "playback.json").read_text(encoding="utf-8")
    (broken / "playback.json").write_text(text[: len(text) // 2], encoding="utf-8")  # cut off in the middle
    names = ["good", "cut", "no_cache", "broken"]
    results = run_blender(tmp, [{"kind": "load", "folder": str(tmp / n)} for n in names])
    return dict(zip(names, results, strict=True))


def test_the_cut_helper_really_cuts_the_cache(tmp_path):
    cut = package(tmp_path / "cut")
    data = (cut / "playback.pc2").read_bytes()
    (cut / "playback.pc2").write_bytes(data[: len(data) - 24])
    with pytest.raises(ValueError):
        playback.read_pc2(cut / "playback.pc2")


def test_a_whole_package_loads(loads):  # guard
    r = loads["good"]
    assert r["finished"] and not r["error"] and r["results_added"] == 1, r


def test_a_cut_off_point_cache_is_refused(loads):
    r = loads["cut"]
    assert not r["finished"], f"a point cache 24 bytes short was loaded: {r}"
    assert r["error"] and r["objects_added"] == 0 and r["results_added"] == 0, r


@pytest.mark.parametrize("name", ["no_cache", "broken"])
def test_a_damaged_playback_json_gives_a_readable_error(loads, name):
    r = loads[name]
    assert not r["finished"] and r["objects_added"] == 0 and r["results_added"] == 0, r
    message = r["error"]
    assert "playback.json" in message, f"the error does not say which file is wrong: {message!r}"
    if name == "no_cache":
        assert "cache" in message and message.strip().strip("'\"") != "cache", message
        assert not re.fullmatch(r"\W*(Error:)?\s*'cache'\s*", message), message


# --- round 2, B2: values of the wrong type, non-positive PC2 counts, and the three-step path ---------------------


def pc2_header(points: int, samples: int) -> bytes:
    return struct.pack("<12siiffi", b"POINTCACHE2\0", 1, points, 0.0, 1.0, samples)


def damaged(folder: Path, change) -> Path:
    """A whole package whose playback.json is then changed by `change(manifest)`."""
    package(folder)
    manifest = json.loads((folder / "playback.json").read_text(encoding="utf-8"))
    change(manifest)
    (folder / "playback.json").write_text(json.dumps(manifest), encoding="utf-8")
    return folder


WRONG_TYPES = {
    "vertices_null": lambda m: m.update(vertices=None),
    "frame_count_text": lambda m: m.update(frame_count="abc"),
    "source_empty": lambda m: m.update(source={}),
    "cache_null": lambda m: (m.pop("versions"), m.update(cache=None)),
}


def zero_points(folder: Path) -> Path:
    """Self-consistent but empty: no vertex, a header of 0 points and 4 frames, the file exactly that header long."""
    damaged(folder, lambda m: m.update(vertices=[], faces=[], face_materials=[]))
    for name in ("playback.pc2", "playback_final.pc2"):
        (folder / name).write_bytes(pc2_header(0, 4))
    return folder


def zero_frames(folder: Path) -> Path:
    damaged(folder, lambda m: m.update(frame_count=0))
    for name in ("playback.pc2", "playback_final.pc2"):
        (folder / name).write_bytes(pc2_header(4, 0))
    return folder


def negative(folder: Path) -> Path:
    """-1 points and -4 frames: header + (-4) * (-1) * 12 bytes, the length the header 'asks' for."""
    package(folder)
    for name in ("playback.pc2", "playback_final.pc2"):
        (folder / name).write_bytes(pc2_header(-1, -4) + b"\0" * 48)
    return folder


@pytest.fixture(scope="module")
def loads2(tmp_path_factory) -> dict:
    tmp = tmp_path_factory.mktemp("t42_load2")
    folders = {name: damaged(tmp / name, change) for name, change in WRONG_TYPES.items()}
    folders |= {"zero_points": zero_points(tmp / "zero_points"), "zero_frames": zero_frames(tmp / "zero_frames"),
                "negative": negative(tmp / "negative")}
    results = run_blender(tmp, [{"kind": "load", "folder": str(f)} for f in folders.values()])
    return dict(zip(folders, results, strict=True))


def test_the_pc2_header_helper_writes_what_read_pc2_reads(tmp_path):
    (tmp_path / "x.pc2").write_bytes(pc2_header(4, 2) + b"\0" * 96)
    assert playback.read_pc2(tmp_path / "x.pc2").shape == (2, 4, 3)


@pytest.mark.parametrize("name", list(WRONG_TYPES))
def test_a_value_of_the_wrong_type_in_playback_json_gives_the_damaged_error(loads2, name):
    r = loads2[name]
    assert not r["finished"] and r["objects_added"] == 0 and r["results_added"] == 0, r
    message = r["error"]
    assert "playback.json" in message and "damaged" in message, f"{name}: {message!r}"
    assert not re.search(r"Traceback|TypeError|KeyError|AttributeError", message), f"{name}: {message!r}"


@pytest.mark.parametrize("name", ["zero_points", "zero_frames", "negative"])
def test_a_pc2_header_with_no_or_negative_points_or_frames_is_refused(loads2, name):
    r = loads2[name]
    assert not r["finished"] and r["objects_added"] == 0 and r["results_added"] == 0, r
    assert re.search(r"playback(_final)?\.pc2|point cache", r["error"]), r["error"]
    assert not re.search(r"Traceback", r["error"]), r["error"]


@pytest.fixture(scope="module")
def asset_runs(tmp_path_factory) -> dict:
    """Folders that fit the lab asset by count (its scene.json, a motion of the export, 10,240 lip vertices) but hold
    only an old playback package (no provenance, no run report), handed to the panel's three-step path; then Load
    result on two of them, with the asset's objects present.

    T-44 ticket 011 turned the first one, "random_rest", from the positive case it was (a package of random rest
    points with the lips' vertex count went onto the lips) into a case that must be refused: a package is played only
    on its own preview mesh (spec 5.2 item 3), and the old check by vertex count let a wrong reference through.
    "own_rest" holds the lips' own rest rows and faces in their original order (read here from the imported OBJ, the
    independent reference): it is still a package, so it is refused on the lips as well, and its preview is the
    positive case. A cut-off final cache is refused in the preview."""
    tmp = tmp_path_factory.mktemp("t42_asset")
    scene = tmp / "scene"
    assert cli.main(["import-asset", str(REPO / "data" / "lab_export"), str(scene)]) == 0
    motion = REPO / "data" / "lab_export" / "trajectories" / "jaw_open_12deg.json"
    frames = json.loads(motion.read_text(encoding="utf-8"))["frames"]
    lips_rows, lips_faces = lips_reference(scene / "scene.json")
    assert len(lips_rows) == LIPS

    def run_folder_for_asset(name: str, rest, faces, cut: str | None = None) -> Path:
        folder = tmp / name
        shutil.copytree(scene, folder)
        shutil.copy(motion, folder / "trajectory.json")
        feb = folder / "model.feb"
        feb.write_text("<febio_spec/>\n", encoding="utf-8")
        moved = np.repeat(np.asarray(rest, dtype=float)[None], frames, axis=0)
        playback.write_surface_bundle(folder, [list(map(float, r)) for r in rest], faces, moved, 30.0, feb, "lips",
                                      "lips.obj", final_frames=moved + 0.5)
        if cut:
            data = (folder / cut).read_bytes()
            (folder / cut).write_bytes(data[: len(data) - 24])
        return folder

    random_rest = np.random.default_rng(3).normal(size=(LIPS, 3)) * 10
    folders = {"random_rest": run_folder_for_asset("random_rest", random_rest, [[0, 1, 2]]),
               "own_rest": run_folder_for_asset("own_rest", lips_rows, lips_faces),
               "own_rest_final_cut": run_folder_for_asset("own_rest_final_cut", lips_rows, lips_faces,
                                                          "playback_final.pc2")}
    specs = [{"kind": "asset_run", "scene_json": str(scene / "scene.json"), "run_dir": str(folders[name]),
              "cut_after_run": None, "switch": ["physics", "final"]} for name in ("random_rest", "own_rest")]
    specs += [{"kind": "preview", "folder": str(folders["own_rest"]), "version": "physics"},
              {"kind": "preview", "folder": str(folders["own_rest_final_cut"]), "version": "final"}]
    names = ["random_rest", "own_rest", "preview_own_rest", "preview_final_cut"]
    out = dict(zip(names, run_blender(tmp, specs), strict=True))
    return {**out, "folders": folders, "lips_rows": lips_rows, "lips_faces": lips_faces}


LIPS = 10240  # the lab lips' vertex count (data/lab_export)


def lips_reference(scene_json: Path):
    """The lips' rest rows and faces in their original order, read here from the imported scene's tissue OBJ."""
    v1 = json.loads(scene_json.read_text(encoding="utf-8"))
    [tissue] = v1["soft_tissues"]
    rows, faces = [], []
    for line in (scene_json.parent / tissue["mesh"]["path"]).read_text(encoding="utf-8").splitlines():
        words = line.split()
        if words[:1] == ["v"]:
            rows.append([float(x) for x in words[1:4]])
        elif words[:1] == ["f"]:
            faces.append([int(x.split("/")[0]) - 1 for x in words[1:]])
    return rows, faces


def asset_path_present(r: dict) -> None:
    if "setup_error" in r:
        pytest.fail(f"the T-42 three-step asset path this test drives is gone; a change request is needed:\n"
                    f"{r['setup_error']}")


def bundle_id(folder: Path) -> str:
    """Spec 5.2 item 3: legacy-bundle. + sha256(C(sorted File list of playback.json and its declared caches))."""
    pb = json.loads((folder / "playback.json").read_text(encoding="utf-8"))
    names = sorted({"playback.json", pb["cache"], *(pb.get("versions") or {}).values()})
    files = []
    for name in names:
        data = (folder / name).read_bytes()
        fmt = "pc2/1" if name.endswith(".pc2") else json.loads(data.decode("utf-8"))["format"]
        files.append({"path": name, "format": fmt, "bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()})
    raw = json.dumps(files, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    return "legacy-bundle." + hashlib.sha256(raw).hexdigest()


@pytest.mark.parametrize("name", ["random_rest", "own_rest"])
def test_a_package_that_fits_the_lips_by_count_is_refused_on_the_asset(asset_runs, name):
    """T-44 ticket 011 check 2 (was the T-42 positive case for "random_rest"): a finished run delivered as a folder
    that holds only an old package does not go onto the lips, whatever its rest rows: an error is shown, the asset
    has no result and no asset object plays a cache; the layer buttons are refused."""
    r = asset_runs[name]
    asset_path_present(r)
    assert r["run_error"] and not r["asset_run"], f"the package went onto the asset: {r}"
    assert not [role for role, files in r["caches"].items() if files], f"asset objects play a cache: {r['caches']}"
    assert not [s for s in r["switches"] if s["finished"]], r["switches"]


@pytest.mark.parametrize("name", ["random_rest", "own_rest"])
def test_delivering_a_run_reads_no_scene_json(asset_runs, name):
    """T-44 ticket 011 check 3 (Run): the timer callback that takes in a finished run opens no scene.json."""
    r = asset_runs[name]
    asset_path_present(r)
    offenders = [p for p in r["reads"] if Path(p).name.lower() == "scene.json"]
    assert not offenders, f"the add-on read {offenders}"


def test_the_package_with_the_lips_own_rest_previews_on_its_own_mesh(asset_runs):
    """T-44 ticket 011 check 2, the positive case with an independent reference: Load result of the package that holds
    the lips' rest rows in their original order builds a new mesh with exactly those float32 rows and faces, marked
    with the package's bundle id, and plays the package's own physics cache; the lips stay without a cache."""
    r = asset_runs["preview_own_rest"]
    assert r["finished"] and not r["error"], r
    folder = asset_runs["folders"]["own_rest"]
    rows, faces = asset_runs["lips_rows"], asset_runs["lips_faces"]
    flat = [c for row in rows for c in row]
    want_co = hashlib.sha256(struct.pack(f"<{len(flat)}f", *flat)).hexdigest()
    want_faces = hashlib.sha256(json.dumps(faces, separators=(",", ":")).encode("utf-8")).hexdigest()
    [new] = [p for p in r["playing"] if p["new"]]
    assert new["marks"].get("asrp_bundle_id") == bundle_id(folder), new["marks"]
    assert (new["co_f32_sha256"], new["polygons_sha256"]) == (want_co, want_faces)
    assert Path(new["cache"]).read_bytes() == (folder / "playback.pc2").read_bytes()
    assert not [p for p in r["playing"] if not p["new"] and p["changed"]], f"an existing object got a cache: {r['playing']}"


def test_a_cut_off_final_cache_is_refused_in_the_preview(asset_runs):
    r = asset_runs["preview_final_cut"]
    assert not r["finished"] and r["error"], r
    assert not [p for p in r["playing"] if p["new"]], r["playing"]


# --- item 5: the run time -----------------------------------------------------------------------------------------

TIMES = {"run_a": {"generate_s": 2.1, "febio_s": 9.2, "post_s": 1.1},  # 12.4 s in all
         "run_b": {"generate_s": 10.3, "febio_s": 30.2, "post_s": 7.1}}  # 47.6 s in all


def run_folder(archive: dict, dest: Path, timing: dict) -> Path:
    """A complete old run folder (T-44 rulings 41: a package with a run_report.json and no provenance is not a legal
    folder): a copy of a real archived run (tests/c02_guard_support.py) whose run report's "timing" block is set to
    `timing`, provenance resealed so the report's recorded digest matches its new bytes."""
    import c02_guard_support as g

    folder = g.copy_run(archive, dest)
    report = json.loads((folder / "run_report.json").read_text(encoding="utf-8"))
    frames = int(report.get("frames") or 2)
    report["timing"] = {**timing, "febio_s_per_frame": round(timing["febio_s"] / frames, 3)}
    (folder / "run_report.json").write_text(json.dumps(report), encoding="utf-8", newline="\n")
    prov = json.loads((folder / "provenance.json").read_text(encoding="utf-8"))
    assert "run_report.json" in prov["outputs"], "SET-UP: provenance does not seal the run report"
    g.reseal(folder)
    return folder


def shows_seconds(text: str, seconds: float) -> bool:
    """`seconds` written as whole seconds or tenths, then s / sec / seconds: "12 s", "12.4 s", "12.4s"."""
    numbers = {f"{round(seconds)}", f"{seconds:.1f}"}
    return any(re.search(rf"(?<![\d.]){re.escape(n)}(\.0)?\s?(s|sec|seconds)\b", text) for n in numbers)


def test_the_seconds_matcher():
    assert shows_seconds("Last run took 12.4 s.", 12.4) and shows_seconds("took 12 s", 12.4)
    assert shows_seconds("47.6s", 47.6) and shows_seconds("48 seconds", 47.6)
    assert not shows_seconds("About 1 s per run", 12.4) and not shows_seconds("112.4 s", 12.4)
    assert not shows_seconds("9.2 s FEBio", 12.4) and not shows_seconds("12.4 mm", 12.4)


@pytest.fixture(scope="module")
def drawn(tmp_path_factory) -> dict:
    """Nothing loaded; then each complete run folder loaded with Load run folder onto its scene, opened from the store
    (T-44: a run's result goes onto the bound instance of its object in the open scene, rulings 43)."""
    import c02_guard_support as g

    tmp = tmp_path_factory.mktemp("t42_texts")
    archive = g.make_archive(tmp / "archive")
    opener = {"store": str(archive["store"]), "revision": archive["R"], "store_id": archive["store_id"]}
    jobs = [{"kind": "texts", "folder": None}]
    for name, timing in TIMES.items():
        jobs.append({"kind": "texts", "open": opener, "folder": str(run_folder(archive, tmp / name, timing))})
    before, a, b = run_blender(tmp, jobs)
    return {"before": before, "run_a": a, "run_b": b}


def joined(result: dict) -> str:
    return re.sub(r"\s+", " ", " ".join(result["texts"]))


def test_the_panels_draw_without_errors(drawn):  # guard: what the other checks read is really drawn
    for key, r in drawn.items():
        assert not r["errors"], (key, r["errors"])
        assert r.get("opened", True), (key, r.get("open_error"))
        assert r.get("loaded", True), (key, r.get("load_error"))
        assert len(r["texts"]) > 10, (key, r["texts"])


@pytest.mark.parametrize("run", list(TIMES))
def test_the_panel_shows_the_measured_time_of_the_run(drawn, run):
    total = sum(TIMES[run].values())
    text = joined(drawn[run])
    assert shows_seconds(text, total), f"the panel does not show the {total:.1f} s this run took: {text}"
    other = sum(TIMES[next(r for r in TIMES if r != run)].values())
    assert not shows_seconds(text, other), f"the panel shows the other run's {other:.1f} s: {text}"


@pytest.mark.parametrize("state", ["before", "run_a", "run_b"])
def test_the_panel_draws_no_fixed_time(drawn, state):
    text = joined(drawn[state])
    assert not [p for p in PHRASES if p in text], text


@pytest.mark.parametrize("where", ["blender_addon", *PAGES])
def test_the_fixed_time_phrases_are_gone_from_the_panel_and_the_docs(where):
    path = REPO / where
    files = sorted(path.rglob("*.py")) if path.is_dir() else [path]
    assert files and all(f.is_file() for f in files), where
    found = [f"{f.relative_to(REPO).as_posix()}: {p!r}" for f in files for p in PHRASES
             if p in f.read_text(encoding="utf-8")]
    assert not found, found
