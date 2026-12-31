"""Compare verified local byte ranges on a 32 MiB deterministic payload."""

import argparse
import base64
import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter

from scale import percentiles

from contextlink.search import elapsed
from contextlink.store import MAX_BLOB, Store
from contextlink.transcripts import attach_file


def run(limit):
    with TemporaryDirectory() as folder:
        home = Path(folder)
        store = Store(home, "sample")
        example = home / "sample.bin"
        example.write_bytes(bytes(range(256)) * (MAX_BLOB // 256))
        digest = attach_file(store, example, "sample", "main")["files"][0]["sha256"]
        store.attachment(digest, 0, limit)
        samples = []
        result = hashlib.sha256()
        offset = 0
        start = perf_counter()
        while offset is not None:
            tick = perf_counter()
            part = store.attachment(digest, offset, limit)
            samples.append(elapsed(tick))
            result.update(base64.b64decode(part["base64"], validate=True))
            offset = part["next_offset"]
        duration = elapsed(start)
        assert result.hexdigest() == digest
        return dict(
            size=MAX_BLOB,
            limit=limit,
            calls=len(samples),
            total_ms=duration,
            **percentiles(samples),
        )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--limit", type=int, default=24000)
    print(json.dumps(run(parser.parse_args().limit), indent=2))
