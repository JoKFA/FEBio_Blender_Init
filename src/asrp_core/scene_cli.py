"""Command-line interface for the scene store."""

import argparse
import sys
from pathlib import Path

from asrp_core import revision_store, scene_edit, scene_view
from asrp_core.cli_common import error_exit, write_json
from asrp_core.revision_store import RevisionError, canonical


def _import_v1(args: argparse.Namespace) -> int:
    from asrp_core import v1_revision

    try:
        root = Path(args.store).resolve()
        if args.expect_store_id is not None:
            revision_store.open_store(root, args.expect_store_id)
        source, frozen = v1_revision.read_source(Path(args.source))
        if root.is_relative_to(source.parent):
            raise RevisionError("invalid", "Store must be outside its source directory", "--store")
        result = revision_store.publish(root, frozen, action="import_v1", expected_store_id=args.expect_store_id,
                                        source_hint=str(source))
    except RevisionError as exc:
        return error_exit(exc)
    except OSError as exc:
        return error_exit(RevisionError("io", str(exc), exc.filename))
    except (ValueError, RuntimeError) as exc:
        return error_exit(RevisionError("invalid", str(exc)))
    write_json(sys.stdout, result)
    return 0


def _inspect(args: argparse.Namespace) -> int:
    try:
        if (args.edge is None) != (args.bundle is None):
            raise RevisionError("usage", "--edge and --bundle must be supplied together")
        root = Path(args.store).resolve()
        store_id = revision_store.open_store(root, args.expect_store_id)
        manifest = revision_store.read_manifest(root, args.revision)
        if manifest.get("format") == revision_store.V1_REVISION_FORMAT:
            if args.edge is not None:
                raise RevisionError("unsupported_format", "Edge provenance requires a v2 scene",
                                    "scene.json#/format", "asrp-scene/2", revision_store.V1_REVISION_FORMAT)
            view = scene_view.inspect_v1(root, args.revision, store_id, manifest)
        else:
            from asrp_core import scene_v2

            fmt = manifest.get("format_version", manifest.get("format"))
            if fmt != scene_v2.FORMAT:
                raise RevisionError("unsupported_format", "Unknown scene revision format",
                                    "scene.json#/format_version", scene_v2.FORMAT, fmt)
            if args.edge is None:
                for _ in scene_v2.verified_blobs(root, manifest):
                    pass
                view = scene_v2.view(manifest, store_id, args.revision)
            else:
                from asrp_core.edge_provenance import query

                view = query(root, manifest, store_id, args.revision, args.edge, Path(args.bundle))
        data = canonical(view) + b"\n"  # the whole view first: an error leaves stdout empty
    except RevisionError as exc:
        return error_exit(exc)
    except OSError as exc:
        return error_exit(RevisionError("io", str(exc), exc.filename))
    except (ValueError, RuntimeError) as exc:
        return error_exit(RevisionError("invalid", str(exc)))
    sys.stdout.buffer.write(data)
    sys.stdout.buffer.flush()
    return 0


def _edit(args: argparse.Namespace) -> int:
    try:
        if args.patch == "-":
            data = sys.stdin.buffer.read()
        else:
            try:
                data = Path(args.patch).read_bytes()
            except FileNotFoundError as exc:
                raise RevisionError("missing", "Patch file is missing", args.patch) from exc
        result = scene_edit.edit(Path(args.store).resolve(), args.revision, data, args.expect_store_id)
    except RevisionError as exc:
        return error_exit(exc)
    except OSError as exc:
        return error_exit(RevisionError("io", str(exc), exc.filename))
    except (ValueError, RuntimeError) as exc:
        return error_exit(RevisionError("invalid", str(exc)))
    write_json(sys.stdout, result)
    return 0


def add_scene_commands(sub) -> None:
    bundle = sub.add_parser("import-bundle", help="import a sealed static Ziva capture", allow_abbrev=False)
    bundle.add_argument("source", metavar="BUNDLE")
    bundle.add_argument("--store", required=True)
    bundle.add_argument("--expect-store-id")
    bundle.set_defaults(func=_import_bundle)
    parser = sub.add_parser("scene", help="work with immutable scene revisions")
    scene_commands = parser.add_subparsers(dest="scene_command", required=True)
    command = scene_commands.add_parser("import-v1", help="import an old scene and its dependencies verbatim",
                                        allow_abbrev=False)
    command.add_argument("source", metavar="folder-or-scene.json")
    command.add_argument("--store", required=True)
    command.add_argument("--expect-store-id")
    command.set_defaults(func=_import_v1)
    command = scene_commands.add_parser("migrate-v1", help="migrate a v1 scene folder to v2", allow_abbrev=False)
    command.add_argument("source", metavar="SOURCE")
    command.add_argument("--store", required=True)
    command.add_argument("--expect-store-id")
    command.set_defaults(func=_migrate_v1)
    command = scene_commands.add_parser("inspect", help="print the scene view of a published revision",
                                        allow_abbrev=False)
    command.add_argument("revision", metavar="R")
    command.add_argument("--store", required=True)
    command.add_argument("--expect-store-id")
    command.add_argument("--edge", metavar="ID")
    command.add_argument("--bundle", metavar="DIR")
    command.set_defaults(func=_inspect)
    command = scene_commands.add_parser("edit", help="publish a child revision from a parent and a patch",
                                        allow_abbrev=False)
    command.add_argument("revision", metavar="R")
    command.add_argument("--store", required=True)
    command.add_argument("--patch", required=True, metavar="FILE-OR-DASH")
    command.add_argument("--expect-store-id")
    command.set_defaults(func=_edit)


def _publish_import(args, adopt, action):
    try:
        root, source = Path(args.store).resolve(), Path(args.source).resolve()
        if root.is_relative_to(source):
            raise RevisionError("invalid", "Store must be outside its source directory", "--store")
        if args.expect_store_id is not None:
            revision_store.open_store(root, args.expect_store_id)
        result = revision_store.publish(root, adopt(source), action=action, expected_store_id=args.expect_store_id,
                                        source_hint=str(source))
    except RevisionError as exc:
        return error_exit(exc)
    except OSError as exc:
        return error_exit(RevisionError("io", str(exc), exc.filename))
    except (ValueError, RuntimeError, OverflowError) as exc:
        return error_exit(RevisionError("invalid", str(exc)))
    write_json(sys.stdout, result)
    return 0


def _import_bundle(args):
    from asrp_core.ziva_bundle import adopt

    return _publish_import(args, adopt, "import_bundle")


def _migrate_v1(args):
    from asrp_core.scene_migration import adopt

    return _publish_import(args, adopt, "migrate_v1")
