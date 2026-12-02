"""Read-only access to a results manifest (SPEC section 5): the single dispatch behind `asrp results inspect`.

`inspect` takes what the user gave (a results.json, or a folder) and decides which reader owns it. Nothing here
writes: no store, no results.json, no cache. This module also holds the small helpers every reader shares (safe
member names, files read under the root, the File entry); readers for complete run folders and for results.json
files plug into `_read_results_file` and `_read_run_folder` below.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import NamedTuple

from asrp_core import revision_store
from asrp_core.revision_store import RevisionError, canonical, logical_path, sha256, strict_json

FORMAT = "asrp-results/1"
RESULTS_NAME = "results.json"
REQUIRED_NAME = "results-required.json"
REQUIRED_FORMAT = "asrp-results-required/1"
PLAYBACK_NAME = "playback.json"
RUN_RECORDS = ("provenance.json", "run_report.json")
MANIFEST_FIELDS = {"format", "subject", "scene", "coordinates", "producer", "evidence", "status", "timeline",
                   "surfaces", "streams", "rigid_tracks"}
COORDINATES = {"length_unit": "mm", "up": "Z", "space": "world", "vertex_order": "source_rows_0_based"}
ADAPTER = "asrp-legacy-results/1"


class ResultsRead(NamedTuple):
    """What `inspect` returns: the manifest and the digest `--expect-sha256` is checked against."""

    manifest: dict
    sha256: str


def manifest_digest(manifest: dict) -> str:
    """H of a virtual manifest: SHA-256 of its canonical encoding."""
    return sha256(canonical(manifest))


def file_ref(path: str, fmt: str, data: bytes) -> dict:
    """File={path,format,bytes,sha256} over the whole original file (SPEC 5.1)."""
    return {"path": path, "format": fmt, "bytes": len(data), "sha256": sha256(data)}


def check_member_name(name, at) -> str:
    """A name from a record, as a safe relative path inside the root. The shared rule is
    `revision_store.logical_path`; a results record also may not use backslashes, a colon (drive letter, data
    stream), control characters, or a segment that ends in a dot or a space (an alias on Windows)."""
    if not isinstance(name, str) or not name:
        raise RevisionError("invalid", "Expected a file name", at)
    try:
        if "\\" in name or ":" in name or any(ord(c) < 32 for c in name):
            raise RevisionError("invalid", "")
        path = logical_path(name)
        if any(part.endswith((".", " ")) for part in path.split("/")):
            raise RevisionError("invalid", "")
    except RevisionError as exc:
        raise RevisionError("invalid", "File name is not a plain relative path inside the folder", at,
                            actual=name) from exc
    return path


def read_member(root: Path, name: str) -> bytes:
    """The bytes of one regular file under root, opened so that a link cannot lead out of it. Errors point at
    the relative name, never at an absolute path."""
    try:
        return revision_store.read_regular(root, revision_store.resolved_under(root, name))
    except RevisionError as exc:
        details = exc.details
        raise RevisionError(details["code"], details["message"], name, details["expected"], details["actual"]) from exc


def read_json_member(root: Path, name: str) -> object:
    return strict_json(read_member(root, name), name)


def inspect(target: Path) -> ResultsRead:
    """Dispatch on the kind of input. An explicit results.json that is absent is `missing`; a folder with a
    results.json is read strictly and never falls back; without one the order is: results-required marker, run
    records, and only then a stand-alone playback package."""
    if not target.exists():
        raise RevisionError("missing", "Nothing to read at this path", target)
    if target.is_file():
        if target.name.casefold() == RESULTS_NAME:
            return _read_results_file(target.resolve().parent, target.name)
        raise RevisionError("unsupported_format", "Give a results.json or a results folder", target)
    root = target.resolve()
    if os.path.lexists(root / RESULTS_NAME):
        return _read_results_file(root, RESULTS_NAME)
    if os.path.lexists(root / REQUIRED_NAME):
        marker = read_json_member(root, REQUIRED_NAME)
        if marker != {"format": REQUIRED_FORMAT}:
            raise RevisionError("invalid", "Unreadable results-required marker", REQUIRED_NAME,
                                REQUIRED_FORMAT, marker.get("format") if isinstance(marker, dict) else None)
        raise RevisionError("missing", "The results manifest of this run has not been published", RESULTS_NAME)
    found = next((record for record in RUN_RECORDS if os.path.lexists(root / record)), None)
    if found is not None:
        return _read_run_folder(root, found)
    if os.path.lexists(root / PLAYBACK_NAME):
        from asrp_core import results_bundle

        return results_bundle.read_bundle(root)
    raise RevisionError("missing", "No results manifest, run records or playback package in this folder",
                        PLAYBACK_NAME)


def _read_results_file(root: Path, name: str) -> ResultsRead:
    """A published results.json: strict read; the full verification belongs to the reader of complete runs."""
    value = read_json_member(root, name)
    if not isinstance(value, dict) or not isinstance(value.get("format"), str):
        raise RevisionError("invalid", "A results file is a JSON object with a format", name)
    if value["format"] != FORMAT:
        raise RevisionError("unsupported_format", "Unknown results format", name, FORMAT, value["format"])
    absent = sorted(MANIFEST_FIELDS - set(value))
    if absent:
        raise RevisionError("invalid", f"Results file lacks {', '.join(absent)}", name)
    raise RevisionError("unsupported_format", "Reading published results files is not available yet", name)


def _read_run_folder(root: Path, record: str) -> ResultsRead:
    """A folder with run records (`record` is one that was found): read by the legacy-run reader, never as a
    stand-alone package."""
    raise RevisionError("unsupported_format", "Reading a run folder is not available yet", record)
