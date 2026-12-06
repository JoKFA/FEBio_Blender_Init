"""The official-example judge for T-46 acceptance 5 (heavy: it needs the real FEBio, no lab data).

Reference: FEBio's own TestSuite problem `Verify/dy01.feb` (commit fef15951, SHA-256 below; the file carries
no licence, so it stays outside the repo and is found through tools/local_paths.official_examples()), run AS IS by the real FEBio with one change to a copy, an added node_data logfile record (output only).
Candidate: the implementer's tet4 rewrite of the same problem, run by the same FEBio. A uniform body force on a free
body moves every node identically whatever the element type (F_i = (sum_j M_ij) b), so the eight corner nodes must
match the official run at every step. Nothing here imports asrp_core. `split_to_tet4` is the test writer's own
rewrite; it is used only to show the judge passing on a good rewrite and failing on perturbed ones.
"""

import hashlib
import re
import subprocess
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import local_paths  # noqa: E402

_FOLDER = local_paths.official_examples()
OFFICIAL = _FOLDER / "dy01.feb" if _FOLDER else None
OFFICIAL_SHA256 = "3672ed87136052fa286dd561f631804cc5c1994bff2397c68766a103f1895820"
LOGFILE = '\t\t<logfile>\n\t\t\t<node_data data="x;y;z" name="positions" delim="," file="positions.txt"/>\n\t\t</logfile>\n'


def add_logfile(text: str) -> str:
    """The only change made to a copy of an official file: an output record of the node positions."""
    if "<node_data" in text:
        return text
    assert text.count("</Output>") == 1
    return text.replace("</Output>", LOGFILE + "\t</Output>")


def split_to_tet4(text: str) -> str:
    """dy01 with its one hex8 split into six tet4 (same nodes, material, integrator, body load and curves)."""
    nodes = {int(i): [float(x) for x in v.split(",")] for i, v in re.findall(r'<node id="(\d+)">([^<]+)</node>', text)}
    (hexa,) = re.findall(r'<elem id="1">([^<]+)</elem>', text)
    h = [int(x) for x in hexa.split(",")]
    tets = []
    for a, b, c, d in ((0, 1, 2, 6), (0, 2, 3, 6), (0, 3, 7, 6), (0, 7, 4, 6), (0, 4, 5, 6), (0, 5, 1, 6)):
        t = [h[a], h[b], h[c], h[d]]
        p = np.array([nodes[n] for n in t])
        if np.linalg.det(p[1:] - p[0]) < 0:
            t[1], t[2] = t[2], t[1]
        tets.append(t)
    rows = "".join(f'\t\t\t<elem id="{i + 1}">{",".join(map(str, t))}</elem>\n' for i, t in enumerate(tets))
    out = re.sub(r'<Elements type="hex8" name="Part4">.*?</Elements>',
                 lambda m: f'<Elements type="tet4" name="Part4">\n{rows}\t\t</Elements>', text, flags=re.S)
    assert out != text
    return out


def perturb(text: str, kind: str) -> str:
    """A wrong copy: the judge must fail each of these."""
    if kind == "density":
        return text.replace("<density>1000</density>", "<density>1100</density>")
    if kind == "gravity_sign":
        return text.replace('<z lc="3">1</z>', '<z lc="3">-1</z>')
    if kind == "curve":
        return text.replace("<pt>1,1</pt>\n\t\t\t</points>\n\t\t</load_controller>\n\t</LoadData>",
                            "<pt>1,0.9</pt>\n\t\t\t</points>\n\t\t</load_controller>\n\t</LoadData>")
    if kind == "rhoi":
        return text.replace("<rhoi>-2</rhoi>", "<rhoi>0.5</rhoi>")
    raise ValueError(kind)


def run(feb_text: str, folder: Path, exe: Path, name: str = "model") -> Path:
    """Solve `feb_text` in `folder` with the real FEBio (the logfile record added); return positions.txt."""
    folder.mkdir(parents=True, exist_ok=True)
    feb = folder / f"{name}.feb"
    feb.write_text(add_logfile(feb_text), encoding="iso-8859-1", newline="\n")
    proc = subprocess.run([str(exe), "-i", feb.name, "-o", f"{name}.log", "-p", f"{name}.xplt", "-noconfig", "-silent"],
                          cwd=folder, capture_output=True, text=True, timeout=300)
    log = (folder / f"{name}.log").read_text(encoding="utf-8", errors="replace") if (folder / f"{name}.log").exists() else ""
    assert proc.returncode == 0 and "N O R M A L   T E R M I N A T I O N" in log, f"FEBio failed: {proc.stdout[-400:]}"
    return folder / "positions.txt"


def read_positions(path: Path):
    """(times, {node id: (steps, 3)}) from a node_data file, parsed by hand (no asrp_core)."""
    times, rows = [], {}
    for block in re.split(r"^\*Step", path.read_text(encoding="utf-8"), flags=re.M)[1:]:
        lines = block.splitlines()
        times.append(float(re.search(r"=\s*(\S+)", lines[1]).group(1)))
        for line in lines[3:]:
            if line.strip():
                i, *xyz = line.split(",")
                rows.setdefault(int(i), []).append([float(v) for v in xyz])
    return np.array(times), {i: np.array(v) for i, v in rows.items()}


def compare(reference: Path, candidate: Path, nodes=range(1, 9)):
    """Max |difference| over the corner nodes and steps, and where; also checks both ran the same times."""
    tr, pr = read_positions(reference)
    tc, pc = read_positions(candidate)
    assert len(tr) == len(tc) > 0, f"step counts differ: {len(tr)} vs {len(tc)}"
    assert np.allclose(tr, tc, rtol=0, atol=1e-8), "record times differ"
    worst = (0.0, None)
    for n in nodes:
        d = np.abs(pr[n] - pc[n])
        k = np.unravel_index(int(np.argmax(d)), d.shape)
        if d[k] >= worst[0]:
            worst = (float(d[k]), f"node {n} step {k[0] + 1} axis {'xyz'[k[1]]}: {pr[n][k]!r} vs {pc[n][k]!r}")
    return worst


def official_digest_ok() -> bool:
    return OFFICIAL is not None and OFFICIAL.is_file() and hashlib.sha256(OFFICIAL.read_bytes()).hexdigest() == OFFICIAL_SHA256
