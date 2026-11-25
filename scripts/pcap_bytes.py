"""Klasik .pcap dosyasından ağ üzerindeki bayt toplamlarını çıkarır (Wireshark gerekmez).

tcpdump -s 96 ile (yalnızca başlıklar) alınan kayıtlarda da çalışır: yakalanan uzunluk
kısalsa bile her paketin kayıt başlığında gerçek (orijinal) uzunluk saklanır.

Çıktı:
  packets            toplam paket sayısı
  wire_bytes         tüm çerçeve baytları (Ethernet dahil), iki yön
  tcp_payload_c2s    istemci -> sunucu TCP yük baytı (HTTP/gRPC başlıkları + mesaj gövdesi)
  tcp_payload_s2c    sunucu -> istemci TCP yük baytı

Kullanım: python scripts/pcap_bytes.py kayit.pcap --server-port 8000 [--json cikti.json]
"""
import argparse
import json
import struct


def read_pcap(path):
    with open(path, "rb") as f:
        head = f.read(24)
        magic = head[:4]
        if magic in (b"\xd4\xc3\xb2\xa1", b"\x4d\x3c\xb2\xa1"):
            endian = "<"
        elif magic in (b"\xa1\xb2\xc3\xd4", b"\xa1\xb2\x3c\x4d"):
            endian = ">"
        else:
            raise ValueError("Klasik pcap formatı değil (pcapng ise: editcap -F pcap ile çevirin)")
        linktype = struct.unpack(endian + "I", head[20:24])[0]
        while True:
            rec = f.read(16)
            if len(rec) < 16:
                break
            _, _, incl, orig = struct.unpack(endian + "IIII", rec)
            yield linktype, orig, f.read(incl)


def tcp_info(linktype, data):
    """(src_port, dst_port, payload_len) döndürür; TCP/IPv4 değilse None."""
    if linktype == 1:      # Ethernet
        off, eth_off = 14, 12
        if len(data) < 14 or struct.unpack("!H", data[eth_off:eth_off + 2])[0] != 0x0800:
            return None
    elif linktype == 113:  # Linux cooked (tcpdump -i any)
        off = 16
        if len(data) < 16 or struct.unpack("!H", data[14:16])[0] != 0x0800:
            return None
    else:
        return None
    if len(data) < off + 20 or data[off] >> 4 != 4 or data[off + 9] != 6:
        return None
    ihl = (data[off] & 0x0F) * 4
    total_len = struct.unpack("!H", data[off + 2:off + 4])[0]
    t = off + ihl
    if len(data) < t + 14:
        return None
    sport, dport = struct.unpack("!HH", data[t:t + 4])
    thl = (data[t + 12] >> 4) * 4
    return sport, dport, max(total_len - ihl - thl, 0)


def summarize(path, server_port):
    res = {"packets": 0, "wire_bytes": 0, "tcp_payload_c2s": 0, "tcp_payload_s2c": 0}
    for linktype, orig, data in read_pcap(path):
        res["packets"] += 1
        res["wire_bytes"] += orig
        info = tcp_info(linktype, data)
        if not info:
            continue
        sport, dport, payload = info
        if dport == server_port:
            res["tcp_payload_c2s"] += payload
        elif sport == server_port:
            res["tcp_payload_s2c"] += payload
    return res


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("pcap")
    ap.add_argument("--server-port", type=int, required=True)
    ap.add_argument("--json")
    a = ap.parse_args()
    out = summarize(a.pcap, a.server_port)
    print(json.dumps(out, indent=2))
    if a.json:
        with open(a.json, "w") as f:
            json.dump(out, f, indent=2)
