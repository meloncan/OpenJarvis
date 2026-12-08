import { describe, expect, it } from 'vitest';
import { Downsampler, Endpointer, NoiseFloor, cleanCommand, encodeWav, rms } from './audio';

describe('Downsampler', () => {
  it('48 kHz -> 16 kHz yields a third of the samples as int16', () => {
    const ds = new Downsampler(48000);
    const out = ds.push(new Float32Array(4800).fill(0.5));
    expect(out).toBeInstanceOf(Int16Array);
    expect(out.length).toBe(1600);
    expect(out[10]).toBe(Math.round(0.5 * 32767));
  });

  it('keeps fractional state across pushes (44.1 kHz)', () => {
    const ds = new Downsampler(44100);
    let n = 0;
    for (let i = 0; i < 100; i++) n += ds.push(new Float32Array(441)).length;
    expect(Math.abs(n - 16000)).toBeLessThanOrEqual(1);
  });

  it('clips out-of-range input', () => {
    const out = new Downsampler(16000).push(new Float32Array([2, -2]));
    expect(Array.from(out)).toEqual([32767, -32768]);
  });
});

describe('Endpointer', () => {
  const speech = 3000;
  const quiet = 50;
  const run = (ep: Endpointer, values: number[]) => values.map((v) => ep.push(v)).filter((r) => r !== 'continue');

  it('ends after speech followed by enough silence', () => {
    const ep = new Endpointer({ threshold: 500, frameMs: 80, silenceMs: 800 });
    const result = run(ep, [...Array(5).fill(speech), ...Array(10).fill(quiet)]);
    expect(result).toEqual(['end']);
  });

  it('times out when no speech starts', () => {
    const ep = new Endpointer({ threshold: 500, frameMs: 80, noSpeechTimeoutMs: 800 });
    expect(run(ep, Array(10).fill(quiet))).toEqual(['timeout']);
  });

  it('a single loud blip is not speech', () => {
    const ep = new Endpointer({ threshold: 500, frameMs: 80, noSpeechTimeoutMs: 800 });
    expect(run(ep, [speech, ...Array(9).fill(quiet)])).toEqual(['timeout']);
  });

  it('stops at the hard ceiling while still talking', () => {
    const ep = new Endpointer({ threshold: 500, frameMs: 80, maxMs: 800 });
    expect(run(ep, Array(10).fill(speech))).toEqual(['max']);
  });
});

describe('NoiseFloor', () => {
  it('drops fast and rises slowly', () => {
    const nf = new NoiseFloor(300);
    nf.update(100);
    expect(nf.value).toBe(100);
    nf.update(5000);
    expect(nf.value).toBeLessThan(200);
    expect(nf.threshold()).toBeGreaterThanOrEqual(80);
  });

  it('counts a soft voice in a quiet room as speech', () => {
    const nf = new NoiseFloor();
    for (let i = 0; i < 50; i++) nf.update(30); // quiet room
    const ep = new Endpointer({ threshold: nf.threshold(), frameMs: 80, silenceMs: 800 });
    for (let i = 0; i < 10; i++) expect(ep.push(150)).toBe('continue'); // soft speech
    expect(ep.heardSpeech).toBe(true);
    let r = 'continue';
    for (let i = 0; i < 10 && r === 'continue'; i++) r = ep.push(30);
    expect(r).toBe('end');
  });
});

describe('rms', () => {
  it('computes int16 RMS', () => {
    expect(rms(new Int16Array([3, -3, 3, -3]))).toBe(3);
    expect(rms(new Int16Array(0))).toBe(0);
  });
});

describe('encodeWav', () => {
  it('writes a 16 kHz mono PCM header', async () => {
    const blob = encodeWav([new Int16Array([1, 2]), new Int16Array([3])], 16000);
    const buf = new DataView(await blob.arrayBuffer());
    const tag = (o: number) => String.fromCharCode(...[0, 1, 2, 3].map((i) => buf.getUint8(o + i)));
    expect(tag(0)).toBe('RIFF');
    expect(tag(8)).toBe('WAVE');
    expect(buf.getUint16(22, true)).toBe(1); // channels
    expect(buf.getUint32(24, true)).toBe(16000);
    expect(buf.getUint32(40, true)).toBe(6); // data bytes
    expect(buf.getInt16(44 + 4, true)).toBe(3);
    expect(blob.type).toBe('audio/wav');
  });
});

describe('cleanCommand', () => {
  it.each([
    ['Hey Jarvis, turn it down.', 'turn it down.'],
    ['헤이 자비스 볼륨 줄여줘', '볼륨 줄여줘'],
    ['자비스, 음악 틀어줘', '음악 틀어줘'],
    ['  볼륨 줄여줘 ', '볼륨 줄여줘'],
    ['Hey Jarvis.', ''],
  ])('%s -> %s', (input, expected) => {
    expect(cleanCommand(input)).toBe(expected);
  });
});
