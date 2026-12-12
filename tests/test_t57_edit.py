"""T-57 S3, `scene edit` op `set_tet_mesh` (DESIGN 2.4, P2-20) and the creation check of `/2` meshes (P1-13).

The two committed T-49 sample solids are the tissues (a genus-1 mouth, a fold). Expected meshes are the generator's own
output on the surface the capture holds. Names and locations are pinned in E:\\audit\\asrp_t57\\s3\\API_S3.md.
"""

import copy
import json
import shutil
import uuid

import c02_support as c
import pytest
import t45_bundle as t
import t57_store as s

from asrp_core import tetgen


@pytest.fixture(scope="module")
def base(tmp_path_factory):
    root = tmp_path_factory.mktemp("e57")
    b = s.sample_bundle(root / "bundle")
    store = root / "store"
    receipt = t.bundle_import(b, store)
    rows = {o["display_name"]: (i, o) for i, o in s.tissue_rows(store, receipt["revision"])}
    return dict(root=root, bundle=b, store=store, rev=receipt["revision"], mouth=rows["zTissueMouth"],
                fold=rows["zTissueFold"], bone=next(o for o in t.manifest(store, receipt["revision"])["objects"] if o["role"] == "bone"))


class Spy:
    """Counts generator calls in this process (the edit runs in process)."""

    def __init__(self, monkeypatch):
        self.calls, real = [], tetgen.generate

        def spy(*a, **kw):
            self.calls.append(a[3] if len(a) > 3 else kw["cell_mm"])
            return real(*a, **kw)

        monkeypatch.setattr(tetgen, "generate", spy)


def forbid(monkeypatch):
    def boom(*a, **kw):
        raise AssertionError("the generator was called")

    monkeypatch.setattr(tetgen, "generate", boom)


def blob_of(store, revision, name):
    obj = next(o for o in t.manifest(store, revision)["objects"] if o["display_name"] == name)
    return obj["preferred_tet"]["blob"]["sha256"]


def fresh(tmp_path):
    """A new store whose cache is empty (tests that count generator calls must not meet a cached mesh)."""
    b = s.sample_bundle(tmp_path / "bundle")
    store = tmp_path / "store"
    receipt = t.bundle_import(b, store)
    rows = {o["display_name"]: (i, o) for i, o in s.tissue_rows(store, receipt["revision"])}
    return dict(bundle=b, store=store, rev=receipt["revision"], mouth=rows["zTissueMouth"], fold=rows["zTissueFold"])


def test_off_on_off_returns_the_original_mesh_and_leaves_the_other_tissue_alone(tmp_path, monkeypatch):
    base = fresh(tmp_path)
    store, r0 = base["store"], base["rev"]
    (i, mouth) = base["mouth"]
    rows, faces = base["bundle"].shapes["zGeoMouth"]
    models = {m["id"]: m["model"] for m in c.ok(t.inspect(store, r0))["materials"]}
    assert "neo-Hookean" not in models.values(), "the capture's tissues are StVK: the op must not need the neo-Hookean path"
    spy = Spy(monkeypatch)

    on = c.ok(s.set_split(store, r0, mouth["id"], True))
    assert set(on) == {"event_id", "parent_revision", "revision", "store_id", "warnings", "tet_meshes"}, on
    assert on["parent_revision"] == r0 and on["revision"] != r0
    [entry] = on["tet_meshes"]
    assert (entry["object_id"], entry["source"], entry["split_openings"], entry["from_cache"]) == (
        mouth["id"], "object/zGeoMouth", True, False)
    assert len(spy.calls) == 1 and spy.calls[0] == s.TET_SIZE * s.SCALE
    m1 = t.manifest(store, on["revision"])
    o1 = m1["objects"][i]
    assert o1["fields"]["split_openings"]["value"] is True and "asrp_setting" in o1["fields"]["split_openings"]["handling"]
    doc, raw = s.document(store, o1)
    want = s.expected_mesh(rows, faces, s.TET_SIZE, True)
    for key in ("nodes", "tets", "own_tet", "own_bary", "tip_tets"):
        assert (getattr(doc, key) == getattr(want, key)).all(), key
    assert len(doc.tip_tets) > 0 and raw["params"]["split_openings"] is True
    assert any(o["pairs"] > o["welded_pairs"] for o in raw["openings"]), "something was found and split"
    assert o1["preferred_tet"]["content_sha256"] == raw["content_sha256"]
    assert m1["objects"][base["fold"][0]] == t.manifest(store, r0)["objects"][base["fold"][0]], "the other tissue is untouched"

    calls_before = len(spy.calls)
    off = c.ok(s.set_split(store, on["revision"], mouth["id"], False))
    assert off["tet_meshes"][0]["from_cache"] is True and len(spy.calls) == calls_before, "the welded mesh is in the cache"
    assert blob_of(store, off["revision"], "zTissueMouth") == blob_of(store, r0, "zTissueMouth"), "off, on, off: the original blob"
    assert t.manifest(store, off["revision"])["objects"][i]["fields"]["split_openings"]["value"] is False


def test_a_fold_has_nothing_to_split_and_the_switch_still_works(base):
    store, r0 = base["store"], base["rev"]
    out = c.ok(s.set_split(store, r0, base["fold"][1]["id"], True))
    obj = t.manifest(store, out["revision"])["objects"][base["fold"][0]]
    doc, raw = s.document(store, obj)
    assert raw["params"]["split_openings"] is True and len(doc.tip_tets) == 0
    assert not any(o["pairs"] > o["welded_pairs"] for o in raw["openings"])


def test_the_progress_of_an_edit_uses_the_import_format_with_one_tissue(tmp_path):
    base = fresh(tmp_path)
    proc, events = s.child(tmp_path, s.SPY, "scene", "edit", base["rev"], "--store", base["store"], "--patch",
                           _patch(tmp_path, [{"op": "set_tet_mesh", "id": base["mouth"][1]["id"], "split_openings": True}]))
    receipt = c.ok(proc)
    assert receipt["tet_meshes"][0]["from_cache"] is False and len(s.calls(events)) == 1
    lines = s.progress_lines(proc.stderr)
    assert lines and {(k, n, source) for k, n, source, _ in lines} == {(1, 1, "object/zGeoMouth")}
    s.assert_progress(proc.stderr, receipt)


def _patch(folder, ops):
    path = folder / "p.json"
    path.write_text(json.dumps({"format": "asrp-scene-patch/1", "ops": ops}), encoding="utf-8")
    return path


def test_the_scene_summary_shows_the_switch_and_the_cell_size(base):
    view = c.ok(t.inspect(base["store"], base["rev"]))
    by = {o["display_name"]: o for o in view["objects"]}
    for name in ("zTissueMouth", "zTissueFold"):
        assert by[name]["tet_mesh"] == {"split_openings": False, "cell_mm": s.TET_SIZE * s.SCALE}, by[name]
    assert "tet_mesh" not in by["zBone1"]
    on = c.ok(s.set_split(base["store"], base["rev"], base["mouth"][1]["id"], True))
    shown = {o["display_name"]: o for o in c.ok(t.inspect(base["store"], on["revision"]))["objects"]}
    assert shown["zTissueMouth"]["tet_mesh"]["split_openings"] is True and shown["zTissueFold"]["tet_mesh"]["split_openings"] is False


# --- refusals ----------------------------------------------------------------------------------------------------------


def untouched(base, monkeypatch, ops, code="invalid"):
    """Run `ops` against the base revision with a generator that fails the test if called; the tree must not change."""
    forbid(monkeypatch)
    before = s.tree_digest(base["store"])
    err = c.error(s.edit(base["store"], base["rev"], ops))
    assert err["code"] == code, err
    assert s.tree_digest(base["store"]) == before
    return err


def test_a_target_that_is_not_a_tissue_is_refused(base, monkeypatch):
    err = untouched(base, monkeypatch, [{"op": "set_tet_mesh", "id": base["bone"]["id"], "split_openings": True}])
    assert err["at"] == "patch.ops[0].id"


def test_an_unknown_id_is_refused(base, monkeypatch):
    err = untouched(base, monkeypatch, [{"op": "rename", "id": base["mouth"][1]["id"], "display_name": "ok"},
                                        {"op": "set_tet_mesh", "id": "00000000-0000-4000-8000-000000000000", "split_openings": True}])
    assert err["at"] == "patch.ops[1].id"


@pytest.mark.parametrize("value", [0, 1, "true", None, [True], 1.0])
def test_a_switch_that_is_not_a_boolean_is_refused(base, monkeypatch, value):
    err = untouched(base, monkeypatch, [{"op": "set_tet_mesh", "id": base["mouth"][1]["id"], "split_openings": value}])
    assert err["at"] == "patch.ops[0].split_openings"


@pytest.mark.parametrize("op", [{"op": "set_tet_mesh", "id": "X"}, {"op": "set_tet_mesh", "split_openings": True},
                                {"op": "set_tet_mesh", "id": "X", "split_openings": True, "cell_mm": 5.0}])
def test_the_op_takes_exactly_its_keys(base, monkeypatch, op):
    op = {k: (base["mouth"][1]["id"] if v == "X" else v) for k, v in op.items()}
    assert untouched(base, monkeypatch, [op])["at"] == "patch.ops[0]"


def test_a_tissue_without_tet_size_is_refused_whatever_else_it_has(base, monkeypatch):
    def strip(m):
        o = m["objects"][base["mouth"][0]]
        for key in ("tet_size_mm", "split_openings"):
            o["fields"].pop(key, None)
        o["preferred_tet"] = None

    r = s.make_revision(base["store"], base["rev"], strip)
    forbid(monkeypatch)
    before = s.tree_digest(base["store"])
    err = c.error(s.set_split(base["store"], r, base["mouth"][1]["id"], True))
    assert err["code"] == "invalid" and err["at"] == "patch.ops[0].id" and s.tree_digest(base["store"]) == before


def test_a_failed_check_is_invalid_with_the_object_and_the_check_and_nothing_is_published(tmp_path, monkeypatch):
    base = fresh(tmp_path)

    def fail(*a, **kw):
        raise tetgen.GenerationError("min_volume", "forced by the test")

    monkeypatch.setattr(tetgen, "generate", fail)
    before = s.tree_digest(base["store"])
    err = c.error(s.set_split(base["store"], base["rev"], base["mouth"][1]["id"], True))
    assert err["code"] == "invalid" and err["at"] == "patch.ops[0].id", err
    assert (err["actual"]["object_id"], err["actual"]["check"]) == (base["mouth"][1]["id"], "min_volume")
    assert s.tree_digest(base["store"]) == before


def test_ctrl_c_during_an_edit_exits_2_and_publishes_nothing(tmp_path):
    base = fresh(tmp_path)
    before = s.tree_digest(base["store"])
    proc, events = s.child(tmp_path, s.cancel_at("elements"), "scene", "edit", base["rev"], "--store", base["store"], "--patch",
                           _patch(tmp_path, [{"op": "set_tet_mesh", "id": base["mouth"][1]["id"], "split_openings": True}]))
    assert c.error(proc, 2)["code"] == "cancelled" and [e for e in events if e["event"] == "interrupt"]
    assert s.tree_digest(base["store"]) == before


# --- the creation check of a generated mesh (P1-13) ----------------------------------------------------------------------


@pytest.fixture(scope="module")
def split_rev(base):
    return c.ok(s.set_split(base["store"], base["rev"], base["mouth"][1]["id"], True))["revision"]


def rename(base, revision):
    return s.edit(base["store"], revision, [{"op": "rename", "id": base["mouth"][1]["id"], "display_name": "renamed"}])


def test_the_control_edit_of_a_consistent_revision_passes(base, split_rev):
    assert c.ok(rename(base, split_rev))["revision"] != split_rev
    assert c.ok(rename(base, base["rev"]))["revision"] != base["rev"]


def drop(name):
    return lambda m, i: m["objects"][i]["fields"].pop(name)


def cases(base):
    mouth_i, fold_i = base["mouth"][0], base["fold"][0]
    bone_i = next(i for i, o in enumerate(t.manifest(base["store"], base["rev"])["objects"]) if o["role"] == "bone")

    def swap(m, _):
        a, b = m["objects"][mouth_i], m["objects"][fold_i]
        a["preferred_tet"], b["preferred_tet"] = b["preferred_tet"], a["preferred_tet"]

    def give_the_bone_a_switch(m, _):
        m["objects"][bone_i]["fields"]["split_openings"] = copy.deepcopy(m["objects"][mouth_i]["fields"]["split_openings"])

    def no_mesh(m, i):
        m["objects"][i]["preferred_tet"] = None

    def double_cell(m, i):
        m["objects"][i]["fields"]["tet_size_mm"]["value"] *= 2

    def flip_switch(m, i):
        f = m["objects"][i]["fields"]["split_openings"]
        f["value"] = not f["value"]

    return [
        ("a generated mesh without the switch", mouth_i, drop("split_openings"), f"scene.json#/objects/{mouth_i}/fields/split_openings"),
        ("a generated mesh without the cell size", mouth_i, drop("tet_size_mm"), f"scene.json#/objects/{mouth_i}/fields/tet_size_mm"),
        ("a switch without a mesh", mouth_i, no_mesh, f"scene.json#/objects/{mouth_i}/preferred_tet"),
        ("a switch on a bone", bone_i, give_the_bone_a_switch, f"scene.json#/objects/{bone_i}/fields/split_openings"),
        ("a cell size the mesh was not made with", mouth_i, double_cell, f"scene.json#/objects/{mouth_i}/preferred_tet"),
        ("a switch the mesh was not made with", mouth_i, flip_switch, f"scene.json#/objects/{mouth_i}/preferred_tet"),
        ("another tissue's mesh", mouth_i, swap, f"scene.json#/objects/{min(mouth_i, fold_i)}/preferred_tet"),  # both wrong: the first is reported
    ]


@pytest.mark.parametrize("index", range(7))
def test_a_revision_whose_mesh_disagrees_with_the_object_is_refused_at_creation(base, split_rev, monkeypatch, index):
    label, obj_index, change, at = cases(base)[index]
    revision = s.make_revision(base["store"], split_rev if index != 5 else base["rev"], lambda m: change(m, obj_index))
    forbid(monkeypatch)
    before = s.tree_digest(base["store"])
    err = c.error(rename(base, revision))
    assert (err["code"], err["at"]) == ("invalid", at), (label, err)
    assert s.tree_digest(base["store"]) == before
    # reading the published (hand-made) revision stays an integrity read: the disagreement is for creation and for the build
    assert c.cli_in_process("scene", "inspect", revision, "--store", base["store"]).returncode in (0, 1)


def test_a_store_replaced_while_the_edit_generates_is_refused_and_neither_store_is_written(tmp_path, monkeypatch):
    """The edit began on one store (no --expect-store-id given); another store with the same revision is put at the path before the
    publish. S6 (P1-19): the publish holds on to the identity read at the start."""
    mine = fresh(tmp_path / "a")
    other = tmp_path / "other"
    shutil.copytree(mine["store"], other)
    identity = json.loads((other / "store.json").read_text(encoding="utf-8"))
    (other / "store.json").write_bytes(c.canonical(dict(identity, store_id=str(uuid.uuid4()))))
    assert (other / "store.json").read_bytes() != (mine["store"] / "store.json").read_bytes()
    before_mine, before_other = s.tree_digest(mine["store"]), s.tree_digest(other)
    real, done, moved = tetgen.generate, [], tmp_path / "moved"

    def spy(*a, **kw):
        out = real(*a, **kw)
        if not done:
            done.append(1)
            mine["store"].rename(moved)
            shutil.copytree(other, mine["store"])
        return out

    monkeypatch.setattr(tetgen, "generate", spy)
    err = c.error(s.set_split(mine["store"], mine["rev"], mine["mouth"][1]["id"], True, tmp_path=tmp_path))
    assert done and err["code"] == "store_mismatch", err
    assert s.tree_digest(moved) == before_mine and s.tree_digest(mine["store"]) == before_other


def test_a_switch_already_at_its_value_generates_nothing_and_records_an_event(tmp_path, monkeypatch):
    """store-and-results-interface, set_tet_mesh: the same value is an edit like any same-value edit: no generation, the same
    revision, a new event, no mesh swapped."""
    base = fresh(tmp_path)
    store, r0 = base["store"], base["rev"]
    before = t.manifest(store, r0)
    events = sorted(p.name for p in (store / "history").iterdir())
    forbid(monkeypatch)
    out = c.ok(s.set_split(store, r0, base["mouth"][1]["id"], False))
    assert out["revision"] == r0 and out["tet_meshes"] == [], out
    assert t.manifest(store, r0) == before
    assert len(sorted(p.name for p in (store / "history").iterdir())) == len(events) + 1


def test_a_store_busy_at_the_publish_after_generation_is_refused_and_nothing_is_written(tmp_path, monkeypatch):
    """store_busy: another writer holds the lock when the generated mesh is to be published; the generation is dropped."""
    import msvcrt

    base = fresh(tmp_path)
    store = base["store"]
    before = s.tree_digest(store)
    real, held = tetgen.generate, []

    def spy(*a, **kw):
        out = real(*a, **kw)
        if not held:
            stream = (store / ".writer.lock").open("a+b")
            stream.seek(0)
            msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
            held.append(stream)
        return out

    monkeypatch.setattr(tetgen, "generate", spy)
    try:
        err = c.error(s.set_split(store, base["rev"], base["mouth"][1]["id"], True, tmp_path=tmp_path))
    finally:
        for stream in held:
            stream.seek(0)
            msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
            stream.close()
    assert held and err["code"] == "store_busy", err
    assert s.tree_digest(store) == before
