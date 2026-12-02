"""C02 / T-44 ticket 004: `asrp scene edit R --store S --patch <file-or->` publishes a child revision from a named
parent, with a small closed set of operations (rename, set_material, set_mass_damping), and refuses a bad batch whole.

Spec: .local/scratch/t44/spec.md section 3 (the edit), sections 1-2 (store layout, manifest, entity rows, command
conventions, exit codes, the error object, the event), section 4 (the view `scene inspect` gives, for acceptance 4)
and section 8 (constants pinned on tests/fixtures/s1).

Set-up: the only way to get a revision into a store is `asrp scene import-v1` (ticket 001). It runs inside pytest
fixtures, and a failed import calls pytest.fail with "SET-UP FAILED", so pytest reports it as an ERROR at set-up,
never as a FAILED edit test. The set-up also checks the imported R against the manifest built here from the source
bytes, so every expected child R below rests on independent bytes, not on what the product returned.

Where expected values come from: bytes built in this file with json/hashlib/struct from inputs these tests write
themselves, by the rules the spec writes down (the generated declaration is
`(json.dumps(tree, indent=2, ensure_ascii=False, allow_nan=False) + "\\n").encode("utf-8")`, section 3), plus the
helpers of tests/c02_support.py (canonical bytes C, the manifest, the store check), which import nothing of
asrp_core. Never the product's own output.
"""

import json
import struct
import subprocess
import unicodedata
from pathlib import Path

import pytest
from c02_support import (
    HEX64,
    RFC3339_UTC,
    S1,
    S1_INVENTORY,
    S1_REVISION,
    S1_SCENE_SHA,
    SKIN,
    argv,
    blob,
    canonical,
    check_store,
    cli,
    copy_s1,
    env,
    error,
    import_v1,
    is_uuid4,
    manifest,
    ok,
    sha,
    snapshot,
    strict_loads,
)

REPO = Path(__file__).resolve().parents[1]

# spec section 8: S1's tissue OBJ has 58 vertices, 112 faces and this exact reference fingerprint (section 4)
S1_TISSUE_REST = (58, 112, "b2a2dfd932a121cd1f3c0a3a4c65e2ae16dfe9f97e63db58b0f8b5b2ab96e680")

# Where each editable Param sits in a v1 declaration (spec section 3: E_mpa, nu, density_t_per_mm3 of an existing
# neo-Hookean tissue; solver.damping). Read off the v1 format in src/asrp_core/scene.py's docstring.
E = ("soft_tissues", 0, "material", "E_mpa")
NU = ("soft_tissues", 0, "material", "nu")
RHO = ("soft_tissues", 0, "material", "density_t_per_mm3")
DAMP = ("solver", "damping")

RICH_INVENTORY = {**S1_INVENTORY, "skin.json": SKIN}
EDIT_OUT_KEYS = {"store_id", "parent_revision", "revision", "event_id", "warnings"}


# --- independent computations -----------------------------------------------------------------------------------


def writer(tree) -> bytes:
    """The bytes spec section 3 requires for a declaration with a real numeric change (scene.write's form)."""
    return (json.dumps(tree, indent=2, ensure_ascii=False, allow_nan=False) + "\n").encode("utf-8")


def at(tree, path):
    for k in path:
        tree = tree[k]
    return tree


def edited_declaration(src: bytes, numeric: list[tuple[tuple, object]]) -> bytes:
    """The declaration after the numeric edits `numeric` [(param path, new value)], by spec section 3: a Param whose
    value changes (compared as C(value), so type-sensitive) gets the new value in place, source "ours" and loses its
    note, every other key and the key order stay; a Param set to the value it has is kept whole; when no numeric
    leaf changes the original bytes, whitespace and all, are the declaration."""
    tree = json.loads(src)  # dicts keep the file's key order
    changed = False
    for path, value in numeric:
        param = at(tree, path)
        if canonical(param["value"]) == canonical(value):
            continue
        param["value"] = value
        param["source"] = "ours"
        param.pop("note", None)
        changed = True
    return writer(tree) if changed else src


def expected_manifest(folder: Path, inventory: dict, declaration: bytes, labels: dict | None = None) -> bytes:
    """The child's manifest: the parent's (built from the source folder's bytes) with the scene blob replaced by
    `declaration` and the display names in `labels` (entity id -> label). Files and every other entity field stay."""
    m = json.loads(manifest(folder, inventory))
    m["scene"] = blob(declaration, "scene_declaration", "asrp-scene/1")
    for row in m["entities"]:
        if row["id"] in (labels or {}):
            row["display_name"] = labels[row["id"]]
    return canonical(m)


def walk(value, path=()):
    """Every dict's key order, every list's length and every leaf (as C(leaf), so 1 and 1.0 differ), by path."""
    if isinstance(value, dict):
        yield path, ("keys", tuple(value))
        for k, v in value.items():
            yield from walk(v, path + (k,))
    elif isinstance(value, list):
        yield path, ("len", len(value))
        for i, v in enumerate(value):
            yield from walk(v, path + (i,))
    else:
        yield path, ("leaf", canonical(value))


def changed_paths(old, new) -> set:
    a, b = dict(walk(old)), dict(walk(new))
    return {p for p in a.keys() | b.keys() if a.get(p) != b.get(p)}


def param_change(path, *, source_changes=True, had_note=True) -> set:
    """The paths a real numeric change of the Param at `path` touches: its value; its source unless it was "ours";
    its note and so its key list, if it had one."""
    out = {path + ("value",)}
    if source_changes:
        out.add(path + ("source",))
    if had_note:
        out |= {path, path + ("note",)}
    return out


def rest_fingerprint(obj_bytes: bytes) -> tuple[int, int, str]:
    """reference_sha256 of spec section 4, from the OBJ's bytes: "ASRP-REST-1\\0", u64 V, xyz as <d (negative zero
    made positive), u64 F, per face u64 corners and u64 rows."""
    points, faces = [], []
    for line in obj_bytes.decode("utf-8").splitlines():
        words = line.split()
        if words[:1] == ["v"]:
            points.append([float(x) for x in words[1:4]])
        elif words[:1] == ["f"]:
            faces.append([int(w.split("/")[0]) - 1 for w in words[1:]])

    def u(n):
        return struct.pack("<Q", n)

    raw = b"ASRP-REST-1\0" + u(len(points))
    raw += b"".join(struct.pack("<3d", *(x if x else 0.0 for x in p)) for p in points)
    raw += u(len(faces)) + b"".join(u(len(f)) + b"".join(map(u, f)) for f in faces)
    return len(points), len(faces), sha(raw)


# --- inputs -------------------------------------------------------------------------------------------------------


def rich_tree(all_spring: bool = False) -> dict:
    """S1 plus everything an edit must carry through untouched: an unknown root key, Param extensions (on the Param
    that is edited and on others), a source other than "ours", an anchor as attachment target, spring edges with
    N/mm stiffness and explicit zero and fractional weights, and landmarks with their weights file. With
    `all_spring`, the skull edge is a spring too (spec section 3: hard+spring and all-spring variants)."""
    s = json.loads((S1 / "scene.json").read_bytes())
    tree = {}
    for key, value in s.items():
        tree[key] = value
        if key == "drivers":
            tree["anchors"] = [{"name": "chin", "driver": "jaw_hinge", "note": "invisible chin target"}]
    tree["x_lab_extension"] = {"sheet": "唇 3", "rows": [1, 2.5, 0], "flag": True}
    m = tree["soft_tissues"][0]["material"]
    m["E_mpa"] = {"value": 0.02, "source": "ziva_default", "note": "20 kPa, placeholder as in S1",
                  "x_lab_ref": "sheet 3, row 7"}
    m["nu"]["x_unit"] = "1"
    tree["solver"]["damping"] = {"value": 0.0, "source": "lab_setting", "note": "lab: no damping", "x_seen": [0, 0.0]}
    jaw_edge, skull_edge = tree["attachments"]
    jaw_edge["kind"] = "spring"
    jaw_edge["stiffness"] = {"value": 0.25, "source": "lab_setting", "note": "0.25 N/mm", "x_ziva_units": "N/cm"}
    jaw_edge["weights"] = [[0, 1.0], [1, 0.0], [2, 0.5], [3, 1], [4, 0.25], [5, 0.0], [6, 1.0], [7, 0.75], [8, 1.0]]
    if all_spring:
        skull_edge["kind"] = "spring"
        skull_edge["stiffness"] = {"value": 2.0, "source": "ours", "note": "stiff spring in place of the hard edge"}
        skull_edge["weights"][0][1] = 0.0
    tree["attachments"].append({"name": "tissue_on_chin", "from": "tissue", "to": "chin", "kind": "spring",
                                "stiffness": {"value": 0.125, "source": "ours"},
                                "weights": [[10, 0.75], [11, 0.0], [12, 1.0]], "x_edge_tag": "lip seam"})
    return tree


def write_rich(folder: Path, all_spring: bool = False) -> Path:
    """The rich variant in a folder, its declaration written with indent=1 (not the writer's indent=2), so a
    declaration that is kept verbatim and one that is regenerated give different bytes."""
    copy_s1(folder)
    skin = {"format": "asrp-skin/1", "units": "mm", "axes": "test", "convention": "column vectors, row by row",
            "mesh": "tissue", "names": ["lm_a", "lm_b"],
            "rest_world": [[float(i == j) for i in range(4) for j in range(4)]] * 2,
            "bind_pre": [[float(i == j) for i in range(4) for j in range(4)]] * 2,
            "geom": [float(i == j) for i in range(4) for j in range(4)], "weights": [[[0, 0.5], [1, 0.5]]] * 58}
    (folder / "skin.json").write_bytes(json.dumps(skin).encode("utf-8"))
    tree = rich_tree(all_spring)
    tree["landmarks"] = {"names": ["lm_a", "lm_b"], "rest_positions_mm": [[0.0, 0.0, 0.0], [1.0, -0.0, 2.5]],
                         "weights": {"path": "skin.json", "sha256": sha((folder / "skin.json").read_bytes())},
                         "note": "two landmarks"}
    (folder / "scene.json").write_bytes((json.dumps(tree, indent=1, ensure_ascii=False) + "\n").encode("utf-8"))
    return folder


# --- the commands -------------------------------------------------------------------------------------------------


def patch_bytes(ops=None, note=None, raw: bytes | None = None, **root) -> bytes:
    if raw is not None:
        return raw
    doc = {"format": "asrp-scene-patch/1", "ops": ops, **root}
    if note is not None:
        doc["note"] = note
    return json.dumps(doc, ensure_ascii=False).encode("utf-8")


def edit(store: Path, revision: str, tmp: Path, *more, **kw) -> subprocess.CompletedProcess:
    """`asrp scene edit R --store S --patch <file>`, the patch written to a fresh file under tmp."""
    tmp.mkdir(parents=True, exist_ok=True)
    path = tmp / f"patch-{len(list(tmp.glob('patch-*')))}.json"
    path.write_bytes(patch_bytes(**kw))
    return cli("scene", "edit", revision, "--store", store, "--patch", path, *more)


def inspect(store: Path, revision: str, *more) -> subprocess.CompletedProcess:
    return cli("scene", "inspect", revision, "--store", store, *more)


def edited(proc, parent: str, store: Path, note=None) -> dict:
    """A successful edit: the answer's fields, and the event it wrote, checked against the store's bytes."""
    out = ok(proc)
    assert set(out) == EDIT_OUT_KEYS, out
    assert out["parent_revision"] == parent and HEX64.fullmatch(out["revision"]), out
    assert is_uuid4(out["event_id"]) and isinstance(out["warnings"], list), out
    assert out["warnings"] == sorted(out["warnings"]) and all(isinstance(w, str) for w in out["warnings"]), out
    state = check_store(store)
    assert out["store_id"] == state["store_id"]
    e = state["events"][out["event_id"]]
    assert e["action"] == "edit" and e["parent_revision"] == parent and e["revision"] == out["revision"], e
    assert e["note"] == note, e
    assert e["source_hint"] is None and e["source_json_sha256"] is None, e
    assert e["actor"] is None or isinstance(e["actor"], str), e
    assert RFC3339_UTC.fullmatch(e["time_utc"]), e
    assert e["warnings"] == out["warnings"], e
    return out


def declaration(store: Path, revision: str) -> bytes:
    """The declaration bytes a revision names, read from the store directly."""
    m = strict_loads((store / "scenes" / revision / "scene.json").read_bytes())
    return (store / "blobs" / m["scene"]["sha256"]).read_bytes()


def materialise(store: Path, revision: str, dest: Path) -> Path:
    """Lay a revision out as a plain v1 folder (declaration + files by logical path) from the store's bytes."""
    m = strict_loads((store / "scenes" / revision / "scene.json").read_bytes())
    dest.mkdir(parents=True)
    (dest / "scene.json").write_bytes((store / "blobs" / m["scene"]["sha256"]).read_bytes())
    for f in m["files"]:
        p = dest / f["path"]
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes((store / "blobs" / f["blob"]["sha256"]).read_bytes())
    return dest / "scene.json"


def setup_import(source: Path, store: Path, inventory: dict) -> dict:
    """Ticket 001's command as set-up. A failure here is reported as SET-UP FAILED, not as a failure of the edit."""
    proc = import_v1(source, store)
    if proc.returncode != 0:
        pytest.fail(f"SET-UP FAILED: `asrp scene import-v1` (ticket 001), not the edit under test: exit "
                    f"{proc.returncode}\nstdout: {proc.stdout}\nstderr: {proc.stderr}", pytrace=False)
    out = json.loads(proc.stdout)
    want = sha(manifest(source, inventory))
    if out.get("revision") != want:
        pytest.fail(f"SET-UP FAILED: import-v1 gave revision {out.get('revision')}, the independently built manifest "
                    f"hashes to {want}", pytrace=False)
    return out


@pytest.fixture
def s1(tmp_path):
    store = tmp_path / "store"
    out = setup_import(S1, store, S1_INVENTORY)
    return store, out


@pytest.fixture(params=[False, True], ids=["hard+spring", "all-spring"])
def rich(request, tmp_path):
    src = write_rich(tmp_path / "src", all_spring=request.param)
    store = tmp_path / "store"
    out = setup_import(src, store, RICH_INVENTORY)
    return src, store, out


@pytest.fixture(scope="module")
def refusal_store(tmp_path_factory):
    """One store for the refusal cases (each compares the store before and after itself)."""
    base = tmp_path_factory.mktemp("refuse")
    src = write_rich(base / "src")
    store = base / "store"
    out = setup_import(src, store, RICH_INVENTORY)
    return store, out


# --- guards: these tests' own helpers and inputs (they pass on any code) -------------------------------------------


def test_the_helpers_compute_what_the_spec_says():
    s1 = (S1 / "scene.json").read_bytes()
    # S1 was written by scene.write, which is the spec's writer form: re-writing its tree gives its bytes
    assert writer(json.loads(s1)) == s1 and sha(s1) == S1_SCENE_SHA
    assert sha(manifest(S1, S1_INVENTORY)) == S1_REVISION
    # no numeric change keeps the original bytes; a same value (by C) is no change; 0 and 0.0 differ
    assert edited_declaration(s1 + b" ", [(NU, 0.45)]) == s1 + b" "
    assert edited_declaration(s1, [(DAMP, 0)]) != s1
    out = json.loads(edited_declaration(s1, [(E, 0.03)]))
    assert at(out, E) == {"value": 0.03, "source": "ours"}
    assert changed_paths(json.loads(s1), out) == param_change(E, source_changes=False)
    # the leaf walk sees key order and number type
    assert changed_paths({"a": 1, "b": 2}, {"b": 2, "a": 1}) == {()}
    assert changed_paths({"a": [1]}, {"a": [1.0]}) == {("a", 0)}
    # spec section 8's fingerprint of S1's tissue
    assert rest_fingerprint((S1 / "tissue.obj").read_bytes()) == S1_TISSUE_REST


@pytest.mark.parametrize("all_spring", [False, True], ids=["hard+spring", "all-spring"])
def test_the_rich_inputs_are_valid_v1_scenes(tmp_path, all_spring):
    """The variants pass the existing `asrp check`, so any refusal of them is the edit's doing."""
    src = write_rich(tmp_path / "src", all_spring)
    proc = cli("check", src / "scene.json")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert writer(json.loads((src / "scene.json").read_bytes())) != (src / "scene.json").read_bytes()


# --- acceptance 1: equal content by different routes is the same revision ----------------------------------------


def test_the_same_changes_by_four_routes_give_one_revision_and_each_edit_its_own_event(tmp_path, rich):
    src, store, imp = rich
    r0 = imp["revision"]
    original = (src / "scene.json").read_bytes()
    set_e = {"op": "set_material", "id": "tissue.tissue", "field": "E_mpa", "value": 0.03}
    rename = {"op": "rename", "id": "bone.jaw", "display_name": "下颌"}

    # independent expectations
    numeric = edited_declaration(original, [(E, 0.03)])
    want_e = sha(expected_manifest(src, RICH_INVENTORY, numeric))
    want_name = sha(expected_manifest(src, RICH_INVENTORY, original, {"bone.jaw": "下颌"}))
    want_both = expected_manifest(src, RICH_INVENTORY, numeric, {"bone.jaw": "下颌"})
    assert len({r0, want_e, want_name, sha(want_both)}) == 4

    t = tmp_path / "patches"
    a1 = edited(edit(store, r0, t, ops=[set_e]), r0, store)
    a2 = edited(edit(store, a1["revision"], t, ops=[rename], note="名字"), a1["revision"], store, note="名字")
    b1 = edited(edit(store, r0, t, ops=[rename]), r0, store)
    b2 = edited(edit(store, b1["revision"], t, ops=[set_e], note="E"), b1["revision"], store, note="E")
    c = edited(edit(store, r0, t, ops=[set_e, rename], note="材料实验"), r0, store, note="材料实验")
    d = edited(edit(store, r0, t, ops=[rename, set_e], note="another note"), r0, store, note="another note")

    assert a1["revision"] == want_e, "E alone"
    assert b1["revision"] == want_name, "rename alone"
    for name, out in (("E then rename", a2), ("rename then E", b2), ("both at once", c), ("both, other order", d)):
        assert out["revision"] == sha(want_both), name
    assert (store / "scenes" / sha(want_both) / "scene.json").read_bytes() == want_both
    assert declaration(store, sha(want_both)) == numeric
    assert declaration(store, b1["revision"]) == original, "a rename alone must reuse the declaration blob verbatim"

    state = check_store(store)
    ids = [a1, a2, b1, b2, c, d]
    assert len(state["events"]) == 1 + len(ids) and len({o["event_id"] for o in ids}) == len(ids)
    assert set(state["revisions"]) == {r0, want_e, want_name, sha(want_both)}
    # one blob per distinct content: the original declaration and the regenerated one, nothing else new
    blobs = {p.name for p in (store / "blobs").iterdir()}
    assert blobs == {sha(original), sha(numeric)} | {f["blob"]["sha256"] for f in state["revisions"][r0]["files"]}


def test_a_rename_changes_only_the_entity_table_and_names_may_repeat(tmp_path, rich):
    """Both bones called 下颌 and an anchor and an edge renamed: ids, legacy keys and surfaces stay apart; the
    declaration blob is reused byte for byte (its indent=1 layout included)."""
    src, store, imp = rich
    r0 = imp["revision"]
    labels = {"bone.jaw": "下颌", "bone.skull": "下颌", "anchor.chin": "左 下巴", "attachment.tissue_on_jaw": "唇-颌 弹簧"}
    ops = [{"op": "rename", "id": k, "display_name": v} for k, v in labels.items()]
    out = edited(edit(store, r0, tmp_path / "p", ops=ops), r0, store)
    want = expected_manifest(src, RICH_INVENTORY, (src / "scene.json").read_bytes(), labels)
    assert out["revision"] == sha(want)
    assert (store / "scenes" / out["revision"] / "scene.json").read_bytes() == want
    rows = {r["id"]: r for r in strict_loads(want)["entities"]}
    assert rows["bone.jaw"]["display_name"] == rows["bone.skull"]["display_name"] == "下颌"
    assert rows["bone.jaw"]["surface_id"] != rows["bone.skull"]["surface_id"]
    assert declaration(store, out["revision"]) == (src / "scene.json").read_bytes()


def test_renaming_does_not_merge_objects_in_the_view(tmp_path, rich):
    src, store, imp = rich
    r0 = imp["revision"]
    ops = [{"op": "rename", "id": "bone.jaw", "display_name": "下颌"},
           {"op": "rename", "id": "bone.skull", "display_name": "下颌"}]
    out = edited(edit(store, r0, tmp_path / "p", ops=ops), r0, store)
    view = ok(inspect(store, out["revision"]))
    objects = {o["id"]: o for o in view["objects"]}
    assert len(view["objects"]) == len(objects) == 4, "tissue, two bones and the anchor, none merged"  # by hand
    assert objects["bone.jaw"]["display_name"] == objects["bone.skull"]["display_name"] == "下颌"
    assert objects["bone.jaw"]["surface_ids"] == ["surface.bone.jaw.rest"]
    assert objects["bone.skull"]["surface_ids"] == ["surface.bone.skull.rest"]


# --- acceptance 2: each operation changes exactly its leaf --------------------------------------------------------


NUMERIC_CASES = {
    # name: (ops, [(param path, value)], paths expected to change, given the rich variant's Params)
    "E_mpa": ([{"op": "set_material", "id": "tissue.tissue", "field": "E_mpa", "value": 0.03}], [(E, 0.03)],
              param_change(E)),  # was ziva_default with a note, and keeps its x_lab_ref extension
    "nu": ([{"op": "set_material", "id": "tissue.tissue", "field": "nu", "value": 0.49}], [(NU, 0.49)],
           param_change(NU, source_changes=False, had_note=False)),  # was "ours" with no note: only its value
    "nu zero": ([{"op": "set_material", "id": "tissue.tissue", "field": "nu", "value": 0}], [(NU, 0)],
                param_change(NU, source_changes=False, had_note=False)),  # 0 <= nu is allowed
    "density": ([{"op": "set_material", "id": "tissue.tissue", "field": "density_t_per_mm3", "value": 1.1e-09}],
                [(RHO, 1.1e-09)], param_change(RHO, source_changes=False)),
    "damping": ([{"op": "set_mass_damping", "value": 0.1}], [(DAMP, 0.1)], param_change(DAMP)),
    "damping int zero": ([{"op": "set_mass_damping", "value": 0}], [(DAMP, 0)], param_change(DAMP)),  # C(0) != C(0.0)
    "all four": ([{"op": "set_mass_damping", "value": 2.5},
                  {"op": "set_material", "id": "tissue.tissue", "field": "density_t_per_mm3", "value": 1e-09},
                  {"op": "set_material", "id": "tissue.tissue", "field": "nu", "value": 0.3},
                  {"op": "set_material", "id": "tissue.tissue", "field": "E_mpa", "value": 1}],
                 [(DAMP, 2.5), (RHO, 1e-09), (NU, 0.3), (E, 1)],
                 param_change(DAMP) | param_change(RHO, source_changes=False)
                 | param_change(NU, source_changes=False, had_note=False) | param_change(E)),
}


@pytest.mark.parametrize("case", NUMERIC_CASES, ids=list(NUMERIC_CASES))
def test_a_numeric_edit_changes_exactly_its_leaf(tmp_path, rich, case):
    src, store, imp = rich
    r0 = imp["revision"]
    ops, numeric, paths = NUMERIC_CASES[case]
    original = (src / "scene.json").read_bytes()
    before = snapshot(store)
    out = edited(edit(store, r0, tmp_path / "p", ops=ops), r0, store)

    new = declaration(store, out["revision"])
    old_tree, new_tree = json.loads(original), strict_loads(new)
    # 1. exactly the targeted leaves differ; every other leaf, key order, unknown field, edge and weight stays
    assert changed_paths(old_tree, new_tree) == paths
    assert list(walk(new_tree["attachments"])) == list(walk(old_tree["attachments"])), "edges, N/mm, weights, zeros"
    assert new_tree["x_lab_extension"] == old_tree["x_lab_extension"] and new_tree["landmarks"] == old_tree["landmarks"]
    for path, value in numeric:
        p = at(new_tree, path)
        assert canonical(p["value"]) == canonical(value) and p["source"] == "ours" and "note" not in p
    if case == "E_mpa":
        assert list(at(new_tree, E)) == ["value", "source", "x_lab_ref"], "the extension stays in place"
    # 2. the bytes are the spec's writer form of that tree, and the revision is that manifest's sha256
    assert new == edited_declaration(original, numeric) == writer(new_tree)
    want = expected_manifest(src, RICH_INVENTORY, new)
    assert out["revision"] == sha(want) and (store / "scenes" / out["revision"] / "scene.json").read_bytes() == want
    # 3. the files list (tet, OBJs, landmark weights) is the parent's, and the parent is untouched
    assert strict_loads(want)["files"] == check_store(store)["revisions"][r0]["files"]
    after = snapshot(store)
    assert {k: after[k] for k in before} == before, "a file of the parent revision changed"
    # 4. the edited revision, laid out as a plain v1 folder, still passes the existing v1 check
    proc = cli("check", materialise(store, out["revision"], tmp_path / "out"))
    assert proc.returncode == 0, proc.stdout + proc.stderr


def test_setting_the_value_a_param_has_keeps_it_whole_and_still_writes_an_event(tmp_path, rich):
    """Same value by C(value): the Param (source, note, extension) stays, the declaration bytes stay (indent=1
    layout included), so with no rename the child is the parent's revision; it still gets its own event, twice."""
    src, store, imp = rich
    r0 = imp["revision"]
    ops = [{"op": "set_material", "id": "tissue.tissue", "field": "E_mpa", "value": 0.02},
           {"op": "set_material", "id": "tissue.tissue", "field": "nu", "value": 0.45},
           {"op": "set_mass_damping", "value": 0.0}]
    first = edited(edit(store, r0, tmp_path / "p", ops=ops), r0, store)
    second = edited(edit(store, r0, tmp_path / "p", ops=ops, note="again"), r0, store, note="again")
    assert first["revision"] == second["revision"] == r0
    assert first["event_id"] != second["event_id"] and len(check_store(store)["events"]) == 3
    assert declaration(store, r0) == (src / "scene.json").read_bytes()
    # with a rename too: the declaration is still the original bytes
    third = edited(edit(store, r0, tmp_path / "p", ops=[*ops, {"op": "rename", "id": "tissue.tissue",
                                                             "display_name": "唇"}]), r0, store)
    assert third["revision"] == sha(expected_manifest(src, RICH_INVENTORY, (src / "scene.json").read_bytes(),
                                                      {"tissue.tissue": "唇"}))


def test_patch_from_stdin(s1):
    store, imp = s1
    r0 = imp["revision"]
    doc = patch_bytes(ops=[{"op": "set_mass_damping", "value": 0.5}], note="stdin")
    proc = subprocess.run(argv("scene", "edit", r0, "--store", store, "--patch", "-"), cwd=REPO, env=env(),
                          input=doc, capture_output=True, timeout=600)
    proc = subprocess.CompletedProcess(proc.args, proc.returncode, proc.stdout.decode("utf-8"),
                                       proc.stderr.decode("utf-8"))
    out = edited(proc, r0, store, note="stdin")
    s1_bytes = (S1 / "scene.json").read_bytes()
    assert out["revision"] == sha(expected_manifest(S1, S1_INVENTORY, edited_declaration(s1_bytes, [(DAMP, 0.5)])))


# --- acceptance 3: one bad operation refuses the whole batch -----------------------------------------------------


GOOD = {"op": "set_mass_damping", "value": 0.1}  # put first, so a half-applied batch would show
INVALID = {"invalid"}
BAD_ID = {"invalid", "missing"}  # the spec does not say which code an unknown entity id gets (reported)


def _op(**kw):
    return {"op": "set_material", "id": "tissue.tissue", "field": "E_mpa", "value": 0.03, **kw}


REFUSALS = {
    # name: (patch_bytes kwargs, allowed error codes)
    "unknown op": ({"ops": [GOOD, {"op": "set_stiffness", "id": "attachment.tissue_on_jaw", "value": 1.0}]}, INVALID),
    "json-patch path": ({"ops": [GOOD, {"op": "replace", "path": "/solver/damping/value", "value": 0.2}]}, INVALID),
    "unknown key in an op": ({"ops": [GOOD, _op(comment="x")]}, INVALID),
    "missing key in an op": ({"ops": [GOOD, {"op": "rename", "id": "bone.jaw"}]}, INVALID),
    "unknown root key": ({"ops": [GOOD], "author": "x"}, INVALID),
    "empty ops": ({"ops": []}, INVALID),
    "ops not a list": ({"ops": GOOD}, INVALID),
    "no format": ({"raw": json.dumps({"ops": [GOOD]}).encode()}, INVALID | {"unsupported_format"}),
    "other format": ({"raw": json.dumps({"format": "asrp-scene-patch/2", "ops": [GOOD]}).encode()},
                     INVALID | {"unsupported_format"}),
    "note not text": ({"ops": [GOOD], "note": 5}, INVALID),
    "same field twice": ({"ops": [_op(), _op(value=0.04)]}, INVALID),
    "damping twice": ({"ops": [GOOD, {"op": "set_mass_damping", "value": 0.2}]}, INVALID),
    "same rename twice": ({"ops": [{"op": "rename", "id": "bone.jaw", "display_name": "a"},
                                   {"op": "rename", "id": "bone.jaw", "display_name": "b"}]}, INVALID),
    "field as a path": ({"ops": [GOOD, _op(field="material.E_mpa")]}, INVALID),
    "field into the param": ({"ops": [GOOD, _op(field="E_mpa.value")]}, INVALID),
    "unknown field": ({"ops": [GOOD, _op(field="mu")]}, INVALID),
    "stiffness by set_material": ({"ops": [GOOD, _op(id="attachment.tissue_on_jaw", field="stiffness", value=1.0)]},
                                  INVALID | BAD_ID),
    "stiffness on the tissue": ({"ops": [GOOD, _op(field="stiffness", value=1.0)]}, INVALID),
    "mesh": ({"ops": [GOOD, _op(field="mesh", value="jaw.obj")]}, INVALID),
    "tet mesh": ({"ops": [GOOD, _op(field="tet_mesh", value=0.1)]}, INVALID),
    "unknown id": ({"ops": [GOOD, _op(id="tissue.nope")]}, BAD_ID),
    "legacy key as id": ({"ops": [GOOD, {"op": "rename", "id": "jaw", "display_name": "x"}]}, BAD_ID),
    "index as id": ({"ops": [GOOD, _op(id="soft_tissues[0]")]}, BAD_ID),
    "id with a path": ({"ops": [GOOD, _op(id="tissue.tissue.material")]}, BAD_ID),
    "wrong kind": ({"ops": [GOOD, _op(id="bone.jaw")]}, INVALID | BAD_ID),
    "id on damping": ({"ops": [{"op": "set_mass_damping", "id": "scene", "value": 0.1}]}, INVALID),
    "nu 0.5": ({"ops": [GOOD, _op(field="nu", value=0.5)]}, INVALID),
    "nu negative": ({"ops": [GOOD, _op(field="nu", value=-0.01)]}, INVALID),
    "E zero": ({"ops": [GOOD, _op(value=0)]}, INVALID),
    "E negative": ({"ops": [GOOD, _op(value=-0.03)]}, INVALID),
    "density zero": ({"ops": [GOOD, _op(field="density_t_per_mm3", value=0.0)]}, INVALID),
    "negative damping": ({"ops": [{"op": "rename", "id": "bone.jaw", "display_name": "x"},
                                  {"op": "set_mass_damping", "value": -0.1}]}, INVALID),
    "boolean as number": ({"ops": [GOOD, _op(value=True)]}, INVALID),
    "boolean damping": ({"ops": [{"op": "set_mass_damping", "value": False}]}, INVALID),
    "number as text": ({"ops": [GOOD, _op(value="0.03")]}, INVALID),
    "null value": ({"ops": [GOOD, _op(value=None)]}, INVALID),
    "list value": ({"ops": [GOOD, {"op": "set_mass_damping", "value": [0.1]}]}, INVALID),
    "float overflow": ({"raw": b'{"format":"asrp-scene-patch/1","ops":[{"op":"set_mass_damping","value":0.1},'
                               b'{"op":"set_material","id":"tissue.tissue","field":"E_mpa","value":1e999}]}'}, INVALID),
    "integer too big for a float": ({"raw": b'{"format":"asrp-scene-patch/1","ops":[{"op":"set_mass_damping",'
                                            b'"value":1' + b"0" * 400 + b"}]}"}, INVALID),
    "NaN": ({"raw": b'{"format":"asrp-scene-patch/1","ops":[{"op":"set_mass_damping","value":NaN}]}'}, INVALID),
    "duplicate key": ({"raw": b'{"format":"asrp-scene-patch/1","ops":[{"op":"set_mass_damping","value":0.1,'
                              b'"value":0.2}]}'}, INVALID),
    "BOM": ({"raw": b"\xef\xbb\xbf" + patch_bytes(ops=[GOOD])}, INVALID),
    "not UTF-8": ({"raw": patch_bytes(ops=[{"op": "rename", "id": "bone.jaw", "display_name": "x"}])
                   .replace(b'"x"', b'"\xff"')}, INVALID),
    "lone surrogate": ({"raw": b'{"format":"asrp-scene-patch/1","ops":[{"op":"rename","id":"bone.jaw",'
                               b'"display_name":"a\\ud800"}]}'}, INVALID),
    "blank label": ({"ops": [GOOD, {"op": "rename", "id": "bone.jaw", "display_name": "   "}]}, INVALID),
    "empty label": ({"ops": [GOOD, {"op": "rename", "id": "bone.jaw", "display_name": ""}]}, INVALID),
    "label with a newline": ({"ops": [GOOD, {"op": "rename", "id": "bone.jaw", "display_name": "a\nb"}]}, INVALID),
    "label with NUL": ({"ops": [GOOD, {"op": "rename", "id": "bone.jaw", "display_name": "a\x00b"}]}, INVALID),
    "label with DEL": ({"ops": [GOOD, {"op": "rename", "id": "bone.jaw", "display_name": "a\x7fb"}]}, INVALID),
    "label not text": ({"ops": [GOOD, {"op": "rename", "id": "bone.jaw", "display_name": 5}]}, INVALID),
    "not an object": ({"raw": b"[]"}, INVALID),
}


@pytest.mark.parametrize("case", REFUSALS, ids=list(REFUSALS))
def test_one_bad_operation_refuses_the_whole_batch(tmp_path, refusal_store, case):
    store, imp = refusal_store
    kw, codes = REFUSALS[case]
    before = snapshot(store)
    err = error(edit(store, imp["revision"], tmp_path / "p", **kw))
    assert err["code"] in codes, err
    assert snapshot(store) == before, "a refused batch changed the store (a revision, a blob or an event)"


def test_a_rename_to_a_label_with_spaces_and_chinese_is_kept_verbatim(tmp_path, s1):
    store, imp = s1
    out = edited(edit(store, imp["revision"], tmp_path / "p",
                      ops=[{"op": "rename", "id": "bone.jaw", "display_name": "左 下颌 (jaw)"}]), imp["revision"], store)
    assert out["revision"] == sha(expected_manifest(S1, S1_INVENTORY, (S1 / "scene.json").read_bytes(),
                                                    {"bone.jaw": "左 下颌 (jaw)"}))


def test_an_unknown_parent_a_wrong_store_id_and_a_missing_patch_are_refused(tmp_path, s1):
    store, imp = s1
    before = snapshot(store)
    good = {"ops": [GOOD]}
    assert error(edit(store, "0" * 64, tmp_path / "p", **good))["code"] == "missing"
    other = "11111111-1111-4111-8111-111111111111"  # a UUIDv4 that is not this store's
    assert error(edit(store, imp["revision"], tmp_path / "p", "--expect-store-id", other, **good))["code"] == \
        "store_mismatch"
    assert error(cli("scene", "edit", imp["revision"], "--store", store), exit_code=2)["code"] == "usage"
    assert snapshot(store) == before
    # with the right store id it goes through
    edited(edit(store, imp["revision"], tmp_path / "p", "--expect-store-id", imp["store_id"], **good),
           imp["revision"], store)


# --- acceptance 4: inspect each revision by its own id; two processes from one parent ----------------------------


def _params(view) -> dict:
    return {(p["owner_id"], p["field"]): p for p in view["parameters"]}


def test_inspect_shows_each_revision_by_its_own_id(tmp_path, rich):
    src, store, imp = rich
    r0, u = imp["revision"], imp["store_id"]
    a = edited(edit(store, r0, tmp_path / "p", ops=[{"op": "rename", "id": "bone.jaw", "display_name": "下颌"}]),
               r0, store)
    b = edited(edit(store, r0, tmp_path / "p", ops=[{"op": "set_material", "id": "tissue.tissue",
                                                     "field": "E_mpa", "value": 0.05}]), r0, store)
    tissue_rest = rest_fingerprint((src / "tissue.obj").read_bytes())
    assert tissue_rest == S1_TISSUE_REST  # the variants keep S1's tissue OBJ
    views = {r: ok(inspect(store, r, "--expect-store-id", u)) for r in (r0, a["revision"], b["revision"])}
    for r, view in views.items():
        assert view["revision"] == r and view["store_id"] == u
        surf = {s["id"]: s for s in view["surfaces"]}
        assert surf["surface.tissue.tissue.rest"]["reference_sha256"] == S1_TISSUE_REST[2]
    names = {r: {o["id"]: o["display_name"] for o in v["objects"]} for r, v in views.items()}
    assert names[r0]["bone.jaw"] == "jaw" and names[b["revision"]]["bone.jaw"] == "jaw"
    assert names[a["revision"]]["bone.jaw"] == "下颌"
    e = {r: _params(v)[("tissue.tissue", "material.E_mpa")] for r, v in views.items()}
    assert e[r0]["value"] == e[a["revision"]]["value"] == 0.02 and e[r0]["source"] == "ziva_default"
    assert e[b["revision"]]["value"] == 0.05 and e[b["revision"]]["source"] == "ours"
    # a wrong store id and an unknown revision fail
    assert error(inspect(store, a["revision"], "--expect-store-id",
                         "11111111-1111-4111-8111-111111111111"))["code"] == "store_mismatch"
    assert error(inspect(store, "f" * 64))["code"] == "missing"


def test_two_processes_editing_one_parent_both_publish(tmp_path, s1):
    store, imp = s1
    r0 = imp["revision"]
    patches = []
    for i, value in enumerate((0.25, 0.75)):
        p = tmp_path / f"patch{i}.json"
        p.write_bytes(patch_bytes(ops=[{"op": "set_mass_damping", "value": value}], note=f"branch {i}"))
        patches.append(p)
    procs = [subprocess.Popen(argv("scene", "edit", r0, "--store", store, "--patch", p), cwd=REPO, env=env(),
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE) for p in patches]
    results = []
    for proc in procs:
        stdout, stderr = proc.communicate(timeout=600)
        results.append(subprocess.CompletedProcess(proc.args, proc.returncode, stdout.decode("utf-8"),
                                                   stderr.decode("utf-8")))
    s1_bytes = (S1 / "scene.json").read_bytes()
    outs = [edited(res, r0, store, note=f"branch {i}") for i, res in enumerate(results)]
    for out, value in zip(outs, (0.25, 0.75)):
        assert out["revision"] == sha(expected_manifest(S1, S1_INVENTORY, edited_declaration(s1_bytes, [(DAMP, value)])))
    state = check_store(store)
    assert len(state["events"]) == 3 and set(state["revisions"]) == {r0, outs[0]["revision"], outs[1]["revision"]}
    assert (store / "scenes" / r0 / "scene.json").read_bytes() == manifest(S1, S1_INVENTORY)


# --- coordinator's ruling after review: labels and notes the spec did not think of ---------------------------------

# A label may not hold a character of these Unicode categories (control, format, line and paragraph separator).
BAD_LABEL_CATEGORIES = {"Cc", "Cf", "Zl", "Zp"}
LABEL_MAX = 120  # characters (code points), by the ruling
BAD_LABEL_CHARS = {  # name: character; each one's category is checked against the ruling by unicodedata below
    "U+2028 line separator": " ",
    "U+2029 paragraph separator": " ",
    "U+202E right-to-left override": "‮",
    "U+200B zero-width space": "​",
    "U+0085 next line": "\x85",
    "NUL": "\x00",
}
GOOD_LABELS = ["左 下颌, (jaw)! - v2.", "a" * LABEL_MAX, "唇" * LABEL_MAX]
BAD_NOTE_CHARS = {"NUL": "\x00", "U+0007 bell": "\x07"}


def test_the_ruling_lists_are_what_unicodedata_says():
    for c in BAD_LABEL_CHARS.values():
        assert unicodedata.category(c) in BAD_LABEL_CATEGORIES, (hex(ord(c)), unicodedata.category(c))
    for label in GOOD_LABELS:
        assert not {unicodedata.category(c) for c in label} & BAD_LABEL_CATEGORIES and len(label) <= LABEL_MAX
    for c in BAD_NOTE_CHARS.values():
        assert unicodedata.category(c) == "Cc" and c not in "\n\t"
    assert {unicodedata.category(c) for c in "\n\t"} == {"Cc"}  # newline and tab are controls, allowed by the ruling
    assert len("唇" * LABEL_MAX) == LABEL_MAX and len(("唇" * LABEL_MAX).encode("utf-8")) == 3 * LABEL_MAX


LABEL_REFUSALS = {**{f"label with {k}": f"a{c}b" for k, c in BAD_LABEL_CHARS.items()},
                  "label of 121 characters": "a" * (LABEL_MAX + 1),
                  "Chinese label of 121 characters": "唇" * (LABEL_MAX + 1)}


@pytest.mark.parametrize("case", LABEL_REFUSALS, ids=list(LABEL_REFUSALS))
def test_a_label_the_ruling_forbids_refuses_the_whole_batch(tmp_path, refusal_store, case):
    """The bad label is in the second op, after a valid numeric edit, so a half-applied batch would show."""
    store, imp = refusal_store
    before = snapshot(store)
    ops = [GOOD, {"op": "rename", "id": "bone.jaw", "display_name": LABEL_REFUSALS[case]}]
    err = error(edit(store, imp["revision"], tmp_path / "p", ops=ops))
    assert err["code"] == "invalid", err
    assert snapshot(store) == before, "a refused batch changed the store (a revision, a blob or an event)"


@pytest.mark.parametrize("label", GOOD_LABELS, ids=["spaces, Chinese, punctuation", "120 ASCII", "120 Chinese"])
def test_a_label_the_ruling_allows_is_kept_verbatim(tmp_path, s1, label):
    store, imp = s1
    out = edited(edit(store, imp["revision"], tmp_path / "p", ops=[{"op": "rename", "id": "bone.jaw",
                                                                   "display_name": label}]), imp["revision"], store)
    assert out["revision"] == sha(expected_manifest(S1, S1_INVENTORY, (S1 / "scene.json").read_bytes(),
                                                    {"bone.jaw": label}))


@pytest.mark.parametrize("case", BAD_NOTE_CHARS, ids=list(BAD_NOTE_CHARS))
def test_a_note_with_a_control_character_is_refused(tmp_path, refusal_store, case):
    store, imp = refusal_store
    before = snapshot(store)
    err = error(edit(store, imp["revision"], tmp_path / "p", ops=[GOOD], note=f"a{BAD_NOTE_CHARS[case]}b"))
    assert err["code"] == "invalid", err
    assert snapshot(store) == before


def test_a_note_with_a_newline_and_a_tab_is_stored_exactly(tmp_path, s1):
    store, imp = s1
    note = "第一行\n\tsecond line, indented"
    edited(edit(store, imp["revision"], tmp_path / "p", ops=[GOOD], note=note), imp["revision"], store, note=note)
