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


def snapshots(run_dir: Path) -> tuple[dict, dict]:
    prov = read_object(run_dir / "provenance.json")
    inputs = prov.get("inputs")
    if not isinstance(inputs, dict) or not {"scene.json", "trajectory.json"} <= inputs.keys():
        raise ValueError("provenance.json: expected inputs including scene.json and trajectory.json")
    return prov, inputs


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
        results[name] = {"frames": array.shape[0], "vertices": array.shape[1]}
        if (run_dir / cache).exists():
            pc2 = read_pc2(run_dir / cache)
            if pc2.shape != array.shape:
                raise ValueError(f"{cache}: {shape_difference(array.shape, pc2.shape)}")
            results[cache] = {"frames": pc2.shape[0], "vertices": pc2.shape[1],
                              "max_readback_error_mm": float(np.abs(pc2.astype(np.float64) - array).max())}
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

    exe = Path(sys.executable).parent / ("asrp.exe" if os.name == "nt" else "asrp")
    store.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".capture-", dir=store) as work:
        runs, seal = Path(work) / "runs", Path(work) / "seal"
        done = subprocess.run([str(exe) if exe.is_file() else "asrp", "run", str(args.scene.resolve()),
                               str(args.motion.resolve()), "--threads", "1", "--runs-dir", str(runs)],
                              capture_output=True, text=True, encoding="utf-8", errors="replace", check=False)
        folders = list(runs.iterdir()) if runs.is_dir() else []
        if len(folders) != 1 or not (folders[0] / display_path("physics")).is_file():
            details = "\n".join((done.stdout + done.stderr).splitlines()[-5:])
            raise ValueError(f"asrp run wrote no results (exit {done.returncode})\n{details}".rstrip())
        run_dir = folders[0]
        prov, inputs = snapshots(run_dir)
        software, parameters = prov.get("software"), prov.get("parameters")
        threads = parameters.get("febio_env") if isinstance(parameters, dict) else None
        if (not isinstance(software, dict) or not all(software.get(k) for k in ("python", "febio"))
                or not isinstance(threads, dict) or threads.get("OMP_NUM_THREADS") != "1"):
            raise ValueError("provenance.json: missing solver environment or expected one thread")
        record = {"format": FORMAT, "asrp_exit_code": done.returncode,
                  "software": software, "thread_environment": threads,
                  "inputs": seal_inputs(run_dir, seal, inputs), "results": seal_results(run_dir, seal)}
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


def first_json_difference(sealed, new, item: str) -> dict | None:
    """Return one changed value per file so large motions don't flood the report."""
    if isinstance(sealed, dict) and isinstance(new, dict):
        for key in sorted(sealed.keys() | new.keys()):
            if key not in sealed or key not in new:
                return {"item": f"{item}.{key}", "sealed": sealed.get(key, "<missing>"),
                        "new": new.get(key, "<missing>")}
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
        return {"item": item, "sealed": sealed, "new": new}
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


def compare_inputs(root: Path, run_dir: Path, sealed: dict) -> dict:
    issues = []
    try:
        _, listed = snapshots(run_dir)
    except (OSError, ValueError) as e:
        return {"passed": False, "issues": [{"item": "provenance.json", "error": str(e)}]}
    given_names = (sealed.keys() | listed.keys()) - {GENERATED_SOLVER_INPUT}
    for name in sorted(given_names):
        try:
            path = inside(run_dir, name)
            digest = sha256(path)
        except (OSError, ValueError) as e:
            issues.append({"item": name, "error": str(e)})
            continue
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


def worst_difference(sealed: np.ndarray, new: np.ndarray) -> tuple[float, dict]:
    with np.errstate(over="ignore"):
        difference = np.abs(new - sealed)
    frame, vertex, component = map(int, np.unravel_index(difference.argmax(), difference.shape))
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


def compare_cache(run_dir: Path, layer: str, cache: str) -> dict:
    pc2 = read_pc2(inside(run_dir, cache)).astype(np.float64)
    own = read_display(inside(run_dir, display_path(layer)))
    if own.shape != pc2.shape:
        return {"passed": False, **shape_difference(own.shape, pc2.shape)}
    with np.errstate(over="ignore"):
        reference = own.astype("<f4").astype(np.float64)
    if not np.isfinite(reference).all():
        raise ValueError(f"{display_path(layer)}: coordinate outside float32 range")
    maximum, worst = worst_difference(reference, pc2)
    worst["expected_float32_mm"] = worst.pop("sealed_mm")
    return {"passed": maximum == 0.0, "worst": worst,
            "max_readback_error_mm": float(np.abs(pc2 - own).max())}


def verdicts(args: argparse.Namespace, record: dict) -> dict:
    root, run_dir = args.baseline, args.run_dir
    layers, caches = [], []
    for name, cache in LAYERS.items():
        relative = display_path(name)
        was_sealed = relative in record["results"]
        if was_sealed or (run_dir / relative).exists():
            try:
                result = compare_layer(root, run_dir, name, was_sealed, args.tolerance_mm)
            except (OSError, ValueError) as e:
                result = {"passed": False, "error": str(e)}
            layers.append({"layer": name, **result})
        if cache in record["results"] or (run_dir / cache).exists():
            try:
                result = compare_cache(run_dir, name, cache)
            except (OSError, ValueError) as e:
                result = {"passed": False, "error": str(e)}
            caches.append({"layer": name, "cache": cache, **result})
    worst = max((entry for entry in layers if "worst" in entry),
                key=lambda entry: float("inf") if entry["worst"]["difference_mm"] == "overflow"
                else entry["worst"]["difference_mm"], default=None)
    geometry = {"passed": all(entry["passed"] for entry in layers), "tolerance_mm": args.tolerance_mm,
                "layers": layers}
    if worst is not None:
        geometry["worst"] = {"layer": worst["layer"], **worst["worst"]}
    return {"inputs": compare_inputs(root, run_dir, record["inputs"]), "geometry": geometry,
            "pc2": {"passed": all(entry["passed"] for entry in caches), "caches": caches}}


def compare(args: argparse.Namespace) -> int:
    try:
        record = load_seal(args.baseline)
    except (OSError, ValueError) as e:
        report = {name: {"passed": False, "error": str(e)} for name in ("inputs", "geometry", "pc2")}
        generated = {"file": GENERATED_SOLVER_INPUT, "status": "unavailable", "error": str(e)}
    else:
        report = verdicts(args, record)
        generated = compare_generated(args.run_dir, record["inputs"].get(GENERATED_SOLVER_INPUT))
    for name, result in report.items():
        print(f"{name} {'PASS' if result['passed'] else 'FAIL'} {json.dumps(result, ensure_ascii=True)}")
    report["passed"] = all(result["passed"] for result in report.values())
    report["generated"] = generated
    print(f"generated {json.dumps(generated, ensure_ascii=True)}")
    if args.report is not None:
        write_json(args.report, report)
    return 0 if report["passed"] else 1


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
    match.set_defaults(handler=compare)
    args = parser.parse_args()
    try:
        return args.handler(args)
    except (OSError, ValueError) as e:
        print(f"{args.command} FAIL {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
