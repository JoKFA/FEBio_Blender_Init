"""What the command groups with a JSON error object share: output, the error exit, and the usage parser."""

import argparse
import sys

from asrp_core.revision_store import RevisionError, canonical


def write_json(stream, value) -> None:
    stream.buffer.write(canonical(value) + b"\n")
    stream.buffer.flush()


def error_exit(error: RevisionError) -> int:
    """Print the error object on stderr; 2 for a usage error, 1 for any other."""
    write_json(sys.stderr, error.details)
    return 2 if error.details["code"] == "usage" else 1


class JsonArgumentParser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        raise SystemExit(error_exit(RevisionError("usage", message)))
