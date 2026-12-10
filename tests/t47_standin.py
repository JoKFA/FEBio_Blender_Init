"""A stand-in for FEBio 4.13 that can play a restart, for the T-47 slice 2 judge tests that must not start a real solver.

It is SYNTHETIC and imports nothing from `src/`. It solves nothing: it reads the input it is given with an XML parser,
evaluates the load curves written there and moves the nodes by hand-chosen rules, so the expected numbers are known by
hand. What it copies from real FEBio 4.13 is the outside: the command line, the file formats and the restart protocol,
as measured in spike/t47 (spike.md; RULINGS R-15, A-1, A-6) and on this machine:

- command line: `-i model.feb` (a root) or `-r input` (a restart), `-o log`, `-p plot`, `-dump[=N] [archive name]`,
  `-noconfig`, `-silent`; any order;
- `positions.txt` and the other `logfile` files: CRLF records `*Step  = n`, `*Time  = t` (9 significant digits, as real
  FEBio writes them), `*Data  = name`, then `id,x,y,z` rows with 12 significant digits. Frame 0 is never written;
  a record is written only at a must point (OUTPUT_MUST_POINTS) of the `dtmax lc=` curve after the start time;
  step numbers restart at 1 after a restart;
- the log: `===== beginning time step i : t =====`, `------- converged at time : t` (6 significant digits, as real
  FEBio writes them), the boxed `* Restart point created. Archive name is NAME.` line each time an archive is written,
  and the normal-termination banner;
- `-dump=2`: a root writes its archive once, at its end; a restart writes it twice, at its start and at its end, to
  the name the archive remembers (not to the `<Archive>` name it was loaded from);
- a restart loads the archive named in `<Archive>` from its own folder (return code 1 if it is missing or damaged),
  needs the plot file the root wrote in its folder (`FATAL ERROR: Failed reopening plot database`, return code 1),
  refuses `<Output>` (return code 1: the output plan is fixed by the root) and refuses a step without a `<solver>`
  block (return code 1); its `<LoadData>` replaces the archived curves with the same id and keeps the others;
- what a missing Control item does is copied from FEBio's defaults: no `<analysis>` (or not DYNAMIC) runs static and
  no `<rhoi>` uses FEBio's default: both shift the free tissue (DRIFT, febio length) so the result is visibly off; no
  `<step_size>` steps by 0.1; no `dtmax lc=` (or no time stepper) writes no record at all; a moving curve that the
  restart does not redefine is held at its last archived value (a load curve is constant past its last point).

Motion rules (febio length; c is a rigid body's `center_of_mass`):
- a node of a rigid body (its stub elements, or a `<bc type="rigid">` node set) moves rigidly with that body:
  x = c + d(t) + R(w(t)) (X - c), d from the body's x, y, z curves and w (a rotation vector, rad) from Ru, Rv, Rw;
- a tissue node in no rigid node set moves rigidly with the body that holds tissue nodes hard (the first rigid node
  set with tissue nodes), plus SAG x the gravity curve value along the gravity direction (minus the body load
  vector, which the writer writes with its sign flipped) when the spec gives `sag`;
- `push` (spec) adds a fixed vector to chosen node ids from a time on (febio length), to make a check fail on purpose.

The spec is JSON in the file named by ASRP_T47_SPEC. Keys: `defect` (one name, list below), `sag`, `push`
(`{"from_time": t, "nodes": {"id": [dx, dy, dz]}}`), `journal` (a folder: each start writes there what it was given:
its arguments, the files in its working folder with their sha256 before it ran, and a copy of its input), `fail_on`
(`"root"` or `"restart"`: apply the defect only to that kind of run).

Added for the slice 3 judge tests (kill safety, the writer lock, the time-out), with `ready` (a file path):
- `hang` (`"root"` or `"restart"`): that kind of run writes its log up to its first time step, then writes `ready`
  (`{"pid": <its own process id>}`) and sleeps until it is killed: a solver killed mid-run, or one that needs a time-out;
- `hang_after_first_dump` (true): a restart writes its FIRST archive (at its start, as real FEBio does with -dump=2)
  and its log so far, then writes `ready` and sleeps until killed: the kill after a continuation's first archive write.
A restart with -dump=2 really writes the archive file at its start (state at its start time), then again at its end.

Element data (the comparison lineage, G-15), as real FEBio 4.13 does it (measured: E:/audit/asrp_t47/spike_stress and
the implementer's t47stress_647 runs in the system temp folder, one folder per variant):
- an element_data with no id list means every element FEBio numbers: the Mesh/Elements ids in file order, then every
  <delem> numbered on from the largest; rigid-stub and spring rows are all zero;
- a RESTART whose inherited element_data covers any rigid-stub element crashes at its first output point (access
  violation 0xC0000005, the log cut off without a termination line, no records); a root never does;
- `stress_defect` (`"truncated_row"` or `"wrong_time"`, with `fail_on`): one bad record in the element_data file only
  (record index len // 2: a row cut short, or its time moved half a frame), for the `<file>#/records/<i>` pointers.

`log_ends_early` (true, with `fail_on`): the log's last convergence is one step before the planned end (that step's
two lines are left out), and everything else is as in a good run: the records, the final archive at the planned end,
the "Restart point created" line after the last convergence, NORMAL TERMINATION, exit 0. Only the log's last
convergence time tells (2.9 `solver_failed`: "最后收敛时刻未达计划末时"). Kept out of DEFECTS on purpose, like
`stress_defect`, so slice 2's gate table stays exact.

`time_tokens` (`{"<record number, from 1>": "<text>"}`, outside review G-26): that record's `*Time` line in every
node_data file carries the given text instead of the 9-digit rendering, everything else unchanged (the printed-time
rule is judged on the token itself).

Added for the last review round (G-33, G-38), each a spec key and each changing one thing of an otherwise good run:
- `error_box` (a list of lines, with `defect: error_termination`): FEBio's boxed ERROR message (the lines between the
  ` *  ERROR  *` header and the closing row of stars) before the termination banner, as real FEBio prints a failure;
- `last_converged_token` (text): the log's LAST `converged at time` line carries this text instead of the 6-digit
  rendering (the planned end judged at the log's print precision, G-33);
- `converged_order` (`"swap"`, `"repeat"`, `"ties"` or `"nan"`): the log's first two converged times swap places (a
  time goes back: refused, G-38/G-40), or the second repeats the first, or the first reads `nan` (not finite: refused,
  G-50), or the last three all carry the planned end's text, as
  real FEBio prints steps at a large absolute time that its 6 digits cannot tell apart (G-40: ties are healthy; the
  last one, the planned end, is untouched);
- `no_contact_pairs` (true, G-43): the log says `No contact pairs found` just before the normal termination banner and
  everything else is a good run (exit 0, NORMAL TERMINATION): the session must refuse it with that reason;
- `archive_bytes` (G-38): the archive file the run leaves behind is `"random64"` 64 pseudo-random bytes, `"bad_head"`
  a full archive with its first byte flipped, or `"start_time"` a full archive stamped with the segment's start time.

Defects: too_few, wrong_time, truncated_row, no_final_dump, dump_before_last, error_termination, abnormal_exit,
short_log (the raw-record gate of 2.9 and the log reading must catch each).
"""

import hashlib
import json
import math
import os
import random
import shutil
import stat
import struct
import sys
import time
import xml.etree.ElementTree as ET
from pathlib import Path

SPEC_ENV = "ASRP_T47_SPEC"
HERE = Path(__file__).resolve()
ARCHIVE_MAGIC = "T47-STANDIN-ARCHIVE/1"
DRIFT = 0.05  # febio length: what running static or without rhoi does to the free tissue
DEFAULT_STEP = 0.1
DEFECTS = ("too_few", "wrong_time", "truncated_row", "no_final_dump", "dump_before_last", "error_termination",
           "abnormal_exit", "short_log")


def install(folder: Path) -> dict:
    """Write the .cmd wrapper into `folder`; return the environment that points ASRP_FEBIO at it (no spec)."""
    folder.mkdir(parents=True, exist_ok=True)
    wrapper = folder / "febio_t47_standin.cmd"
    wrapper.write_text(f'@"{sys.executable}" "{HERE}" %*\r\n', encoding="ascii", newline="")
    wrapper.chmod(wrapper.stat().st_mode | stat.S_IEXEC)
    return {"ASRP_FEBIO": str(wrapper)}


# --- small numerics --------------------------------------------------------------------------------------------------


def _floats(text: str) -> list[float]:
    return [float(x) for x in text.split(",")]


def evaluate(points, t: float, interpolate: str = "LINEAR") -> float:
    ts = [p[0] for p in points]
    vs = [p[1] for p in points]
    if t <= ts[0]:
        return vs[0]
    for k in range(1, len(ts)):
        if t <= ts[k] + (1e-12 if interpolate == "STEP" else 0.0):
            if interpolate == "STEP":
                return vs[k] if t >= ts[k] - 1e-12 else vs[k - 1]
            return vs[k - 1] + (vs[k] - vs[k - 1]) * (t - ts[k - 1]) / (ts[k] - ts[k - 1])
    return vs[-1]


def rodrigues(w) -> list[list[float]]:
    a = math.sqrt(sum(x * x for x in w))
    if a < 1e-300:
        return [[1.0, 0.0, 0.0], [0.0, 1.0, 0.0], [0.0, 0.0, 1.0]]
    x, y, z = (v / a for v in w)
    c, s = math.cos(a), math.sin(a)
    t = 1 - c
    return [[t * x * x + c, t * x * y - s * z, t * x * z + s * y],
            [t * x * y + s * z, t * y * y + c, t * y * z - s * x],
            [t * x * z - s * y, t * y * z + s * x, t * z * z + c]]


def g12(x: float) -> str:
    if x != x:
        return "nan"
    if math.isinf(x):
        return "inf" if x > 0 else "-inf"
    return f"{x:.12g}"


# --- the model -------------------------------------------------------------------------------------------------------


class Model:
    """Everything the stand-in needs from a root input: rest nodes, which nodes belong to which rigid body, the rigid
    curve ids, the body load, the output request."""

    def __init__(self, text: str):
        root = ET.fromstring(text.encode("iso-8859-1"))
        self.ids, self.rest = [], {}
        for n in root.find("Mesh/Nodes"):
            i = int(n.get("id"))
            self.ids.append(i)
            self.rest[i] = _floats(n.text)
        mats = {m.get("name"): m for m in root.find("Material")}
        self.centre = {name: _floats(m.findtext("center_of_mass")) for name, m in mats.items()
                       if m.get("type") == "rigid body"}
        domains = {d.get("name"): d.get("mat") for d in root.find("MeshDomains")}
        sets = {s.get("name"): [int(x) for x in s.text.split(",")] for s in root.iter("NodeSet")}
        self.body_of: dict[int, str] = {}
        self.tissue: set[int] = set()
        for el in root.find("Mesh").iter("Elements"):
            mat = domains.get(el.get("name"))
            nodes = {int(x) for e in el for x in e.text.split(",")}
            if mat in self.centre:
                for n in nodes:
                    self.body_of[n] = mat
            else:
                self.tissue |= nodes
        self.hard_body = None
        boundary = root.find("Boundary")
        for bc in boundary if boundary is not None else []:
            if bc.get("type") != "rigid":
                continue
            body, nodes = bc.findtext("rb").strip(), sets[bc.get("node_set")]
            for n in nodes:
                self.body_of[n] = body
            if self.hard_body is None and set(nodes) & self.tissue:
                self.hard_body = body
        self.dofs: dict[str, dict[str, int]] = {}
        rigid = root.find("Rigid")
        for bc in rigid if rigid is not None else []:
            if bc.get("type") in ("rigid_displacement", "rigid_rotation"):
                self.dofs.setdefault(bc.findtext("rb").strip(), {})[bc.findtext("dof").strip()] = \
                    int(bc.find("value").get("lc"))
        self.gravity = None
        for load in root.iter("body_load"):
            comps = [load.find(a) for a in "xyz"]
            self.gravity = ([-float(c.text) for c in comps], int(comps[0].get("lc")))
        # element numbering as real FEBio 4.13 writes it for an all-element element_data (measured, slice 3:
        # E:/audit/asrp_t47/spike_stress): the Mesh/Elements ids in file order, then every <delem> of every
        # DiscreteSet numbered on from the largest of them; rigid and discrete rows are all zero
        self.element_ids, self.tissue_elements, self.stub_elements = [], set(), set()
        for el in root.find("Mesh").iter("Elements"):
            ids = [int(e.get("id")) for e in el]
            self.element_ids += ids
            if domains.get(el.get("name")) not in self.centre:
                self.tissue_elements |= set(ids)
            else:
                self.stub_elements |= set(ids)
        top = max(self.element_ids, default=0)
        for k, _ in enumerate(d for s in root.find("Mesh").iter("DiscreteSet") for d in s):
            self.element_ids.append(top + 1 + k)
        self.outputs = []
        out = root.find("Output")
        for item in out.iter() if out is not None else []:
            if item.tag in ("node_data", "element_data"):
                ids = [int(x) for x in item.text.split(",")] if item.text and item.text.strip() else None
                self.outputs.append({"tag": item.tag, "data": item.get("data"), "file": item.get("file"),
                                     "name": item.get("name"), "ids": ids})


def read_curves(root: ET.Element) -> dict[int, dict]:
    out = {}
    for lc in root.iter("load_controller"):
        out[int(lc.get("id"))] = {"interpolate": (lc.findtext("interpolate") or "LINEAR").strip(),
                                  "points": [_floats(p.text) for p in lc.iter("pt")]}
    return out


def read_control(ctl: ET.Element | None) -> dict:
    """What FEBio would use, with its defaults for anything left out."""
    if ctl is None:
        return {"analysis": "STATIC", "time_steps": 10, "step_size": DEFAULT_STEP, "must_lc": None, "solver": False,
                "rhoi": None}
    stepper = ctl.find("time_stepper")
    dtmax = stepper.find("dtmax") if stepper is not None else None
    solver = ctl.find("solver")
    return {"analysis": (ctl.findtext("analysis") or "STATIC").strip().upper(),
            "time_steps": int(ctl.findtext("time_steps") or 10),
            "step_size": float(ctl.findtext("step_size")) if ctl.findtext("step_size") else DEFAULT_STEP,
            "must_lc": int(dtmax.get("lc")) if dtmax is not None and dtmax.get("lc") else None,
            "solver": solver is not None,
            "rhoi": float(solver.findtext("rhoi")) if solver is not None and solver.findtext("rhoi") else None}


def positions(model: Model, curves: dict, t: float, spec: dict, control: dict) -> dict[int, list[float]]:
    def value(lc):
        c = curves[lc]
        return evaluate(c["points"], t, c["interpolate"])

    poses = {}
    for body, centre in model.centre.items():
        dofs = model.dofs.get(body, {})
        d = [value(dofs[k]) if k in dofs else 0.0 for k in ("x", "y", "z")]
        w = [value(dofs[k]) if k in dofs else 0.0 for k in ("Ru", "Rv", "Rw")]
        poses[body] = (centre, d, rodrigues(w))

    def move(body, x):
        c, d, r = poses[body]
        rel = [x[a] - c[a] for a in range(3)]
        return [c[a] + d[a] + sum(r[a][b] * rel[b] for b in range(3)) for a in range(3)]

    sag = [0.0, 0.0, 0.0]
    if spec.get("sag") and model.gravity:
        g, lc = model.gravity
        norm = math.sqrt(sum(x * x for x in g)) or 1.0
        sag = [spec["sag"] * value(lc) * x / norm for x in g]
    drift = DRIFT if (control["analysis"] != "DYNAMIC" or control["rhoi"] is None) else 0.0
    out = {}
    for n in model.ids:
        x = model.rest[n]
        if n in model.body_of:
            out[n] = move(model.body_of[n], x)
        elif model.hard_body:
            p = move(model.hard_body, x)
            out[n] = [p[0] + sag[0] + drift, p[1] + sag[1], p[2] + sag[2]]
        else:
            out[n] = list(x)
    push = spec.get("push")
    if push and t >= push["from_time"] - 1e-12:
        for key, vec in push["nodes"].items():
            n = int(key)
            out[n] = [out[n][a] + vec[a] for a in range(3)]
    return out


# --- the archive -----------------------------------------------------------------------------------------------------


# Real FEBio 4.13 dumps start with int32 6, int32 5, "solid", then the dump time and the time step as float64
# (measured on the harness cube and the T-47 scene, 2026-12-09); the stand-in writes the same 29 bytes first.
DUMP_HEAD = struct.pack("<ii", 6, 5) + b"solid"


def write_archive(path: Path, doc: dict) -> None:
    body = json.dumps(doc, sort_keys=True)
    outer = json.dumps({"magic": ARCHIVE_MAGIC, "sha256": hashlib.sha256(body.encode()).hexdigest(), "body": body})
    path.write_bytes(DUMP_HEAD + struct.pack("<dd", float(doc.get("time", 0.0)), 0.0) + outer.encode("utf-8"))


def read_archive(path: Path) -> dict | None:
    try:
        raw = path.read_bytes()
        if not raw.startswith(DUMP_HEAD):
            return None
        outer = json.loads(raw[len(DUMP_HEAD) + 16:].decode("utf-8"))
        if outer.get("magic") != ARCHIVE_MAGIC or hashlib.sha256(outer["body"].encode()).hexdigest() != outer["sha256"]:
            return None
        return json.loads(outer["body"])
    except (OSError, ValueError, KeyError, TypeError, AttributeError):  # AttributeError: JSON that is not an object
        return None


# --- the run ---------------------------------------------------------------------------------------------------------


def parse_args(argv: list[str]) -> dict:
    out = {"dump_level": None, "dump_name": None}
    i = 0
    while i < len(argv):
        a = argv[i]
        if a in ("-i", "-r", "-o", "-p"):
            out[a] = argv[i + 1]
            i += 2
            continue
        if a.startswith("-dump") and not a.startswith("-dump_stride"):
            out["dump_level"] = int(a.split("=")[1]) if "=" in a else 1
            if i + 1 < len(argv) and not argv[i + 1].startswith("-"):
                out["dump_name"] = argv[i + 1]
                i += 1
        i += 1
    return out


BOX = "*" * 75


def dump_lines(name: str) -> list[str]:
    text = f" * Restart point created. Archive name is {name}."
    return [" " + BOX, text + " " * max(0, 75 - len(text)) + "*", " " + BOX]


def journal(spec: dict, argv: list[str], inputs: list[Path]) -> None:
    folder = spec.get("journal")
    if not folder:
        return
    root = Path(folder)
    root.mkdir(parents=True, exist_ok=True)
    k = len([p for p in root.iterdir() if p.is_dir()])
    d = root / f"{k:03d}"
    d.mkdir()
    cwd = Path.cwd()
    files = {p.relative_to(cwd).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
             for p in sorted(cwd.rglob("*")) if p.is_file()}
    (d / "call.json").write_text(json.dumps({"argv": argv, "cwd": str(cwd), "files": files,
                                             "env_threads": os.environ.get("OMP_NUM_THREADS")}, indent=1),
                                 encoding="utf-8")
    for p in inputs:
        if p.is_file():
            shutil.copyfile(p, d / ("input_" + p.name))


def hang(spec: dict, log: Path | None, lines: list[str]) -> None:
    """Write the log so far and the `ready` file (this process's id), then sleep until killed."""
    if log is not None:
        log.write_text("\n".join(lines) + "\n", encoding="ascii")
    ready = spec.get("ready")
    if ready:
        Path(ready + ".part").write_text(json.dumps({"pid": os.getpid()}), encoding="utf-8")
        os.replace(ready + ".part", ready)
    while True:
        time.sleep(3600)


def fatal(log: Path | None, message: str) -> int:
    if log is not None:
        log.write_text(f" FEBio version 4.13.0 (stand-in)\n FATAL ERROR: {message}\n", encoding="ascii")
    return 1


def main(argv: list[str]) -> int:
    spec = json.loads(Path(os.environ[SPEC_ENV]).read_text(encoding="utf-8")) if os.environ.get(SPEC_ENV) else {}
    args = parse_args(argv)
    log = Path(args["-o"]) if "-o" in args else None
    restart = "-r" in args
    source = Path(args["-r"] if restart else args["-i"])
    journal(spec, argv, [source])
    defect = spec.get("defect")
    if defect and spec.get("fail_on") and spec["fail_on"] != ("restart" if restart else "root"):
        defect = None
    assert defect is None or defect in DEFECTS, defect
    text = source.read_text(encoding="iso-8859-1")
    root = ET.fromstring(text.encode("iso-8859-1"))

    if restart:
        if root.tag != "febio_restart":
            return fatal(log, "the restart file is not a febio_restart document")
        name = (root.findtext("Archive") or "").strip()
        archive = read_archive(Path(name)) if name else None
        if archive is None:
            return fatal(log, f"failed restoring archive {name!r}")
        if not Path(archive["plot"]).is_file():
            return fatal(log, "Failed reopening plot database")
        if root.find("Output") is not None:
            return fatal(log, "Output section is not allowed in a restart file")
        steps = root.findall("Step/step")
        if len(steps) != 1:
            return fatal(log, "a restart needs exactly one step")
        control = read_control(steps[0].find("Control"))
        if not control["solver"]:
            return fatal(log, "the step has no solver")
        model_text = archive["model"]
        curves = {int(k): v for k, v in archive["curves"].items()}
        curves.update(read_curves(root))
        dump_name, plot = archive["dump_name"], archive["plot"]
        dump_level = archive["dump_level"]
        outputs = archive["outputs"]
        t0 = archive["time"]
    else:
        if root.tag != "febio_spec":
            return fatal(log, "the input file is not a febio_spec document")
        control = read_control(root.find("Control"))
        model_text = text
        curves = read_curves(root)
        dump_name = args["dump_name"] or source.with_suffix(".dmp").name
        dump_level = args["dump_level"]
        plot = args.get("-p", source.with_suffix(".xplt").name)
        outputs = None
        t0 = 0.0
    model = Model(model_text)
    if outputs is None:
        outputs = model.outputs

    dt = control["step_size"]
    t_end = t0 + control["time_steps"] * dt
    must = []
    if control["must_lc"] is not None and control["must_lc"] in curves:
        must = [p[0] for p in curves[control["must_lc"]]["points"] if t0 + 1e-12 < p[0] <= t_end + 1e-9]
    grid = [t0 + k * dt for k in range(1, control["time_steps"] + 1)]
    # a grid event within 1e-9 of a must point IS that must point (FEBio lands the step on it): merge before rounding,
    # or a 12-decimal archive time (0.266666666667) puts 0.333333333334 next to the must point 0.333333333333 and
    # both get a record (found by the implementer against real FEBio 4.13, which writes one)
    grid = [next((m for m in must if abs(t - m) < 1e-9), t) for t in grid]
    times = sorted({round(t, 12) for t in grid} | {round(t, 12) for t in must})
    if not restart and plot:
        Path(plot).write_bytes(b"XPLT stand-in\n")

    lines = [" FEBio version 4.13.0 (stand-in)", ""]
    if restart and dump_level == 2:
        lines += dump_lines(dump_name)
        write_archive(Path(dump_name), {"time": t0, "model": model_text, "curves": {str(k): v for k, v in curves.items()},
                                        "outputs": outputs, "dump_name": dump_name, "dump_level": dump_level,
                                        "plot": plot})
        if spec.get("hang_after_first_dump"):
            hang(spec, log, lines)
    if spec.get("hang") == ("restart" if restart else "root"):
        hang(spec, log, lines + [f"===== beginning time step 1 : {times[0] if times else t0:g} ====="])
    if restart and any(item["tag"] == "element_data" and set(
            item["ids"] if item["ids"] is not None else model.element_ids) & model.stub_elements for item in outputs):
        crash = lines + [f"===== beginning time step 1 : {times[0] if times else t0:g} =====",
                         f" Nonlinear solution status: time= {times[0] if times else t0:g}", "\tstiffness updates = 1"]
        if log is not None:
            log.write_text("\n".join(crash) + "\n", encoding="ascii")
        return 0xC0000005  # FEBio 4.13 dies here: element data of rigid stubs in a restart (measured)
    records = []
    for i, t in enumerate(times, 1):
        lines.append(f"===== beginning time step {i} : {t:g} =====")
        lines.append(f"------- converged at time : {t:g}")
        if any(abs(t - m) < 1e-9 for m in must):
            records.append([t, positions(model, curves, t, spec, control)])
    last = times[-1] if times else t0
    log_ends_early = spec.get("log_ends_early") and (
        not spec.get("fail_on") or spec["fail_on"] == ("restart" if restart else "root"))
    if log_ends_early and len(times) >= 2:
        del lines[-2:]  # the planned end's step is not in the log: its last convergence is one step short

    state = {"time": last, "model": model_text, "curves": {str(k): v for k, v in curves.items()},
             "outputs": outputs, "dump_name": dump_name, "dump_level": dump_level, "plot": plot}
    if dump_level == 2 and defect != "no_final_dump":
        if defect == "dump_before_last" and len(lines) >= 2:
            lines[-2:-2] = dump_lines(dump_name)
        else:
            lines += dump_lines(dump_name)
        write_archive(Path(dump_name), state)
    elif dump_level is not None and dump_level != 2:
        write_archive(Path(dump_name), state)
    if restart and dump_level == 2 and defect == "no_final_dump":
        write_archive(Path(dump_name), {**state, "time": t0})  # only the start write happened
    if spec.get("archive_bytes") == "random64" and dump_level is not None:
        Path(dump_name).write_bytes(random.Random(38).randbytes(64))
    if spec.get("archive_bytes") in ("bad_head", "start_time") and dump_level is not None:
        raw = bytearray(Path(dump_name).read_bytes())
        if spec["archive_bytes"] == "bad_head":
            raw[0] ^= 0xFF  # one byte of the 13-byte head
        else:  # a full-size dump stamped with the segment's start time: the end-of-segment write never happened
            raw[len(DUMP_HEAD):len(DUMP_HEAD) + 8] = struct.pack("<d", float(t0))
        Path(dump_name).write_bytes(bytes(raw))

    converged = [i for i, line in enumerate(lines) if line.startswith("------- converged at time")]
    if spec.get("last_converged_token") is not None and converged:
        lines[converged[-1]] = f"------- converged at time : {spec['last_converged_token']}"
    if spec.get("converged_order") == "ties" and len(converged) >= 3:
        for k in converged[-3:-1]:
            lines[k] = lines[converged[-1]]
    elif spec.get("converged_order") == "nan" and len(converged) >= 3:
        lines[converged[0]] = "------- converged at time : nan"
    elif spec.get("converged_order") and len(converged) >= 3:
        a, b = converged[:2]
        lines[a], lines[b] = (lines[b], lines[a]) if spec["converged_order"] == "swap" else (lines[a], lines[a])

    if defect == "too_few" and records:
        records.pop()
    if defect == "wrong_time" and len(records) > 2:
        mid = len(records) // 2
        records[mid][0] += 0.5 * (records[1][0] - records[0][0])

    def ids_of(item):
        return item["ids"] if item["ids"] is not None else list(model.ids)

    for item in outputs:
        if item["tag"] != "node_data":
            continue
        ids = ids_of(item)
        out = []
        for k, (t, pos) in enumerate(records, 1):
            out.append(f"*Step  = {k}")
            token = (spec.get("time_tokens") or {}).get(str(k))
            out.append(f"*Time  = {token}" if token is not None
                       else f"*Time  = {t:.9g}")
            out.append(f"*Data  = {item['name']}")
            rows = []
            for n in ids:
                if item["data"] == "x;y;z":
                    v = pos[n]
                else:  # velocity: a backward difference; anything else: zeros
                    prev = records[k - 2][1][n] if k > 1 else model.rest[n]
                    h = t - (records[k - 2][0] if k > 1 else t0)
                    v = [(pos[n][a] - prev[a]) / h for a in range(3)] if item["data"] == "vx;vy;vz" else [0.0] * 3
                rows.append([n, *v])
            mid = len(records) // 2 + 1
            if k == mid:
                if defect == "truncated_row":
                    rows[len(rows) // 3] = rows[len(rows) // 3][:3]
            out.extend(",".join([str(r[0])] + [g12(v) for v in r[1:]]) for r in rows)
        Path(item["file"]).write_bytes(("\r\n".join(out) + ("\r\n" if out else "")).encode("ascii"))
    for item in outputs:
        if item["tag"] != "element_data":
            continue
        ids = item["ids"] if item["ids"] is not None else list(model.element_ids)
        stress_defect = spec.get("stress_defect")
        if stress_defect and spec.get("fail_on") and spec["fail_on"] != ("restart" if restart else "root"):
            stress_defect = None
        bad = len(records) // 2  # 0-based record index (G-16)
        out = []
        for k, (t, _) in enumerate(records, 1):
            shown = t + 0.5 / 30 if stress_defect == "wrong_time" and k - 1 == bad else t
            out += [f"*Step  = {k}", f"*Time  = {shown:.9g}", f"*Data  = {item['name']}"]
            for j, e in enumerate(ids):  # a made-up but deterministic stress for tissue elements (MPa)
                sx = 1e-3 * t + 1e-7 * e if e in model.tissue_elements else 0.0
                values = [sx, 0.0, 0.0, 0.0, 0.0, 0.0]
                if stress_defect == "truncated_row" and k - 1 == bad and j == len(ids) // 3:
                    values = values[:3]
                out.append(",".join([str(e)] + [g12(v) for v in values]))
        Path(item["file"]).write_bytes(("\r\n".join(out) + ("\r\n" if out else "")).encode("ascii"))

    if defect == "short_log":
        lines = lines[: len(lines) // 2]
    elif defect == "error_termination":
        if spec.get("error_box"):
            rule = " " + "*" * 75
            lines += [rule, " *" + "ERROR".center(73) + "*", *(f" *  {text}".ljust(75) + "*" for text in spec["error_box"]), rule]
        lines.append(" E R R O R   T E R M I N A T I O N")
    else:
        if spec.get("no_contact_pairs"):
            lines.append(" No contact pairs found")
        lines += ["", " N O R M A L   T E R M I N A T I O N", ""]
    if log is not None:
        log.write_text("\n".join(lines) + "\n", encoding="ascii")
    if defect == "abnormal_exit":
        return 3
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
