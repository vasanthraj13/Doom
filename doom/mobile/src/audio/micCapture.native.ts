import LiveAudioStream from 'react-native-live-audio-stream';
import { Audio } from 'expo-av';
import { toByteArray, fromByteArray } from 'base64-js';

export interface MicCaptureOptions {
  onPcmChunk: (base64Pcm16: string, rms: number) => void;
  isPlaybackActive: () => boolean;
}

/**
 * Native (Android / iOS) microphone capture:
 * Uses hardware AEC and react-native-live-audio-stream to record
 * 16kHz mono 16-bit PCM audio chunks.
 */
export class MobileMicCapture {
  private running = false;
  private muted = false;
  private subscription: { remove: () => void } | null = null;
  private silentFrameCache = new Map<number, string>();

  async start(options: MicCaptureOptions): Promise<void> {
    if (this.running) return;
    const perm = await Audio.requestPermissionsAsync();
    if (!perm.granted) {
      throw new Error('Microphone permission is required for voice commands.');
    }

    await Audio.setAudioModeAsync({
      allowsRecordingIOS: true,
      playsInSilentModeIOS: true,
      shouldDuckAndroid: true,
      playThroughEarpieceAndroid: false,
    });

    LiveAudioStream.init({
      sampleRate: 16000,
      channels: 1,
      bitsPerSample: 16,
      audioSource: 7, // VOICE_COMMUNICATION (enables hardware AEC on Android)
      bufferSize: 2048,
    });

    this.running = true;
    this.subscription = LiveAudioStream.on('data', (base64Data: string) => {
      if (!this.running || this.muted) return;
      const bytes = toByteArray(base64Data);
      const sampleCount = Math.floor(bytes.length / 2);
      if (sampleCount === 0) return;

      let sumSq = 0;
      const view = new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength);
      for (let i = 0; i < sampleCount; i++) {
        const sample = view.getInt16(i * 2, true) / 32768;
        sumSq += sample * sample;
      }
      const rms = Math.sqrt(sumSq / sampleCount);

      if (options.isPlaybackActive() && rms < 0.055) {
        let silent = this.silentFrameCache.get(bytes.length);
        if (!silent) {
          silent = fromByteArray(new Uint8Array(bytes.length));
          this.silentFrameCache.set(bytes.length, silent);
        }
        options.onPcmChunk(silent, 0);
        return;
      }

      options.onPcmChunk(base64Data, rms);
    });

    LiveAudioStream.start();
  }

  setMuted(muted: boolean): void {
    this.muted = muted;
  }

  stop(): void {
    if (!this.running) return;
    this.running = false;
    try {
      this.subscription?.remove();
      this.subscription = null;
      LiveAudioStream.stop();
    } catch {
      // ignore teardown errors
    }
  }
}
