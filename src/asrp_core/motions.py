"""`asrp list-motions` and `asrp set-motion-title` on formal segments (store-and-results-interface.md 2.1; G-4).

A folder's `*.json` files are each checked as an `asrp-segment/1` without a build (`segment.outline`); the first file
that is not one refuses the whole listing at that file. A title is metadata of the user's own segment file: it never
enters a state's identity, and a segment that is a published state's evidence is never edited.
"""

import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile

from asrp_core import scene_v2 as v2
from asrp_core import segment
from asrp_core.revision_store import RevisionError

EVIDENCE = ("state.json", "results.json")  # a folder holding one of these is a published state's (or an export's)


def _read(path: Path) -> bytes:
    try:
        return path.read_bytes()
    except FileNotFoundError:
        raise RevisionError("missing", "The file does not exist", str(path)) from None
    except OSError as exc:
        raise RevisionError("invalid", f"The file cannot be read ({exc.strerror})", str(path)) from None


def list_motions(folder) -> dict:
    folder = Path(folder)
    if not folder.is_dir():
        raise RevisionError("missing", "The motion folder does not exist", str(folder))
    out = []
    for path in sorted((p for p in folder.glob("*.json") if not p.is_dir()), key=lambda p: p.name):
        doc = segment.outline(_read(path), str(path))
        out.append(dict(file=path.name, title=doc.get("title"), start_frame=doc["start_frame"],
                        end_frame=doc["end_frame"]))
    return dict(folder=str(folder.absolute()), motions=out)


def set_title(path, title) -> dict:
    path = Path(path)
    raw = _read(path)
    if any((path.parent / name).exists() for name in EVIDENCE):
        raise RevisionError("invalid", "This segment is a published state's evidence and is never edited", str(path))
    doc = segment.outline(raw, str(path))
    v2.require(segment.valid_title(title), "TITLE", "A title is one line of at most 34 characters", actual=title)
    doc["title"] = title
    data = json.dumps(doc, ensure_ascii=False, allow_nan=False).encode("utf-8")
    staged = NamedTemporaryFile(dir=path.parent, prefix=".asrp-title-", delete=False)
    try:
        with staged:  # a failed write is cleaned up below like a failed replace
            staged.write(data)
        os.replace(staged.name, path)  # atomic: the old file or the new one, never half of either
    finally:
        if os.path.exists(staged.name):
            os.unlink(staged.name)
    return dict(file=str(path.absolute()), title=title)
