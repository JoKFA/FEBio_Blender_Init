"""A session folder as a transaction store: one writer, private attempts, and publication in two steps.

    SESSION/.writer.lock        held (an OS byte lock) by the one `advance` or `clear-archive` that is writing
    SESSION/current.json        names the state the last accepted request produced or reused
    SESSION/states/<state id>/  published states; a folder appears whole, by one rename, and never changes again
                                (only `clear-archive` takes its `cache/` away)
    SESSION/work/<attempt>/     one attempt's private folder; `work/active.json` says how far it got

A killed writer leaves its lock file (the OS frees the lock itself), its attempt folder and `active.json` behind; none
of them blocks or misleads the next writer. Readers take no lock.
"""

import errno
import os
import shutil
from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4

from asrp_core import revision_store as store
from asrp_core.revision_store import RevisionError

LOCK = ".writer.lock"
CURRENT = "current.json"
CURRENT_FORMAT = "asrp-session-current/1"
CACHE = "cache"
ATTEMPT_RECORD = "attempt.json"
ATTEMPT_FORMAT = "asrp-work-attempt/1"
BINARY_SUFFIXES = {".dmp", ".xplt", ".npy"}
PARTIAL_SUFFIXES = {".part", ".partial", ".tmp"}


@contextmanager
def writer(session):
    """Hold the session's writer lock, or refuse at once with `session_busy` when another process holds it."""
    import msvcrt

    with (session / LOCK).open("a+b") as stream:
        stream.seek(0)
        try:
            msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError as exc:
            code = "session_busy" if exc.errno in (errno.EACCES, errno.EDEADLK) else "io"
            raise RevisionError(code, "Another advance or clear-archive is writing this session", LOCK) from exc
        yield


def replace_json(path, value):
    temp = path.with_name("." + str(uuid4()) + ".tmp")
    try:
        temp.write_bytes(store.canonical(value))
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def state_folder(session, state_id):
    return store.resolved_under(session, "states/" + state_id)


def set_current(session, session_id, state_id):
    """The second publication step. When it fails the state stays published and complete; the error says which state,
    and the same request again finds it and moves the pointer."""
    try:
        replace_json(session / CURRENT, dict(format=CURRENT_FORMAT, session_id=session_id, state_id=state_id))
    except OSError as exc:
        raise RevisionError("io", f"The state is published, but current.json could not be replaced: {exc}", CURRENT,
                            actual=state_id) from exc


class Attempt:
    """One attempt's private folder and its line in `work/active.json`."""

    def __init__(self, session, session_id, end_frame, order, report=None):
        self.id = str(uuid4())
        self.work = session / "work" / self.id
        self.folder = self.work / "solve"
        self.console = self.work / "solver-console.txt"  # outside FEBio's working folder
        self.active = session / "work" / "active.json"
        self.end_frame = end_frame
        self.report = report  # an optional caller's view of the same phases: `asrp run` prints them on stderr
        self.work.mkdir()
        self.record = dict(format=ATTEMPT_FORMAT, attempt_id=self.id, session_id=session_id, order=order,
                           phase="preparing", end_frame=end_frame, solver_pid=None)
        try:
            self._record()
            self.folder.mkdir()
        except BaseException:
            shutil.rmtree(self.work, ignore_errors=True)  # never an attempt folder without its record
            raise

    def _record(self, **members):
        self.record.update(members)
        replace_json(self.work / ATTEMPT_RECORD, self.record)

    def solver_started(self, pid):
        self._record(solver_pid=pid)

    def solver_stopped(self):
        self.record["solver_pid"] = None

    def solver_stop_failed(self, exc):
        self.record["solver_stop_error"] = str(exc)

    def phase(self, phase, done=None):
        replace_json(self.active, dict(attempt_id=self.id, phase=phase, last_frame=done, end_frame=self.end_frame))
        if self.report is not None:
            self.report(phase, done, self.end_frame)

    def publish(self, session, state_id):
        """The first publication step: the attempt's folder becomes the state, by one rename."""
        self._record(phase="publishing", state_id=state_id, solver_pid=None)
        if not store.install_new(self.folder, state_folder(session, state_id)):
            raise RevisionError("conflict", "State already published", state_id)

    def fail(self, phase, cause):
        if not self.folder.is_dir():
            return  # A successful rename followed by a pointer failure is already a published state.
        failures = []
        try:
            self.phase(phase)
        except OSError as exc:
            failures.append(str(exc))
        try:
            failures.extend(_trim_binaries(self.work, self.record))
        except OSError as exc:
            failures.append(str(exc))
        try:
            self._record(phase=phase, failure=str(cause) or phase, cleanup_errors=failures)
        except OSError as exc:
            if isinstance(cause, RevisionError):
                cause.details["message"] += f" (Could not write failure diagnostics: {exc})"

    def finish(self):
        self.active.unlink()
        self.console.unlink()
        (self.work / ATTEMPT_RECORD).unlink()
        self.work.rmdir()


def _plain_dir(path):
    return not path.is_symlink() and not path.is_junction() and path.is_dir()


def _still_running(pid):
    if type(pid) is not int or not 0 < pid <= 0xffffffff:
        return False
    # The recorded process can outlive a killed writer. Never touch its private outputs while it may still write.
    import ctypes
    from ctypes import wintypes

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.OpenProcess.argtypes = wintypes.DWORD, wintypes.BOOL, wintypes.DWORD
    kernel.OpenProcess.restype = wintypes.HANDLE
    handle = kernel.OpenProcess(0x100000, False, pid)  # SYNCHRONIZE only
    if not handle:
        return ctypes.get_last_error() != 87  # ERROR_INVALID_PARAMETER: no such process
    try:
        kernel.WaitForSingleObject.argtypes = wintypes.HANDLE, wintypes.DWORD
        kernel.WaitForSingleObject.restype = wintypes.DWORD
        return kernel.WaitForSingleObject(handle, 0) != 0  # WAIT_OBJECT_0: process exited
    finally:
        kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
        kernel.CloseHandle(handle)


def _trim_binaries(work, record):
    solve = work / "solve"
    if not _plain_dir(solve):
        return []
    if _still_running(record.get("solver_pid")):
        return ["Solver process may still hold the private outputs"]
    errors = []

    def walk_error(exc):
        errors.append(str(exc))

    for root, dirs, files in os.walk(solve, onerror=walk_error):
        folder = Path(root)
        dirs[:] = [name for name in dirs if _plain_dir(folder / name)]
        for name in files:
            path = folder / name
            suffix = path.suffix.casefold()
            if suffix in PARTIAL_SUFFIXES:
                suffix = path.with_suffix("").suffix.casefold()
            if suffix in BINARY_SUFFIXES:
                try:
                    if path.is_symlink() or path.is_junction():
                        continue
                    path.unlink()
                except OSError as exc:
                    errors.append(str(exc))
    return errors


def _attempts(work, session_id):
    for folder in work.iterdir():
        if not store.is_uuid4(folder.name) or not _plain_dir(folder):
            continue
        path = folder / ATTEMPT_RECORD
        if not path.is_file() or path.is_symlink() or path.is_junction():
            continue
        try:
            record = store.strict_json(store.read_regular(folder, path), str(path))
        except (OSError, RevisionError):
            continue
        if (isinstance(record, dict) and record.get("format") == ATTEMPT_FORMAT and record.get("attempt_id") == folder.name
                and record.get("session_id") == session_id and type(record.get("order")) is int and record["order"] >= 0):
            yield folder, record


def prune_attempts(session, session_id):
    """Under the writer lock, retain the latest failed or interrupted attempt, according to its persisted order."""
    work = session / "work"
    if not _plain_dir(work):
        raise RevisionError("invalid", "Expected a private work directory without links", "work")
    attempts = sorted(_attempts(work, session_id), key=lambda pair: (pair[1]["order"], pair[0].name), reverse=True)
    retained = False
    for folder, record in attempts:
        state_id = record.get("state_id")
        published = (record.get("phase") == "publishing" and isinstance(state_id, str) and store.HEX64.fullmatch(state_id)
                     and _plain_dir(session / "states" / state_id) and not os.path.lexists(folder / "solve"))
        if published:
            _remove_attempt(folder, record)
            continue
        if _still_running(record.get("solver_pid")):
            continue
        if not retained:
            retained = True
            phase = record.get("phase")
            if phase not in ("failed", "cancelled", "interrupted"):
                record.update(phase="interrupted", failure="Writer stopped before publishing the attempt")
            record["solver_pid"] = None
            try:
                record["cleanup_errors"] = _trim_binaries(folder, record)
            except OSError as exc:
                record["cleanup_errors"] = [str(exc)]
            _save_cleanup(folder, record)
        else:
            _remove_attempt(folder, record)
    _settle_active(work, {folder.name for folder, record in attempts if _still_running(record.get("solver_pid"))})
    return attempts[0][1]["order"] + 1 if attempts else 0


def _settle_active(work, running):
    """`work/active.json` of a writer that is gone must not keep saying how far it got (`solving`): it takes the phase
    its attempt now records, or goes when that attempt is gone. An attempt whose solver may still run is left."""
    active = work / "active.json"
    try:
        line = store.strict_json(store.read_regular(work, active), str(active))
    except (OSError, RevisionError):
        return  # absent or unreadable: nothing claims progress that can be trusted
    attempt = line.get("attempt_id") if isinstance(line, dict) else None
    if attempt in running:
        return
    record = work / str(attempt) / ATTEMPT_RECORD if isinstance(attempt, str) and store.is_uuid4(attempt) else None
    try:
        if record is None or not record.is_file():
            active.unlink(missing_ok=True)
        else:
            line["phase"] = store.strict_json(store.read_regular(record.parent, record), str(record))["phase"]
            replace_json(active, line)
    except (OSError, RevisionError, KeyError, TypeError):
        pass  # the next writer retries; nothing here is published


def _save_cleanup(folder, record):
    try:
        replace_json(folder / ATTEMPT_RECORD, record)
    except OSError:
        pass  # The existing record is still there for the next writer to retry.


def _remove_attempt(folder, record):
    try:
        # Remove the identifying record last, so partial deletion can be resumed after an interrupted sweep.
        for member in folder.iterdir():
            if member.name == ATTEMPT_RECORD:
                continue
            if member.is_symlink() or member.is_junction():
                raise OSError(f"Leaving linked member {member} in the abandoned attempt")
            if member.is_dir():
                shutil.rmtree(member)
            else:
                member.unlink()
        (folder / ATTEMPT_RECORD).unlink()
        folder.rmdir()
    except OSError as exc:
        if _plain_dir(folder):
            record["cleanup_errors"] = [str(exc)]
            _save_cleanup(folder, record)


def clear_cache(session, folder):
    """Take the restart cache out of a published state: one rename out of the state, then the delete, so the state
    never holds half a cache. Returns whether there was one."""
    work = session / "work"
    work.mkdir(exist_ok=True)
    for left in work.glob("cleared-*"):  # what an interrupted clear renamed out and did not finish deleting
        if store.is_uuid4(left.name.removeprefix("cleared-")) and _plain_dir(left):
            shutil.rmtree(left)
    cache = folder / CACHE
    if not os.path.lexists(cache):
        return False
    trash = work / ("cleared-" + str(uuid4()))
    os.rename(cache, trash)
    shutil.rmtree(trash)
    return True
