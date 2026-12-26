#!/usr/bin/env python3
"""Install, change or remove the EXPERIMENTAL workload service (fedsbc-inference).

Only for test devices (NODE001, NODE003, VPNNODE002). Never on production devices:
they have their own real workload. It needs the platform already installed
(deploy/install.sh) and does not touch its .env.

    sudo python3 experiments/workload/install.py                    # profile.json of the repo
    sudo python3 experiments/workload/install.py --profile steps    # dose-response test
    sudo python3 experiments/workload/install.py --profile fixed --fixed-pct 40
    sudo python3 experiments/workload/install.py --profile off      # keep it, no load
    sudo python3 experiments/workload/install.py --remove

The values of the experiment live in profile.json (versioned in git). The options
above change only this device; the effective profile is written to
/opt/fedsbc/experiments/workload/profile.json and printed at the end.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import pwd
import shutil
import subprocess
import sys

PREFIX = "/opt/fedsbc"
APP = f"{PREFIX}/experiments/workload"
VAR = f"{PREFIX}/var/workload"
UNIT = "/etc/systemd/system/fedsbc-inference.service"
SVC_USER = "fedsbc"
PYTHON_VERSION = "3.11"          # same as the platform; LiteRT has aarch64 wheels for it
HERE = os.path.dirname(os.path.abspath(__file__))

UNIT_TEXT = """# EXPERIMENTAL workload of a test device (experiments/workload). Not part of the
# platform: installed and removed by experiments/workload/install.py.
# Nice=0: same priority as the federated training, as a real application.
[Unit]
Description=fedsbc - carga experimental (servicio de inferencia)
After=network-online.target
Wants=network-online.target
StartLimitIntervalSec=0

[Service]
Type=simple
User={user}
Group={user}
EnvironmentFile={prefix}/etc/fedsbc.env
Environment=PYTHONUNBUFFERED=1
ExecStart={app}/.venv/bin/python {app}/fedsbc_inference.py {app}/profile.json
Restart=always
RestartSec=10
Nice=0
CPUQuota={cpu_quota}
MemoryMax={memory_max}

[Install]
WantedBy=multi-user.target
"""


def ok(msg: str) -> None:
    print(f"  ✔ {msg}", flush=True)


def fail(msg: str) -> None:
    print(f"  ✘ {msg}", file=sys.stderr, flush=True)
    sys.exit(1)


def run(cmd, **kw) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, check=True, **kw)


def find_uv() -> str:
    for cand in (shutil.which("uv"), f"{PREFIX}/frameworks/flower/uv/uv",
                 os.path.expanduser(f"~{os.getenv('SUDO_USER', '')}/.local/bin/uv")):
        if cand and os.path.isfile(cand) and os.access(cand, os.X_OK):
            return cand
    fail("no se encontró uv: instala primero la plataforma (deploy/install.sh)")


def remove() -> None:
    subprocess.run(["systemctl", "disable", "--now", "fedsbc-inference"],
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    for path in (UNIT,):
        if os.path.exists(path):
            os.remove(path)
    shutil.rmtree(APP, ignore_errors=True)
    shutil.rmtree(VAR, ignore_errors=True)
    run(["systemctl", "daemon-reload"])
    ok("carga experimental retirada (servicio, archivos y estado)")


def main() -> int:
    p = argparse.ArgumentParser(description="Carga experimental de un equipo de prueba")
    p.add_argument("--profile", choices=["cycle", "steps", "fixed", "off"])
    p.add_argument("--fixed-pct", type=float)
    p.add_argument("--config", default=os.path.join(HERE, "profile.json"),
                   help="perfil base (por defecto el del repo)")
    p.add_argument("--remove", action="store_true")
    args = p.parse_args()

    if os.geteuid() != 0:
        fail("ejecutar con sudo")
    if args.remove:
        remove()
        return 0
    if not os.path.isfile(f"{PREFIX}/etc/fedsbc.env"):
        fail("la plataforma no está instalada (falta /opt/fedsbc/etc/fedsbc.env)")
    try:
        svc = pwd.getpwnam(SVC_USER)
    except KeyError:
        fail(f"no existe el usuario {SVC_USER}: instala primero la plataforma")

    # Effective profile: the versioned one plus the options of this device
    with open(args.config) as f:
        cfg = json.load(f)
    if args.profile:
        cfg["profile"] = args.profile
    if args.fixed_pct is not None:
        cfg["fixed_pct"] = args.fixed_pct
    limits = cfg.get("limits", {})

    print("Carga experimental (fedsbc-inference)")
    os.makedirs(f"{APP}/bootstrap", exist_ok=True)
    os.makedirs(VAR, exist_ok=True)
    shutil.copy2(os.path.join(HERE, "fedsbc_inference.py"), APP)
    shutil.copy2(os.path.join(HERE, "bootstrap", "har-mlp-bootstrap.tflite"), f"{APP}/bootstrap/")
    with open(f"{APP}/profile.json", "w") as f:
        json.dump(cfg, f, indent=2)
    ok(f"archivos en {APP}")

    # Python environment (LiteRT + numpy), rebuilt only if requirements.lock changes
    lock = os.path.join(HERE, "requirements.lock")
    lock_sum = hashlib.sha256(open(lock, "rb").read()).hexdigest()
    stamp = f"{APP}/.venv/.fedsbc-lock.sha256"
    if os.path.exists(f"{APP}/.venv/bin/python") and os.path.exists(stamp) \
            and open(stamp).read().strip() == lock_sum:
        ok("entorno al día")
    else:
        uv = find_uv()
        env = dict(os.environ, UV_PYTHON_INSTALL_DIR=f"{PREFIX}/frameworks/python",
                   UV_CACHE_DIR=f"{PREFIX}/frameworks/.uv-cache")
        shutil.rmtree(f"{APP}/.venv", ignore_errors=True)
        run([uv, "venv", "--python", PYTHON_VERSION, f"{APP}/.venv"], env=env, stdout=subprocess.DEVNULL)
        run([uv, "pip", "install", "--python", f"{APP}/.venv/bin/python", "-r", lock], env=env,
            stdout=subprocess.DEVNULL)
        with open(stamp, "w") as f:
            f.write(lock_sum)
        ok(f"entorno creado (Python {PYTHON_VERSION}, LiteRT)")

    # Files readable by the service, state folder writable
    for root, dirs, files in os.walk(APP):
        for name in dirs + files:
            os.chown(os.path.join(root, name), 0, svc.pw_gid)
    os.chown(APP, 0, svc.pw_gid)
    run(["chmod", "-R", "g+rX,o-rwx", APP])
    os.chown(VAR, svc.pw_uid, svc.pw_gid)

    with open(UNIT, "w") as f:
        f.write(UNIT_TEXT.format(user=SVC_USER, prefix=PREFIX, app=APP,
                                 cpu_quota=limits.get("cpu_quota", "360%"),
                                 memory_max=limits.get("memory_max", "300M")))
    run(["systemctl", "daemon-reload"])
    run(["systemctl", "enable", "fedsbc-inference"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    run(["systemctl", "restart", "fedsbc-inference"])
    ok(f"servicio activo | límites CPU {limits.get('cpu_quota', '360%')}, memoria {limits.get('memory_max', '300M')}")

    # Peak times of this device (same in every cycle): to plan the runs
    device = ""
    for line in open(f"{PREFIX}/etc/fedsbc.env"):
        if line.startswith("ID_DEVICE="):
            device = line.split("=", 1)[1].strip().strip('"')
    out = subprocess.run([f"{APP}/.venv/bin/python", f"{APP}/fedsbc_inference.py", f"{APP}/profile.json",
                          "--print-schedule"], env=dict(os.environ, ID_DEVICE=device),
                         capture_output=True, text=True)
    print(out.stdout.rstrip())
    print("  Logs: journalctl -u fedsbc-inference -f | Estado: cat /opt/fedsbc/var/workload/state.json")
    return 0


if __name__ == "__main__":
    sys.exit(main())
