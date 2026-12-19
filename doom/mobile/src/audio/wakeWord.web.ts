/**
 * Web wake-word detector:
 * Uses Web SpeechRecognition if available to detect "Doom" / "Hey Doom",
 * otherwise falls back cleanly to Push-to-Talk mode without throwing or blocking.
 */
export class MobileWakeWordDetector {
  private recognition: any = null;
  private active = false;

  async start(
    onDetected: () => void,
    onError?: (err: Error) => void,
    _customKeywordPath?: string
  ): Promise<boolean> {
    if (this.active) return true;

    if (typeof window === 'undefined') {
      return false;
    }

    const SpeechRec =
      (window as any).SpeechRecognition || (window as any).webkitSpeechRecognition;

    if (!SpeechRec) {
      // SpeechRecognition not supported in this browser; push-to-talk mode active
      return false;
    }

    try {
      const rec = new SpeechRec();
      rec.continuous = true;
      rec.interimResults = true;
      rec.lang = 'en-US';

      rec.onresult = (event: any) => {
        for (let i = event.resultIndex; i < event.results.length; i++) {
          const transcript = event.results[i][0]?.transcript?.toLowerCase() || '';
          if (
            transcript.includes('doom') ||
            transcript.includes('hey doom') ||
            transcript.includes('ok doom')
          ) {
            void this.stop().then(onDetected);
            return;
          }
        }
      };

      rec.onerror = (ev: any) => {
        if (ev.error !== 'no-speech' && ev.error !== 'aborted') {
          onError?.(new Error(`Web wake word recognition error: ${ev.error}`));
        }
      };

      rec.onend = () => {
        if (this.active) {
          try {
            rec.start();
          } catch {
            // ignore restart race
          }
        }
      };

      rec.start();
      this.recognition = rec;
      this.active = true;
      return true;
    } catch (err) {
      onError?.(err instanceof Error ? err : new Error(String(err)));
      return false;
    }
  }

  async stop(): Promise<void> {
    this.active = false;
    if (this.recognition) {
      try {
        this.recognition.abort();
      } catch {
        // ignore abort race
      }
      this.recognition = null;
    }
  }
}
