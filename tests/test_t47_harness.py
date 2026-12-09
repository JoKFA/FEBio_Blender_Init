"""The stand-in solver (tests/t47_standin.py) against hand arithmetic on a hand-written FEBio input: a root records must
points only, a restart continues from the archive in a fresh folder. The real-FEBio judges check it against the real solver."""

import math
import subprocess
import sys

import numpy as np
import pytest
import t47_session as ts
import t47_standin as sti

DT, FRAME = 0.05, 0.1
CENTRE_A = (1.0, 2.0, 3.0)
TISSUE = {501: (0.0, 0.0, 0.0), 502: (1.0, 0.0, 0.0), 503: (0.0, 1.0, 0.0), 504: (0.0, 0.0, 1.0)}
STUB_A = {601: (1.0, 2.0, 3.0), 602: (1.5, 2.0, 3.0), 603: (1.0, 2.5, 3.0), 604: (1.0, 2.0, 3.5)}
STUB_B = {701: (5.0, 5.0, 5.0), 702: (5.5, 5.0, 5.0), 703: (5.0, 5.5, 5.0), 704: (5.0, 5.0, 5.5)}
ANCHOR = {801: (2.0, 2.0, 2.0)}
X_END, RW_END = 0.6, 0.3  # body a: x and Rw go linearly from 0 at t = 0 to these at t = 0.3
OUT_IDS = [501, 502, 503, 504, 801]
OK = "-o", "model.log"


def _lc(cid, rows, interp="LINEAR", name=None):
    pts = "".join(f"<pt>{t!r},{v!r}</pt>" for t, v in rows)
    return (f'<load_controller id="{cid}" name="{name or f"lc{cid}"}" type="loadcurve">'
            f"<interpolate>{interp}</interpolate><points>{pts}</points></load_controller>")


def control(steps=6, step_size=DT):
    return (f"<Control><analysis>DYNAMIC</analysis><time_steps>{steps}</time_steps><step_size>{step_size!r}</step_size>"
            "<plot_level>PLOT_MUST_POINTS</plot_level><output_level>OUTPUT_MUST_POINTS</output_level>"
            '<time_stepper type="default"><max_retries>8</max_retries><opt_iter>10</opt_iter><dtmin>0.0002</dtmin>'
            f'<dtmax lc="2">{DT!r}</dtmax></time_stepper><solver type="solid"><qn_method type="BFGS"/>'
            "<rhoi>0.0</rhoi></solver></Control>")


def _nodes(table):
    return "".join(f'<node id="{i}">{x!r},{y!r},{z!r}</node>' for i, (x, y, z) in table.items())


def root_feb(end=0.3) -> str:
    """One tissue tet held hard at node 504 by body a, body a's and body b's stub tets, one spring anchor on body a.
    Body a translates in x and turns about z; body b has zero curves."""
    must = [(round(FRAME * k, 12), DT) for k in range(int(round(end / FRAME)) + 1)]
    curves = [_lc(1, [(0.0, 1.0), (end, 1.0)]), _lc(2, must, "STEP", "must_points"),
              _lc(3, [(0.0, 0.0), (end, X_END * end / 0.3)]), _lc(4, [(0.0, 0.0), (end, RW_END * end / 0.3)]),
              _lc(5, [(0.0, 0.0), (end, 0.0)])]
    rigid = "".join(
        f'<rigid_bc name="a_{d}" type="{kind}"><rb>rb_a</rb><dof>{d}</dof><value lc="{lc}">1.0</value></rigid_bc>'
        for d, kind, lc in (("x", "rigid_displacement", 3), ("y", "rigid_displacement", 5),
                            ("z", "rigid_displacement", 5), ("Ru", "rigid_rotation", 5), ("Rv", "rigid_rotation", 5),
                            ("Rw", "rigid_rotation", 4))) + "".join(
        f'<rigid_bc name="b_{d}" type="rigid_displacement"><rb>rb_b</rb><dof>{d}</dof><value lc="5">1.0</value></rigid_bc>'
        for d in "xyz")
    return ('<?xml version="1.0" encoding="ISO-8859-1"?>\n<febio_spec version="4.0"><Module type="solid"/>'
            + control(steps=int(round(end / DT)))
            + '<Material><material id="1" name="soft" type="neo-Hookean"><density>1e-9</density><E>0.01</E><v>0.45</v>'
            '</material><material id="2" name="rb_a" type="rigid body"><density>1e-9</density>'
            f"<center_of_mass>{CENTRE_A[0]!r},{CENTRE_A[1]!r},{CENTRE_A[2]!r}</center_of_mass></material>"
            '<material id="3" name="rb_b" type="rigid body"><density>1e-9</density>'
            "<center_of_mass>5.0,5.0,5.0</center_of_mass></material></Material>"
            f'<Mesh><Nodes name="all">{_nodes(TISSUE)}{_nodes(STUB_A)}{_nodes(STUB_B)}{_nodes(ANCHOR)}</Nodes>'
            '<Elements type="tet4" name="soft"><elem id="1">501,502,503,504</elem></Elements>'
            '<Elements type="tet4" name="rb_a"><elem id="2">601,602,603,604</elem></Elements>'
            '<Elements type="tet4" name="rb_b"><elem id="3">701,702,703,704</elem></Elements>'
            '<NodeSet name="hard_a">504</NodeSet><NodeSet name="anchors_a">801</NodeSet>'
            '<DiscreteSet name="springs"><delem>502,801</delem></DiscreteSet></Mesh>'
            '<MeshDomains><SolidDomain name="soft" mat="soft"/><SolidDomain name="rb_a" mat="rb_a"/>'
            '<SolidDomain name="rb_b" mat="rb_b"/></MeshDomains>'
            '<Boundary><bc name="hard_a" type="rigid" node_set="hard_a"><rb>rb_a</rb></bc>'
            '<bc name="anchors_a" type="rigid" node_set="anchors_a"><rb>rb_a</rb></bc></Boundary>'
            f"<Rigid>{rigid}</Rigid>"
            '<Loads><body_load name="gravity" type="const"><x lc="1">-0.0</x><y lc="1">-0.0</y><z lc="1">9810.0</z>'
            "</body_load></Loads>"
            f"<LoadData>{''.join(curves)}</LoadData>"
            '<Output><logfile><node_data data="x;y;z" name="positions" delim="," file="positions.txt">'
            + ",".join(map(str, OUT_IDS)) + "</node_data></logfile></Output></febio_spec>\n")


def restart_doc(start=0.3, end=0.5):
    """A restart: body a keeps moving at the same rates from `start` to `end`."""
    must = [(round(start + FRAME * k, 12), DT) for k in range(int(round((end - start) / FRAME)) + 1)]
    return ('<?xml version="1.0" encoding="ISO-8859-1"?>\n<febio_restart version="4.0"><Archive>parent.dmp</Archive>'
            f'<LoadData>{_lc(2, must, "STEP", "must_points")}'
            f"{_lc(3, [(start, X_END * start / 0.3), (end, X_END * end / 0.3)])}"
            f"{_lc(4, [(start, RW_END * start / 0.3), (end, RW_END * end / 0.3)])}</LoadData>"
            f'<Step><step id="2">{control(steps=int(round((end - start) / DT)))}</step></Step>'
            + "</febio_restart>\n")


def expected_positions(t: float) -> dict[int, np.ndarray]:
    """By hand: body a at time t moves by (2 t, 0, 0) and turns by Rw = t about z through its centre; every tissue
    node and the anchor follow body a."""
    a = RW_END * t / 0.3
    r = np.array([[math.cos(a), -math.sin(a), 0], [math.sin(a), math.cos(a), 0], [0, 0, 1]])
    c = np.array(CENTRE_A)
    d = np.array([X_END * t / 0.3, 0.0, 0.0])
    return {n: c + d + r @ (np.array(x) - c) for n, x in {**TISSUE, **ANCHOR}.items()}


def _run(folder, *args):
    return subprocess.run([sys.executable, str(sti.HERE), *args], cwd=folder, capture_output=True, text=True, timeout=120)


def test_root_records_must_points_only_and_a_restart_continues_from_the_archive_in_a_fresh_folder(tmp_path):
    root = tmp_path / "root"
    root.mkdir()
    (root / "model.feb").write_text(root_feb(), encoding="iso-8859-1")
    p = _run(root, "-i", "model.feb", *OK, "-p", "model.xplt", "-dump=2", "s.dmp", "-noconfig", "-silent")
    assert p.returncode == 0, p.stdout + p.stderr
    recs = ts.records(root / "positions.txt")
    assert [round(t, 9) for t, _ in recs] == [0.1, 0.2, 0.3]  # frame 0 is never written; substeps are not records
    log = (root / "model.log").read_text(encoding="utf-8")
    assert log.count("Restart point created. Archive name is s.dmp.") == 1
    assert log.rindex("Restart point created") > log.rindex("converged at time")
    d = tmp_path / "child"
    d.mkdir()
    for src, name in (("s.dmp", "parent.dmp"), ("model.xplt", "model.xplt")):
        (d / name).write_bytes((root / src).read_bytes())
    (d / "model.feb").write_text(restart_doc(), encoding="iso-8859-1")
    p = _run(d, "-r", "model.feb", *OK, "-noconfig", "-silent")
    assert p.returncode == 0, p.stdout + p.stderr
    after = ts.records(d / "positions.txt")
    assert [round(t, 9) for t, _ in after] == [0.4, 0.5]  # only (0.3, 0.5]
    for t, rows in recs + after:
        assert [r[0] for r in rows] == OUT_IDS  # the output plan comes from the root, through the archive
        for n, *xyz in rows:
            assert np.abs(np.array(xyz) - expected_positions(t)[n]).max() < 1e-10, (t, n)
    # a continuation writes twice, at its start and at its end, to the name the archive remembers
    assert (d / "model.log").read_text(encoding="utf-8").count("Restart point created. Archive name is s.dmp.") == 2
    assert sti.read_archive(d / "s.dmp")["time"] == pytest.approx(0.5)
