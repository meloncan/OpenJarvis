/**
 * [custom] Full-width "Jarvis is listening" overlay for hands-free mode:
 * flowing waves driven by the live mic level while a command is recorded,
 * calming down while it is transcribed.
 */
import { useEffect, useRef, useState, type RefObject } from 'react';
import { createPortal } from 'react-dom';
import type { HandsFreeState } from '../../hooks/useWakeWord';

interface Props {
  state: HandsFreeState;
  analyserRef: RefObject<AnalyserNode | null>;
  onCancel: () => void;
}

const WAVES = [
  { color: '34, 211, 238', freq: 1.6, speed: 2.2, amp: 1.0, width: 3 },
  { color: '56, 189, 248', freq: 2.3, speed: -1.7, amp: 0.75, width: 2.5 },
  { color: '129, 140, 248', freq: 3.1, speed: 2.9, amp: 0.55, width: 2 },
  { color: '45, 212, 191', freq: 1.1, speed: -1.2, amp: 0.45, width: 2 },
];

export function HandsFreeOverlay({ state, analyserRef, onCancel }: Props) {
  const active = state === 'recording' || state === 'transcribing';
  const [mounted, setMounted] = useState(false);
  const [visible, setVisible] = useState(false);
  const canvasRef = useRef<HTMLCanvasElement>(null);
  const stateRef = useRef(state);
  stateRef.current = state;

  // Mount, then fade in; fade out, then unmount.
  useEffect(() => {
    if (active) {
      setMounted(true);
      const id = requestAnimationFrame(() => setVisible(true));
      return () => cancelAnimationFrame(id);
    }
    setVisible(false);
    const t = setTimeout(() => setMounted(false), 250);
    return () => clearTimeout(t);
  }, [active]);

  useEffect(() => {
    if (!mounted) return;
    const canvas = canvasRef.current;
    const ctx = canvas?.getContext('2d');
    if (!canvas || !ctx) return;

    const buf = new Float32Array(1024);
    let level = 0;
    let phase = 0;
    let last = performance.now();
    let raf = 0;

    const draw = (now: number) => {
      const dt = Math.min(0.05, (now - last) / 1000);
      last = now;
      const dpr = window.devicePixelRatio || 1;
      const w = canvas.clientWidth;
      const h = canvas.clientHeight;
      if (canvas.width !== Math.round(w * dpr) || canvas.height !== Math.round(h * dpr)) {
        canvas.width = Math.round(w * dpr);
        canvas.height = Math.round(h * dpr);
      }
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
      ctx.clearRect(0, 0, w, h);

      // Target level: live mic RMS while recording, a gentle idle while transcribing.
      let target = 0.06;
      const analyser = analyserRef.current;
      if (stateRef.current === 'recording' && analyser) {
        analyser.getFloatTimeDomainData(buf);
        let s = 0;
        for (let i = 0; i < buf.length; i++) s += buf[i] * buf[i];
        target = Math.min(1, Math.sqrt(s / buf.length) * 7) + 0.08;
      } else if (stateRef.current === 'transcribing') {
        target = 0.12 + 0.06 * Math.sin(now / 180);
      }
      level += (target - level) * (target > level ? 0.35 : 0.08);
      phase += dt * (stateRef.current === 'transcribing' ? 2.2 : 1);

      const mid = h / 2;
      ctx.globalCompositeOperation = 'lighter';
      for (const wv of WAVES) {
        const amp = h * 0.42 * level * wv.amp;
        ctx.beginPath();
        for (let x = 0; x <= w; x += 3) {
          const t = x / w;
          const env = Math.pow(Math.sin(Math.PI * t), 2);
          const y = mid + Math.sin(t * Math.PI * 2 * wv.freq + phase * wv.speed) * amp * env;
          if (x === 0) ctx.moveTo(x, y);
          else ctx.lineTo(x, y);
        }
        ctx.strokeStyle = `rgba(${wv.color}, 0.9)`;
        ctx.lineWidth = wv.width;
        ctx.shadowColor = `rgba(${wv.color}, 0.8)`;
        ctx.shadowBlur = 18;
        ctx.stroke();
      }
      ctx.globalCompositeOperation = 'source-over';
      raf = requestAnimationFrame(draw);
    };
    raf = requestAnimationFrame(draw);
    return () => cancelAnimationFrame(raf);
  }, [mounted, analyserRef]);

  if (!mounted) return null;

  const recording = state === 'recording';
  return createPortal(
    <div
      className="fixed inset-0 z-50 flex flex-col items-center justify-center"
      style={{
        background: 'radial-gradient(ellipse at center, rgba(8, 47, 73, 0.55) 0%, rgba(3, 7, 18, 0.82) 70%)',
        backdropFilter: 'blur(10px)',
        WebkitBackdropFilter: 'blur(10px)',
        opacity: visible ? 1 : 0,
        transition: 'opacity 220ms ease',
      }}
      onClick={recording ? onCancel : undefined}
      role="dialog"
      aria-live="polite"
      aria-label={recording ? 'Listening' : 'Transcribing'}
    >
      <div className="text-2xl font-light tracking-wide" style={{ color: 'rgba(224, 242, 254, 0.95)' }}>
        {recording ? 'Listening…' : 'Transcribing…'}
      </div>
      <canvas ref={canvasRef} className="w-full" style={{ height: 'min(40vh, 280px)', maxWidth: 1100 }} />
      <div className="text-sm" style={{ color: 'rgba(186, 230, 253, 0.6)' }}>
        {recording ? 'Pause to send · tap anywhere to cancel' : 'One moment'}
      </div>
    </div>,
    document.body,
  );
}
