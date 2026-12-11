"""T-55 deep audit (ADR-66 point 3; store-and-results-interface.md 2.5): `asrp results inspect RESULTS --deep` on a live
session state recomputes physics and display arrays from the evidence, rereads model.log, rewrites model.feb from the
build and compares it byte for byte; any mismatch is refused and the first one is named. Synthetic scene and stand-in
solver of tests/t47_session.py. Every tamper below leaves the files the ordinary read-back checks (manifest-listed
evidence and arrays) alone, or reseals them, so only the deep path can tell. Waits for: `--deep`."""

import json
import re
import shutil

import c02_support as c
import pytest
import t47_session as ts
import test_t55_support as sup


@pytest.fixture(scope="module")
def w(tmp_path_factory):
    return sup.world(tmp_path_factory)


@pytest.fixture(scope="module")
def chain(w):
    return ts.session(w, "t55audit", chain=("root", "a"))


def deep(s, name, **kw):
    return c.cli("results", "inspect", sup.results_path(s, name), "--deep", **kw)


def test_a_sound_root_and_child_pass_and_return_the_same_manifest_as_the_ordinary_read(w, chain):
    for name in ("root", "a"):
        assert c.ok(deep(chain, name)) == c.ok(c.cli("results", "inspect", sup.results_path(chain, name)))


def test_deep_needs_no_continuation_cache(w, chain):
    copy = sup.copy_session(w, chain)
    for name in ("root", "a"):
        c.ok(ts.clear(copy, name, w.env))
    assert c.ok(deep(copy, "a"))["subject"]["state_id"] == chain.states["a"]


def edit(path, old: bytes, new: bytes):
    data = path.read_bytes()
    assert old in data, (path, old)
    path.write_bytes(data.replace(old, new, 1))


def reseal(d, name=None):
    """Reseal what the ordinary read-back checks: the changed solver file's reference in attempt.json#/solver_files,
    then attempt.json's own entry in results.json#/evidence. The ordinary read then passes, so only the deep path can
    tell (2026-12-11: the first version left the references stale and was refused as digest_mismatch before --deep)."""
    attempt_path, manifest_path = d / "attempt.json", d / "results.json"
    if name is not None:
        attempt = json.loads(attempt_path.read_bytes())
        (ref,) = [r for r in attempt["solver_files"] if r["path"] == name]
        data = (d / name).read_bytes()
        ref["sha256"], ref["bytes"] = c.sha(data), len(data)
        attempt_path.write_bytes(c.canonical(attempt))
    manifest = json.loads(manifest_path.read_bytes())
    (entry,) = [e for e in manifest["evidence"] if e["path"] == "attempt.json"]
    data = attempt_path.read_bytes()
    entry["sha256"], entry["bytes"] = c.sha(data), len(data)
    manifest_path.write_bytes(c.canonical(manifest))
    ordinary = c.cli("results", "inspect", manifest_path)
    assert ordinary.returncode == 0, ordinary.stderr


def tamper_feb(d):
    (d / "model.feb").write_bytes((d / "model.feb").read_bytes() + b"\n")  # one more byte, nothing else


def tamper_log(d):
    edit(d / "model.log", b"Restart point created", b"Restart point crated")


def tamper_positions(d):
    text = (d / "positions.txt").read_text(encoding="utf-8")
    row = re.search(r"^(\d+),(-?[\d.]+)", text, re.M)
    edit(d / "positions.txt", row.group(0).encode(), f"{row.group(1)},{float(row.group(2)) + 0.001:.12g}".encode())


# a tamper, the file it names first, the documented code (the log: "日志不满足求解终止或末时规则报 solver_failed")
TAMPERS = {"model_feb": (tamper_feb, "model.feb", "invalid"), "model_log": (tamper_log, "model.log", "solver_failed"),
           "node_text": (tamper_positions, "positions.txt", "invalid")}


@pytest.mark.parametrize("case", sorted(TAMPERS))
def test_each_changed_piece_of_evidence_is_refused_at_its_own_file(w, chain, case):
    """Each of the three files is resealed after the change: a deep path that skipped the rewrite, the log or the node
    text would pass the tampered state."""
    copy = sup.copy_session(w, chain)
    tamper, where, code = TAMPERS[case]
    tamper(ts.sd(copy, "a"))
    reseal(ts.sd(copy, "a"), where)
    err = sup.refusal(deep(copy, "a"), code)
    assert where in str(err["at"]) or where in err["message"], err


def test_a_child_whose_parent_inputs_are_gone_is_missing_and_points_at_the_parent(w, chain):
    copy = sup.copy_session(w, chain)
    shutil.rmtree(ts.sd(copy, "root"))
    err = sup.refusal(deep(copy, "a"), "missing")
    assert chain.states["root"] in json.dumps(err)


def test_a_state_package_is_unsupported_and_says_to_use_the_live_state(w, chain):
    package = sup.short(w, "x")
    c.ok(c.cli("results", "export-state", sup.results_path(chain, "a"), "--out", package))
    err = sup.refusal(c.cli("results", "inspect", package / "results.json", "--deep"), "unsupported")
    assert "live" in err["message"].lower() or "session" in err["message"].lower() or "活" in err["message"], err


def numpy_key(doc, path=()):
    """The (path, value) of the first key naming numpy in a JSON document: how the attempt records the numpy version
    is the implementation's choice (the page says only that it is recorded at publication, not in the identity)."""
    if isinstance(doc, dict):
        for k, v in doc.items():
            if "numpy" in k.lower():
                return (*path, k), v
            hit = numpy_key(v, (*path, k))
            if hit:
                return hit
    return None


def test_another_numpy_version_is_unsupported_naming_numpy_not_invalid(w, chain):
    """R-2: an array recomputed under another numpy may differ in the last bit without the evidence being altered."""
    copy = sup.copy_session(w, chain)
    d = ts.sd(copy, "a")
    attempt = json.loads((d / "attempt.json").read_bytes())
    hit = numpy_key(attempt)
    assert hit is not None, "the attempt record must carry the numpy version of publication"
    keys, value = hit
    node = attempt
    for k in keys[:-1]:
        node = node[k]
    node[keys[-1]] = "0.0.1"
    (d / "attempt.json").write_bytes(c.canonical(attempt))
    reseal(d)
    err = sup.refusal(deep(copy, "a"), "unsupported")
    assert "numpy" in (err["message"] + str(err["at"])).lower()
