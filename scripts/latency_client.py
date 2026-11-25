"""Python istemcisiyle adil gecikme ölçümü (k6'nın gRPC bytes<->Base64 dönüşüm yanlılığı olmadan).

Çalışan servislere (localhost:8000 REST, localhost:50051 gRPC) istek atar. REST süresi
istemcideki Base64 kodlamayı da içerir (gerçek hayatta REST'in ödediği maliyet); gRPC ham bayt yollar.
Servisleri önce başlatın:  docker compose --profile rest up -d --build   (ve ayrı ayrı grpc)
Kullanım: python3 scripts/latency_client.py --target rest|grpc [--sizes 1 5 10] [--conc 1 10] [--requests 20]
Çıktı: results/latency_python.csv (satır eklenir)
"""
import argparse, base64, concurrent.futures as cf, csv, hashlib, os, statistics, subprocess, sys, tempfile, threading, time

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
CHUNK = 65535
OUT = os.path.join(ROOT, "results", "latency_python.csv")


def load_stubs():
    d = tempfile.mkdtemp()
    subprocess.check_call([sys.executable, "-m", "grpc_tools.protoc", f"-I{ROOT}/grpc-service",
                           f"--python_out={d}", f"--grpc_python_out={d}", f"{ROOT}/grpc-service/image.proto"])
    sys.path.insert(0, d)
    import image_pb2, image_pb2_grpc
    return image_pb2, image_pb2_grpc


def pct(v, q):
    s = sorted(v)
    return s[min(len(s) - 1, round(q * (len(s) - 1)))]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--target", choices=["rest", "grpc"], required=True)
    ap.add_argument("--sizes", nargs="+", type=int, default=[1, 5, 10])
    ap.add_argument("--conc", nargs="+", type=int, default=[1, 10])
    ap.add_argument("--requests", type=int, default=20, help="her (boyut, eşzamanlılık) için toplam istek")
    a = ap.parse_args()

    calls = {}
    if a.target == "rest":
        import requests
        tl = threading.local()

        def rest(data, want):
            s = getattr(tl, "s", None) or requests.Session()
            tl.s = s
            r = s.post("http://localhost:8000/upload", json={"filename": "x.jpg", "image_base64": base64.b64encode(data).decode()}, timeout=300)
            j = r.json()
            return r.status_code == 200 and j["sha256"] == want
        calls["REST (Base64)"] = rest
    else:
        import grpc
        pb, pbg = load_stubs()
        ch = grpc.insecure_channel("localhost:50051", options=[("grpc.max_send_message_length", 20 << 20), ("grpc.max_receive_message_length", 20 << 20)])
        stub = pbg.ImageServiceStub(ch)

        def unary(data, want):
            return stub.UploadUnary(pb.ImageRequest(filename="x.jpg", data=data)).sha256 == want

        def stream(data, want):
            it = (pb.ImageChunk(filename="x.jpg" if i == 0 else "", data=data[i:i + CHUNK]) for i in range(0, len(data), CHUNK))
            return stub.UploadStream(it).sha256 == want
        calls["gRPC unary"], calls["gRPC stream"] = unary, stream

    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    new = not os.path.exists(OUT)
    with open(OUT, "a", newline="") as f:
        w = csv.writer(f)
        if new:
            w.writerow(["yol", "size_mb", "conc", "requests", "ok", "p50_ms", "p95_ms", "mean_ms", "rps"])
        print("yol | MB | conc | ok | p50_ms | p95_ms | mean_ms | rps")
        for size in a.sizes:
            data = open(os.path.join(ROOT, "data", f"image_{size}mb.jpg"), "rb").read()
            want = hashlib.sha256(data).hexdigest()
            for conc in a.conc:
                for name, fn in calls.items():
                    fn(data, want)  # ısınma

                    def timed(_):
                        t = time.perf_counter(); ok = fn(data, want)
                        return (time.perf_counter() - t) * 1000, ok
                    t0 = time.perf_counter()
                    with cf.ThreadPoolExecutor(conc) as ex:
                        res = list(ex.map(timed, range(a.requests)))
                    wall = time.perf_counter() - t0
                    lat = [r[0] for r in res]; ok = sum(r[1] for r in res)
                    row = [name, size, conc, a.requests, ok, round(statistics.median(lat), 1), round(pct(lat, .95), 1), round(statistics.mean(lat), 1), round(a.requests / wall, 2)]
                    w.writerow(row); f.flush()
                    print(" | ".join(map(str, row)), flush=True)


if __name__ == "__main__":
    main()
