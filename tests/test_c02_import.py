"""C02 / T-44 ticket 001: `asrp scene import-v1 <folder-or-scene.json> --store S` puts an old (v1) scene into a
store with an identity, verbatim, and refuses what it must refuse.

Spec: .local/scratch/t44/spec.md sections 1-2 (byte boundary, store layout, manifest, entity rows, strict JSON,
path rules, command, exit codes and the error object, the event) and section 8 (the independent judge and the
constants pinned on tests/fixtures/s1).

Where expected values come from: the constants the spec pins (section 8), recomputed here from the fixture's bytes
with hashlib/json/struct (tests/c02_support.py, which imports nothing of asrp_core), or bytes of inputs these tests
build themselves. Never the product's own output. Every command goes through the real command line as a process.
"""

import json
import os
import shutil
import struct
import subprocess
import sys
import uuid
from pathlib import Path

import pytest
from c02_support import (
    CANONICAL_SAMPLE_HEX,
    CANONICAL_SAMPLE_JSON,
    CANONICAL_SAMPLE_SHA,
    OPAQUE_SKIN,
    REF,
    RFC3339_UTC,
    S1,
    S1_INVENTORY,
    S1_MANIFEST_BYTES,
    S1_REVISION,
    S1_SCENE_BYTES,
    S1_SCENE_SHA,
    S1_TET_BYTES,
    S1_TET_CONTENT_SHA,
    S1_TET_SHA,
    SKIN,
    TET,
    blob,
    canonical,
    check_store,
    cli,
    copy_s1,
    entities,
    error,
    events,
    expected_blobs,
    import_v1,
    imported,
    is_uuid4,
    manifest,
    official_files,
    replace_once,
    sha,
    snapshot,
    strict_loads,
)

JAW_SHA = "65dd665823fd263ee964799198282e63ac7ff602d45047ee0251a8c102180692"  # as scene.json declares it
SKULL_DECL = b'"path": "skull.obj",\n        "sha256": "eeb7b9a8386721044b24dc3ceafca55f7c29bc3599b6ff2f0f326af25b9e4b19"'
S1_ENTITY_IDS = ["tissue.tissue", "bone.skull", "bone.jaw", "driver.jaw_hinge", "attachment.tissue_on_jaw",
                 "attachment.tissue_on_skull"]  # read by hand off tests/fixtures/s1/scene.json, in the spec's group order


def skull_points_at(folder: Path, path: str, sha256: str = JAW_SHA) -> None:
    """Make the skull bone's mesh reference `path` (as written in JSON) with `sha256`; everything else as in S1."""
    new = f'"path": {json.dumps(path)},\n        "sha256": "{sha256}"'.encode()
    replace_once(folder / "scene.json", SKULL_DECL, new)


def published(store: Path, out: dict, folder: Path, inventory: dict) -> dict:
    """Check one successful import against independent bytes: the version, every blob, the event."""
    want = manifest(folder, inventory)
    state = check_store(store)
    assert out["revision"] == sha(want), "the revision is not the sha256 of the independently built manifest"
    assert (store / "scenes" / out["revision"] / "scene.json").read_bytes() == want
    for h, data in expected_blobs(folder, inventory).items():
        assert (store / "blobs" / h).read_bytes() == data, f"blob {h} is not the source file's bytes"
    assert state["store_id"] == out["store_id"]
    e = state["events"][out["event_id"]]
    assert e["action"] == "import_v1" and e["parent_revision"] is None and e["revision"] == out["revision"]
    assert e["source_json_sha256"] == sha((folder / "scene.json").read_bytes())
    assert e["note"] is None and (e["actor"] is None or isinstance(e["actor"], str))
    assert isinstance(e["source_hint"], str) and e["source_hint"]
    assert RFC3339_UTC.fullmatch(e["time_utc"]), e["time_utc"]
    assert e["warnings"] == out["warnings"] == sorted(out["warnings"])
    return state


@pytest.fixture
def s1_store(tmp_path):
    """A store holding S1, and its snapshot."""
    store = tmp_path / "store"
    out = imported(import_v1(S1, store))
    return store, out


# --- guards: the spec's constants and these tests' own helpers (they pass on any code) ---------------------------


def test_the_spec_constants_are_what_the_fixture_bytes_give():
    """Spec section 8's judge, rerun from the fixture: a wrong constant in the spec fails here, not in the product."""
    scene = (S1 / "scene.json").read_bytes()
    assert (len(scene), sha(scene)) == (S1_SCENE_BYTES, S1_SCENE_SHA)
    m = manifest(S1, S1_INVENTORY)
    assert (len(m), sha(m)) == (S1_MANIFEST_BYTES, S1_REVISION)
    assert [e["id"] for e in json.loads(m)["entities"]] == S1_ENTITY_IDS
    tet = (S1 / "tissue_tet.json").read_bytes()
    assert (len(tet), sha(tet)) == (S1_TET_BYTES, S1_TET_SHA)
    # the tet's internal digest, as asrp-tetmesh/1 defines it: nodes as little-endian float64, then tets as int64
    t = json.loads(tet)
    inner = b"".join(struct.pack("<3d", *n) for n in t["nodes"]) + b"".join(struct.pack("<4q", *k) for k in t["tets"])
    assert sha(inner) == t["content_sha256"] == S1_TET_CONTENT_SHA
    first = [line.split()[1:4] for line in (S1 / "tissue.obj").read_text(encoding="utf-8").splitlines() if line.startswith("v ")][:3]
    assert [[float(x) for x in v] for v in first] == [[0, 0, 0], [5, 0, 0], [10, 0, 0]]
    # one extra space in the declaration gives another R
    spaced = json.loads(m)
    spaced["scene"] = blob(scene + b" ", "scene_declaration", "asrp-scene/1")
    assert sha(canonical(spaced)) != S1_REVISION
    sample = canonical(json.loads(CANONICAL_SAMPLE_JSON))
    assert (sample.hex(), sha(sample)) == (CANONICAL_SAMPLE_HEX, CANONICAL_SAMPLE_SHA)
    assert canonical(1) != canonical(1.0) and canonical(0.0) != canonical(-0.0)


def test_the_helpers_reject_what_they_must(tmp_path):
    """strict_loads, is_uuid4 and check_store on hand-built stores: a good one passes, each broken one fails."""
    for bad in (b'{"a":1,"a":1}', b'{"a":NaN}', b'{"a":1e999}', b'{"a":-Infinity}'):
        with pytest.raises(ValueError):
            strict_loads(bad)
    assert is_uuid4(str(uuid.uuid4())) and not is_uuid4(str(uuid.uuid1())) and not is_uuid4("x")

    store = tmp_path / "s"
    (store / "blobs").mkdir(parents=True)
    (store / "store.json").write_bytes(canonical({"format": "asrp-store/1", "store_id": str(uuid.uuid4())}))
    for h, data in expected_blobs(S1, S1_INVENTORY).items():
        (store / "blobs" / h).write_bytes(data)
    m = manifest(S1, S1_INVENTORY)
    (store / "scenes" / sha(m)).mkdir(parents=True)
    (store / "scenes" / sha(m) / "scene.json").write_bytes(m)
    eid = str(uuid.uuid4())
    event = {"event_id": eid, "action": "import_v1", "parent_revision": None, "revision": sha(m),
             "time_utc": "2026-12-01T00:00:00Z", "actor": None, "note": None, "source_hint": "x",
             "source_json_sha256": S1_SCENE_SHA, "warnings": []}
    (store / "history").mkdir()
    (store / "history" / f"{eid}.json").write_bytes(canonical(event))
    assert set(check_store(store)["revisions"]) == {S1_REVISION}
    assert len(official_files(store)) == 1 + 5 + 1 + 1

    jaw = store / "blobs" / sha((S1 / "jaw.obj").read_bytes())
    good = jaw.read_bytes()
    jaw.write_bytes(good[:-1] + bytes([good[-1] ^ 1]))  # same length, one byte off
    with pytest.raises(AssertionError):
        check_store(store)
    jaw.unlink()  # a version without its whole closure
    with pytest.raises(AssertionError):
        check_store(store)
    jaw.write_bytes(good)
    (store / "jobs").mkdir()  # job records (spec section 7) may sit in the store
    (store / "jobs" / "record.json").write_bytes(b"{}")
    check_store(store)
    (store / "views").mkdir()  # any other top-level entry may not
    with pytest.raises(AssertionError):
        check_store(store)
    (store / "views").rmdir()
    shutil.rmtree(store / "jobs")
    (store / "jobs").write_bytes(b"")  # jobs must be a folder
    with pytest.raises(AssertionError):
        check_store(store)
    (store / "jobs").unlink()
    (store / "scenes" / sha(m) / "view.json").write_bytes(b"{}")  # anything beside the manifest
    with pytest.raises(AssertionError):
        check_store(store)


# --- acceptance 1: import, identity, verbatim bytes ------------------------------------------------------------


def test_import_into_a_missing_an_empty_and_an_existing_store(tmp_path):
    a, b = tmp_path / "a", tmp_path / "b"  # a: does not exist; b: an empty folder
    b.mkdir()
    first = imported(import_v1(S1, a))
    assert first["revision"] == S1_REVISION
    state = published(a, first, S1, S1_INVENTORY)
    assert len((a / "scenes" / S1_REVISION / "scene.json").read_bytes()) == S1_MANIFEST_BYTES
    m = state["revisions"][S1_REVISION]
    assert [e["id"] for e in m["entities"]] == S1_ENTITY_IDS
    assert m["entities"] == entities(json.loads((S1 / "scene.json").read_bytes()))
    assert [f["path"] for f in m["files"]] == ["jaw.obj", "skull.obj", "tissue.obj", "tissue_tet.json"]
    tet = next(f["blob"] for f in m["files"] if f["path"] == "tissue_tet.json")
    assert tet == {"purpose": TET[0], "format": TET[1], "bytes": S1_TET_BYTES, "sha256": S1_TET_SHA}
    # the store holds the closure and nothing else: no view, no weight projection, no copy of trajectory.json
    want = {"store.json", f"scenes/{S1_REVISION}/scene.json", f"history/{first['event_id']}.json"}
    want |= {f"blobs/{h}" for h in expected_blobs(S1, S1_INVENTORY)}
    assert set(official_files(a)) == want

    second = imported(import_v1(S1, b))
    assert second["revision"] == S1_REVISION and second["store_id"] != first["store_id"]  # same R, another U

    again = imported(import_v1(S1 / "scene.json", a))  # an existing store; this time the scene.json path
    assert again["store_id"] == first["store_id"] and again["revision"] == S1_REVISION
    assert again["event_id"] != first["event_id"]  # every success has its own event
    state = published(a, again, S1, S1_INVENTORY)
    assert set(state["events"]) == {first["event_id"], again["event_id"]} and list(state["revisions"]) == [S1_REVISION]
    assert len(official_files(a)) == len(want) + 1  # one more event, no second copy of anything


def test_one_extra_space_in_the_declaration_is_another_revision_and_is_stored_verbatim(tmp_path):
    src = copy_s1(tmp_path / "src")
    (src / "scene.json").write_bytes((S1 / "scene.json").read_bytes() + b" ")
    out = imported(import_v1(src, tmp_path / "store"))
    assert out["revision"] != S1_REVISION
    published(tmp_path / "store", out, src, S1_INVENTORY)


def test_landmark_weights_and_one_obj_shared_by_two_bones(tmp_path):
    """Landmarks bring their weights file (landmark_binding / asrp-skin/1); an OBJ two bones use is listed once;
    skull.obj, now only a source_obj (provenance), is not collected."""
    src = copy_s1(tmp_path / "src")
    skin = {"format": "asrp-skin/1", "units": "mm", "axes": "test", "convention": "column vectors, row by row",
            "mesh": "tissue", "names": ["lm_a", "lm_b"], "rest_world": [[float(i == j) for i in range(4) for j in range(4)]] * 2,
            "bind_pre": [[float(i == j) for i in range(4) for j in range(4)]] * 2,
            "geom": [float(i == j) for i in range(4) for j in range(4)], "weights": [[[0, 0.5], [1, 0.5]]] * 58}
    (src / "skin.json").write_bytes(json.dumps(skin).encode())
    landmarks = {"names": ["lm_a", "lm_b"], "rest_positions_mm": [[0.0, 0.0, 0.0], [1.0, 0.0, 0.0]],
                 "weights": {"path": "skin.json", "sha256": sha((src / "skin.json").read_bytes())}, "note": "test"}
    replace_once(src / "scene.json", b'"landmarks": null', b'"landmarks": ' + json.dumps(landmarks).encode())
    skull_points_at(src, "jaw.obj")
    inventory = {"jaw.obj": REF, "skin.json": SKIN, "tissue.obj": REF, "tissue_tet.json": TET}
    out = imported(import_v1(src, tmp_path / "store"))
    state = published(tmp_path / "store", out, src, inventory)
    assert [f["path"] for f in state["revisions"][out["revision"]]["files"]] == sorted(inventory)


def test_a_landmark_binding_it_does_not_recognise_is_kept_as_opaque(tmp_path):
    src = copy_s1(tmp_path / "src")
    (src / "binding.dat").write_bytes(b"an old binding this version does not read\n")
    landmarks = {"names": ["lm_a"], "rest_positions_mm": [[0.0, 0.0, 0.0]],
                 "weights": {"path": "binding.dat", "sha256": sha((src / "binding.dat").read_bytes())}}
    replace_once(src / "scene.json", b'"landmarks": null', b'"landmarks": ' + json.dumps(landmarks).encode())
    out = imported(import_v1(src, tmp_path / "store"))
    published(tmp_path / "store", out, src, {**S1_INVENTORY, "binding.dat": OPAQUE_SKIN})


def test_windows_separators_become_forward_slashes_in_the_files_table_only(tmp_path):
    src = copy_s1(tmp_path / "src")
    (src / "meshes").mkdir()
    (src / "meshes" / "skull.obj").write_bytes((src / "skull.obj").read_bytes())
    replace_once(src / "scene.json", b'"path": "skull.obj"', b'"path": "meshes\\\\skull.obj"')  # JSON "meshes\\skull.obj"
    out = imported(import_v1(src, tmp_path / "store"))
    inventory = {"jaw.obj": REF, "meshes/skull.obj": REF, "tissue.obj": REF, "tissue_tet.json": TET}
    published(tmp_path / "store", out, src, inventory)  # the declaration blob keeps the backslashes


# --- acceptance 2: strict JSON, canonical numbers, unknown fields --------------------------------------------------


@pytest.mark.parametrize("old, new", [
    (b'"damping": {\n      "value": 0.0', b'"damping": {\n      "value": -0.0'),  # 0.0 and -0.0 are different bytes
    (b'"value": 9.5e-07', b'"value": 9.50e-07'),  # the same float written another way
    (b'"value": 0.02', b'"value": 2e-2'),
], ids=["minus-zero", "mass-spelling", "E-spelling"])
def test_number_spellings_are_kept_byte_for_byte(tmp_path, old, new):
    src = copy_s1(tmp_path / "src")
    replace_once(src / "scene.json", old, new)
    out = imported(import_v1(src, tmp_path / "store"))
    assert out["revision"] != S1_REVISION
    published(tmp_path / "store", out, src, S1_INVENTORY)


STRICT = {
    "duplicate-key": (b'"format_version": "asrp-scene/1",', b'"format_version": "asrp-scene/1",\n  "format_version": "asrp-scene/1",'),
    "duplicate-nested-key": (b'"system": "mm-N-MPa-s",', b'"system": "mm-N-MPa-s",\n    "system": "mm-N-MPa-s",'),
    "duplicate-after-unescape": (b'"name": "tissue",', b'"name": "tissue",\n      "n\\u0061me": "tissue",'),
    "NaN": (b'"damping": {\n      "value": 0.0', b'"damping": {\n      "value": NaN'),
    "Infinity": (b'"damping": {\n      "value": 0.0', b'"damping": {\n      "value": Infinity'),
    "-Infinity": (b'"damping": {\n      "value": 0.0', b'"damping": {\n      "value": -Infinity'),
    "1e999": (b'"damping": {\n      "value": 0.0', b'"damping": {\n      "value": 1e999'),
    "lone-surrogate": (b'"notes": "S1', b'"notes": "\\ud800 S1'),
    "invalid-utf8": (b'"notes": "S1', b'"notes": "\xff S1'),
}


@pytest.mark.parametrize("case", sorted(STRICT))
def test_a_declaration_that_is_not_strict_json_is_refused_and_nothing_is_published(tmp_path, s1_store, case):
    store, _ = s1_store
    before = snapshot(store)
    src = copy_s1(tmp_path / "src")
    replace_once(src / "scene.json", *STRICT[case])
    err = error(import_v1(src, store), 1)
    assert err["code"] == "invalid", err
    assert snapshot(store) == before  # no event, no blob, no version


def test_unknown_v1_fields_are_kept_and_warned_about_by_path(tmp_path):
    src = copy_s1(tmp_path / "src")
    replace_once(src / "scene.json", b'"format_version": "asrp-scene/1",',
                 b'"format_version": "asrp-scene/1",\n  "x_lab_extension": {"kept": [1, 1.0, "\\u5507"]},')
    replace_once(src / "scene.json", b'"name": "tissue",', b'"name": "tissue",\n      "x_tissue_note": "kept",')
    out = imported(import_v1(src, tmp_path / "store"))
    published(tmp_path / "store", out, src, S1_INVENTORY)  # the declaration blob is the file as written
    for field in ("x_lab_extension", "x_tissue_note"):
        assert any(field in w for w in out["warnings"]), (field, out["warnings"])


def test_an_unknown_v1_field_keeps_a_finite_integer_but_refuses_overflow(tmp_path):
    """Ruling 92: strict numbers apply even in extensions that the scene does not interpret."""
    src = copy_s1(tmp_path / "src")
    declaration = src / "scene.json"
    store = tmp_path / "store"
    finite = str(10**300).encode()
    marker = b'"format_version": "asrp-scene/1",'
    replace_once(declaration, marker, marker + b'\n  "x_lab_extension": {"kept": [' + finite + b']},')
    out = imported(import_v1(src, store))
    published(store, out, src, S1_INVENTORY)
    assert any("x_lab_extension" in w for w in out["warnings"]), out

    before = snapshot(store)
    replace_once(declaration, finite, str(10**400).encode())
    err = error(import_v1(src, store), 1)
    assert err["code"] == "invalid", err
    assert snapshot(store) == before


# --- acceptance 3: paths, closure, digests, store identity, usage ------------------------------------------------


def _junction(link: Path, target: Path) -> None:
    if sys.platform == "win32":
        import _winapi
        _winapi.CreateJunction(str(target), str(link))
    else:
        os.symlink(target, link, target_is_directory=True)


def _absolute(src: Path) -> str:
    return str((src / "jaw.obj").resolve())  # a real file with the right bytes: only the path form is wrong


def _reserved(src: Path) -> str:
    (src / "trajectory.json").write_bytes((src / "jaw.obj").read_bytes())  # right bytes under a run's own name
    return "trajectory.json"


def _link_out(src: Path) -> str:
    outside = src.parent / "outside"
    outside.mkdir()
    (outside / "jaw.obj").write_bytes((src / "jaw.obj").read_bytes())
    _junction(src / "linked", outside)
    return "linked/jaw.obj"


def _short_file(src: Path) -> str:
    (src / "longfilename.obj").write_bytes((src / "jaw.obj").read_bytes())
    return "LONGFI~1.OBJ"


def _short_folder(src: Path) -> str:
    (src / "longfoldername").mkdir()
    (src / "longfoldername" / "jaw.obj").write_bytes((src / "jaw.obj").read_bytes())
    return "LONGFO~1/jaw.obj"


def _short_reserved(src: Path) -> str:
    _reserved(src)
    return "TRAJEC~1.JSO"


def _empty_segment(src: Path) -> str:
    (src / "sub").mkdir(exist_ok=True)
    (src / "sub" / "jaw.obj").write_bytes((src / "jaw.obj").read_bytes())
    return "sub//jaw.obj"


def _dotdot(src: Path) -> str:
    (src / "sub").mkdir()
    return "sub/../jaw.obj"  # stays inside the root, and is still refused


PATHS = {
    "absolute": _absolute,
    "drive-relative": lambda src: "C:jaw.obj",
    "unc": lambda src: "//server/share/jaw.obj",
    "unc-backslash": lambda src: "\\\\server\\share\\jaw.obj",
    "dotdot-inside": _dotdot,
    "dotdot-outside": lambda src: "../jaw.obj",
    "device": lambda src: "NUL",
    "device-with-extension": lambda src: "con.obj",
    "alternate-stream": lambda src: "jaw.obj:extra",
    "case-alias": lambda src: "JAW.obj",  # the jaw bone already uses jaw.obj
    "trailing-dot-alias": lambda src: "jaw.obj.",
    "reserved-run-name": _reserved,
    "link-out-of-root": _link_out,
    # 8.3 short names are aliases (where the volume makes them, each of these opens a real file with the right bytes)
    "short-name-file": _short_file,
    "short-name-folder": _short_folder,
    "short-name-of-a-run-name": _short_reserved,
    # a path must already be in normal form: not normalised silently
    "dot-segment": lambda src: "./jaw.obj",
    "dot-segment-backslash": lambda src: ".\\jaw.obj",
    "empty-segment": _empty_segment,
    "empty-segment-backslash": lambda src: _empty_segment(src).replace("/", "\\"),
}


@pytest.mark.parametrize("case", sorted(PATHS))
def test_a_reference_outside_the_rules_is_refused_and_nothing_is_published(tmp_path, s1_store, case):
    store, _ = s1_store
    before = snapshot(store)
    src = copy_s1(tmp_path / "src")
    skull_points_at(src, PATHS[case](src))
    err = error(import_v1(src, store), 1)
    assert err["code"] == "invalid", err
    assert snapshot(store) == before


SKULL_SHA = "eeb7b9a8386721044b24dc3ceafca55f7c29bc3599b6ff2f0f326af25b9e4b19"  # as scene.json declares it


def _stream(src: Path) -> str:
    try:  # on NTFS this makes a real stream holding skull.obj's bytes, so only the rule is in the way
        (src / "skull.obj:stream").write_bytes((src / "skull.obj").read_bytes())
    except OSError:
        pass  # the file system has no streams: the scene still refers to it, and it must be refused unopened
    return "skull.obj:stream"


def _dotted_folder(src: Path) -> str:
    (src / "meshes").mkdir()
    (src / "meshes" / "skull.obj").write_bytes((src / "skull.obj").read_bytes())
    return "meshes./skull.obj"  # Windows opens meshes/skull.obj


# Each name opens skull.obj's own bytes on Windows (or names a file that cannot exist), and no other rule refuses
# it: no device name, no short name, not absolute or drive-relative, and no alias of a path the scene also uses
# (the skull is the only user of skull.obj).
SEGMENT_ALIASES = {
    "trailing-dot": lambda src: "skull.obj.",
    "trailing-space": lambda src: "skull.obj ",
    "dotted-folder": _dotted_folder,
    "colon-stream": _stream,
    "control-char": lambda src: "sku\x01ll.obj",
    "tab": lambda src: "skull\t.obj",
}


@pytest.mark.parametrize("case", sorted(SEGMENT_ALIASES))
def test_a_segment_windows_would_alter_is_refused_and_nothing_is_published(tmp_path, s1_store, case):
    store, _ = s1_store
    before = snapshot(store)
    src = copy_s1(tmp_path / "src")
    skull_points_at(src, SEGMENT_ALIASES[case](src), SKULL_SHA)
    err = error(import_v1(src, store), 1)
    assert err["code"] == "invalid", err
    assert snapshot(store) == before


def test_a_file_used_in_two_roles_is_refused(tmp_path, s1_store):
    store, _ = s1_store
    before = snapshot(store)
    src = copy_s1(tmp_path / "src")
    landmarks = {"names": ["lm_a"], "rest_positions_mm": [[0.0, 0.0, 0.0]],
                 "weights": {"path": "tissue.obj", "sha256": sha((src / "tissue.obj").read_bytes())}}
    replace_once(src / "scene.json", b'"landmarks": null', b'"landmarks": ' + json.dumps(landmarks).encode())
    err = error(import_v1(src, store), 1)
    assert err["code"] == "invalid", err
    assert snapshot(store) == before


def test_a_missing_obj_is_named(tmp_path, s1_store):
    store, _ = s1_store
    before = snapshot(store)
    src = copy_s1(tmp_path / "src")
    (src / "jaw.obj").unlink()
    err = error(import_v1(src, store), 1)
    assert err["code"] == "missing" and "jaw.obj" in json.dumps(err), err
    assert snapshot(store) == before


def test_an_obj_with_the_wrong_sha256_reports_both_digests(tmp_path, s1_store):
    store, _ = s1_store
    before = snapshot(store)
    src = copy_s1(tmp_path / "src")
    data = (src / "jaw.obj").read_bytes()
    (src / "jaw.obj").write_bytes(data[:-2] + b"1\n")  # same length, last coordinate changed
    err = error(import_v1(src, store), 1)
    assert err["code"] == "digest_mismatch", err
    assert (err["expected"], err["actual"]) == (JAW_SHA, sha((src / "jaw.obj").read_bytes()))
    assert snapshot(store) == before


def test_the_tet_file_digest_in_place_of_its_content_digest_is_refused(tmp_path, s1_store):
    """The two tet digests swapped: the scene names the whole-file sha256 where the content sha256 belongs."""
    store, _ = s1_store
    before = snapshot(store)
    src = copy_s1(tmp_path / "src")
    replace_once(src / "scene.json", S1_TET_CONTENT_SHA.encode(), S1_TET_SHA.encode())
    err = error(import_v1(src, store), 1)
    assert err["code"] in ("digest_mismatch", "invalid"), err
    assert snapshot(store) == before


def test_a_tet_file_whose_content_no_longer_matches_its_own_digest_is_refused(tmp_path, s1_store):
    store, _ = s1_store
    before = snapshot(store)
    src = copy_s1(tmp_path / "src")
    replace_once(src / "tissue_tet.json", b"[5.0, 0.0, 0.0]", b"[6.0, 0.0, 0.0]")  # node 1 moved, same length
    err = error(import_v1(src, store), 1)
    assert err["code"] in ("digest_mismatch", "invalid"), err
    assert snapshot(store) == before


@pytest.mark.parametrize("name", ["jaw.obj", "tissue_tet.json"])
def test_reimport_over_a_damaged_blob_of_the_same_length_reports_it_and_leaves_it(s1_store, name):
    """A blob already in the store, one byte changed (for the tet: in its header, so its content digest still
    holds): importing the same scene again must report digest_mismatch for it and must not repair or replace it."""
    store, _ = s1_store
    h = sha((S1 / name).read_bytes())
    path = store / "blobs" / h
    data = path.read_bytes()
    at = data.index(b'"Z"') + 1 if name.endswith(".json") else len(data) - 2  # up_axis "Z" -> "Y"; or a digit
    bad = data[:at] + (b"Y" if name.endswith(".json") else b"7") + data[at + 1:]
    assert len(bad) == len(data) and bad != data
    path.write_bytes(bad)
    before = snapshot(store)
    err = error(import_v1(S1, store), 1)
    assert err["code"] == "digest_mismatch", err
    assert (err["expected"], err["actual"]) == (h, sha(bad))
    assert snapshot(store) == before  # the bad bytes are still there, no event


def test_the_expected_store_id_is_checked(tmp_path, s1_store):
    store, first = s1_store
    before = snapshot(store)
    err = error(import_v1(S1, store, "--expect-store-id", str(uuid.uuid4())), 1)
    assert err["code"] == "store_mismatch", err
    assert snapshot(store) == before
    missing = tmp_path / "nowhere"
    err = error(import_v1(S1, missing, "--expect-store-id", first["store_id"]), 1)
    assert err["code"] == "missing", err
    assert not missing.exists()  # an expected identity never creates a store
    right = imported(import_v1(S1, store, "--expect-store-id", first["store_id"]))  # the control: the right U works
    assert right["store_id"] == first["store_id"] and right["revision"] == S1_REVISION


def test_a_folder_that_is_not_empty_and_not_a_store_is_refused(tmp_path):
    folder = tmp_path / "busy"
    folder.mkdir()
    (folder / "notes.txt").write_bytes(b"someone else's file\n")
    err = error(import_v1(S1, folder), 1)
    assert err["code"] in ("invalid", "store_mismatch"), err
    assert sorted(p.name for p in folder.iterdir()) == ["notes.txt"]


def test_without_store_it_is_a_usage_error(tmp_path):
    err = error(cli("scene", "import-v1", S1), 2)
    assert err["code"] == "usage", err


def test_chinese_and_spaces_in_both_paths(tmp_path):
    src = copy_s1(tmp_path / "场景 一")
    store = tmp_path / "库 甲" / "存 储"
    out = imported(import_v1(src, store))
    assert out["revision"] == S1_REVISION  # where the scene lies is not part of R
    published(store, out, src, S1_INVENTORY)


# --- review rulings: short names, hard links, where a first import stages, the event's source digest ---------------


def _short_name(path: Path) -> str | None:
    """The 8.3 short name the volume gave `path`, or None when it gave none (short names off, or not Windows)."""
    if sys.platform != "win32":
        return None
    import ctypes
    buf = ctypes.create_unicode_buffer(1024)
    if not ctypes.windll.kernel32.GetShortPathNameW(str(path), buf, 1024):
        return None
    name = Path(buf.value).name
    return name if name.upper() != path.name.upper() else None


def test_why_short_names_are_refused_writing_one_overwrites_the_long_name(tmp_path):
    """Plain file operations, no product: on a volume that makes 8.3 names, SCENE~1.JSO is scene.json."""
    (tmp_path / "scene.json").write_bytes(b"the declaration")
    short = _short_name(tmp_path / "scene.json")
    if short is None:
        pytest.skip("NOT VERIFIED: this volume gives no 8.3 short names, so the hazard cannot be shown here")
    assert "~" in short, short
    (tmp_path / short).write_bytes(b"overwritten")
    assert (tmp_path / "scene.json").read_bytes() == b"overwritten"
    assert sorted(p.name for p in tmp_path.iterdir()) == ["scene.json"]


def test_an_obj_that_is_a_hard_link_to_a_file_outside_is_read_like_any_file(tmp_path):
    """Ruled: no refusal. The bytes read through the link are the bytes hashed and stored."""
    src = copy_s1(tmp_path / "src")
    outside = tmp_path / "outside.obj"
    outside.write_bytes((src / "jaw.obj").read_bytes() + b"# reached through a hard link\n")
    (src / "jaw.obj").unlink()
    try:
        os.link(outside, src / "jaw.obj")
    except OSError as e:
        pytest.skip(f"NOT VERIFIED: this volume cannot make hard links ({e})")
    replace_once(src / "scene.json", JAW_SHA.encode(), sha(outside.read_bytes()).encode(), count=2)
    out = imported(import_v1(src, tmp_path / "store"))
    published(tmp_path / "store", out, src, S1_INVENTORY)
    assert (tmp_path / "store" / "blobs" / sha(outside.read_bytes())).read_bytes() == outside.read_bytes()


def test_a_first_import_leaves_nothing_beside_the_store(tmp_path):
    parent = tmp_path / "parent"
    parent.mkdir()
    imported(import_v1(S1, parent / "store"))  # a missing store
    bad = copy_s1(tmp_path / "bad")
    replace_once(bad / "scene.json", *STRICT["NaN"])
    error(import_v1(bad, parent / "refused"), 1)  # a first import refused for a bad scene
    assert sorted(p.name for p in parent.iterdir()) in (["store"], ["refused", "store"])


@pytest.mark.skipif(sys.platform != "win32", reason="the parent is made unwritable with a Windows ACL")
@pytest.mark.parametrize("good", [True, False], ids=["imported", "refused"])
def test_a_first_import_into_an_empty_folder_stages_inside_it_not_in_its_parent(tmp_path, good):
    """The store's parent denies creating files and folders in itself (a deny entry that its children do not
    inherit); the empty store folder stays writable. A first import that stages in <store>/.stage/ is unaffected."""
    parent = tmp_path / "parent"
    store = parent / "store"
    store.mkdir(parents=True)
    src = S1
    if not good:
        src = copy_s1(tmp_path / "bad")
        replace_once(src / "scene.json", *STRICT["NaN"])
    deny = subprocess.run(["icacls", str(parent), "/deny", "*S-1-1-0:(AD,WD)"], capture_output=True)
    assert deny.returncode == 0, deny
    try:
        with pytest.raises(OSError):
            (parent / "probe.txt").write_bytes(b"x")  # the deny entry works
        try:
            proc = import_v1(src, store, timeout=90)
        except subprocess.TimeoutExpired:
            pytest.fail("the first import did not finish in 90 s: it keeps trying to create something in the "
                        "store's parent folder")
        if good:
            out = imported(proc)
            assert out["revision"] == S1_REVISION
            check_store(store)
        else:
            assert error(proc, 1)["code"] == "invalid"
    finally:
        subprocess.run(["icacls", str(parent), "/remove:d", "*S-1-1-0"], capture_output=True)
    assert sorted(p.name for p in parent.iterdir()) == ["store"]


@pytest.mark.parametrize("leftover", [False, True], ids=["empty-stage", "leftover-in-stage"])
def test_a_folder_holding_only_a_staging_area_counts_as_empty(tmp_path, leftover):
    store = tmp_path / "store"
    (store / ".stage").mkdir(parents=True)
    if leftover:
        (store / ".stage" / "old").mkdir()
        (store / ".stage" / "old" / "partial.bin").write_bytes(b"left by a killed import")
    out = imported(import_v1(S1, store))
    published(store, out, S1, S1_INVENTORY)


@pytest.mark.parametrize("given", ["scene.json", ".", "./scene.json"])
def test_the_event_records_the_digest_of_the_imported_declaration_whatever_the_source_hint(tmp_path, given):
    src = copy_s1(tmp_path / "src")
    (src / "scene.json").write_bytes((src / "scene.json").read_bytes() + b"\n")  # not S1's digest
    out = imported(import_v1(given, tmp_path / "store", cwd=src))
    e = events(tmp_path / "store")[out["event_id"]]
    assert e["source_json_sha256"] == sha((src / "scene.json").read_bytes()) != S1_SCENE_SHA
