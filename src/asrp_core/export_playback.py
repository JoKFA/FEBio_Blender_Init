"""`asrp results export-playback`: one stream of a verified results manifest as a PC2 cache with a receipt
(SPEC section 6, first part).

The manifest is the one `results.inspect` returns, for a results.json, a complete old run or a stand-alone package;
nothing here derives a manifest of its own. The receipt carries what that manifest says about the selection; the
source array and the rest surface are read once from the root, checked against their File entries, and the PC2 is
the float32 rounding of the array (a float32 source is copied value for value). Both files are built in memory,
written to a private sibling of the output folder, read back and checked, and installed by one exclusive rename:
at every moment the output folder is absent or complete, and an existing one is only ever reused when its bytes
are exactly the ones this request produces.
"""

from __future__ import annotations

import os
import shutil
from contextlib import suppress
from pathlib import Path
from uuid import uuid4

import numpy as np

from asrp_core import legacy_results, results, results_bundle, revision_store, scene_view
from asrp_core.revision_store import RevisionError, canonical, sha256, strict_json

RECEIPT_FORMAT = "asrp-playback/2"
RECEIPT_NAME = "playback.json"
CACHE_NAME = "playback.pc2"
LAYERS = results_bundle.LAYERS
# evenly spaced seconds: each stays within this fraction of a frame of frame/fps
SECONDS_TOLERANCE = 1e-6


def _invalid(message: str, at=None, expected=None, actual=None) -> RevisionError:
    return RevisionError("invalid", message, at, expected, actual)


def _select(manifest: dict, object_id: str, surface_id: str, layer: str) -> tuple[dict, dict]:
    """(surface, stream) of the request. The object, the surface and the layer are taken literally: no prefix, key
    or file name stands in for an id, and a missing layer is never answered with another one."""
    surface = next((s for s in manifest["surfaces"]
                    if s["object_id"] == object_id and s["surface_id"] == surface_id), None)
    if surface is None:
        known = sorted(s["surface_id"] for s in manifest["surfaces"] if s["object_id"] == object_id)
        raise RevisionError("selection_mismatch",
                            f"Surface {surface_id!r} is not a surface of object {object_id!r} in these results",
                            "surfaces", known, surface_id)
    stream = next((s for s in manifest["streams"] if (s["object_id"], s["surface_id"], s["layer"])
                   == (object_id, surface_id, layer)), None)
    if stream is None:
        raise RevisionError("selection_mismatch", f"These results have no {layer!r} stream for object {object_id!r}",
                            "streams", None, layer)
    if not stream["available"]:
        raise RevisionError("layer_unavailable",
                            f"The {layer!r} layer of object {object_id!r} is not available: {stream['reason']}",
                            "streams", None, stream["reason"])
    return surface, stream


def _timeline(manifest: dict) -> tuple[float, list[int], list[float]]:
    """fps, absolute frames and seconds, when one PC2 can carry them: contiguous frames and evenly spaced seconds.
    Nothing is filled in or shifted."""
    timeline = manifest["timeline"]
    fps, frames, seconds = timeline["fps"], timeline["absolute_frames"], timeline["seconds"]
    at = "timeline"
    if not frames or len(frames) != len(seconds):
        raise _invalid("The timeline has no frames or its seconds do not match its frames", at)
    if any(frame != frames[0] + i for i, frame in enumerate(frames)):
        raise _invalid("The absolute frames are not consecutive, which one PC2 cannot carry", f"{at}/absolute_frames")
    if any(abs(second - (seconds[0] + i / fps)) > SECONDS_TOLERANCE / fps for i, second in enumerate(seconds)):
        raise _invalid("The seconds are not evenly spaced at 1/fps, which one PC2 cannot carry", f"{at}/seconds")
    return fps, frames, seconds


def _file(root: Path, ref: dict) -> bytes:
    """The bytes of a File entry, read once under the root and checked against its digest and length."""
    data = results.read_member(root, ref["path"])
    if sha256(data) != ref["sha256"]:
        raise RevisionError("digest_mismatch", "The file differs from the results manifest", ref["path"],
                            ref["sha256"], sha256(data))
    if len(data) != ref["bytes"]:
        raise _invalid("The file length differs from the results manifest", ref["path"], ref["bytes"], len(data))
    return data


def _rest(root: Path, surface: dict) -> tuple[list, list]:
    """The rest rows and polygons of the selected surface, from the file the manifest names, and equal to its
    reference fingerprint."""
    ref = surface["rest"]
    data = _file(root, ref)
    if ref["format"] == "obj":
        vertices, faces = scene_view.read_obj(data, ref["path"])
    elif ref["format"] == results_bundle.PLAYBACK_FORMAT:
        package = strict_json(data, ref["path"])
        vertices, faces = package["vertices"], package["faces"]
    else:
        raise RevisionError("unsupported_format", "The rest surface is in a format this export does not read",
                            ref["path"], ["obj", results_bundle.PLAYBACK_FORMAT], ref["format"])
    actual = scene_view.reference_sha256(vertices, faces)
    if actual != surface["reference_sha256"]:
        raise RevisionError("digest_mismatch", "The rest surface differs from its reference fingerprint", ref["path"],
                            surface["reference_sha256"], actual)
    return vertices, faces


def _pc2(root: Path, stream: dict, points: int, frames: int) -> tuple[bytes, bytes]:
    """(PC2 file bytes, bytes of the float32 payload) of the source array: rounded to float32 from float64, or the
    package's own float32 file."""
    ref = stream["array"]
    data = _file(root, ref)
    shape = (frames, points, 3)
    if stream["shape"] != list(shape):
        raise _invalid("The stream's shape does not fit the timeline and the rest surface", ref["path"], list(shape),
                       stream["shape"])
    if stream["dtype"] == "float32":
        values = results_bundle._read_pc2(data, ref["path"])
        if values.shape != shape:
            raise _invalid("The cache does not fit the timeline and the rest surface", ref["path"], list(shape),
                           list(values.shape))
        return data, data[results_bundle.PC2_HEAD.size:]
    if stream["dtype"] != "float64":
        raise _invalid("The stream is neither float32 nor float64", ref["path"], ["float32", "float64"], stream["dtype"])
    array = legacy_results._array(data, ref["path"], shape)
    with np.errstate(over="ignore"):
        rounded = array.astype("<f4")
    if not np.isfinite(rounded).all():
        raise _invalid("A value is beyond the float32 range and would become infinite", ref["path"])
    payload = rounded.tobytes()
    head = results_bundle.PC2_HEAD.pack(results_bundle.PC2_MAGIC, 1, points, 0.0, 1.0, frames)
    return head + payload, payload


def _build(src: Path, object_id: str, surface_id: str, layer: str, expect_sha256: str | None) -> tuple[bytes, bytes, dict]:
    """(receipt bytes, cache bytes, source float32 payload) of the request, or the error that refuses it."""
    read = results.inspect(src)
    if expect_sha256 is not None and read.sha256 != expect_sha256:
        raise RevisionError("digest_mismatch", "The results manifest differs from the expected digest", str(src),
                            expect_sha256, read.sha256)
    manifest = read.manifest
    root = (src.parent if src.is_file() else src).resolve()
    surface, stream = _select(manifest, object_id, surface_id, layer)
    fps, frames, seconds = _timeline(manifest)
    vertices, faces = _rest(root, surface)
    cache, payload = _pc2(root, stream, len(vertices), len(frames))
    receipt = {
        "format": RECEIPT_FORMAT, "results_sha256": read.sha256, "subject_kind": manifest["subject"]["kind"],
        "subject_id": manifest["subject"]["id"], "store_id": manifest["scene"]["store_id"],
        "revision": manifest["scene"]["revision"], "object_id": object_id, "surface_id": surface_id, "layer": layer,
        "producer": stream["producer"], "order_scope": surface["order_scope"],
        "reference_sha256": surface["reference_sha256"], "vertices_mm": vertices, "faces": faces,
        "coordinates": manifest["coordinates"], "fps": fps, "absolute_frames": frames, "seconds": seconds,
        "source_array_sha256": stream["array"]["sha256"], "shape": stream["shape"],
        "cache": {"path": CACHE_NAME, "format": "pc2/1", "bytes": len(cache), "sha256": sha256(cache)},
    }
    return canonical(receipt), cache, {"payload": payload, "points": len(vertices), "frames": len(frames)}


def _check_written(folder: Path, receipt: bytes, cache: bytes, expected: dict) -> None:
    """Read the two files back from disk: the receipt byte for byte, the cache by its header, its length and every
    float32 against the source's own rounding."""
    if (folder / RECEIPT_NAME).read_bytes() != receipt:
        raise _invalid("The receipt on disk differs from the one built", folder / RECEIPT_NAME)
    raw = (folder / CACHE_NAME).read_bytes()
    if raw != cache:
        raise _invalid("The cache on disk differs from the one built", folder / CACHE_NAME)
    magic, version, points, start, rate, samples = results_bundle.PC2_HEAD.unpack_from(raw)
    points_expected, frames_expected = expected["points"], expected["frames"]
    if ((magic, version, points, start, rate, samples)
            != (results_bundle.PC2_MAGIC, 1, points_expected, 0.0, 1.0, frames_expected)
            or len(raw) != 32 + 12 * frames_expected * points_expected):
        raise _invalid("The cache header or length is wrong", folder / CACHE_NAME)
    if raw[results_bundle.PC2_HEAD.size:] != expected["payload"] or not np.isfinite(
            np.frombuffer(raw, dtype="<f4", offset=results_bundle.PC2_HEAD.size)).all():
        raise _invalid("The cache holds values that are not the float32 of the source", folder / CACHE_NAME)


def _result(receipt: bytes) -> dict:
    parsed = strict_json(receipt, RECEIPT_NAME)
    return {"manifest": RECEIPT_NAME, "receipt_sha256": sha256(receipt), "results_sha256": parsed["results_sha256"]}


def _existing(out: Path, receipt: bytes, cache: bytes) -> dict:
    """The output folder is there: reuse it when it holds exactly this export, otherwise refuse and change nothing."""
    if not out.is_dir():
        raise RevisionError("conflict", "The output path exists and is not a folder", out)
    names = sorted(entry.name for entry in out.iterdir())
    if names != sorted([RECEIPT_NAME, CACHE_NAME]):
        raise RevisionError("conflict", "The output folder exists and does not hold exactly one export", out,
                            sorted([RECEIPT_NAME, CACHE_NAME]), names)
    have_receipt, have_cache = (out / RECEIPT_NAME).read_bytes(), (out / CACHE_NAME).read_bytes()
    if have_receipt == receipt and have_cache == cache:
        return _result(receipt)
    # Say whether the folder is damaged or holds another request: a damaged one disagrees with itself.
    try:
        recorded = strict_json(have_receipt, out / RECEIPT_NAME)
        expected = recorded["cache"]["sha256"] if isinstance(recorded, dict) else None
        self_consistent = canonical(recorded) == have_receipt and expected == sha256(have_cache)
    except (RevisionError, KeyError, TypeError):
        self_consistent = False
    if not self_consistent:
        raise RevisionError("digest_mismatch", "The existing export is damaged: its files disagree with each other",
                            out, sha256(receipt), sha256(have_receipt))
    raise RevisionError("conflict", "The output folder holds an export of another request", out)


def export(src: Path, object_id: str, surface_id: str, layer: str, out: Path,
           expect_sha256: str | None = None) -> dict:
    """Export one stream; returns {manifest, receipt_sha256, results_sha256}. D is created by one rename, or an
    identical one is reused."""
    receipt, cache, expected = _build(src, object_id, surface_id, layer, expect_sha256)
    if os.path.lexists(out):
        return _existing(out, receipt, cache)
    out.parent.mkdir(parents=True, exist_ok=True)
    stage = out.parent / f".{out.name}.{uuid4().hex}.partial"
    stage.mkdir()
    try:
        revision_store._write(stage / CACHE_NAME, cache)
        revision_store._write(stage / RECEIPT_NAME, receipt)
        _check_written(stage, receipt, cache, expected)
        if revision_store._install(stage, out):
            return _result(receipt)
    finally:
        with suppress(OSError):
            shutil.rmtree(stage)
    return _existing(out, receipt, cache)  # another request, or the same one, got there first
