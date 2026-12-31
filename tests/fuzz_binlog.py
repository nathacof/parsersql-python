"""Damage real binary logs, and check that the reader stops with SourceError and nothing else.

The checksums are written again after the damage, so that it gets past them.
Usage: python tests/fuzz_binlog.py <seconds> <seed>
"""

import io
import random
import sys
import time
import zlib
from pathlib import Path

from parsersql.sources import RowChange, SourceError, Statement, binlog, binlog_events

LOGS = [path.read_bytes() for path in sorted((Path(__file__).parent / "data").glob("*/*log.0*"))]


def events(log: bytes) -> list[bytes]:
    found, at = [], 4
    while at < len(log):
        size = int.from_bytes(log[at + 9 : at + 13], "little")
        found.append(log[at : at + size])
        at += size
    return found


def damage(rng: random.Random, event: bytes, has_checksum: bool) -> bytes:
    data = bytearray(event[:-4] if has_checksum else event)
    for _ in range(rng.randint(1, 3)):
        at = rng.randrange(19, len(data) + 1)
        kind = rng.randrange(4)
        if kind == 0:
            del data[at : at + rng.randint(1, 9)]
        elif kind == 1:
            data[at:at] = rng.randbytes(rng.randint(1, 9))
        elif at < len(data):
            data[at] = rng.choice([0, 1, 127, 128, 251, 252, 253, 254, 255, rng.randrange(256)])
    if rng.random() < 0.1:
        data[4] = rng.randrange(256)
    data[9:13] = (len(data) + 4 * has_checksum).to_bytes(4, "little")
    return bytes(data) + (zlib.crc32(data).to_bytes(4, "little") if has_checksum else b"")


def main(seconds: float, seed: int) -> None:
    rng = random.Random(seed)
    parts = [events(log) for log in LOGS]
    checksums = [log_events[0][-5] == 1 for log_events in parts]
    count = stopped = 0
    slowest = 0.0
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        which = rng.randrange(len(parts))
        log_events = list(parts[which])
        at = rng.randrange(1 if rng.random() < 0.95 else 0, len(log_events))
        log_events[at] = damage(rng, log_events[at], checksums[which] or at == 0)
        # The events before the damage are read by other rounds. A table map belongs to what follows it.
        log = b"\xfebin" + log_events[0] + b"".join(log_events[max(1, at - 3) : at + 4])
        start = time.monotonic()
        try:
            seen, records = [], []
            try:
                for e in binlog_events(io.BytesIO(log)):
                    repr(e)
                    seen.append(e)
            finally:
                # What binlog() gives, up to where it stops, has to be the same.
                try:
                    records.extend(binlog(io.BytesIO(log)))
                except SourceError:
                    pass
                kept = [e.record for e in seen if isinstance(e.record, (Statement, RowChange))]
                assert repr(kept[: len(records)]) == repr(records)
                for e in seen[-3:]:
                    try:
                        next(binlog_events(io.BytesIO(log), start=e.position), None)
                    except SourceError:
                        pass
        except SourceError:
            stopped += 1
        except BaseException:
            Path("failure.binlog").write_bytes(log)
            print(f"seed {seed}, round {count}: see failure.binlog", file=sys.stderr)
            raise
        slowest = max(slowest, time.monotonic() - start)
        count += 1
    print(f"seed {seed}: {count} logs, {stopped} stopped with an error, slowest {slowest * 1000:.0f} ms")


if __name__ == "__main__":
    main(float(sys.argv[1]), int(sys.argv[2]))
