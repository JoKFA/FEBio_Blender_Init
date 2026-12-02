"""Hold a real `asrp run` started by the Blender add-on at a named test barrier (T-44 ticket 016's tests).

    <python> tests/c02_job_hold.py <hold folder> <stage> -- <the command line the add-on built>

tests/blender_c02_job_owner.py puts this in front of the command line the add-on hands to subprocess.Popen for a run,
keeping the add-on's own stdout/stderr pipe, so the add-on reads the real command's lines as it would without it. The
add-on starts its child with stdin from the null device and passes no handle, so the test barrier of
tests/test_c02_publish_kill.py (ASRP_TEST_BARRIER, ASRP_TEST_BARRIER_PIPE: the child writes one JSON line at the stage,
then blocks reading one byte from its stdin) cannot reach the real command through it; this script is that barrier's
parent instead. It starts the command unchanged with the barrier's two variables, an inherited pipe and a stdin of its
own, and talks to the test through files in the hold folder (nothing is printed: stdout belongs to the add-on):

    shim.json     {"pid"} of this process, written first
    child.json    {"pid"} of the command it started
    reached.json  the barrier line, as the child wrote it, once it arrives (written to a temporary name, then renamed)
    release       created by the test: one byte goes to the child's stdin, it carries on
    kill          created by the test: the process named by the line's "pid" is terminated (no finally block runs)
    exit.json     {"code"} when the command has ended; this process then exits with the same code

Standard library only (it runs under Blender's own Python). A hold that is never released ends after HOLD_LIMIT_S
with the command killed, so a broken test leaves no process behind for long.
"""

import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

HOLD_LIMIT_S = 900.0
WINDOWS = sys.platform == "win32"


def command_index(argv: list) -> int | None:
    """Where the core's command word sits in a command line the add-on built (None when it is not a core command):
    `uv run [--no-sync] --project <repo> asrp <command> ...` (session.core_command): the argument after `asrp`, which is
    the argument that follows the project argument; or `python -m asrp_core.cli <command> ...`; or a whole argument
    `asrp` / `asrp.exe` (a path ending in it). A folder named asrp inside another argument (--project E:/x/asrp) never
    counts: --project is skipped with its value."""
    argv = [str(a) for a in argv]
    if "--project" in argv:
        i = argv.index("--project") + 2  # the program uv runs: asrp
        if i + 1 < len(argv) and Path(argv[i]).name.lower() in ("asrp", "asrp.exe"):
            return i + 1
        return None
    for i, a in enumerate(argv):
        if a == "asrp_core.cli" or Path(a).name.lower() in ("asrp", "asrp.exe"):
            return i + 1 if i + 1 < len(argv) else None
    return None


def canonical(value) -> bytes:
    """C of spec section 1."""
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode("utf-8")


def sha(data: bytes) -> str:
    import hashlib

    return hashlib.sha256(data).hexdigest()


def run_hint(store: Path, run_dir: Path) -> str:
    """Spec 7: relative to the store on the store's drive, an absolute path otherwise."""
    store, run_dir = Path(os.path.realpath(store)), Path(os.path.realpath(run_dir))
    if store.drive.lower() != run_dir.drive.lower():
        return str(run_dir)
    return Path(os.path.relpath(run_dir, store)).as_posix()


def write_record(store: Path, request: dict, run_dir: Path, results_sha256: str) -> Path:
    """A complete job record in the format of spec 7 (S/jobs/<job_id>.json), naming `run_dir`."""
    path = Path(store) / "jobs" / f"{request['job_id']}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(canonical({"format": "asrp-job/1", "request": request, "status": "complete",
                                "run_hint": run_hint(store, run_dir), "results_sha256": results_sha256,
                                "diagnostic": None}))
    return path


def plant_job(store, source_run, dest, request: dict, future: bool = False, record: bool = True) -> dict:
    """A finished job built faithfully from a real job's run folder (as tests/test_c02_job_mailbox.py plants one): the folder
    copied to `dest`, its job-binding.json rewritten for `request` (request_sha256 = SHA-256 of C(request), spec 7), the
    manifest's evidence entry for it re-digested, results.json written in C; then, with `record`, the complete record. With
    `future`, results.json gets a file time one day ahead (a time that must decide nothing, ruling 97). The motion bytes stay
    the source run's, so request["trajectory_sha256"] must be theirs."""
    import shutil

    dest = Path(dest)
    shutil.copytree(source_run, dest)
    jb = canonical({"format": "asrp-run-job/1", "job_id": request["job_id"], "request_sha256": sha(canonical(request))})
    (dest / "job-binding.json").write_bytes(jb)
    manifest = json.loads((dest / "results.json").read_bytes())
    manifest["evidence"] = [dict(f, bytes=len(jb), sha256=sha(jb)) if f["path"] == "job-binding.json" else f
                            for f in manifest["evidence"]]
    data = canonical(manifest)
    (dest / "results.json").write_bytes(data)
    if future:
        later = time.time() + 86400
        os.utime(dest / "results.json", (later, later))
    if record:
        write_record(store, request, dest, sha(data))
    return {"run_dir": str(dest), "H": sha(data), "job_id": request["job_id"]}


def put(folder: Path, name: str, value) -> None:
    tmp = folder / (name + ".tmp")
    tmp.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, folder / name)


def terminate(pid: int) -> None:
    if WINDOWS:
        import ctypes

        k = ctypes.WinDLL("kernel32", use_last_error=True)
        k.OpenProcess.restype = ctypes.c_void_p
        k.OpenProcess.argtypes = (ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32)
        k.TerminateProcess.argtypes = (ctypes.c_void_p, ctypes.c_uint)
        k.CloseHandle.argtypes = (ctypes.c_void_p,)
        h = k.OpenProcess(0x0001, False, pid)  # PROCESS_TERMINATE
        if h:
            k.TerminateProcess(h, 9)
            k.CloseHandle(h)
    else:
        import signal

        os.kill(pid, signal.SIGKILL)


def main(argv: list[str]) -> int:
    folder, stage, cmd = Path(argv[0]), argv[1], argv[argv.index("--") + 1:]
    folder.mkdir(parents=True, exist_ok=True)
    put(folder, "shim.json", {"pid": os.getpid()})
    read_end, write_end = os.pipe()
    if WINDOWS:
        import msvcrt

        handle = msvcrt.get_osfhandle(write_end)
        os.set_handle_inheritable(handle, True)
        value, extra = str(handle), {"startupinfo": subprocess.STARTUPINFO(lpAttributeList={"handle_list": [handle]})}
    else:
        os.set_inheritable(write_end, True)
        value, extra = str(write_end), {"pass_fds": (write_end,)}
    env = {**os.environ, "ASRP_TEST_BARRIER": stage, "ASRP_TEST_BARRIER_PIPE": value}
    child = subprocess.Popen(cmd, env=env, stdin=subprocess.PIPE, **extra)  # stdout/stderr: the add-on's pipe
    os.close(write_end)
    put(folder, "child.json", {"pid": child.pid})
    line: dict = {}

    def read() -> None:
        buf = b""
        while not buf.endswith(b"\n"):
            c = os.read(read_end, 1)
            if not c:
                return
            buf += c
        line.update(json.loads(buf.decode("utf-8")))
        put(folder, "reached.json", line)

    threading.Thread(target=read, daemon=True).start()
    t0, released, killed = time.monotonic(), False, False
    while child.poll() is None:
        if line and not released and (folder / "release").exists():
            try:
                child.stdin.write(b"x")
                child.stdin.flush()
            except OSError:
                pass
            released = True
        if line and not killed and (folder / "kill").exists():
            terminate(int(line["pid"]))
            killed = True
        if time.monotonic() - t0 > HOLD_LIMIT_S:
            child.kill()
            break
        time.sleep(0.05)
    code = child.wait()
    put(folder, "exit.json", {"code": code, "released": released, "killed": killed})
    return code


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
