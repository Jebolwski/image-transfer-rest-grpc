<p align="right">

[![Read in English](https://img.shields.io/badge/Read%20in-English-blue?style=for-the-badge)](readme.en.md)

</p>

# Mikroservis Mimarisinde Görüntü/Medya Aktarımı: REST (Base64) ve gRPC Karşılaştırması

**Ders:** Temel Ağ Protokolleri
**Ekip:**

- Sabir Süleymanlı (502531019)
- Mert Gökmen (502631009)

## Proje Özeti

Bu proje, büyük boyutlu görüntü dosyalarının (1MB, 5MB, 10MB kaplan görselleri) mikroservisler arasında aktarımında REST ve gRPC protokollerinin ağ performansı ve kaynak tüketimi açısından karşılaştırmayı amaçlamaktadır. REST mimarisinde görüntülerin Base64 formatına çevrilmesinin yarattığı boyut artışı ve ekstra işlemci/bellek yükü, gRPC'nin doğrudan ham bayt akışı (binary stream) yeteneğiyle kıyaslanacaktır.

## Kullanılan Teknolojiler

- **REST Servisi:** Python, FastAPI
- **gRPC Servisi:** Python, gRPC, Protocol Buffers
- **Altyapı:** Docker & Docker Compose
- **Yük Testi ve Analiz:** k6, Wireshark

## Planlanan Klasör Yapısı

- `rest-service/`: FastAPI kodları ve REST API Dockerfile'ı
- `grpc-service/`: gRPC kodları, Protobuf tanımları ve Dockerfile'ı
- `load-tests/`: k6 yük testi senaryoları
- `data/`: Testte kullanılacak 1MB, 5MB ve 10MB'lık görseller
- `scripts/`: Test verilerini milimetrik boyutlarda üreten Python scriptleri
- `docs/`: Wireshark .pcap kayıtları ve nihai raporlar

## İş-Zaman Planı

| Hafta | Faaliyet                                                                                             |
| :---- | :--------------------------------------------------------------------------------------------------- |
| 1     | Literatür taraması; gRPC ve Protocol Buffers öğrenimi; 1, 5 ve 10 MB test görsellerinin hazırlanması |
| 2     | Docker Compose iskeletinin kurulması; ölçüm protokolünün ve metriklerin kesinleştirilmesi            |
| 3-4   | REST (Base64) servisinin ve k6 senaryosunun geliştirilmesi; erken pilot Wireshark yakalaması         |
| 5-6   | gRPC servislerinin (unary ve streaming) geliştirilmesi; ileti boyutu limiti ve parça boyutu ayarları |
| 7-8   | Tam yük testlerinin uygulanması; pcap dosyalarının ve docker stats verilerinin toplanması            |
| 9     | Verilerin analizi, grafiklerin ve karşılaştırma tablolarının hazırlanması                            |
| 10    | Nihai raporun, sunumun ve GitHub reposunun tamamlanması                                              |

## Yük Testi ve Analiz (7–9. hafta)

Gereksinim: Docker + Compose v2, python3 (`pandas`, `matplotlib`). k6 ve tcpdump konteyner olarak çalışır.

```bash
# 1) Küçük deneme (≈1 dk): tek protokol, tek boyut
PROTOS="rest" SIZES="1" VUS_LIST="1" REPS=1 DURATION=10s bash scripts/run_benchmark.sh
# 2) Tam matris: 3 protokol x 1/5/10 MB x 1/10/50 VU x 3 tekrar (≈1,5-2 saat)
bash scripts/run_benchmark.sh
# 3) Tablolar ve grafikler -> docs/summary.md, docs/charts/*.png, results/summary.csv
python3 scripts/analyze.py
```

- Her koşuda servis sıfırdan başlatılır, ısınma turu atılır, iki servise aynı CPU/RAM limiti uygulanır (`CPU_LIMIT`, `MEM_LIMIT`).
- Ölçülenler: gecikme (ort/p50/p95/p99), verim, CPU, RAM (`docker stats`), ağ baytı (pcap), hata oranı, OOM.
- Ağ baytı için her (protokol, boyut) çifti 5 istekle ayrıca yakalanır (`docs/pcap/*.pcap`, Wireshark ile açılabilir).
- Hızlı doğrulama (Docker gerekmez): `python3 scripts/smoke_test.py`.
