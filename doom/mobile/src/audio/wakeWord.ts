import {
  BuiltInKeyword,
  PorcupineManager,
} from '@picovoice/porcupine-react-native';

/**
 * Porcupine wake-word detector for "Doom" (custom .ppn keyword path or JARVIS built-in fallback).
 * Provide EXPO_PUBLIC_PICOVOICE_ACCESS_KEY and optional custom "doom.ppn" asset in mobile bundle.
 */
export class MobileWakeWordDetector {
  private manager: PorcupineManager | null = null;
  private active = false;

  async start(
    onDetected: () => void,
    onError?: (err: Error) => void,
    customKeywordPath?: string
  ): Promise<boolean> {
    if (this.active) return true;
    const accessKey = process.env.EXPO_PUBLIC_PICOVOICE_ACCESS_KEY || '';
    if (!accessKey) {
      return false;
    }

    try {
      const detectionCallback = () => {
        void this.stop().then(onDetected);
      };
      const errorCallback = (err: Error) => {
        onError?.(err);
      };

      if (customKeywordPath) {
        this.manager = await PorcupineManager.fromKeywordPaths(
          accessKey,
          [customKeywordPath],
          detectionCallback,
          errorCallback,
          undefined,
          [0.65]
        );
      } else {
        this.manager = await PorcupineManager.fromBuiltInKeywords(
          accessKey,
          [BuiltInKeyword.JARVIS],
          detectionCallback,
          errorCallback,
          undefined,
          [0.65]
        );
      }

      await this.manager.start();
      this.active = true;
      return true;
    } catch (err) {
      onError?.(err instanceof Error ? err : new Error(String(err)));
      await this.stop();
      return false;
    }
  }

  async stop(): Promise<void> {
    this.active = false;
    if (this.manager) {
      const mgr = this.manager;
      this.manager = null;
      try {
        await mgr.stop();
        await mgr.delete();
      } catch {
        // ignore cleanup errors
      }
    }
  }
}
