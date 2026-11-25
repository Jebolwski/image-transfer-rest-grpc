// REST: görüntü JSON içinde Base64 metni olarak gönderilir.
import http from 'k6/http';
import { check } from 'k6';
import { imageB64, FILENAME, EXPECTED_BYTES, uploadDuration, buildOptions } from './common.js';

const TARGET = __ENV.TARGET || 'http://rest-service:8000';

export const options = buildOptions();

const body = JSON.stringify({ filename: FILENAME, image_base64: imageB64 });
const params = { headers: { 'Content-Type': 'application/json' }, timeout: '120s' };

export default function () {
  const start = Date.now();
  const res = http.post(`${TARGET}/upload`, body, params);
  uploadDuration.add(Date.now() - start);

  check(res, {
    'status 200': (r) => r.status === 200,
    'boyut dogru': (r) => r.status === 200 && r.json('size_bytes') === EXPECTED_BYTES,
  });
}
