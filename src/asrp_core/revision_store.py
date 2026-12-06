"""Read and publish immutable scene revisions and their history on disk."""

from __future__ import annotations

import ctypes
import errno
import hashlib
import json
import math
import ntpath
import os
import re
import shutil
import stat
import sys
import time
import unicodedata
from collections.abc import Callable
from contextlib import contextmanager, suppress
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING
from uuid import UUID, uuid4

if TYPE_CHECKING:
    from asrp_core.v1_revision import V1Revision

SCENE_NAME = "scene.json"
STORE_FORMAT = "asrp-store/1"
V1_REVISION_FORMAT = "asrp-v1-revision/1"
STORE_NAME = "store.json"
LABEL_MAX = 120
LABEL_FORBIDDEN = frozenset({"Cc", "Cf", "Zl", "Zp"})
HEX64 = re.compile(r"[a-f0-9]{64}")
SHARING_VIOLATION = 32
INSTALL_ATTEMPTS = 6
INSTALL_RETRY_DELAY = 0.05


class RevisionError(Exception):
    """Structured error shared by the store-backed commands."""

    def __init__(self, code: str, message: str, at=None, expected=None, actual=None):
        super().__init__(message)
        self.details = dict(code=code, message=message, at=None if at is None else str(at),
                            expected=expected, actual=actual)


def logical_path(name: str, reserved: frozenset[str] = frozenset()) -> str:
    """The one rule for a relative file name taken from a record (a scene reference or a name in a results record):
    forward-slash form, no empty, dot or dot-dot segment, no Windows device, and a first segment that
    is not one of `reserved` (lower-case names, compared case-insensitively). `ntpath.isreserved` also refuses a
    segment with a control or forbidden character or a trailing dot or space, but it reads `C:` or `C:x` as a drive
    and passes them, so a colon (drive letter, data stream) is refused here."""
    path = name.replace("\\", "/")
    parts = path.split("/")
    if (":" in path or any(part in ("", ".", "..") or ntpath.isreserved(part)
                           for part in parts)
            or parts[0].casefold() in reserved):
        raise RevisionError("invalid", "Unsafe or reserved relative file path", name)
    return path


def canonical(value) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
                      allow_nan=False).encode("utf-8")


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"Duplicate JSON key {key!r}")
        result[key] = value
    return result


def _finite_float(text):
    value = float(text)
    if not math.isfinite(value):
        raise ValueError(f"Non-finite JSON number {text}")
    return value


def strict_json(data: bytes, at):
    try:
        value = json.loads(data.decode("utf-8"), object_pairs_hook=_unique_object,
                           parse_float=_finite_float, parse_constant=_finite_float)
        # A UTF-8 decoder cannot see surrogate code points escaped inside JSON strings.
        json.dumps(value, ensure_ascii=False, allow_nan=False).encode("utf-8")
    except (ValueError, RecursionError) as exc:
        raise RevisionError("invalid", f"Invalid UTF-8 JSON: {exc}", at) from exc
    return value


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def verify_digest(data: bytes, expected: str, at) -> None:
    actual = sha256(data)
    if actual != expected:
        raise RevisionError("digest_mismatch", "SHA-256 differs", at, expected, actual)


def _path_for_comparison(path: Path) -> Path:
    if os.name == "nt":
        # Windows may return an extended path while a missing path is being created.
        name = str(path)
        if name.upper().startswith("\\\\?\\UNC\\"):
            return Path("\\\\" + name[8:])
        if name.startswith("\\\\?\\") and len(name) > 5 and name[5] == ":":
            return Path(name[4:])
    return path


def same_path(left: Path, right: Path) -> bool:
    return _path_for_comparison(left) == _path_for_comparison(right)


def _inside(root: Path, path: Path) -> Path:
    if not _path_for_comparison(path).is_relative_to(_path_for_comparison(root)):
        raise RevisionError("invalid", "File resolves outside the scene root", path)
    return path


def resolved_under(root: Path, relative: str) -> Path:
    try:
        path = (root / relative).resolve()
    except (RuntimeError, ValueError) as exc:
        raise RevisionError("invalid", f"Cannot resolve file: {exc}", relative) from exc
    return _inside(root, path)


def _windows_final_path(fd: int) -> Path:
    import msvcrt
    from ctypes import wintypes

    get_path = ctypes.WinDLL("kernel32", use_last_error=True).GetFinalPathNameByHandleW
    get_path.argtypes = (wintypes.HANDLE, wintypes.LPWSTR, wintypes.DWORD, wintypes.DWORD)
    get_path.restype = wintypes.DWORD
    handle = msvcrt.get_osfhandle(fd)
    size = get_path(handle, None, 0, 0)
    if not size:
        raise ctypes.WinError(ctypes.get_last_error())
    buffer = ctypes.create_unicode_buffer(size)
    length = get_path(handle, buffer, size, 0)
    if not 0 < length < size:
        raise ctypes.WinError(ctypes.get_last_error())
    return Path(buffer.value)


def _open_under(root: Path, path: Path) -> int:
    if os.name == "nt":
        fd = os.open(path, os.O_RDONLY | os.O_BINARY)
        try:
            _inside(root, _windows_final_path(fd))
        except BaseException:
            os.close(fd)
            raise
        return fd

    # Follow no links during the open itself. In-root links have already been resolved.
    *parents, leaf = path.relative_to(root).parts
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    directory = os.open(root, flags)
    try:
        for part in parents:
            next_directory = os.open(part, flags, dir_fd=directory)
            os.close(directory)
            directory = next_directory
        return os.open(leaf, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
    finally:
        os.close(directory)


def read_regular(root: Path, path: Path) -> bytes:
    try:
        if path == root or not stat.S_ISREG(path.stat().st_mode):
            raise RevisionError("invalid", "Expected a regular file", path)
        with os.fdopen(_open_under(root, path), "rb") as stream:
            if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
                raise RevisionError("invalid", "Expected a regular file", path)
            return stream.read()
    except FileNotFoundError as exc:
        raise RevisionError("missing", "File is missing", path) from exc


def is_uuid4(value) -> bool:
    if not isinstance(value, str):
        return False
    try:
        parsed = UUID(value)
    except ValueError:
        return False
    return parsed.version == 4 and str(parsed) == value


def valid_display_name(label) -> bool:
    return (isinstance(label, str) and bool(label.strip()) and len(label) <= LABEL_MAX
            and not any(unicodedata.category(c) in LABEL_FORBIDDEN for c in label))


def _store_path(root: Path, name: str) -> Path:
    target = root / name
    if not same_path(resolved_under(root, name), target):
        raise RevisionError("invalid", "Store paths must not redirect", target)
    return target


def _read(root: Path, name: str) -> bytes:
    path = _store_path(root, name)
    try:
        if not stat.S_ISREG(path.stat().st_mode):
            raise RevisionError("invalid", "Expected a regular file", path)
        return path.read_bytes()
    except FileNotFoundError as exc:
        raise RevisionError("missing", "File is missing", path) from exc


def _read_canonical(data: bytes, at) -> dict:
    value = strict_json(data, at)
    if not isinstance(value, dict) or canonical(value) != data:
        raise RevisionError("invalid", "Expected a canonical JSON object", at)
    return value


def open_store(root: Path, expected: str | None = None) -> str:
    """Read the identity of an existing store without making changes."""
    at = root / STORE_NAME
    value = _read_canonical(_read(root, STORE_NAME), at)
    if set(value) != {"format", "store_id"} or value["format"] != STORE_FORMAT or not is_uuid4(value["store_id"]):
        raise RevisionError("invalid", "Invalid scene store identity", at)
    identity = value["store_id"]
    if expected is not None and identity != expected:
        raise RevisionError("store_mismatch", "Store identity differs", at, expected, identity)
    return identity


def _mkdir(root: Path, name: str) -> Path:
    path = _store_path(root, name)
    path.mkdir(exist_ok=True)
    return _store_path(root, name)


@contextmanager
def _staging(root: Path):
    directory = _mkdir(root, ".stage") / str(uuid4())
    directory.mkdir()
    try:
        yield directory
    finally:
        with suppress(OSError):
            shutil.rmtree(directory)


def _sync(stream) -> None:
    stream.flush()
    os.fsync(stream.fileno())


def write_new(path: Path, data: bytes, *, halfway: Callable[[], None] | None = None) -> None:
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o600),
                   "wb") as stream:
        offset = 0
        if halfway is not None and len(data) > 1:
            offset = len(data) // 2
            stream.write(data[:offset])
            _sync(stream)
            halfway()
        stream.write(data[offset:])
        _sync(stream)
    verify_bytes(path.read_bytes(), data, path)


def verify_bytes(data: bytes, expected: bytes, at) -> None:
    if data != expected:
        verify_digest(data, sha256(expected), at)
        raise RevisionError("invalid", "Bytes differ despite matching SHA-256", at)


def _rename_exclusive(source: Path, target: Path) -> None:
    if os.name == "nt":
        # Windows rename fails if the destination already exists, for files and directories.
        source.rename(target)
    elif not source.is_dir():
        os.link(source, target)
    else:
        libc = ctypes.CDLL(None, use_errno=True)
        old, new = os.fsencode(source), os.fsencode(target)
        if sys.platform == "linux" and hasattr(libc, "renameat2"):
            result = libc.renameat2(-100, old, -100, new, 1)  # AT_FDCWD, RENAME_NOREPLACE
        elif sys.platform == "darwin":
            result = libc.renamex_np(old, new, 4)  # RENAME_EXCL
        else:
            raise RevisionError("io", "Exclusive directory rename is unavailable", target)
        if result:
            err = ctypes.get_errno()
            raise OSError(err, os.strerror(err), target)


def install_new(source: Path, target: Path) -> bool:
    for attempt in range(1, INSTALL_ATTEMPTS + 1):
        try:
            _rename_exclusive(source, target)
        except FileExistsError:
            return False
        except PermissionError as exc:
            if getattr(exc, "winerror", None) != SHARING_VIOLATION:
                raise
            if os.path.lexists(target):
                return False
            if attempt == INSTALL_ATTEMPTS:
                raise RevisionError("io", str(exc), target) from exc
            time.sleep(INSTALL_RETRY_DELAY)
        else:
            return True


def _store_for_import(root: Path, expected: str | None, *, initialize: bool):
    try:
        return open_store(root, expected)
    except RevisionError as exc:
        if exc.details["code"] != "missing" or expected is not None:
            raise
    for path in root.iterdir():
        if path.name == ".stage" and _store_path(root, path.name).is_dir():
            continue
        if path.name == ".writer.lock" and _store_path(root, path.name).is_file():
            continue
        # Another writer may have initialized the store during the directory scan.
        try:
            return open_store(root)
        except RevisionError as exc:
            if exc.details["code"] != "missing":
                raise
            raise RevisionError("invalid", "Non-empty folder has no scene store identity", root) from exc
    if not initialize:
        return None
    with _staging(root) as stage:
        data = canonical(dict(format=STORE_FORMAT, store_id=str(uuid4())))
        candidate = stage / STORE_NAME
        write_new(candidate, data)
        candidate.rename(root / STORE_NAME)
        return open_store(root)


@contextmanager
def _scene_writer(root: Path):
    import msvcrt

    lock = _store_path(root, ".writer.lock")
    if lock.exists() and not lock.is_file():
        raise RevisionError("invalid", "Expected a regular lock file", lock)
    with lock.open("a+b") as stream:
        stream.seek(0)
        try:
            msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError as exc:
            code = "store_busy" if exc.errno == errno.EACCES else "io"
            raise RevisionError(code, str(exc), lock) from exc
        yield


def _install_scene(staged: Path, target: Path) -> None:
    staged.rename(target)


def _manifest_bytes(root: Path, revision: str) -> bytes:
    if not HEX64.fullmatch(revision):
        raise RevisionError("invalid", "Invalid revision SHA-256", revision)
    name = f"scenes/{revision}/{SCENE_NAME}"
    target = root / name
    try:
        data = _read(root, name)
    except RevisionError as exc:
        if exc.details["code"] == "missing" and os.path.lexists(target.parent):
            raise RevisionError("invalid", "Published revision directory has no manifest", target) from exc
        raise
    verify_digest(data, revision, target)
    if {entry.name for entry in target.parent.iterdir()} != {SCENE_NAME}:
        raise RevisionError("invalid", "Revision directory must contain only its manifest", target.parent)
    return data


def _read_blob(root: Path, descriptor: dict) -> bytes:
    if (not isinstance(descriptor, dict) or not isinstance(descriptor.get("sha256"), str)
            or not HEX64.fullmatch(descriptor["sha256"]) or type(descriptor.get("bytes")) is not int
            or descriptor["bytes"] < 0):
        raise RevisionError("invalid", "Invalid blob descriptor", root / "blobs")
    digest = descriptor["sha256"]
    name = f"blobs/{digest}"
    data = _read(root, name)
    verify_digest(data, digest, root / name)
    if len(data) != descriptor["bytes"]:
        raise RevisionError("invalid", "Blob length differs", root / name, descriptor["bytes"], len(data))
    return data


def read_manifest(root: Path, revision: str) -> dict:
    return _read_canonical(_manifest_bytes(root, revision), root / "scenes" / revision / SCENE_NAME)


def read_revision(root: Path, revision: str, *, manifest: dict | None = None) -> V1Revision:
    """Verify an existing manifest against its declaration, entities and complete blob closure."""
    from asrp_core.v1_revision import FORMAT, SCENE_FORMAT, read_frozen_v1

    at = root / "scenes" / revision / SCENE_NAME
    if manifest is None:
        manifest = read_manifest(root, revision)
    if manifest.get("format_version") == "asrp-scene/2":
        raise RevisionError("unsupported_format", "This command requires a v1 revision",
                            "scene.json#/format_version", SCENE_FORMAT, "asrp-scene/2")
    if (set(manifest) != {"format", "scene", "files", "entities"} or manifest["format"] != FORMAT
            or not isinstance(manifest["files"], list) or not isinstance(manifest["entities"], list)):
        raise RevisionError("invalid", "Invalid v1 revision manifest", at)
    return read_frozen_v1(manifest, lambda descriptor: _read_blob(root, descriptor), at)


class TestBarrier:
    """One-shot coordination with a test parent through an inherited pipe."""

    def __init__(self):
        self.stage = os.environ.get("ASRP_TEST_BARRIER")
        self.pipe = os.environ.get("ASRP_TEST_BARRIER_PIPE")

    def callback(self, stage: str, path: Path, *, sha256=None, revision=None, event_id=None):
        if not self.pipe or self.stage != stage:
            return None

        def stop():
            self.stage = None
            fd = int(self.pipe)
            if os.name == "nt":
                import msvcrt

                fd = msvcrt.open_osfhandle(fd, os.O_WRONLY | os.O_BINARY)
            with os.fdopen(fd, "wb") as stream:
                stream.write(canonical(dict(stage=stage, pid=os.getpid(), path=str(path), sha256=sha256,
                                            revision=revision, event_id=event_id)) + b"\n")
                stream.flush()
            if not sys.stdin.buffer.read(1):
                os._exit(1)

        return stop

    def reach(self, stage: str, path: Path, **details) -> None:
        stop = self.callback(stage, path, **details)
        if stop is not None:
            stop()


def publish(root: Path, frozen: V1Revision, *, action: str, expected_store_id: str | None = None,
            parent_revision: str | None = None, note: str | None = None, source_hint: str | None = None) -> dict:
    """Install a frozen closure, then its manifest, then one event for this invocation."""
    if action == "edit" or expected_store_id is not None:
        open_store(root, expected_store_id)
    root.mkdir(parents=True, exist_ok=True)
    _store_for_import(root, expected_store_id, initialize=False)
    with _scene_writer(root):
        store_id = _store_for_import(root, expected_store_id, initialize=True)
        return _publish(root, frozen, action, parent_revision, note, source_hint, store_id)


def _publish(root, frozen, action, parent_revision, note, source_hint, store_id):
    manifest = canonical(frozen.manifest)
    revision = sha256(manifest)
    blobs = dict(frozen.blobs())
    barrier = TestBarrier()
    for name in ("blobs", "scenes", "history"):
        _mkdir(root, name)
    target = _store_path(root, f"scenes/{revision}")

    event_id = str(uuid4())
    event = dict(event_id=event_id, action=action, parent_revision=parent_revision, revision=revision,
                 time_utc=datetime.now(UTC).isoformat().replace("+00:00", "Z"), actor=None, note=note,
                 source_hint=source_hint,
                 source_json_sha256=frozen.manifest["scene"]["sha256"] if action == "import_v1" else None,
                 warnings=frozen.warnings)
    with _staging(root) as stage:
        event_file = stage / "event.json"
        write_new(event_file, canonical(event))
        destination_event = _store_path(root, f"history/{event_id}.json")
        if os.path.lexists(destination_event):
            raise RevisionError("conflict", "History event ID already exists", destination_event)
        for digest, data in blobs.items():
            name = f"blobs/{digest}"
            destination = _store_path(root, name)
            if os.path.lexists(destination):
                verify_bytes(_read(root, name), data, destination)
                continue
            candidate = stage / digest
            write_new(candidate, data, halfway=barrier.callback("blob_partial", candidate, sha256=digest))
            candidate.rename(destination)
            barrier.reach("blob_installed", destination, sha256=digest)

        candidate = stage / "revision"
        candidate.mkdir()
        staged_manifest = candidate / SCENE_NAME
        write_new(staged_manifest, manifest,
               halfway=barrier.callback("manifest_partial", staged_manifest, revision=revision))
        if os.path.lexists(target):
            verify_bytes(_manifest_bytes(root, revision), manifest, target / SCENE_NAME)
        else:
            _install_scene(candidate, target)
        barrier.reach("revision_installed", target, revision=revision)

        event_file.rename(destination_event)
        barrier.reach("event_installed", destination_event, revision=revision, event_id=event_id)
    return dict(store_id=store_id, revision=revision, event_id=event_id, warnings=frozen.warnings)
