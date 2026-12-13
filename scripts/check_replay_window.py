"""Review a local SEC-03 C2 bundle without using a live node or backend."""

import argparse
import json
import os
import stat
from hashlib import sha256
from pathlib import Path

from lora_testbed.replay_window_evidence import FORMAT, assess_replay_window

MAX_DOCUMENT_BYTES = 16 * 1024 * 1024


def unique_object(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("Duplicate JSON object fields")
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "bundle", type=Path, help=f"regular JSON file using format {FORMAT}"
    )
    args = parser.parse_args()
    try:
        before = args.bundle.lstat()
        if not stat.S_ISREG(before.st_mode) or before.st_size > MAX_DOCUMENT_BYTES:
            raise ValueError("Expected a regular bounded file")
        descriptor = os.open(args.bundle, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(descriptor, "rb") as stream:
            opened = os.fstat(stream.fileno())
            if not stat.S_ISREG(opened.st_mode) or not os.path.samestat(before, opened):
                raise ValueError("The supplied file changed")
            raw = stream.read(MAX_DOCUMENT_BYTES + 1)
        if len(raw) > MAX_DOCUMENT_BYTES:
            raise ValueError("Size limit exceeded")
        document = json.loads(raw, object_pairs_hook=unique_object)
    except (OSError, RecursionError, ValueError):
        parser.exit(
            2, "The bundle must be a regular, bounded JSON file with distinct fields.\n"
        )
    result = assess_replay_window(document)
    print(json.dumps({"bundle_sha256": sha256(raw).hexdigest(), **result}, indent=2))
    return 0 if result["outcome"] == "pass" else 1


if __name__ == "__main__":
    raise SystemExit(main())
