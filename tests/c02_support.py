"""Shared, independent helpers for the C02 tests (T-44 tickets 001 and 002): the scene store on disk.

The independent checks here use only the standard library. Every expected byte string is computed from the
fixture's own bytes, by the same rules the spec writes down (spec section 1: the canonical encoding C, the
manifest `asrp-v1-revision/1`, the entity rows; section 2: the event; section 8: the independent judge and the
constants pinned on tests/fixtures/s1). The product's output is only ever compared against these.

Used by tests/test_c02_import.py and tests/test_c02_publish_kill.py.
"""

import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import uuid
from pathlib import Path
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
S1 = REPO / "tests" / "fixtures" / "s1"

# --- constants pinned by the spec (section 8); each is also recomputed from the fixture in a guard test --------
S1_SCENE_BYTES = 4807
S1_SCENE_SHA = "f690fbe755c9a566179f260fa1f053806faea12d5e7222b093e68230958e00c3"
S1_MANIFEST_BYTES = 1604
S1_REVISION = "dc84936c4a28aeb2c76ffa4cbe7c0f23178764043ecc2915a94000ba60b35c8b"
S1_TET_BYTES = 5002
S1_TET_SHA = "3f44da1fa34bbf8549f0305c2860d62c32ed2b47ca99acff2a5c80c2a9f38600"
S1_TET_CONTENT_SHA = "55e30fcd7526f091f326460fb4a15c1dc300b09080f0dab4fe6f1d35904994c7"
CANONICAL_SAMPLE_JSON = r'{"z":"唇","a":[1.0,-0.0,1e-7]}'
CANONICAL_SAMPLE_HEX = "7b2261223a5b312e302c2d302e302c31652d30375d2c227a223a22e59487227d"
CANONICAL_SAMPLE_SHA = "f1f8e063bb66587b3c3c856afea428c8c135d8e72fa3dd8c6a1ccb209af2f22a"

# The judge's fixed inventory of S1 (spec section 8): logical path, purpose, format. Not the product's walk.
REF = ("reference_mesh", "obj")
TET = ("preferred_tet_mesh", "asrp-tetmesh/1")
SKIN = ("landmark_binding", "asrp-skin/1")
OPAQUE_SKIN = ("landmark_binding", "opaque-v1")
S1_INVENTORY = {"jaw.obj": REF, "skull.obj": REF, "tissue.obj": REF, "tissue_tet.json": TET}

EVENT_KEYS = {"event_id", "action", "parent_revision", "revision", "time_utc", "actor", "note", "source_hint",
              "source_json_sha256", "warnings"}
ERROR_KEYS = {"code", "message", "at", "expected", "actual"}
HEX64 = re.compile(r"[0-9a-f]{64}")
# RFC 3339, in UTC: "Z" or an offset of zero
RFC3339_UTC = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d+)?(Z|\+00:00)")


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def canonical(value) -> bytes:
    """The spec's C, word for word (section 1)."""
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
                      allow_nan=False).encode("utf-8")


def blob(data: bytes, purpose: str, fmt: str) -> dict:
    return {"purpose": purpose, "format": fmt, "bytes": len(data), "sha256": sha(data)}


def _no_duplicates(pairs):
    keys = [k for k, _ in pairs]
    if len(keys) != len(set(keys)):
        raise ValueError(f"duplicate key in {keys}")
    return dict(pairs)


def _no_constant(name):
    raise ValueError(f"non-finite number {name}")


def strict_loads(data: bytes):
    """Parse bytes the store wrote: UTF-8, no duplicate keys, no NaN/Infinity, no number that overflows."""
    value = json.loads(data.decode("utf-8"), object_pairs_hook=_no_duplicates, parse_constant=_no_constant,
                       parse_float=_finite_float)
    return value


def _finite_float(text):
    f = float(text)
    if f in (float("inf"), float("-inf")):
        raise ValueError(f"{text} overflows")
    return f


def entities(v1: dict) -> list[dict]:
    """The entity rows, as the spec's judge builds them (section 1 and 8)."""
    rows = []
    for kind, group in (("tissue", "soft_tissues"), ("bone", "bones"), ("anchor", "anchors"),
                        ("driver", "drivers"), ("attachment", "attachments")):
        for row in v1.get(group) or []:
            key = row["name"]
            obj = kind + "." + key
            surface = "surface." + obj + ".rest" if kind in ("tissue", "bone") else None
            rows.append({"id": obj, "kind": kind, "legacy_key": key, "display_name": key, "surface_id": surface})
    return rows


def manifest(folder: Path, inventory: dict, scene_name: str = "scene.json") -> bytes:
    """The expected manifest bytes for a v1 scene folder whose closure is `inventory` (logical path ->
    (purpose, format)), built from the folder's own bytes. The caller states the inventory; it is never read
    from the product."""
    scene = (folder / scene_name).read_bytes()
    files = [{"path": name, "blob": blob((folder / name).read_bytes(), *inventory[name])}
             for name in sorted(inventory)]  # str order is Unicode code point order
    value = {"format": "asrp-v1-revision/1", "scene": blob(scene, "scene_declaration", "asrp-scene/1"),
             "files": files, "entities": entities(json.loads(scene))}
    return canonical(value)


def expected_blobs(folder: Path, inventory: dict, scene_name: str = "scene.json") -> dict[str, bytes]:
    """H -> bytes of every blob the version of this folder must have in the store."""
    out = {sha((folder / n).read_bytes()): (folder / n).read_bytes() for n in inventory}
    scene = (folder / scene_name).read_bytes()
    out[sha(scene)] = scene
    return out


# --- building inputs -------------------------------------------------------------------------------------------


def copy_s1(dest: Path) -> Path:
    """A copy of the S1 fixture folder (all of it, including build.py and trajectory.json, which are not in the
    closure and so must not be collected)."""
    shutil.copytree(S1, dest)
    return dest


def replace_once(path: Path, old: bytes, new: bytes, count: int = 1) -> None:
    data = path.read_bytes()
    assert data.count(old) == count, f"{old!r} occurs {data.count(old)} times in {path}, expected {count}"
    path.write_bytes(data.replace(old, new))


def change_obj(folder: Path, name: str, note: str) -> str:
    """Append a comment line to one OBJ (geometry unchanged) and put its new sha256 into scene.json (mesh and
    source_obj both name it). Returns the new sha256."""
    path = folder / name
    old = sha(path.read_bytes())
    path.write_bytes(path.read_bytes() + f"# {note}\n".encode("ascii"))
    new = sha(path.read_bytes())
    replace_once(folder / "scene.json", old.encode("ascii"), new.encode("ascii"), count=2)
    return new


def variant(dest: Path, obj: str = "jaw.obj", note: str = "variant") -> Path:
    """S1 with one OBJ changed: a scene that shares three blobs with S1 and has two new ones (its OBJ, its
    scene.json)."""
    copy_s1(dest)
    change_obj(dest, obj, note)
    return dest


# --- the command -------------------------------------------------------------------------------------------------


def env(extra: dict | None = None) -> dict:
    """The environment for a child: no ASRP_* variable from outside, plus `extra`."""
    out = {k: v for k, v in os.environ.items() if not k.startswith("ASRP_")}
    out.update(extra or {})
    return out


def argv(*args) -> list[str]:
    return [sys.executable, "-B", "-m", "asrp_core.cli", *map(str, args)]


def cli(*args, extra_env: dict | None = None, cwd: Path = REPO, timeout: float = 600) -> subprocess.CompletedProcess:
    return subprocess.run(argv(*args), cwd=cwd, env=env(extra_env), capture_output=True, text=True,
                          encoding="utf-8", timeout=timeout)


def cli_in_process(*args, cwd: Path = REPO, stdin: bytes = b"") -> subprocess.CompletedProcess:
    """Run a CLI contract without a child process, keeping the CLI's binary stream interface."""
    from asrp_core import cli as core_cli

    command = argv(*args)
    arguments = command[4:]
    old_cwd = Path.cwd()
    with (
        io.TextIOWrapper(io.BytesIO(stdin), encoding="utf-8", newline="\n") as input_stream,
        io.TextIOWrapper(io.BytesIO(), encoding="utf-8", newline="\n") as stdout,
        io.TextIOWrapper(io.BytesIO(), encoding="utf-8", newline="\n") as stderr,
        patch.multiple(sys, argv=[core_cli.__file__, *arguments], stdin=input_stream, stdout=stdout, stderr=stderr),
        patch.dict(os.environ, env(), clear=True),
    ):
        try:
            os.chdir(cwd)
            code = core_cli.main(arguments)
        except SystemExit as exc:
            code = exc.code
            if code is not None and not isinstance(code, int):
                print(code, file=stderr)
                code = 1
        finally:
            os.chdir(old_cwd)
        stdout.flush()
        stderr.flush()
        return subprocess.CompletedProcess(command, code or 0, stdout.buffer.getvalue().decode("utf-8"),
                                           stderr.buffer.getvalue().decode("utf-8"))


def import_v1(source: Path, store: Path, *more, cwd: Path = REPO, timeout: float = 600) -> subprocess.CompletedProcess:
    return cli("scene", "import-v1", source, "--store", store, *more, cwd=cwd, timeout=timeout)


def check_store_in_new_process(store: Path) -> dict:
    """check_store run by a freshly started Python process (nothing of this process's state carries over)."""
    code = ("import json, sys; from pathlib import Path; sys.path.insert(0, sys.argv[1]); import c02_support; "
            "sys.stdout.write(json.dumps(c02_support.check_store(Path(sys.argv[2]))))")
    proc = subprocess.run([sys.executable, "-B", "-c", code, str(Path(__file__).parent), str(store)], cwd=REPO,
                          env=env(), capture_output=True, text=True, encoding="utf-8", timeout=600)
    assert proc.returncode == 0, f"the store fails its invariants when read by a new process:\n{proc.stderr}"
    return json.loads(proc.stdout)


def ok(proc: subprocess.CompletedProcess) -> dict:
    """A successful new command: exit 0, stdout one UTF-8 JSON object and a LF (spec section 2)."""
    assert proc.returncode == 0, f"exit {proc.returncode}\nstdout: {proc.stdout}\nstderr: {proc.stderr}"
    assert proc.stdout.endswith("\n"), repr(proc.stdout)
    out = json.loads(proc.stdout)
    assert isinstance(out, dict), proc.stdout
    return out


def imported(proc: subprocess.CompletedProcess) -> dict:
    out = ok(proc)
    assert set(out) == {"store_id", "revision", "event_id", "warnings"}, out
    assert is_uuid4(out["store_id"]) and is_uuid4(out["event_id"]), out
    assert HEX64.fullmatch(out["revision"]), out
    assert isinstance(out["warnings"], list) and all(isinstance(w, str) for w in out["warnings"]), out
    return out


def error(proc: subprocess.CompletedProcess, exit_code: int = 1) -> dict:
    """A failed new command: no success output, stderr exactly one JSON object {code,message,at,expected,actual}
    and a LF (spec section 2)."""
    assert proc.returncode == exit_code, f"exit {proc.returncode}, wanted {exit_code}\nstdout: {proc.stdout}\nstderr: {proc.stderr}"
    assert proc.stdout == "", f"a failed command printed on stdout: {proc.stdout!r}"
    assert proc.stderr.endswith("\n"), f"stderr is not one JSON object and a LF: {proc.stderr!r}"
    try:
        err = json.loads(proc.stderr)
    except json.JSONDecodeError as e:
        raise AssertionError(f"stderr is not one JSON object ({e}): {proc.stderr!r}") from None
    assert isinstance(err, dict) and set(err) == ERROR_KEYS, err
    return err


def is_uuid4(text) -> bool:
    try:
        u = uuid.UUID(text)
    except (ValueError, TypeError, AttributeError):
        return False
    return u.version == 4 and str(u) == text


# --- reading a store independently ----------------------------------------------------------------------------


def official_files(store: Path) -> list[str]:
    """Every file under the store, as a forward-slash relative path, except the staging area `.stage/`."""
    out = []
    for p in store.rglob("*"):
        rel = p.relative_to(store).as_posix()
        if rel == ".stage" or rel.startswith(".stage/"):
            continue
        if p.is_file():
            out.append(rel)
    return sorted(out)


def snapshot(store: Path) -> dict[str, bytes]:
    return {rel: (store / rel).read_bytes() for rel in official_files(store)}


def events(store: Path) -> dict[str, dict]:
    h = store / "history"
    return {p.stem: strict_loads(p.read_bytes()) for p in sorted(h.glob("*.json"))} if h.is_dir() else {}


def check_store(store: Path) -> dict:
    """Read every official path and check the invariants of spec sections 1-2 from the bytes alone. Returns
    {"store_id", "revisions": {R: manifest}, "events": {id: event}}. Fails on the first broken invariant:

    - store.json is C({format, store_id}) with a UUIDv4;
    - every blobs/H hashes to H (no partial blob is ever at an official path);
    - every scenes/R holds only scene.json, whose bytes hash to R and are canonical, and every blob it names is
      in blobs/ with that length and sha256 (a visible version has its whole closure);
    - every history/<id>.json is canonical, has exactly the event's fields, and its revision is a complete
      version (a visible event has its version);
    - nothing else is at the top level (no views, no weight projections, no HEAD); a `jobs` folder (spec section 7,
      job records) is allowed and its contents are not checked here.
    """
    top = {p.name for p in store.iterdir()}
    assert top <= {"store.json", "blobs", "scenes", "history", ".stage", "jobs", ".writer.lock"}, f"unexpected entries in the store: {sorted(top)}"
    assert "jobs" not in top or (store / "jobs").is_dir(), "jobs in the store is not a folder"
    raw = (store / "store.json").read_bytes()
    meta = strict_loads(raw)
    assert set(meta) == {"format", "store_id"} and meta["format"] == "asrp-store/1", meta
    assert is_uuid4(meta["store_id"]), meta
    assert raw == canonical(meta), "store.json is not in the canonical encoding"

    blobs = {}
    if (store / "blobs").is_dir():
        for p in (store / "blobs").iterdir():
            assert p.is_file() and HEX64.fullmatch(p.name), f"unexpected entry {p}"
            data = p.read_bytes()
            assert sha(data) == p.name, f"blobs/{p.name} does not hash to its name (sha256 {sha(data)}, {len(data)} bytes)"
            blobs[p.name] = len(data)

    revisions = {}
    if (store / "scenes").is_dir():
        for d in (store / "scenes").iterdir():
            assert d.is_dir() and HEX64.fullmatch(d.name), f"unexpected entry {d}"
            assert sorted(x.name for x in d.iterdir()) == ["scene.json"], f"{d} holds more than its manifest"
            data = (d / "scene.json").read_bytes()
            assert sha(data) == d.name, f"scenes/{d.name}/scene.json hashes to {sha(data)}"
            m = strict_loads(data)
            assert data == canonical(m), f"scenes/{d.name}/scene.json is not canonical"
            assert set(m) == {"format", "scene", "files", "entities"} and m["format"] == "asrp-v1-revision/1"
            for b in [m["scene"]] + [f["blob"] for f in m["files"]]:
                assert blobs.get(b["sha256"]) == b["bytes"], f"version {d.name} names blob {b['sha256']} ({b['bytes']} bytes), not in the store"
            revisions[d.name] = m

    evs = {}
    if (store / "history").is_dir():
        for p in (store / "history").iterdir():
            assert p.is_file() and p.suffix == ".json", f"unexpected entry {p}"
            data = p.read_bytes()
            e = strict_loads(data)
            assert data == canonical(e), f"{p.name} is not canonical"
            assert set(e) == EVENT_KEYS, sorted(e)
            assert e["event_id"] == p.stem and is_uuid4(p.stem), p.name
            assert e["revision"] in revisions, f"event {p.stem} names version {e['revision']}, which is not complete in the store"
            evs[p.stem] = e
    return {"store_id": meta["store_id"], "revisions": revisions, "events": evs}
