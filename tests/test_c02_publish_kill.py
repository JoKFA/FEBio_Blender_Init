"""C02 / T-44 ticket 002: a publish (`asrp scene import-v1`) killed at any of its stages leaves a store the next
process can read, and a retry publishes one complete version with its own event.

Spec: .local/scratch/t44/spec.md section 2 (stage on the same volume under .stage/<uuid>/, then install without
overwriting, in order: blobs, the version folder holding only its manifest, the event; readers look only at the
official paths; a target that already exists is checked byte for byte and a damaged one is left as it is and
reported) and section 8 (named barriers, a real process killed at each, no sleeps, an independent reread).

How a child is held at a stage (the test-only entry point these tests define for the production command):

    ASRP_TEST_BARRIER       the stage name: blob_partial, blob_installed, manifest_partial, revision_installed or
                            event_installed. The child stops the first time it reaches that stage.
    ASRP_TEST_BARRIER_PIPE  an inherited, writable pipe: on Windows the OS handle value (open it with
                            msvcrt.open_osfhandle), elsewhere the file descriptor number.

At the stage the child writes ONE line to that pipe, C-encoded JSON and a LF, and flushes it:

    {"stage": <name>, "pid": <os.getpid() of the process doing the writes>, "path": <absolute path, see below>,
     "sha256": <the blob's H for blob_*, else null>, "revision": <R from manifest_partial on, else null>,
     "event_id": <the event's id at event_installed, else null>}

    blob_partial        path = the staged blob file under <store>/.stage/, written in part (more than 0 bytes,
                        fewer than the blob has), its written bytes on disk
    blob_installed      path = <store>/blobs/<H>, installed
    manifest_partial    path = the staged manifest file under <store>/.stage/, written in part
    revision_installed  path = <store>/scenes/<R>, installed; no event yet
    event_installed     path = <store>/history/<event_id>.json, installed; nothing printed on stdout yet

Then it blocks reading one byte from its standard input. One byte: it carries on. End of file: it exits at once
without writing anything more. The test either kills the process named by "pid" (TerminateProcess / SIGKILL,
so no finally block and no exit handler runs) once it has the line, or writes one byte to let it finish.

Expected values: the manifests and blobs of the scenes these tests build, computed with the standard library
(tests/c02_support.py), never the product's output. After a kill the store is read again by a freshly started
Python process running check_store, which hashes every blob and every manifest at the official paths.
"""

import ctypes
import json
import os
import signal
import subprocess
import sys
import threading
from pathlib import Path

import pytest
from c02_support import (
    REPO,
    S1,
    S1_INVENTORY,
    S1_REVISION,
    argv,
    check_store,
    check_store_in_new_process,
    env,
    error,
    events,
    expected_blobs,
    import_v1,
    imported,
    manifest,
    official_files,
    sha,
    snapshot,
    variant,
)

STAGES = ("blob_partial", "blob_installed", "manifest_partial", "revision_installed", "event_installed")
WINDOWS = sys.platform == "win32"
WAIT_S = 120  # how long a held child may take to reach its stage; only a broken child ever waits this long


def _kernel32():
    from ctypes import wintypes
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.OpenProcess.restype = wintypes.HANDLE
    k.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    k.TerminateProcess.argtypes = (wintypes.HANDLE, wintypes.UINT)
    k.WaitForSingleObject.argtypes = (wintypes.HANDLE, wintypes.DWORD)
    k.GetExitCodeProcess.argtypes = (wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD))
    k.CloseHandle.argtypes = (wintypes.HANDLE,)
    return k


def filesystem(path: Path) -> str:
    """The file system of the volume `path` is on (for the record the spec asks for)."""
    if not WINDOWS:
        return "posix"
    name = ctypes.create_unicode_buffer(64)
    ok = ctypes.windll.kernel32.GetVolumeInformationW(ctypes.c_wchar_p(path.anchor), None, 0, None, None, None, name, 64)
    return name.value if ok else "unknown"


class Held:
    """`asrp scene import-v1 <source> --store <store>` started as a real process, to be held at `stage`."""

    def __init__(self, source: Path, store: Path, stage: str):
        self.stage = stage
        self.read_end, write_end = os.pipe()
        if WINDOWS:
            import msvcrt
            handle = msvcrt.get_osfhandle(write_end)
            os.set_handle_inheritable(handle, True)
            value = str(handle)
            extra = {"startupinfo": subprocess.STARTUPINFO(lpAttributeList={"handle_list": [handle]})}
        else:
            os.set_inheritable(write_end, True)
            value = str(write_end)
            extra = {"pass_fds": (write_end,)}
        self.proc = subprocess.Popen(
            argv("scene", "import-v1", source, "--store", store), cwd=REPO,
            env=env({"ASRP_TEST_BARRIER": stage, "ASRP_TEST_BARRIER_PIPE": value}),
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, **extra)
        os.close(write_end)  # from here on only the child holds the write end: its death is end of file
        self.line = None
        self.killed_exit = None

    def report(self) -> dict:
        """Wait for the child's one line (never a sleep: a blocking read with a deadline)."""
        box = {}

        def read():
            buf = b""
            while not buf.endswith(b"\n"):
                c = os.read(self.read_end, 1)
                if not c:
                    break
                buf += c
            box["line"] = buf

        t = threading.Thread(target=read, daemon=True)
        t.start()
        t.join(WAIT_S)
        if t.is_alive():
            self.proc.kill()
            pytest.fail(f"the child did not reach stage {self.stage} within {WAIT_S} s")
        if not box["line"].endswith(b"\n"):
            out, err = self.proc.communicate(timeout=WAIT_S)
            pytest.fail(f"the child ended before it reached stage {self.stage} (exit {self.proc.returncode}); "
                        f"pipe: {box['line']!r}\nstdout: {out.decode('utf-8', 'replace')}\nstderr: {err.decode('utf-8', 'replace')}")
        self.line = json.loads(box["line"].decode("utf-8"))
        assert isinstance(self.line, dict) and self.line.get("stage") == self.stage, self.line
        assert {"stage", "pid", "path", "sha256", "revision", "event_id"} <= set(self.line), self.line
        return self.line

    def kill(self) -> None:
        """Kill the process that wrote the line, and see it gone."""
        pid = self.line["pid"]
        if WINDOWS:
            k = _kernel32()
            h = k.OpenProcess(0x0001 | 0x00100000 | 0x1000, False, pid)  # TERMINATE | SYNCHRONIZE | QUERY_LIMITED
            assert h, f"process {pid} named on the pipe is not running"
            try:
                assert k.TerminateProcess(h, 9)
                assert k.WaitForSingleObject(h, 30_000) == 0, f"process {pid} did not end"
                from ctypes import wintypes
                code = wintypes.DWORD()
                k.GetExitCodeProcess(h, ctypes.byref(code))
                self.killed_exit = code.value
            finally:
                k.CloseHandle(h)
        else:
            os.kill(pid, signal.SIGKILL)
            self.killed_exit = -signal.SIGKILL
        out, _ = self.proc.communicate(timeout=60)  # the launcher, if any, ends with it
        os.close(self.read_end)
        assert out == b"", f"a killed publish printed a success: {out!r}"

    def release(self) -> subprocess.CompletedProcess:
        out, err = self.proc.communicate(input=b"g", timeout=600)
        os.close(self.read_end)
        return subprocess.CompletedProcess(self.proc.args, self.proc.returncode, out.decode("utf-8"), err.decode("utf-8"))

    def stop(self) -> None:
        if self.proc.poll() is None:
            self.proc.kill()
            self.proc.communicate()


@pytest.fixture
def held():
    started = []

    def start(source, store, stage):
        h = Held(source, store, stage)
        started.append(h)
        return h

    yield start
    for h in started:
        h.stop()


def _staged(store: Path, path: Path) -> None:
    assert path.resolve().is_relative_to((store / ".stage").resolve()), f"{path} is not in the store's staging area"


def _prefix(path: Path, full: bytes) -> None:
    """A partly written staged file: more than nothing, less than all, and the right bytes so far."""
    data = path.read_bytes()
    assert 0 < len(data) < len(full), f"{path}: {len(data)} of {len(full)} bytes is not a partial write"
    assert data == full[:len(data)], f"{path}: the bytes written so far are not the start of the file"


def _record(store: Path, held_child: Held, state: dict) -> None:
    print("C02 kill record:", json.dumps({
        "filesystem": filesystem(store), "stage": held_child.stage, "pid": held_child.line["pid"],
        "killed_exit": held_child.killed_exit, "official_files": official_files(store),
        "revisions": sorted(state["revisions"]), "events": sorted(state["events"])}))


@pytest.fixture
def store_with_a(tmp_path):
    store = tmp_path / "store"
    a = imported(import_v1(S1, store))
    assert a["revision"] == S1_REVISION
    return store, a


# --- acceptance 1 and 2: kill at each stage, reread, retry ---------------------------------------------------------


@pytest.mark.parametrize("stage", STAGES)
def test_killed_at_a_stage_the_store_stays_complete_and_a_retry_publishes_once(tmp_path, store_with_a, held, stage):
    store, a = store_with_a
    a_files = snapshot(store)
    src = variant(tmp_path / "b", "jaw.obj", "variant B")
    want = manifest(src, S1_INVENTORY)
    r_b = sha(want)
    b_blobs = expected_blobs(src, S1_INVENTORY)
    assert r_b != S1_REVISION and len(set(b_blobs) - {Path(p).name for p in a_files}) == 2  # two new blobs

    child = held(src, store, stage)
    line = child.report()
    path = Path(line["path"])
    # while it is held: is it where it says it is?
    if stage == "blob_partial":
        assert line["sha256"] in b_blobs
        _staged(store, path)
        _prefix(path, b_blobs[line["sha256"]])
    elif stage == "blob_installed":
        assert line["sha256"] in b_blobs and path == store / "blobs" / line["sha256"]
        assert path.read_bytes() == b_blobs[line["sha256"]]
    elif stage == "manifest_partial":
        assert line["revision"] == r_b
        _staged(store, path)
        _prefix(path, want)
    elif stage == "revision_installed":
        assert line["revision"] == r_b and path == store / "scenes" / r_b
        assert (path / "scene.json").read_bytes() == want
    else:
        assert line["revision"] == r_b and path == store / "history" / f"{line['event_id']}.json"
    child.kill()

    # a new reader, after the death, on the official paths only: a freshly started process
    state = check_store_in_new_process(store)
    _record(store, child, state)
    for rel, data in a_files.items():
        assert (store / rel).read_bytes() == data, f"{rel} of the earlier version changed"
    new_events = set(state["events"]) - {a["event_id"]}
    if stage in ("blob_partial", "blob_installed", "manifest_partial"):
        assert r_b not in state["revisions"] and not new_events
    elif stage == "revision_installed":
        assert r_b in state["revisions"] and not new_events
    else:
        assert r_b in state["revisions"] and new_events == {line["event_id"]}
        assert state["events"][line["event_id"]]["revision"] == r_b

    out = imported(import_v1(src, store))  # the retry
    assert (out["revision"], out["store_id"]) == (r_b, a["store_id"])
    state = check_store(store)
    assert set(state["revisions"]) == {S1_REVISION, r_b}
    assert (store / "scenes" / r_b / "scene.json").read_bytes() == want
    for h, data in b_blobs.items():
        assert (store / "blobs" / h).read_bytes() == data
    assert set(state["events"]) == {a["event_id"], out["event_id"]} | new_events
    assert out["event_id"] not in new_events
    for rel, data in a_files.items():
        assert (store / rel).read_bytes() == data


def test_two_identical_imports_at_once_into_an_empty_store_give_one_identity_and_one_version(tmp_path, held):
    store = tmp_path / "store"  # does not exist: both may try to create it
    one, two = held(S1, store, "manifest_partial"), held(S1, store, "manifest_partial")
    one.report()
    two.report()  # both are inside a publish of the same version at the same time
    for c in (one, two):
        c.proc.stdin.write(b"g")
        c.proc.stdin.flush()
    first, second = imported(one.release()), imported(two.release())
    state = check_store(store)
    assert first["store_id"] == second["store_id"] == state["store_id"]
    assert first["revision"] == second["revision"] == S1_REVISION and list(state["revisions"]) == [S1_REVISION]
    assert set(state["events"]) == {first["event_id"], second["event_id"]} and first["event_id"] != second["event_id"]


def test_two_different_children_published_at_once_are_both_reachable(tmp_path, store_with_a, held):
    store, a = store_with_a
    a_files = snapshot(store)
    b = variant(tmp_path / "b", "jaw.obj", "variant B")
    c = variant(tmp_path / "c", "skull.obj", "variant C")
    hb, hc = held(b, store, "manifest_partial"), held(c, store, "manifest_partial")
    hb.report()
    hc.report()
    for h in (hb, hc):
        h.proc.stdin.write(b"g")
        h.proc.stdin.flush()
    ob, oc = imported(hb.release()), imported(hc.release())
    state = check_store(store)
    assert ob["revision"] == sha(manifest(b, S1_INVENTORY)) and oc["revision"] == sha(manifest(c, S1_INVENTORY))
    assert set(state["revisions"]) == {S1_REVISION, ob["revision"], oc["revision"]}
    assert set(state["events"]) == {a["event_id"], ob["event_id"], oc["event_id"]}
    for rel, data in a_files.items():
        assert (store / rel).read_bytes() == data


# --- acceptance 3: a damaged target with the same name is neither overwritten nor called missing ------------------


def test_a_retry_over_a_damaged_published_manifest_reports_it_and_leaves_it(tmp_path, store_with_a, held):
    store, a = store_with_a
    src = variant(tmp_path / "b", "jaw.obj", "variant B")
    r_b = sha(manifest(src, S1_INVENTORY))
    child = held(src, store, "revision_installed")
    child.report()
    child.kill()
    target = store / "scenes" / r_b / "scene.json"
    data = target.read_bytes()
    at = data.index(b'"bytes":') + len(b'"bytes":')
    bad = data[:at] + bytes([data[at] ^ 1]) + data[at + 1:]  # one digit of a length, same size
    target.write_bytes(bad)
    before = events(store)
    err = error(import_v1(src, store), 1)
    assert err["code"] == "digest_mismatch", err  # not "missing", not a silent repair
    assert (err["expected"], err["actual"]) == (r_b, sha(bad))
    assert target.read_bytes() == bad and events(store) == before


def test_an_import_over_a_damaged_shared_blob_reports_it_and_leaves_it(tmp_path, store_with_a):
    store, a = store_with_a
    h = sha((S1 / "skull.obj").read_bytes())  # B shares skull.obj with A
    path = store / "blobs" / h
    data = path.read_bytes()
    bad = data[:-2] + bytes([data[-2] ^ 1]) + data[-1:]
    path.write_bytes(bad)
    src = variant(tmp_path / "b", "jaw.obj", "variant B")
    r_b = sha(manifest(src, S1_INVENTORY))
    before = events(store)
    err = error(import_v1(src, store), 1)
    assert err["code"] == "digest_mismatch", err
    assert (err["expected"], err["actual"]) == (h, sha(bad))
    assert path.read_bytes() == bad and events(store) == before
    assert not (store / "scenes" / r_b).exists()  # no version without its whole closure


# --- a failure after the event is installed does not turn a published import into a reported failure ------------


@pytest.mark.skipif(not WINDOWS, reason="an open file blocks its folder's removal only on Windows")
def test_a_staging_folder_that_cannot_be_removed_after_the_event_does_not_fail_the_import(tmp_path, store_with_a, held):
    """Held at event_installed, the test opens a file inside the child's own staging folder (as an indexer or a
    virus scanner may) and keeps it open while the child finishes: removing the staging folder then fails. The
    import is published all the same, so the command must still exit 0 with that revision and that event."""
    store, a = store_with_a
    before = {p.name for p in (store / ".stage").iterdir()} if (store / ".stage").is_dir() else set()
    src = variant(tmp_path / "b", "jaw.obj", "variant B")
    r_b = sha(manifest(src, S1_INVENTORY))
    child = held(src, store, "event_installed")
    line = child.report()
    mine = [p for p in (store / ".stage").iterdir() if p.is_dir() and p.name not in before]
    assert len(mine) == 1, f"expected one staging folder of this publish under .stage, found {mine}"
    with open(mine[0] / "held-open.bin", "wb") as blocker:  # Python opens without delete sharing
        blocker.write(b"x")
        blocker.flush()
        out = imported(child.release())
    assert (out["revision"], out["event_id"], out["store_id"]) == (r_b, line["event_id"], a["store_id"])
    state = check_store_in_new_process(store)
    assert set(state["events"]) == {a["event_id"], line["event_id"]} and r_b in state["revisions"]
