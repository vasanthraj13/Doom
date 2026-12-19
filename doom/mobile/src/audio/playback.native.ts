import { Audio } from 'expo-av';
import { fromByteArray, toByteArray } from 'base64-js';

/**
 * Native (iOS / Android) audio playback:
 * Wraps raw 24kHz mono 16-bit PCM bytes into RIFF/WAV audio buffers
 * and manages queued gapless playback with instant barge-in interruption.
 */
function pcm24kToWavDataUri(pcmChunks: Uint8Array[]): string {
  const totalPcmBytes = pcmChunks.reduce((acc, c) => acc + c.length, 0);
  const wav = new Uint8Array(44 + totalPcmBytes);
  const view = new DataView(wav.buffer);

  const writeAscii = (offset: number, str: string) => {
    for (let i = 0; i < str.length; i++) {
      wav[offset + i] = str.charCodeAt(i);
    }
  };

  writeAscii(0, 'RIFF');
  view.setUint32(4, 36 + totalPcmBytes, true);
  writeAscii(8, 'WAVE');
  writeAscii(12, 'fmt ');
  view.setUint32(16, 16, true); // PCM chunk size
  view.setUint16(20, 1, true); // AudioFormat = PCM
  view.setUint16(22, 1, true); // Mono
  view.setUint32(24, 24000, true); // 24kHz sample rate
  view.setUint32(28, 24000 * 2, true); // ByteRate
  view.setUint16(32, 2, true); // BlockAlign
  view.setUint16(34, 16, true); // BitsPerSample
  writeAscii(36, 'data');
  view.setUint32(40, totalPcmBytes, true);

  let offset = 44;
  for (const chunk of pcmChunks) {
    wav.set(chunk, offset);
    offset += chunk.length;
  }

  return `data:audio/wav;base64,${fromByteArray(wav)}`;
}

export class MobileAudioPlayback {
  private pendingChunks: Uint8Array[] = [];
  private currentSound: Audio.Sound | null = null;
  private playing = false;
  private flushTimer: ReturnType<typeof setTimeout> | null = null;
  private onDrain?: () => void;

  setOnDrain(cb?: () => void): void {
    this.onDrain = cb;
  }

  isPlaying(): boolean {
    return this.playing || this.pendingChunks.length > 0;
  }

  enqueueBase64Pcm24k(base64Pcm: string): void {
    const bytes = toByteArray(base64Pcm);
    if (bytes.length === 0) return;
    this.pendingChunks.push(bytes);

    if (!this.playing && !this.flushTimer) {
      this.flushTimer = setTimeout(() => {
        this.flushTimer = null;
        void this.playNextBatch();
      }, 45);
    }
  }

  private async playNextBatch(): Promise<void> {
    if (this.playing || this.pendingChunks.length === 0) return;
    this.playing = true;
    const batch = this.pendingChunks.splice(0, this.pendingChunks.length);
    const uri = pcm24kToWavDataUri(batch);

    try {
      const { sound } = await Audio.Sound.createAsync(
        { uri },
        { shouldPlay: true, progressUpdateIntervalMillis: 50 }
      );
      this.currentSound = sound;
      sound.setOnPlaybackStatusUpdate((status) => {
        if (!status.isLoaded || status.didJustFinish) {
          void sound.unloadAsync().catch(() => {});
          if (this.currentSound === sound) {
            this.currentSound = null;
          }
          this.playing = false;
          if (this.pendingChunks.length > 0) {
            void this.playNextBatch();
          } else {
            this.onDrain?.();
          }
        }
      });
    } catch {
      this.playing = false;
      this.currentSound = null;
      this.onDrain?.();
    }
  }

  async interrupt(): Promise<void> {
    if (this.flushTimer) {
      clearTimeout(this.flushTimer);
      this.flushTimer = null;
    }
    this.pendingChunks = [];
    this.playing = false;
    if (this.currentSound) {
      const s = this.currentSound;
      this.currentSound = null;
      try {
        await s.stopAsync();
        await s.unloadAsync();
      } catch {
        // ignore stop race
      }
    }
    this.onDrain?.();
  }
}
