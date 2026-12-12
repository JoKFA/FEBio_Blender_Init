"""Tissue meshes generated when a scene revision is published (ADR-64, T-57): the only caller of the generator.

`import-bundle` and `scene edit set_tet_mesh` hand each tissue's reference surface (the stored mm rows and the original
polygons, exactly what `source.surface_reference_sha256` digests), its `tet_size_mm` and its `split_openings` to
`generate_tissue_mesh`, or take the mesh from the store's cache `cache/tetmesh/<key_sha256>.json`. Lookup and
generation write nothing; the cache entries are written by `write_cache` inside the writer lock once the revision's
event is installed. Build and sessions never import this module (tests/test_t57_boundary.py).
"""

import json
import signal
import sys
import threading
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from asrp_core import revision_store as store
from asrp_core import scene_v2 as v2
from asrp_core import tetmesh
from asrp_core.revision_store import RevisionError

CACHE = "cache/tetmesh"
CACHE_FORMAT = "asrp-tetmesh-cache/1"
CACHE_KEYS = ("cell_mm", "generator", "split_openings", "surface_reference_sha256")
EDIT_SOURCE = {"rule": "asrp-scene-patch/1 set_tet_mesh"}


@dataclass
class Target:
    """One tissue whose mesh is to be set. `at` and `who` are how a refusal names it: the unpublished object of an
    import by source key and mesh name, an edit by its op and object ID."""

    obj: dict
    source_key: str
    rows: list
    faces: list
    reference_sha256: str
    cell_mm: float
    split_openings: bool
    at: str
    who: dict


@dataclass
class Mesh:
    target: Target
    data: bytes
    sha256: str
    content_sha256: str
    tets: int
    from_cache: bool
    entry: dict  # the cache entry, (re)written at publish


def _tetgen():
    """The generator module, loaded only when a mesh is looked up or made: a rename never pays for libigl."""
    from asrp_core import tetgen

    return tetgen


def generate_tissue_mesh(rows_mm, faces, cell_mm, split_openings, progress=None) -> tetmesh.GeneratedMesh:
    """The generator on one tissue surface: rows (N, 3) mm in stored order, polygons in original order."""
    tetgen = _tetgen()
    flat = np.array([i for face in faces for i in face], dtype=np.int64)
    offsets = np.cumsum([0, *map(len, faces)], dtype=np.int64)
    return tetgen.generate(np.array(rows_mm, dtype=np.float64).reshape(-1, 3), flat, offsets, cell_mm, split_openings,
                           progress=progress)


def say(k: int, n: int, source_key: str, text: str) -> None:
    print(f"progress   tet mesh {k}/{n} {source_key}: {text}", file=sys.stderr, flush=True)


def _cache_path(root: Path, key_sha256: str) -> Path:
    return Path(root) / CACHE / f"{key_sha256}.json"


def _cached_entry(root: Path, key: dict, key_sha256: str):
    """The cache entry for `key`, or None when there is none or it cannot be used as an entry (it is derivable, so it is
    rebuilt). An entry is used only in its exact canonical shape."""
    path = _cache_path(root, key_sha256)
    try:
        raw = path.read_bytes()
        entry = json.loads(raw)
        canonical = store.canonical(entry) == raw  # raises on text that parses to no JSON value (1e400 reads as inf)
    except (OSError, ValueError, RecursionError):
        return None
    ok = (isinstance(entry, dict) and canonical and set(entry) == {"format", "key", "blob"}
          and entry["format"] == CACHE_FORMAT and entry["key"] == key and isinstance(entry["blob"], str)
          and store.HEX64.fullmatch(entry["blob"]) is not None)
    return entry if ok else None


def _lookup(root: Path, key: dict, key_sha256: str):
    """(bytes of the cached document, the document, the blob digest an entry promises), None where there is none.
    Refuses with `digest_mismatch` an entry whose blob has other bytes than its name (never overwritten) or holds
    another document."""
    entry = _cached_entry(root, key, key_sha256)
    if entry is None:
        return None, None, None
    blob = Path(root) / "blobs" / entry["blob"]
    if not blob.exists():
        return None, None, entry["blob"]
    data = store._read(Path(root), f"blobs/{entry['blob']}")
    store.verify_digest(data, entry["blob"], blob)
    try:
        doc = tetmesh.loads_generated(data)
    except tetmesh.GeneratedMeshError as exc:
        raise RevisionError("digest_mismatch", f"The cache entry points to a blob that is not a generated mesh: {exc}",
                            _cache_path(root, key_sha256), key_sha256) from exc
    if doc.meta["key_sha256"] != key_sha256:
        raise RevisionError("digest_mismatch", "The cache entry points to the mesh of another input",
                            _cache_path(root, key_sha256), key_sha256, doc.meta["key_sha256"])
    return data, doc, entry["blob"]


def prepare(root: Path, targets: list[Target]) -> list[Mesh]:
    """Each target's document, from the cache or the generator, in order; progress on stderr. Writes nothing."""
    if not targets:
        return []
    tetgen = _tetgen()
    out = []
    for k, target in enumerate(targets, 1):
        key = dict(cell_mm=target.cell_mm, generator=tetgen.GENERATOR, split_openings=target.split_openings,
                   surface_reference_sha256=target.reference_sha256)
        key_sha256 = tetmesh.generated_key_sha256(*(key[name] for name in CACHE_KEYS))
        data, doc, promised = _lookup(root, key, key_sha256)
        from_cache = data is not None
        if not from_cache:
            try:
                doc = generate_tissue_mesh(target.rows, target.faces, target.cell_mm, target.split_openings,
                                           progress=lambda step, k=k, s=target.source_key: say(k, len(targets), s, step))
            except tetgen.GenerationError as exc:
                raise RevisionError("invalid", f"Tet mesh not generated: {exc}", target.at,
                                    actual=dict(target.who, check=exc.check, details=exc.details)) from exc
            data = tetmesh.dumps_generated(doc)  # read back by the writer before it returns
            if promised is not None and store.sha256(data) != promised:
                raise RevisionError("digest_mismatch", "The cache entry promises another mesh than the generator makes",
                                    _cache_path(root, key_sha256), promised, store.sha256(data))
        tets = len(doc.tets)
        say(k, len(targets), target.source_key, f"done, {tets} tets" + (" (cache)" if from_cache else ""))
        digest = store.sha256(data)
        out.append(Mesh(target, data, digest, doc.meta["content_sha256"], tets, from_cache,
                        dict(format=CACHE_FORMAT, key=key, blob=digest)))
    return out


def descriptor(mesh: Mesh) -> dict:
    return dict(blob=dict(format=v2.TET_GENERATED, bytes=len(mesh.data), sha256=mesh.sha256),
                content_sha256=mesh.content_sha256)


def receipt(meshes: list[Mesh]) -> list[dict]:
    return [dict(object_id=m.target.obj["id"], source=m.target.source_key, content_sha256=m.content_sha256,
                 tets=m.tets, split_openings=m.target.split_openings, from_cache=m.from_cache) for m in meshes]


def target(root: Path, manifest: dict, blobs: dict, obj: dict, split_openings: bool, at: str, who: dict) -> Target:
    """A tissue's generator input from a manifest row and the closure's blobs (the surface's rows checked against its
    reference digest)."""
    keys = {identity: key for key, identity in manifest["source_to_id"].items()}
    surface = next(row for row in manifest["surfaces"] if row["id"] == obj["surface_id"])
    rest = v2.read_surface(root, surface, blobs[surface["mesh"]["sha256"]])
    return Target(obj, keys[obj["id"]], rest["vertices_mm"], rest["faces"], surface["reference_sha256"],
                  float(obj["fields"]["tet_size_mm"]["value"]), split_openings, at, who)


def import_meshes(root: Path, scene) -> list[Mesh]:
    """Mesh every tissue of an adopted capture (`ziva_bundle.adopt`), in manifest order, then check the result as a new
    revision. Every tissue without a cell size is refused in one `missing` error before anything is generated."""
    manifest = scene.manifest
    keys = {identity: key for key, identity in manifest["source_to_id"].items()}
    tissues = [(i, row) for i, row in enumerate(manifest["objects"]) if row["role"] == "tissue"]
    missing = [(i, row) for i, row in tissues if "tet_size_mm" not in row["fields"]]
    if missing:
        raise RevisionError("missing", f"{len(missing)} tissue(s) have no Ziva tetSize, so their mesh has no cell size",
                            f"scene.json#/objects/{missing[0][0]}/fields/tet_size_mm",
                            actual=[dict(source=keys[row["id"]], mesh=row["display_name"]) for _, row in missing])
    payloads = dict(scene.blobs())
    targets = [target(root, manifest, payloads, row, row["fields"]["split_openings"]["value"],
                      f"scene.json#/objects/{i}/preferred_tet", dict(source=keys[row["id"]], mesh=row["display_name"]))
               for i, row in tissues]
    meshes = prepare(root, targets)
    for mesh in meshes:
        scene.payloads.setdefault(mesh.sha256, mesh.data)
        mesh.target.obj["preferred_tet"] = descriptor(mesh)
    v2.validate(manifest)
    check_creation(manifest, dict(scene.blobs()))
    return meshes


def set_switch(obj: dict, value: bool) -> None:
    """Set a tissue's `split_openings` as an edit: the setting's handling, the patch rule as a source."""
    param = obj["fields"].get("split_openings")
    if param is None:
        obj["fields"]["split_openings"] = v2.parameter(value, EDIT_SOURCE, handling=("asrp_setting",))
        return
    param["value"] = value
    if EDIT_SOURCE not in param["source"]:
        param["source"].append(EDIT_SOURCE)
    handling = set(param["handling"]) | {"asrp_setting"}
    param["handling"] = [code for code in v2.HANDLING if code in handling]


def check_creation(manifest: dict, blobs: dict) -> None:
    """The creation check of generated meshes that needs the blobs (CR-11): a tissue with `split_openings` carries an
    `asrp-tetmesh/2` document made from this revision's surface, `tet_size_mm` and `split_openings`. Reading a published
    revision never runs it (ADR-56); the build checks the mesh it uses itself."""
    surfaces = {row["id"]: row for row in manifest["surfaces"]}
    for i, obj in enumerate(manifest["objects"]):
        fields = obj["fields"]
        if obj["role"] != "tissue" or "split_openings" not in fields:
            continue
        at = f"scene.json#/objects/{i}/preferred_tet"
        tet = obj["preferred_tet"]
        v2.require(tet is not None and tet["blob"]["format"] == v2.TET_GENERATED, at,
                   "A tissue with split_openings needs the tet mesh generated for it", actual=obj["id"])
        try:
            doc = tetmesh.loads_generated(blobs[tet["blob"]["sha256"]])
        except tetmesh.GeneratedMeshError as exc:
            raise RevisionError(exc.code, f"Invalid generated tet mesh: {exc}", at + "/blob", actual=obj["id"]) from exc
        made = (doc.meta["source"]["surface_reference_sha256"], doc.meta["params"]["cell_mm"],
                doc.meta["params"]["split_openings"], doc.meta["content_sha256"])
        wanted = (surfaces[obj["surface_id"]]["reference_sha256"], fields.get("tet_size_mm", {}).get("value"),
                  fields["split_openings"]["value"], tet["content_sha256"])
        v2.require(made == wanted and type(made[2]) is type(wanted[2]), at,
                   "The tet mesh was not generated from this object's surface, tet_size_mm and split_openings",
                   actual=obj["id"])


def write_cache_entry(root: Path, entry: dict) -> bool:
    """The one writer of `cache/tetmesh/`: the entry's canonical bytes under its key, replaced atomically. A usable
    entry under the same key that names another blob is left as it is (False): something else wrote it after this
    import looked, and it is not this writer's to replace."""
    root = Path(root)
    key_sha256 = tetmesh.generated_key_sha256(*(entry["key"][name] for name in CACHE_KEYS))
    data = store.canonical(entry)
    store._mkdir(root, "cache")
    store._mkdir(root, CACHE)
    path = store._store_path(root, f"{CACHE}/{key_sha256}.json")
    if path.is_file() and path.read_bytes() == data:
        return True
    held = _cached_entry(root, entry["key"], key_sha256)
    if held is not None and held["blob"] != entry["blob"]:
        return False
    with store._staging(root) as stage:
        staged = stage / "entry.json"
        store.write_new(staged, data)
        staged.replace(path)
    return True


def write_cache(root: Path, meshes: list[Mesh]) -> list[str]:
    """Write every mesh's cache entry (the hook `revision_store.publish` runs under the lock after the event). The
    revision stands whatever happens here: a failure or a same-key entry naming another blob becomes a receipt
    warning."""
    failed, kept = [], []
    for mesh in meshes:
        try:
            if not write_cache_entry(root, mesh.entry):
                kept.append(mesh.target.source_key)
        except (OSError, RevisionError) as exc:
            failed.append(f"{mesh.target.source_key}: {exc}")
    warnings = []
    if failed:
        warnings.append(f"tet mesh cache not written for {len(failed)} of {len(meshes)} meshes ({failed[0]}); the next "
                        "import generates them again")
    if kept:
        warnings.append(f"tet mesh cache not written for {len(kept)} of {len(meshes)} meshes ({', '.join(kept)}): the "
                        "entry under the same key names another blob and was left as it is; an import that reads it "
                        "is refused until it is removed")
    return warnings


@contextmanager
def interrupts_deferred():
    """Ctrl+C in the publish phase waits until the phase is over (P1-19): the revision, its event and the cache entries
    are written whole. Yields a list that holds the signal if one came. Only the main thread can take signals."""
    caught = []
    if threading.current_thread() is not threading.main_thread():
        yield caught
        return
    previous = signal.signal(signal.SIGINT, lambda signum, frame: caught.append(signum))
    try:
        yield caught
    finally:
        signal.signal(signal.SIGINT, previous if previous is not None else signal.default_int_handler)


def interrupted_warning(caught) -> list[str]:
    return ["Ctrl+C came while the revision was being published; the publish was finished first"] if caught else []
