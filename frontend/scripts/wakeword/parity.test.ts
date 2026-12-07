/**
 * [custom] Real-model check against openWakeWord's Python reference.
 * Skipped unless WAKEWORD_AUDIO_DIR points at 16 kHz mono int16 WAV clips
 * named pos_*.wav (must trigger) / neg_*.wav (must not); other clips are only
 * scored and printed. E.g. made with
 *   say -o x.aiff "Hey Jarvis" && afconvert -f WAVE -d LEI16@16000 -c 1 x.aiff pos_x.wav
 */
import { readFileSync, readdirSync } from 'node:fs';
import { join, resolve } from 'node:path';
import * as ort from 'onnxruntime-web/wasm';
import { describe, expect, it } from 'vitest';
import { WakeWordDetector } from '../../src/lib/wakeword/detector';
import { loadWakeWordModels } from '../../src/lib/wakeword/models';

const dir = process.env.WAKEWORD_AUDIO_DIR;
const modelDir = resolve(__dirname, '../../public/wakeword');
const threshold = Number(process.env.WAKEWORD_THRESHOLD ?? 0.5);

function readWav(path: string): Int16Array {
  const buf = readFileSync(path);
  let o = 12;
  while (o < buf.length) {
    const id = buf.toString('ascii', o, o + 4);
    const size = buf.readUInt32LE(o + 4);
    if (id === 'data') {
      const pcm = buf.subarray(o + 8, o + 8 + size);
      return new Int16Array(pcm.buffer.slice(pcm.byteOffset, pcm.byteOffset + pcm.length));
    }
    o += 8 + size;
  }
  throw new Error(`no data chunk in ${path}`);
}

describe.skipIf(!dir)('wake word parity (real models)', () => {
  it('scores clips like the Python reference', async () => {
    ort.env.wasm.numThreads = 1;
    ort.env.wasm.wasmBinary = readFileSync(
      resolve(__dirname, '../../node_modules/onnxruntime-web/dist/ort-wasm-simd-threaded.wasm'),
    );
    const models = await loadWakeWordModels({
      melspec: readFileSync(join(modelDir, 'melspectrogram.onnx')),
      embedding: readFileSync(join(modelDir, 'embedding_model.onnx')),
      wakeword: readFileSync(join(modelDir, 'hey_jarvis_v0.1.onnx')),
    });
    const files = readdirSync(dir!).filter((f) => f.endsWith('.wav')).sort();
    for (const f of files) {
      const det = await WakeWordDetector.create(models);
      const pad = new Int16Array(16000);
      const scores = [
        ...(await det.push(pad)),
        ...(await det.push(readWav(join(dir!, f)))),
        ...(await det.push(pad)),
      ];
      const max = Math.max(...scores);
      console.log(`${f} max=${max.toFixed(4)} at ${scores.indexOf(max)}`);
      if (f.startsWith('pos_')) expect.soft(max, f).toBeGreaterThanOrEqual(threshold);
      if (f.startsWith('neg_')) expect.soft(max, f).toBeLessThan(threshold);
    }
  }, 60000);
});
