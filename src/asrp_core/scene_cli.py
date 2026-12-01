"""Command-line interface for the scene store."""

import argparse
import sys
from pathlib import Path

from asrp_core import revision_store, scene_view, v1_revision
from asrp_core.revision_store import RevisionError, canonical


def _write_json(stream, value) -> None:
    stream.buffer.write(canonical(value) + b"\n")
    stream.buffer.flush()


def _error(error: RevisionError) -> int:
    _write_json(sys.stderr, error.details)
    return 2 if error.details["code"] == "usage" else 1


class SceneArgumentParser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        raise SystemExit(_error(RevisionError("usage", message)))


def _import_v1(args: argparse.Namespace) -> int:
    try:
        root = Path(args.store).resolve()
        if args.expect_store_id is not None:
            revision_store.open_store(root, args.expect_store_id)
        source, frozen = v1_revision.read_source(Path(args.source))
        result = revision_store.publish(root, frozen, action="import_v1", expected_store_id=args.expect_store_id,
                                        source_hint=str(source))
    except RevisionError as exc:
        return _error(exc)
    except OSError as exc:
        return _error(RevisionError("io", str(exc), exc.filename))
    except (ValueError, RuntimeError) as exc:
        return _error(RevisionError("invalid", str(exc)))
    _write_json(sys.stdout, result)
    return 0


def _inspect(args: argparse.Namespace) -> int:
    try:
        view = scene_view.inspect(Path(args.store).resolve(), args.revision, args.expect_store_id)
        data = canonical(view) + b"\n"  # the whole view first: an error leaves stdout empty
    except RevisionError as exc:
        return _error(exc)
    except OSError as exc:
        return _error(RevisionError("io", str(exc), exc.filename))
    except (ValueError, RuntimeError) as exc:
        return _error(RevisionError("invalid", str(exc)))
    sys.stdout.buffer.write(data)
    sys.stdout.buffer.flush()
    return 0


def add_scene_commands(sub) -> None:
    parser = sub.add_parser("scene", help="work with immutable scene revisions")
    scene_commands = parser.add_subparsers(dest="scene_command", required=True)
    command = scene_commands.add_parser("import-v1", help="import an old scene and its dependencies verbatim",
                                        allow_abbrev=False)
    command.add_argument("source", metavar="folder-or-scene.json")
    command.add_argument("--store", required=True)
    command.add_argument("--expect-store-id")
    command.set_defaults(func=_import_v1)
    command = scene_commands.add_parser("inspect", help="print the scene view of a published revision",
                                        allow_abbrev=False)
    command.add_argument("revision", metavar="R")
    command.add_argument("--store", required=True)
    command.add_argument("--expect-store-id")
    command.set_defaults(func=_inspect)
