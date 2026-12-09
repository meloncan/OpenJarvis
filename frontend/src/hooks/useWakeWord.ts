/**
 * [custom] Hands-free voice mode: listen for "Hey Jarvis" in the browser,
 * record the spoken command until silence, transcribe it on the server
 * (/v1/speech/transcribe) and hand the text to `onCommand`.
 *
 * One mic stream feeds both wake detection and command recording. Detection
 * is ignored while `busy` (reply streaming or being spoken) so Jarvis does not
 * wake itself up. Must be started from a user gesture (iOS audio policy).
 */
import { useCallback, useEffect, useRef, useState } from 'react';
import { transcribeAudio } from '../lib/api';
import { useAppStore } from '../lib/store';
import {
  Downsampler,
  Endpointer,
  NoiseFloor,
  cleanCommand,
  encodeWav,
  rms,
} from '../lib/wakeword/audio';
import { CHUNK_SAMPLES, WakeWordDetector } from '../lib/wakeword/detector';
import { configureBrowserRuntime, loadWakeWordModels } from '../lib/wakeword/models';

export type HandsFreeState = 'off' | 'loading' | 'listening' | 'recording' | 'transcribing';

let detectorPromise: Promise<WakeWordDetector> | null = null;
function getDetector(): Promise<WakeWordDetector> {
  detectorPromise ??= configureBrowserRuntime()
    .then(() => loadWakeWordModels())
    .then((models) => WakeWordDetector.create(models))
    .catch((err) => {
      detectorPromise = null;
      throw err;
    });
  return detectorPromise;
}

const COOLDOWN_MS = 1500;
/** [custom] Follow-up window after a hands-free reply: speak again without the wake word. */
export const FOLLOW_UP_MS = 5000;
/** Quiet time before the window opens: a reply's text may end a moment before its voice starts. */
const FOLLOW_UP_SETTLE_MS = 400;
const MAX_BACKLOG = 40;

function beep(ctx: AudioContext, freq: number) {
  const osc = ctx.createOscillator();
  const gain = ctx.createGain();
  osc.frequency.value = freq;
  gain.gain.setValueAtTime(0.0001, ctx.currentTime);
  gain.gain.exponentialRampToValueAtTime(0.2, ctx.currentTime + 0.02);
  gain.gain.exponentialRampToValueAtTime(0.0001, ctx.currentTime + 0.18);
  osc.connect(gain).connect(ctx.destination);
  osc.start();
  osc.stop(ctx.currentTime + 0.2);
}

interface Options {
  busy: boolean;
  threshold: number;
  onCommand: (text: string) => void;
  /** Listen FOLLOW_UP_MS after a reply to a hands-free command finishes. */
  followUp?: boolean;
}

export function useWakeWord({ busy, threshold, onCommand, followUp = false }: Options) {
  const [state, setStateRaw] = useState<HandsFreeState>('off');
  // True while 'recording' was opened by the follow-up window, not the wake word.
  const [inFollowUp, setInFollowUp] = useState(false);
  const followUpRef = useRef(followUp);
  followUpRef.current = followUp;
  const inFollowUpRef = useRef(false);
  inFollowUpRef.current = inFollowUp;
  const [error, setError] = useState<string | null>(null);
  // Live diagnostics for the status line: mic level (0-1) and best wake
  // score over the last ~0.5 s, plus whether audio frames are arriving.
  const [meter, setMeter] = useState({ level: 0, score: 0, frames: 0 });
  const meterRef = useRef({ level: 0, score: 0, frames: 0 });

  const stateRef = useRef<HandsFreeState>('off');
  const busyRef = useRef(busy);
  const thresholdRef = useRef(threshold);
  const onCommandRef = useRef(onCommand);
  busyRef.current = busy;
  thresholdRef.current = threshold;
  onCommandRef.current = onCommand;

  const ctxRef = useRef<AudioContext | null>(null);
  const streamRef = useRef<MediaStream | null>(null);
  const nodeRef = useRef<AudioWorkletNode | null>(null);
  // Exposed for the listening overlay's live waveform.
  const analyserRef = useRef<AnalyserNode | null>(null);
  const detectorRef = useRef<WakeWordDetector | null>(null);
  const pipeRef = useRef<{
    ds: Downsampler;
    frame: number[];
    noise: NoiseFloor;
    rec: Int16Array[];
    ep: Endpointer | null;
    wasBusy: boolean;
    /** A command was sent; its reply has not finished yet. */
    awaitingReply: boolean;
    /** When busy last went false (0 = not settling). */
    quietSince: number;
    cooldownUntil: number;
    queue: Promise<void>;
    backlog: number;
  } | null>(null);

  const setState = useCallback((s: HandsFreeState) => {
    stateRef.current = s;
    setStateRaw(s);
  }, []);

  const stop = useCallback(() => {
    nodeRef.current?.port.close();
    nodeRef.current?.disconnect();
    nodeRef.current = null;
    analyserRef.current = null;
    streamRef.current?.getTracks().forEach((t) => t.stop());
    streamRef.current = null;
    void ctxRef.current?.close().catch(() => {});
    ctxRef.current = null;
    pipeRef.current = null;
    meterRef.current = { level: 0, score: 0, frames: 0 };
    setMeter(meterRef.current);
    setInFollowUp(false);
    setState('off');
  }, [setState]);

  const backToListening = useCallback(() => {
    const p = pipeRef.current;
    if (!p) return;
    p.rec = [];
    p.ep = null;
    p.cooldownUntil = Date.now() + COOLDOWN_MS;
    detectorRef.current?.reset();
    setInFollowUp(false);
    setState('listening');
  }, [setState]);

  const finishCommand = useCallback(async (chunks: Int16Array[]) => {
    setState('transcribing');
    try {
      const language = useAppStore.getState().settings.speechLanguage || undefined;
      const result = await transcribeAudio(encodeWav(chunks), 'command.wav', { language });
      const text = cleanCommand(result.text ?? '');
      if (text && pipeRef.current) {
        pipeRef.current.awaitingReply = true;
        onCommandRef.current(text);
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      if (pipeRef.current) backToListening();
    }
  }, [backToListening, setState]);

  const handleFrame = useCallback(async (frame: Int16Array) => {
    const p = pipeRef.current;
    const det = detectorRef.current;
    const ctx = ctxRef.current;
    if (!p || !det || !ctx) return;
    const level = rms(frame);
    const m = meterRef.current;
    m.frames += 1;
    m.level = Math.max(m.level, Math.min(1, level / 8000));

    if (stateRef.current === 'listening') {
      if (busyRef.current) {
        p.wasBusy = true;
        p.quietSince = 0;
        return;
      }
      if (p.wasBusy) {
        p.wasBusy = false;
        det.reset();
        p.cooldownUntil = Date.now() + COOLDOWN_MS;
        p.quietSince = Date.now();
        if (!followUpRef.current) p.awaitingReply = false;
      }
      // [custom] The reply to a spoken command has finished (text and voice):
      // listen for a follow-up without the wake word.
      if (p.awaitingReply && p.quietSince && followUpRef.current
          && Date.now() - p.quietSince >= FOLLOW_UP_SETTLE_MS) {
        p.awaitingReply = false;
        p.quietSince = 0;
        p.rec = [];
        p.ep = new Endpointer({ threshold: p.noise.threshold(), noSpeechTimeoutMs: FOLLOW_UP_MS });
        beep(ctx, 660);
        setInFollowUp(true);
        setState('recording');
        return;
      }
      p.noise.update(level);
      const [score = 0] = await det.push(frame);
      m.score = Math.max(m.score, score);
      if (score >= thresholdRef.current && Date.now() >= p.cooldownUntil) {
        p.awaitingReply = false;
        p.rec = [];
        p.ep = new Endpointer({ threshold: p.noise.threshold() });
        beep(ctx, 880);
        setState('recording');
      }
    } else if (stateRef.current === 'recording' && p.ep) {
      p.rec.push(frame);
      const r = p.ep.push(level);
      if (r === 'timeout') {
        // A silent follow-up window just closes; a wake-word timeout beeps.
        if (!inFollowUpRef.current) beep(ctx, 440);
        backToListening();
      } else if (r === 'end' || r === 'max') {
        const chunks = p.rec;
        p.ep = null;
        void finishCommand(chunks);
      }
    }
  }, [backToListening, finishCommand, setState]);

  const onAudio = useCallback((data: Float32Array) => {
    const p = pipeRef.current;
    if (!p) return;
    const pcm = p.ds.push(data);
    for (let i = 0; i < pcm.length; i++) {
      p.frame.push(pcm[i]);
      if (p.frame.length === CHUNK_SAMPLES) {
        const frame = Int16Array.from(p.frame);
        p.frame = [];
        if (p.backlog > MAX_BACKLOG) continue; // fell behind real time: drop
        p.backlog += 1;
        p.queue = p.queue
          .then(() => handleFrame(frame))
          .catch(() => {})
          .finally(() => {
            if (pipeRef.current === p) p.backlog -= 1;
          });
      }
    }
  }, [handleFrame]);

  /** Call from a click/tap handler. */
  const start = useCallback(async () => {
    if (stateRef.current !== 'off') return;
    setError(null);
    if (!navigator.mediaDevices?.getUserMedia || typeof AudioWorkletNode === 'undefined') {
      setError('Hands-free needs a secure (https) page with microphone access');
      return;
    }
    // Create/resume the context synchronously inside the gesture (iOS).
    const ctx = new AudioContext();
    ctxRef.current = ctx;
    void ctx.resume();
    setState('loading');
    try {
      const [stream, detector] = await Promise.all([
        navigator.mediaDevices.getUserMedia({
          audio: { channelCount: 1, echoCancellation: true, noiseSuppression: true, autoGainControl: true },
        }),
        getDetector(),
        ctx.audioWorklet.addModule('/wakeword/capture-worklet.js'),
      ]);
      if (ctxRef.current !== ctx) {
        stream.getTracks().forEach((t) => t.stop());
        return; // stopped while loading
      }
      streamRef.current = stream;
      detectorRef.current = detector;
      detector.reset();

      const node = new AudioWorkletNode(ctx, 'oj-capture');
      const sink = ctx.createGain();
      sink.gain.value = 0; // keep the graph pulled without echoing the mic
      const source = ctx.createMediaStreamSource(stream);
      source.connect(node).connect(sink).connect(ctx.destination);
      const analyser = ctx.createAnalyser();
      analyser.fftSize = 1024;
      analyser.smoothingTimeConstant = 0.6;
      source.connect(analyser);
      analyserRef.current = analyser;
      nodeRef.current = node;
      pipeRef.current = {
        ds: new Downsampler(ctx.sampleRate),
        frame: [],
        noise: new NoiseFloor(),
        rec: [],
        ep: null,
        wasBusy: false,
        awaitingReply: false,
        quietSince: 0,
        cooldownUntil: Date.now() + COOLDOWN_MS,
        queue: Promise.resolve(),
        backlog: 0,
      };
      node.port.onmessage = (e: MessageEvent<Float32Array>) => onAudio(e.data);
      stream.getAudioTracks()[0]?.addEventListener('ended', () => {
        setError('Microphone was interrupted — turn Hands-free on again');
        stop();
      });
      setState('listening');
    } catch (err) {
      const msg = err instanceof Error ? err.message : String(err);
      setError(/denied|NotAllowed/i.test(msg) ? 'Microphone access denied' : `Hands-free failed: ${msg}`);
      stop();
    }
  }, [onAudio, setState, stop]);

  // iOS suspends audio when the page is hidden; try to resume when it returns.
  useEffect(() => {
    const onVisible = () => {
      if (document.visibilityState !== 'visible' || !ctxRef.current) return;
      if (streamRef.current?.getAudioTracks()[0]?.readyState === 'ended') {
        setError('Microphone was interrupted — turn Hands-free on again');
        stop();
      } else {
        void ctxRef.current.resume().catch(() => {});
      }
    };
    document.addEventListener('visibilitychange', onVisible);
    return () => document.removeEventListener('visibilitychange', onVisible);
  }, [stop]);

  useEffect(() => {
    if (state === 'off') return;
    const id = setInterval(() => {
      const m = meterRef.current;
      setMeter({ ...m });
      meterRef.current = { level: 0, score: 0, frames: m.frames };
    }, 500);
    return () => clearInterval(id);
  }, [state]);

  useEffect(() => () => stop(), [stop]);

  /** Abort the command being recorded and go back to waiting for the wake word. */
  const cancel = useCallback(() => {
    if (stateRef.current !== 'recording') return;
    if (ctxRef.current) beep(ctxRef.current, 440);
    backToListening();
  }, [backToListening]);

  return { state, error, meter, start, stop, cancel, analyserRef, inFollowUp };
}
