"""One fixed read workload for all three local paths. Standard library only."""
import hashlib
import json
import signal
import sys
import time


def measure(path, length, block):
    h = hashlib.sha256()
    remaining = length
    seconds = 0.0
    with open(path, "rb", buffering=0) as source:
        while remaining:
            start = time.perf_counter()
            data = source.read(min(block, remaining))
            seconds += time.perf_counter() - start
            if not data:
                raise EOFError
            h.update(data)
            remaining -= len(data)
    return [h.hexdigest(), seconds]


if __name__ == "__main__":
    # A WSL process can outlive its Windows launcher. Bound it independently.
    if hasattr(signal, "alarm"):
        signal.alarm(int(sys.argv[1]))
    length = int(sys.argv[2])
    print(json.dumps([[measure(path, length, size) for size in (16384, 1048576, 1048576, 16384)]
                      for path in sys.argv[3:]]))
