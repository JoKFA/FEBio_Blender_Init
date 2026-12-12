"""Helpers of the T-57 S3 tests: synthetic captures with real solids, store checks, patched child processes.

Expected values come from the generator called directly on the surface the bundle itself wrote (`expected_mesh`), from
the committed T-49 sample, and from the bytes of the store; never from the product's own import or build output.
Names the tests depend on (progress format, receipt keys, cache layout, seams) are pinned in E:\\audit\\asrp_t57\\s3\\API_S3.md.
"""

import hashlib
import json
import re
import subprocess
import sys
from pathlib import Path

import c02_support as c
import cube_scene as cs
import numpy as np
import t45_bundle as t

from asrp_core import tetgen, tetmesh

REPO = Path(__file__).resolve().parents[1]
SAMPLE = REPO / "tests" / "fixtures" / "t57" / "t49_sample"
SCALE = 0.962
PROGRESS = re.compile(r"progress   tet mesh (\d+)/(\d+) (\S+): (.+)")
DONE = re.compile(r"done, (\d+) tets( \(cache\))?")
STEPS = re.compile(r"fine layer \d+|winding numbers|elements|tips|ownership|split neighbours|checks")
TET_SIZE = 10.4  # tetSize of the sample tissues: cell 10.4 * 0.962 = 10.0048 mm
SOLVER = dict(analysis="dynamic", fps=30, damping=0.0, gravity_mm_per_s2=[0.0, 0.0, -9810.0], substeps_per_frame=2,
              numerical_damping_rhoi=0.25)


# --- surfaces ----------------------------------------------------------------------------------------------------------


def sample(name: str):
    """(V mm (N,3), flat, offsets) of the committed T-49 sample surface `mouth` (genus 1) or `fold`."""
    z = np.load(SAMPLE / f"{name}.surface.npz")
    return np.array(z["V"], np.float64), np.array(z["flat"], np.int64), np.array(z["offsets"], np.int64)


def polygons(flat, offsets) -> list[list[int]]:
    return [flat[offsets[i]:offsets[i + 1]].tolist() for i in range(len(offsets) - 1)]


def obj_rows(V) -> list[tuple]:
    """Rows in the capture's scene units (Y up) that the importer maps back onto `V`: (x, -z, y) * 0.962 inverted."""
    return [(float(x / SCALE), float(z / SCALE), float(-y / SCALE)) for x, y, z in V]


def mm_rows(rows) -> np.ndarray:
    """The importer's conversion, written independently: (x, y, z) -> (x, -z, y) * 0.962."""
    return np.array([(x * SCALE, -(z * SCALE), y * SCALE) for x, y, z in rows], np.float64)


def flatten(faces):
    flat = np.array([i for f in faces for i in f], np.int64)
    return flat, np.cumsum([0] + [len(f) for f in faces]).astype(np.int64)


def expected_mesh(rows, faces, tet_size: float, split: bool):
    """The generator run on the surface the way the importer must hand it over: cell = tetSize * 0.962."""
    flat, off = flatten(faces)
    return tetgen.generate(mm_rows(rows), flat, off, tet_size * SCALE, split)


def sample_bundle(root, *, tet=TET_SIZE, tissues=("mouth", "fold"), bone=True) -> t.Bundle:
    """A capture with the two sample solids as tissues (genus 1 with six touching pairs, and a fold) and a bone."""
    b = t.Bundle(root, plug="Geo", verts=3)
    for name in tissues:
        V, flat, off = sample(name)
        b.geo(f"zGeo{name.title()}", "tissue", f"zTissue{name.title()}", shape=(obj_rows(V), polygons(flat, off)), tet=tet)
    if bone:
        b.geo("zGeoBone", "bone", "zBone1", z=1)
    return b.write()


def tissue_rows(store, revision) -> list[tuple[int, dict]]:
    """(index in objects, object row) of every tissue of a revision, in manifest order."""
    m = t.manifest(store, revision)
    return [(i, o) for i, o in enumerate(m["objects"]) if o["role"] == "tissue"]


def field(obj, name):
    return obj["fields"][name]["value"]


def blob_bytes(store, descriptor) -> bytes:
    return (Path(store) / "blobs" / descriptor["sha256"]).read_bytes()


def document(store, obj):
    """The `asrp-tetmesh/2` document of an object as arrays (the product's reader) and as raw JSON."""
    raw = blob_bytes(store, obj["preferred_tet"]["blob"])
    return tetmesh.loads_generated(raw), json.loads(raw)


# --- the store as bytes ------------------------------------------------------------------------------------------------


def tree_digest(root) -> str:
    """One digest over every file and every directory name under `root` (nothing excluded), with file bytes."""
    root = Path(root)
    h = hashlib.sha256()
    for p in sorted(root.rglob("*")):
        rel = p.relative_to(root).as_posix()
        h.update(rel.encode() + (b"\0F" + hashlib.sha256(p.read_bytes()).digest() if p.is_file() else b"\0D"))
    return h.hexdigest()


def cache_files(store) -> dict[str, dict]:
    folder = Path(store) / "cache" / "tetmesh"
    return {p.stem: json.loads(p.read_bytes()) for p in sorted(folder.glob("*.json"))} if folder.is_dir() else {}


def assert_store_consistent(store):
    """Every blob hashes to its name; every revision hashes to its name and passes `scene inspect`; every event names an
    installed revision. (check_store is the v1 judge; this is the v2 one, built on the bytes alone.)"""
    store = Path(store)
    for p in (store / "blobs").glob("*"):
        assert c.sha(p.read_bytes()) == p.name, f"blob {p.name} does not hash to its name"
    revisions = [p.name for p in (store / "scenes").glob("*")]
    for r in revisions:
        assert c.sha((store / "scenes" / r / "scene.json").read_bytes()) == r
        assert c.cli_in_process("scene", "inspect", r, "--store", store).returncode == 0, f"revision {r} unreadable"
    for p in (store / "history").glob("*.json"):
        assert json.loads(p.read_bytes())["revision"] in revisions, f"event {p.name} names a missing revision"
    return revisions


def progress_lines(stderr: str) -> list[tuple[int, int, str, str]]:
    """(k, n, source key, text) of every progress line; any other stderr line before the last is a failure."""
    out = []
    for line in stderr.splitlines():
        m = PROGRESS.fullmatch(line)
        if m:
            out.append((int(m[1]), int(m[2]), m[3], m[4]))
    return out


def assert_progress(stderr: str, receipt: dict):
    """The pinned progress protocol: per tissue (manifest order) zero or more step lines, then exactly one done line, whose
    tet count and ` (cache)` suffix agree with the receipt; nothing else on stderr."""
    entries = receipt["tet_meshes"]
    lines = stderr.splitlines()
    assert all(PROGRESS.fullmatch(x) for x in lines), [x for x in lines if not PROGRESS.fullmatch(x)]
    parsed = progress_lines(stderr)
    for k, entry in enumerate(entries, 1):
        mine = [(text) for kk, n, source, text in parsed if (kk, n, source) == (k, len(entries), entry["source"])]
        assert mine, f"no progress for tissue {k} {entry['source']}"
        *steps, last = mine
        m = DONE.fullmatch(last)
        assert m, f"the last line of tissue {k} is not a done line: {last!r}"
        assert (int(m[1]), bool(m[2])) == (entry["tets"], entry["from_cache"]), (last, entry)
        assert all(STEPS.fullmatch(s) for s in steps), steps
        assert (not steps) if entry["from_cache"] else len(steps) >= 3, (steps, entry["from_cache"])
    assert len(parsed) == len(lines)


# --- patched children --------------------------------------------------------------------------------------------------

PRELUDE = """
import json, os, sys
from pathlib import Path
from asrp_core import cli, tetgen, revision_store
LOG = Path(os.environ["T57_LOG"])
REAL = tetgen.generate


def log(**kw):
    with LOG.open("a", encoding="utf-8") as f:
        f.write(json.dumps(kw) + "\\n")


def cell_of(a, kw):
    return a[3] if len(a) > 3 else kw["cell_mm"]


def split_of(a, kw):
    return a[4] if len(a) > 4 else kw["split_openings"]
"""
EPILOGUE = "\nraise SystemExit(cli.main(sys.argv[1:]))\n"
SPY = """
def spy(*a, **kw):
    log(event="generate", cell=cell_of(a, kw), split=bool(split_of(a, kw)))
    return REAL(*a, **kw)


tetgen.generate = spy
"""
FORBID = """
def forbid(*a, **kw):
    log(event="generate")
    raise RuntimeError("the generator was called")


tetgen.generate = forbid
"""


def cancel_at(step: str) -> str:
    """Spy that raises KeyboardInterrupt from the progress hook when a step name contains `step`."""
    return f"""
def spy(*a, **kw):
    log(event="generate", cell=cell_of(a, kw), split=bool(split_of(a, kw)))
    inner = kw.get("progress")

    def hook(text):
        if {step!r} in str(text):
            log(event="interrupt", step=str(text))
            raise KeyboardInterrupt
        if inner:
            inner(text)

    kw["progress"] = hook
    return REAL(*a, **kw)


tetgen.generate = spy
"""


def fault(seam: str, when: str) -> str:
    """Wrap a publish-phase seam so that it raises OSError `when` = "before" or "after" the real call.
    `seam` is "revision_store._install_scene", "revision_store._install_event" or "scene_tet.write_cache_entry"."""
    module, name = seam.split(".")
    return f"""
from asrp_core import {module} as _mod
_real = _mod.{name}


def faulty(*a, **kw):
    log(event="fault", seam={seam!r}, when={when!r})
    if {when!r} == "before":
        raise OSError("injected fault")
    out = _real(*a, **kw)
    raise OSError("injected fault")


_mod.{name} = faulty
"""


def child(tmp_path, snippet: str, *args, extra_env=None, name="child") -> tuple[subprocess.CompletedProcess, list[dict]]:
    """Run `asrp <args>` in a fresh Python that first executes `snippet` (one of the above). Returns the process and the
    JSON lines the snippet logged."""
    log_file = Path(tmp_path) / f"{name}.log"
    log_file.unlink(missing_ok=True)
    code = PRELUDE + snippet + EPILOGUE
    proc = subprocess.run([sys.executable, "-B", "-c", code, *map(str, args)], cwd=REPO,
                          env=c.env({"T57_LOG": str(log_file), **(extra_env or {})}), capture_output=True, text=True,
                          encoding="utf-8", timeout=900)
    events = [json.loads(x) for x in log_file.read_text(encoding="utf-8").splitlines()] if log_file.exists() else []
    return proc, events


def calls(events) -> list[dict]:
    return [e for e in events if e["event"] == "generate"]


# --- a one-tissue scene_v1 store (the only thing `legacy-v1` builds) ----------------------------------------------------


def legacy_store(tmp_path, V, flat, off, *, tet_size=10.0, name="tissue", store="store"):
    """A `LegacyFixture` store with one tissue whose surface is (V, flat, off) in mm, a v1 placeholder mesh and
    `tet_size_mm`. Returns (store path, revision, object id)."""
    tmp_path = Path(tmp_path)
    data = cs.cube_mesh(tmp_path / "cube")
    fx = cs.LegacyFixture(tmp_path / store, data, k=0.5, solver=SOLVER)
    ref = dict(path="scene.json", pointer="/soft_tissues/0/material/E_mpa/value", name=name)
    fields = dict(model=cs.fixture_field("neo-Hookean"), E_mpa=cs.fixture_field(0.012, ref), nu=cs.fixture_field(0.45),
                  density_t_per_mm3=cs.fixture_field(1.06e-9))
    material = fx.add("materials", "soft_tissues", name, fields=fields)
    tet = dict(blob=fx.blob("asrp-tetmesh/1", data["tet_path"].read_bytes()), content_sha256=data["tet_sha"])
    fx.object(name, "tissue", 0, np.asarray(V).tolist(), polygons(flat, off), tet=tet, material=material["id"])
    obj = fx.ids[name][0]
    obj["fields"]["tet_size_mm"] = cs.fixture_field(tet_size)
    return tmp_path / store, fx.publish(), obj["id"]


def edit(store, revision, ops, *extra, tmp_path=None, in_process=True):
    """`scene edit` with the ops written to a patch file; returns the process."""
    folder = Path(tmp_path) if tmp_path else Path(store).parent
    patch = folder / f"patch_{hashlib.sha256(json.dumps(ops, sort_keys=True).encode()).hexdigest()[:8]}.json"
    patch.write_text(json.dumps({"format": "asrp-scene-patch/1", "ops": ops}), encoding="utf-8")
    run = c.cli_in_process if in_process else c.cli
    return run("scene", "edit", revision, "--store", store, "--patch", patch, *extra)


def set_split(store, revision, object_id, value, **kw):
    return edit(store, revision, [{"op": "set_tet_mesh", "id": object_id, "split_openings": value}], **kw)


def make_revision(store, revision, change) -> str:
    """Publish a hand-modified copy of a manifest under its own R (the blobs stay), as a schema test needs; an unchanged
    manifest is the same R and is not written twice."""
    manifest = t.manifest(store, revision)
    change(manifest)
    data = c.canonical(manifest)
    folder = Path(store) / "scenes" / c.sha(data)
    if not folder.exists():
        folder.mkdir()
        (folder / "scene.json").write_bytes(data)
    return c.sha(data)
