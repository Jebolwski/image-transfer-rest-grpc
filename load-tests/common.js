// Üç k6 senaryosunun (REST, gRPC unary, gRPC stream) ortak ayarları.
//
// Ortam değişkenleri (k6 run -e KEY=VALUE):
//   SIZE        1 | 5 | 10        test görseli (MB)            [1]
//   VUS         eşzamanlı kullanıcı                            [1]
//   DURATION    süre, örn. 20s                                 [20s]
//   ITERATIONS  verilirse süre yerine toplam istek sayısı kullanılır (pcap yakalama koşusu için)
//   DATA_DIR    görsellerin bulunduğu klasör                   [/data]
import encoding from 'k6/encoding';
import { Trend } from 'k6/metrics';

export const SIZE = __ENV.SIZE || '1';
export const VUS = parseInt(__ENV.VUS || '1');
export const DURATION = __ENV.DURATION || '20s';
export const ITERATIONS = __ENV.ITERATIONS ? parseInt(__ENV.ITERATIONS) : null;
const DATA_DIR = __ENV.DATA_DIR || '/data';

const FILES = { '1': 'image_1mb.jpg', '5': 'image_5mb.jpg', '10': 'image_10mb.jpg' };
export const FILENAME = FILES[SIZE];
export const EXPECTED_BYTES = parseInt(SIZE) * 1024 * 1024;

// Tüm senaryolarda aynı isimli metrik: istek başlangıcından yanıtın tamamlanmasına kadar (ms).
export const uploadDuration = new Trend('upload_duration_ms', true);

// Görsel init aşamasında bir kez okunur ve Base64'e çevrilir (VU başına bir kez).
// Not: gRPC senaryolarında k6, protojson kuralı gereği "bytes" alanını Base64 string olarak
// alır ve ağa HAM BAYT olarak yazar; yani Base64 yalnızca k6 içindeki gösterimdir.
export const imageB64 = encoding.b64encode(open(`${DATA_DIR}/${FILENAME}`, 'b'));

export function buildOptions() {
  const base = {
    summaryTrendStats: ['avg', 'min', 'med', 'p(90)', 'p(95)', 'p(99)', 'max'],
  };
  if (ITERATIONS) {
    return Object.assign(base, {
      scenarios: {
        fixed: { executor: 'shared-iterations', vus: VUS, iterations: ITERATIONS, maxDuration: '10m' },
      },
    });
  }
  return Object.assign(base, { vus: VUS, duration: DURATION });
}
