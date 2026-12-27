/* Audio worklet: the microphone as 16-bit mono sound at 16 kHz, in 40 ms pieces, whatever rate the computer uses. */
class AgentMic extends AudioWorkletProcessor {
  constructor() {
    super();
    this.step = sampleRate / 16000;
    this.sum = 0; this.count = 0; this.next = this.step;
    this.seen = 0;
    this.out = new Int16Array(640);
    this.filled = 0;
  }

  process(inputs) {
    const mic = inputs[0] && inputs[0][0];
    if (!mic) return true;
    for (let i = 0; i < mic.length; i++) {               // average the samples that make up one output sample
      this.sum += mic[i]; this.count++; this.seen++;
      if (this.seen < this.next) continue;
      const v = Math.max(-1, Math.min(1, this.sum / this.count));
      this.out[this.filled++] = v < 0 ? v * 32768 : v * 32767;
      this.sum = 0; this.count = 0; this.next += this.step;
      if (this.filled === this.out.length) {
        this.port.postMessage(this.out.buffer, [this.out.buffer]);
        this.out = new Int16Array(640);
        this.filled = 0;
      }
    }
    return true;
  }
}
registerProcessor("agent-mic", AgentMic);
