"""Subprocess entry point for the dedicated hand-control Python environment.

NEXUS's main process communicates with this process using newline-delimited
JSON on stdout and a single "stop" command on stdin.
"""

from __future__ import annotations

import json
import sys
import threading
import time

from .protocol import snapshot_to_payload
from .worker import HandControlWorker


def _emit(snapshot):
    sys.stdout.write(
        json.dumps(snapshot_to_payload(snapshot), separators=(",", ":")) + "\n"
    )
    sys.stdout.flush()


def _listen_for_stop(worker):
    for line in sys.stdin:
        if line.strip().casefold() == "stop":
            worker.stop(timeout=5.0)
            return


def main():
    worker = HandControlWorker()
    try:
        worker.start()
    except Exception as error:
        sys.stderr.write(f"Could not start hand worker: {error}\n")
        return 1

    listener = threading.Thread(
        target=_listen_for_stop,
        args=(worker,),
        name="NEXUS-HandWorker-IPC",
        daemon=True,
    )
    listener.start()

    try:
        while worker.is_running:
            _emit(worker.snapshot)
            time.sleep(1.0 / 30.0)
        _emit(worker.snapshot)
    except KeyboardInterrupt:
        worker.stop(timeout=5.0)
        _emit(worker.snapshot)
    finally:
        if worker.is_running:
            worker.stop(timeout=5.0)

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
