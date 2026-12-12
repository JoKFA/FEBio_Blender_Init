"""T-57 S3, `import-bundle` generates every soft tissue's mesh (acceptance 1 through the CLI, 3), refuses without writing, and
recovers from a damaged cache (DESIGN section 8, P1-18 and P1-19). Names are pinned in E:\\audit\\asrp_t57\\s3\\API_S3.md.

The tissues are the two committed T-49 sample solids (a genus-1 mouth with six touching pairs and a fold) written as a
capture; the expected meshes are the generator's own output on the surface the capture holds (cell = tetSize * 0.962),
never the importer's output. A test that patches the generator runs the CLI in a child process that does the patching.
"""

import shutil

import c02_support as c
import pytest
import t45_bundle as t
import t57_store as s

from asrp_core import tetgen, tetmesh

CELL = s.TET_SIZE * s.SCALE


def run_import(tmp, bundle, store, snippet=s.SPY, *more, name="child"):
    return s.child(tmp, snippet, "import-bundle", bundle.root, "--store", store, *more, name=name)


def tissues(store, revision):
    return {o["display_name"]: o for _, o in s.tissue_rows(store, revision)}


@pytest.fixture(scope="module")
def world(tmp_path_factory):
    """One default import (the spy counts the generator calls): bundle, store, receipt, stderr, calls."""
    root = tmp_path_factory.mktemp("w57")
    b = s.sample_bundle(root / "bundle")
    store = root / "store"
    proc, events = run_import(root, b, store)
    receipt = c.imported(proc)
    return dict(root=root, bundle=b, store=store, receipt=receipt, stderr=proc.stderr, events=events)


def test_the_default_import_publishes_welded_generated_meshes(world):
    b, store, receipt = world["bundle"], world["store"], world["receipt"]
    revision = receipt["revision"]
    assert [e["source"] for e in receipt["tet_meshes"]] == ["object/zGeoFold", "object/zGeoMouth"], "manifest order"
    got = tissues(store, revision)
    assert set(got) == {"zTissueMouth", "zTissueFold"}
    ids = t.manifest(store, revision)["source_to_id"]
    for entry in receipt["tet_meshes"]:
        assert set(entry) == {"object_id", "source", "content_sha256", "tets", "split_openings", "from_cache"}, entry
        assert ids[entry["source"]] == entry["object_id"]
        assert (entry["split_openings"], entry["from_cache"]) == (False, False)
    for geo, name in (("zGeoMouth", "zTissueMouth"), ("zGeoFold", "zTissueFold")):
        obj = got[name]
        rows, faces = b.shapes[geo]
        # the switch and the cell size are scene fields with the setting's handling
        assert obj["fields"]["split_openings"]["value"] is False
        assert obj["fields"]["split_openings"]["handling"] == ["asrp_setting"], obj["fields"]["split_openings"]
        assert s.field(obj, "tet_size_mm") == s.TET_SIZE * s.SCALE, "tetSize * 0.962, bit for bit"
        assert obj["fields"]["tet_size_mm"]["source"], "the field names where it came from"
        # the published document is the generator's, welded, on this very surface
        doc, raw = s.document(store, obj)
        want = s.expected_mesh(rows, faces, s.TET_SIZE, False)
        for key in ("nodes", "tets", "own_tet", "own_bary", "tip_tets"):
            assert (getattr(doc, key) == getattr(want, key)).all() and getattr(doc, key).shape == getattr(want, key).shape, key
        assert len(doc.tip_tets) == 0 and len(doc.tets) > 50
        assert obj["preferred_tet"]["blob"]["format"] == "asrp-tetmesh/2"
        assert obj["preferred_tet"]["content_sha256"] == raw["content_sha256"] == want_content(want)
        assert raw["params"]["cell_mm"] == s.field(obj, "tet_size_mm") and raw["params"]["split_openings"] is False
        assert raw["source"]["surface_reference_sha256"] == t.reference_sha256(rows, faces)
        surface = next(x for x in t.manifest(store, revision)["surfaces"] if x["id"] == obj["surface_id"])
        assert surface["reference_sha256"] == raw["source"]["surface_reference_sha256"]
        entry = next(e for e in receipt["tet_meshes"] if e["object_id"] == obj["id"])
        assert (entry["content_sha256"], entry["tets"]) == (raw["content_sha256"], len(doc.tets))
    # everything else is untouched: the bone has no mesh and no tissue fields
    bone = next(o for o in t.manifest(store, revision)["objects"] if o["role"] == "bone")
    assert bone["preferred_tet"] is None and "split_openings" not in bone["fields"]


def want_content(mesh) -> str:
    return tetmesh.content_sha256(mesh.nodes, mesh.tets)


def test_the_generator_is_called_once_per_tissue_with_the_cell_and_the_welded_switch(world):
    calls = s.calls(world["events"])
    assert len(calls) == 2
    assert [(x["cell"], x["split"]) for x in calls] == [(CELL, False), (CELL, False)]


def test_progress_lines_follow_the_pinned_protocol(world):
    s.assert_progress(world["stderr"], world["receipt"])
    assert world["stderr"].count("done, ") == 2


def test_the_cache_holds_one_entry_per_mesh_and_is_written_with_the_publish(world):
    store, receipt = world["store"], world["receipt"]
    entries = s.cache_files(store)
    assert len(entries) == 2
    by_blob = {}
    for key, entry in entries.items():
        assert set(entry) == {"format", "key", "blob"} and entry["format"] == "asrp-tetmesh-cache/1", entry
        assert set(entry["key"]) == {"cell_mm", "generator", "split_openings", "surface_reference_sha256"}
        assert key == tetmesh.generated_key_sha256(entry["key"]["cell_mm"], entry["key"]["generator"],
                                                   entry["key"]["split_openings"], entry["key"]["surface_reference_sha256"])
        assert (store / "blobs" / entry["blob"]).is_file()
        assert (store / "cache" / "tetmesh" / f"{key}.json").read_bytes() == c.canonical(entry), "canonical bytes"
        by_blob[entry["blob"]] = entry
    published = {o["preferred_tet"]["blob"]["sha256"] for o in tissues(store, receipt["revision"]).values()}
    assert published == set(by_blob)


def test_reimporting_into_the_same_store_generates_nothing(world, tmp_path):
    proc, events = run_import(tmp_path, world["bundle"], world["store"])
    again = c.imported(proc)
    assert s.calls(events) == [], "every mesh comes from the cache"
    assert all(e["from_cache"] for e in again["tet_meshes"])
    s.assert_progress(proc.stderr, again)
    assert "(cache)" in proc.stderr
    before = {o["display_name"]: o["preferred_tet"]["blob"]["sha256"] for o in tissues(world["store"], world["receipt"]["revision"]).values()}
    after = {o["display_name"]: o["preferred_tet"]["blob"]["sha256"] for o in tissues(world["store"], again["revision"]).values()}
    assert before == after and again["revision"] != world["receipt"]["revision"], "same blobs, a new revision"
    assert len(s.cache_files(world["store"])) == 2


def test_two_fresh_stores_publish_the_same_blobs(world, tmp_path):
    other = tmp_path / "store"
    proc, _ = run_import(tmp_path, world["bundle"], other)
    receipt = c.imported(proc)
    assert receipt["store_id"] != world["receipt"]["store_id"]
    first = {n: o["preferred_tet"]["blob"]["sha256"] for n, o in tissues(world["store"], world["receipt"]["revision"]).items()}
    second = {n: o["preferred_tet"]["blob"]["sha256"] for n, o in tissues(other, receipt["revision"]).items()}
    assert first == second, "the generator is deterministic and the cache key does not depend on the store"


# --- refusals: the store tree is unchanged ------------------------------------------------------------------------------


def without_tet_size(bundle, *geos):
    for geo in geos:
        body = bundle.geos[geo]["body"]
        bundle.edit("ziva_attributes.json", lambda v, body=body: v[f"zTet_{body}"]["attributes"].pop("tetSize"))


@pytest.mark.parametrize("target", ["fresh", "populated"])
def test_a_missing_tet_size_is_one_refusal_listing_every_tissue_and_nothing_is_generated(world, tmp_path, target):
    b = s.sample_bundle(tmp_path / "bundle")
    without_tet_size(b, "zGeoMouth", "zGeoFold")
    store = tmp_path / "store"
    if target == "populated":
        shutil.copytree(world["store"], store)
    before = s.tree_digest(store) if store.exists() else None
    proc, events = run_import(tmp_path, b, store, s.FORBID)
    err = c.error(proc)
    assert err["code"] == "missing" and err["at"], err
    assert sorted(x["source"] for x in err["actual"]) == ["object/zGeoFold", "object/zGeoMouth"], "every tissue, one error"
    assert {x["mesh"] for x in err["actual"]} == {"zTissueMouth", "zTissueFold"}
    assert s.calls(events) == [], "Q7: the check comes before any generation"
    assert proc.stderr.count("\n") == 1, "no progress line before the refusal"
    if before is None:
        assert not store.exists(), "a refused import into a new path creates nothing"
    else:
        assert s.tree_digest(store) == before


def test_only_the_tissues_without_tet_size_are_listed(tmp_path):
    b = s.sample_bundle(tmp_path / "bundle")
    without_tet_size(b, "zGeoFold")
    proc, events = run_import(tmp_path, b, tmp_path / "store", s.FORBID)
    err = c.error(proc)
    assert err["code"] == "missing" and [x["source"] for x in err["actual"]] == ["object/zGeoFold"]
    assert s.calls(events) == []


def test_a_tissue_without_a_body_needs_no_tet_size(tmp_path):
    """The bodyless tissue-mode geo is imported as reference_only: no mesh, no tetSize required."""
    b = s.sample_bundle(tmp_path / "bundle", tissues=("fold",))
    b.geo("zGeoRef", "tissue", None, z=9, tet=None)
    b.write()
    proc, events = run_import(tmp_path, b, tmp_path / "store")
    receipt = c.imported(proc)
    assert [e["source"] for e in receipt["tet_meshes"]] == ["object/zGeoFold"] and len(s.calls(events)) == 1


def test_a_failed_check_is_invalid_and_names_the_source_the_mesh_and_the_check(world, tmp_path):
    store = tmp_path / "store"
    shutil.copytree(world["store"], store)
    b = s.sample_bundle(tmp_path / "bundle", tet=11.4)  # a different key: the cache cannot answer
    before = s.tree_digest(store)
    forced = """
def forced(*a, **kw):
    log(event="generate")
    raise tetgen.GenerationError("positive_volume", "forced by the test")


tetgen.generate = forced
"""
    proc, _ = run_import(tmp_path, b, store, forced)
    err = c.error(proc)
    assert err["code"] == "invalid" and err["at"]
    assert (err["actual"]["source"], err["actual"]["mesh"], err["actual"]["check"]) == (
        "object/zGeoFold", "zTissueFold", "positive_volume"), err  # the first tissue in manifest order
    assert s.tree_digest(store) == before


def test_a_real_generator_refusal_reaches_the_user_unchanged(tmp_path):
    """A cell far too small is refused by the generator itself (`size_limit`); nothing is written."""
    b = s.sample_bundle(tmp_path / "bundle", tet=0.05, tissues=("mouth",))
    store = tmp_path / "store"
    proc, _ = run_import(tmp_path, b, store)
    err = c.error(proc)
    assert err["code"] == "invalid" and err["actual"]["check"] == "size_limit" and err["actual"]["source"] == "object/zGeoMouth"
    assert not store.exists()


@pytest.mark.parametrize("step", ["elements", "checks"])
def test_ctrl_c_during_generation_exits_2_cancelled_and_writes_nothing(world, tmp_path, step):
    store = tmp_path / "store"
    shutil.copytree(world["store"], store)
    b = s.sample_bundle(tmp_path / "bundle", tet=11.4)
    before = s.tree_digest(store)
    proc, events = run_import(tmp_path, b, store, s.cancel_at(step))
    err = c.error(proc, 2)
    assert err["code"] == "cancelled"
    assert [e for e in events if e["event"] == "interrupt"], "the interrupt really happened inside the generator"
    assert s.tree_digest(store) == before, "zero writes"


def test_a_cancelled_import_into_a_new_path_leaves_no_store(tmp_path):
    b = s.sample_bundle(tmp_path / "bundle")
    store = tmp_path / "store"
    proc, _ = run_import(tmp_path, b, store, s.cancel_at("elements"))
    assert c.error(proc, 2)["code"] == "cancelled" and not store.exists()


# --- cache recovery (P1-18) ---------------------------------------------------------------------------------------------


def copy_world(world, tmp_path):
    store = tmp_path / "store"
    shutil.copytree(world["store"], store)
    return store


def mouth_key(world):
    ref = t.reference_sha256(*world["bundle"].shapes["zGeoMouth"])
    return next((k, e) for k, e in s.cache_files(world["store"]).items() if e["key"]["surface_reference_sha256"] == ref)


def test_an_index_entry_whose_blob_is_gone_is_regenerated_checked_and_restored(world, tmp_path):
    store = copy_world(world, tmp_path)
    key, entry = mouth_key(world)
    blob = store / "blobs" / entry["blob"]
    original = blob.read_bytes()
    blob.unlink()
    proc, events = run_import(tmp_path, world["bundle"], store)
    receipt = c.imported(proc)
    assert blob.read_bytes() == original, "restored, byte for byte"
    assert len(s.calls(events)) == 1, "only the mouth is generated again"
    by = {e["source"]: e for e in receipt["tet_meshes"]}
    assert (by["object/zGeoMouth"]["from_cache"], by["object/zGeoFold"]["from_cache"]) == (False, True)
    s.assert_progress(proc.stderr, receipt)


def test_a_blob_with_the_wrong_bytes_is_never_overwritten(world, tmp_path):
    store = copy_world(world, tmp_path)
    key, entry = mouth_key(world)
    blob = store / "blobs" / entry["blob"]
    blob.write_bytes(b"not the mesh")
    before = s.tree_digest(store)
    proc, events = run_import(tmp_path, world["bundle"], store)
    err = c.error(proc)
    assert err["code"] == "digest_mismatch" and err["at"], err
    assert blob.read_bytes() == b"not the mesh" and s.tree_digest(store) == before


@pytest.mark.parametrize("damage", [b"{broken", b'{"format":"other/1","key":{},"blob":"00"}', b'{"x":1e400}'])  # the last parses (to inf) but is no canonical text
def test_a_damaged_index_entry_is_rebuilt_by_regenerating(world, tmp_path, damage):
    store = copy_world(world, tmp_path)
    key, entry = mouth_key(world)
    path = store / "cache" / "tetmesh" / f"{key}.json"
    good = path.read_bytes()
    path.write_bytes(damage)
    proc, events = run_import(tmp_path, world["bundle"], store)
    receipt = c.imported(proc)
    assert len(s.calls(events)) == 1 and path.read_bytes() == good, "the entry is rewritten, byte for byte"
    assert {e["source"]: e["from_cache"] for e in receipt["tet_meshes"]} == {"object/zGeoMouth": False, "object/zGeoFold": True}


def test_an_entry_pointing_at_another_mesh_is_a_digest_mismatch(world, tmp_path):
    store = copy_world(world, tmp_path)
    key, entry = mouth_key(world)
    other = next(e for k, e in s.cache_files(store).items() if k != key)
    path = store / "cache" / "tetmesh" / f"{key}.json"
    path.write_bytes(c.canonical(dict(entry, blob=other["blob"])))
    before = s.tree_digest(store)
    proc, _ = run_import(tmp_path, world["bundle"], store)
    assert c.error(proc)["code"] == "digest_mismatch" and s.tree_digest(store) == before


def test_a_store_without_its_cache_regenerates_the_same_meshes_and_the_same_entries(world, tmp_path):
    store = copy_world(world, tmp_path)
    before = s.cache_files(store)
    shutil.rmtree(store / "cache")
    blobs = {p.name for p in (store / "blobs").iterdir()}
    proc, events = run_import(tmp_path, world["bundle"], store)
    receipt = c.imported(proc)
    assert len(s.calls(events)) == 2 and not any(e["from_cache"] for e in receipt["tet_meshes"])
    assert s.cache_files(store) == before and {p.name for p in (store / "blobs").iterdir()} == blobs, "deterministic"


# --- faults in the publish phase (P1-19) --------------------------------------------------------------------------------


def import_with(tmp_path, bundle, store, snippet, name):
    return run_import(tmp_path, bundle, store, snippet, name=name)


@pytest.mark.parametrize("seam,when", [("revision_store._install_scene", "before"), ("revision_store._install_scene", "after"),
                                       ("revision_store._install_event", "after")])
def test_a_fault_inside_the_publish_leaves_a_readable_store_and_the_import_can_be_repeated(world, tmp_path, seam, when):
    store = tmp_path / "store"
    proc, events = import_with(tmp_path, world["bundle"], store, s.fault(seam, when), "fault")
    assert [e for e in events if e["event"] == "fault"], "the seam exists and was reached"
    err = c.error(proc)
    assert err["code"] and err["code"] != "usage", err
    revisions = s.assert_store_consistent(store) if (store / "scenes").is_dir() else []
    expected = {"before": 0, "after": 1}[when]
    assert len(revisions) == expected, (seam, when, revisions)
    events_after = list((store / "history").glob("*.json")) if (store / "history").is_dir() else []
    assert len(events_after) == (1 if seam.endswith("_install_event") else 0)
    again = c.imported(run_import(tmp_path, world["bundle"], store, name="retry")[0])
    s.assert_store_consistent(store)
    assert again["revision"] in {p.name for p in (store / "scenes").iterdir()}


def test_a_failing_cache_write_keeps_the_published_identity_and_says_so(world, tmp_path):
    store = tmp_path / "store"
    proc, events = import_with(tmp_path, world["bundle"], store, s.fault("scene_tet.write_cache_entry", "before"), "fault")
    receipt = c.ok(proc)
    assert [e for e in events if e["event"] == "fault"]
    assert any(w.startswith("tet mesh cache not written") for w in receipt["warnings"]), receipt["warnings"]
    assert receipt["revision"] in s.assert_store_consistent(store)
    assert len(tissues(store, receipt["revision"])) == 2
    # the next import regenerates what the cache lacks and then fills it
    again, events = run_import(tmp_path, world["bundle"], store, name="retry")
    c.imported(again)
    assert len(s.calls(events)) == 2 and len(s.cache_files(store)) == 2


# --- the judges of this file can fail -----------------------------------------------------------------------------------


# --- S6: the publish re-checks what the import read when it began (P1-19) ------------------------------------------------------


def replace_store_after_first_generation(monkeypatch, store, other, away):
    """The store at `store` is moved to `away` and a copy of `other` put in its place once the first mesh is generated."""
    real, done = tetgen.generate, []

    def spy(*a, **kw):
        out = real(*a, **kw)
        if not done:
            done.append(1)
            store.rename(away)
            shutil.copytree(other, store)
        return out

    monkeypatch.setattr(tetgen, "generate", spy)
    return done


def test_a_store_replaced_while_the_import_generates_is_refused_and_neither_store_is_written(world, tmp_path, monkeypatch):
    mine = copy_world(world, tmp_path)
    other = tmp_path / "other"
    other_receipt = t.bundle_import(world["bundle"], other)
    assert other_receipt["store_id"] != world["receipt"]["store_id"]
    newer = s.sample_bundle(tmp_path / "b2", tet=11.4)  # another cell size: the cache misses and the generator runs
    before_mine, before_other = s.tree_digest(mine), s.tree_digest(other)
    done = replace_store_after_first_generation(monkeypatch, mine, other, tmp_path / "moved")
    err = c.error(c.cli_in_process("import-bundle", newer.root, "--store", mine))
    assert done and err["code"] == "store_mismatch", err
    assert s.tree_digest(tmp_path / "moved") == before_mine, "the store the import began on was not touched"
    assert s.tree_digest(mine) == before_other, "the store now at the path was not written (no revision, no event, no cache entry)"


def test_a_same_key_cache_entry_naming_another_blob_is_kept_and_the_receipt_says_so(world, tmp_path, monkeypatch):
    mine = copy_world(world, tmp_path)
    newer = s.sample_bundle(tmp_path / "b2", tet=11.4)
    cell = 11.4 * s.SCALE
    foreign = next(iter(s.cache_files(mine).values()))["blob"]  # a blob that is in the store, and is not these meshes
    real, written, calls = tetgen.generate, {}, []

    def spy(*a, **kw):
        out = real(*a, **kw)
        calls.append(1)
        if len(calls) == 2:  # another process fills the index for both of these meshes once the last one is generated
            for geo in ("zGeoMouth", "zGeoFold"):
                key = dict(cell_mm=cell, generator=tetgen.GENERATOR, split_openings=False,
                           surface_reference_sha256=t.reference_sha256(*newer.shapes[geo]))
                data = c.canonical(dict(format="asrp-tetmesh-cache/1", key=key, blob=foreign))
                path = mine / "cache" / "tetmesh" / f"{tetmesh.generated_key_sha256(*key.values())}.json"
                path.write_bytes(data)
                written[path] = data
        return out

    monkeypatch.setattr(tetgen, "generate", spy)
    receipt = c.imported(c.cli_in_process("import-bundle", newer.root, "--store", mine))
    assert len(written) == 2 and all(p.read_bytes() == d for p, d in written.items()), "the entries were not replaced"
    assert any(w.startswith("tet mesh cache not written") for w in receipt["warnings"]), receipt["warnings"]
    published = {o["preferred_tet"]["blob"]["sha256"] for o in tissues(mine, receipt["revision"]).values()}
    assert foreign not in published and len(published) == 2, "the revision is published with the meshes this import generated"
