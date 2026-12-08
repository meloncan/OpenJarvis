/**
 * [custom] Audio helpers for hands-free voice mode: resample mic audio to
 * 16 kHz int16, detect end of a spoken command, and package it as WAV.
 */

export const TARGET_RATE = 16000;

/** Box-filter downsampler: float [-1, 1] at `inRate` -> int16 at 16 kHz. */
export class Downsampler {
  private readonly ratio: number;
  private sum = 0;
  private count = 0;
  private pos = 0;

  constructor(inRate: number, outRate = TARGET_RATE) {
    this.ratio = inRate / outRate;
  }

  push(input: Float32Array): Int16Array {
    const out: number[] = [];
    for (let i = 0; i < input.length; i++) {
      this.sum += input[i];
      this.count += 1;
      this.pos += 1;
      if (this.pos >= this.ratio) {
        out.push(toInt16(this.sum / this.count));
        this.sum = 0;
        this.count = 0;
        this.pos -= this.ratio;
      }
    }
    return Int16Array.from(out);
  }
}

function toInt16(v: number): number {
  const c = Math.max(-1, Math.min(1, v));
  return c < 0 ? Math.round(c * 32768) : Math.round(c * 32767);
}

export function rms(samples: Int16Array): number {
  if (samples.length === 0) return 0;
  let s = 0;
  for (let i = 0; i < samples.length; i++) s += samples[i] * samples[i];
  return Math.sqrt(s / samples.length);
}

/** Tracks ambient level while idle: falls immediately, rises slowly. */
export class NoiseFloor {
  constructor(public value = 300) {}

  update(level: number): void {
    this.value = level < this.value ? level : this.value + (level - this.value) * 0.01;
  }

  /**
   * RMS level that counts as speech. [custom] Tuned for quiet voices on the
   * iPad: 2.5x the room noise, floor 80 (was 3x / 200, which treated a soft
   * voice at RMS ~150 as silence and dropped the command).
   */
  threshold(): number {
    return Math.max(this.value * 2.5, 80);
  }
}

export type EndpointResult = 'continue' | 'end' | 'timeout' | 'max';

export interface EndpointerOptions {
  threshold: number;
  frameMs?: number;
  silenceMs?: number;
  noSpeechTimeoutMs?: number;
  maxMs?: number;
  minSpeechMs?: number;
}

/** Energy-based end-of-utterance detection, one call per audio frame. */
export class Endpointer {
  private readonly o: Required<EndpointerOptions>;
  private elapsed = 0;
  private speechMs = 0;
  private silenceMs = 0;

  constructor(options: EndpointerOptions) {
    this.o = {
      frameMs: 80,
      silenceMs: 1200,
      noSpeechTimeoutMs: 5000,
      maxMs: 15000,
      minSpeechMs: 160,
      ...options,
    };
  }

  get heardSpeech(): boolean {
    return this.speechMs >= this.o.minSpeechMs;
  }

  push(level: number): EndpointResult {
    this.elapsed += this.o.frameMs;
    if (level >= this.o.threshold) {
      this.speechMs += this.o.frameMs;
      this.silenceMs = 0;
    } else {
      this.silenceMs += this.o.frameMs;
    }
    if (this.heardSpeech) {
      if (this.silenceMs >= this.o.silenceMs) return 'end';
      if (this.elapsed >= this.o.maxMs) return 'max';
    } else if (this.elapsed >= this.o.noSpeechTimeoutMs) {
      return 'timeout';
    }
    return 'continue';
  }
}

export function encodeWav(chunks: Int16Array[], sampleRate = TARGET_RATE): Blob {
  const n = chunks.reduce((a, c) => a + c.length, 0);
  const buf = new ArrayBuffer(44 + n * 2);
  const v = new DataView(buf);
  const str = (o: number, s: string) => [...s].forEach((ch, i) => v.setUint8(o + i, ch.charCodeAt(0)));
  str(0, 'RIFF');
  v.setUint32(4, 36 + n * 2, true);
  str(8, 'WAVE');
  str(12, 'fmt ');
  v.setUint32(16, 16, true);
  v.setUint16(20, 1, true); // PCM
  v.setUint16(22, 1, true); // mono
  v.setUint32(24, sampleRate, true);
  v.setUint32(28, sampleRate * 2, true);
  v.setUint16(32, 2, true);
  v.setUint16(34, 16, true);
  str(36, 'data');
  v.setUint32(40, n * 2, true);
  let o = 44;
  for (const c of chunks) {
    for (let i = 0; i < c.length; i++, o += 2) v.setInt16(o, c[i], true);
  }
  return new Blob([buf], { type: 'audio/wav' });
}

const WAKE_PREFIX = /^\s*(?:(?:hey|hi|ok|okay|헤이|해이|에이)[\s,.!~]*)?(?:jarvis|자비스|자르비스|쟈비스)[\s,.!?~]*/i;

/** Strip a leading "Hey Jarvis" that leaked into the recording. */
export function cleanCommand(text: string): string {
  return text.replace(WAKE_PREFIX, '').trim();
}
