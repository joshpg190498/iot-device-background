#!/usr/bin/env python3
"""fedsbc-inference: EXPERIMENTAL main workload of a test device (the model serving
predictions). It is part of the experiments, not of the platform: production devices
have their own real workload and never run it. Installed by install.py.

In the edge the federated training is NOT the main job of a device: it runs in the
background while the device serves its application. This service is that
application: it runs the HAR model (TFLite, LiteRT runtime) on windows of sensor
data, with a demand that changes over time like a real service:

  base   a moderate demand all the time (the "normal state" of the device)
  peaks  short periods of high demand (what the health indicator should notice)

The demand is given as a target share of the WHOLE device CPU (0-100 %). A small
controller measures the CPU really used by this process and adjusts the busy time,
so "80 %" means 80 % of all cores on any Pi model.

Configuration: profile.json (versioned with the code; the installer copies the
effective one next to the service). "profile":
  cycle  base + peaks that repeat every cycle_min minutes, aligned to the clock
         (UTC). The peak times come from seed and the device id, so they are the
         same in every cycle and different on each device. A campaign run that starts
         at a cycle boundary always meets the same peaks.
  steps  fixed levels "steps" (e.g. 0,40,80,100), each step_min minutes from the
         cycle start (dose-response test), then 0.
  fixed  always fixed_pct.
  off    no inference (the service stays up and reports 0).

Ground truth: every second it writes its state (phase, target and measured CPU,
inferences per second, p95 latency, memory) to STATE_FILE. The agent publishes it
as the "workload" metric. It is NEVER an input of the health formula: it is the
label used to check what the telemetry detects.

Model (first found): "model_path" of the profile, the model deployed by the
model-manager ($MODELS_DIR/*/current/model.tflite), or the bootstrap model shipped
with the code (same architecture, so the same cost).

Only standard library + numpy + ai-edge-litert. From fedsbc.env it reads only the
device identity (ID_DEVICE) and MODELS_DIR.

Usage: fedsbc_inference.py [profile.json] [--print-schedule]
"""

from __future__ import annotations

import glob
import hashlib
import json
import os
import random
import signal
import sys
import time
from dataclasses import dataclass, field
from typing import List, Optional, Tuple

HERE = os.path.dirname(os.path.abspath(__file__))
STATE_FILE = "/opt/fedsbc/var/workload/state.json"   # read by the agent (workload.go)
DATA_CACHE = "/opt/fedsbc/var/datasets"              # partitions downloaded for training


def env(key: str, default: str) -> str:
    v = os.getenv(key, "")
    return v if v.strip() else default


def log(msg: str) -> None:
    print(f"[inference] {msg}", flush=True)


# --------------------------------------------------------------------- schedule

@dataclass
class Schedule:
    profile: str = "cycle"
    cycle_s: float = 3600.0
    base_pct: float = 25.0
    peak_pct: float = 80.0
    peaks: List[Tuple[float, float]] = field(default_factory=list)  # (start_s, end_s) in cycle
    steps: List[float] = field(default_factory=list)
    step_s: float = 480.0
    fixed_pct: float = 0.0

    def at(self, unix: float) -> Tuple[str, float]:
        """(phase, target % of the whole device CPU) at a given time."""
        pos = unix % self.cycle_s
        if self.profile == "off":
            return "off", 0.0
        if self.profile == "fixed":
            return "fixed", self.fixed_pct
        if self.profile == "steps":
            i = int(pos // self.step_s)
            return ("step", self.steps[i]) if i < len(self.steps) else ("idle", 0.0)
        for start, end in self.peaks:
            if start <= pos < end:
                return "peak", self.peak_pct
        return "base", self.base_pct


def make_peaks(seed: str, device: str, cycle_s: float, first_s: float,
               every: Tuple[float, float], length: Tuple[float, float]) -> List[Tuple[float, float]]:
    """Peak windows inside one cycle. Deterministic for (seed, device)."""
    rng = random.Random(int(hashlib.sha256(f"{seed}:{device}".encode()).hexdigest()[:16], 16))
    # The first peak also moves (0-5 min after first_s): devices do not peak together
    peaks, start = [], first_s + rng.uniform(0, 300)
    while True:
        dur = rng.uniform(*length)
        if start + dur > cycle_s:
            break
        peaks.append((round(start, 1), round(start + dur, 1)))
        start += rng.uniform(*every)
    return peaks


def load_profile(path: str) -> dict:
    with open(path) as f:
        return json.load(f)


def schedule_from_profile(cfg: dict, device: str) -> Schedule:
    m = 60.0
    s = Schedule(
        profile=str(cfg.get("profile", "cycle")).lower(),
        cycle_s=float(cfg.get("cycle_min", 60)) * m,
        base_pct=float(cfg.get("base_pct", 25)),
        peak_pct=float(cfg.get("peak_pct", 80)),
        steps=[float(x) for x in cfg.get("steps", [0, 40, 80, 100])],
        step_s=float(cfg.get("step_min", 8)) * m,
        fixed_pct=float(cfg.get("fixed_pct", 25)),
    )
    every = cfg.get("peak_every_min", [15, 20])
    length = cfg.get("peak_len_min", [2, 5])
    s.peaks = make_peaks(str(cfg.get("seed", 2026)), device, s.cycle_s,
                         first_s=float(cfg.get("first_peak_min", 8)) * m,
                         every=(float(every[0]) * m, float(every[1]) * m),
                         length=(float(length[0]) * m, float(length[1]) * m))
    return s


# ------------------------------------------------------------------------ model

def find_model(explicit: str = "") -> str:
    if explicit:
        return explicit
    models_dir = env("MODELS_DIR", "/opt/fedsbc/models")
    pattern = os.path.join(models_dir, "*", "current", "model.tflite")
    deployed = sorted(glob.glob(pattern), key=os.path.getmtime, reverse=True)
    if deployed:
        return deployed[0]
    return os.path.join(HERE, "bootstrap", "har-mlp-bootstrap.tflite")


class Model:
    """LiteRT interpreter with a resizable batch."""

    def __init__(self, path: str, threads: int):
        from ai_edge_litert.interpreter import Interpreter

        self.path = path
        self.mtime = os.path.getmtime(path)
        self.it = Interpreter(model_path=path, num_threads=threads)
        self.inp = self.it.get_input_details()[0]
        self.features = int(self.inp["shape"][-1])
        self.batch = 0

    def set_batch(self, batch: int) -> None:
        if batch != self.batch:
            self.it.resize_tensor_input(self.inp["index"], [batch, self.features])
            self.it.allocate_tensors()
            self.batch = batch

    def run(self, x) -> None:
        self.it.set_tensor(self.inp["index"], x)
        self.it.invoke()


def sensor_windows(features: int, n: int = 4096):
    """Input windows: the local data of the device if it has any (HAR partition
    downloaded for training), otherwise synthetic windows. The cost of an inference
    does not depend on the values."""
    import numpy as np

    for path in sorted(glob.glob(os.path.join(DATA_CACHE, "*.npz")), key=os.path.getmtime, reverse=True):
        try:
            with np.load(path) as d:
                x = d["x"].astype("float32")
            if x.ndim == 2 and x.shape[1] == features and len(x) > 0:
                return x[:n], os.path.basename(path)
        except Exception:  # noqa: BLE001
            continue
    return np.random.default_rng(0).normal(size=(n, features)).astype("float32"), "synthetic"


# ------------------------------------------------------------------- the service

class Service:
    def __init__(self, cfg: dict, state_file: str = STATE_FILE):
        self.device = env("ID_DEVICE", "unknown")
        self.ncpu = os.cpu_count() or 1
        self.cfg = cfg
        self.schedule = schedule_from_profile(cfg, self.device)
        self.state_file = state_file
        self.peak_mem_mb = int(cfg.get("peak_mem_mb", 64))
        self.model_path = str(cfg.get("model_path", "") or "")
        self.slot = 0.2              # control slot (s): busy part, then sleep
        self.duty = 0.3              # busy share of each slot, adjusted by the controller
        self.model: Optional[Model] = None
        self.x = None
        self.data_source = ""
        self.model_label = ""
        self.queue_buf = None        # extra memory held during peaks (request backlog)
        self.stop = False

    def load_model(self) -> None:
        path = find_model(self.model_path)
        self.model = Model(path, threads=self.ncpu)
        self.x, self.data_source = sensor_windows(self.model.features)
        self.model.set_batch(64)
        # "bootstrap" or "<id_model>/v<version>" of the model deployed by the model-manager
        real = os.path.realpath(path)
        self.model_label = ("bootstrap" if os.path.dirname(real) == os.path.join(HERE, "bootstrap")
                            else f"{real.split(os.sep)[-3]}/v{os.path.basename(os.path.dirname(real))}"
                            if "versions" in real else os.path.basename(real))
        log(f"modelo {path} | datos {self.data_source} | {self.ncpu} núcleos")

    def maybe_reload(self) -> None:
        path = find_model(self.model_path)
        if self.model is None or path != self.model.path or os.path.getmtime(path) != self.model.mtime:
            self.load_model()

    def hold_memory(self, phase: str) -> None:
        want = self.peak_mem_mb if phase == "peak" else 0
        have = 0 if self.queue_buf is None else len(self.queue_buf) // (1 << 20)
        if want == have:
            return
        if want:
            self.queue_buf = bytearray(want << 20)
            for i in range(0, len(self.queue_buf), 4096):   # touch pages: really resident
                self.queue_buf[i] = 1
        else:
            self.queue_buf = None

    def write_state(self, state: dict) -> None:
        os.makedirs(os.path.dirname(self.state_file), exist_ok=True)
        tmp = self.state_file + ".tmp"
        with open(tmp, "w") as f:
            json.dump(state, f)
        os.replace(tmp, self.state_file)

    def run(self) -> None:
        self.load_model()
        s = self.schedule
        if s.profile == "cycle":
            log(f"perfil cycle: base {s.base_pct:.0f} %, picos {s.peak_pct:.0f} % en "
                f"{[(round(a / 60, 1), round(b / 60, 1)) for a, b in s.peaks]} min de cada ciclo "
                f"de {s.cycle_s / 60:.0f} min (UTC)")
        else:
            log(f"perfil {s.profile}")

        idx = 0
        n_x = len(self.x)
        win_t0, win_cpu0 = time.monotonic(), time.process_time()
        win_samples, lat = 0, []
        last_phase, last_report, last_reload = None, 0.0, time.monotonic()
        measured = 0.0

        while not self.stop:
            phase, target = s.at(time.time())
            if phase != last_phase:
                log(f"fase {phase} (objetivo {target:.0f} % de CPU)")
                self.hold_memory(phase)
                last_phase = phase

            slot_t0 = time.monotonic()
            busy_until = slot_t0 + self.slot * self.duty if target > 0 else slot_t0
            while time.monotonic() < busy_until:
                b = self.model.batch
                if idx + b > n_x:
                    idx = 0
                t = time.perf_counter()
                self.model.run(self.x[idx:idx + b] if b <= n_x else self.x[:b])
                lat.append((time.perf_counter() - t) * 1000)
                idx += b
                win_samples += b
            rest = self.slot - (time.monotonic() - slot_t0)
            if rest > 0:
                time.sleep(rest)

            now = time.monotonic()
            if now - win_t0 >= 1.0:
                wall = now - win_t0
                measured = 100.0 * (time.process_time() - win_cpu0) / (wall * self.ncpu)
                # Proportional controller towards the target share of the device CPU
                if target > 0:
                    self.duty = min(1.0, max(0.02, self.duty + 0.5 * (target - measured) / 100.0))
                    if self.duty >= 1.0 and measured < target - 5 and self.model.batch < 1024:
                        self.model.set_batch(self.model.batch * 2)   # more work per call
                lat.sort()
                p95 = lat[int(0.95 * (len(lat) - 1))] if lat else None
                self.write_state({
                    "ts": time.time(), "device": self.device, "profile": s.profile,
                    "phase": phase, "targetPct": round(target, 1), "cpuPct": round(measured, 1),
                    "ips": round(win_samples / wall, 1),
                    "latencyP95Ms": round(p95, 3) if p95 is not None else None,
                    "batch": self.model.batch,
                    "memMB": round(_rss_mb(), 1), "model": self.model_label,
                    "data": self.data_source,
                })
                if now - last_report >= 60:
                    log(f"{phase}: objetivo {target:.0f} % | medido {measured:.0f} % | "
                        f"{win_samples / wall:.0f} inferencias/s | p95 {p95 or 0:.2f} ms/lote "
                        f"({self.model.batch})")
                    last_report = now
                win_t0, win_cpu0, win_samples, lat = now, time.process_time(), 0, []
            if now - last_reload >= 60:   # new model deployed by the model-manager?
                self.maybe_reload()
                last_reload = now


def _rss_mb() -> float:
    try:
        with open("/proc/self/statm") as f:
            return int(f.read().split()[1]) * os.sysconf("SC_PAGE_SIZE") / (1 << 20)
    except (OSError, ValueError, AttributeError):
        return 0.0


def main() -> int:
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    cfg = load_profile(args[0] if args else os.path.join(HERE, "profile.json"))
    # Tests and local trials can write the state somewhere else
    svc = Service(cfg, state_file=os.getenv("WORKLOAD_STATE_FILE", STATE_FILE))

    def on_signal(*_):
        svc.stop = True

    signal.signal(signal.SIGTERM, on_signal)
    signal.signal(signal.SIGINT, on_signal)
    if "--print-schedule" in sys.argv:
        s = svc.schedule
        print(json.dumps({"device": svc.device, "profile": s.profile, "cycle_min": s.cycle_s / 60,
                          "base_pct": s.base_pct, "peak_pct": s.peak_pct,
                          "peaks_min": [(round(a / 60, 2), round(b / 60, 2)) for a, b in s.peaks]},
                         indent=2))
        return 0
    svc.run()
    log("detenido")
    return 0


if __name__ == "__main__":
    sys.exit(main())
