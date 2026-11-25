// gRPC client-streaming: görüntü CHUNK_KB boyutlu parçalarla akış olarak gönderilir.
import grpc from 'k6/net/grpc';
import { check } from 'k6';
import { imageB64, FILENAME, EXPECTED_BYTES, uploadDuration, buildOptions } from './common.js';

const TARGET = __ENV.TARGET || 'grpc-service:50051';
const CHUNK_KB = parseInt(__ENV.CHUNK_KB || '64');
// Parça boyutu 3'ün katı olmalı ki Base64 dilimleri kendi başlarına çözülebilsin.
const CHUNK_BYTES = Math.floor((CHUNK_KB * 1024) / 3) * 3;
const CHUNK_CHARS = (CHUNK_BYTES / 3) * 4;

export const options = buildOptions();

const client = new grpc.Client();
client.load(['/proto'], 'image.proto');

export default async function () {
  if (__ITER === 0) {
    client.connect(TARGET, { plaintext: true, timeout: '120s' });
  }

  const start = Date.now();
  await new Promise((resolve) => {
    const stream = new grpc.Stream(client, 'image.ImageService/UploadStream');
    let reply = null;

    stream.on('data', (msg) => { reply = msg; });
    stream.on('error', () => {
      uploadDuration.add(Date.now() - start);
      check(null, { 'stream hatasiz': () => false });
      resolve();
    });
    stream.on('end', () => {
      uploadDuration.add(Date.now() - start);
      check(reply, {
        'boyut dogru': (r) => r !== null && parseInt(r.sizeBytes) === EXPECTED_BYTES,
      });
      resolve();
    });

    for (let off = 0; off < imageB64.length; off += CHUNK_CHARS) {
      stream.write({ filename: off === 0 ? FILENAME : '', data: imageB64.substring(off, off + CHUNK_CHARS) });
    }
    stream.end();
  });
}
