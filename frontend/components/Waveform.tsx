"use client";
import { useEffect, useRef } from "react";

/**
 * Live audio waveform. Two overlaid traces — the caller in accent, the agent in
 * emerald — so you can see who holds the floor, and watch the agent's trace cut out
 * the instant you interrupt it.
 *
 * Rendered on canvas rather than as DOM bars: this repaints every animation frame,
 * and 48 animated DOM nodes would thrash layout.
 */
export function Waveform({
  mic,
  agent,
  active,
  bars = 48,
}: {
  mic: number;
  agent: number;
  active: boolean;
  bars?: number;
}) {
  const ref = useRef<HTMLCanvasElement>(null);
  const history = useRef<{ mic: number; agent: number }[]>([]);
  const levels = useRef({ mic, agent });
  levels.current = { mic, agent };

  useEffect(() => {
    const canvas = ref.current;
    if (!canvas) return;
    const ctx = canvas.getContext("2d");
    if (!ctx) return;

    let raf = 0;
    const draw = () => {
      const dpr = window.devicePixelRatio || 1;
      const w = canvas.clientWidth;
      const h = canvas.clientHeight;
      if (canvas.width !== w * dpr || canvas.height !== h * dpr) {
        canvas.width = w * dpr;
        canvas.height = h * dpr;
      }
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
      ctx.clearRect(0, 0, w, h);

      history.current.push({ ...levels.current });
      if (history.current.length > bars) history.current.shift();

      const slot = w / bars;
      const bw = Math.max(2, slot * 0.55);
      history.current.forEach((lv, i) => {
        const x = i * slot + (slot - bw) / 2;
        const speaking = lv.agent > lv.mic;
        const level = Math.max(lv.mic, lv.agent);
        const bh = Math.max(2, level * (h - 6));
        ctx.fillStyle = !active
          ? "rgba(107,114,128,0.35)"
          : speaking
            ? `rgba(52,211,153,${0.35 + level * 0.65})`   // agent — emerald
            : `rgba(129,140,248,${0.35 + level * 0.65})`; // caller — indigo
        const y = (h - bh) / 2;
        ctx.beginPath();
        ctx.roundRect(x, y, bw, bh, bw / 2);
        ctx.fill();
      });

      raf = requestAnimationFrame(draw);
    };
    raf = requestAnimationFrame(draw);
    return () => cancelAnimationFrame(raf);
  }, [active, bars]);

  return <canvas ref={ref} className="h-12 w-full" aria-hidden />;
}
