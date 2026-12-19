/**
 * @license
 * SPDX-License-Identifier: Apache-2.0
 */

import { useCallback, useEffect, useRef, useState } from 'react';
import type { User } from 'firebase/auth';
import {
  Brain,
  Camera,
  ChevronDown,
  ChevronUp,
  Ear,
  EarOff,
  LogOut,
  Mic,
  MicOff,
  PhoneOff,
  RotateCcw,
  Send,
  ShieldCheck,
  Sparkles,
  Trash2,
  X,
} from 'lucide-react';
import {
  ConfirmActionModal,
  type PendingConfirmation,
} from './components/ConfirmActionModal';
import { GoogleSignInButton } from './components/GoogleSignInButton';
import { ThreeVoiceViewport } from './components/ThreeVoiceViewport';
import {
  LiveAudioEngine,
  playActivationChime,
  prewarmAudioOutput,
} from './lib/audioEngine';
import {
  isWakeWordSupported,
  WakeWordListener,
} from './lib/wakeWord';
import {
  detectDeviceType,
  enqueueDeviceCommand,
  getClientTimeContext,
  requestAlertNotificationPermission,
  subscribeQueuedDeviceCommands,
  subscribeSavedContacts,
  upsertSavedContact,
} from './lib/deviceBridge';
import {
  ensureUserProfile,
  formatAuthError,
  getAccessToken,
  getFirebaseIdToken,
  googleSignIn,
  initAuth,
  logout,
  updateUserPreferences,
} from './lib/firebase';
import {
  deleteUserMemoryDoc,
  subscribeUserMemories,
  upsertUserMemory,
} from './lib/memoryStore';
import type {
  ActiveAgent,
  AssistantStatus,
  DeviceDispatchPayload,
  MemoryItem,
  SavedContact,
  ThinkingMode,
  VoiceName,
} from './types';

const VOICES: VoiceName[] = ['Zephyr', 'Puck', 'Charon', 'Kore', 'Fenrir'];

const STATUS_LABEL: Record<AssistantStatus, string> = {
  idle: 'Standby',
  connecting: 'Calling DOOM...',
  listening: 'Listening · 16kHz PCM',
  thinking: 'Thinking',
  speaking: 'Speaking · 24kHz Audio',
  error: 'Connection Error',
};

const AGENT_LABEL: Record<ActiveAgent, string> = {
  orchestrator: 'Orchestrator',
  workspace_agent: 'Workspace Agent',
  research_agent: 'Research Agent',
  memory_agent: 'Memory Agent',
  device_commands: 'Device Commands',
};

const STATUS_DOT_COLOR: Record<AssistantStatus, string> = {
  idle: 'bg-emerald-400',
  connecting: 'bg-lime-300',
  listening: 'bg-emerald-300',
  thinking: 'bg-green-400',
  speaking: 'bg-emerald-200',
  error: 'bg-red-400',
};

export function getBackendWsUrl(): string {
  const custom = (import.meta as any).env?.VITE_BACKEND_WS_URL;
  if (custom) return custom;
  if (typeof window !== 'undefined') {
    const protocol = window.location.protocol === 'https:' ? 'wss:' : 'ws:';
    // Always prefer the page's own origin. In development Vite proxies /ws to
    // FastAPI on port 8000 (see vite.config.ts), and in production the FastAPI
    // process serves /ws/live on the same origin. Hard-coding :8000 here breaks
    // TLS/hosted deployments and bypasses the proxy.
    return `${protocol}//${window.location.host}/ws/live`;
  }
  return 'ws://127.0.0.1:8000/ws/live';
}

export function describeMicrophoneError(err: unknown): string {
  if (typeof DOMException !== 'undefined' && err instanceof DOMException) {
    switch (err.name) {
      case 'NotAllowedError':
      case 'SecurityError':
        return 'Microphone permission was denied. Click the lock icon in the address bar, allow microphone access, then tap Call DOOM again.';
      case 'NotFoundError':
      case 'DevicesNotFoundError':
        return 'No microphone was found. Connect a microphone or headset and try again.';
      case 'NotReadableError':
      case 'TrackStartError':
        return 'The microphone is busy in another app. Close other recording apps and try again.';
      case 'OverconstrainedError':
        return 'The selected microphone does not support the required audio settings. Try a different input device.';
      default:
        return `Microphone access failed (${err.name}). Check your browser permissions and try again.`;
    }
  }
  return err instanceof Error ? err.message : 'Microphone access failed.';
}

export function connectAndAwaitReady(
  wsUrl: string,
  initPayload: Record<string, unknown>,
  onMessage: (msg: any) => void,
  onClose: (ev: CloseEvent) => void,
  onError: (err: Event) => void,
  timeoutMs = 30000,
  onSocketCreated?: (ws: WebSocket) => void
): Promise<WebSocket> {
  return new Promise((resolve, reject) => {
    let settled = false;
    const ws = new WebSocket(wsUrl);
    onSocketCreated?.(ws);

    const timer = setTimeout(() => {
      if (!settled) {
        settled = true;
        try {
          ws.close(4008, 'Session ready timeout');
        } catch (closeErr) {
          console.error('[DOOM WS] Failed to close WebSocket on timeout:', closeErr);
        }
        reject(
          new Error(
            `Timed out waiting for session_ready from ${wsUrl} within ${timeoutMs / 1000}s. Check the backend logs and Gemini Live connectivity and configuration.`
          )
        );
      }
    }, timeoutMs);

    ws.onopen = () => {
      console.log('[DOOM WS] WebSocket opened:', wsUrl);
      ws.send(JSON.stringify(initPayload));
      console.log(
        '[DOOM WS] init frame sent:',
        JSON.stringify({
          type: initPayload.type,
          deviceType: initPayload.deviceType,
          voiceName: initPayload.voiceName,
          timezone: initPayload.timezone,
          hasInitialPrompt: Boolean(initPayload.initialPrompt),
        })
      );
    };

    ws.onmessage = (event) => {
      try {
        const msg = JSON.parse(event.data as string);
        if (msg.type === 'session_ready') {
          console.log('[DOOM WS] session_ready received:', msg);
          if (!settled) {
            settled = true;
            clearTimeout(timer);
            resolve(ws);
          }
        } else if (msg.type === 'error' && !settled) {
          settled = true;
          clearTimeout(timer);
          reject(new Error(msg.message || 'Server error during session initialization.'));
        }
        onMessage(msg);
      } catch (err) {
        console.error('[DOOM WS] Failed to parse incoming WebSocket frame:', err);
      }
    };

    ws.onerror = (err) => {
      console.error('[DOOM WS] WebSocket error event:', err);
      if (!settled) {
        settled = true;
        clearTimeout(timer);
        reject(
          new Error(
            `Failed to connect to ${wsUrl}. Ensure Python FastAPI backend is running on 0.0.0.0:8000.`
          )
        );
      }
      onError(err);
    };

    ws.onclose = (ev) => {
      if (!settled) {
        settled = true;
        clearTimeout(timer);
        reject(
          new Error(
            ev.reason || `WebSocket closed before session_ready (code ${ev.code}).`
          )
        );
      }
      onClose(ev);
    };
  });
}

export default function App() {
  const [user, setUser] = useState<User | null>(null);
  const [authReady, setAuthReady] = useState(false);
  const [authBusy, setAuthBusy] = useState(false);
  const [authError, setAuthError] = useState<{
    message: string;
    suggestNewTab: boolean;
  } | null>(null);

  const [status, setStatus] = useState<AssistantStatus>('idle');
  const [muted, setMuted] = useState(false);
  const [voiceName, setVoiceName] = useState<VoiceName>('Kore');
  const [thinkingMode, setThinkingMode] = useState<ThinkingMode>('standard');
  const [dockCollapsed, setDockCollapsed] = useState(false);
  const [resetCamSignal, setResetCamSignal] = useState(0);

  const [liveError, setLiveError] = useState<string | null>(null);
  const [userCaption, setUserCaption] = useState('');
  const [assistantCaption, setAssistantCaption] = useState('');
  const [textInput, setTextInput] = useState('');
  const [hasWorkspaceToken, setHasWorkspaceToken] = useState<boolean>(false);
  const [pendingAction, setPendingAction] =
    useState<PendingConfirmation | null>(null);
  const [micMeter, setMicMeter] = useState(0);
  const wakeSupported = isWakeWordSupported();
  const [wakeEnabled, setWakeEnabled] = useState<boolean>(wakeSupported);
  const [wakeArmed, setWakeArmed] = useState(false);
  const [audioSuspended, setAudioSuspended] = useState(false);
  const [activeAgent, setActiveAgent] = useState<ActiveAgent>('orchestrator');
  const [memories, setMemories] = useState<MemoryItem[]>([]);
  const [memoryDrawerOpen, setMemoryDrawerOpen] = useState(false);
  const [memoryQuery, setMemoryQuery] = useState('');

  const wsRef = useRef<WebSocket | null>(null);
  const engineRef = useRef<LiveAudioEngine | null>(null);
  const wakeListenerRef = useRef<WakeWordListener | null>(null);
  const startVoiceSessionRef = useRef<
    (initialPrompt?: string, fromWake?: boolean) => Promise<void>
  >(async () => {});
  const stopVoiceSessionRef = useRef<() => Promise<void>>(async () => {});
  const initSentRef = useRef(false);
  const sessionReadyRef = useRef(false);
  const userBufRef = useRef('');
  const assistantBufRef = useRef('');
  const contactsRef = useRef<SavedContact[]>([]);
  const memoriesRef = useRef<MemoryItem[]>([]);
  const deviceTypeRef = useRef(detectDeviceType());
  const audioStatsIntervalRef = useRef<number | null>(null);

  const isInIframe =
    typeof window !== 'undefined' && window.self !== window.top;

  useEffect(() => {
    const unsub = initAuth((authUser) => {
      setUser(authUser);
      setAuthReady(true);
      setHasWorkspaceToken(Boolean(getAccessToken()));
      if (authUser) {
        void ensureUserProfile(authUser)
          .then((profile) => {
            setVoiceName(profile.voicePreference);
            setThinkingMode(profile.thinkingMode);
          })
          .catch((err) => {
            console.error('[DOOM Auth] Failed to sync user profile:', err);
          });
      }
    });
    return () => unsub();
  }, []);

  // Surface offline/online changes instead of letting a dropped socket look
  // like a silent failure.
  useEffect(() => {
    const handleOffline = () => {
      setLiveError(
        'You are offline. DOOM needs an internet connection for live voice. Reconnect, then tap Call DOOM again.'
      );
    };
    const handleOnline = () => {
      setLiveError((prev) =>
        prev && prev.startsWith('You are offline') ? null : prev
      );
    };
    window.addEventListener('offline', handleOffline);
    window.addEventListener('online', handleOnline);
    return () => {
      window.removeEventListener('offline', handleOffline);
      window.removeEventListener('online', handleOnline);
    };
  }, []);

  // Subscribe to saved contacts, long-term memories & queued cross-device commands for this user
  useEffect(() => {
    if (!user) {
      contactsRef.current = [];
      memoriesRef.current = [];
      setMemories([]);
      setMemoryDrawerOpen(false);
      return;
    }

    const unsubContacts = subscribeSavedContacts(user.uid, (items) => {
      contactsRef.current = items;
      if (
        sessionReadyRef.current &&
        wsRef.current &&
        wsRef.current.readyState === WebSocket.OPEN
      ) {
        wsRef.current.send(
          JSON.stringify({
            type: 'contacts_sync',
            contacts: items.slice(0, 200).map((c) => ({
              id: c.id,
              name: c.name,
              ...(c.phone ? { phone: c.phone } : {}),
              ...(c.email ? { email: c.email } : {}),
              source: c.source,
            })),
          })
        );
      }
    });

    const unsubMemories = subscribeUserMemories(user.uid, (items) => {
      memoriesRef.current = items;
      setMemories(items);
      if (
        sessionReadyRef.current &&
        wsRef.current &&
        wsRef.current.readyState === WebSocket.OPEN
      ) {
        wsRef.current.send(
          JSON.stringify({
            type: 'memories_sync',
            memories: items.slice(0, 150).map((m) => ({
              id: m.id,
              title: m.title,
              content: m.content,
              category: m.category,
              source: m.source,
            })),
          })
        );
      }
    });

    const unsubCommands = subscribeQueuedDeviceCommands(
      user.uid,
      deviceTypeRef.current,
      (setting, value) => {
        if (setting === 'mute_mic') {
          setMuted(true);
          engineRef.current?.setMuted(true);
        } else if (setting === 'unmute_mic') {
          setMuted(false);
          engineRef.current?.setMuted(false);
        } else if (setting === 'reset_view') {
          setResetCamSignal((n) => n + 1);
        } else if (setting === 'focus_mode') {
          const turnOff = /\boff\b|\bdisable\b|\bshow\b/i.test(value);
          setDockCollapsed(!turnOff);
        }
      }
    );

    return () => {
      unsubContacts();
      unsubMemories();
      unsubCommands();
    };
  }, [user]);

  const stopVoiceSession = useCallback(async () => {
    if (audioStatsIntervalRef.current !== null) {
      window.clearInterval(audioStatsIntervalRef.current);
      audioStatsIntervalRef.current = null;
    }
    initSentRef.current = false;
    sessionReadyRef.current = false;
    setAudioSuspended(false);
    setActiveAgent('orchestrator');
    if (wsRef.current) {
      wsRef.current.close();
      wsRef.current = null;
    }
    if (engineRef.current) {
      await engineRef.current.stop();
      engineRef.current = null;
    }
    setStatus('idle');
    setMuted(false);
    setMicMeter(0);
    userBufRef.current = '';
    assistantBufRef.current = '';
  }, []);

  useEffect(() => {
    return () => {
      if (audioStatsIntervalRef.current !== null) {
        window.clearInterval(audioStatsIntervalRef.current);
        audioStatsIntervalRef.current = null;
      }
      initSentRef.current = false;
      sessionReadyRef.current = false;
      wakeListenerRef.current?.stop();
      if (wsRef.current) wsRef.current.close();
      if (engineRef.current) void engineRef.current.stop();
    };
  }, []);

  // Prewarm Web Audio on any user gesture so wake-word voice replies are never autoplay-muted
  useEffect(() => {
    const unlock = () => {
      prewarmAudioOutput();
      void engineRef.current?.resumeOutput();
    };
    window.addEventListener('pointerdown', unlock, { passive: true });
    window.addEventListener('keydown', unlock, { passive: true });
    return () => {
      window.removeEventListener('pointerdown', unlock);
      window.removeEventListener('keydown', unlock);
    };
  }, []);

  // Hands-free "Doom" / "Hey Doom" wake-word listener while signed in and idle
  useEffect(() => {
    if (!user || !wakeSupported || !wakeEnabled || status !== 'idle') {
      wakeListenerRef.current?.stop();
      setWakeArmed(false);
      return;
    }

    if (!wakeListenerRef.current) {
      wakeListenerRef.current = new WakeWordListener();
    }
    const listener = wakeListenerRef.current;

    const armTimer = window.setTimeout(() => {
      const started = listener.start(
        (commandText) => {
          setWakeArmed(false);
          prewarmAudioOutput();
          playActivationChime();
          void startVoiceSessionRef.current(commandText || undefined, true);
        },
        (reason) => {
          setWakeArmed(false);
          setWakeEnabled(false);
          if (reason === 'unavailable') {
            console.warn('[DOOM] Wake word unavailable — use Call DOOM button.');
          }
        }
      );
      setWakeArmed(started);
    }, 180);

    return () => {
      window.clearTimeout(armTimer);
      listener.stop();
      setWakeArmed(false);
    };
  }, [user, wakeSupported, wakeEnabled, status]);

  // Keyboard shortcuts: H = toggle HUD dock, R = reset 3D camera
  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      const target = e.target as HTMLElement | null;
      if (
        target &&
        (target.tagName === 'INPUT' ||
          target.tagName === 'TEXTAREA' ||
          target.tagName === 'SELECT')
      ) {
        return;
      }
      if (e.key === 'h' || e.key === 'H') {
        setDockCollapsed((prev) => !prev);
      } else if (e.key === 'r' || e.key === 'R') {
        setResetCamSignal((n) => n + 1);
      } else if (e.code === 'Space') {
        e.preventDefault();
        if (wsRef.current && wsRef.current.readyState === WebSocket.OPEN) {
          void stopVoiceSessionRef.current();
        } else {
          void startVoiceSessionRef.current();
        }
      }
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, []);

  const handleSignIn = async () => {
    prewarmAudioOutput();
    setAuthError(null);
    setAuthBusy(true);
    try {
      const { user: signedUser, accessToken } = await googleSignIn();
      setUser(signedUser);
      setHasWorkspaceToken(Boolean(accessToken));
      if (
        accessToken &&
        wsRef.current &&
        wsRef.current.readyState === WebSocket.OPEN
      ) {
        wsRef.current.send(
          JSON.stringify({ type: 'workspace_token', workspaceToken: accessToken })
        );
      }
      try {
        const profile = await ensureUserProfile(signedUser);
        setVoiceName(profile.voicePreference);
        setThinkingMode(profile.thinkingMode);
      } catch (profileErr) {
        console.error('[DOOM Auth] ensureUserProfile failed:', profileErr);
      }
    } catch (err) {
      console.error('[DOOM Auth] handleSignIn failed:', err);
      setAuthError(formatAuthError(err));
    } finally {
      setAuthBusy(false);
    }
  };

  const handleConnectWorkspace = async () => {
    setLiveError(null);
    try {
      const { accessToken } = await googleSignIn();
      setHasWorkspaceToken(Boolean(accessToken));
      if (
        accessToken &&
        wsRef.current &&
        wsRef.current.readyState === WebSocket.OPEN
      ) {
        wsRef.current.send(
          JSON.stringify({ type: 'workspace_token', workspaceToken: accessToken })
        );
      }
    } catch (err) {
      console.error('[DOOM Auth] handleConnectWorkspace failed:', err);
      setLiveError(formatAuthError(err).message);
    }
  };

  const handleSignOut = async () => {
    await stopVoiceSession();
    await logout();
    setUser(null);
    setHasWorkspaceToken(false);
    setPendingAction(null);
    setUserCaption('');
    setAssistantCaption('');
    setLiveError(null);
  };

  const startVoiceSession = async (
    initialPrompt?: string,
    fromWake = false
  ) => {
    if (!user || status === 'connecting') return;
    if (typeof navigator !== 'undefined' && navigator.onLine === false) {
      setLiveError(
        'You are offline. Connect to the internet, then tap Call DOOM again.'
      );
      setStatus('error');
      return;
    }
    console.log('[DOOM] Click received -> startVoiceSession (fromWake=' + fromWake + ')');
    const prewarmCtx = prewarmAudioOutput();
    if (prewarmCtx && prewarmCtx.state === 'suspended') {
      console.warn('[DOOM] Output AudioContext is suspended right after click prewarm');
    }
    wakeListenerRef.current?.stop();
    setWakeArmed(false);
    setLiveError(null);
    setAudioSuspended(false);
    setUserCaption(initialPrompt ? initialPrompt : fromWake ? 'Doom' : '');
    setAssistantCaption('');
    userBufRef.current = '';
    assistantBufRef.current = '';
    initSentRef.current = false;
    sessionReadyRef.current = false;
    setStatus('connecting');

    if (fromWake) {
      // Allow Chrome WebSpeech teardown + short chime to complete before opening getUserMedia
      await new Promise((resolve) => window.setTimeout(resolve, 130));
    }

    const engine = new LiveAudioEngine();
    engineRef.current = engine;
    engine.setOnOutputSuspendedChange((suspended) => {
      setAudioSuspended(suspended);
    });

    let framesSentTotal = 0;
    let bytesSentTotal = 0;
    let framesSentInterval = 0;
    let bytesSentInterval = 0;
    const rxTypeCounts: Record<string, number> = {};

    if (audioStatsIntervalRef.current !== null) {
      window.clearInterval(audioStatsIntervalRef.current);
    }
    audioStatsIntervalRef.current = window.setInterval(() => {
      if (sessionReadyRef.current) {
        console.log('[DOOM WS] Audio frames sent (1s):', {
          framesInLastSec: framesSentInterval,
          bytesInLastSec: bytesSentInterval,
          totalFrames: framesSentTotal,
          totalBytes: bytesSentTotal,
        });
      }
      framesSentInterval = 0;
      bytesSentInterval = 0;
    }, 1000);

    // 1. Acquire microphone & Firebase ID token in parallel for minimal call-connect latency
    let idToken: string | null = null;
    try {
      const [, token] = await Promise.all([
        engine.startCapture((b64) => {
          const activeWs = wsRef.current;
          if (
            sessionReadyRef.current &&
            activeWs &&
            activeWs.readyState === WebSocket.OPEN
          ) {
            activeWs.send(JSON.stringify({ type: 'audio', audio: b64 }));
            const approxBytes = Math.floor((b64.length * 3) / 4);
            framesSentTotal += 1;
            bytesSentTotal += approxBytes;
            framesSentInterval += 1;
            bytesSentInterval += approxBytes;
          }
        }),
        getFirebaseIdToken(),
      ]);
      idToken = token;
    } catch (micErr) {
      console.error('[DOOM] Microphone access / startCapture failed:', micErr);
      if (audioStatsIntervalRef.current !== null) {
        window.clearInterval(audioStatsIntervalRef.current);
        audioStatsIntervalRef.current = null;
      }
      setLiveError(describeMicrophoneError(micErr));
      await engine.stop();
      engineRef.current = null;
      setStatus('error');
      return;
    }

    engine.setOnPlaybackDrain(() => {
      setStatus((prev) => (prev === 'speaking' ? 'listening' : prev));
    });

    void requestAlertNotificationPermission();

    // 2. Open WebSocket bridge to DOOM Python FastAPI backend
    try {
      const activeToken = (await getFirebaseIdToken()) || idToken;
      if (!activeToken) {
        throw new Error('Authentication session expired. Please sign in again.');
      }
      const workspaceToken = getAccessToken();
      const { timezone, utcOffsetMinutes } = getClientTimeContext();

      const initPayload: Record<string, unknown> = {
        type: 'init',
        idToken: activeToken,
        workspaceToken,
        voiceName,
        thinkingMode,
        deviceType: deviceTypeRef.current,
        timezone,
        utcOffsetMinutes,
        contacts: contactsRef.current.slice(0, 200).map((c) => ({
          id: c.id,
          name: c.name,
          ...(c.phone ? { phone: c.phone } : {}),
          ...(c.email ? { email: c.email } : {}),
          source: c.source,
        })),
        memories: memoriesRef.current.slice(0, 150).map((m) => ({
          id: m.id,
          title: m.title,
          content: m.content,
          category: m.category,
          source: m.source,
        })),
      };

      const backendUrl = getBackendWsUrl();
      // Capture the socket as soon as it is created. The message handlers run
      // while connectAndAwaitReady() is still awaiting session_ready, so they
      // must not reference the `ws` const below (that would throw a
      // "Cannot access 'ws' before initialization" TDZ error and drop the
      // greeting, leaving the session silent).
      let activeSocket: WebSocket | null = null;
      const ws = await connectAndAwaitReady(
        backendUrl,
        initPayload,
        (msg: {
          type: string;
          data?: string;
          audio?: string;
          text?: string;
          status?: string;
          message?: string;
          code?: number;
          reason?: string;
          callId?: string;
          toolName?: string;
          summary?: string;
          details?: Record<string, string>;
          command?: DeviceDispatchPayload;
          contact?: SavedContact;
          memory?: MemoryItem;
          memoryId?: string;
          agent?: ActiveAgent;
        }) => {
          if (!activeSocket || wsRef.current !== activeSocket) return;

          const rxType = String(msg?.type || 'unknown');
          rxTypeCounts[rxType] = (rxTypeCounts[rxType] || 0) + 1;
          if (rxType !== 'audio') {
            console.log(`[DOOM WS] RX type=${rxType} count=${rxTypeCounts[rxType]}`);
          }

          if (msg.type === 'session_connecting') {
            console.log('[DOOM WS] session_connecting:', msg.message);
            setStatus('connecting');
            if (msg.message) {
              setAssistantCaption(msg.message);
            }
          } else if (msg.type === 'session_ready') {
            sessionReadyRef.current = true;
            setActiveAgent('orchestrator');
            engine.suppressQuietInputDuringGreeting(initialPrompt ? 250 : 350);
            setStatus('listening');
            if (initialPrompt) {
              activeSocket.send(JSON.stringify({ type: 'text', text: initialPrompt }));
              console.log('[DOOM WS] initialPrompt sent after session_ready');
            } else {
              // No proactive greeting text round-trip: the user already hears the
              // wake/click chime and the session is ready to listen immediately.
              // This removes the biggest perceived startup delay.
              console.log('[DOOM WS] session_ready: listening immediately (no greeting round-trip)');
            }
          } else if (msg.type === 'audio' && (msg.audio || msg.data)) {
            setStatus('speaking');
            engine.enqueueOutputChunk(msg.audio || msg.data!);
          } else if (msg.type === 'input_transcript' && msg.text) {
            userBufRef.current += msg.text;
            setUserCaption(userBufRef.current);
          } else if (msg.type === 'output_transcript' && msg.text) {
            assistantBufRef.current += msg.text;
            setAssistantCaption(assistantBufRef.current);
          } else if (msg.type === 'agent_route' && msg.agent) {
            setActiveAgent(msg.agent);
          } else if (msg.type === 'device_dispatch' && msg.command) {
            void enqueueDeviceCommand(user.uid, msg.command).catch((err) => {
              console.error('[DOOM] enqueueDeviceCommand failed:', err);
            });
          } else if (msg.type === 'contact_save' && msg.contact) {
            void upsertSavedContact(user.uid, msg.contact).catch((err) => {
              console.error('[DOOM] upsertSavedContact failed:', err);
            });
          } else if (msg.type === 'memory_save' && msg.memory) {
            void upsertUserMemory(user.uid, msg.memory).catch((err) => {
              console.error('[DOOM] upsertUserMemory failed:', err);
            });
          } else if (msg.type === 'memory_delete' && msg.memoryId) {
            void deleteUserMemoryDoc(user.uid, msg.memoryId).catch((err) => {
              console.error('[DOOM] deleteUserMemoryDoc failed:', err);
            });
          } else if (
            msg.type === 'confirm_action' &&
            msg.callId &&
            msg.toolName &&
            msg.summary
          ) {
            setPendingAction({
              callId: msg.callId,
              toolName: msg.toolName,
              summary: msg.summary,
              details: msg.details || {},
            });
          } else if (msg.type === 'interrupted') {
            assistantBufRef.current = '';
            engine.interruptOutput();
            setStatus('listening');
          } else if (msg.type === 'interaction_status') {
            if (msg.status === 'in_progress') {
              if (!engine.isPlayingOutput()) {
                setStatus('thinking');
              }
            } else if (msg.status === 'idle' && !engine.isPlayingOutput()) {
              setStatus('listening');
            }
          } else if (msg.type === 'turn_complete') {
            userBufRef.current = '';
            assistantBufRef.current = '';
            if (!engine.isPlayingOutput()) {
              setStatus('listening');
            }
          } else if (msg.type === 'session_closed') {
            sessionReadyRef.current = false;
            setPendingAction(null);
            void engine.stop();
            engineRef.current = null;
            wsRef.current = null;
            if (msg.code && msg.code !== 1000) {
              setLiveError(
                msg.reason
                  ? `Voice session closed (code ${msg.code}): ${msg.reason}`
                  : `Voice session closed unexpectedly (code ${msg.code}).`
              );
              setStatus('error');
            } else {
              if (msg.reason) {
                setLiveError(`Session closed: ${msg.reason}`);
              }
              setStatus('idle');
            }
          } else if (msg.type === 'error' && msg.message) {
            sessionReadyRef.current = false;
            setPendingAction(null);
            setLiveError(msg.message);
            setStatus('error');
            void engine.stop();
            engineRef.current = null;
            wsRef.current = null;
            activeSocket?.close();
          } else {
            console.warn('Unrecognized WebSocket message type received:', msg.type);
          }
        },
        (ev) => {
          if (!activeSocket || wsRef.current !== activeSocket) return;
          if (audioStatsIntervalRef.current !== null) {
            window.clearInterval(audioStatsIntervalRef.current);
            audioStatsIntervalRef.current = null;
          }
          const wasReady = sessionReadyRef.current;
          sessionReadyRef.current = false;
          if (engineRef.current) {
            void engineRef.current.stop();
            engineRef.current = null;
          }
          wsRef.current = null;
          if (ev.code !== 1000) {
            setLiveError(
              wasReady
                ? 'Connection to DOOM was lost. Check your internet connection, then tap Call DOOM to reconnect.'
                : ev.reason ||
                    `Live connection closed before setup completed (code ${ev.code}). Check if the Python backend is running.`
            );
            setStatus('error');
          } else {
            setStatus((prev) => (prev === 'error' ? 'error' : 'idle'));
          }
        },
        (wsErr) => {
          if (!activeSocket || wsRef.current !== activeSocket) return;
          console.error('[DOOM WS] Connection error:', wsErr);
          if (audioStatsIntervalRef.current !== null) {
            window.clearInterval(audioStatsIntervalRef.current);
            audioStatsIntervalRef.current = null;
          }
          sessionReadyRef.current = false;
          setLiveError('WebSocket connection error. Check Python backend status on port 8000.');
          setStatus('error');
          void engine.stop();
          engineRef.current = null;
          wsRef.current = null;
        },
        35000,
        (createdWs) => {
          activeSocket = createdWs;
          wsRef.current = createdWs;
          initSentRef.current = true;
        }
      );

      wsRef.current = ws;
      initSentRef.current = true;
      sessionReadyRef.current = true;
      setStatus((prev) => (prev === 'speaking' ? 'speaking' : 'listening'));
    } catch (err) {
      console.error('[DOOM] startVoiceSession error:', err);
      if (audioStatsIntervalRef.current !== null) {
        window.clearInterval(audioStatsIntervalRef.current);
        audioStatsIntervalRef.current = null;
      }
      sessionReadyRef.current = false;
      setLiveError(err instanceof Error ? err.message : String(err));
      await engine.stop();
      engineRef.current = null;
      setStatus('error');
    }
  };

  const handleToggleMute = () => {
    const next = !muted;
    setMuted(next);
    engineRef.current?.setMuted(next);
    if (
      next &&
      sessionReadyRef.current &&
      wsRef.current &&
      wsRef.current.readyState === WebSocket.OPEN
    ) {
      wsRef.current.send(JSON.stringify({ type: 'audio_stream_end' }));
    }
  };

  const handleSendText = (e: React.FormEvent) => {
    e.preventDefault();
    const text = textInput.trim();
    if (
      !text ||
      !sessionReadyRef.current ||
      !wsRef.current ||
      wsRef.current.readyState !== WebSocket.OPEN
    ) {
      return;
    }
    userBufRef.current = '';
    assistantBufRef.current = '';
    wsRef.current.send(JSON.stringify({ type: 'text', text }));
    setUserCaption(text);
    setTextInput('');
  };

  const handleBriefing = () => {
    const prompt = 'Give me my morning briefing with weather, schedule, and unread emails.';
    if (sessionReadyRef.current && wsRef.current && wsRef.current.readyState === WebSocket.OPEN) {
      userBufRef.current = '';
      assistantBufRef.current = '';
      wsRef.current.send(JSON.stringify({ type: 'text', text: prompt }));
      setUserCaption(prompt);
    } else {
      void startVoiceSession(prompt);
    }
  };

  const handleVisionCapture = async () => {
    try {
      const stream = await navigator.mediaDevices.getUserMedia({ video: true });
      const track = stream.getVideoTracks()[0];
      const imageCapture = new (window as any).ImageCapture(track);
      const bitmap = await imageCapture.grabFrame();
      stream.getTracks().forEach((t) => t.stop());

      const canvas = document.createElement('canvas');
      canvas.width = bitmap.width;
      canvas.height = bitmap.height;
      const ctx = canvas.getContext('2d');
      if (!ctx) return;
      ctx.drawImage(bitmap, 0, 0);
      const dataUrl = canvas.toDataURL('image/jpeg', 0.85);
      const base64 = dataUrl.split(',')[1];

      if (base64 && wsRef.current && wsRef.current.readyState === WebSocket.OPEN) {
        wsRef.current.send(JSON.stringify({ type: 'vision_frame', image: base64 }));
        setUserCaption('[Captured camera frame sent to DOOM vision]');
      }
    } catch (visionErr) {
      console.error('[DOOM] handleVisionCapture failed:', visionErr);
      setLiveError('Camera vision capture failed — ensure camera permissions are allowed.');
    }
  };

  const handleChangeVoice = (next: VoiceName) => {
    setVoiceName(next);
    if (user) {
      void updateUserPreferences(user.uid, { voicePreference: next });
    }
  };

  const handleChangeThinkingMode = (next: ThinkingMode) => {
    setThinkingMode(next);
    if (user) {
      void updateUserPreferences(user.uid, { thinkingMode: next });
    }
  };

  const getOrbLevels = useCallback(() => {
    return engineRef.current
      ? engineRef.current.getLevels()
      : { input: 0, output: 0 };
  }, []);

  const isSessionActive =
    status !== 'idle' && status !== 'error';

  useEffect(() => {
    if (!isSessionActive) {
      setMicMeter(0);
      return;
    }
    const timer = window.setInterval(() => {
      const lvl = engineRef.current?.getLevels().input ?? 0;
      setMicMeter(lvl);
    }, 90);
    return () => window.clearInterval(timer);
  }, [isSessionActive]);

  startVoiceSessionRef.current = startVoiceSession;
  stopVoiceSessionRef.current = stopVoiceSession;

  const toggleWakeListening = () => {
    prewarmAudioOutput();
    if (!wakeSupported) return;
    if (wakeEnabled) {
      wakeListenerRef.current?.stop();
      setWakeEnabled(false);
      setWakeArmed(false);
    } else {
      setWakeEnabled(true);
    }
  };

  return (
    <div className="relative h-screen w-screen overflow-hidden bg-[#020805] text-slate-100 select-none">
      {/* Isolated Full-Viewport Three.js Doom Green J.A.R.V.I.S. Hologram Canvas */}
      <div className="absolute inset-0 z-0">
        <ThreeVoiceViewport
          status={status}
          getLevels={getOrbLevels}
          resetSignal={resetCamSignal}
        />
      </div>

      {/* Top Minimal HUD Bar */}
      <header className="pointer-events-none absolute inset-x-0 top-0 z-10 flex items-center justify-between gap-6 px-6 py-4">
        <div className="pointer-events-auto flex items-center gap-4">
          <span className="font-display text-lg font-bold tracking-[0.14em] text-[#22ff88] whitespace-nowrap shrink-0">
            DOOM
          </span>
          {user && (
            <div className="flex items-center gap-2 text-xs font-mono-tabular text-emerald-200/85">
              <span
                className={`h-2 w-2 rounded-full ${STATUS_DOT_COLOR[status]}`}
                aria-hidden="true"
              />
              <span className="whitespace-nowrap">
                {status === 'idle' && wakeArmed
                  ? 'Standby · Say "Doom"'
                  : isSessionActive
                    ? `${STATUS_LABEL[status]} · ${AGENT_LABEL[activeAgent]}`
                    : STATUS_LABEL[status]}
              </span>
            </div>
          )}
        </div>

        {user && (
          <div className="pointer-events-auto flex items-center gap-2.5">
            {!hasWorkspaceToken && (
              <button
                type="button"
                onClick={() => void handleConnectWorkspace()}
                title="Connect Gmail, Calendar, Drive, and Docs for this session"
                className="inline-flex items-center gap-1.5 rounded-md border border-[#16f480]/45 bg-[#05140C]/90 px-3 py-2 text-xs font-medium text-emerald-200 transition-colors hover:border-[#22ff88] hover:bg-emerald-950/80 whitespace-nowrap shrink-0"
              >
                <ShieldCheck className="h-3.5 w-3.5 text-[#16f480]" />
                Connect Workspace
              </button>
            )}
            <button
              type="button"
              onClick={() => setMemoryDrawerOpen((prev) => !prev)}
              title="View and manage DOOM long-term memories"
              className="inline-flex items-center gap-1.5 rounded-md border border-[#16f480]/25 bg-[#040C07]/90 px-3 py-2 text-xs font-medium text-emerald-100/90 transition-colors hover:border-[#22ff88]/60 hover:text-white whitespace-nowrap shrink-0"
            >
              <Brain className="h-3.5 w-3.5 text-[#16f480]" />
              Memory ({memories.length})
            </button>
            <button
              type="button"
              onClick={handleBriefing}
              title="Get daily briefing (weather, meetings, emails)"
              className="inline-flex items-center gap-1.5 rounded-md border border-[#16f480]/25 bg-[#040C07]/90 px-3 py-2 text-xs font-medium text-emerald-100/90 transition-colors hover:border-[#22ff88]/60 hover:text-white whitespace-nowrap shrink-0"
            >
              <Sparkles className="h-3.5 w-3.5 text-[#16f480]" />
              Briefing
            </button>
            <button
              type="button"
              onClick={() => void handleVisionCapture()}
              title="Send live camera frame for vision analysis"
              className="inline-flex items-center gap-1.5 rounded-md border border-[#16f480]/25 bg-[#040C07]/90 px-3 py-2 text-xs font-medium text-emerald-100/90 transition-colors hover:border-[#22ff88]/60 hover:text-white whitespace-nowrap shrink-0"
            >
              <Camera className="h-3.5 w-3.5 text-[#16f480]" />
              Vision
            </button>
            <button
              type="button"
              onClick={() => setResetCamSignal((n) => n + 1)}
              title="Reset 3D camera (R)"
              className="inline-flex items-center gap-1.5 rounded-md border border-[#16f480]/25 bg-[#040C07]/90 px-3 py-2 text-xs font-medium text-emerald-100/90 transition-colors hover:border-[#22ff88]/60 hover:text-white whitespace-nowrap shrink-0"
            >
              <RotateCcw className="h-3.5 w-3.5 text-[#16f480]" />
              Reset View
            </button>
            <button
              type="button"
              onClick={() => void handleSignOut()}
              className="inline-flex items-center gap-2 rounded-md border border-[#16f480]/25 bg-[#040C07]/90 px-3.5 py-2 text-xs font-medium text-slate-200 transition-colors hover:border-[#22ff88]/60 hover:text-white whitespace-nowrap shrink-0"
            >
              <span className="max-w-[140px] truncate">
                {user.displayName || user.email}
              </span>
              <LogOut className="h-3.5 w-3.5 text-[#16f480]/80" />
            </button>
          </div>
        )}
      </header>

      {/* Google Sign-In Gate (when unauthenticated) */}
      {authReady && !user && (
        <div className="pointer-events-none absolute inset-0 z-20 flex items-center justify-center p-6">
          <div className="hud-frame pointer-events-auto w-full max-w-sm rounded-lg p-8 text-center">
            <h1 className="font-display text-xl font-semibold tracking-wider text-emerald-100">
              DOOM Voice Interface
            </h1>
            <p className="mt-2.5 text-sm leading-relaxed text-slate-300">
              Sign in with Google to activate the 3D voice assistant and Workspace tools.
            </p>

            {authError && (
              <div className="mt-4 space-y-2 rounded-md border border-red-500/40 bg-[#1B090C]/95 px-3 py-2.5 text-xs text-red-200">
                <p>{authError.message}</p>
                {authError.suggestNewTab && (
                  <a
                    href={window.location.href}
                    target="_blank"
                    rel="noopener noreferrer"
                    className="inline-block font-semibold text-emerald-300 underline hover:text-emerald-200"
                  >
                    Open App in New Tab
                  </a>
                )}
              </div>
            )}

            <div className="mt-6 flex flex-col items-center gap-3">
              <GoogleSignInButton
                onClick={() => void handleSignIn()}
                disabled={authBusy}
                label={authBusy ? 'Signing in...' : 'Sign in with Google'}
              />
              {isInIframe && !authError && (
                <a
                  href={window.location.href}
                  target="_blank"
                  rel="noopener noreferrer"
                  className="text-xs text-emerald-300/80 underline hover:text-emerald-200"
                >
                  Having trouble in preview? Open in New Tab
                </a>
              )}
            </div>
          </div>
        </div>
      )}

      {/* Authenticated Holographic Captions & Collapsible Bottom Command Dock */}
      {user && (
        <>
          {(liveError ||
            (audioSuspended && isSessionActive) ||
            ((userCaption || assistantCaption) && !dockCollapsed)) && (
            <div className="pointer-events-none fixed inset-x-0 bottom-28 z-10 flex justify-center px-4">
              <div className="pointer-events-auto w-full max-w-2xl space-y-2">
                {audioSuspended && isSessionActive && (
                  <button
                    type="button"
                    onClick={() => {
                      prewarmAudioOutput();
                      void engineRef.current?.resumeOutput();
                    }}
                    className="w-full rounded-md border border-[#22ff88]/55 bg-[#05180D]/95 px-4 py-2 text-left text-xs font-medium text-emerald-200 transition-colors hover:bg-[#082615]"
                  >
                    Audio output paused by browser — click here to hear DOOM speak.
                  </button>
                )}
                {liveError && (
                  <div className="rounded-md border border-red-500/45 bg-[#1B0A0F]/95 px-4 py-2.5 text-xs text-red-200">
                    <span className="font-semibold">Error: </span>
                    {liveError}
                    {isInIframe && (
                      <>
                        {' '}
                        <a
                          href={window.location.href}
                          target="_blank"
                          rel="noopener noreferrer"
                          className="font-semibold text-emerald-300 underline hover:text-emerald-200"
                        >
                          Open in New Tab
                        </a>
                      </>
                    )}
                  </div>
                )}
                {!dockCollapsed && (userCaption || assistantCaption) && (
                  <div className="hud-frame rounded-lg px-4 py-3 text-xs leading-relaxed">
                    {userCaption && (
                      <p className="text-slate-300">
                        <span className="font-mono-tabular text-emerald-400">
                          You:{' '}
                        </span>
                        {userCaption}
                      </p>
                    )}
                    {assistantCaption && (
                      <p className="mt-1 text-emerald-50">
                        <span className="font-mono-tabular text-[#22ff88]">
                          DOOM:{' '}
                        </span>
                        {assistantCaption}
                      </p>
                    )}
                  </div>
                )}
              </div>
            </div>
          )}

          {/* Big Central Click-to-Speak HUD Button when Idle */}
          {user && !isSessionActive && (
            <div className="pointer-events-none fixed inset-x-0 bottom-28 z-20 flex justify-center px-4">
              <button
                type="button"
                onClick={() => {
                  console.log('[DOOM] Central Speak button clicked');
                  void startVoiceSession();
                }}
                className="pointer-events-auto inline-flex items-center gap-3 rounded-full border border-[#22ff88] bg-[#03150A]/90 px-6 py-3.5 text-xs font-bold tracking-wider text-emerald-100 shadow-[0_0_30px_rgba(34,255,136,0.35)] backdrop-blur-sm transition-all hover:scale-105 hover:bg-[#16f480]/25 hover:shadow-[0_0_40px_rgba(34,255,136,0.6)] cursor-pointer"
              >
                <Mic className="h-5 w-5 text-[#22ff88] animate-pulse" />
                <span>CLICK TO SPEAK · OR SAY &quot;HEY DOOM&quot;</span>
              </button>
            </div>
          )}

          {/* Unified Collapsible Bottom Command Dock */}
          <div
            className="fixed bottom-5 left-1/2 z-20 flex w-[min(920px,94vw)] flex-col items-center transition-transform duration-200"
            style={{
              transform: dockCollapsed
                ? 'translate(-50%, calc(100% - 28px))'
                : 'translate(-50%, 0)',
            }}
          >
            <button
              type="button"
              onClick={() => setDockCollapsed((v) => !v)}
              className="inline-flex items-center gap-1.5 rounded-t-md border border-b-0 border-[#16f480]/30 bg-[#040C07]/92 px-3 py-1 text-[11px] font-mono-tabular text-emerald-200/80 transition-colors hover:text-white whitespace-nowrap shrink-0"
            >
              {dockCollapsed ? (
                <>
                  <ChevronUp className="h-3 w-3 text-[#16f480]" />
                  Show Controls (H)
                </>
              ) : (
                <>
                  <ChevronDown className="h-3 w-3 text-[#16f480]" />
                  Hide Controls (H)
                </>
              )}
            </button>

            <div className="hud-frame flex w-full flex-wrap items-center justify-between gap-3 rounded-lg px-4 py-3">
              {/* Primary Call & Audio Controls */}
              <div className="flex items-center gap-2.5">
                {!isSessionActive ? (
                  <>
                    <button
                      type="button"
                      onClick={() => {
                        console.log('[DOOM] Call DOOM button clicked', {
                          hasUser: Boolean(user),
                          status,
                        });
                        void startVoiceSession();
                      }}
                      className="inline-flex items-center gap-2 rounded-md border border-[#22ff88] bg-[#16f480]/30 px-4 py-2 text-xs font-bold text-white shadow-[0_0_12px_rgba(22,244,128,0.25)] transition-all hover:bg-[#16f480]/45 hover:scale-105 whitespace-nowrap shrink-0 cursor-pointer"
                    >
                      <Mic className="h-3.5 w-3.5 text-[#22ff88] animate-pulse" />
                      Call DOOM (Space)
                    </button>
                    {wakeSupported ? (
                      <button
                        type="button"
                        onClick={toggleWakeListening}
                        title='Hands-free voice wake when you say "Doom"'
                        className={`inline-flex items-center gap-1.5 rounded-md border px-3 py-2 text-xs font-medium transition-colors whitespace-nowrap shrink-0 ${
                          wakeEnabled
                            ? 'border-[#22ff88]/45 bg-[#16f480]/12 text-emerald-200 hover:bg-[#16f480]/20'
                            : 'border-[#16f480]/20 bg-[#040C07] text-slate-400 hover:border-[#22ff88]/40 hover:text-emerald-100'
                        }`}
                      >
                        {wakeEnabled ? (
                          <>
                            <Ear className="h-3.5 w-3.5 text-[#22ff88]" />
                            {wakeArmed ? 'Say "Doom"' : 'Wake On'}
                          </>
                        ) : (
                          <>
                            <EarOff className="h-3.5 w-3.5 text-slate-400" />
                            Wake Off
                          </>
                        )}
                      </button>
                    ) : (
                      <span
                        className="inline-flex items-center gap-1.5 rounded-md border border-[#16f480]/20 bg-[#040C07] px-2.5 py-2 text-xs font-medium text-slate-400 whitespace-nowrap shrink-0"
                        title="Hands-free wake word is not active in this browser. Use Push-to-Talk via Call DOOM button or Spacebar."
                      >
                        <Mic className="h-3.5 w-3.5 text-slate-500" />
                        Push-to-Talk Mode
                      </span>
                    )}
                  </>
                ) : (
                  <>
                    <button
                      type="button"
                      onClick={() => void stopVoiceSession()}
                      className="inline-flex items-center gap-2 rounded-md border border-red-400/60 bg-red-600/85 px-3.5 py-2 text-xs font-semibold text-white transition-colors hover:bg-red-500 whitespace-nowrap shrink-0"
                    >
                      <PhoneOff className="h-3.5 w-3.5" />
                      End Call
                    </button>
                    <button
                      type="button"
                      onClick={handleToggleMute}
                      className="inline-flex items-center gap-1.5 rounded-md border border-[#16f480]/25 bg-[#040C07] px-3 py-2 text-xs font-medium text-slate-200 transition-colors hover:border-[#22ff88]/50 whitespace-nowrap shrink-0"
                    >
                      {muted ? (
                        <>
                          <MicOff className="h-3.5 w-3.5 text-lime-400" />
                          Unmute
                        </>
                      ) : (
                        <>
                          <Mic className="h-3.5 w-3.5 text-[#16f480]" />
                          Mute
                        </>
                      )}
                    </button>
                    <div
                      className="flex h-7 items-center gap-1 rounded-md border border-[#16f480]/20 bg-[#040C07] px-2"
                      title="Microphone input level"
                      aria-label="Microphone input level"
                    >
                      <div className="h-1.5 w-10 overflow-hidden rounded-full bg-slate-800">
                        <div
                          className="h-full bg-[#16f480] transition-all duration-75"
                          style={{
                            width: `${muted ? 0 : Math.min(100, Math.round(micMeter * 100))}%`,
                          }}
                        />
                      </div>
                    </div>
                  </>
                )}
              </div>

              {/* Optional Text Injection when Session Active */}
              {isSessionActive && (
                <form
                  onSubmit={handleSendText}
                  className="flex min-w-[200px] flex-1 items-center gap-2"
                >
                  <input
                    type="text"
                    value={textInput}
                    onChange={(e) => setTextInput(e.target.value)}
                    placeholder="Send text to voice session..."
                    className="w-full rounded-md border border-[#16f480]/25 bg-[#040C07] px-3 py-1.5 text-xs text-emerald-50 placeholder:text-slate-500 focus:border-[#22ff88] focus:outline-none"
                  />
                  <button
                    type="submit"
                    disabled={!textInput.trim()}
                    aria-label="Send text to voice session"
                    className="rounded-md border border-[#16f480]/25 bg-[#040C07] p-1.5 text-emerald-200 hover:border-[#22ff88]/60 disabled:opacity-40 shrink-0"
                  >
                    <Send className="h-3.5 w-3.5" />
                  </button>
                </form>
              )}

              {/* Voice & Reasoning Selectors */}
              <div className="flex items-center gap-3">
                <label className="flex items-center gap-1.5 text-xs text-slate-400">
                  <span className="font-mono-tabular">Voice</span>
                  <select
                    value={voiceName}
                    disabled={isSessionActive}
                    onChange={(e) =>
                      handleChangeVoice(e.target.value as VoiceName)
                    }
                    className="rounded-md border border-[#16f480]/25 bg-[#040C07] px-2.5 py-1.5 text-xs text-emerald-100 focus:border-[#22ff88] focus:outline-none disabled:opacity-50"
                  >
                    {VOICES.map((v) => (
                      <option key={v} value={v}>
                        {v}
                      </option>
                    ))}
                  </select>
                </label>

                <div
                  className="flex items-center rounded-md border border-[#16f480]/25 bg-[#040C07] p-0.5"
                  role="group"
                  aria-label="Reasoning mode"
                >
                  <button
                    type="button"
                    disabled={isSessionActive}
                    onClick={() => handleChangeThinkingMode('standard')}
                    className={`rounded-sm px-2.5 py-1 text-xs font-medium transition-colors whitespace-nowrap shrink-0 disabled:opacity-50 ${
                      thinkingMode === 'standard'
                        ? 'bg-[#16f480]/25 text-emerald-100'
                        : 'text-slate-400 hover:text-emerald-100'
                    }`}
                  >
                    Live
                  </button>
                  <button
                    type="button"
                    disabled={isSessionActive}
                    onClick={() => handleChangeThinkingMode('extended')}
                    className={`rounded-sm px-2.5 py-1 text-xs font-medium transition-colors whitespace-nowrap shrink-0 disabled:opacity-50 ${
                      thinkingMode === 'extended'
                        ? 'bg-emerald-500/25 text-emerald-200'
                        : 'text-slate-400 hover:text-emerald-200'
                    }`}
                  >
                    Thinking
                  </button>
                </div>
              </div>
            </div>
          </div>
          {pendingAction && (
            <ConfirmActionModal
              action={pendingAction}
              onDecision={(approved) => {
                if (wsRef.current && wsRef.current.readyState === WebSocket.OPEN) {
                  wsRef.current.send(
                    JSON.stringify({
                      type: 'confirm_action_result',
                      callId: pendingAction.callId,
                      approved,
                    })
                  );
                }
                setPendingAction(null);
              }}
            />
          )}
          {memoryDrawerOpen && (
            <div className="fixed inset-y-16 right-6 z-30 flex w-[min(380px,92vw)] flex-col rounded-lg border border-[#16f480]/35 bg-[#040C07]/96 p-4 shadow-2xl">
              <div className="flex items-center justify-between gap-3 border-b border-[#16f480]/20 pb-3">
                <div className="flex items-center gap-2">
                  <Brain className="h-4 w-4 text-[#22ff88]" />
                  <h2 className="font-display text-sm font-semibold tracking-wider text-emerald-100">
                    DOOM MEMORY
                  </h2>
                </div>
                <button
                  type="button"
                  onClick={() => setMemoryDrawerOpen(false)}
                  aria-label="Close memory panel"
                  className="rounded-md border border-[#16f480]/25 p-1 text-slate-300 transition-colors hover:border-[#22ff88]/60 hover:text-white"
                >
                  <X className="h-3.5 w-3.5" />
                </button>
              </div>

              <input
                type="text"
                value={memoryQuery}
                onChange={(e) => setMemoryQuery(e.target.value)}
                placeholder="Search stored facts or preferences..."
                className="mt-3 w-full rounded-md border border-[#16f480]/25 bg-[#020805] px-3 py-2 text-xs text-emerald-50 placeholder:text-slate-500 focus:border-[#22ff88] focus:outline-none"
              />

              <div className="mt-3 flex-1 space-y-2 overflow-y-auto pr-1">
                {(() => {
                  const q = memoryQuery.trim().toLowerCase();
                  const filtered = memories.filter(
                    (m) =>
                      !q ||
                      `${m.title} ${m.content} ${m.category}`
                        .toLowerCase()
                        .includes(q)
                  );
                  if (filtered.length === 0) {
                    return (
                      <p className="py-8 text-center text-xs text-slate-400">
                        {memories.length === 0
                          ? 'No stored memories yet. Ask DOOM to remember a fact or preference.'
                          : 'No matching memories found.'}
                      </p>
                    );
                  }
                  return filtered.map((m) => (
                    <div
                      key={m.id}
                      className="flex items-start justify-between gap-2.5 rounded-md border border-[#16f480]/20 bg-[#020805] p-3"
                    >
                      <div className="min-w-0 flex-1">
                        <div className="flex items-center gap-2">
                          <span className="truncate text-xs font-semibold text-emerald-200">
                            {m.title}
                          </span>
                          <span className="font-mono-tabular text-[10px] uppercase text-[#16f480]/80">
                            {m.category}
                          </span>
                        </div>
                        <p className="mt-1 text-xs leading-relaxed text-slate-300 break-words">
                          {m.content}
                        </p>
                      </div>
                      <button
                        type="button"
                        onClick={() => void deleteUserMemoryDoc(user.uid, m.id)}
                        title="Delete memory"
                        aria-label={`Delete ${m.title}`}
                        className="rounded border border-[#16f480]/20 p-1.5 text-slate-400 transition-colors hover:border-red-400/50 hover:text-red-300 shrink-0"
                      >
                        <Trash2 className="h-3.5 w-3.5" />
                      </button>
                    </div>
                  ));
                })()}
              </div>
            </div>
          )}
        </>
      )}
    </div>
  );
}
