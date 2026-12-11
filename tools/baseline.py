"""Seal and compare ASRP runs using only the CLI and its on-disk files."""

import argparse
import hashlib
import json
import math
import os
import shutil
import struct
import subprocess
import sys
import tempfile
from pathlib import Path, PureWindowsPath

import numpy as np

REPO = Path(__file__).resolve().parents[1]
FORMAT = "asrp-baseline/1"
MANIFEST = "baseline.json"
INPUTS = "inputs"
# Scene runs write this file for FEBio and include it in provenance's input inventory.
GENERATED_SOLVER_INPUT = "model.feb"
LAYERS = {"physics": "playback.pc2", "final": "playback_final.pc2"}
PC2_HEADER = struct.Struct("<12siiffi")
THREAD_VARIABLES = {"OMP_NUM_THREADS", "MKL_NUM_THREADS"}
VERDICTS = ("inputs", "geometry", "pc2", "environment")


def display_path(layer: str) -> str:
    return f"{layer}/display.npy"


def read_object(path: Path) -> dict:
    try:
        record = json.loads(path.read_text(encoding="utf-8"))
    except ValueError as e:
        raise ValueError(f"{path}: {e}") from e
    if not isinstance(record, dict):
        raise ValueError(f"{path}: expected a JSON object")
    return record


def write_json(path: Path, record: dict) -> None:
    path.write_text(json.dumps(record, indent=2, ensure_ascii=True, allow_nan=False) + "\n",
                    encoding="utf-8", newline="\n")


def sha256(path: Path) -> str:
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def inside(root: Path, name: str) -> Path:
    path = Path(name)
    windows = PureWindowsPath(name)
    if (not path.parts or path.anchor or windows.anchor or ".." in windows.parts
            or ".." in path.parts or not (root / path).resolve().is_relative_to(root.resolve())):
        raise ValueError(f"unsafe relative path: {name!r}")
    return root / path


def validate_coordinates(path: Path, array: np.ndarray) -> np.ndarray:
    if array.ndim != 3 or array.shape[2] != 3 or not all(array.shape):
        raise ValueError(f"{path}: expected nonempty (frames, vertices, 3), got {array.shape}")
    finite = np.isfinite(array)
    if not finite.all():
        frame, vertex, component = np.unravel_index(finite.argmin(), array.shape)
        raise ValueError(f"{path}: nonfinite value at frame {frame}, vertex {vertex}, component {'xyz'[component]}")
    return array


def read_display(path: Path) -> np.ndarray:
    try:
        array = np.load(path, allow_pickle=False)
    except (EOFError, ValueError) as e:
        raise ValueError(f"{path}: {e}") from e
    if isinstance(array, np.lib.npyio.NpzFile):
        array.close()
        raise ValueError(f"{path}: expected a float64 NPY array")
    if array.dtype.kind != "f" or array.dtype.itemsize != 8:
        raise ValueError(f"{path}: expected float64, got {array.dtype}")
    return validate_coordinates(path, array)


def read_pc2(path: Path) -> np.ndarray:
    raw = path.read_bytes()
    if len(raw) < PC2_HEADER.size:
        raise ValueError(f"{path}: incomplete PC2 header")
    magic, version, vertices, start, step, frames = PC2_HEADER.unpack_from(raw)
    if (magic, version, start, step) != (b"POINTCACHE2\0", 1, 0.0, 1.0):
        raise ValueError(f"{path}: expected PC2 v1 with start 0 and step 1")
    if frames < 1 or vertices < 1 or len(raw) != PC2_HEADER.size + 12 * frames * vertices:
        raise ValueError(f"{path}: invalid PC2 length for {frames} frames and {vertices} vertices")
    array = np.frombuffer(raw, dtype="<f4", offset=PC2_HEADER.size).reshape(frames, vertices, 3)
    return validate_coordinates(path, array)


def shape_difference(sealed: tuple, new: tuple) -> dict:
    return {"error": "different frame or vertex count",
            "sealed_frames": sealed[0], "new_frames": new[0],
            "sealed_vertices": sealed[1], "new_vertices": new[1]}


def listed_inputs(prov: dict) -> dict:
    inputs = prov.get("inputs")
    if not isinstance(inputs, dict) or not {"scene.json", "trajectory.json"} <= inputs.keys():
        raise ValueError("provenance.json: expected inputs including scene.json and trajectory.json")
    return inputs


def require_complete(prov: dict) -> None:
    status = prov.get("status", "<missing>")
    if status != "complete":
        raise ValueError(f"provenance.json: expected run status 'complete', got {status!r}")


def run_environment(prov: dict) -> tuple[dict, dict]:
    software, parameters = prov.get("software"), prov.get("parameters")
    threads = parameters.get("febio_env") if isinstance(parameters, dict) else None
    return software if isinstance(software, dict) else {}, threads if isinstance(threads, dict) else {}


def seal_inputs(run_dir: Path, seal: Path, inputs: dict) -> dict:
    digests = {}
    for name, metadata in inputs.items():
        dst = inside(seal / INPUTS, name)
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(inside(run_dir, name), dst)
        digest = sha256(dst)
        if not isinstance(metadata, dict) or digest != metadata.get("sha256"):
            raise ValueError(f"{name}: input does not match the run's recorded SHA-256")
        digests[name] = digest
    return digests


def seal_results(run_dir: Path, seal: Path) -> dict:
    results = {}
    for layer, cache in LAYERS.items():
        name = display_path(layer)
        if layer == "final" and not (run_dir / name).exists() and not (run_dir / cache).exists():
            continue
        array = read_display(run_dir / name)
        counts = {"frames": array.shape[0], "vertices": array.shape[1]}
        results[name] = counts
        if (run_dir / cache).exists():
            result = judge_cache(inside(run_dir, cache), array)
            if not result["passed"]:
                raise ValueError(f"{cache}: expected the layer rounded to float32, got {result}")
            results[cache] = {**counts, "max_readback_error_mm": result["max_readback_error_mm"]}
    for name, metadata in results.items():
        dst = seal / name
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(run_dir / name, dst)
        metadata["sha256"] = sha256(dst)
    return results


def capture(args: argparse.Namespace) -> int:
    store = args.store.resolve()
    label = inside(store, args.label)
    if label.name != args.label or label.parent != store:
        raise ValueError("--label must be a single directory name")
    if store.is_relative_to(REPO) or label.resolve().is_relative_to(REPO):
        raise ValueError("baseline store must be outside the repository")
    if os.path.lexists(label):
        raise ValueError(f"baseline already exists: {label}")

    store.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".capture-", dir=store) as work:
        runs, seal = Path(work) / "runs", Path(work) / "seal"
        done = subprocess.run([sys.executable, "-m", "asrp_core.cli", "run", str(args.scene.resolve()),
                               str(args.motion.resolve()), "--threads", "1", "--runs-dir", str(runs)],
                              capture_output=True, text=True, encoding="utf-8", errors="replace", check=False)
        folders = list(runs.iterdir()) if runs.is_dir() else []
        if len(folders) != 1 or not (folders[0] / display_path("physics")).is_file():
            details = "\n".join((done.stdout + done.stderr).splitlines()[-5:])
            raise ValueError(f"asrp run wrote no results (exit {done.returncode})\n{details}".rstrip())
        run_dir = folders[0]
        prov = read_object(run_dir / "provenance.json")
        require_complete(prov)
        software, threads = run_environment(prov)
        for name in ("febio", "python"):
            version = software.get(name)
            if not isinstance(version, str) or not version:
                raise ValueError(f"provenance.json: missing or invalid {name} version")
        for name in sorted(THREAD_VARIABLES | threads.keys()):
            if threads.get(name) != "1":
                raise ValueError(f"provenance.json: expected {name}='1', got {threads.get(name)!r}")
        record = {"format": FORMAT, "asrp_exit_code": done.returncode,
                  "software": software, "thread_environment": threads,
                  "inputs": seal_inputs(run_dir, seal, listed_inputs(prov)),
                  "results": seal_results(run_dir, seal)}
        write_json(seal / MANIFEST, record)
        seal.rename(label)
    print(f"sealed {label} (asrp run exit {done.returncode})")
    return 0


def verify_digest(path: Path, expected: object) -> None:
    if not path.is_file():
        raise ValueError(f"{path.as_posix()}: sealed file is missing")
    if sha256(path) != expected:
        raise ValueError(f"{path}: SHA-256 differs from {MANIFEST}")


def load_seal(root: Path) -> dict:
    record = read_object(root / MANIFEST)
    inputs, results = record.get("inputs"), record.get("results")
    if (record.get("format") != FORMAT or not isinstance(inputs, dict) or not isinstance(results, dict)
            or not {"scene.json", "trajectory.json"} <= inputs.keys() or display_path("physics") not in results):
        raise ValueError(f"{root / MANIFEST}: invalid format or missing input/result inventory")
    input_dir = inside(root, INPUTS)
    for name, digest in inputs.items():
        verify_digest(inside(input_dir, name), digest)
    for layer, cache in LAYERS.items():
        if cache in results and display_path(layer) not in results:
            raise ValueError(f"{cache}: missing reference layer {layer}")
    for name, info in results.items():
        path = inside(root, name)
        if not isinstance(info, dict):
            raise ValueError(f"{name}: invalid result record")
        verify_digest(path, info.get("sha256"))
        array = read_pc2(path) if path.suffix == ".pc2" else read_display(path)
        counts = (info.get("frames"), info.get("vertices"))
        if any(type(count) is not int for count in counts) or array.shape[:2] != counts:
            raise ValueError(f"{name}: shape {array.shape} differs from {MANIFEST}")
    return record


def check(args: argparse.Namespace) -> int:
    root = args.baseline
    load_seal(root)
    print(f"check PASS {root}")
    return 0


def json_summary(value):
    if isinstance(value, dict):
        return {"type": "object", "keys": len(value)}
    if isinstance(value, list):
        return {"type": "array", "length": len(value)}
    if isinstance(value, float) and not math.isfinite(value):
        return repr(value)
    return value


def first_json_difference(sealed, new, item: str) -> dict | None:
    """Return one changed value per file so large motions don't flood the report."""
    if isinstance(sealed, dict) and isinstance(new, dict):
        for key in sorted(sealed.keys() | new.keys()):
            if key not in sealed or key not in new:
                return {"item": f"{item}.{key}", "sealed": json_summary(sealed.get(key, "<missing>")),
                        "new": json_summary(new.get(key, "<missing>"))}
            difference = first_json_difference(sealed[key], new[key], f"{item}.{key}")
            if difference is not None:
                return difference
    elif isinstance(sealed, list) and isinstance(new, list):
        if len(sealed) != len(new):
            return {"item": f"{item}.length", "sealed": len(sealed), "new": len(new)}
        for i, (before, after) in enumerate(zip(sealed, new)):
            difference = first_json_difference(before, after, f"{item}[{i}]")
            if difference is not None:
                return difference
    elif type(sealed) is not type(new) or sealed != new:
        return {"item": item, "sealed": json_summary(sealed), "new": json_summary(new)}
    return None


def input_difference(name: str, old: Path, new: Path, sealed_digest: str, new_digest: str) -> dict:
    if old.suffix.lower() == ".json":
        try:
            difference = first_json_difference(read_object(old), read_object(new), name)
            if difference is not None:
                # Validate that values from a malformed JSON file can still be reported.
                json.dumps(difference, allow_nan=False)
                return difference
        except (OSError, ValueError):
            pass
    return {"item": name, "sealed_sha256": sealed_digest, "new_sha256": new_digest}


def compare_inputs(root: Path, run_dir: Path, sealed: dict, prov: dict) -> dict:
    issues = []
    try:
        listed = listed_inputs(prov)
    except ValueError as e:
        return {"passed": False, "issues": [{"item": "provenance.json", "error": str(e)}]}
    given_names = (sealed.keys() | listed.keys()) - {GENERATED_SOLVER_INPUT}
    for name in sorted(given_names):
        try:
            path = inside(run_dir, name)
            digest = sha256(path)
        except (OSError, ValueError) as e:
            issues.append({"item": name, "error": str(e)})
            continue
        if name in listed:
            metadata = listed[name]
            recorded_digest = metadata.get("sha256") if isinstance(metadata, dict) else None
            if digest != recorded_digest:
                issues.append({"item": name, "error": "input does not match the run's recorded SHA-256",
                               "recorded_sha256": json_summary(recorded_digest), "new_sha256": digest})
        if name not in sealed or name not in listed:
            issues.append({"item": name, "sealed_sha256": sealed.get(name), "new_sha256": digest,
                           "error": "input inventory differs"})
        elif digest != sealed[name]:
            issues.append(input_difference(name, root / INPUTS / name, path, sealed[name], digest))
    return {"passed": not issues, "issues": issues}


def compare_generated(run_dir: Path, sealed_digest: str | None) -> dict:
    name = GENERATED_SOLVER_INPUT
    if sealed_digest is None:
        return {"file": name, "status": "unavailable", "error": f"no SHA-256 in {MANIFEST}"}
    try:
        new_digest = sha256(inside(run_dir, name))
    except (OSError, ValueError) as e:
        return {"file": name, "status": "unavailable", "error": str(e)}
    return {"file": name, "status": "same" if sealed_digest == new_digest else "changed",
            "sealed_sha256": sealed_digest, "new_sha256": new_digest}


def worst_difference(sealed: np.ndarray, new: np.ndarray, mismatches: np.ndarray | None = None) -> tuple[float, dict]:
    with np.errstate(over="ignore"):
        difference = np.abs(new - sealed)
    index = difference.argmax()
    if mismatches is not None and difference.flat[index] == 0:
        index = mismatches.argmax()  # Locate a signed-zero mismatch even when the numerical error is zero.
    frame, vertex, component = map(int, np.unravel_index(index, difference.shape))
    idx = (frame, vertex, component)
    maximum = float(difference[idx])
    return maximum, {"frame": frame, "vertex": vertex, "component": "xyz"[component],
                     "sealed_mm": float(sealed[idx]), "new_mm": float(new[idx]),
                     "difference_mm": maximum if math.isfinite(maximum) else "overflow"}


def compare_layer(root: Path, run_dir: Path, name: str, was_sealed: bool, tolerance: float) -> dict:
    relative = display_path(name)
    if not was_sealed:
        return {"passed": False, "error": f"unexpected layer {relative}"}
    sealed, new = read_display(root / relative), read_display(inside(run_dir, relative))
    if sealed.shape != new.shape:
        return {"passed": False, **shape_difference(sealed.shape, new.shape)}
    maximum, worst = worst_difference(sealed, new)
    return {"passed": maximum <= tolerance, "worst": worst}


def judge_cache(path: Path, own: np.ndarray) -> dict:
    pc2 = read_pc2(path)
    if own.shape != pc2.shape:
        return {"passed": False, **shape_difference(own.shape, pc2.shape)}
    with np.errstate(over="ignore"):
        reference = own.astype("<f4")
    if not np.isfinite(reference).all():
        raise ValueError(f"{path}: reference layer contains a coordinate outside float32 range")
    mismatches = reference.view("<u4") != pc2.view("<u4")
    decoded = pc2.astype(np.float64)
    _, worst = worst_difference(reference.astype(np.float64), decoded, mismatches)
    worst["expected_float32_mm"] = worst.pop("sealed_mm")
    return {"passed": not mismatches.any(), "worst": worst,
            "max_readback_error_mm": float(np.abs(decoded - own).max())}


def compare_geometry(args: argparse.Namespace, results: dict, prov: dict) -> dict:
    try:
        require_complete(prov)
    except ValueError as e:
        return {"passed": False, "error": str(e)}
    root, run_dir = args.baseline, args.run_dir
    layers = []
    for name in LAYERS:
        relative = display_path(name)
        was_sealed = relative in results
        if was_sealed or (run_dir / relative).exists():
            try:
                result = compare_layer(root, run_dir, name, was_sealed, args.tolerance_mm)
            except (OSError, ValueError) as e:
                result = {"passed": False, "error": str(e)}
            layers.append({"layer": name, **result})
    worst = max((entry for entry in layers if "worst" in entry),
                key=lambda entry: float("inf") if entry["worst"]["difference_mm"] == "overflow"
                else entry["worst"]["difference_mm"], default=None)
    geometry = {"passed": all(entry["passed"] for entry in layers), "tolerance_mm": args.tolerance_mm,
                "layers": layers}
    if worst is not None:
        geometry["worst"] = {"layer": worst["layer"], **worst["worst"]}
    return geometry


def compare_caches(run_dir: Path, results: dict) -> dict:
    caches = []
    for layer, name in LAYERS.items():
        if name in results:
            try:
                own = read_display(inside(run_dir, display_path(layer)))
                verdict = judge_cache(inside(run_dir, name), own)
            except (OSError, ValueError) as e:
                verdict = {"passed": False, "error": str(e)}
        elif (run_dir / name).exists():
            verdict = {"passed": False, "error": f"unexpected cache {name}"}
        else:
            continue
        caches.append({"layer": layer, "cache": name, **verdict})
    return {"passed": all(entry["passed"] for entry in caches), "caches": caches}


def compare_environment(record: dict, prov: dict) -> dict:
    software, threads = run_environment(prov)
    sealed_software, sealed_threads = record.get("software"), record.get("thread_environment")
    sealed_software = sealed_software if isinstance(sealed_software, dict) else {}
    sealed_threads = sealed_threads if isinstance(sealed_threads, dict) else {}
    names = THREAD_VARIABLES | sealed_threads.keys() | threads.keys()
    thread_environment = {name: {"sealed": sealed_threads.get(name), "new": threads.get(name)}
                          for name in sorted(names)}
    febio = {"sealed": sealed_software.get("febio"), "new": software.get("febio")}
    issues = [name for name, values in [("febio", febio), *thread_environment.items()]
              if not isinstance(values["sealed"], str) or not values["sealed"] or values["sealed"] != values["new"]]
    python = {"sealed": sealed_software.get("python"), "new": software.get("python")}
    for versions in (febio, python, *thread_environment.values()):
        versions.update({side: json_summary(value) for side, value in versions.items()})
    return {"passed": not issues, "febio": febio, "thread_environment": thread_environment,
            "python": python, "issues": issues}


def failed_verdicts(error: Exception) -> dict:
    return {name: {"passed": False, "error": str(error)} for name in VERDICTS}


def verdicts(args: argparse.Namespace, record: dict) -> dict:
    try:
        prov = read_object(args.run_dir / "provenance.json")
    except (OSError, ValueError) as e:
        return failed_verdicts(e)
    return {"inputs": compare_inputs(args.baseline, args.run_dir, record["inputs"], prov),
            "geometry": compare_geometry(args, record["results"], prov),
            "pc2": compare_caches(args.run_dir, record["results"]),
            "environment": compare_environment(record, prov)}


PAIR_VERDICTS = ("identity", "drive", "environment", "geometry")


def live_manifest(live: Path) -> dict:
    """The live results manifest, read and verified by the real CLI (this tool imports nothing from asrp_core)."""
    proc = subprocess.run([sys.executable, "-B", "-m", "asrp_core.cli", "results", "inspect", str(live)],
                          capture_output=True, text=True, encoding="utf-8", timeout=600, cwd=REPO)
    if proc.returncode:
        raise ValueError(f"asrp results inspect refused {live}: {proc.stderr.strip()[-400:]}")
    return json.loads(proc.stdout)


def agreement(pairs: dict) -> dict:
    """Each item as (the pair's value, the value found); passed when every one is present and equal."""
    rows = {name: {"pair": want, "found": got} for name, (want, got) in pairs.items()}
    return {"passed": all(want is not None and want == got for want, got in pairs.values()), "items": rows}


def pair_verdicts(args: argparse.Namespace, record: dict) -> dict:
    """A session state against the seal through `pair.json` (DESIGN 4.7): the sealed inputs and the frozen revision
    are the ones the pair names, the state ran the pair's segment, and the paired object's display layers match the
    sealed arrays within the tolerance."""
    try:
        pair = read_object(args.pair)
        live = args.run_dir.parent if args.run_dir.name == "results.json" else args.run_dir
        manifest = live_manifest(live)
        (tissue,) = [row for row in pair["objects"] if row.get("role") == "tissue"]
        scene = manifest["scene"]
    except (OSError, ValueError, KeyError, TypeError) as e:
        return {name: {"passed": False, "error": str(e)} for name in PAIR_VERDICTS}
    identity = agreement({
        "tag": (pair.get("tag"), args.baseline.name),
        "sealed_manifest_sha256": (pair.get("sealed_manifest_sha256"), sha256(args.baseline / MANIFEST)),
        "sealed_motion_sha256": ((pair.get("sealed_motion") or {}).get("sha256"),
                                 sha256(inside(args.baseline, INPUTS) / "trajectory.json")),
        "revision": (pair.get("revision"), scene.get("revision")),
        "store_id": (pair.get("store_id"), scene.get("store_id"))})
    segment = live / "segment.json"
    drive = agreement({"segment_sha256": ((pair.get("segment") or {}).get("sha256"),
                                          sha256(segment) if segment.is_file() else None)})
    try:
        attempt = read_object(live / "attempt.json")
        solver = (attempt.get("settings") or {}).get("solver_settings") or {}
        threads = (solver.get("environment") or {}).get("thread_env")
        environment = agreement({"febio": ((pair.get("sealed_software") or {}).get("febio"), attempt.get("febio_version")),
                                 "thread_environment": (pair.get("thread_environment"), threads)})
    except (OSError, ValueError) as e:
        environment = {"passed": False, "error": str(e)}
    environment["reported"] = {"sealed": {k: v for k, v in (pair.get("sealed_software") or {}).items() if k != "febio"},
                               "this_python": sys.version.split()[0], "this_numpy": np.__version__}
    geometry = {"passed": True, "object_id": tissue.get("id"), "surface_id": tissue.get("surface_id"), "layers": {}}
    for layer in LAYERS:
        if display_path(layer) not in record["results"]:
            continue
        found = [s for s in manifest["streams"] if (s["object_id"], s["surface_id"], s["layer"])
                 == (tissue.get("id"), tissue.get("surface_id"), layer) and s["available"]]
        if len(found) != 1:
            row = {"passed": False, "error": f"{len(found)} available {layer} streams for the paired surface"}
        else:
            sealed = read_display(args.baseline / display_path(layer))
            new = read_display(inside(live, found[0]["array"]["path"]))
            if sealed.shape != new.shape:
                row = {"passed": False, **shape_difference(sealed.shape, new.shape)}
            else:
                maximum, worst = worst_difference(sealed, new)
                row = {"passed": maximum <= args.tolerance_mm, "max_mm": maximum, "worst": worst}
        geometry["layers"][layer] = row
        geometry["passed"] = geometry["passed"] and row["passed"]
    geometry["passed"] = geometry["passed"] and bool(geometry["layers"])
    return {"identity": identity, "drive": drive, "environment": environment, "geometry": geometry}


def compare(args: argparse.Namespace) -> int:
    try:
        record = load_seal(args.baseline)
    except (OSError, ValueError) as e:
        checks = failed_verdicts(e)
        generated = {"file": GENERATED_SOLVER_INPUT, "status": "unavailable", "error": str(e)}
    else:
        if args.pair is not None:
            checks = pair_verdicts(args, record)
            generated = {"file": GENERATED_SOLVER_INPUT, "status": "not applicable: a session state"}
        else:
            checks = verdicts(args, record)
            generated = compare_generated(args.run_dir, record["inputs"].get(GENERATED_SOLVER_INPUT))
    passed = all(result["passed"] for result in checks.values())
    if args.report is not None:
        args.report.parent.mkdir(parents=True, exist_ok=True)
        write_json(args.report, {**checks, "passed": passed, "generated": generated})
    for name, result in checks.items():
        print(f"{name} {'PASS' if result['passed'] else 'FAIL'} {json.dumps(result, ensure_ascii=True)}")
    print(f"generated {json.dumps(generated, ensure_ascii=True)}")
    return 0 if passed else 1


def tolerance_mm(text: str) -> float:
    value = float(text)
    if not math.isfinite(value) or value < 0:
        raise argparse.ArgumentTypeError("tolerance must be a finite, nonnegative number in mm")
    return value


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    collect = commands.add_parser("capture")
    for option in ("scene", "motion", "store"):
        collect.add_argument(f"--{option}", required=True, type=Path)
    collect.add_argument("--label", required=True)
    collect.set_defaults(handler=capture)
    inspect = commands.add_parser("check")
    inspect.add_argument("baseline", type=Path)
    inspect.set_defaults(handler=check)
    match = commands.add_parser("compare")
    match.add_argument("baseline", type=Path)
    match.add_argument("run_dir", type=Path)
    match.add_argument("--tolerance-mm", type=tolerance_mm, default=1e-9)
    match.add_argument("--report", type=Path)
    match.add_argument("--pair", type=Path, help="pair.json: compare a session state (RUN_DIR is its results.json "
                                                  "or folder) read through the asrp CLI")
    match.set_defaults(handler=compare)
    args = parser.parse_args()
    try:
        return args.handler(args)
    except (OSError, ValueError) as e:
        print(f"{args.command} FAIL {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
