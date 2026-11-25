"""Bir konteynerin CPU/RAM/ağ değerlerini `docker stats` ile periyodik örnekleyip CSV'ye yazar.

Kullanım:  python scripts/collect_stats.py --container rest-service --out results/x/stats.csv
SIGTERM/SIGINT ile durur.
"""
import argparse
import csv
import json
import re
import signal
import subprocess
import time

UNITS = {
    "b": 1, "kb": 1e3, "mb": 1e6, "gb": 1e9, "tb": 1e12,           # ağ: SI
    "kib": 1024, "mib": 1024**2, "gib": 1024**3, "tib": 1024**4,    # bellek: IEC
}


def to_bytes(text):
    m = re.match(r"\s*([\d.]+)\s*([A-Za-z]+)", text)
    if not m:
        return 0.0
    return float(m.group(1)) * UNITS.get(m.group(2).lower(), 1)


def sample(container):
    out = subprocess.run(
        ["docker", "stats", "--no-stream", "--format", "{{json .}}", container],
        capture_output=True, text=True, timeout=30,
    )
    if out.returncode != 0 or not out.stdout.strip():
        return None
    d = json.loads(out.stdout.strip().splitlines()[0])
    mem_used = to_bytes(d["MemUsage"].split("/")[0])
    net_in, net_out = (to_bytes(x) for x in d["NetIO"].split("/"))
    return {
        "t": round(time.time(), 2),
        "cpu_percent": float(d["CPUPerc"].strip("%")),
        "mem_bytes": int(mem_used),
        "mem_percent": float(d["MemPerc"].strip("%")),
        "net_rx_bytes": int(net_in),
        "net_tx_bytes": int(net_out),
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--container", required=True)
    ap.add_argument("--out", required=True)
    args = ap.parse_args()

    stop = {"flag": False}
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: stop.update(flag=True))

    fields = ["t", "cpu_percent", "mem_bytes", "mem_percent", "net_rx_bytes", "net_tx_bytes"]
    with open(args.out, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        while not stop["flag"]:
            try:
                row = sample(args.container)
            except (subprocess.SubprocessError, ValueError, KeyError):
                row = None
            if row:
                w.writerow(row)
                f.flush()


if __name__ == "__main__":
    main()
