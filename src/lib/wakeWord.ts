// Continuous browser SpeechRecognition wake-word detector for "Doom" / "Hey Doom" / "Jarvis"
// Note: never requests or holds a MediaStream / getUserMedia microphone track.
export const ENABLE_WAKE_WORD = true;

interface BrowserSpeechRecognitionAlternative {
  transcript: string;
  confidence: number;
}

interface BrowserSpeechRecognitionResult {
  isFinal: boolean;
  length: number;
  [index: number]: BrowserSpeechRecognitionAlternative;
}

interface BrowserSpeechRecognitionEvent {
  resultIndex: number;
  results: {
    length: number;
    [index: number]: BrowserSpeechRecognitionResult;
  };
}

interface BrowserSpeechRecognitionErrorEvent {
  error: string;
  message?: string;
}

interface BrowserSpeechRecognition {
  continuous: boolean;
  interimResults: boolean;
  lang: string;
  maxAlternatives: number;
  /** Chrome 138+: run recognition on-device instead of uploading audio. */
  processLocally?: boolean;
  onresult: ((ev: BrowserSpeechRecognitionEvent) => void) | null;
  onerror: ((ev: BrowserSpeechRecognitionErrorEvent) => void) | null;
  onend: (() => void) | null;
  start: () => void;
  stop: () => void;
  abort: () => void;
}

type SpeechRecognitionCtor = new () => BrowserSpeechRecognition;

function getSpeechRecognitionCtor(): SpeechRecognitionCtor | null {
  if (typeof window === 'undefined') return null;
  const win = window as unknown as {
    SpeechRecognition?: SpeechRecognitionCtor;
    webkitSpeechRecognition?: SpeechRecognitionCtor;
  };
  return win.SpeechRecognition || win.webkitSpeechRecognition || null;
}

export function isWakeWordSupported(): boolean {
  if (!ENABLE_WAKE_WORD) return false;
  return getSpeechRecognitionCtor() !== null;
}

// Match "Doom" (and common SpeechRecognition phonetic variants), "Jarvis", or "Are you there?"
// Bare short words like "do", "du" or "dom" are intentionally NOT standalone
// wake words: they trigger on ordinary sentences ("do you know..."). They are
// still accepted when preceded by an explicit wake prefix ("hey do").
const WAKE_WORD_REGEX =
  /\b(?:(?:hey|hi|ok|okay|hello|yo|call)\s+(?:doom|doome|dume|dum|dhum|dhoom|dooms|doomb|dome|dom|du|due|do|boom|room|zoom|tom|jarvis)|(?:doom|doome|dhoom|dooms|doomb|dome|jarvis))(?:'s)?\b[,.:!?]*/i;
const PRESENCE_CHECK_REGEX = /^(?:hey\s+doom[,.:!?]*\s*)?(?:are\s+)?you\s+there[?.!]*$/i;

export function extractWakeCommand(transcript: string): {
  matched: boolean;
  commandText: string;
} {
  const cleaned = transcript.replace(/\s+/g, ' ').trim();
  if (!cleaned) return { matched: false, commandText: '' };

  if (PRESENCE_CHECK_REGEX.test(cleaned)) {
    return { matched: true, commandText: '' };
  }

  const match = WAKE_WORD_REGEX.exec(cleaned);
  if (!match) {
    return { matched: false, commandText: '' };
  }

  const trailing = cleaned
    .slice(match.index + match[0].length)
    .replace(/^[\s,.:;!?-]+/, '')
    .trim();

  if (PRESENCE_CHECK_REGEX.test(trailing)) {
    return { matched: true, commandText: '' };
  }

  return {
    matched: true,
    commandText: trailing,
  };
}

export class WakeWordListener {
  private recognition: BrowserSpeechRecognition | null = null;
  private active = false;
  private triggered = false;
  private restartTimer: number | null = null;
  private commandDebounceTimer: number | null = null;
  private maxWaitTimer: number | null = null;
  private pendingTrailingCommand = '';
  private consecutiveNetworkErrors = 0;
  private localRecognition = true;

  isRunning(): boolean {
    return this.active;
  }

  start(
    onWake: (commandText: string) => void,
    onBlocked?: (reason: string) => void
  ): boolean {
    if (!ENABLE_WAKE_WORD) return false;
    const Ctor = getSpeechRecognitionCtor();
    if (!Ctor) return false;
    if (this.active) return true;

    this.active = true;
    this.triggered = false;
    this.pendingTrailingCommand = '';
    this.consecutiveNetworkErrors = 0;
    this.localRecognition = true;

    const spawn = () => {
      if (!this.active || this.triggered) return;
      try {
        const rec = new Ctor();
        rec.continuous = true;
        rec.interimResults = true;
        rec.lang = 'en-IN';
        rec.maxAlternatives = 3;
        if (this.localRecognition && 'processLocally' in rec) {
          // Keep wake-word audio on-device when Chrome has the language pack.
          // If it is unavailable, the error handler falls back to cloud STT.
          rec.processLocally = true;
        }

        rec.onresult = (ev) => {
          if (!this.active || this.triggered) return;
          this.consecutiveNetworkErrors = 0;

          for (let i = ev.resultIndex; i < ev.results.length; i++) {
            const res = ev.results[i];
            for (let alt = 0; alt < res.length; alt++) {
              const phrase = res[alt]?.transcript || '';
              const parsed = extractWakeCommand(phrase);
              if (parsed.matched) {
                if (parsed.commandText) {
                  this.pendingTrailingCommand = parsed.commandText;
                }
                if (res.isFinal) {
                  const cmd = this.pendingTrailingCommand || parsed.commandText;
                  this.fireWake(onWake, cmd);
                  return;
                }

                // Trigger rapidly on bare "Doom" (180ms) or allow 520ms for trailing command words
                if (this.commandDebounceTimer !== null) {
                  window.clearTimeout(this.commandDebounceTimer);
                }
                const delayMs = this.pendingTrailingCommand ? 520 : 180;
                this.commandDebounceTimer = window.setTimeout(() => {
                  this.commandDebounceTimer = null;
                  if (this.active && !this.triggered) {
                    this.fireWake(onWake, this.pendingTrailingCommand);
                  }
                }, delayMs);

                if (this.maxWaitTimer === null) {
                  this.maxWaitTimer = window.setTimeout(() => {
                    this.maxWaitTimer = null;
                    if (this.active && !this.triggered) {
                      this.fireWake(onWake, this.pendingTrailingCommand);
                    }
                  }, 1800);
                }
                return;
              }
            }
          }
        };

        rec.onerror = (ev) => {
          if (!this.active) return;
          if (
            this.localRecognition &&
            (ev.error === 'language-not-supported' ||
              ev.error === 'phrases-not-supported')
          ) {
            // On-device model is missing. Retry in cloud mode instead of
            // disabling the wake word entirely.
            this.localRecognition = false;
            this.consecutiveNetworkErrors = 0;
            console.warn(
              '[WakeWord] On-device speech model unavailable; falling back to browser cloud recognition.'
            );
            return;
          }
          if (
            ev.error === 'network' ||
            ev.error === 'not-allowed' ||
            ev.error === 'service-not-allowed' ||
            ev.error === 'audio-capture' ||
            ev.error === 'aborted'
          ) {
            this.consecutiveNetworkErrors += 1;
            console.warn(`[WakeWord] SpeechRecognition error (${ev.error}), attempt ${this.consecutiveNetworkErrors}/3.`);
            if (this.consecutiveNetworkErrors >= 3) {
              this.stop();
              onBlocked?.('unavailable');
            }
          }
        };

        rec.onend = () => {
          this.recognition = null;
          if (this.active && !this.triggered) {
            const backoffMs =
              this.consecutiveNetworkErrors > 0 ? 1500 : 250;
            this.restartTimer = window.setTimeout(() => {
              this.restartTimer = null;
              spawn();
            }, backoffMs);
          }
        };

        this.recognition = rec;
        rec.start();
      } catch {
        this.stop();
        onBlocked?.('start-failed');
      }
    };

    spawn();
    return true;
  }

  private fireWake(onWake: (commandText: string) => void, commandText: string) {
    if (this.triggered) return;
    this.triggered = true;
    this.stop();
    onWake(commandText);
  }

  stop() {
    this.active = false;
    if (this.restartTimer !== null) {
      window.clearTimeout(this.restartTimer);
      this.restartTimer = null;
    }
    if (this.commandDebounceTimer !== null) {
      window.clearTimeout(this.commandDebounceTimer);
      this.commandDebounceTimer = null;
    }
    if (this.maxWaitTimer !== null) {
      window.clearTimeout(this.maxWaitTimer);
      this.maxWaitTimer = null;
    }
    if (this.recognition) {
      const rec = this.recognition;
      this.recognition = null;
      rec.onresult = null;
      rec.onerror = null;
      rec.onend = null;
      try {
        rec.abort();
      } catch {
        try {
          rec.stop();
        } catch {
          // already stopped
        }
      }
    }
  }
}
