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
from uuid import uuid4

from asrp_core import revision_store as store
from asrp_core.revision_store import RevisionError

LOCK = ".writer.lock"
CURRENT = "current.json"
CURRENT_FORMAT = "asrp-session-current/1"
CACHE = "cache"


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

    def __init__(self, session, end_frame):
        self.id = str(uuid4())
        self.work = session / "work" / self.id
        self.folder = self.work / "solve"
        self.console = self.work / "solver-console.txt"  # outside FEBio's working folder
        self.active = session / "work" / "active.json"
        self.end_frame = end_frame
        self.folder.mkdir(parents=True)

    def phase(self, phase, done=None):
        replace_json(self.active, dict(attempt_id=self.id, phase=phase, last_frame=done, end_frame=self.end_frame))

    def publish(self, session, state_id):
        """The first publication step: the attempt's folder becomes the state, by one rename."""
        if not store.install_new(self.folder, state_folder(session, state_id)):
            raise RevisionError("conflict", "State already published", state_id)

    def finish(self):
        self.active.unlink()
        self.console.unlink()
        self.work.rmdir()


def clear_cache(session, folder):
    """Take the restart cache out of a published state: one rename out of the state, then the delete, so the state
    never holds half a cache. Returns whether there was one."""
    work = session / "work"
    work.mkdir(exist_ok=True)
    for left in work.glob("cleared-*"):  # what an interrupted clear renamed out and did not finish deleting
        shutil.rmtree(left)
    cache = folder / CACHE
    if not os.path.lexists(cache):
        return False
    trash = work / ("cleared-" + str(uuid4()))
    os.rename(cache, trash)
    shutil.rmtree(trash)
    return True
