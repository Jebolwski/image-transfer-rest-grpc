"""run_benchmark.sh çıktılarını (results/) tablo ve grafiğe dönüştürür.

Üretilenler:
  results/summary.csv          her (protokol, boyut, VU) için tekrarların ortalaması ± std
  docs/summary.md              rapora yapıştırılabilir Markdown tablolar
  docs/charts/*.png            gecikme, CPU, RAM, verim ve ağ baytı grafikleri

Kullanım: python scripts/analyze.py [--results results] [--docs docs]
"""
import argparse
import glob
import json
import os
import re

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import pandas as pd

LABELS = {"rest": "REST (Base64)", "grpc_unary": "gRPC unary", "grpc_stream": "gRPC stream"}
COLORS = {"rest": "#d1495b", "grpc_unary": "#2e86ab", "grpc_stream": "#3caea3"}


def vals(metric):
    """k6 summary-export iki farklı biçimde olabilir: düz ya da 'values' altında."""
    return metric.get("values", metric) if metric else {}


def load_run(path):
    meta = json.load(open(os.path.join(path, "meta.json")))
    k6 = json.load(open(os.path.join(path, "k6.json"))).get("metrics", {})
    dur = vals(k6.get("upload_duration_ms"))
    its = vals(k6.get("iterations"))
    checks = vals(k6.get("checks"))
    passes, fails = checks.get("passes", 0), checks.get("fails", 0)
    row = {
        "proto": meta["proto"], "size_mb": meta["size_mb"], "vus": meta["vus"], "rep": meta["rep"],
        "oom_killed": meta.get("oom_killed") == "true", "restarts": int(meta.get("restarts", 0) or 0),
        "lat_avg_ms": dur.get("avg"), "lat_p50_ms": dur.get("med"), "lat_p95_ms": dur.get("p(95)"),
        "lat_p99_ms": dur.get("p(99)"), "throughput_rps": its.get("rate"), "requests": its.get("count"),
        "error_rate": fails / (passes + fails) if (passes + fails) else None,
        "k6_data_sent_mb": vals(k6.get("data_sent")).get("count", 0) / 1e6,
    }
    stats_path = os.path.join(path, "stats.csv")
    if os.path.exists(stats_path):
        s = pd.read_csv(stats_path)
        if len(s):
            row["cpu_avg_pct"] = s["cpu_percent"].mean()
            row["cpu_max_pct"] = s["cpu_percent"].max()
            row["ram_peak_mb"] = s["mem_bytes"].max() / 1e6
            if row["requests"]:
                row["net_rx_per_req_mb"] = (s["net_rx_bytes"].iloc[-1] - s["net_rx_bytes"].iloc[0]) / 1e6 / row["requests"]
    if row.get("cpu_avg_pct") is not None and row.get("throughput_rps"):
        # Yük farklı olduğu için adil karşılaştırma: bir isteğin sunucuda harcadığı CPU süresi (ms)
        row["cpu_ms_per_req"] = row["cpu_avg_pct"] / 100 / row["throughput_rps"] * 1000
    return row


def load_pcaps(results):
    rows = []
    for p in glob.glob(os.path.join(results, "pcap_*", "pcap.json")):
        d = os.path.dirname(p)
        m = re.match(r"pcap_(.+)_(\d+)mb$", os.path.basename(d))
        if not m:
            continue
        pc = json.load(open(p))
        n = int(open(os.path.join(d, "iterations.txt")).read().strip()) if os.path.exists(os.path.join(d, "iterations.txt")) else 5
        size = int(m.group(2))
        rows.append({
            "proto": m.group(1), "size_mb": size,
            "c2s_mb_per_req": pc["tcp_payload_c2s"] / n / 1e6,
            "wire_mb_per_req": pc["wire_bytes"] / n / 1e6,
            "overhead_vs_raw_pct": (pc["tcp_payload_c2s"] / n / (size * 1024 * 1024) - 1) * 100,
        })
    return pd.DataFrame(rows)


def plot_metric(df, col, ylabel, fname, title, outdir):
    sizes = sorted(df["size_mb"].unique())
    vus_list = sorted(df["vus"].unique())
    fig, axes = plt.subplots(1, len(vus_list), figsize=(4.6 * len(vus_list), 3.8), sharey=False, squeeze=False)
    width = 0.26
    for ax, vus in zip(axes[0], vus_list):
        for i, proto in enumerate(LABELS):
            sub = df[(df.proto == proto) & (df.vus == vus)].set_index("size_mb")
            if sub.empty:
                continue
            xs = [sizes.index(s) + (i - 1) * width for s in sub.index]
            ax.bar(xs, sub[f"{col}_mean"], width, yerr=sub[f"{col}_std"].fillna(0), capsize=2,
                   color=COLORS[proto], label=LABELS[proto])
        ax.set_xticks(range(len(sizes)))
        ax.set_xticklabels([f"{s} MB" for s in sizes])
        ax.set_title(f"{vus} eşzamanlı kullanıcı")
        ax.set_ylabel(ylabel)
        ax.grid(axis="y", alpha=0.3)
    axes[0][0].legend(frameon=False, fontsize=8)
    fig.suptitle(title)
    fig.tight_layout()
    fig.savefig(os.path.join(outdir, fname), dpi=150)
    plt.close(fig)


def latency_python(results, charts):
    path = os.path.join(results, "latency_python.csv")
    if not os.path.exists(path):
        return ""
    d = pd.read_csv(path)
    names = list(dict.fromkeys(d["yol"]))
    cols = ["#d1495b", "#2e86ab", "#3caea3"]
    concs = sorted(d["conc"].unique())
    sizes = sorted(d["size_mb"].unique())
    fig, axes = plt.subplots(1, len(concs), figsize=(4.8 * len(concs), 3.8), squeeze=False)
    w = 0.26
    for ax, c in zip(axes[0], concs):
        for i, n in enumerate(names):
            sub = d[(d.yol == n) & (d.conc == c)].set_index("size_mb")
            xs = [sizes.index(s) + (i - 1) * w for s in sub.index]
            ax.bar(xs, sub["p50_ms"], w, color=cols[i % 3], label=n)
        ax.set_xticks(range(len(sizes)))
        ax.set_xticklabels([f"{s} MB" for s in sizes])
        ax.set_title(f"{c} eşzamanlı istemci")
        ax.set_ylabel("p50 gecikme (ms)")
        ax.grid(axis="y", alpha=0.3)
    axes[0][0].legend(frameon=False, fontsize=8)
    fig.suptitle("Python istemcisiyle gecikme (istemci Base64 maliyeti dahil)")
    fig.tight_layout()
    fig.savefig(os.path.join(charts, "latency_python.png"), dpi=150)
    plt.close(fig)
    show = d[["yol", "size_mb", "conc", "p50_ms", "p95_ms", "rps"]].sort_values(["size_mb", "conc", "yol"])
    return ("## Gecikme (Python istemcisi, her hücre 20 istek)\n\n"
            "REST süresi istemcideki Base64 kodlamayı içerir; gRPC ham bayt gönderir.\n\n"
            + md_table(show, list(show.columns)) + "\n")


def md_table(df, cols):
    head = "| " + " | ".join(cols) + " |\n|" + "|".join(["---"] * len(cols)) + "|\n"
    body = ""
    for _, r in df.iterrows():
        body += "| " + " | ".join(f"{r[c]:.2f}" if isinstance(r[c], float) else str(r[c]) for c in cols) + " |\n"
    return head + body


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--results", default="results")
    ap.add_argument("--docs", default="docs")
    a = ap.parse_args()
    charts = os.path.join(a.docs, "charts")
    os.makedirs(charts, exist_ok=True)

    runs = []
    for d in sorted(glob.glob(os.path.join(a.results, "*_vu*_r*"))):
        try:
            runs.append(load_run(d))
        except (OSError, KeyError, ValueError) as e:
            print(f"atlandı: {d} ({e})")
    pcaps = load_pcaps(a.results)
    if not runs and pcaps.empty:
        print("Sonuç bulunamadı. Önce scripts/run_benchmark.sh çalıştırın.")
        return

    md = "# Sonuç Özeti\n\n"
    if runs:
        raw = pd.DataFrame(runs)
        metric_cols = [c for c in raw.columns if c not in ("proto", "size_mb", "vus", "rep", "oom_killed", "restarts")]
        g = raw.groupby(["proto", "size_mb", "vus"])
        agg = g[metric_cols].agg(["mean", "std"])
        agg.columns = [f"{c}_{s}" for c, s in agg.columns]
        agg["runs"] = g.size()
        agg["oom_runs"] = g["oom_killed"].sum()
        agg = agg.reset_index()
        agg.to_csv(os.path.join(a.results, "summary.csv"), index=False)

        for col, yl, fn, title in [
            ("lat_p95_ms", "p95 gecikme (ms)", "latency_p95.png", "İstek gecikmesi (p95)"),
            ("cpu_avg_pct", "Ortalama CPU (%)", "cpu.png", "Sunucu CPU kullanımı"),
            ("ram_peak_mb", "Tepe RAM (MB)", "ram.png", "Sunucu tepe bellek kullanımı"),
            ("cpu_ms_per_req", "İstek başına CPU (ms)", "cpu_per_req.png", "İstek başına sunucu CPU maliyeti"),
            ("throughput_rps", "İstek/sn", "throughput.png", "Verim (başarılı iterasyon/sn)"),
        ]:
            if f"{col}_mean" in agg and agg[f"{col}_mean"].notna().any():
                plot_metric(agg, col, yl, fn, title, charts)

        show = ["proto", "size_mb", "vus", "runs", "lat_p50_ms_mean", "lat_p95_ms_mean", "throughput_rps_mean",
                "cpu_avg_pct_mean", "cpu_ms_per_req_mean", "ram_peak_mb_mean", "error_rate_mean", "oom_runs"]
        show = [c for c in show if c in agg.columns]
        md += "## Yük testi (tekrarların ortalaması)\n\n" + md_table(agg[show].sort_values(["size_mb", "vus", "proto"]), show) + "\n"

    if not pcaps.empty:
        pcaps = pcaps.sort_values(["size_mb", "proto"])
        md += "## Ağ baytı (pcap, istek başına, istemci→sunucu TCP yükü)\n\n" + md_table(pcaps, list(pcaps.columns)) + "\n"
        fig, ax = plt.subplots(figsize=(6, 3.8))
        sizes = sorted(pcaps["size_mb"].unique())
        for i, proto in enumerate(LABELS):
            sub = pcaps[pcaps.proto == proto].set_index("size_mb")
            if not sub.empty:
                ax.bar([sizes.index(s) + (i - 1) * 0.26 for s in sub.index], sub["c2s_mb_per_req"], 0.26,
                       color=COLORS[proto], label=LABELS[proto])
        ax.set_xticks(range(len(sizes)))
        ax.set_xticklabels([f"{s} MB" for s in sizes])
        ax.set_ylabel("İstek başına ağdan giden veri (MB)")
        ax.set_title("Ağ üzerindeki veri hacmi (pcap)")
        ax.legend(frameon=False, fontsize=8)
        ax.grid(axis="y", alpha=0.3)
        fig.tight_layout()
        fig.savefig(os.path.join(charts, "network_bytes.png"), dpi=150)
        plt.close(fig)

    md += latency_python(a.results, charts)
    with open(os.path.join(a.docs, "summary.md"), "w") as f:
        f.write(md)
    print(f"Yazıldı: {a.docs}/summary.md, {a.results}/summary.csv, {charts}/*.png")


if __name__ == "__main__":
    main()
