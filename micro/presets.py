"""Build the two additional passenger counts for static playback with python3 -m micro.presets."""

import gzip
import json
from io import BytesIO

from . import replay
from .batch import SCENARIOS

PRESETS = (250, 750)


def encode(clip):
    payload = json.dumps(clip, separators=(",", ":"), allow_nan=False).encode("utf-8")
    buffer = BytesIO()
    # No filename or build timestamp in the gzip header.
    with gzip.GzipFile(fileobj=buffer, mode="wb", filename="", mtime=0) as stream:
        stream.write(payload)
    return buffer.getvalue()


def build(output):
    output.mkdir(parents=True, exist_ok=True)
    total = 0
    for people in PRESETS:
        for policy in SCENARIOS:
            clip = replay.build_replay(policy, people)
            if clip["policy"] != policy or clip["people"] != people:
                raise ValueError(f"Unexpected replay for {policy} / {people}")
            path = output / f"{policy}-{people}.json.gz"
            size = path.write_bytes(encode(clip))
            total += size
            print(f"{path.name}  {size:,} bytes", flush=True)
    return total


if __name__ == "__main__":
    print(f'Total  {build(replay.STREET / "demand"):,} bytes')
