declare const AudioWorkletProcessor: { new(): { port: MessagePort } };
declare function registerProcessor(name: string, processor: unknown): void;

class Capture extends AudioWorkletProcessor {
  private samples = new Int16Array(1024);
  private offset = 0;

  process(inputs: Float32Array[][]) {
    const input = inputs[0]?.[0];
    if (input) {
      for (const sample of input) {
        this.samples[this.offset++] = Math.max(-1, Math.min(1, sample)) * 32767;
        if (this.offset === this.samples.length) {
          this.port.postMessage(this.samples.buffer, [this.samples.buffer]);
          this.samples = new Int16Array(1024);
          this.offset = 0;
        }
      }
    }
    return true;
  }
}

registerProcessor('voice-capture', Capture);
