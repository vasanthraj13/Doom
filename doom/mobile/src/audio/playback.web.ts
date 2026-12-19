import { toByteArray } from 'base64-js';

/**
 * Web audio playback:
 * Schedules 24kHz 16-bit mono PCM chunks sequentially on an AudioContext timeline
 * with instant barge-in interruption.
 */
export class MobileAudioPlayback {
  private audioCtx: AudioContext | null = null;
  private nextStartTime = 0;
  private activeSources = new Set<AudioBufferSourceNode>();
  private onDrain?: () => void;
  private drainTimeout: ReturnType<typeof setTimeout> | null = null;

  private getAudioContext(): AudioContext {
    if (!this.audioCtx) {
      const AudioContextClass =
        window.AudioContext ||
        (window as unknown as { webkitAudioContext: typeof AudioContext }).webkitAudioContext;
      this.audioCtx = new AudioContextClass({ sampleRate: 24000 });
    }
    if (this.audioCtx.state === 'suspended') {
      void this.audioCtx.resume().catch(() => {});
    }
    return this.audioCtx;
  }

  setOnDrain(cb?: () => void): void {
    this.onDrain = cb;
  }

  isPlaying(): boolean {
    return this.activeSources.size > 0;
  }

  enqueueBase64Pcm24k(base64Pcm: string): void {
    const bytes = toByteArray(base64Pcm);
    if (bytes.length < 2) return;

    const sampleCount = Math.floor(bytes.length / 2);
    const floatSamples = new Float32Array(sampleCount);
    const view = new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength);

    for (let i = 0; i < sampleCount; i++) {
      floatSamples[i] = view.getInt16(i * 2, true) / 32768;
    }

    const ctx = this.getAudioContext();
    const audioBuffer = ctx.createBuffer(1, sampleCount, 24000);
    audioBuffer.getChannelData(0).set(floatSamples);

    const source = ctx.createBufferNode ? (ctx as any).createBufferNode() : ctx.createBufferSource();
    source.buffer = audioBuffer;
    source.connect(ctx.destination);

    const now = ctx.currentTime;
    const startAt = Math.max(now, this.nextStartTime);
    source.start(startAt);
    this.nextStartTime = startAt + audioBuffer.duration;
    this.activeSources.add(source);

    if (this.drainTimeout) {
      clearTimeout(this.drainTimeout);
      this.drainTimeout = null;
    }

    source.onended = () => {
      this.activeSources.delete(source);
      if (this.activeSources.size === 0) {
        this.nextStartTime = 0;
        this.onDrain?.();
      }
    };
  }

  async interrupt(): Promise<void> {
    if (this.drainTimeout) {
      clearTimeout(this.drainTimeout);
      this.drainTimeout = null;
    }
    for (const source of this.activeSources) {
      try {
        source.stop();
        source.disconnect();
      } catch {
        // ignore already stopped source
      }
    }
    this.activeSources.clear();
    this.nextStartTime = 0;
    this.onDrain?.();
  }
}
