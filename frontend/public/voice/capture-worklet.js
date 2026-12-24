// Runs on the browser's audio thread during a test call. It turns the microphone into 16-bit
// samples and hands them to the page one frame (512 samples, 32 ms at 16 kHz) at a time.
// It is a file of its own, not inline code, because the dashboard's security policy only runs
// scripts served by the dashboard itself.
const FRAME_SAMPLES = 512;

class Capture extends AudioWorkletProcessor {
  constructor() {
    super();
    this.buffer = new Int16Array(FRAME_SAMPLES);
    this.used = 0;
  }

  process(inputs) {
    const input = inputs[0] && inputs[0][0];
    if (!input) return true;
    for (let i = 0; i < input.length; i++) {
      const sample = Math.max(-1, Math.min(1, input[i]));
      this.buffer[this.used++] = sample < 0 ? sample * 32768 : sample * 32767;
      if (this.used === this.buffer.length) {
        this.port.postMessage(this.buffer.slice().buffer);
        this.used = 0;
      }
    }
    return true;
  }
}

registerProcessor("capture", Capture);
