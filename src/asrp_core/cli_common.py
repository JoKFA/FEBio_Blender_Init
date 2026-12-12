"""What the command groups with a JSON error object share: output, the error exit, and the usage parser."""

import argparse
import json
import sys

from asrp_core.revision_store import RevisionError, canonical


def write_json(stream, value) -> None:
    stream.buffer.write(canonical(value) + b"\n")
    stream.buffer.flush()


def _encodable(value):
    """Convert a detail to JSON values, falling back to safe text for other objects."""
    try:
        # Detach from custom containers so writing the error cannot call their methods again.
        return json.loads(canonical(value))
    except Exception:
        # Both the encoder and repr can execute methods on a diagnostic value.
        try:
            return ascii(value)
        except Exception:
            return "<unprintable value>"


def error_exit(error: RevisionError) -> int:
    """Print the error object on stderr; 2 for a usage error or a cancel (Ctrl+C), 1 for any other. No details value
    can make this raise: a value that canonical JSON cannot hold is printed as text."""
    details = {key: _encodable(value) for key, value in error.details.items()}
    write_json(sys.stderr, details)
    return 2 if details["code"] in ("usage", "cancelled") else 1


class JsonArgumentParser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        raise SystemExit(error_exit(RevisionError("usage", message)))
