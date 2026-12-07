/**
 * [custom] onnxruntime-web implementation of the openWakeWord models.
 * Model files live in public/wakeword/ (see README there for source/license).
 */
import * as ort from 'onnxruntime-web/wasm';
import type { WakeWordModels } from './detector';

export interface ModelUrls {
  melspec: string;
  embedding: string;
  wakeword: string;
}

export const DEFAULT_MODEL_URLS: ModelUrls = {
  melspec: '/wakeword/melspectrogram.onnx',
  embedding: '/wakeword/embedding_model.onnx',
  wakeword: '/wakeword/hey_jarvis_v0.1.onnx',
};

type Source = string | Uint8Array;

/** Configure the wasm backend for the browser (single-threaded: no COOP/COEP needed). */
export async function configureBrowserRuntime(): Promise<void> {
  const { default: wasmUrl } = await import('onnxruntime-web/ort-wasm-simd-threaded.wasm?url');
  ort.env.wasm.numThreads = 1;
  ort.env.wasm.wasmPaths = { wasm: wasmUrl };
}

export async function loadWakeWordModels(
  sources: { melspec: Source; embedding: Source; wakeword: Source } = DEFAULT_MODEL_URLS,
): Promise<WakeWordModels> {
  const open = (s: Source) =>
    typeof s === 'string' ? ort.InferenceSession.create(s) : ort.InferenceSession.create(s);
  const [mel, emb, kw] = await Promise.all([
    open(sources.melspec),
    open(sources.embedding),
    open(sources.wakeword),
  ]);
  const run = async (s: ort.InferenceSession, t: ort.Tensor) => {
    const out = await s.run({ [s.inputNames[0]]: t });
    return out[s.outputNames[0]].data as Float32Array;
  };
  return {
    melspec: (samples) => run(mel, new ort.Tensor('float32', samples, [1, samples.length])),
    embed: (window) => run(emb, new ort.Tensor('float32', window, [1, 76, 32, 1])),
    classify: async (features) => (await run(kw, new ort.Tensor('float32', features, [1, 16, 96])))[0],
  };
}
