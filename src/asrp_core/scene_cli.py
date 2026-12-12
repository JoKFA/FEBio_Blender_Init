"""Command-line interface for the scene store."""

import argparse
import sys
from pathlib import Path

from asrp_core import revision_store, scene_edit
from asrp_core.cli_common import error_exit, write_json
from asrp_core.revision_store import RevisionError, canonical


def _inspect(args: argparse.Namespace) -> int:
    try:
        if (args.edge is None) != (args.bundle is None):
            raise RevisionError("usage", "--edge and --bundle must be supplied together")
        root = Path(args.store).resolve()
        store_id = revision_store.open_store(root, args.expect_store_id)
        manifest = revision_store.read_manifest(root, args.revision)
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
    except KeyboardInterrupt:  # only before the publish: from there Ctrl+C waits (scene_tet.interrupts_deferred)
        return error_exit(RevisionError("cancelled", "Cancelled by the user; nothing was published"))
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
    from asrp_core import scene_tet

    try:
        root, source = Path(args.store).resolve(), Path(args.source).resolve()
        if root.is_relative_to(source):
            raise RevisionError("invalid", "Store must be outside its source directory", "--store")
        # the identity of the store the import begins on, None for a folder still to become one: the publish refuses
        # another store at the path (P1-19)
        started = args.expect_store_id
        if started is not None or root.is_dir():
            started = revision_store._store_for_import(root, started, initialize=False)
        frozen = adopt(source)
        meshes = scene_tet.import_meshes(root, frozen)  # before the writer lock; writes nothing
        with scene_tet.interrupts_deferred() as caught:
            result = revision_store.publish(root, frozen, action=action, expected_store_id=started,
                                            source_hint=str(source), after=lambda r: scene_tet.write_cache(r, meshes))
        result["warnings"] = [*result["warnings"], *scene_tet.interrupted_warning(caught)]
        result["tet_meshes"] = scene_tet.receipt(meshes)
    except KeyboardInterrupt:  # only before the publish: from there Ctrl+C waits
        return error_exit(RevisionError("cancelled", "Cancelled by the user; nothing was written"))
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

