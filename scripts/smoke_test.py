"""Docker/k6 olmadan hızlı doğrulama ve pilot ölçüm.

Her iki servisi yerel süreç olarak başlatır, üç aktarım yolunu (REST Base64, gRPC unary,
gRPC stream) 1/5/10 MB görsellerle dener; doğruluğu (boyut + SHA-256) denetler ve
gecikme, sunucu CPU süresi, tepe RAM (RSS) ve uygulama katmanı bayt sayısını yazdırır.

NOT: Bu bir ön doğrulamadır. Asıl ölçümler Docker + k6 + pcap ile (scripts/run_benchmark.sh) alınır.

Kullanım (repo kökünden):
  pip install -r rest-service/requirements.txt -r grpc-service/requirements.txt httpx psutil
  python scripts/smoke_test.py [--sizes 1 5 10] [--requests 6] [--concurrency 1 4]
"""
import argparse
import base64
import concurrent.futures as cf
import hashlib
import json
import os
import statistics
import subprocess
import sys
import threading
import time

import grpc
import httpx
import psutil

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
GRPC_DIR = os.path.join(ROOT, "grpc-service")
REST_PORT, GRPC_PORT = 18000, 15051
CHUNK = 65535  # 3'ün katı


def ensure_stubs():
    if not os.path.exists(os.path.join(GRPC_DIR, "image_pb2.py")):
        subprocess.check_call(
            [sys.executable, "-m", "grpc_tools.protoc", "-I.", "--python_out=.", "--grpc_python_out=.", "image.proto"],
            cwd=GRPC_DIR,
        )
    sys.path.insert(0, GRPC_DIR)


def start_server(kind):
    env = dict(os.environ, GRPC_PORT=str(GRPC_PORT))
    if kind == "rest":
        cmd = [sys.executable, "-m", "uvicorn", "app:app", "--port", str(REST_PORT), "--workers", "1", "--no-access-log"]
        cwd = os.path.join(ROOT, "rest-service")
    else:
        cmd = [sys.executable, "server.py"]
        cwd = GRPC_DIR
    p = subprocess.Popen(cmd, cwd=cwd, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    for _ in range(100):
        try:
            if kind == "rest":
                httpx.get(f"http://127.0.0.1:{REST_PORT}/health", timeout=1)
            else:
                grpc.channel_ready_future(grpc.insecure_channel(f"127.0.0.1:{GRPC_PORT}")).result(timeout=1)
            return p
        except Exception:
            time.sleep(0.2)
    p.kill()
    raise RuntimeError(f"{kind} sunucusu başlamadı")


class RssPeak(threading.Thread):
    def __init__(self, pid):
        super().__init__(daemon=True)
        self.proc, self.peak, self.stop = psutil.Process(pid), 0, False

    def run(self):
        while not self.stop:
            try:
                self.peak = max(self.peak, self.proc.memory_info().rss)
            except psutil.Error:
                return
            time.sleep(0.02)


def pct(values, q):
    s = sorted(values)
    return s[min(len(s) - 1, int(round(q * (len(s) - 1))))]


def bench(kind, mode, size_mb, requests, conc, data, expected_sha):
    import image_pb2, image_pb2_grpc

    proc = start_server(kind)
    ps = psutil.Process(proc.pid)
    try:
        # Yük altında olmayan tek isteklik ısınma
        if kind == "rest":
            body = json.dumps({"filename": "t.jpg", "image_base64": base64.b64encode(data).decode()}).encode()
            client = httpx.Client(timeout=120)
            url = f"http://127.0.0.1:{REST_PORT}/upload"
            hdr = {"Content-Type": "application/json"}

            def one():
                r = client.post(url, content=body, headers=hdr)
                j = r.json()
                return r.status_code == 200 and j["size_bytes"] == len(data) and j["sha256"] == expected_sha

            wire = len(body)
        else:
            opts = [("grpc.max_send_message_length", 16 << 20), ("grpc.max_receive_message_length", 16 << 20)]
            ch = grpc.insecure_channel(f"127.0.0.1:{GRPC_PORT}", options=opts)
            stub = image_pb2_grpc.ImageServiceStub(ch)
            if mode == "unary":
                req = image_pb2.ImageRequest(filename="t.jpg", data=data)
                wire = req.ByteSize() + 5

                def one():
                    r = stub.UploadUnary(req)
                    return r.size_bytes == len(data) and r.sha256 == expected_sha
            else:
                chunks = [image_pb2.ImageChunk(filename="t.jpg" if i == 0 else "", data=data[i:i + CHUNK])
                          for i in range(0, len(data), CHUNK)]
                wire = sum(c.ByteSize() + 5 for c in chunks)

                def one():
                    r = stub.UploadStream(iter(chunks))
                    return r.size_bytes == len(data) and r.sha256 == expected_sha

        assert one(), "ısınma isteği başarısız / içerik uyuşmuyor"

        mon = RssPeak(proc.pid)
        mon.start()
        cpu0 = sum(ps.cpu_times()[:2])
        lat, ok = [], 0

        def timed():
            t = time.perf_counter()
            good = one()
            return (time.perf_counter() - t) * 1000, good

        t0 = time.perf_counter()
        with cf.ThreadPoolExecutor(conc) as ex:
            for ms, good in ex.map(lambda _: timed(), range(requests)):
                lat.append(ms)
                ok += good
        wall = time.perf_counter() - t0
        mon.stop = True
        cpu = sum(ps.cpu_times()[:2]) - cpu0
        return {
            "ok": f"{ok}/{requests}",
            "p50_ms": round(statistics.median(lat)),
            "p95_ms": round(pct(lat, 0.95)),
            "rps": round(requests / wall, 2),
            "srv_cpu_s_per_req": round(cpu / requests, 3),
            "srv_peak_rss_mb": round(mon.peak / 1e6),
            "app_bytes_per_req": wire,
        }
    finally:
        proc.terminate()
        proc.wait(10)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--sizes", nargs="+", type=int, default=[1, 5, 10])
    ap.add_argument("--requests", type=int, default=6)
    ap.add_argument("--concurrency", nargs="+", type=int, default=[1, 4])
    a = ap.parse_args()
    ensure_stubs()

    header = ["yol", "MB", "conc", "ok", "p50_ms", "p95_ms", "rps", "srv_cpu_s/req", "srv_peak_RSS_MB", "app_bytes/req", "vs_raw"]
    print(" | ".join(header))
    for size in a.sizes:
        data = open(os.path.join(ROOT, "data", f"image_{size}mb.jpg"), "rb").read()
        sha = hashlib.sha256(data).hexdigest()
        for conc in a.concurrency:
            for label, kind, mode in [("REST-base64", "rest", None), ("gRPC-unary", "grpc", "unary"), ("gRPC-stream", "grpc", "stream")]:
                r = bench(kind, mode, size, a.requests, conc, data, sha)
                print(" | ".join(str(x) for x in [
                    label, size, conc, r["ok"], r["p50_ms"], r["p95_ms"], r["rps"], r["srv_cpu_s_per_req"],
                    r["srv_peak_rss_mb"], r["app_bytes_per_req"], f"{r['app_bytes_per_req'] / len(data):.3f}x"]), flush=True)


if __name__ == "__main__":
    main()
