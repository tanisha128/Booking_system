import { useEffect, useRef } from "react";

import { motionAllowed, strugglingFrames } from "../lib/motion";

/**
 * The hero's moving background: a 3D field of dots shaped into hills on both sides of a
 * valley, with a golden path pulsing down the middle, like a call finding its way to a booking.
 * It is drawn live on a canvas instead of playing a video file, so it loops without a seam,
 * stays sharp on any screen and costs no download. It follows the pointer a little, stops
 * when off screen or in a background tab, and is a still picture when motion is turned down.
 */

const CREAM: [number, number, number] = [222, 232, 214];
const GOLD: [number, number, number] = [246, 205, 112];

/** 0 at `a`, 1 at `b`, smooth in between. */
function smooth(a: number, b: number, x: number): number {
  const t = Math.min(1, Math.max(0, (x - a) / (b - a)));
  return t * t * (3 - 2 * t);
}

/** Where the golden path crosses depth `z`: a slow zigzag. */
function pathX(z: number, t: number): number {
  return (
    0.1 * Math.sin(z * 1.7 + t * 0.35) + 0.05 * Math.sin(z * 4.3 - t * 0.2)
  );
}

function height(x: number, z: number, t: number): number {
  const side = Math.abs(x - pathX(z, t));
  const hills = 0.08 + 2.3 * smooth(0.14, 1.6, side);
  const shape =
    0.55 * Math.sin(x * 2.6 + z * 0.55 + t * 0.18) +
    0.35 * Math.sin(z * 1.25 - t * 0.32 + x * 1.3) +
    0.22 * Math.sin(x * 6.3 - z * 1.9 + t * 0.5) +
    0.12 * Math.sin(x * 11.0 + z * 3.7);
  return hills * (0.55 + 0.45 * shape);
}

/** How loud the receptionist's voice is right now, 0 to 1, while the demo greeting plays. */
export interface VoiceLevel {
  current: number;
}

export function Terrain({
  className,
  voice,
}: {
  className?: string;
  voice?: VoiceLevel;
}) {
  const canvasRef = useRef<HTMLCanvasElement>(null);

  useEffect(() => {
    const canvas = canvasRef.current;
    const context = canvas?.getContext("2d");
    if (!canvas || !context) return;

    let still = !motionAllowed();
    const struggling = strugglingFrames();
    let width = 0;
    let heightPx = 0;
    let cols = 0;
    let rows = 0;
    let frame = 0;
    let visible = true;
    let time = 4;
    let loud = 0; // the voice level, eased so the hills swell rather than jitter
    let last = performance.now();
    let drawn = 0;
    const pointer = { x: 0, y: 0, eased: 0, easedY: 0 };

    function resize() {
      if (!canvas || !context) return;
      const ratio = Math.min(window.devicePixelRatio || 1, 1.5);
      width = canvas.clientWidth;
      heightPx = canvas.clientHeight;
      canvas.width = Math.round(width * ratio);
      canvas.height = Math.round(heightPx * ratio);
      context.setTransform(ratio, 0, 0, ratio, 0, 0);
      const small = width < 700;
      cols = small ? 90 : 132;
      rows = small ? 54 : 68;
    }

    // Dots are grouped by colour and brightness and each group is drawn in one go:
    // far fewer canvas state changes than styling every dot on its own.
    const LEVELS = 14;
    const groups = {
      cream: Array.from({ length: LEVELS }, () => [] as number[]),
      gold: Array.from({ length: LEVELS }, () => [] as number[]),
      halo: Array.from({ length: LEVELS }, () => [] as number[]),
    };

    function put(
      group: number[][],
      alpha: number,
      x: number,
      y: number,
      size: number,
    ) {
      const level = Math.min(
        LEVELS - 1,
        Math.floor(Math.min(1, alpha) * LEVELS),
      );
      group[level]?.push(x - size / 2, y - size / 2, size);
    }

    function flush(
      group: number[][],
      [r, g, b]: [number, number, number],
      scale: number,
    ) {
      if (!context) return;
      group.forEach((rects, level) => {
        if (rects.length === 0) return;
        context.fillStyle = `rgba(${r},${g},${b},${(((level + 0.5) / LEVELS) * scale).toFixed(3)})`;
        context.beginPath();
        for (let i = 0; i < rects.length; i += 3) {
          const size = rects[i + 2] ?? 1;
          context.rect(rects[i] ?? 0, rects[i + 1] ?? 0, size, size);
        }
        context.fill();
        rects.length = 0;
      });
    }

    function draw() {
      if (!context) return;
      context.clearRect(0, 0, width, heightPx);
      const focal = Math.max(width, heightPx * 1.4) * 0.62;
      const horizon = heightPx * 0.36 + pointer.easedY * 18;
      const camX = pointer.eased * 0.22;
      const camY = 1.0;
      const near = 0.9;
      const far = 11;

      // Far to near, so nearer dots are drawn over farther ones.
      for (let r = rows - 1; r >= 0; r--) {
        const depth = r / (rows - 1);
        const z = near + (far - near) * depth * depth;
        const fade = (1 - smooth(0.6, 1, depth)) * smooth(0, 0.05, depth);
        // Only as wide as the camera sees at this depth, so every dot lands on screen.
        const spread =
          0.86 * z * (width / Math.max(width, heightPx * 1.4)) + 0.25;
        const centre = pathX(z, time);
        for (let c = 0; c < cols; c++) {
          const x = (c / (cols - 1) - 0.5) * 2 * spread;
          // The voice lifts the hills in waves that roll out from the path.
          const swell =
            1 + loud * 0.6 * (0.55 + 0.45 * Math.sin(z * 2.2 - time * 7));
          const y = height(x, z, time) * swell;
          const sx = width / 2 + ((x - camX) / z) * focal;
          if (sx < -4 || sx > width + 4) continue;
          const sy = horizon + ((camY - y) / z) * focal;
          if (sy < -4 || sy > heightPx + 4) continue;

          const off = Math.abs(x - centre);
          const onPath = 1 - smooth(0.03, 0.12 + z * 0.02, off);
          // Light running along the path toward the viewer.
          const pulse = 0.55 + 0.45 * Math.sin(z * 3.2 + time * 2.6);
          const lit = Math.min(1, onPath * pulse * (1 + loud * 1.4));
          const ridge = smooth(0.2, 1.8, y);
          const alpha = fade * (0.3 + 0.6 * ridge + 0.8 * lit);
          if (alpha < 0.02) continue;

          const size =
            Math.max(0.9, (2.8 / z) * (1 + lit * 1.6)) *
            (width < 700 ? 1.15 : 1);
          put(lit > 0.08 ? groups.gold : groups.cream, alpha, sx, sy, size);
          // A soft halo makes the path glow.
          if (lit > 0.35) put(groups.halo, alpha, sx, sy, size * 3.2);
        }
      }
      flush(groups.halo, GOLD, 0.16);
      flush(groups.cream, CREAM, 1);
      flush(groups.gold, GOLD, 1);
    }

    function tick(now: number) {
      if (struggling((now - last) / 1000)) {
        // This computer cannot keep up: the hills stay as they are.
        still = true;
        frame = 0;
        return;
      }
      const dt = Math.min(0.05, (now - last) / 1000);
      last = now;
      time += dt;
      loud += ((voice?.current ?? 0) - loud) * 0.18;
      pointer.eased += (pointer.x - pointer.eased) * 0.04;
      pointer.easedY += (pointer.y - pointer.easedY) * 0.04;
      // At most 30 frames a second: the hills move slowly, and it halves the work.
      if (now - drawn >= 1000 / 30 - 2) {
        drawn = now;
        draw();
      }
      frame = visible && !document.hidden ? requestAnimationFrame(tick) : 0;
    }

    function start() {
      if (still || frame !== 0 || !visible || document.hidden) return;
      last = performance.now();
      struggling(0);
      frame = requestAnimationFrame(tick);
    }

    function stop() {
      if (frame !== 0) cancelAnimationFrame(frame);
      frame = 0;
    }

    function onPointer(event: PointerEvent) {
      pointer.x = (event.clientX / window.innerWidth - 0.5) * 2;
      pointer.y = (event.clientY / window.innerHeight - 0.5) * 2;
    }

    function onVisibility() {
      if (document.hidden) stop();
      else start();
    }

    resize();
    draw();
    start();

    const resizer =
      typeof ResizeObserver === "function"
        ? new ResizeObserver(() => {
            resize();
            draw();
          })
        : null;
    resizer?.observe(canvas);

    const watcher =
      typeof IntersectionObserver === "function"
        ? new IntersectionObserver(([entry]) => {
            visible = entry?.isIntersecting ?? true;
            if (visible) start();
            else stop();
          })
        : null;
    watcher?.observe(canvas);

    window.addEventListener("pointermove", onPointer, { passive: true });
    document.addEventListener("visibilitychange", onVisibility);
    return () => {
      stop();
      resizer?.disconnect();
      watcher?.disconnect();
      window.removeEventListener("pointermove", onPointer);
      document.removeEventListener("visibilitychange", onVisibility);
    };
  }, [voice]);

  return <canvas ref={canvasRef} className={className} aria-hidden="true" />;
}
