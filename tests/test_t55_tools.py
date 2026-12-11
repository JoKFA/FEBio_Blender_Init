"""T-55 fix round 2, the tools (FIX2B S11 and S12): `tools/render_comparison.py` `gather`, `triangles` and `read_pc2`
without Blender, and the kept `tools/baseline.py` (`compare --baseline .`, `check` on a tampered seal). Inputs are made
here byte by byte; expected values are the points written and the page's contract."""

import importlib.util
import json
import struct
import subprocess
import sys
from pathlib import Path

import c02_support as c
import numpy as np
import pytest
import test_t55_support as sup
from test_t55_review_fixes import base, made_up_state, seal_pair, w  # noqa: F401 (fixtures)

REPO = c.REPO
SPEC = importlib.util.spec_from_file_location("render_comparison", REPO / "tools" / "render_comparison.py")
rc = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(rc)

FRAMES, VERTS = [0, 1], 4
FACES = [[0, 1, 2], [0, 2, 3]]


def pc2(path: Path, value: float, *, start=0.0, rate=1.0, nan=False) -> None:
    body = np.full((len(FRAMES), VERTS, 3), value, dtype="<f4")
    if nan:
        body[0, 0, 0] = np.nan
    path.write_bytes(struct.pack("<12siiffi", b"POINTCACHE2\0", 1, VERTS, start, rate, len(FRAMES)) + body.tobytes())


def compare_folders(tmp: Path, *, versions=None, layers=("physics", "final"), ours_layer="final", ours=None, faces=FACES):
    """compare_dir and playback_dir as the compare and export-playback write them; Ziva physics = 2.0, Ziva final = 3.0,
    ours = 1.0."""
    cmp_dir, play = tmp / "cmp", tmp / "play"
    (cmp_dir / "ziva_playback").mkdir(parents=True)
    play.mkdir()
    want = {"results_sha256": "r" * 64, "absolute_frames": FRAMES, "object_id": "o", "surface_id": "s", "vertices": VERTS}
    (cmp_dir / "compare_report.json").write_text(json.dumps({"ours": want}), encoding="utf-8")
    index = {}
    for k, layer in enumerate(layers):
        np.full(len(FRAMES) * VERTS, 0.5 + k, dtype="<f4").tofile(cmp_dir / f"heat_{layer}.f32")
        index[layer] = {"file": f"heat_{layer}.f32"}
    (cmp_dir / "heatmap.json").write_text(json.dumps({"layers": index}), encoding="utf-8")
    versions = versions if versions is not None else {"physics": "playback.pc2", "final": "playback_final.pc2"}
    pc2(cmp_dir / "ziva_playback" / "playback.pc2", 2.0)
    pc2(cmp_dir / "ziva_playback" / "playback_final.pc2", 3.0)
    (cmp_dir / "ziva_playback" / "playback.json").write_text(
        json.dumps({"versions": versions, "vertices": [[0, 0, 0]] * VERTS}), encoding="utf-8")
    pc2(play / "playback_final.pc2", 1.0)
    receipt = {**want, "layer": ours_layer, "faces": faces, "cache": {"path": "playback_final.pc2"}, **(ours or {})}
    (play / "playback.json").write_text(json.dumps(receipt), encoding="utf-8")
    return cmp_dir, play


def test_layer_final_reads_the_final_pc2_and_layer_physics_the_physics_one(tmp_path):
    cmp_dir, play = compare_folders(tmp_path, ours_layer="final")
    got = rc.gather(cmp_dir, play, "final", None)
    assert np.all(got["ziva"] == 3.0) and np.all(got["ours"] == 1.0) and np.all(got["heat"] == 1.5)
    cmp_dir, play = compare_folders(tmp_path / "p", ours_layer="physics")
    got = rc.gather(cmp_dir, play, "physics", None)
    assert np.all(got["ziva"] == 2.0) and np.all(got["heat"] == 0.5)


def test_a_final_only_compare_works_with_final_and_is_refused_with_physics(tmp_path):
    cmp_dir, play = compare_folders(tmp_path, versions={"final": "playback_final.pc2"}, layers=("final",))
    assert np.all(rc.gather(cmp_dir, play, "final", None)["ziva"] == 3.0)
    cmp_dir, play = compare_folders(tmp_path / "p", versions={"final": "playback_final.pc2"}, layers=("final",),
                                    ours_layer="physics")
    with pytest.raises(SystemExit):
        rc.gather(cmp_dir, play, "physics", None)


@pytest.mark.parametrize("flaw", [{"layer": "physics"}, {"surface_id": "other"}, {"object_id": "other"}])
def test_a_playback_export_of_another_layer_surface_or_object_is_refused(tmp_path, flaw):
    cmp_dir, play = compare_folders(tmp_path, ours=flaw)
    with pytest.raises(SystemExit):
        rc.gather(cmp_dir, play, "final", None)


def test_a_surface_of_triangles_and_a_quad_gives_one_plus_two_triangles(tmp_path):
    cmp_dir, play = compare_folders(tmp_path, faces=[[0, 1, 2], [0, 2, 3, 1]])  # a triangle and a quad: 1 + 2
    tri = rc.gather(cmp_dir, play, "final", None)["faces"]
    assert tri.shape == (3, 3) and [tuple(t) for t in tri] == [(0, 1, 2), (0, 2, 3), (0, 3, 1)]
    with pytest.raises(SystemExit):
        rc.triangles([[0, 1, 9]], VERTS)  # a row that does not exist


@pytest.mark.parametrize("how", [{"start": 1.0}, {"rate": 2.0}, {"nan": True}])
def test_a_pc2_with_another_start_rate_or_a_nan_is_refused(tmp_path, how):
    pc2(tmp_path / "x.pc2", 1.0, **how)
    with pytest.raises(SystemExit):
        rc.read_pc2(tmp_path / "x.pc2")
    pc2(tmp_path / "ok.pc2", 1.0)
    assert rc.read_pc2(tmp_path / "ok.pc2").shape == (len(FRAMES), VERTS, 3)  # the control


# --- baseline.py ------------------------------------------------------------------------------------------------------


def baseline(*args, cwd=REPO):
    return subprocess.run([sys.executable, "-B", str(REPO / "tools" / "baseline.py"), *map(str, args)], cwd=cwd,
                          capture_output=True, text=True, encoding="utf-8", timeout=600)


def test_compare_with_baseline_dot_reports_the_folders_real_name(w, made_up_state, tmp_path):  # noqa: F811
    sealed, pair = seal_pair(w, made_up_state, tmp_path / "dot")
    report = tmp_path / "dot.json"
    proc = baseline("compare", ".", sup.results_path(made_up_state, "root"), "--pair", pair, "--report", report,
                    cwd=sealed)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    identity = json.loads(report.read_bytes())["identity"]
    assert identity["passed"] is True and sealed.name == "case55"
    assert identity["items"]["tag"]["found"] == "case55", identity


@pytest.mark.parametrize("target", ["inputs/scene.json", "physics/display.npy"])
def test_check_fails_and_names_a_sealed_file_with_one_changed_byte(w, made_up_state, tmp_path, target):  # noqa: F811
    sealed, _ = seal_pair(w, made_up_state, tmp_path / "t")
    honest = baseline("check", sealed)
    assert honest.returncode == 0 and "check PASS" in honest.stdout, honest.stdout + honest.stderr
    path = sealed / target
    data = bytearray(path.read_bytes())
    data[-2] ^= 0x01  # one byte
    path.write_bytes(bytes(data))
    proc = baseline("check", sealed)
    assert proc.returncode != 0 and "check PASS" not in proc.stdout, proc.stdout
    assert Path(target).name in proc.stdout + proc.stderr, proc.stdout + proc.stderr
