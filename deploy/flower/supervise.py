#!/usr/bin/env python3
"""Supervisor of the Flower SuperNode (fedsbc-supernode service).

Why: Flower retries forever while the SuperLink is down ("Connection attempt
failed, retrying..."), but when the server restarts in some ways the gRPC stream
ends with StatusCode.CANCELLED, Flower logs one ERROR and never tries again: the
process stays alive and the node is lost until somebody restarts it (seen on
VPNNODE001, 16/12/2026).

What it does:
  - starts flower-supernode as a child and copies its output to the journal;
  - remembers when the last gRPC connection ERROR happened; any later INFO or
    WARNING line (a reconnect attempt, a training message) clears it;
  - every FL_WATCH_INTERVAL_S checks: if the node is still stuck after
    FL_STUCK_GRACE_S AND the SuperLink port answers again, it stops the child and
    exits with code 1, so systemd (Restart=always) starts a fresh SuperNode;
  - while the server is down it does nothing: Flower keeps its own retries;
  - if the child ends for any reason, it ends with the same code (systemd restarts).

Fixed values (platform constants, not deployment settings):
  STUCK_GRACE_S = 60   seconds stuck before restarting (longer than a normal reconnect)
  WATCH_INTERVAL_S = 10
Standard library only.

Usage: supervise.py <superlink host:port> -- <command> [args...]
"""

from __future__ import annotations

import os
import signal
import socket
import subprocess
import sys
import threading
import time

STUCK_MARKERS = ("_InactiveRpcError", "StatusCode.")
STUCK_GRACE_S = 60.0
WATCH_INTERVAL_S = 10.0


def log(msg: str) -> None:
    print(f"[supervisor] {msg}", flush=True)


def reachable(address: str, timeout: float = 5.0) -> bool:
    """True if a TCP connection to host:port opens."""
    host, _, port = address.rpartition(":")
    try:
        with socket.create_connection((host.strip("[]"), int(port)), timeout=timeout):
            return True
    except (OSError, ValueError):
        return False


class Watch:
    """Connection state read from the SuperNode output."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.stuck_since: float | None = None

    def feed(self, line: str) -> None:
        with self.lock:
            if "ERROR" in line and any(m in line for m in STUCK_MARKERS):
                if self.stuck_since is None:
                    self.stuck_since = time.monotonic()
            elif self.stuck_since is not None and ("INFO" in line or "WARNING" in line):
                # Flower is working again (reconnect attempt, message received...)
                self.stuck_since = None

    def stuck_for(self) -> float:
        with self.lock:
            return 0.0 if self.stuck_since is None else time.monotonic() - self.stuck_since


def main(argv: list[str]) -> int:
    if len(argv) < 3 or "--" not in argv:
        print(__doc__)
        return 2
    superlink = argv[0]
    cmd = argv[argv.index("--") + 1:]
    grace = float(os.getenv("FL_STUCK_GRACE_S", STUCK_GRACE_S))      # env only for tests
    interval = float(os.getenv("FL_WATCH_INTERVAL_S", WATCH_INTERVAL_S))

    child = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                             text=True, bufsize=1)
    log(f"SuperNode iniciado (pid {child.pid}); reinicio si queda colgado más de {grace:.0f} s")

    def stop_child(*_):
        if child.poll() is None:
            child.terminate()
            try:
                child.wait(timeout=15)
            except subprocess.TimeoutExpired:
                child.kill()

    def on_signal(signum, _frame):  # systemctl stop / restart
        stop_child()
        sys.exit(128 + signum)

    signal.signal(signal.SIGTERM, on_signal)
    signal.signal(signal.SIGINT, on_signal)

    watch = Watch()
    restart = threading.Event()

    def watchdog():
        while child.poll() is None:
            time.sleep(interval)
            stuck = watch.stuck_for()
            if stuck < grace:
                continue
            if reachable(superlink):
                log(f"sin conexión desde hace {stuck:.0f} s tras un error gRPC y el servidor "
                    f"{superlink} ya responde: se reinicia el SuperNode")
                restart.set()
                stop_child()
                return
            # Server still down: nothing to do yet, Flower cannot connect either

    threading.Thread(target=watchdog, daemon=True).start()

    assert child.stdout is not None
    for line in child.stdout:
        sys.stdout.write(line)
        sys.stdout.flush()
        watch.feed(line)
    code = child.wait()
    if restart.is_set():
        return 1
    log(f"SuperNode terminó con código {code}")
    return code if code != 0 else 1   # always let systemd start it again


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
