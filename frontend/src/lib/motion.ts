/** False when the visitor has asked for less motion, or the browser cannot say (tests). */
export function motionAllowed(): boolean {
  return typeof window.matchMedia === "function"
    ? !window.matchMedia("(prefers-reduced-motion: reduce)").matches
    : false;
}

/**
 * Notices when a computer cannot keep up with an animation. Feed it the time between frames,
 * in seconds; it answers true once frames have kept arriving slower than about 12 a second,
 * so the animation can settle into a still picture instead of making the whole browser slow.
 */
export function strugglingFrames(): (seconds: number) => boolean {
  let average = 1 / 60;
  let elapsed = 0;
  return (seconds) => {
    elapsed += seconds;
    average += (Math.min(seconds, 0.5) - average) * 0.1;
    return elapsed > 3 && average > 1 / 12;
  };
}
