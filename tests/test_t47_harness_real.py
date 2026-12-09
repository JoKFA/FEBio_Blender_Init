"""Heavy tier: the whole-input builder (t47_session.whole_input) against REAL FEBio on the synthetic scene, today.

Runs without the session code: `asrp run --candidate-build` (slice 1 and before) writes a real-shaped model.feb for the
t47 scene (offset node ids, three rigid bodies, a turn about an off-origin pivot, K = 0.5, two substeps). From it the
test makes, by hand, what a session would seal: a root that stops at frame 5 and writes its archive at the end
(`-dump=2`), and a restart from that archive in a fresh folder up to frame 9. Then the whole-input builder joins the
two into one input with two Steps. If the builder is right, real FEBio gives the same positions (1e-5 mm) and the same
accepted step times both ways (spike.md, R-15). If it is wrong, it fails: the known-bad version (the root's
Control left at the top level, docs/05 pit 24) is run too and must NOT agree.
"""

import re
import shutil
import xml.etree.ElementTree as ET

import c02_support as c
import cube_scene as cs
import numpy as np
import pytest
import t47_session as ts

SPLIT = 5  # the root ends at frame 5
FRAMES = 10


def cut_curves(text: str, t_end: float) -> str:
    root = ET.fromstring(text.encode("iso-8859-1"))
    for lc in root.iter("load_controller"):
        pts = lc.find("points")
        for p in list(pts):
            if float(p.text.split(",")[0]) > t_end + 1e-12:
                pts.remove(p)
    return '<?xml version="1.0" encoding="ISO-8859-1"?>\n' + ET.tostring(root, encoding="unicode")


def set_steps(text: str, steps: int) -> str:
    return re.sub(r"<time_steps>\d+</time_steps>", f"<time_steps>{steps}</time_steps>", text, count=1)


def restart_from(full_text: str, t_from: float, steps: int, archive: str) -> str:
    """The restart a session would write for frames SPLIT..9: every curve from the seam on (the gravity curve too),
    and the root's own Control with the child's step count."""
    root = ET.fromstring(full_text.encode("iso-8859-1"))
    load = ET.Element("LoadData")
    for lc in root.iter("load_controller"):
        new = ET.SubElement(load, "load_controller", dict(lc.attrib))
        ET.SubElement(new, "interpolate").text = lc.findtext("interpolate")
        pts = ET.SubElement(new, "points")
        for p in lc.iter("pt"):
            if float(p.text.split(",")[0]) >= t_from - 1e-12:
                ET.SubElement(pts, "pt").text = p.text
    ctl = root.find("Control")
    ctl.find("time_steps").text = str(steps)
    doc = ET.Element("febio_restart", {"version": "4.0"})
    ET.SubElement(doc, "Archive").text = archive
    doc.append(load)
    step = ET.SubElement(ET.SubElement(doc, "Step"), "step", {"id": "2"})
    step.append(ctl)
    return '<?xml version="1.0" encoding="ISO-8859-1"?>\n' + ET.tostring(doc, encoding="unicode")


@pytest.fixture(scope="module")
def chain(tmp_path_factory):
    if ts.febio_exe() is None:
        pytest.skip("NOT VERIFIED: no real FEBio here")
    tmp = tmp_path_factory.mktemp("t47h")
    v1 = ts.make_v1(tmp / "v1")
    store = tmp / "store"
    rev = ts.migrate(v1["folder"], store)
    c.ok(c.cli("build", rev, "--store", store, "--profile", ts.write_profile(tmp), "--out", tmp / "build"))
    plate = [ts.translation(0.4 * min(1, f / 4), -0.3 * min(1, f / 4), 0.2 * min(1, f / 4)) for f in range(FRAMES)]
    head = [ts.turn_z(0.08 * min(1, f / 6), ts.HEAD_PIVOT) for f in range(FRAMES)]
    path = cs.motion(tmp, plate, fps=ts.FPS, name="motion.json")
    import json

    d = json.loads(path.read_text(encoding="utf-8"))
    d["drivers"]["head"] = head
    path.write_text(json.dumps(d), encoding="utf-8")
    p = c.cli("run", tmp / "build", path, "--candidate-build", "--store", store, "--runs-dir", tmp / "runs", "--name",
              "m", "--threads", "1", timeout=900)
    assert p.returncode == 0, p.stdout + p.stderr
    (run_dir,) = (tmp / "runs").iterdir()
    full = (run_dir / "model.feb").read_text(encoding="iso-8859-1")
    t_split = SPLIT / ts.FPS
    out = ts.output_all(ts.Input(full).node_ids())

    a = tmp / "root"
    a.mkdir()
    root_text = cut_curves(set_steps(full, SPLIT * ts.SUBSTEPS), t_split)
    (a / "model.feb").write_text(root_text, encoding="iso-8859-1")
    ra = ts.run_febio(a, ["-i", "model.feb", "-o", "model.log", "-p", "model.xplt", "-dump=2", "s.dmp"])
    assert ra.returncode == 0, ra.stdout[-500:]

    b = tmp / "child"
    b.mkdir()
    shutil.copyfile(a / "s.dmp", b / "parent.dmp")
    shutil.copyfile(a / "model.xplt", b / "model.xplt")
    child_text = restart_from(full, t_split, (FRAMES - 1 - SPLIT) * ts.SUBSTEPS, "parent.dmp")
    (b / "model.rst").write_text(child_text, encoding="iso-8859-1")
    rb = ts.run_febio(b, ["-r", "model.rst", "-o", "model.log"])
    assert rb.returncode == 0, rb.stdout[-500:]

    w = tmp / "whole"
    w.mkdir()
    (w / "model.feb").write_text(ts.whole_input(root_text, [child_text], out), encoding="iso-8859-1")
    rw = ts.run_febio(w, ["-i", "model.feb", "-o", "model.log", "-p", "model.xplt"])
    assert rw.returncode == 0, rw.stdout[-500:]

    bad = tmp / "bad"  # the known-bad builder: the child's curves are not joined, only its Control is added
    bad.mkdir()
    no_curves = re.sub(r"<LoadData>.*</LoadData>", "<LoadData />", child_text, flags=re.S)
    bad_text = ts.whole_input(root_text, [no_curves], out)
    (bad / "model.feb").write_text(bad_text, encoding="iso-8859-1")
    rbad = ts.run_febio(bad, ["-i", "model.feb", "-o", "model.log", "-p", "model.xplt"])
    return {"a": a, "b": b, "w": w, "bad": bad, "bad_rc": rbad.returncode}


def _by_time(path):
    return {round(t * ts.FPS): {r[0]: np.array(r[1:]) for r in rows} for t, rows in ts.records(path)}


def test_root_then_restart_equals_one_go_on_real_febio(chain):
    seg = {**_by_time(chain["a"] / "positions.txt"), **_by_time(chain["b"] / "positions.txt")}
    whole = _by_time(chain["w"] / "positions.txt")
    assert sorted(seg) == sorted(whole) == list(range(1, FRAMES))
    worst = max(np.abs(seg[f][n] - whole[f][n]).max() for f in seg for n in seg[f]) / ts.K
    moved = max(np.abs(whole[FRAMES - 1][n] - whole[1][n]).max() for n in whole[1]) / ts.K
    assert moved > 0.05  # the chain really moves: the comparison is not between two still meshes
    assert worst < ts.LIMIT_POSITION_MM, worst


def test_accepted_step_times_agree(chain):
    seg = ts.converged_times(chain["a"] / "model.log") + ts.converged_times(chain["b"] / "model.log")
    whole = ts.converged_times(chain["w"] / "model.log")
    assert len(seg) == len(whole) == (FRAMES - 1) * ts.SUBSTEPS
    assert seg == whole  # the log writes 6 significant digits; equal text means equal to that precision


def test_the_known_bad_builder_does_not_agree(chain):
    assert chain["bad_rc"] == 0  # FEBio runs it to the end: only the comparison can catch it
    whole = _by_time(chain["w"] / "positions.txt")
    bad = _by_time(chain["bad"] / "positions.txt")
    differs = sorted(bad) != sorted(whole) or max(
        np.abs(bad[f][n] - whole[f][n]).max() for f in whole for n in whole[f]) / ts.K > ts.LIMIT_POSITION_MM
    assert differs
