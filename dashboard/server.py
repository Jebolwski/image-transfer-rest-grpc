"""REST (Base64) vs gRPC Canlı Yük Testi ve Metrik Arayüzü (FastAPI).

Çalıştırma:
    python dashboard/server.py
Tarayıcıda:
    http://localhost:8080
"""
import csv
import glob
import json
import os
import shutil
import subprocess
import sys
import threading
import time
import uuid
from typing import List, Optional

import uvicorn
from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
DASH_DIR = os.path.dirname(os.path.abspath(__file__))
STATIC_DIR = os.path.join(DASH_DIR, "static")
RESULTS_DIR = os.path.join(ROOT, "results")
DATA_DIR = os.path.join(ROOT, "data")
TMP_RUNS_DIR = os.path.join(RESULTS_DIR, "_ui_tmp")

app = FastAPI(title="REST vs gRPC Benchmark Dashboard")
app.mount("/data", StaticFiles(directory=DATA_DIR), name="data")

PROTO_LABELS = {
    "rest": "REST (Base64)",
    "grpc_unary": "gRPC Unary",
    "grpc_stream": "gRPC Stream",
}


class RunRequest(BaseModel):
    protos: List[str] = Field(default=["rest", "grpc_unary", "grpc_stream"])
    size_mb: int = Field(default=1)
    vus: int = Field(default=1, ge=1, le=100)
    duration_s: int = Field(default=10, ge=3, le=60)
    warmup_s: int = Field(default=3, ge=0, le=15)
    include_pcap: bool = Field(default=False)


class JobState:
    def __init__(self):
        self.lock = threading.Lock()
        self.running = False
        self.cancel_event = threading.Event()
        self.run_id: Optional[str] = None
        self.phase = "Hazır"
        self.current_proto: Optional[str] = None
        self.progress = 0
        self.logs: List[str] = []
        self.live_stats = {"cpu_percent": None, "mem_mb": None}
        self.latest_result: Optional[dict] = None
        self.history: List[dict] = []
        self.error: Optional[str] = None
        self.active_procs: List[subprocess.Popen] = []

    def log(self, msg: str):
        ts = time.strftime("%H:%M:%S")
        with self.lock:
            self.logs.append(f"[{ts}] {msg}")
            if len(self.logs) > 200:
                self.logs = self.logs[-200:]

    def snapshot(self) -> dict:
        with self.lock:
            return {
                "running": self.running,
                "run_id": self.run_id,
                "phase": self.phase,
                "current_proto": self.current_proto,
                "progress": self.progress,
                "logs": list(self.logs),
                "live_stats": dict(self.live_stats),
                "latest_result": self.latest_result,
                "history_count": len(self.history),
                "error": self.error,
            }


STATE = JobState()


def svc_of(proto: str) -> str:
    return "rest" if proto == "rest" else "grpc"


def container_of(svc: str) -> str:
    return "rest_service" if svc == "rest" else "grpc_service"


def compose_svc(svc: str) -> str:
    return "rest-service" if svc == "rest" else "grpc-service"


def port_of(svc: str) -> int:
    return 8000 if svc == "rest" else 50051


def check_docker() -> dict:
    try:
        r = subprocess.run(
            ["docker", "version", "--format", "{{.Server.Version}}"],
            capture_output=True, text=True, timeout=5, cwd=ROOT,
        )
        if r.returncode == 0 and r.stdout.strip():
            return {"ok": True, "version": r.stdout.strip()}
        return {"ok": False, "error": (r.stderr or r.stdout).strip()[:200]}
    except Exception as e:
        return {"ok": False, "error": str(e)}


def run_cmd(cmd: List[str], **kwargs):
    return subprocess.run(cmd, cwd=ROOT, **kwargs)


def start_service(svc: str) -> bool:
    c = container_of(svc)
    cs = compose_svc(svc)
    STATE.log(f"Docker servisi başlatılıyor: {cs}")
    r = run_cmd(
        ["docker", "compose", "--profile", svc, "up", "-d", "--build", "--force-recreate", cs],
        stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True,
    )
    if r.returncode != 0:
        STATE.log(f"Hata ({cs}): {r.stderr.strip()[:200]}")
        return False
    for _ in range(45):
        if STATE.cancel_event.is_set():
            return False
        if svc == "rest":
            chk = run_cmd(
                ["docker", "exec", c, "python", "-c",
                 "import urllib.request;urllib.request.urlopen('http://localhost:8000/health',timeout=2)"],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
        else:
            chk = run_cmd(
                ["docker", "exec", c, "python", "-c",
                 "import socket;socket.create_connection(('localhost',50051),2)"],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
        if chk.returncode == 0:
            return True
        time.sleep(1)
    return False


def stop_services():
    run_cmd(
        ["docker", "compose", "--profile", "rest", "--profile", "grpc", "down"],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )


def stop_service(svc: str):
    run_cmd(
        ["docker", "compose", "--profile", svc, "stop", compose_svc(svc)],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )


def run_k6(proto: str, size_mb: int, vus: int, duration: str,
           iters: Optional[int] = None, summary_rel: Optional[str] = None) -> int:
    svc = svc_of(proto)
    target = "http://rest-service:8000" if svc == "rest" else "grpc-service:50051"
    cmd = [
        "docker", "compose", "--profile", "k6", "run", "--rm", "-T",
        "-e", f"SIZE={size_mb}",
        "-e", f"VUS={vus}",
        "-e", f"DURATION={duration}",
        "-e", f"TARGET={target}",
    ]
    if iters is not None:
        cmd += ["-e", f"ITERATIONS={iters}"]
    cmd += ["k6", "run"]
    if summary_rel:
        cmd += [f"--summary-export=/results/_ui_tmp/{summary_rel}"]
    cmd += [f"/scripts/{proto}_test.js"]

    proc = subprocess.Popen(cmd, cwd=ROOT, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    with STATE.lock:
        STATE.active_procs.append(proc)
    try:
        while proc.poll() is None:
            if STATE.cancel_event.is_set():
                proc.terminate()
                break
            time.sleep(0.3)
        return proc.wait(timeout=10)
    except subprocess.TimeoutExpired:
        proc.kill()
        return -1
    finally:
        with STATE.lock:
            if proc in STATE.active_procs:
                STATE.active_procs.remove(proc)


def tail_stats_worker(stats_path: str, stop_ev: threading.Event):
    while not stop_ev.is_set():
        if os.path.exists(stats_path):
            try:
                with open(stats_path, "r", encoding="utf-8") as f:
                    rows = list(csv.DictReader(f))
                if rows:
                    last = rows[-1]
                    with STATE.lock:
                        STATE.live_stats = {
                            "cpu_percent": round(float(last["cpu_percent"]), 1),
                            "mem_mb": round(float(last["mem_bytes"]) / 1e6, 1),
                        }
            except Exception:
                pass
        time.sleep(0.6)


def parse_run_metrics(proto: str, size_mb: int, vus: int, k6_path: str,
                      stats_path: str, oom_killed: bool, pcap_info: Optional[dict]) -> dict:
    with open(k6_path, "r", encoding="utf-8") as f:
        m = json.load(f)["metrics"]

    dur = m.get("upload_duration_ms", {})
    it = m.get("iterations", {})
    chk = m.get("checks", {})
    sent = m.get("data_sent", {})

    fails = chk.get("fails", 0)
    passes = chk.get("passes", 0)
    reqs = it.get("count", 0)
    rps = it.get("rate", 0.0)
    sent_mb = sent.get("count", 0) / 1e6

    row = {
        "proto": proto,
        "label": PROTO_LABELS.get(proto, proto),
        "size_mb": size_mb,
        "vus": vus,
        "requests": int(reqs),
        "lat_avg_ms": round(float(dur.get("avg", 0)), 2),
        "lat_p50_ms": round(float(dur.get("med", 0)), 2),
        "lat_p95_ms": round(float(dur.get("p(95)", 0)), 2),
        "lat_p99_ms": round(float(dur.get("p(99)", 0)), 2),
        "throughput_rps": round(float(rps), 2),
        "error_rate_pct": round(100.0 * fails / max(fails + passes, 1), 2),
        "data_sent_mb": round(sent_mb, 2),
        "sent_per_req_mb": round(sent_mb / reqs, 3) if reqs else 0.0,
        "cpu_avg_pct": None,
        "cpu_max_pct": None,
        "cpu_ms_per_req": None,
        "ram_peak_mb": None,
        "oom_killed": oom_killed,
        "pcap_wire_mb": None,
        "pcap_overhead_pct": None,
    }

    if os.path.exists(stats_path):
        with open(stats_path, "r", encoding="utf-8") as f:
            srows = list(csv.DictReader(f))
        if srows:
            cpus = [float(r["cpu_percent"]) for r in srows]
            mems = [float(r["mem_bytes"]) / 1e6 for r in srows]
            cpu_avg = sum(cpus) / len(cpus)
            row["cpu_avg_pct"] = round(cpu_avg, 2)
            row["cpu_max_pct"] = round(max(cpus), 2)
            row["ram_peak_mb"] = round(max(mems), 2)
            if rps > 0:
                row["cpu_ms_per_req"] = round(cpu_avg / 100.0 / rps * 1000.0, 2)

    if pcap_info:
        row["pcap_wire_mb"] = pcap_info.get("wire_mb_per_req")
        row["pcap_overhead_pct"] = pcap_info.get("overhead_vs_raw_pct")

    return row


def run_benchmark_worker(req: RunRequest, run_id: str):
    run_tmp = os.path.join(TMP_RUNS_DIR, run_id)
    os.makedirs(run_tmp, exist_ok=True)
    results_list = []
    t_start = time.time()

    total_steps = len(req.protos) * (2 if req.include_pcap else 1)
    done_steps = 0

    try:
        for proto in req.protos:
            if STATE.cancel_event.is_set():
                break
            svc = svc_of(proto)
            c = container_of(svc)
            port = port_of(svc)
            label = PROTO_LABELS.get(proto, proto)

            with STATE.lock:
                STATE.current_proto = label
                STATE.live_stats = {"cpu_percent": None, "mem_mb": None}

            pcap_info = None
            if req.include_pcap:
                with STATE.lock:
                    STATE.phase = f"{label} — Wireshark (pcap) yakalanıyor..."
                STATE.log(f"[pcap] {label} ({req.size_mb} MB) başlatılıyor")
                if start_service(svc):
                    run_k6(proto, req.size_mb, 1, "3s", iters=2)
                    pcap_dir = os.path.join(run_tmp, f"pcap_{proto}")
                    os.makedirs(pcap_dir, exist_ok=True)
                    pcap_cname = f"pcap-ui-{proto}"
                    run_cmd(
                        ["docker", "run", "-d", "--rm", "--name", pcap_cname,
                         "--net", f"container:{c}", "-v", f"{pcap_dir}:/out",
                         "nicolaka/netshoot", "tcpdump", "-i", "eth0", "-s", "96", "-U",
                         "-w", f"/out/{proto}.pcap", f"tcp port {port}"],
                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                    )
                    time.sleep(2)
                    run_k6(proto, req.size_mb, 1, "", iters=5, summary_rel=f"{run_id}/pcap_{proto}/k6.json")
                    time.sleep(1)
                    run_cmd(["docker", "stop", pcap_cname], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                    pcap_file = os.path.join(pcap_dir, f"{proto}.pcap")
                    pcap_json = os.path.join(pcap_dir, "pcap.json")
                    rp = run_cmd(
                        [sys.executable, "scripts/pcap_bytes.py", pcap_file,
                         "--server-port", str(port), "--json", pcap_json],
                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                    )
                    if rp.returncode == 0 and os.path.exists(pcap_json):
                        with open(pcap_json, "r", encoding="utf-8") as f:
                            pj = json.load(f)
                        raw_bytes = req.size_mb * 1024 * 1024
                        c2s = pj["tcp_payload_c2s"] / 5.0
                        wire = pj["wire_bytes"] / 5.0
                        pcap_info = {
                            "wire_mb_per_req": round(wire / 1e6, 2),
                            "overhead_vs_raw_pct": round((c2s / raw_bytes - 1.0) * 100.0, 2),
                        }
                        STATE.log(f"[pcap] {label}: {pcap_info['wire_mb_per_req']} MB/istek (+%{pcap_info['overhead_vs_raw_pct']})")
                    stop_service(svc)
                done_steps += 1
                with STATE.lock:
                    STATE.progress = int(done_steps / total_steps * 100)

            if STATE.cancel_event.is_set():
                break

            with STATE.lock:
                STATE.phase = f"{label} — Yük testi ({req.size_mb} MB, {req.vus} VU, {req.duration_s}s)..."
            STATE.log(f"[load] {label} | {req.size_mb} MB | {req.vus} VU | {req.duration_s}s")

            if not start_service(svc):
                STATE.log(f"{label} servisi başlatılamadı, atlanıyor.")
                done_steps += 1
                continue

            if req.warmup_s > 0:
                STATE.log(f"Isınma turu ({req.warmup_s}s)...")
                run_k6(proto, req.size_mb, 1, f"{req.warmup_s}s")

            if STATE.cancel_event.is_set():
                stop_service(svc)
                break

            pdir = os.path.join(run_tmp, proto)
            os.makedirs(pdir, exist_ok=True)
            stats_path = os.path.join(pdir, "stats.csv")
            k6_path = os.path.join(pdir, "k6.json")

            stats_proc = subprocess.Popen(
                [sys.executable, "scripts/collect_stats.py", "--container", c, "--out", stats_path],
                cwd=ROOT,
            )
            with STATE.lock:
                STATE.active_procs.append(stats_proc)

            tail_stop = threading.Event()
            tail_thr = threading.Thread(target=tail_stats_worker, args=(stats_path, tail_stop), daemon=True)
            tail_thr.start()

            STATE.log(f"k6 yükü çalışıyor ({req.vus} VU, {req.duration_s}s)...")
            run_k6(proto, req.size_mb, req.vus, f"{req.duration_s}s", summary_rel=f"{run_id}/{proto}/k6.json")

            tail_stop.set()
            stats_proc.terminate()
            try:
                stats_proc.wait(timeout=4)
            except subprocess.TimeoutExpired:
                stats_proc.kill()
            with STATE.lock:
                if stats_proc in STATE.active_procs:
                    STATE.active_procs.remove(stats_proc)

            insp = run_cmd(
                ["docker", "inspect", "-f", "{{.State.OOMKilled}}", c],
                capture_output=True, text=True,
            )
            oom = insp.stdout.strip().lower() == "true"

            if os.path.exists(k6_path):
                metrics = parse_run_metrics(proto, req.size_mb, req.vus, k6_path, stats_path, oom, pcap_info)
                results_list.append(metrics)
                STATE.log(
                    f"Tamamlandı: {label} → p50={metrics['lat_p50_ms']}ms, "
                    f"p95={metrics['lat_p95_ms']}ms, {metrics['throughput_rps']} req/s, "
                    f"CPU={metrics['cpu_avg_pct']}%, RAM={metrics['ram_peak_mb']}MB"
                )
            else:
                STATE.log(f"Uyarı: {label} için k6 çıktısı oluşmadı.")

            stop_service(svc)
            done_steps += 1
            with STATE.lock:
                STATE.progress = int(done_steps / total_steps * 100)

        stop_services()

        if results_list and not STATE.cancel_event.is_set():
            record = {
                "run_id": run_id,
                "timestamp": time.strftime("%H:%M:%S"),
                "elapsed_s": round(time.time() - t_start, 1),
                "config": req.model_dump(),
                "results": results_list,
            }
            with STATE.lock:
                STATE.latest_result = record
                STATE.history.insert(0, record)
                STATE.phase = f"Tamamlandı ({record['elapsed_s']} sn)"
                STATE.progress = 100
        elif STATE.cancel_event.is_set():
            STATE.log("Test kullanıcı tarafından durduruldu.")
            with STATE.lock:
                STATE.phase = "Durduruldu"
        else:
            with STATE.lock:
                STATE.phase = "Sonuç üretilemedi"

    except Exception as e:
        STATE.log(f"Beklenmeyen hata: {e}")
        with STATE.lock:
            STATE.error = str(e)
            STATE.phase = "Hata oluştu"
    finally:
        shutil.rmtree(run_tmp, ignore_errors=True)
        # Eğer _ui_tmp boşsa onu da temizle ki git temiz kalsın
        if os.path.isdir(TMP_RUNS_DIR) and not os.listdir(TMP_RUNS_DIR):
            shutil.rmtree(TMP_RUNS_DIR, ignore_errors=True)
        with STATE.lock:
            STATE.running = False
            STATE.current_proto = None
            STATE.live_stats = {"cpu_percent": None, "mem_mb": None}


@app.get("/")
def index():
    return FileResponse(os.path.join(STATIC_DIR, "index.html"))


@app.get("/api/status")
def api_status():
    snap = STATE.snapshot()
    snap["docker"] = check_docker() if not snap["running"] else {"ok": True, "version": "active"}
    return snap


@app.post("/api/run")
def api_run(req: RunRequest):
    if req.size_mb not in (1, 5, 10):
        raise HTTPException(400, "Boyut 1, 5 veya 10 MB olmalıdır.")
    valid_protos = [p for p in req.protos if p in PROTO_LABELS]
    if not valid_protos:
        raise HTTPException(400, "En az bir protokol seçmelisiniz.")
    req.protos = valid_protos

    dk = check_docker()
    if not dk["ok"]:
        raise HTTPException(503, f"Docker Desktop çalışmıyor: {dk.get('error', '')}")

    with STATE.lock:
        if STATE.running:
            raise HTTPException(409, "Zaten çalışan bir test var.")
        STATE.running = True
        STATE.cancel_event.clear()
        STATE.run_id = uuid.uuid4().hex[:8]
        STATE.phase = "Başlatılıyor..."
        STATE.progress = 2
        STATE.logs = []
        STATE.error = None
        run_id = STATE.run_id

    t = threading.Thread(target=run_benchmark_worker, args=(req, run_id), daemon=True)
    t.start()
    return {"started": True, "run_id": run_id}


@app.post("/api/stop")
def api_stop():
    STATE.cancel_event.set()
    with STATE.lock:
        procs = list(STATE.active_procs)
    for p in procs:
        try:
            p.terminate()
        except Exception:
            pass
    threading.Thread(target=stop_services, daemon=True).start()
    return {"stopping": True}


@app.get("/api/runs")
def api_runs():
    with STATE.lock:
        return {"history": list(STATE.history)}


@app.get("/api/saved-results")
def api_saved_results():
    load_rows = []
    summary_csv = os.path.join(RESULTS_DIR, "summary.csv")
    if os.path.exists(summary_csv):
        with open(summary_csv, "r", encoding="utf-8") as f:
            for r in csv.DictReader(f):
                load_rows.append({
                    "proto": r["proto"],
                    "label": PROTO_LABELS.get(r["proto"], r["proto"]),
                    "size_mb": int(float(r["size_mb"])),
                    "vus": int(float(r["vus"])),
                    "lat_p50_ms": round(float(r["lat_p50_ms_mean"]), 2),
                    "lat_p95_ms": round(float(r["lat_p95_ms_mean"]), 2),
                    "throughput_rps": round(float(r["throughput_rps_mean"]), 2),
                    "requests": round(float(r["requests_mean"]), 1) if r.get("requests_mean") else None,
                    "cpu_avg_pct": round(float(r["cpu_avg_pct_mean"]), 2),
                    "cpu_ms_per_req": round(float(r["cpu_ms_per_req_mean"]), 2) if r.get("cpu_ms_per_req_mean") else None,
                    "ram_peak_mb": round(float(r["ram_peak_mb_mean"]), 2),
                    "error_rate_pct": round(float(r["error_rate_mean"]) * 100.0, 2),
                    "runs": int(float(r["runs"])),
                })

    pcap_rows = []
    for pj in sorted(glob.glob(os.path.join(RESULTS_DIR, "pcap_*", "pcap.json"))):
        base = os.path.basename(os.path.dirname(pj))[len("pcap_"):]
        proto, sz = base.rsplit("_", 1)
        size_mb = int(sz.replace("mb", ""))
        it_path = os.path.join(os.path.dirname(pj), "iterations.txt")
        iters = int(open(it_path).read().strip()) if os.path.exists(it_path) else 5
        with open(pj, "r", encoding="utf-8") as f:
            d = json.load(f)
        raw_b = size_mb * 1024 * 1024
        c2s = d["tcp_payload_c2s"] / iters
        wire = d["wire_bytes"] / iters
        pcap_rows.append({
            "proto": proto,
            "label": PROTO_LABELS.get(proto, proto),
            "size_mb": size_mb,
            "c2s_mb": round(c2s / 1e6, 2),
            "wire_mb": round(wire / 1e6, 2),
            "overhead_pct": round((c2s / raw_b - 1.0) * 100.0, 2),
        })

    py_rows = []
    py_csv = os.path.join(RESULTS_DIR, "latency_python.csv")
    if os.path.exists(py_csv):
        with open(py_csv, "r", encoding="utf-8") as f:
            for r in csv.DictReader(f):
                py_rows.append({
                    "yol": r["yol"],
                    "size_mb": int(float(r["size_mb"])),
                    "conc": int(float(r["conc"])),
                    "p50_ms": float(r["p50_ms"]),
                    "p95_ms": float(r["p95_ms"]),
                    "rps": float(r["rps"]),
                })

    return {"load": load_rows, "pcap": pcap_rows, "python_latency": py_rows}


if __name__ == "__main__":
    print("Dashboard başlatılıyor: http://localhost:8080")
    uvicorn.run(app, host="127.0.0.1", port=8080, log_level="warning")
