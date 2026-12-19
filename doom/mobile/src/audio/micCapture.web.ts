import { fromByteArray } from 'base64-js';

export interface MicCaptureOptions {
  onPcmChunk: (base64Pcm16: string, rms: number) => void;
  isPlaybackActive: () => boolean;
}

/**
 * Web implementation of microphone capture:
 * Uses the Web Audio API and AudioWorklet / ScriptProcessor to capture
 * 16kHz mono 16-bit PCM audio chunks in laptop browsers.
 */
export class MobileMicCapture {
  private running = false;
  private muted = false;
  private audioContext: AudioContext | null = null;
  private mediaStream: MediaStream | null = null;
  private sourceNode: MediaStreamAudioSourceNode | null = null;
  private processorNode: ScriptProcessorNode | null = null;

  async start(options: MicCaptureOptions): Promise<void> {
    if (this.running) return;
    if (typeof window === 'undefined' || !navigator?.mediaDevices) {
      throw new Error('Web Audio API is not available in this environment.');
    }

    const stream = await navigator.mediaDevices.getUserMedia({
      audio: {
        channelCount: 1,
        sampleRate: 16000,
        echoCancellation: true,
        noiseSuppression: true,
        autoGainControl: true,
      },
    });
    this.mediaStream = stream;

    const AudioContextClass =
      window.AudioContext ||
      (window as unknown as { webkitAudioContext: typeof AudioContext }).webkitAudioContext;
    const ctx = new AudioContextClass({ sampleRate: 16000 });
    this.audioContext = ctx;

    if (ctx.state === 'suspended') {
      await ctx.resume().catch(() => {});
    }

    const source = ctx.createMediaStreamSource(stream);
    this.sourceNode = source;

    // Buffer size 2048 at 16kHz gives ~128ms per frame
    const processor = ctx.createScriptProcessor(2048, 1, 1);
    this.processorNode = processor;

    processor.onaudioprocess = (e) => {
      if (!this.running || this.muted) return;
      const input = e.inputBuffer.getChannelData(0);
      const len = input.length;
      if (len === 0) return;

      let sumSq = 0;
      const pcm16 = new Int16Array(len);
      for (let i = 0; i < len; i++) {
        const s = Math.max(-1, Math.min(1, input[i]));
        sumSq += s * s;
        pcm16[i] = s < 0 ? s * 0x8000 : s * 0x7fff;
      }
      const rms = Math.sqrt(sumSq / len);

      if (options.isPlaybackActive() && rms < 0.055) {
        // Echo gate suppression while DOOM is actively speaking
        const silent = fromByteArray(new Uint8Array(len * 2));
        options.onPcmChunk(silent, 0);
        return;
      }

      const bytes = new Uint8Array(pcm16.buffer, pcm16.byteOffset, pcm16.byteLength);
      const b64 = fromByteArray(bytes);
      options.onPcmChunk(b64, rms);
    };

    source.connect(processor);
    processor.connect(ctx.destination);
    this.running = true;
  }

  setMuted(muted: boolean): void {
    this.muted = muted;
  }

  stop(): void {
    if (!this.running) return;
    this.running = false;

    if (this.processorNode) {
      try {
        this.processorNode.disconnect();
        this.processorNode.onaudioprocess = null;
      } catch {
        // ignore disconnect race
      }
      this.processorNode = null;
    }

    if (this.sourceNode) {
      try {
        this.sourceNode.disconnect();
      } catch {
        // ignore
      }
      this.sourceNode = null;
    }

    if (this.mediaStream) {
      try {
        this.mediaStream.getTracks().forEach((t) => t.stop());
      } catch {
        // ignore
      }
      this.mediaStream = null;
    }

    if (this.audioContext) {
      try {
        void this.audioContext.close();
      } catch {
        // ignore
      }
      this.audioContext = null;
    }
  }
}
