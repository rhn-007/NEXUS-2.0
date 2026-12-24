"""Subprocess entry point for the dedicated hand-control Python environment."""

from __future__ import annotations

import json
import sys
import threading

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
            break
    # "stop", or end of input because the parent process went away.
    worker.stop(timeout=5.0)


def main():
    preview = "--preview" in sys.argv[1:]
    worker = HandControlWorker(debug_preview=preview)
    try:
        worker.start()
    except Exception as error:
        sys.stderr.write(f"Could not start hand worker: {error}\n")
        return 1

    listener = threading.Thread(
        target=_listen_for_stop, args=(worker,),
        name="NEXUS-HandWorker-IPC", daemon=True,
    )
    listener.start()
    try:
        while True:
            running = worker.is_running
            snapshot = worker.next_snapshot(timeout=0.1)
            if snapshot is not None:
                _emit(snapshot)
            elif not running:
                break
    except KeyboardInterrupt:
        worker.stop(timeout=5.0)
        _emit(worker.snapshot)
    except OSError:
        pass  # the parent closed the pipe; shut down below
    finally:
        if worker.is_running:
            worker.stop(timeout=5.0)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
