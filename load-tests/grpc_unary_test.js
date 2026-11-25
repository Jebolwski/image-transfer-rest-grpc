// gRPC unary: tüm görüntü tek mesajda, ham bayt olarak gönderilir.
import grpc from 'k6/net/grpc';
import { check } from 'k6';
import { imageB64, FILENAME, EXPECTED_BYTES, uploadDuration, buildOptions } from './common.js';

const TARGET = __ENV.TARGET || 'grpc-service:50051';
const MAX_MSG = 16 * 1024 * 1024; // varsayılan 4 MB limitini aşmak için

export const options = buildOptions();

const client = new grpc.Client();
client.load(['/proto'], 'image.proto');

export default function () {
  if (__ITER === 0) {
    client.connect(TARGET, { plaintext: true, maxReceiveSize: MAX_MSG, maxSendSize: MAX_MSG, timeout: '120s' });
  }

  const start = Date.now();
  const res = client.invoke('image.ImageService/UploadUnary', { filename: FILENAME, data: imageB64 });
  uploadDuration.add(Date.now() - start);

  check(res, {
    'status OK': (r) => r && r.status === grpc.StatusOK,
    'boyut dogru': (r) => r && r.status === grpc.StatusOK && parseInt(r.message.sizeBytes) === EXPECTED_BYTES,
  });
}
