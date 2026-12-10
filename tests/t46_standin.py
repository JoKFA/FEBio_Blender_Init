"""A stand-in for FEBio 4.13, for the T-46 tests that must not start a real solver.

It is SYNTHETIC. It solves nothing. It reads the .feb it is given, evaluates the rigid-body load curves written in
that file (value x piecewise-linear curve at the record time), and moves every tissue node and every node of a
rigid body by hand-chosen rules:

- a rigid body's nodes (its stub tets, its NodeSets named in <bc type="rigid">) move by that body's own prescribed
  translation, read from the .feb's `rigid_displacement` blocks (a `rigid_fixed` body, or one whose curves are all
  zero, stays); a rotation curve that is not zero is refused (the test scenes only translate);
- a tissue node moves by the translation of the one body that holds tissue nodes hard (a `<bc type="rigid">` node
  set that contains tissue nodes). Springs do not move anything. So every tissue node moves by the SAME vector, and
  the expected display coordinates are known by hand: rest display vertex + that vector (the barycentric weights of
  a display vertex sum to 1).

It writes the files real FEBio 4.13 writes for these runs (docs/05; tests/t46_standin.py was checked against a real
run's `positions.txt` and `model.log`): the log with a `version 4.13.0` line, one `converged at time` line per step
and the normal-termination banner, and `positions.txt` in the `node_data` layout (CRLF, `*Step`, `*Time`, `*Data`,
then `id,x,y,z` rows with 12 significant digits). Frame 0 is not written, as in real FEBio.

Defects are injected through a JSON spec in the environment variable ASRP_T46_SPEC (a path), so the same program
makes the good runs and the bad ones. Used as a script (`python t46_standin.py -i model.feb -o model.log ...`); the
helper `install` writes the wrapper that ASRP_FEBIO points at.
"""

import json
import os
import stat
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

SPEC_ENV = "ASRP_T46_SPEC"
HERE = Path(__file__).resolve()


def install(folder: Path, spec: dict | None = None) -> dict:
    """Write the .cmd wrapper (and the spec file) into `folder`; return the environment that points ASRP_FEBIO at it."""
    folder.mkdir(parents=True, exist_ok=True)
    wrapper = folder / "febio_standin.cmd"
    wrapper.write_text(f'@"{sys.executable}" "{HERE}" %*\r\n', encoding="ascii", newline="")
    wrapper.chmod(wrapper.stat().st_mode | stat.S_IEXEC)
    env = {"ASRP_FEBIO": str(wrapper)}
    if spec is not None:
        path = folder / "standin_spec.json"
        path.write_text(json.dumps(spec), encoding="utf-8")
        env[SPEC_ENV] = str(path)
    return env


# --- reading the .feb ------------------------------------------------------------------------------------------


def _floats(text: str) -> list[float]:
    return [float(x) for x in text.split(",")]


def curve(root: ET.Element, lc: int):
    """The load controller `lc` as a function of time (LINEAR, constant outside its points)."""
    for c in root.iter("load_controller"):
        if int(c.get("id")) == lc:
            pts = [_floats(p.text) for p in c.iter("pt")]
            ts = [p[0] for p in pts]
            vs = [p[1] for p in pts]

            def f(t, ts=ts, vs=vs):
                if t <= ts[0]:
                    return vs[0]
                for k in range(1, len(ts)):
                    if t <= ts[k]:
                        return vs[k - 1] + (vs[k] - vs[k - 1]) * (t - ts[k - 1]) / (ts[k] - ts[k - 1])
                return vs[-1]

            return f
    raise SystemExit(f"stand-in: load controller {lc} not found")


class Model:
    def __init__(self, feb: Path):
        self.root = ET.parse(feb).getroot()
        self.node_ids, rest = [], []
        for n in self.root.find("Mesh/Nodes"):
            self.node_ids.append(int(n.get("id")))
            rest.append(_floats(n.text))
        self.rest = rest
        mats = {m.get("name"): m.get("type") for m in self.root.find("Material")}
        domains = {d.get("name"): d.get("mat") for d in self.root.find("MeshDomains")}
        self.sets = {s.get("name"): [int(x) for x in s.text.split(",")] for s in self.root.iter("NodeSet")}
        self.body_nodes: dict[str, set[int]] = {}
        self.tissue_nodes: set[int] = set()
        self.tets: list[list[int]] = []
        self.tissue_tets: list[int] = []
        for el in self.root.iter("Elements"):
            mat = domains.get(el.get("name"))
            rows = [[int(x) for x in e.text.split(",")] for e in el]
            if mats.get(mat) == "rigid body":
                self.body_nodes.setdefault(mat, set()).update(n for r in rows for n in r)
            else:
                first = len(self.tets)
                self.tets.extend(rows)
                self.tissue_tets.extend(range(first, len(self.tets)))
                self.tissue_nodes.update(n for r in rows for n in r)
        self.hard_body = None
        for bc in self.root.find("Boundary"):
            if bc.get("type") != "rigid":
                continue
            body, nodes = bc.find("rb").text, set(self.sets[bc.get("node_set")])
            self.body_nodes.setdefault(body, set()).update(nodes)
            if nodes & self.tissue_nodes and self.hard_body is None:
                self.hard_body = body
        self.bcs = []
        rigid = self.root.find("Rigid")
        for bc in rigid if rigid is not None else []:
            if bc.get("type") == "rigid_fixed":
                continue
            self.bcs.append((bc.get("type"), bc.find("rb").text, (bc.findtext("dof") or "").strip(),
                             float(bc.find("value").text), int(bc.find("value").get("lc"))))
        self.step_size = float(self.root.findtext("Control/step_size"))
        self.steps = int(self.root.findtext("Control/time_steps"))
        # FEBio writes the node data only at the must points (OUTPUT_MUST_POINTS): the `must_points` controller has one
        # point per frame, so with S substeps per frame every S-th step is a record. One substep: every step, as before.
        self.record_every = 1
        for ctl in self.root.iter("load_controller"):
            if ctl.get("name") == "must_points":
                times = [_floats(p.text)[0] for p in ctl.iter("pt")]
                if len(times) >= 2:
                    self.record_every = max(1, round((times[1] - times[0]) / self.step_size))

    def translation(self, body: str, t: float) -> list[float]:
        out = [0.0, 0.0, 0.0]
        for kind, rb, dof, value, lc in self.bcs:
            if rb != body:
                continue
            if kind == "rigid_displacement":
                out["xyz".index(dof)] += value * curve(self.root, lc)(t)
            elif kind == "rigid_rotation" and abs(value * curve(self.root, lc)(t)) > 1e-12:
                raise SystemExit("stand-in: a rotating body is not supported")
        return out

    def moves(self, t: float) -> dict[int, list[float]]:
        """Node id -> translation at time t."""
        shift = {n: [0.0] * 3 for n in self.node_ids}
        hard = self.translation(self.hard_body, t) if self.hard_body else [0.0] * 3
        for n in self.tissue_nodes:
            shift[n] = hard
        for body, nodes in self.body_nodes.items():
            d = self.translation(body, t)
            for n in nodes:
                shift[n] = d
        return shift


# --- writing what FEBio writes ---------------------------------------------------------------------------------


def g12(x: float) -> str:
    return "nan" if x != x else f"{x:.12g}"


def main(argv: list[str]) -> int:
    opts = dict(zip(argv[::2], argv[1::2], strict=False))
    feb = Path(opts["-i"])
    log = Path(opts["-o"])
    spec = json.loads(Path(os.environ[SPEC_ENV]).read_text(encoding="utf-8")) if os.environ.get(SPEC_ENV) else {}
    defect = spec.get("defect")
    if spec.get("ran_marker"):  # lets a test see that the solver was started at all
        Path(spec["ran_marker"]).write_text("ran", encoding="utf-8")
    model = Model(feb)
    frames = model.steps
    per = model.record_every
    records = []
    ids = list(model.node_ids)
    for i in range(1, frames + 1):
        if i % per:
            continue
        t = i * model.step_size
        move = model.moves(t)
        rows = []
        for k, n in enumerate(ids):
            p = [model.rest[k][a] + move[n][a] for a in range(3)]
            for extra in spec.get("move", []):
                if extra["node"] == n and i >= extra["from_step"]:
                    p = [p[a] + extra["vec"][a] for a in range(3)]
            rows.append([n, *p])
        records.append([i, t, rows])
    if defect == "extra_record":
        records.append([frames + per, (frames + per) * model.step_size, records[-1][2]])
    if defect == "missing_record":
        records.pop(len(records) // 2)
    if defect == "bad_time":
        records[len(records) // 2][1] += 0.5 * model.step_size
    if defect == "repeated_time":
        records[3][1] = records[2][1]
    if defect == "missing_row":
        del records[len(records) // 2][2][len(ids) // 3]
    if defect == "duplicate_row":
        records[len(records) // 2][2][5] = list(records[len(records) // 2][2][4])
    if defect == "wrong_order":
        r = records[len(records) // 2][2]
        r[4], r[5] = r[5], r[4]
    if defect == "nan":
        records[len(records) // 2][2][len(ids) // 2][2] = float("nan")
    if defect == "inf":
        records[len(records) // 2][2][len(ids) // 2][2] = float("inf")
    text = ""
    for step, t, rows in records:
        text += f"*Step  = {step}\r\n*Time  = {t:.9g}\r\n*Data  = positions\r\n"
        for r in rows:
            text += f"{int(r[0])},{g12(r[1])},{g12(r[2])},{g12(r[3])}\r\n"
    data = text.encode("ascii")
    if defect == "truncate":
        data = data[: -len(data) // (2 * len(records)) - 3]  # the last record loses part of a row
    (feb.parent / "positions.txt").write_bytes(data)
    (feb.parent / opts.get("-p", "model.xplt")).write_bytes(b"FEBio-standin-xplt\x00" * 4)
    out = [" version 4.13.0 (synthetic stand-in, tests/t46_standin.py)\n"]
    for i in range(1, frames + 1):
        out.append(f"===== beginning time step {i} : {i * model.step_size:g} =====\n")
        out.append(f"------- converged at time : {i * model.step_size:g}\n")
    if defect == "no_contact":
        out.append(" No contact pairs found\n")
    if defect == "short_log":
        out = out[:-6]
    out.append(" E R R O R   T E R M I N A T I O N\n" if defect == "error_termination"
               else " N O R M A L   T E R M I N A T I O N\n")
    if defect == "no_termination":
        out.pop()
    log.write_text("".join(out), encoding="ascii")
    return 3 if defect == "exit3" else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
