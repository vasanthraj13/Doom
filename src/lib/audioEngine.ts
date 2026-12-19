// 16kHz PCM mic capture + 24kHz gapless PCM speaker playback + barge-in support

export function float32ToBase64Pcm16(float32: Float32Array): string {
  const buffer = new ArrayBuffer(float32.length * 2);
  const view = new DataView(buffer);
  for (let i = 0; i < float32.length; i++) {
    const s = Math.max(-1, Math.min(1, float32[i]));
    view.setInt16(i * 2, s < 0 ? s * 0x8000 : s * 0x7fff, true);
  }
  const bytes = new Uint8Array(buffer);
  let binary = '';
  const chunkSize = 0x8000;
  for (let i = 0; i < bytes.length; i += chunkSize) {
    binary += String.fromCharCode(...bytes.subarray(i, i + chunkSize));
  }
  return btoa(binary);
}

export function base64Pcm16ToFloat32(base64: string): Float32Array {
  const binary = atob(base64);
  const len = binary.length;
  const bytes = new Uint8Array(len);
  for (let i = 0; i < len; i++) {
    bytes[i] = binary.charCodeAt(i);
  }
  const view = new DataView(bytes.buffer);
  const samples = new Float32Array(Math.floor(len / 2));
  for (let i = 0; i < samples.length; i++) {
    samples[i] = view.getInt16(i * 2, true) / 32768;
  }
  return samples;
}

export function playAlertChime() {
  try {
    const ctx = new AudioContext();
    const now = ctx.currentTime;
    const freqs = [587.33, 880];
    freqs.forEach((f, idx) => {
      const osc = ctx.createOscillator();
      const gain = ctx.createGain();
      osc.type = 'sine';
      osc.frequency.setValueAtTime(f, now + idx * 0.14);
      gain.gain.setValueAtTime(0.001, now + idx * 0.14);
      gain.gain.exponentialRampToValueAtTime(0.18, now + idx * 0.14 + 0.03);
      gain.gain.exponentialRampToValueAtTime(0.001, now + idx * 0.14 + 0.35);
      osc.connect(gain);
      gain.connect(ctx.destination);
      osc.start(now + idx * 0.14);
      osc.stop(now + idx * 0.14 + 0.36);
    });
    setTimeout(() => {
      void ctx.close();
    }, 1000);
  } catch (err) {
    console.error('[AudioEngine] playAlertChime failed:', err);
  }
}

let audioOutputUnlocked = false;
let sharedOutputCtx: AudioContext | null = null;
let sharedOutputAnalyser: AnalyserNode | null = null;

function getOrCreateSharedOutputContext(): AudioContext | null {
  if (typeof window === 'undefined') return null;
  const Ctx = window.AudioContext;
  if (!Ctx) return null;
  if (!sharedOutputCtx || sharedOutputCtx.state === 'closed') {
    try {
      sharedOutputCtx = new Ctx({
        sampleRate: 24000,
        latencyHint: 'interactive',
      });
    } catch (err) {
      console.error('[AudioEngine] 24kHz AudioContext fallback to default rate:', err);
      sharedOutputCtx = new Ctx({ latencyHint: 'interactive' });
    }
    sharedOutputAnalyser = null;
  }
  return sharedOutputCtx;
}

async function resumeWithTimeout(ctx: AudioContext, timeoutMs = 120): Promise<void> {
  if (ctx.state !== 'suspended') return;
  try {
    await Promise.race([
      ctx.resume(),
      new Promise<void>((resolve) => window.setTimeout(resolve, timeoutMs)),
    ]);
  } catch (err) {
    console.error('[AudioEngine] AudioContext.resume failed:', err);
  }
}

export function prewarmAudioOutput(): AudioContext | null {
  if (typeof window === 'undefined') return null;
  try {
    const ctx = getOrCreateSharedOutputContext();
    if (!ctx) return null;
    if (ctx.state === 'suspended') {
      void ctx
        .resume()
        .then(() => {
          console.log('[AudioEngine] prewarmAudioOutput AudioContext state after resume:', ctx.state, 'sampleRate:', ctx.sampleRate);
        })
        .catch((err) => {
          console.error('[AudioEngine] prewarmAudioOutput resume failed:', err);
        });
    } else {
      console.log('[AudioEngine] prewarmAudioOutput AudioContext state:', ctx.state, 'sampleRate:', ctx.sampleRate);
    }
    if (!audioOutputUnlocked) {
      const buf = ctx.createBuffer(1, 1, ctx.sampleRate || 24000);
      const src = ctx.createBufferSource();
      src.buffer = buf;
      src.connect(ctx.destination);
      src.start(0);
      audioOutputUnlocked = true;
    }
    return ctx;
  } catch (err) {
    console.error('[AudioEngine] prewarmAudioOutput failed:', err);
    return null;
  }
}

export function playActivationChime() {
  try {
    const ctx = getOrCreateSharedOutputContext();
    if (!ctx) return;
    if (ctx.state === 'suspended') {
      void ctx.resume().catch((err) => {
        console.error('[AudioEngine] playActivationChime resume failed:', err);
      });
    }
    const now = ctx.currentTime;
    const freqs = [523.25, 783.99];
    freqs.forEach((f, idx) => {
      const osc = ctx.createOscillator();
      const gain = ctx.createGain();
      osc.type = 'triangle';
      osc.frequency.setValueAtTime(f, now + idx * 0.045);
      gain.gain.setValueAtTime(0.001, now + idx * 0.045);
      gain.gain.exponentialRampToValueAtTime(0.09, now + idx * 0.045 + 0.015);
      gain.gain.exponentialRampToValueAtTime(0.001, now + idx * 0.045 + 0.08);
      osc.connect(gain);
      gain.connect(ctx.destination);
      osc.start(now + idx * 0.045);
      osc.stop(now + idx * 0.045 + 0.09);
    });
  } catch (err) {
    console.error('[AudioEngine] playActivationChime failed:', err);
  }
}

function resampleFloat32(
  input: Float32Array,
  fromRate: number,
  toRate: number
): Float32Array {
  if (fromRate === toRate || input.length === 0) return input;
  const ratio = fromRate / toRate;
  const outLength = Math.max(1, Math.round(input.length / ratio));
  const output = new Float32Array(outLength);

  // Downsampling needs an anti-alias low-pass first. Plain point/linear
  // sampling at 48kHz -> 16kHz folds 16-24kHz energy back into the speech
  // band, which makes sibilants and consonants harder for the ASR to hear.
  // A short centred moving average is cheap, click-free at chunk edges
  // (clamped borders), and removes most of that aliasing.
  const source =
    toRate < fromRate
      ? (() => {
          const width = Math.max(1, Math.round(ratio));
          const smoothed = new Float32Array(input.length);
          const left = Math.floor(width / 2);
          for (let i = 0; i < input.length; i++) {
            let sum = 0;
            for (let k = 0; k < width; k++) {
              const idx = Math.min(
                input.length - 1,
                Math.max(0, i + k - left)
              );
              sum += input[idx];
            }
            smoothed[i] = sum / width;
          }
          return smoothed;
        })()
      : input;

  for (let i = 0; i < outLength; i++) {
    const pos = i * ratio;
    const idx = Math.floor(pos);
    const frac = pos - idx;
    const s0 = source[Math.min(idx, source.length - 1)];
    const s1 = source[Math.min(idx + 1, source.length - 1)];
    output[i] = s0 + (s1 - s0) * frac;
  }
  return output;
}

export class LiveAudioEngine {
  private inputCtx: AudioContext | null = null;
  private outputCtx: AudioContext | null = null;
  private mediaStream: MediaStream | null = null;
  private processor: ScriptProcessorNode | null = null;
  private zeroGain: GainNode | null = null;
  private sourceNode: MediaStreamAudioSourceNode | null = null;
  private highPass: BiquadFilterNode | null = null;
  private outputAnalyser: AnalyserNode | null = null;
  private nextStartTime = 0;
  private activeSources: Set<AudioBufferSourceNode> = new Set();
  private muted = false;
  private aborted = false;
  private inputLevel = 0;
  private outputLevel = 0;
  private onPlaybackDrain?: () => void;
  private onOutputSuspendedChange?: (suspended: boolean) => void;
  private muteGreetingNoiseUntil = 0;
  private lastOutputEndAt = 0;
  private silentBase64Cache = new Map<number, string>();
  private playbackChunkCount = 0;
  private playbackChunksInSec = 0;
  private playbackSamplesInSec = 0;
  private playbackSummaryTimer: number | null = null;

  setOnPlaybackDrain(cb: (() => void) | undefined) {
    this.onPlaybackDrain = cb;
  }

  setOnOutputSuspendedChange(cb: ((suspended: boolean) => void) | undefined) {
    this.onOutputSuspendedChange = cb;
  }

  async resumeOutput(): Promise<boolean> {
    if (!this.outputCtx) return false;
    try {
      if (this.outputCtx.state === 'suspended') {
        await resumeWithTimeout(this.outputCtx, 250);
      }
      const unlocked = this.outputCtx.state === 'running';
      this.onOutputSuspendedChange?.(!unlocked);
      return unlocked;
    } catch (err) {
      console.error('[AudioEngine] resumeOutput failed:', err);
      return false;
    }
  }

  suppressQuietInputDuringGreeting(durationMs = 450) {
    this.muteGreetingNoiseUntil = performance.now() + durationMs;
  }

  isPlayingOutput(): boolean {
    return this.activeSources.size > 0;
  }

  private getSilentBase64(sampleCount: number): string {
    let cached = this.silentBase64Cache.get(sampleCount);
    if (!cached) {
      cached = float32ToBase64Pcm16(new Float32Array(sampleCount));
      this.silentBase64Cache.set(sampleCount, cached);
    }
    return cached;
  }

  async startCapture(onAudioChunk: (base64Pcm16: string) => void): Promise<void> {
    this.aborted = false;
    this.playbackChunkCount = 0;
    this.playbackChunksInSec = 0;
    this.playbackSamplesInSec = 0;
    if (this.playbackSummaryTimer !== null) {
      window.clearInterval(this.playbackSummaryTimer);
    }
    this.playbackSummaryTimer = window.setInterval(() => {
      if (this.playbackChunksInSec > 0) {
        console.log(
          `[AudioEngine] Playback summary (1s): chunks=${this.playbackChunksInSec}, samples=${this.playbackSamplesInSec}, totalChunks=${this.playbackChunkCount}, nextStartTime=${this.nextStartTime.toFixed(3)}s, ctxState=${this.outputCtx?.state ?? 'none'}`
        );
        this.playbackChunksInSec = 0;
        this.playbackSamplesInSec = 0;
      }
    }, 1000);

    // Native sample rate on inputCtx preserves hardware AEC and avoids silent mic drivers
    this.inputCtx = new AudioContext({ latencyHint: 'interactive' });
    this.outputCtx =
      getOrCreateSharedOutputContext() ||
      new AudioContext({ latencyHint: 'interactive' });
    console.log('[AudioEngine] AudioContext created - inputCtx:', this.inputCtx.state, 'rate=' + this.inputCtx.sampleRate, 'outputCtx:', this.outputCtx.state, 'rate=' + this.outputCtx.sampleRate);

    // Non-blocking resume so hands-free wake word ("Doom") never deadlocks waiting on a click gesture
    await Promise.all([
      resumeWithTimeout(this.inputCtx, 120),
      resumeWithTimeout(this.outputCtx, 120),
    ]);
    console.log('[AudioEngine] AudioContext states after resume - inputCtx:', this.inputCtx.state, 'outputCtx:', this.outputCtx.state);
    if (this.inputCtx.state === 'suspended' || this.outputCtx.state === 'suspended') {
      console.warn('[AudioEngine] AudioContext remains suspended after resume!', {
        inputState: this.inputCtx.state,
        outputState: this.outputCtx.state,
      });
    }

    if (!sharedOutputAnalyser || sharedOutputAnalyser.context !== this.outputCtx) {
      sharedOutputAnalyser = this.outputCtx.createAnalyser();
      sharedOutputAnalyser.fftSize = 256;
      sharedOutputAnalyser.connect(this.outputCtx.destination);
    }
    this.outputAnalyser = sharedOutputAnalyser;
    this.onOutputSuspendedChange?.(this.outputCtx.state === 'suspended');

    const audioConstraints: MediaTrackConstraints & {
      voiceIsolation?: boolean;
    } = {
      channelCount: 1,
      echoCancellation: true,
      noiseSuppression: true,
      autoGainControl: true,
      // Chrome 124+: separates the primary speaker from nearby voices/TV
      // audio. Unknown constraints are ignored by other browsers.
      voiceIsolation: true,
    };
    const stream = await navigator.mediaDevices.getUserMedia({
      audio: audioConstraints,
    });

    const track = stream.getAudioTracks()[0];
    const settings = track ? track.getSettings() : {};
    console.log('[AudioEngine] getUserMedia succeeded:', {
      label: track?.label || 'unknown',
      sampleRate: settings.sampleRate ?? this.inputCtx.sampleRate,
      channelCount: settings.channelCount ?? 1,
      downsampleVia: this.inputCtx.sampleRate !== 16000 ? 'resampleFloat32(' + this.inputCtx.sampleRate + ' -> 16000)' : 'native-16000',
    });

    if (this.aborted) {
      stream.getTracks().forEach((t) => t.stop());
      return;
    }

    this.mediaStream = stream;

    await Promise.all([
      resumeWithTimeout(this.inputCtx, 120),
      resumeWithTimeout(this.outputCtx, 120),
    ]);
    this.onOutputSuspendedChange?.(this.outputCtx.state === 'suspended');

    const actualRate = this.inputCtx.sampleRate;
    const bufferSize = actualRate >= 32000 ? 2048 : 1024;
    this.sourceNode = this.inputCtx.createMediaStreamSource(this.mediaStream);
    // Remove DC offset, desk thumps, fan rumble and other sub-80Hz energy
    // that the ASR cannot use but that can still trip its VAD.
    this.highPass = this.inputCtx.createBiquadFilter();
    this.highPass.type = 'highpass';
    this.highPass.frequency.value = 80;
    this.highPass.Q.value = 0.707;
    this.processor = this.inputCtx.createScriptProcessor(bufferSize, 1, 1);
    this.zeroGain = this.inputCtx.createGain();
    this.zeroGain.gain.value = 0;

    this.processor.onaudioprocess = (event) => {
      if (this.aborted) return;
      const out = event.outputBuffer.getChannelData(0);
      out.fill(0);

      const rawChannel = event.inputBuffer.getChannelData(0);
      let sumSq = 0;
      for (let i = 0; i < rawChannel.length; i++) {
        sumSq += rawChannel[i] * rawChannel[i];
      }
      const rms = Math.sqrt(sumSq / rawChannel.length);
      this.inputLevel = this.muted ? 0 : Math.min(1, rms * 5.5);

      if (!this.muted) {
        const resampled = resampleFloat32(rawChannel, actualRate, 16000);
        const nowPerf = performance.now();
        const isEchoSuppressionActive =
          this.isPlayingOutput() ||
          nowPerf < this.lastOutputEndAt + 240 ||
          nowPerf < this.muteGreetingNoiseUntil;

        // Suppress speaker bleed / faint ambient noise while DOOM speaks so it doesn't interrupt itself
        if (isEchoSuppressionActive && rms < 0.055) {
          onAudioChunk(this.getSilentBase64(resampled.length));
          return;
        }
        const b64 = float32ToBase64Pcm16(resampled);
        onAudioChunk(b64);
      }
    };

    this.sourceNode.connect(this.highPass);
    this.highPass.connect(this.processor);
    this.processor.connect(this.zeroGain);
    this.zeroGain.connect(this.inputCtx.destination);
  }

  enqueueOutputChunk(base64Pcm16: string) {
    if (
      this.aborted ||
      !this.outputCtx ||
      this.outputCtx.state === 'closed' ||
      !this.outputAnalyser
    ) {
      return;
    }
    if (this.outputCtx.state === 'suspended') {
      void this.outputCtx
        .resume()
        .then(() => {
          this.onOutputSuspendedChange?.(
            this.outputCtx ? this.outputCtx.state === 'suspended' : false
          );
        })
        .catch((err) => {
          console.error('[AudioEngine] enqueueOutputChunk resume failed:', err);
          this.onOutputSuspendedChange?.(true);
        });
      if (this.outputCtx.state === 'suspended') {
        this.onOutputSuspendedChange?.(true);
      }
    } else {
      this.onOutputSuspendedChange?.(false);
    }
    const samples = base64Pcm16ToFloat32(base64Pcm16);
    if (samples.length === 0) return;

    const audioBuffer = this.outputCtx.createBuffer(1, samples.length, 24000);
    audioBuffer.getChannelData(0).set(samples);

    const source = this.outputCtx.createBufferSource();
    source.buffer = audioBuffer;
    source.connect(this.outputAnalyser);

    const now = this.outputCtx.currentTime;
    const startAt = Math.max(now + 0.015, this.nextStartTime);
    this.nextStartTime = startAt + audioBuffer.duration;
    this.playbackChunkCount += 1;
    this.playbackChunksInSec += 1;
    this.playbackSamplesInSec += samples.length;

    if (this.playbackChunkCount === 1) {
      console.log(
        `[AudioEngine] First audio chunk received: samples=${samples.length} @ 24000Hz`
      );
    }

    this.activeSources.add(source);
    source.onended = () => {
      this.activeSources.delete(source);
      if (this.activeSources.size === 0) {
        this.lastOutputEndAt = performance.now();
        this.onPlaybackDrain?.();
      }
    };
    source.start(startAt);
    if (this.playbackChunkCount === 1) {
      console.log(
        `[AudioEngine] First playback source started: startAt=${startAt.toFixed(3)}s, nextStartTime=${this.nextStartTime.toFixed(3)}s, ctxState=${this.outputCtx.state}`
      );
    }
  }

  interruptOutput() {
    const count = this.activeSources.size;
    for (const src of this.activeSources) {
      try {
        src.onended = null;
        src.stop();
      } catch (err) {
        console.error('[AudioEngine] interruptOutput source.stop error:', err);
      }
    }
    this.activeSources.clear();
    this.lastOutputEndAt = performance.now();
    if (this.outputCtx) {
      this.nextStartTime = this.outputCtx.currentTime;
    }
    this.outputLevel = 0;
    console.log(`[AudioEngine] interruptOutput: stopped ${count} sources, reset nextStartTime=${this.nextStartTime.toFixed(3)}s`);
  }

  setMuted(muted: boolean) {
    this.muted = muted;
    if (muted) this.inputLevel = 0;
  }

  getLevels(): { input: number; output: number } {
    if (this.outputAnalyser && this.activeSources.size > 0) {
      const bins = new Uint8Array(this.outputAnalyser.frequencyBinCount);
      this.outputAnalyser.getByteTimeDomainData(bins);
      let sum = 0;
      for (let i = 0; i < bins.length; i++) {
        const norm = (bins[i] - 128) / 128;
        sum += norm * norm;
      }
      this.outputLevel = Math.min(1, Math.sqrt(sum / bins.length) * 4.5);
    } else {
      this.outputLevel *= 0.85;
    }
    return { input: this.inputLevel, output: this.outputLevel };
  }

  async stop() {
    this.aborted = true;
    if (this.playbackSummaryTimer !== null) {
      window.clearInterval(this.playbackSummaryTimer);
      this.playbackSummaryTimer = null;
    }
    this.playbackChunksInSec = 0;
    this.playbackSamplesInSec = 0;
    this.onPlaybackDrain = undefined;
    this.onOutputSuspendedChange = undefined;
    this.interruptOutput();
    if (this.processor) {
      this.processor.disconnect();
      this.processor.onaudioprocess = null;
      this.processor = null;
    }
    if (this.zeroGain) {
      this.zeroGain.disconnect();
      this.zeroGain = null;
    }
    if (this.sourceNode) {
      this.sourceNode.disconnect();
      this.sourceNode = null;
    }
    if (this.highPass) {
      this.highPass.disconnect();
      this.highPass = null;
    }
    if (this.mediaStream) {
      this.mediaStream.getTracks().forEach((t) => t.stop());
      this.mediaStream = null;
    }
    if (this.inputCtx) {
      await this.inputCtx.close();
      this.inputCtx = null;
    }
    if (this.outputCtx) {
      if (this.outputCtx !== sharedOutputCtx) {
        await this.outputCtx.close();
      }
      this.outputCtx = null;
    }
    this.outputAnalyser = null;
    this.inputLevel = 0;
    this.outputLevel = 0;
    this.nextStartTime = 0;
  }
}
