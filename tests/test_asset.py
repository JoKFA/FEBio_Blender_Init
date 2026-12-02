import hashlib
import json
import shutil
from pathlib import Path

import numpy as np
import pytest

from asrp_core import cli, scene, tetmesh
from asrp_core.asset import coords, lab

REPO = Path(__file__).resolve().parents[1]
EXPORT = REPO / "data" / "lab_export"
TET = REPO / "data" / "tetmesh" / "lips.json"
HAVE_EXPORT = (EXPORT / "mesh_report.json").is_file() and TET.is_file()
needs_export = pytest.mark.skipif(not HAVE_EXPORT, reason="needs data/lab_export and data/tetmesh/lips.json")
# docs/03 section 3
VERTICES = {"lips": 10240, "jaw": 7426, "skull": 28414, "teeth_upper": 24608, "teeth_lower": 24608}
SOURCE = {"lips": "middleres_OrbicularisOris", "jaw": "middleres_Jaw", "skull": "middleres_skull",
          "teeth_upper": "middleres_TeethUp", "teeth_lower": "middleres_TeethDown"}


# --- the one conversion --------------------------------------------------------------------------


def test_scene_axes_become_z_up_and_scaled():
    out = coords.to_mm_zup([[1, 2, 3], [-4, 0.5, 0]], 2.0)
    # Each axis on its own: x stays, scene z (forward-back) becomes -y, scene y (up) becomes z.
    assert out.tolist() == [[2.0, -6.0, 4.0], [-8.0, -0.0, 1.0]]


def test_the_conversion_is_a_rotation_not_a_mirror():
    ex, ey, ez = coords.to_mm_zup(np.eye(3), 1.0)
    assert np.allclose(np.cross(ex, ey), ez)  # right-handed stays right-handed: left and right do not swap


def test_the_conversion_wants_points_and_a_positive_scale():
    with pytest.raises(ValueError, match=r"\(n, 3\)"):
        coords.to_mm_zup([1, 2, 3], 1.0)
    with pytest.raises(ValueError, match="positive"):
        coords.to_mm_zup([[1, 2, 3]], 0.0)


def test_obj_reading_keeps_order_drops_texture_indices_and_fans_quads(tmp_path):
    path = tmp_path / "a.obj"
    path.write_text("# c\nv 0 0 0\nv 1 0 0\nv 1 1 0\nv 0 1 0\nf 1/1 2/2 3/3 4/4\nf 3 2 1\n", encoding="utf-8")
    vertices, faces = coords.read_obj(path)
    assert vertices.shape == (4, 3) and faces == [[0, 1, 2, 3], [2, 1, 0]]
    assert coords.triangulate(faces).tolist() == [[0, 1, 2], [0, 2, 3], [2, 1, 0]]


# --- the lab import, on the real export ----------------------------------------------------------------


@pytest.fixture(scope="module")
def imported(tmp_path_factory):
    if not HAVE_EXPORT:
        pytest.skip("needs data/lab_export and data/tetmesh/lips.json")
    before = hashlib.sha256(TET.read_bytes()).hexdigest()
    out = tmp_path_factory.mktemp("import") / "lab"
    result = lab.import_asset(EXPORT, out, TET)
    assert hashlib.sha256(TET.read_bytes()).hexdigest() == before, "the import changed data/tetmesh/lips.json"
    return out, result


def raw_vertices(path: Path) -> np.ndarray:
    # Read independently of coords.read_obj, so a bug there cannot hide here.
    return np.array([[float(c) for c in line.split()[1:4]] for line in path.read_text(encoding="utf-8").splitlines()
                     if line.startswith("v ")])


@needs_export
def test_five_meshes_with_the_vertex_counts_of_docs_03(imported):
    out, result = imported
    assert {m["name"]: m["vertices"] for m in result.report["meshes"]} == VERTICES
    for name, count in VERTICES.items():
        assert len(raw_vertices(out / "meshes" / f"{name}.obj")) == count


@needs_export
def test_every_vertex_is_scene_times_the_factor_with_the_axes_turned(imported):
    out, _ = imported
    for name, maya in SOURCE.items():
        scene_xyz = raw_vertices(EXPORT / f"mesh_{maya}.obj")
        mm = raw_vertices(out / "meshes" / f"{name}.obj")
        assert len(mm) == len(scene_xyz) > 0
        worst = max(np.abs(mm[:, 0] - 0.962 * scene_xyz[:, 0]).max(),
                    np.abs(mm[:, 1] + 0.962 * scene_xyz[:, 2]).max(),
                    np.abs(mm[:, 2] - 0.962 * scene_xyz[:, 1]).max())
        assert worst < 1e-3, f"{name}: {worst} mm"


@needs_export
def test_sizes_agree_with_maya_own_report_and_the_jaw_is_150_mm(imported):
    _, result = imported
    report = json.loads((EXPORT / "mesh_report.json").read_text(encoding="utf-8"))
    for m in result.report["meshes"]:
        sx, sy, sz = report["meshes"][m["maya_mesh"]]["size"]
        assert np.allclose(m["size_mm"], [0.962 * sx, 0.962 * sz, 0.962 * sy], atol=1e-6)
    jaw = next(m for m in result.report["meshes"] if m["name"] == "jaw")
    assert abs(jaw["size_mm"][1] - 150.0) < 0.01  # 155.92 x 0.962, the paper's jaw (ADR-16)


@needs_export
def test_the_scene_has_the_roles_of_docs_03(imported):
    out, _ = imported
    s = scene.load(out / "scene.json")
    assert [t.name for t in s.soft_tissues] == ["lips"]
    assert {b.name: (b.motion, b.driver) for b in s.bones} == {
        "jaw": ("prescribed", "jaw01"), "teeth_lower": ("prescribed", "jaw01"),
        "skull": ("prescribed", "head"), "teeth_upper": ("prescribed", "head"),
    }
    jaw01, blend, head = s.drivers
    assert head.name == "head" and head.hinge is None and head.blend is None and head.absent_means_rest  # T-28
    assert blend.name == "lip_corner_blend" and blend.hinge is None
    assert blend.blend.of == "jaw01" and blend.blend.factor.value == 0.5 and blend.blend.factor.source == "ours"
    assert blend.blend.relative_to == "head"
    assert [(a.name, a.driver) for a in s.anchors] == [("lip_corner_anchor", "lip_corner_blend")]
    assert jaw01.name == "jaw01" and np.allclose(jaw01.hinge.pivot_mm, [0.0, -121.7126, -54.6536], atol=1e-3)
    assert np.allclose(jaw01.hinge.axis, [1, 0, 0], atol=1e-9)  # left-right
    raw = json.loads((out / "scene.json").read_text(encoding="utf-8"))
    k = raw["units"]["physics_length_scale"]
    assert k["value"] == 0.67 and k["source"] == "ours" and "ADR-31" in k["note"]
    assert raw["units"]["mm_per_scene_unit"]["value"] == 0.962
    assert len(s.landmarks.names) == 300
    assert len(s.simplifications) == 3 and "6 muscles" in s.simplifications[0]  # what phase 1 leaves out (ADR-32)
    # Each OBJ is named with its sha256, as T-02 asks.
    lips_obj = EXPORT / "mesh_middleres_OrbicularisOris.obj"
    assert s.soft_tissues[0].source_obj.file == lips_obj.name
    assert s.soft_tissues[0].source_obj.sha256 == hashlib.sha256(lips_obj.read_bytes()).hexdigest()


@needs_export
def test_the_landmark_skin_is_written_converted_and_the_raw_export_is_not_copied(imported):
    from asrp_core import skinning
    out, _ = imported
    s = scene.load(out / "scene.json")
    assert s.landmarks.weights.path == "landmarks/skin_mm.json"
    assert not (out / "landmarks" / lab.SKIN).exists()
    raw = json.loads((out / "landmarks" / "skin_mm.json").read_text(encoding="utf-8"))
    assert raw["format"] == "asrp-skin/1" and raw["axes"] == coords.AXES and raw["units"] == "mm"
    assert raw["source"] == {"file": lab.SKIN, "sha256": hashlib.sha256((EXPORT / lab.SKIN).read_bytes()).hexdigest()}
    skin = skinning.load(out / "landmarks" / "skin_mm.json")
    assert skin.names == s.landmarks.names and skin.weights.shape == (10240, 300)
    # The scene's rest positions and the skin's rest matrices are the same points in the same coordinates.
    assert np.allclose(skin.rest_world[:, :3, 3], s.landmarks.rest_positions_mm, atol=1e-9)
    assert b"\r" not in (out / "landmarks" / "skin_mm.json").read_bytes()


@needs_export
def test_the_scene_passes_the_check_with_no_warning(imported):
    out, result = imported
    report = scene.check(out / "scene.json")
    assert report.ok, report.errors
    assert report.warnings == []
    assert not any("no attachment" in m for m in result.report["missing"])


@needs_export
def test_the_four_lip_attachments_are_in_the_scene_as_docs_05_section_3_says(imported):
    out, result = imported
    s = scene.load(out / "scene.json")
    by_name = {a.name: a for a in s.attachments}
    assert {n: (a.target, a.kind, len(a.weights)) for n, a in by_name.items()} == {
        "upper_lip_on_skull": ("skull", "hard", 74),
        "lower_lip_on_jaw": ("jaw", "spring", 76),
        "left_corner_on_anchor": ("lip_corner_anchor", "spring", 348),
        "right_corner_on_anchor": ("lip_corner_anchor", "spring", 309),
    }
    assert by_name["upper_lip_on_skull"].stiffness.value is None
    springs = [a.stiffness for a in by_name.values() if a.kind == "spring"]
    assert len({p.value for p in springs}) == 1 and springs[0].value > 0
    assert all(p.source == "ours" and "provisional" in p.note for p in springs)
    # The weights are the file's, vertex for vertex.
    groups = {g["attachment"]: g for g in json.loads((EXPORT / "lip_attachments.json").read_text(encoding="utf-8"))["groups"]}
    assert by_name["lower_lip_on_jaw"].weights == groups["zAttachment2"]["vertices"]
    # The stiffness is T-07's rule: 100 x E x h, h = median tet edge x k.
    mesh, _ = tetmesh.load(TET)
    h = tetmesh.quality(mesh).median_edge_mm * 0.67
    assert springs[0].value == pytest.approx(100 * 0.012 * h, rel=5e-3)  # E is Ziva's 12 kPa by default (T-37)
    assert result.report["attachments_file"] == {
        "name": "lip_attachments.json",
        "sha256": hashlib.sha256((EXPORT / "lip_attachments.json").read_bytes()).hexdigest()}
    assert [a["kind"] for a in result.report["attachments"]] == ["hard", "spring", "spring", "spring"]
    assert any(m.startswith("Attachments") and "confirmed" in m and "ours, not Ziva's" in m
               for m in result.report["missing"])  # the vertex sets are settled; type and stiffness are ours
    assert not any("has not arrived" in m or "waiting for" in m for m in result.report["missing"])


@needs_export
def test_an_attachments_file_for_another_mesh_is_refused(tmp_path):
    export = tmp_path / "export"
    shutil.copytree(EXPORT, export, ignore=shutil.ignore_patterns())
    data = json.loads((export / "lip_attachments.json").read_text(encoding="utf-8"))
    data["groups"][0]["vertices"] = data["groups"][0]["vertices"][:-1]
    (export / "lip_attachments.json").write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(lab.AssetError, match="zAttachment1 with 74 vertices, found 73"):
        lab.import_asset(export, tmp_path / "out", TET)


@needs_export
def test_the_report_calls_the_geometry_scale_settled_and_k_the_open_part(imported):
    out, result = imported
    text = " ".join(m for m in result.report["missing"] if not m.startswith("Attachments")) \
        + json.dumps(result.report["units"])
    assert "provisional" not in text and "Q3" not in text
    [units_line] = [m for m in result.report["missing"] if m.startswith("Physical scale")]
    assert "ADR-31" in units_line and "0.67" in units_line


@needs_export
def test_the_report_names_the_factor_the_axes_and_every_parameter_source(imported):
    _, result = imported
    r = result.report
    assert r["units"]["mm_per_scene_unit"] == 0.962 and r["units"]["axes"] == coords.AXES
    where = {p["where"]: p["source"] for p in r["parameters"]}
    assert len(where) == 18  # 13 before the attachments, plus alpha and four stiffnesses
    assert where["solver.fps"] == "lab_setting"
    assert where["soft_tissues[lips].material.E_mpa"] == "lab_setting"  # the default is Ziva's measured value (T-37)
    assert all(s in scene.SOURCES for s in where.values())


@needs_export
def test_the_factor_is_a_setting_and_a_tet_mesh_for_another_factor_is_refused(tmp_path):
    result = lab.import_asset(EXPORT, tmp_path / "lab", TET, mm_per_scene_unit=1.0)
    jaw = next(m for m in result.report["meshes"] if m["name"] == "jaw")
    assert abs(jaw["size_mm"][1] - 155.917) < 0.01  # unscaled
    assert not result.check.ok
    assert any("made with mm_per_scene_unit 0.962, the scene uses 1.0" in e and "regenerate" in e
               for e in result.check.errors)


@needs_export
@pytest.mark.parametrize("text", ["[]", "null", "not json at all"])
def test_a_tet_mesh_file_that_cannot_be_read_is_refused_before_anything_is_written(tmp_path, text):
    bad = tmp_path / "lips.json"
    bad.write_text(text, encoding="utf-8")
    out = tmp_path / "lab"
    with pytest.raises(lab.AssetError):
        lab.import_asset(EXPORT, out, bad)
    assert not out.exists()


@needs_export
def test_an_edited_tet_mesh_is_refused_with_how_to_restore_it(tmp_path):
    edited = tmp_path / "lips.json"
    data = json.loads(TET.read_text(encoding="utf-8"))
    data["nodes"][0][0] += 0.5
    edited.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(lab.AssetError, match="has been changed since it was written.*tools/build_tetmesh.py"):
        lab.import_asset(EXPORT, tmp_path / "lab", edited)


@needs_export
def test_obj_files_not_in_scene_coordinates_are_refused(tmp_path):
    export = tmp_path / "export"
    export.mkdir()
    report = json.loads((EXPORT / "mesh_report.json").read_text(encoding="utf-8"))
    report["obj_coordinates"] = "object"
    (export / "mesh_report.json").write_text(json.dumps(report), encoding="utf-8")
    with pytest.raises(lab.AssetError, match="expects 'scene' \\(ADR-18\\).*Do not apply world_matrix"):
        lab.import_asset(export, tmp_path / "out", TET)


@needs_export
def test_an_incomplete_export_is_refused(tmp_path):
    export = tmp_path / "export"
    shutil.copytree(EXPORT, export, ignore=shutil.ignore_patterns("mesh_middleres_skull.obj"))
    with pytest.raises(lab.AssetError, match="mesh_middleres_skull.obj is missing"):
        lab.import_asset(export, tmp_path / "out", TET)


@needs_export
def test_an_existing_scene_is_not_overwritten(imported):
    out, _ = imported
    with pytest.raises(lab.AssetError, match="already holds a scene.json"):
        lab.import_asset(EXPORT, out, TET)


@needs_export
def test_asrp_import_asset_runs_end_to_end(tmp_path, capsys):
    out = tmp_path / "lab"
    assert cli.main(["import-asset", str(EXPORT), str(out)]) == 0
    text = capsys.readouterr().out
    assert "import PASSED: scene check 0 errors, 0 warnings" in text
    assert "no attachment" not in text
    assert cli.main(["check", str(out / "scene.json")]) == 0


@needs_export
def test_the_scene_does_not_depend_on_where_it_was_written(imported, tmp_path):
    out, _ = imported
    lab.import_asset(EXPORT.resolve(), tmp_path / "elsewhere", TET.resolve())
    assert (tmp_path / "elsewhere" / "scene.json").read_bytes() == (out / "scene.json").read_bytes()


@needs_export
def test_the_default_material_is_the_labs_measured_one_and_ours_stays_selectable(imported, tmp_path):
    """T-37 item 1: the import default is Ziva's measured 12 kPa, 0.4 (source lab_setting); --tissue-settings ours is the
    earlier 15 kPa, 0.45. Everything Ziva has no counterpart for stays ours, and says so."""
    default_out, default = imported
    now = scene.load(default_out / "scene.json")
    before = scene.load(lab.import_asset(EXPORT, tmp_path / "ours", TET, tissue_settings="ours").scene_path)
    a, b = now.soft_tissues[0].material, before.soft_tissues[0].material
    assert {k: (p.value, p.source) for k, p in a.params.items()} == {
        "E_mpa": (0.012, "lab_setting"), "nu": (0.4, "lab_setting"), "density_t_per_mm3": (1.06e-9, "lab_setting")}
    assert {k: (p.value, p.source) for k, p in b.params.items()} == {
        "E_mpa": (0.015, "ours"), "nu": (0.45, "ours"), "density_t_per_mm3": (1.06e-9, "ours")}
    assert a.model == b.model == "neo-Hookean" and "StVK" in a.params["E_mpa"].note  # the model is NOT Ziva's
    assert (now.solver.substeps_per_frame.value, now.solver.substeps_per_frame.source) == (1, "lab_setting")
    assert (before.solver.substeps_per_frame.value, before.solver.substeps_per_frame.source) == (1, "ours")
    # damping and gravity: not Ziva's, in both, and the notes say why (no stiffness damping is built; the unit is open)
    for s in (now, before):
        assert s.solver.damping.source == "ours" and "NO stiffness damping is built" in s.solver.damping.note
        assert s.solver.gravity_mm_per_s2.source == "ours" and "NOT verified" in s.solver.gravity_mm_per_s2.note
        assert s.solver.gravity_mm_per_s2.value == [0.0, 0.0, -9810.0]
    # The spring rule follows the Young's modulus that is written, once, at import.
    springs = {x.name: x.stiffness.value for x in now.attachments if x.kind == "spring"}
    old = {x.name: x.stiffness.value for x in before.attachments if x.kind == "spring"}
    assert springs.keys() == old.keys() and len(springs) == 3
    assert all(abs(springs[n] / old[n] - 0.012 / 0.015) < 0.01 for n in springs)
    assert [(x.name, x.kind) for x in now.attachments] == [(x.name, x.kind) for x in before.attachments]
    # explicit "lab" is the default, byte for byte
    lab.import_asset(EXPORT, tmp_path / "lab", TET, tissue_settings="lab")
    assert (tmp_path / "lab" / "scene.json").read_bytes() == (default_out / "scene.json").read_bytes()
    assert any("--tissue-settings ours" in m and "15 kPa" in m for m in
               json.loads((tmp_path / "ours" / "import_report.json").read_text(encoding="utf-8"))["missing"])
    assert not any("not asked for them" in m or "changes in T-37" in m for m in default.report["missing"])
    with pytest.raises(lab.AssetError, match="tissue_settings"):
        lab.import_asset(EXPORT, tmp_path / "bad", TET, tissue_settings="ziva")


@needs_export
def test_a_hand_edit_of_E_does_not_move_the_springs_and_the_import_says_so(imported, tmp_path):
    """T-37 item 15: the spring stiffness is fixed at import. The note must be true, and be where the user looks."""
    out, result = imported
    raw = json.loads((out / "scene.json").read_text(encoding="utf-8"))
    assert "does NOT recompute" in raw["origin"]["notes"]
    assert any("does NOT recompute" in m for m in result.report["missing"])
    [spring] = [a for a in raw["attachments"] if a["name"] == "lower_lip_on_jaw"]
    assert "editing E in scene.json does not change it" in spring["stiffness"]["note"]
    before = scene.load(out / "scene.json")
    raw["soft_tissues"][0]["material"]["E_mpa"]["value"] = 0.5  # a hand edit, the same file otherwise
    edited = tmp_path / "edited"
    shutil.copytree(out, edited)
    (edited / "scene.json").write_text(json.dumps(raw), encoding="utf-8")
    after = scene.load(edited / "scene.json")
    assert after.soft_tissues[0].material.params["E_mpa"].value == 0.5
    assert [a.stiffness.value for a in after.attachments] == [a.stiffness.value for a in before.attachments]


@needs_export
def test_the_default_attachments_are_unchanged_and_ziva_soft_is_four_springs(imported, tmp_path):
    """--attachments ziva-soft: Ziva's 0.1 N/mm3 (1e8 N/m3) x the group's mean lip-surface area per vertex x k^2."""
    out, _ = imported
    soft_dir = tmp_path / "soft"
    result = lab.import_asset(EXPORT, soft_dir, TET, attachment_rule="ziva-soft")
    explicit = lab.import_asset(EXPORT, tmp_path / "ours", TET, attachment_rule="ours")
    assert (explicit.scene_path.read_bytes() == (out / "scene.json").read_bytes())  # the default is unchanged
    s = scene.load(soft_dir / "scene.json")
    by_name = {a.name: a for a in s.attachments}
    assert {n: (a.kind, len(a.weights)) for n, a in by_name.items()} == {
        "upper_lip_on_skull": ("spring", 74), "lower_lip_on_jaw": ("spring", 76),
        "left_corner_on_anchor": ("spring", 348), "right_corner_on_anchor": ("spring", 309)}
    # The mean areas, worked out here from the raw OBJ and the file's vertex sets (a third of each triangle around a
    # vertex, geometric mm2), and the numbers measured on 2026-11-15 by the coordinator's spike (mm2, k = 0.67 unused).
    scene_xyz = raw_vertices(EXPORT / "mesh_middleres_OrbicularisOris.obj")
    mm = coords.to_mm_zup(scene_xyz, 0.962)
    _, faces = coords.read_obj(EXPORT / "mesh_middleres_OrbicularisOris.obj")
    per_vertex = np.zeros(len(mm))
    for f in faces:
        for i in range(1, len(f) - 1):
            tri = (f[0], f[i], f[i + 1])
            area = 0.5 * np.linalg.norm(np.cross(mm[tri[1]] - mm[tri[0]], mm[tri[2]] - mm[tri[0]]))
            for v in tri:
                per_vertex[v] += area / 3
    groups = {g["attachment"]: g for g in json.loads((EXPORT / "lip_attachments.json").read_text(encoding="utf-8"))["groups"]}
    expected_area = {"upper_lip_on_skull": ("zAttachment1", 2.339), "lower_lip_on_jaw": ("zAttachment2", 2.526),
                     "left_corner_on_anchor": ("zAttachment9", 0.907), "right_corner_on_anchor": ("zAttachment10", 0.960)}
    for name, (maya, spike) in expected_area.items():
        mean = float(np.mean([per_vertex[v] for v, _ in groups[maya]["vertices"]]))
        assert mean == pytest.approx(spike, abs=6e-4), (name, mean)
        stiffness = by_name[name].stiffness
        assert stiffness.value == pytest.approx(0.1 * mean * 0.67 ** 2, rel=5e-3), name
        assert stiffness.source == "lab_setting" and "area rule" in stiffness.note and "Ziva's" in stiffness.note
    reported = {a["name"]: a for a in result.report["attachments"]}
    assert all(a["kind"] == "spring" and a["source"] == "lab_setting" and a["mean_vertex_area_mm2"] > 0
               for a in reported.values())
    assert result.check.ok and result.check.warnings == []
    assert any(m.startswith("Attachments") and "ziva-soft" in m for m in result.report["missing"])
    assert not any("does NOT recompute" in m for m in result.report["missing"])  # these springs do not follow E
    with pytest.raises(lab.AssetError, match="attachments is 'stiff'"):
        lab.import_asset(EXPORT, tmp_path / "bad", TET, attachment_rule="stiff")
    # the same through the command, and the generator accepts a scene with no hard attachment at all
    cli_out = tmp_path / "cli"
    assert cli.main(["import-asset", str(EXPORT), str(cli_out), "--attachments", "ziva-soft"]) == 0
    assert (cli_out / "scene.json").read_bytes() == (soft_dir / "scene.json").read_bytes()
    from asrp_core import generate
    model = generate.build(soft_dir / "scene.json", EXPORT / "trajectories" / "neutral_to_AA.json")
    assert {g.kind for g in model.groups} == {"spring"} and model.springs and model.feb_text
