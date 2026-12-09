"""Proofs that the T-47 slice 2 judge harness itself tells right from wrong, on what runs today (no session code).

- the stand-in (tests/t47_standin.py) on a HAND-WRITTEN FEBio input: its records, its archive, its restart in a fresh
  folder, each refusal it copies from FEBio, and each misbehaviour it plays on request;
- the XML decoder (t47_session.Input) on the same hand-written input, whose values are known because they are typed here;
- the hand arithmetic (SE(3) blend, rigid curve values, effective tracks) against cases with a known closed form;
- the whole-input builder on hand-written root and restart documents.
"""

import json
import math
import subprocess
import sys

import numpy as np
import pytest
import t47_session as ts
import t47_standin as sti

DT = 0.05
FRAME = 0.1
CENTRE_A = (1.0, 2.0, 3.0)
TISSUE = {501: (0.0, 0.0, 0.0), 502: (1.0, 0.0, 0.0), 503: (0.0, 1.0, 0.0), 504: (0.0, 0.0, 1.0)}
STUB_A = {601: (1.0, 2.0, 3.0), 602: (1.5, 2.0, 3.0), 603: (1.0, 2.5, 3.0), 604: (1.0, 2.0, 3.5)}
STUB_B = {701: (5.0, 5.0, 5.0), 702: (5.5, 5.0, 5.0), 703: (5.0, 5.5, 5.0), 704: (5.0, 5.0, 5.5)}
ANCHOR = {801: (2.0, 2.0, 2.0)}
X_END, RW_END = 0.6, 0.3  # body a: x and Rw go linearly from 0 at t = 0 to these at t = 0.3
OUT_IDS = [501, 502, 503, 504, 801]


def _pts(rows):
    return "".join(f"<pt>{t!r},{v!r}</pt>" for t, v in rows)


def _lc(cid, rows, interp="LINEAR", name=None):
    return (f'<load_controller id="{cid}" name="{name or f"lc{cid}"}" type="loadcurve">'
            f"<interpolate>{interp}</interpolate><points>{_pts(rows)}</points></load_controller>")


def control(steps=6, step_size=DT, analysis="DYNAMIC", rhoi="0.0", must_lc=2, solver=True, stepper=True):
    parts = ["<Control>"]
    if analysis:
        parts.append(f"<analysis>{analysis}</analysis>")
    parts.append(f"<time_steps>{steps}</time_steps>")
    if step_size is not None:
        parts.append(f"<step_size>{step_size!r}</step_size>")
    parts.append("<plot_level>PLOT_MUST_POINTS</plot_level><output_level>OUTPUT_MUST_POINTS</output_level>")
    if stepper:
        lc = f' lc="{must_lc}"' if must_lc else ""
        parts.append(f'<time_stepper type="default"><max_retries>8</max_retries><opt_iter>10</opt_iter>'
                     f"<dtmin>0.0002</dtmin><dtmax{lc}>{DT!r}</dtmax></time_stepper>")
    if solver:
        parts.append('<solver type="solid"><qn_method type="BFGS"/>' + (f"<rhoi>{rhoi}</rhoi>" if rhoi else "")
                     + "</solver>")
    parts.append("</Control>")
    return "".join(parts)


def _nodes(table):
    return "".join(f'<node id="{i}">{x!r},{y!r},{z!r}</node>' for i, (x, y, z) in table.items())


def root_feb(end=0.3) -> str:
    """A hand-written root: one tissue tet held hard at node 504 by body a, body a's stub tet, body b's stub tet, one
    spring anchor on body a. Body a translates in x and turns about z; body b has zero curves."""
    must = [(round(FRAME * k, 12), DT) for k in range(0, int(round(end / FRAME)) + 1)]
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


def restart_doc(archive="parent.dmp", start=0.3, end=0.5, ctl=None, curves=True, must=True, output=False):
    """A hand-written restart: body a keeps moving at the same rates from `start` to `end`."""
    parts = [f'<?xml version="1.0" encoding="ISO-8859-1"?>\n<febio_restart version="4.0"><Archive>{archive}</Archive>',
             "<LoadData>"]
    if must:
        parts.append(_lc(2, [(round(start + FRAME * k, 12), DT) for k in range(int(round((end - start) / FRAME)) + 1)],
                         "STEP", "must_points"))
    if curves:
        parts.append(_lc(3, [(start, X_END * start / 0.3), (end, X_END * end / 0.3)]))
        parts.append(_lc(4, [(start, RW_END * start / 0.3), (end, RW_END * end / 0.3)]))
    parts.append("</LoadData>")
    parts.append(f'<Step><step id="2">{ctl or control(steps=int(round((end - start) / DT)))}</step></Step>')
    if output:
        parts.append('<Output><logfile><node_data data="x;y;z" name="p" file="p.txt"/></logfile></Output>')
    parts.append("</febio_restart>\n")
    return "".join(parts)


def expected_positions(t: float) -> dict[int, np.ndarray]:
    """By hand: body a at time t moves by d = (2 t, 0, 0) and turns by Rw = t about z through its centre; every
    tissue node (hard or not) and the anchor follow body a; body b stays."""
    a = RW_END * t / 0.3
    r = np.array([[math.cos(a), -math.sin(a), 0], [math.sin(a), math.cos(a), 0], [0, 0, 1]])
    c = np.array(CENTRE_A)
    d = np.array([X_END * t / 0.3, 0.0, 0.0])
    return {n: c + d + r @ (np.array(x) - c) for n, x in {**TISSUE, **ANCHOR}.items()}


def run(folder, *args, spec=None):
    env = {}
    if spec is not None:
        p = folder / "spec.json"
        p.write_text(json.dumps(spec), encoding="utf-8")
        env[sti.SPEC_ENV] = str(p)
    import os

    return subprocess.run([sys.executable, str(sti.HERE), *args], cwd=folder, env={**os.environ, **env},
                          capture_output=True, text=True, timeout=120)


@pytest.fixture
def root_run(tmp_path):
    d = tmp_path / "root"
    d.mkdir()
    (d / "model.feb").write_text(root_feb(), encoding="iso-8859-1")
    p = run(d, "-i", "model.feb", "-o", "model.log", "-p", "model.xplt", "-dump=2", "s.dmp", "-noconfig", "-silent")
    assert p.returncode == 0, p.stdout + p.stderr
    return d


def child_folder(tmp_path, root_dir, name="child", doc=None, plot=True):
    d = tmp_path / name
    d.mkdir()
    (d / "parent.dmp").write_bytes((root_dir / "s.dmp").read_bytes())
    if plot:
        (d / "model.xplt").write_bytes((root_dir / "model.xplt").read_bytes())
    (d / "model.feb").write_text(doc or restart_doc(), encoding="iso-8859-1")
    return d


def test_root_records_must_points_only_and_writes_the_archive_once(root_run):
    recs = ts.records(root_run / "positions.txt")
    assert [round(t, 9) for t, _ in recs] == [0.1, 0.2, 0.3]  # frame 0 is never written; substeps are not records
    for t, rows in recs:
        assert [r[0] for r in rows] == OUT_IDS
        want = expected_positions(t)
        for n, *xyz in rows:
            assert np.abs(np.array(xyz) - want[n]).max() < 1e-10, (t, n)
    log = (root_run / "model.log").read_text(encoding="utf-8")
    assert log.count("Restart point created. Archive name is s.dmp.") == 1
    assert log.rindex("Restart point created") > log.rindex("converged at time")
    assert ts.converged_times(root_run / "model.log") == pytest.approx([0.05, 0.1, 0.15, 0.2, 0.25, 0.3], abs=1e-6)
    raw = (root_run / "positions.txt").read_bytes()
    assert b"\r\n" in raw and b"*Time  = 0.1\r\n" in raw


def test_restart_continues_from_the_archive_in_a_fresh_folder(tmp_path, root_run):
    d = child_folder(tmp_path, root_run)
    p = run(d, "-r", "model.feb", "-o", "model.log", "-noconfig", "-silent")
    assert p.returncode == 0, p.stdout + p.stderr
    recs = ts.records(d / "positions.txt")
    assert [round(t, 9) for t, _ in recs] == [0.4, 0.5]  # only (0.3, 0.5]
    for t, rows in recs:
        want = expected_positions(t)
        assert [r[0] for r in rows] == OUT_IDS  # the output plan comes from the root, through the archive
        for n, *xyz in rows:
            assert np.abs(np.array(xyz) - want[n]).max() < 1e-10
    log = (d / "model.log").read_text(encoding="utf-8")
    # a continuation writes twice, at its start and at its end, to the name the archive remembers
    assert log.count("Restart point created. Archive name is s.dmp.") == 2
    assert (d / "s.dmp").is_file()
    assert sti.read_archive(d / "s.dmp")["time"] == pytest.approx(0.5)


@pytest.mark.parametrize("case, message", [
    ("no_plot", "Failed reopening plot database"),
    ("output", "Output section is not allowed"),
    ("no_solver", "no solver"),
    ("no_archive", "failed restoring archive"),
    ("bad_archive", "failed restoring archive"),
])
def test_restart_refusals_copied_from_febio(tmp_path, root_run, case, message):
    doc = restart_doc(output=case == "output",
                      ctl=control(steps=4, solver=False) if case == "no_solver" else None)
    d = child_folder(tmp_path, root_run, doc=doc, plot=case != "no_plot")
    if case == "no_archive":
        (d / "parent.dmp").unlink()
    if case == "bad_archive":
        raw = (d / "parent.dmp").read_bytes()
        (d / "parent.dmp").write_bytes(raw.replace(b"0.3", b"0.2", 1))
    p = run(d, "-r", "model.feb", "-o", "model.log")
    assert p.returncode == 1
    assert message in (d / "model.log").read_text(encoding="utf-8")
    assert not (d / "positions.txt").exists()


def test_febio_defaults_for_a_missing_control_item(tmp_path, root_run):
    # no dtmax lc (or no must-point curve redefined): no record at all
    for name, doc in (("nolc", restart_doc(ctl=control(steps=4, must_lc=None))),
                      ("nomust", restart_doc(must=False)),
                      ("nostepper", restart_doc(ctl=control(steps=4, stepper=False)))):
        d = child_folder(tmp_path, root_run, name, doc)
        assert run(d, "-r", "model.feb", "-o", "model.log").returncode == 0
        assert ts.records(d / "positions.txt") == []
    # moving curves not redefined: body a is held at its last archived value
    d = child_folder(tmp_path, root_run, "held", restart_doc(curves=False))
    assert run(d, "-r", "model.feb", "-o", "model.log").returncode == 0
    for _t, rows in ts.records(d / "positions.txt"):
        want = expected_positions(0.3)
        assert all(np.abs(np.array(r[1:]) - want[r[0]]).max() < 1e-10 for r in rows)
    # no analysis, or no rhoi: the free tissue is off by DRIFT; the hard node is not
    for name, ctl in (("static", control(steps=4, analysis=None)), ("norhoi", control(steps=4, rhoi=None))):
        d = child_folder(tmp_path, root_run, name, restart_doc(ctl=ctl))
        assert run(d, "-r", "model.feb", "-o", "model.log").returncode == 0
        t, rows = ts.records(d / "positions.txt")[-1]
        got = {r[0]: np.array(r[1:]) for r in rows}
        want = expected_positions(t)
        assert abs(np.linalg.norm(got[501] - want[501]) - sti.DRIFT) < 1e-9
        assert np.abs(got[504] - want[504]).max() < 1e-10
    # no step_size: FEBio steps by 0.1, so the steps no longer end at the planned time
    d = child_folder(tmp_path, root_run, "nostep", restart_doc(ctl=control(steps=4, step_size=None)))
    assert run(d, "-r", "model.feb", "-o", "model.log").returncode == 0
    assert ts.converged_times(d / "model.log")[-1] == pytest.approx(0.3 + 4 * 0.1, abs=1e-6)


@pytest.mark.parametrize("defect", sti.DEFECTS)
def test_each_misbehaviour_is_visible_in_the_raw_files(tmp_path, defect):
    d = tmp_path / "r"
    d.mkdir()
    (d / "model.feb").write_text(root_feb(0.5), encoding="iso-8859-1")
    p = run(d, "-i", "model.feb", "-o", "model.log", "-p", "model.xplt", "-dump=2", "s.dmp", spec={"defect": defect})
    good = [0.1, 0.2, 0.3, 0.4, 0.5]
    text = (d / "positions.txt").read_text(encoding="utf-8")
    recs = ts.records(d / "positions.txt") if defect not in ("truncated_row",) else None
    times = [round(t, 9) for t, _ in recs] if recs is not None else None
    log = (d / "model.log").read_text(encoding="utf-8")
    checks = {
        "too_few": lambda: times == good[:-1],
        "no_records": lambda: times == [] and text == "",
        "too_many": lambda: times == good + [0.6],
        "wrong_time": lambda: times == [0.1, 0.2, 0.35, 0.4, 0.5],
        "wrong_end": lambda: times == [0.1, 0.2, 0.3, 0.4, 0.6],
        "duplicate_time": lambda: times == [0.1, 0.2, 0.2, 0.4, 0.5],
        "truncated_row": lambda: any(line.count(",") == 2 for line in text.splitlines()),
        "missing_id": lambda: sorted(len(r) for _, r in recs) == [4, 5, 5, 5, 5],
        "foreign_id": lambda: any(r[0] == sti.FOREIGN_ID for _, rows in recs for r in rows),
        "nan": lambda: "nan" in text,
        "inf": lambda: "inf" in text,
        "coarse_time": lambda: "*Time  = 0.1\n" in text and "0.0999" not in text and times == good,
        "no_final_dump": lambda: "Restart point created" not in log,
        "dump_before_last": lambda: log.rindex("Restart point created") < log.rindex("converged at time"),
        "error_termination": lambda: "E R R O R   T E R M I N A T I O N" in log and "N O R M A L" not in log,
        "abnormal_exit": lambda: p.returncode == 3,
        "short_log": lambda: "N O R M A L" not in log,
    }
    assert checks[defect](), (defect, times, log[-300:])
    if defect not in ("abnormal_exit",):
        assert p.returncode == 0  # every other fault is a "normal-ending" one: FEBio's exit code says nothing


def test_coarse_time_cannot_tell_two_frames_apart(tmp_path):
    """The stand-in's coarse time text (1 significant digit) writes frames 3 and 4 at 30 fps the same, while the 9
    digits real FEBio writes keep them apart: so a session at 30 fps that gets such a file has two records it cannot
    tell apart, and must refuse it."""
    assert f"{3 / 30:.1g}" == f"{4 / 30:.1g}"
    assert f"{3 / 30:.9g}" != f"{4 / 30:.9g}"


def test_journal_records_what_the_solver_was_given(tmp_path, root_run):
    d = child_folder(tmp_path, root_run)
    j = tmp_path / "journal"
    assert run(d, "-r", "model.feb", "-o", "model.log", spec={"journal": str(j)}).returncode == 0
    (call,) = [json.loads((p / "call.json").read_text(encoding="utf-8")) for p in sorted(j.iterdir())]
    assert sorted(call["files"]) == ["model.feb", "model.xplt", "parent.dmp", "spec.json"]
    assert (j / "000" / "input_model.feb").read_text(encoding="iso-8859-1") == restart_doc()


# --- the decoder -----------------------------------------------------------------------------------------------------


def test_decoder_reads_the_hand_written_root():
    doc = ts.Input(root_feb())
    assert doc.kind == "febio_spec"
    v = doc.control_values()
    assert v == {"analysis": "DYNAMIC", "time_steps": 6, "step_size": DT, "plot_level": "PLOT_MUST_POINTS",
                 "output_level": "OUTPUT_MUST_POINTS", "max_retries": 8, "opt_iter": 10, "dtmin": 0.0002, "dtmax": DT,
                 "dtmax_lc": 2, "qn_method": "BFGS", "rhoi": 0.0, "solver": True}
    bcs = doc.rigid_bcs()
    assert bcs[("rb_a", "x")] == 3 and bcs[("rb_a", "Rw")] == 4 and bcs[("rb_b", "z")] == 5 and len(bcs) == 9
    assert doc.rigid_centres() == {"rb_a": list(CENTRE_A), "rb_b": [5.0, 5.0, 5.0]}
    assert ts.evaluate(doc.curves[3], 0.15) == pytest.approx(0.3)
    assert doc.interpolation[2] == "STEP"
    tissue, stub = doc.element_node_sets()
    assert tissue == set(TISSUE) and stub == set(STUB_A) | set(STUB_B)
    assert doc.spring_anchor_nodes() == {801}
    (nd,) = doc.node_data()
    assert nd.get("data") == "x;y;z" and [int(x) for x in nd.text.split(",")] == OUT_IDS


def test_decoder_reads_a_restart_and_finds_its_one_control():
    doc = ts.Input(restart_doc(archive="p.dmp"))
    assert doc.kind == "febio_restart" and doc.archive == "p.dmp"
    assert doc.control_values()["time_steps"] == 4 and set(doc.curves) == {2, 3, 4}
    with pytest.raises(AssertionError):
        ts.Input(root_feb().replace("</LoadData>", ts.Input(restart_doc()).text.split("<LoadData>")[1]
                                    .split("</LoadData>")[0] + "</LoadData>"))  # a controller defined twice


# --- the arithmetic --------------------------------------------------------------------------------------------------


def test_blend_arithmetic_against_closed_forms():
    m = ts.mat(ts.turn_z(0.6, ts.PLATE_PIVOT))
    half = ts.se3_power(m, 0.5)
    assert np.abs(half @ half - m).max() < 1e-12  # half of a screw twice is the screw
    assert np.abs(half - ts.mat(ts.turn_z(0.3, ts.PLATE_PIVOT))).max() < 1e-12  # half a turn about the same hinge
    t = ts.mat(ts.translation(1.0, -2.0, 4.0))
    assert np.abs(ts.se3_power(t, 0.5) - ts.mat(ts.translation(0.5, -1.0, 2.0))).max() < 1e-15
    head = ts.mat(ts.turn_z(0.2, ts.HEAD_PIVOT))
    assert np.abs(ts.corner_of(head, head) - head).max() < 1e-12  # the plate where the head is: the corner is there too
    assert np.abs(ts.corner_of(np.eye(4), m) - half).max() < 1e-12  # head at rest: half of the plate


def test_curve_values_of_a_turn_about_an_off_origin_pivot():
    pivot = (5.0, -10.0, 10.0)
    v = ts.curve_values(ts.mat(ts.turn_z(0.4, pivot)), pivot)
    assert [v["x"], v["y"], v["z"]] == pytest.approx([0, 0, 0], abs=1e-12)  # the pivot does not move
    assert v["Rw"] == pytest.approx(0.4) and v["Ru"] == pytest.approx(0) and v["Rv"] == pytest.approx(0)
    v = ts.curve_values(ts.mat(ts.turn_z(0.4, pivot)), (0.0, 0.0, 0.0))
    want = (np.array([[math.cos(0.4), -math.sin(0.4), 0], [math.sin(0.4), math.cos(0.4), 0], [0, 0, 1]])
            @ -np.array(pivot) + np.array(pivot)) * ts.K
    assert [v["x"], v["y"], v["z"]] == pytest.approx(list(want))


def test_effective_tracks_follow_the_segment_rules():
    root = ts.segment(0, 4, drivers={"plate_drive": ts.ramp(ts.EYE, ts.translation(0, 0, 1.0), 4)},
                      initialization={"kind": "non_neutral"})
    child = ts.segment(4, 6, drivers={"head": ts.turn_ramp(0.0, 0.2, 2, ts.HEAD_PIVOT)})
    tr = ts.effective([root, child])
    assert sorted(tr["plate_drive"]) == list(range(7))
    assert np.abs(tr["plate_drive"][6] - ts.mat(ts.translation(0, 0, 1.0))).max() == 0  # omitted: held
    assert np.abs(tr["head"][3] - np.eye(4)).max() == 0  # left out of the root: identity
    want = ts.corner_of(ts.mat(ts.turn_z(0.2, ts.HEAD_PIVOT)), ts.mat(ts.translation(0, 0, 1.0)))
    assert np.abs(tr["corner_drive"][6] - want).max() < 1e-15


# --- the judge's own segment files obey 3.1 --------------------------------------------------------------------------


def _legal(doc, parent_tracks=None):
    """3.1 as I read it, for the documents the judge tests expect to be accepted."""
    from asrp_core.trajectory import rigid_problem  # 3.1: the same function as asrp-trajectory/1

    n = doc["end_frame"] - doc["start_frame"] + 1
    for name, rws in doc["drivers"].items():
        assert len(rws) == n and all(rigid_problem(r) is None for r in rws), name
        assert name in ts.DIRECT, name
    for name, rws in doc["landmarks"].items():
        assert len(rws) == n and all(len(r) == 3 for r in rws), name
    if parent_tracks is None:
        assert doc["start_frame"] == 0 and "initialization" in doc
        settle = doc["initialization"].get("settle_until_frame", 0)
        for name, rws in doc["drivers"].items():
            assert all(rws[i] == ts.EYE for i in range(settle + 1)), name
        if doc["initialization"]["kind"] == "non_neutral":
            assert any(r != ts.EYE for rws in doc["drivers"].values() for r in rws)
    else:
        assert "initialization" not in doc
        for name, rws in doc["drivers"].items():
            assert np.abs(np.array(rws[0]) - parent_tracks[0][name][doc["start_frame"]].ravel()).max() <= 1e-9, name
        for name, rws in doc["landmarks"].items():
            assert np.abs(np.array(rws[0]) - parent_tracks[1][name][doc["start_frame"]]).max() <= 1e-9, name


def test_the_session_tests_own_segments_are_legal():
    import test_t47_session as s

    _legal(s.root_doc())
    _legal(s.root_variant(1))
    _legal(s.root_variant(2))
    after_root = (ts.effective([s.root_doc()]), ts.landmark_tracks([s.root_doc()]))
    _legal(s.child_a_doc(), after_root)
    for tag in (1, 9):
        _legal(s.probe_doc(tag), after_root)
    after_a = (ts.effective(s.CHAIN[:2]), ts.landmark_tracks(s.CHAIN[:2]))
    _legal(s.child_b_doc(), after_a)
    import test_t47_continuation_real as r

    _legal(r.ROOT)
    _legal(r.MOVE, (ts.effective([r.ROOT]), ts.landmark_tracks([r.ROOT])))
    _legal(r.OMIT, (ts.effective([r.ROOT, r.MOVE]), ts.landmark_tracks([r.ROOT, r.MOVE])))


def test_the_probe_requests_differ_from_every_published_one():
    import test_t47_session as s

    docs = [s.root_doc(), s.child_a_doc(), s.probe_doc(1), s.probe_doc(9), s.root_variant(1), s.root_variant(2)]
    blobs = [json.dumps(d, sort_keys=True) for d in docs]
    assert len(set(blobs)) == len(blobs)


# --- the whole-input builder -----------------------------------------------------------------------------------------


def test_whole_input_has_one_step_per_segment_and_the_curves_joined():
    text = ts.whole_input(root_feb(), [restart_doc(start=0.3, end=0.5), restart_doc(start=0.5, end=0.7)],
                          ts.output_all(OUT_IDS, velocity=True))
    doc = ts.Input(text)
    assert doc.kind == "febio_spec" and len(doc.controls) == 3
    assert doc.root.find("Control") is None and [s.get("id") for s in doc.root.findall("Step/step")] == ["1", "2", "3"]
    assert [p[0] for p in doc.curves[2]] == pytest.approx([0.0, 0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7])
    assert [p[0] for p in doc.curves[3]] == pytest.approx([0.0, 0.3, 0.5, 0.7])
    assert ts.evaluate(doc.curves[3], 0.6) == pytest.approx(X_END * 0.6 / 0.3)
    assert [n.get("data") for n in doc.node_data()] == ["x;y;z", "vx;vy;vz"]


# --- slice 3: the hanging stand-in, the kill, the CPU-count lever, the slice 3 segments ---------------------------------


def _popen_standin(folder, args, spec):
    import os

    p = folder / "spec.json"
    p.write_text(json.dumps(spec), encoding="utf-8")
    return subprocess.Popen([sys.executable, str(sti.HERE), *args], cwd=folder,
                            env={**os.environ, sti.SPEC_ENV: str(p)}, stdout=subprocess.PIPE, stderr=subprocess.PIPE)


def test_a_root_told_to_hang_hangs_after_its_first_step_reports_its_pid_and_dies_with_its_tree(tmp_path):
    d = tmp_path / "root"
    d.mkdir()
    (d / "model.feb").write_text(root_feb(), encoding="iso-8859-1")
    ready = tmp_path / "ready.json"
    proc = _popen_standin(d, ["-i", "model.feb", "-o", "model.log", "-p", "model.xplt", "-dump=2", "s.dmp"],
                          {"hang": "root", "ready": str(ready)})
    try:
        pid = ts.wait_ready(ready, proc, timeout=60)
        # the venv's python.exe is a launcher that starts the real interpreter as its child, so the pid the stand-in
        # reports is usually NOT proc.pid: killing proc.pid's tree below must still reach it
        assert ts.alive(pid)
        log = (d / "model.log").read_text(encoding="utf-8")
        assert "beginning time step 1" in log and "converged" not in log
        assert not (d / "positions.txt").exists() and not (d / "s.dmp").exists()
        assert proc.poll() is None
    finally:
        ts.kill_tree(proc.pid)
        proc.communicate(timeout=60)
    assert ts.gone(pid) and not ts.alive(pid)


def test_a_restart_told_to_hang_after_its_first_dump_has_written_the_archive_at_its_start_time(tmp_path, root_run):
    d = child_folder(tmp_path, root_run)
    ready = tmp_path / "ready.json"
    proc = _popen_standin(d, ["-r", "model.feb", "-o", "model.log"], {"hang_after_first_dump": True, "ready": str(ready)})
    try:
        pid = ts.wait_ready(ready, proc, timeout=60)
        assert sti.read_archive(d / "s.dmp")["time"] == pytest.approx(0.3)  # the start, not the end (0.5)
        log = (d / "model.log").read_text(encoding="utf-8")
        assert log.count("Restart point created. Archive name is s.dmp.") == 1 and "converged" not in log
        assert not (d / "positions.txt").exists()
    finally:
        ts.kill_tree(proc.pid)
        proc.communicate(timeout=60)
    assert ts.gone(pid)


def test_a_restart_told_to_hang_mid_run_has_also_written_its_first_archive(tmp_path, root_run):
    d = child_folder(tmp_path, root_run)
    ready = tmp_path / "ready.json"
    proc = _popen_standin(d, ["-r", "model.feb", "-o", "model.log"], {"hang": "restart", "ready": str(ready)})
    try:
        ts.wait_ready(ready, proc, timeout=60)
        assert sti.read_archive(d / "s.dmp")["time"] == pytest.approx(0.3)
        assert "beginning time step 1" in (d / "model.log").read_text(encoding="utf-8")
    finally:
        ts.kill_tree(proc.pid)
        proc.communicate(timeout=60)


def test_hang_for_the_other_kind_of_run_does_not_hang(tmp_path, root_run):
    d = child_folder(tmp_path, root_run)
    p = run(d, "-r", "model.feb", "-o", "model.log", spec={"hang": "root", "ready": str(tmp_path / "ready.json")})
    assert p.returncode == 0 and not (tmp_path / "ready.json").exists()
    assert sti.read_archive(d / "s.dmp")["time"] == pytest.approx(0.5)


def test_python_cpu_count_sets_the_thread_count_the_product_would_use(tmp_path):
    """The lever of the environment_mismatch test: Python 3.13's PYTHON_CPU_COUNT changes os.cpu_count() in a child
    process, so febio.threads_used (min(requested, cpu count)) and the thread variables follow it."""
    import os

    code = "import os; from asrp_core import febio; print(os.cpu_count(), febio.threads_used(4))"
    for n, want in (("1", "1 1"), ("2", "2 2"), ("4", "4 4")):
        out = subprocess.run([sys.executable, "-c", code], env={**os.environ, "PYTHON_CPU_COUNT": n},
                             capture_output=True, text=True, timeout=60)
        assert out.stdout.split() == want.split(), (n, out.stdout, out.stderr)


def test_the_slice_3_segments_are_legal_and_say_what_their_tests_claim():
    import test_t47_session as s
    import test_t47_transactions as x

    after_root = (ts.effective([s.root_doc()]), ts.landmark_tracks([s.root_doc()]))
    after_a = (ts.effective(s.CHAIN[:2]), ts.landmark_tracks(s.CHAIN[:2]))
    _legal(x.root_with_settle(2))
    for tag in range(2, 9):
        _legal(s.probe_doc(tag), after_root)
    _legal(ts.segment(s.ROOT_END, s.ROOT_END + 2), after_root)
    # the explicit hold repeats the parent's end values exactly (not just within the seam tolerance)
    hold = x.explicit_hold_of_b()
    for name in ("plate_drive", "head"):
        end = after_a[0][name][s.A_END].ravel()
        assert all(np.array_equal(np.array(r), end) for r in hold["drivers"][name]), name
    assert all(r == ts.EYE for r in hold["drivers"]["lid_drive"])
    for name in ts.LM:
        end = after_a[1][name][s.A_END]
        assert all(np.array_equal(np.array(r), end) for r in hold["landmarks"][name]), name
    assert hold["interpolation"] == "linear" and hold != s.child_b_doc()
    # the seam case is off by more than nothing and less than the tolerance
    seam = x.a_with_seam_inside_tolerance()
    delta = abs(seam["drivers"]["plate_drive"][0][3] - s.child_a_doc()["drivers"]["plate_drive"][0][3])
    assert 0 < delta <= ts.SEAM_TOLERANCE
    # unknown channels are all identity / all zero and the rest is A
    ghost = x.a_with_unknown_identity_channels()
    assert all(r == ts.EYE for r in ghost["drivers"]["ghost"]) and all(r == [0.0] * 3 for r in ghost["landmarks"]["lm_ghost"])
    assert {k: v for k, v in ghost["drivers"].items() if k != "ghost"} == s.child_a_doc()["drivers"]
    # the lid moves (frame 0 at rest: the root never named it) and nothing else differs from A
    doc = s.child_a_doc()
    lid = ts.ramp(ts.EYE, ts.translation(0.0, 0.0, 0.3), s.A_END - s.ROOT_END)
    assert lid[0] == ts.EYE and lid[-1] != ts.EYE and len(lid) == len(doc["drivers"]["plate_drive"])


def test_a_restart_from_a_12_decimal_archive_time_writes_one_record_per_must_point(tmp_path, root_run):
    """Found by the implementer against real FEBio 4.13 (E:/audit/asrp_t47/tmp_sol/s2_real_same_xml): at 30 fps the
    parent's frame-8 time is kept as 0.266666666667, so the restart's grid reaches frame 10 at 0.333333333334 while the
    must point is 0.333333333333. Real FEBio writes exactly one record per must point (5 for frames 9..13); the
    stand-in must merge a grid event with the must point it matches, not write both."""
    d = tmp_path / "child"
    d.mkdir()
    parent = sti.read_archive(root_run / "s.dmp")
    sti.write_archive(d / "parent.dmp", {**parent, "time": round(8 / 30, 12)})
    (d / "model.xplt").write_bytes((root_run / "model.xplt").read_bytes())
    must = [(f / 30, 1 / 60) for f in range(8, 14)]
    doc = ('<?xml version="1.0" encoding="ISO-8859-1"?>\n<febio_restart version="4.0"><Archive>parent.dmp</Archive>'
           "<LoadData>" + _lc(2, must, "STEP", "must_points")
           + _lc(3, [(8 / 30, X_END * (8 / 30) / 0.3), (13 / 30, X_END * (13 / 30) / 0.3)])
           + _lc(4, [(8 / 30, RW_END * (8 / 30) / 0.3), (13 / 30, RW_END * (13 / 30) / 0.3)])
           + f'</LoadData><Step><step id="2">{control(steps=10, step_size=1 / 60)}</step></Step></febio_restart>\n')
    (d / "model.feb").write_text(doc, encoding="iso-8859-1")
    p = run(d, "-r", "model.feb", "-o", "model.log")
    assert p.returncode == 0, p.stdout + p.stderr
    times = [t for t, _ in ts.records(d / "positions.txt")]
    assert len(times) == 5 and times == pytest.approx([f / 30 for f in range(9, 14)], abs=1e-9), times
    assert len(ts.converged_times(d / "model.log")) == 10  # ten substeps, none doubled at a must point




def _stress_root(tmp_path, stress):
    root = tmp_path / "root"
    root.mkdir()
    ids = sorted({*TISSUE, *STUB_A, *STUB_B, *ANCHOR})
    text = root_feb()
    out = text[text.index("<Output>"):text.index("</Output>") + len("</Output>")]
    (root / "model.feb").write_text(text.replace(out, ts.output_all(ids, velocity=True, stress=stress)),
                                    encoding="iso-8859-1")
    p = run(root, "-i", "model.feb", "-o", "model.log", "-p", "model.xplt", "-dump=2", "s.dmp")
    assert p.returncode == 0, p.stdout + p.stderr
    return root, ids


def test_element_numbering_for_the_comparison_lineage_leaves_out_the_rigid_stubs():
    doc = ts.Input(root_feb())
    assert ts.febio_element_ids(doc) == [1, 2, 3, 4]  # the soft tet, the two stubs, then the one spring
    assert ts.comparison_element_ids(doc) == [1, 4]  # 3.2 (84a8051): without the stubs; the spring keeps its number


def test_stress_of_deformable_and_spring_elements_is_written_by_a_root_and_carried_into_a_restart(tmp_path):
    """The comparison lineage's output (G-15, 3.2): all nodes' x;y;z and vx;vy;vz, and the stress of the deformable and
    spring elements by explicit id (FEBio numbering); the spring row is zero. A restart (no <Output>) writes the same
    files with the same ids, because the request comes from the root through the archive."""
    root, ids = _stress_root(tmp_path, [1, 4])
    d = child_folder(tmp_path, root)
    p = run(d, "-r", "model.feb", "-o", "model.log")
    assert p.returncode == 0, p.stdout + p.stderr
    for folder, frames in ((root, [0.1, 0.2, 0.3]), (d, [0.4, 0.5])):
        stress = ts.records(folder / "stress.txt")
        assert [round(t, 9) for t, _ in stress] == frames
        assert [round(t, 9) for t, _ in ts.records(folder / "velocity.txt")] == frames
        for _t, rows in stress:
            assert [r[0] for r in rows] == [1, 4] and all(len(r) == 7 for r in rows)
            assert rows[0][1] != 0.0 and all(v == 0.0 for v in rows[1][1:])
        for _t, rows in ts.records(folder / "velocity.txt"):
            assert [r[0] for r in rows] == ids


@pytest.mark.parametrize("stress", [True, [2], [1, 2, 3, 4]], ids=["implicit_all", "stubs_only", "explicit_all"])
def test_a_restart_asked_for_element_data_of_rigid_stubs_crashes_like_febio_4_13_and_a_root_does_not(tmp_path, stress):
    """Measured by the implementer (t47stress_647 in the system temp folder, variants v3 and v7): the root runs to
    NORMAL TERMINATION; the restart dies at its first output point, its log cut off, no records."""
    root, _ = _stress_root(tmp_path, stress)
    assert "N O R M A L   T E R M I N A T I O N" in (root / "model.log").read_text(encoding="utf-8")
    if stress is True:
        assert [r[0] for r in ts.records(root / "stress.txt")[0][1]] == [1, 2, 3, 4]
    d = child_folder(tmp_path, root)
    p = run(d, "-r", "model.feb", "-o", "model.log")
    assert p.returncode in (0xC0000005, -1073741819), p.returncode
    log = (d / "model.log").read_text(encoding="utf-8")
    assert "Nonlinear solution status" in log and "T E R M I N A T I O N" not in log
    assert not (d / "positions.txt").exists() and not (d / "stress.txt").exists()


@pytest.mark.parametrize("defect, field", [("truncated_row", "rows"), ("wrong_time", "time")])
def test_a_stress_defect_spoils_one_record_of_the_stress_file_only(tmp_path, defect, field):
    root, _ = _stress_root(tmp_path, [1, 4])
    d = child_folder(tmp_path, root)
    p = run(d, "-r", "model.feb", "-o", "model.log", spec={"stress_defect": defect, "fail_on": "restart"})
    assert p.returncode == 0, p.stdout + p.stderr
    good = run(child_folder(tmp_path, root, name="good"), "-r", "model.feb", "-o", "model.log",
               spec={"stress_defect": defect, "fail_on": "root"})
    assert good.returncode == 0
    for name in ("positions.txt", "velocity.txt"):
        assert (d / name).read_bytes() == (tmp_path / "good" / name).read_bytes(), name
    bad, ok = ts.records(d / "stress.txt"), ts.records(tmp_path / "good" / "stress.txt")
    differs = [i for i, (x, y) in enumerate(zip(bad, ok, strict=True)) if x != y]
    assert differs == [len(ok) // 2] == [1]  # two records (0.4, 0.5): record index 1
    if field == "time":
        assert abs(bad[1][0] - ok[1][0] - 0.5 / 30) < 1e-9 and bad[1][1] == ok[1][1]
    else:
        assert bad[1][0] == ok[1][0] and sorted(len(r) for r in bad[1][1]) == [4, 7]


@pytest.mark.parametrize("how", ["control", "error_termination", "log_ends_early"])
def test_a_restart_that_ends_in_error_or_short_of_its_end_still_leaves_complete_restart_files(tmp_path, root_run, how):
    """The case 2.9's `solver_failed` row must catch from the log alone: the records and the final archive are those
    of a good run (archive time = the planned end 0.5, "Restart point created" after the last convergence, exit 0),
    and only the log says the run failed: ERROR TERMINATION, or a last convergence one step (0.05) short of 0.5."""
    good = child_folder(tmp_path, root_run, name="good")
    assert run(good, "-r", "model.feb", "-o", "model.log").returncode == 0
    d = child_folder(tmp_path, root_run, name="bad")
    spec = {} if how == "control" else ({"defect": how} if how in sti.DEFECTS else {how: True})
    p = run(d, "-r", "model.feb", "-o", "model.log", spec={**spec, "fail_on": "restart"})
    assert p.returncode == 0, p.stdout + p.stderr
    assert (d / "positions.txt").read_bytes() == (good / "positions.txt").read_bytes()
    assert sti.read_archive(d / "s.dmp")["time"] == pytest.approx(0.5)
    log = (d / "model.log").read_text(encoding="utf-8")
    assert log.count("Restart point created. Archive name is s.dmp.") == 2
    assert log.rindex("Restart point created") > log.rindex("converged at time")
    last = ts.converged_times(d / "model.log")[-1]
    assert ts.converged_times(good / "model.log")[-1] == pytest.approx(0.5, abs=1e-9)
    normal, error = "N O R M A L   T E R M I N A T I O N" in log, "E R R O R   T E R M I N A T I O N" in log
    if how == "control":
        assert normal and not error and last == pytest.approx(0.5, abs=1e-9)
    elif how == "error_termination":
        assert error and not normal and last == pytest.approx(0.5, abs=1e-9)
    else:
        assert normal and not error and last == pytest.approx(0.45, abs=1e-9)
