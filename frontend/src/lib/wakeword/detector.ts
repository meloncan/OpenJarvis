/**
 * [custom] Streaming "Hey Jarvis" detector — a TypeScript port of
 * openWakeWord's streaming preprocessor + model.predict
 * (https://github.com/dscripka/openWakeWord, openwakeword/utils.py
 * `AudioFeatures._streaming_features`, model.py `Model.predict`).
 *
 * Pipeline per 80 ms (1280 samples @ 16 kHz, int16 scale):
 *   melspec(last chunk + 480 samples)      -> ~8 new frames x 32 bins, then x/10 + 2
 *   embed(last 76 mel frames)              -> 1 x 96 embedding
 *   classify(last 16 embeddings)           -> score in [0, 1]
 * The first five scores after (re)start are forced to 0, as upstream does.
 *
 * Models are injected so this file stays pure and unit-testable; the
 * onnxruntime-web implementation lives in ./models.ts.
 */

export const SAMPLE_RATE = 16000;
export const CHUNK_SAMPLES = 1280;
export const MEL_BINS = 32;
export const MEL_WINDOW = 76;
export const EMBEDDING_DIM = 96;
export const FEATURE_FRAMES = 16;

const MEL_CONTEXT = 160 * 3;
const MEL_MAX_FRAMES = 970;
const FEATURE_MAX_FRAMES = 120;
const WARMUP_PREDICTIONS = 5;

export interface WakeWordModels {
  /** Raw melspectrogram model output for int16-scale samples, flattened frames x 32. */
  melspec(samples: Float32Array): Promise<Float32Array>;
  /** One 76x32 mel window -> 96-dim embedding. */
  embed(window: Float32Array): Promise<Float32Array>;
  /** 16x96 features -> wake word probability. */
  classify(features: Float32Array): Promise<number>;
}

export class WakeWordDetector {
  private pending: number[] = [];
  private history = new Float32Array(0);
  private mel: Float32Array[] = [];
  private features: Float32Array[] = [];
  private predictions = 0;

  private constructor(
    private readonly models: WakeWordModels,
    private readonly initialFeatures: Float32Array[],
  ) {
    this.reset();
  }

  static async create(models: WakeWordModels): Promise<WakeWordDetector> {
    // Upstream seeds the feature buffer with embeddings of 4 s of random noise.
    const noise = new Float32Array(SAMPLE_RATE * 4);
    for (let i = 0; i < noise.length; i++) noise[i] = Math.floor(Math.random() * 2000) - 1000;
    const frames = toFrames(await models.melspec(noise));
    const seed: Float32Array[] = [];
    for (let i = 0; i + MEL_WINDOW <= frames.length; i += 8) {
      seed.push(await models.embed(flatten(frames.slice(i, i + MEL_WINDOW))));
    }
    return new WakeWordDetector(models, seed);
  }

  /** Drop all streaming state (call after the mic was paused). */
  reset(): void {
    this.pending = [];
    this.history = new Float32Array(0);
    this.mel = Array.from({ length: MEL_WINDOW }, () => new Float32Array(MEL_BINS).fill(1));
    this.features = this.initialFeatures.slice(-FEATURE_MAX_FRAMES);
    this.predictions = 0;
  }

  /** Feed int16 PCM @ 16 kHz; returns one score per completed 80 ms chunk. */
  async push(samples: Int16Array): Promise<number[]> {
    for (let i = 0; i < samples.length; i++) this.pending.push(samples[i]);
    const scores: number[] = [];
    while (this.pending.length >= CHUNK_SAMPLES) {
      const chunk = Float32Array.from(this.pending.splice(0, CHUNK_SAMPLES));
      scores.push(await this.step(chunk));
    }
    return scores;
  }

  /** Last 16 embeddings, flattened (exposed for tests/diagnostics). */
  lastFeatures(): Float32Array {
    return flatten(this.features.slice(-FEATURE_FRAMES));
  }

  private async step(chunk: Float32Array): Promise<number> {
    const keep = Math.min(this.history.length, MEL_CONTEXT);
    const input = new Float32Array(keep + chunk.length);
    input.set(this.history.subarray(this.history.length - keep));
    input.set(chunk, keep);
    this.history = input.slice(-MEL_CONTEXT);

    for (const frame of toFrames(await this.models.melspec(input))) {
      this.mel.push(frame.map((v) => v / 10 + 2));
    }
    if (this.mel.length > MEL_MAX_FRAMES) this.mel.splice(0, this.mel.length - MEL_MAX_FRAMES);

    this.features.push(await this.models.embed(flatten(this.mel.slice(-MEL_WINDOW))));
    if (this.features.length > FEATURE_MAX_FRAMES) {
      this.features.splice(0, this.features.length - FEATURE_MAX_FRAMES);
    }

    const score = await this.models.classify(this.lastFeatures());
    this.predictions += 1;
    return this.predictions <= WARMUP_PREDICTIONS ? 0 : score;
  }
}

function toFrames(flat: Float32Array): Float32Array[] {
  const frames: Float32Array[] = [];
  for (let i = 0; i + MEL_BINS <= flat.length; i += MEL_BINS) {
    frames.push(flat.slice(i, i + MEL_BINS));
  }
  return frames;
}

function flatten(rows: Float32Array[]): Float32Array {
  const out = new Float32Array(rows.reduce((n, r) => n + r.length, 0));
  let o = 0;
  for (const r of rows) {
    out.set(r, o);
    o += r.length;
  }
  return out;
}
