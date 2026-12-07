import { describe, expect, it } from 'vitest';
import {
  CHUNK_SAMPLES,
  EMBEDDING_DIM,
  FEATURE_FRAMES,
  MEL_BINS,
  MEL_WINDOW,
  WakeWordDetector,
  type WakeWordModels,
} from './detector';

/** Fake models that record what they were fed. Mel returns 8 frames per call. */
function fakeModels(score = 0.9) {
  const calls = { mel: [] as number[], embed: 0, classify: [] as number[] };
  const models: WakeWordModels = {
    async melspec(samples) {
      calls.mel.push(samples.length);
      const frames = Math.max(1, Math.floor((samples.length - 400) / 160) + 1);
      // Raw model output; detector must apply x/10 + 2.
      return new Float32Array(frames * MEL_BINS).fill(10);
    },
    async embed(window) {
      expect(window.length).toBe(MEL_WINDOW * MEL_BINS);
      calls.embed += 1;
      return new Float32Array(EMBEDDING_DIM).fill(window[window.length - 1]);
    },
    async classify(features) {
      calls.classify.push(features.length);
      return score;
    },
  };
  return { models, calls };
}

describe('WakeWordDetector', () => {
  it('only scores once a full 80 ms chunk has accumulated', async () => {
    const { models } = fakeModels();
    const det = await WakeWordDetector.create(models);
    expect(await det.push(new Int16Array(1000))).toEqual([]);
    const scores = await det.push(new Int16Array(280));
    expect(scores).toHaveLength(1);
  });

  it('emits one score per chunk and carries the remainder', async () => {
    const { models } = fakeModels();
    const det = await WakeWordDetector.create(models);
    const scores = await det.push(new Int16Array(CHUNK_SAMPLES * 3 + 100));
    expect(scores).toHaveLength(3);
    expect(await det.push(new Int16Array(CHUNK_SAMPLES - 100))).toHaveLength(1);
  });

  it('feeds melspec the chunk plus 480 samples of history, like openWakeWord', async () => {
    const { models, calls } = fakeModels();
    const det = await WakeWordDetector.create(models);
    calls.mel.length = 0;
    await det.push(new Int16Array(CHUNK_SAMPLES));
    await det.push(new Int16Array(CHUNK_SAMPLES));
    expect(calls.mel).toEqual([CHUNK_SAMPLES, CHUNK_SAMPLES + 480]);
  });

  it('classifies the last 16 embeddings and applies the mel transform', async () => {
    const { models, calls } = fakeModels();
    const det = await WakeWordDetector.create(models);
    await det.push(new Int16Array(CHUNK_SAMPLES));
    expect(calls.classify[calls.classify.length - 1]).toBe(FEATURE_FRAMES * EMBEDDING_DIM);
    // The newest embedding echoes the newest mel value: 10 / 10 + 2 = 3.
    expect(det.lastFeatures().slice(-1)[0]).toBeCloseTo(3);
  });

  it('suppresses the first five predictions after (re)start', async () => {
    const { models } = fakeModels(0.9);
    const det = await WakeWordDetector.create(models);
    const scores = await det.push(new Int16Array(CHUNK_SAMPLES * 7));
    expect(scores).toEqual([0, 0, 0, 0, 0, 0.9, 0.9]);
    det.reset();
    expect((await det.push(new Int16Array(CHUNK_SAMPLES)))[0]).toBe(0);
  });
});
