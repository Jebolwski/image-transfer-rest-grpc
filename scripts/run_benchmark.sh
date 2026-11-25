#!/usr/bin/env bash
# Tam deney matrisini çalıştırır: protokol x görsel boyutu x eşzamanlı kullanıcı x tekrar.
#
#   bash scripts/run_benchmark.sh                 # varsayılan tam matris
#   PROTOS="rest" SIZES="1" VUS_LIST="1" REPS=1 DURATION=10s bash scripts/run_benchmark.sh   # hızlı deneme
#
# Gereksinimler: docker (+compose v2), python3. Ağ yakalama için nicolaka/netshoot imajı çekilir.
#
# Her koşuda: servis sıfırdan başlatılır -> ısınma turu -> docker stats örneklemesi + k6 yükü.
# Her (protokol, boyut) için ayrıca 1 VU ile az sayıda istek içeren bir "pcap koşusu" yapılır:
# böylece pcap dosyaları küçük kalır (yalnızca başlıklar, -s 96) ve bayt sayımı temiz olur.
set -uo pipefail
cd "$(dirname "$0")/.."

PROTOS=${PROTOS:-"rest grpc_unary grpc_stream"}
SIZES=${SIZES:-"1 5 10"}
VUS_LIST=${VUS_LIST:-"1 10 50"}
REPS=${REPS:-3}
DURATION=${DURATION:-20s}
PCAP_ITERATIONS=${PCAP_ITERATIONS:-5}
WARMUP_DURATION=${WARMUP_DURATION:-5s}
RESULTS=results
PCAP_DIR=docs/pcap
mkdir -p "$RESULTS" "$PCAP_DIR"

# svc = compose profili (rest|grpc); servis adı ve konteyner adı docker-compose.yml'deki gibi
svc_of()       { [[ $1 == rest ]] && echo rest || echo grpc; }
container_of() { [[ $1 == rest ]] && echo rest_service || echo grpc_service; }
compose_svc()  { [[ $1 == rest ]] && echo rest-service || echo grpc-service; }
port_of()      { [[ $1 == rest ]] && echo 8000 || echo 50051; }

start_service() {            # $1 = rest|grpc
  local svc=$1 c; c=$(container_of "$svc")
  docker compose --profile "$svc" up -d --build --force-recreate "$(compose_svc "$svc")" >/dev/null 2>&1 || return 1
  for _ in $(seq 1 60); do
    if [[ $svc == rest ]]; then
      docker exec "$c" python -c "import urllib.request;urllib.request.urlopen('http://localhost:8000/health',timeout=2)" >/dev/null 2>&1 && return 0
    else
      docker exec "$c" python -c "import socket;socket.create_connection(('localhost',50051),2)" >/dev/null 2>&1 && return 0
    fi
    sleep 1
  done
  return 1
}

stop_service() { docker compose --profile "$1" stop "$(compose_svc "$1")" >/dev/null 2>&1; }

run_k6() {                   # $1=proto $2=size $3=vus $4=duration $5=iterations(optional) $6=summary_path
  local proto=$1 size=$2 vus=$3 dur=$4 iters=$5 out=$6 svc target
  svc=$(svc_of "$proto")
  [[ $svc == rest ]] && target="http://rest-service:8000" || target="grpc-service:50051"
  local extra=() log=/dev/null export_args=()
  [[ -n $iters ]] && extra=(-e "ITERATIONS=$iters")
  if [[ -n $out ]]; then
    export_args=(--summary-export="/results/${out#$RESULTS/}")
    log="${out%.json}.log"
  fi
  docker compose --profile k6 run --rm -T \
    -e SIZE="$size" -e VUS="$vus" -e DURATION="$dur" -e TARGET="$target" "${extra[@]}" \
    k6 run "${export_args[@]}" "/scripts/${proto}_test.js" >/dev/null 2>"$log"
}

for proto in $PROTOS; do
  svc=$(svc_of "$proto"); c=$(container_of "$svc"); port=$(port_of "$svc")
  for size in $SIZES; do

    # ---- 1) pcap koşusu (1 VU, az istek) ----
    name="${proto}_${size}mb"
    echo "[pcap] $name"
    start_service "$svc" || { echo "  servis başlamadı, atlanıyor"; continue; }
    run_k6 "$proto" "$size" 1 "$WARMUP_DURATION" 2 ""   # ısınma (2 istek, atılır)
    docker run -d --rm --name "pcap-$name" --net "container:$c" -v "$PWD/$PCAP_DIR:/out" \
      nicolaka/netshoot tcpdump -i eth0 -s 96 -U -w "/out/$name.pcap" "tcp port $port" >/dev/null 2>&1
    sleep 2
    mkdir -p "$RESULTS/pcap_$name"
    run_k6 "$proto" "$size" 1 "" "$PCAP_ITERATIONS" "$RESULTS/pcap_$name/k6.json"
    sleep 1
    docker stop "pcap-$name" >/dev/null 2>&1
    python3 scripts/pcap_bytes.py "$PCAP_DIR/$name.pcap" --server-port "$port" \
      --json "$RESULTS/pcap_$name/pcap.json" >/dev/null 2>&1 \
      && echo "  pcap özeti yazıldı" || echo "  pcap özeti çıkarılamadı"
    echo "$PCAP_ITERATIONS" > "$RESULTS/pcap_$name/iterations.txt"
    stop_service "$svc"

    # ---- 2) yük koşuları ----
    for vus in $VUS_LIST; do
      for rep in $(seq 1 "$REPS"); do
        name="${proto}_${size}mb_vu${vus}_r${rep}"
        dir="$RESULTS/$name"; mkdir -p "$dir"
        echo "[load] $name"
        start_service "$svc" || { echo "  servis başlamadı"; continue; }
        run_k6 "$proto" "$size" 1 "$WARMUP_DURATION" "" ""    # ısınma turu (atılır)
        python3 scripts/collect_stats.py --container "$c" --out "$dir/stats.csv" &
        stats_pid=$!
        run_k6 "$proto" "$size" "$vus" "$DURATION" "" "$dir/k6.json"
        k6_rc=$?
        kill "$stats_pid" 2>/dev/null; wait "$stats_pid" 2>/dev/null
        state=$(docker inspect -f '{{.State.OOMKilled}} {{.RestartCount}}' "$c" 2>/dev/null || echo "? ?")
        printf '{"proto":"%s","size_mb":%s,"vus":%s,"rep":%s,"k6_exit":%s,"oom_killed":"%s","restarts":"%s"}\n' \
          "$proto" "$size" "$vus" "$rep" "$k6_rc" "${state% *}" "${state#* }" > "$dir/meta.json"
        stop_service "$svc"
      done
    done
  done
done
echo "Bitti. Sonuçları analiz etmek için: python3 scripts/analyze.py"
