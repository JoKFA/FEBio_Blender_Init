"""The results manifest of a stand-alone old playback package (SPEC 5.2 item 3), read only.

A package is a playback.json of format asrp-playback/1 and the PC2 caches it names. Every number is taken from the
bytes: the PC2 headers and lengths decide the frame and point counts, and playback.json is only checked against
them. Each file is read once and its bytes are used for both the digest and the checks.
"""

from __future__ import annotations

import math
from io import BytesIO
from pathlib import Path

import numpy as np

from asrp_core import playback, results
from asrp_core.playback import PC2_HEAD, PC2_MAGIC
from asrp_core.revision_store import RevisionError, canonical, sha256, strict_json
from asrp_core.scene_view import reference_sha256

PLAYBACK_FORMAT = playback.FORMAT
OBJECT_ID = "bundle.object"
SURFACE_ID = "bundle.surface"
PRODUCER = "legacy.pc2"
LAYERS = ("physics", "final")
NO_FINAL = "package_declares_no_final_layer"
BUNDLE_ONLY_NOTE = "Bundle only — original scene point order unverified"
RESERVED = {results.PLAYBACK_NAME, results.RESULTS_NAME, results.REQUIRED_NAME, *results.RUN_RECORDS}


def finite_number(value) -> bool:
    """A JSON number that is a finite float; a huge integer that no float can hold is not one."""
    if not isinstance(value, int | float) or isinstance(value, bool):
        return False
    try:
        return math.isfinite(float(value))
    except OverflowError:
        return False


def is_index(value) -> bool:
    """A JSON integer, not a boolean."""
    return isinstance(value, int) and not isinstance(value, bool)


def playback_object(raw: bytes, at: str) -> dict:
    """The format dispatch of a playback.json, shared by every reader: an object of format asrp-playback/1 that is
    not an external reference package (a top-level `topology`, ruling 16)."""
    pb = strict_json(raw, at)
    if not isinstance(pb, dict) or not isinstance(pb.get("format"), str):
        raise RevisionError("invalid", "playback.json is an object with a format", at)
    if pb["format"] != PLAYBACK_FORMAT:
        raise RevisionError("unsupported_format", "Unknown playback format", at, PLAYBACK_FORMAT, pb["format"])
    if "topology" in pb:
        raise RevisionError("unsupported_format", "An external reference package is not an ASRP result", at)
    return pb


def read_npy(data: bytes, at: str, shape: tuple[int, int, int]) -> np.ndarray:
    """A .npy file strictly: the npy format only, no pickle, no trailing bytes, little-endian float64 of the given
    shape, finite."""
    stream = BytesIO(data)
    try:
        array = np.lib.format.read_array(stream, allow_pickle=False)
    except (ValueError, EOFError) as exc:
        raise RevisionError("invalid", f"Not a readable .npy array: {exc}", at) from exc
    if stream.read(1):
        raise RevisionError("invalid", "Bytes follow the array", at)
    if array.dtype != np.dtype("<f8"):
        raise RevisionError("invalid", "The array is not float64", at, "float64", str(array.dtype))
    if array.shape != shape:
        raise RevisionError("invalid", "The array's shape differs from the trajectory and the display mesh", at, list(shape),
                       list(array.shape))
    if not np.isfinite(array).all():
        raise RevisionError("invalid", "The array holds a NaN or infinite value", at)
    return array


def check_rest(pb: dict) -> None:
    """playback.json's rest surface: non-empty rows of three finite numbers, faces of at least three distinct rows
    inside the vertices."""
    at = results.PLAYBACK_NAME
    vertices, faces = pb.get("vertices"), pb.get("faces")
    if not isinstance(vertices, list) or not vertices:
        raise RevisionError("invalid", "vertices must be a non-empty list", f"{at}#/vertices")
    for row, vertex in enumerate(vertices):
        if not isinstance(vertex, list) or len(vertex) != 3 or not all(finite_number(c) for c in vertex):
            raise RevisionError("invalid", "Each vertex is three finite numbers", f"{at}#/vertices/{row}")
    if not isinstance(faces, list) or not faces:
        raise RevisionError("invalid", "faces must be a non-empty list", f"{at}#/faces")
    for row, face in enumerate(faces):
        if (not isinstance(face, list) or len(face) < 3 or not all(is_index(i) for i in face)
                or len(set(face)) != len(face)):
            raise RevisionError("invalid", "Each face lists at least three distinct vertex indices",
                                f"{at}#/faces/{row}")
        if not all(0 <= i < len(vertices) for i in face):
            raise RevisionError("invalid", "A face index is outside the vertices", f"{at}#/faces/{row}",
                                f"0..{len(vertices) - 1}", face)


def _declared_caches(pb: dict) -> dict[str, str]:
    """layer -> relative path, from "cache" and the optional "versions"."""
    at = results.PLAYBACK_NAME
    cache = results.check_member_name(pb.get("cache"), f"{at}#/cache")
    versions = pb.get("versions")
    if versions is None:
        layers = {"physics": cache}
    else:
        if not isinstance(versions, dict) or "physics" not in versions or not set(versions) <= set(LAYERS):
            raise RevisionError("invalid", "versions holds physics and optionally final", f"{at}#/versions")
        layers = {layer: results.check_member_name(name, f"{at}#/versions/{layer}")
                  for layer, name in versions.items()}
        if layers["physics"] != cache:
            raise RevisionError("invalid", "cache and versions.physics name different files",
                                f"{at}#/versions/physics", cache, layers["physics"])
    seen: dict[str, str] = {}
    for layer, name in layers.items():
        key = name.casefold()
        if key in RESERVED or key in seen:
            raise RevisionError("invalid", "A cache name repeats or collides with another file",
                                f"{at}#/versions/{layer}", actual=name)
        seen[key] = layer
    return layers


def read_pc2(data: bytes, name: str) -> np.ndarray:
    """The one strict, read-only PC2 check: magic, version 1, positive counts, start 0, rate 1, exact length, finite
    values. Returns the float32 values (samples, points, 3)."""
    if len(data) < PC2_HEAD.size:
        raise RevisionError("invalid", "Shorter than a PC2 header", name, actual=len(data))
    magic, version, points, start, rate, samples = PC2_HEAD.unpack_from(data)
    if magic != PC2_MAGIC:
        raise RevisionError("invalid", "Not a PC2 file", name)
    if version != 1:
        raise RevisionError("invalid", "Unknown PC2 version", name, 1, version)
    if points <= 0 or samples <= 0:
        raise RevisionError("invalid", "A PC2 file holds at least one point and one sample", name,
                            actual={"points": points, "samples": samples})
    if not start == 0.0 or not rate == 1.0:
        # a NaN or infinite header value is reported as text: a JSON error object cannot hold it as a number
        found = {key: value if math.isfinite(value) else repr(value) for key, value in (("start", start), ("rate", rate))}
        raise RevisionError("invalid", "A cache starts at 0.0 with sample rate 1.0", name, {"start": 0.0, "rate": 1.0},
                            found)
    length = PC2_HEAD.size + 12 * points * samples
    if len(data) != length:
        raise RevisionError("invalid", "The length does not fit the header", name, length, len(data))
    values = np.frombuffer(data, dtype="<f4", offset=PC2_HEAD.size).reshape(samples, points, 3)
    if not np.isfinite(values).all():
        raise RevisionError("invalid", "The cache holds a NaN or infinite value", name)
    return values



def read_bundle(root: Path) -> results.ResultsRead:
    at = results.PLAYBACK_NAME
    raw = results.read_member(root, at)
    pb = playback_object(raw, at)
    if pb.get("units") != "mm":
        raise RevisionError("invalid", "Units must be mm", f"{at}#/units", "mm", pb.get("units"))
    fps = pb.get("fps")
    if not finite_number(fps) or fps <= 0:
        raise RevisionError("invalid", "fps must be a positive finite number", f"{at}#/fps", actual=fps)
    check_rest(pb)
    layers = _declared_caches(pb)

    refs = {at: results.file_ref(at, PLAYBACK_FORMAT, raw)}
    arrays: dict[str, np.ndarray] = {}
    for layer, name in layers.items():
        data = results.read_member(root, name)
        arrays[layer] = read_pc2(data, name)
        refs[name] = results.file_ref(name, "pc2/1", data)

    frames, points = arrays["physics"].shape[:2]
    if not is_index(pb.get("frame_count")) or pb["frame_count"] != frames:
        # expected is what the bytes give, actual is what playback.json claims
        raise RevisionError("invalid", "frame_count differs from the frames in the cache", f"{at}#/frame_count",
                            frames, pb.get("frame_count"))
    for layer, array in arrays.items():
        if array.shape[:2] != (frames, len(pb["vertices"])):
            raise RevisionError("invalid", "The cache does not fit the rest surface", layers[layer],
                                [frames, len(pb["vertices"])], list(array.shape[:2]))

    evidence = [refs[path] for path in sorted(refs)]
    # timeline.fps is always a float, even when playback.json holds an integer: the manifest bytes (and so H) must
    # not depend on how the old writer spelled the number. The writer of complete results must do the same.
    fps = float(fps)
    seconds = [i / fps for i in range(frames)]
    if not all(math.isfinite(x) for x in seconds):
        raise RevisionError("invalid", "fps is too small for the frame times to be finite", f"{at}#/fps", actual=fps)
    rest = refs[at]
    streams = []
    for layer in LAYERS:
        stream = {"object_id": OBJECT_ID, "surface_id": SURFACE_ID, "layer": layer, "available": layer in layers,
                  "reason": None, "producer": None, "header": None, "array": None, "dtype": None, "shape": None,
                  "first_row": None}
        if layer in layers:
            stream.update(producer=PRODUCER, header=rest, array=refs[layers[layer]], dtype="float32",
                          shape=[frames, points, 3], first_row=0)
        else:
            stream["reason"] = NO_FINAL
        streams.append(stream)
    manifest = {
        "format": results.FORMAT,
        "subject": {"kind": "legacy_bundle", "id": "legacy-bundle." + sha256(canonical(evidence)),
                    "recorded_run_id": None, "session_id": None, "state_id": None, "parent_state_id": None,
                    "build_id": None, "absent_reason": "not_recorded_by_v1", "continuable": False},
        "scene": {"store_id": None, "revision": None, "verification": "unavailable"},
        "coordinates": dict(results.COORDINATES),
        "producer": {"adapter": results.ADAPTER, "software": None},
        "evidence": evidence,
        "status": {"execution": "unknown", "plausibility_passed": None, "verification_scope": "bundle_only",
                   "warnings": [BUNDLE_ONLY_NOTE]},
        "timeline": {"fps": fps, "absolute_frames": list(range(frames)), "seconds": seconds},
        "surfaces": [{"object_id": OBJECT_ID, "surface_id": SURFACE_ID,
                      "reference_sha256": reference_sha256(pb["vertices"], pb["faces"]), "rest": rest,
                      "order_scope": "bundle_only"}],
        "streams": streams,
        "rigid_tracks": [],
    }
    return results.ResultsRead(manifest, results.manifest_digest(manifest))
