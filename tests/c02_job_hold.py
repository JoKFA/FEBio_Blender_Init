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
