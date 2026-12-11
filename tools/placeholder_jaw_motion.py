"""Write the placeholder jaw motion of T-06a as a formal segment (asrp-segment/1; our test motion, not a lab motion).

    uv run python tools/placeholder_jaw_motion.py STORE REVISION OUT [--driver CHANNEL]

Frames 0-14 the jaw stays still (gravity only, as in the lab's pipeline); frames 14-32 it opens to OPEN_DEG about the
hinge of the driver (the one given, else the scene's one hinge driver), frames 32-50 it closes again; 51 frames at the
scene's fps. The angle follows a half cosine in each half, so the jaw starts and stops without a jump in speed. 12
degrees is a value we chose (docs/09 T-06a card).

Which way is "open" is read off the geometry, not assumed: the sign is the one that moves the centre of the bones that
follow the driver down (-Z). The turn goes through asrp_core.trajectory.hinge_transforms (ADR-21), as for a lab motion.
"""

import argparse
import json
import math
from pathlib import Path

import numpy as np

from asrp_core import revision_store as store
from asrp_core import trajectory

OPEN_DEG = 12.0
STILL_UNTIL = 14  # last frame of the gravity-only settle (frames 0..14)
OPEN_AT = 32  # fully open
FRAMES = 51  # 0..50: closed again at the last frame


def angles_deg(open_deg: float = OPEN_DEG) -> list[float]:
    """The placeholder's hinge angle (degrees, magnitude) per frame."""
    out = []
    for f in range(FRAMES):
        if f <= STILL_UNTIL:
            s = 0.0
        elif f <= OPEN_AT:
            s = (f - STILL_UNTIL) / (OPEN_AT - STILL_UNTIL)
        else:
            s = (FRAMES - 1 - f) / (FRAMES - 1 - OPEN_AT)
        out.append(open_deg * (1 - math.cos(math.pi * s)) / 2)
    return out


def hinge_driver(manifest: dict, name: str | None) -> dict:
    hinges = [d for d in manifest["drivers"] if d.get("hinge") is not None and (name is None or d["channel"] == name)]
    if len(hinges) != 1:
        raise SystemExit(f"{len(hinges)} hinge drivers match {name or 'the scene'}; give --driver CHANNEL")
    return hinges[0]


def opening_sign(root: Path, manifest: dict, driver: dict) -> float:
    """+1 or -1: the turn about the hinge that moves the followers' centre down."""
    surfaces = {s["id"]: s for s in manifest["surfaces"]}
    points = np.concatenate([json.loads(store._read_blob(root, surfaces[o["surface_id"]]["mesh"]))["vertices_mm"]
                             for o in manifest["objects"] if o.get("driver_id") == driver["id"]])
    centre = points.mean(axis=0)
    hinge = driver["hinge"]
    [turned] = trajectory.hinge_transforms(hinge["pivot_mm"]["value"], hinge["axis"]["value"], [math.radians(1.0)])
    return 1.0 if trajectory.apply(turned, centre)[2] < centre[2] else -1.0


def build(root: Path, revision: str, driver: str | None = None, open_deg: float = OPEN_DEG) -> dict:
    manifest = store.read_manifest(root, revision)
    row = hinge_driver(manifest, driver)
    sign = opening_sign(root, manifest, row)
    angles = [sign * math.radians(a) for a in angles_deg(open_deg)]
    hinge = row["hinge"]
    return {"format": "asrp-segment/1", "fps": manifest["solver"]["fps"]["value"], "start_frame": 0,
            "end_frame": FRAMES - 1, "initialization": {"kind": "gravity", "settle_until_frame": STILL_UNTIL},
            "drivers": {row["channel"]: trajectory.hinge_transforms(hinge["pivot_mm"]["value"], hinge["axis"]["value"],
                                                                    angles)},
            "landmarks": {}, "title": f"Prototype 1: jaw opens {open_deg:g} deg"}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("store", type=Path)
    parser.add_argument("revision")
    parser.add_argument("out", type=Path)
    parser.add_argument("--driver")
    args = parser.parse_args()
    doc = build(args.store, args.revision, args.driver)
    args.out.write_text(json.dumps(doc), encoding="utf-8")
    print(f"wrote {args.out}: {FRAMES} frames, {next(iter(doc['drivers']))} opens to {OPEN_DEG:g} degrees at frame {OPEN_AT}")


if __name__ == "__main__":
    main()
