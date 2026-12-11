"""Shared helpers of the T-55 contract tests (no tests here). The scene, segments and stand-in solver are those of
tests/t47_session.py; expected values come from docs/decisions/ADR-66.md and the interface pages, never from the code."""

import json
import shutil
import struct
from pathlib import Path

import c02_support as c
import numpy as np
import t47_session as ts

CODES_STDERR = c.ERROR_KEYS


def refusal(proc, code: str | None = None, exit_code: int = 1) -> dict:
    """A refused command: the exit code, nothing on stdout, and an error object as the LAST line of stderr (progress
    lines may come before it). `code` is the documented code, or None where the page names none."""
    assert proc.returncode == exit_code, f"exit {proc.returncode}\nstdout: {proc.stdout}\nstderr: {proc.stderr}"
    assert proc.stdout == "", f"a refused command printed on stdout: {proc.stdout!r}"
    lines = [x for x in proc.stderr.splitlines() if x.strip()]
    assert lines, "a refusal must say why on stderr"
    err = json.loads(lines[-1])
    assert set(err) == CODES_STDERR, err
    if code is not None:
        assert err["code"] == code, err
    return err


def world(factory):
    return ts.shared_world(factory)


def short(w, *parts) -> Path:
    """A fresh path under the world's folder, short enough for the 100-character session limit."""
    w.counter += 1
    return Path(w.tmp, *parts, f"{w.counter:03d}")


def copy_session(w, s) -> ts.Session:
    out = ts.Session(short(w, "c"), s.created)
    out.path.parent.mkdir(parents=True, exist_ok=True)
    shutil.copytree(s.path, out.path)
    out.states = dict(s.states)
    return out


def results_path(s, name) -> Path:
    return ts.sd(s, name) / "results.json"


def manifest(s, name) -> dict:
    return json.loads(results_path(s, name).read_bytes())


def array_of(s, name, object_id, layer):
    m = manifest(s, name)
    (st,) = [x for x in m["streams"] if x["object_id"] == object_id and x["layer"] == layer and x["available"]]
    return np.load(ts.sd(s, name) / st["array"]["path"], allow_pickle=False), st["surface_id"]


def read_pc2(path: Path):
    raw = Path(path).read_bytes()
    magic, version, points, start, rate, samples = struct.unpack("<12siiffi", raw[:32])
    data = np.frombuffer(raw[32:], dtype="<f4").reshape(samples, points, 3)
    return {"points": points, "start": start, "rate": rate, "samples": samples}, data
