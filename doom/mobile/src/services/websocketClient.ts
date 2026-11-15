import type { ActiveAgent, MemoryItem } from '../store/doomStore';
import type { DeviceDispatchCommand } from './deviceExecutor';

export const DEFAULT_BACKEND_WS_URL = 'ws://localhost:8000/ws/live';
export const DEFAULT_TIMEZONE = 'Asia/Kolkata';
export const DEFAULT_UTC_OFFSET_MINUTES = 330;
export const DEFAULT_VOICE_NAME = 'Zephyr';
export const DEFAULT_RECV_TIMEOUT_MS = 10_000;

export interface WsInitPayload {
  idToken: string;
  timezone?: string;
  utcOffsetMinutes?: number;
  voiceName?: string;
  workspaceToken?: string | null;
  initialPrompt?: string;
}

export interface WsServerHandlers {
  onSessionReady: () => void;
  onAudioChunk: (base64Pcm24k: string) => void;
  onInputTranscript: (text: string) => void;
  onOutputTranscript: (text: string) => void;
  onAgentRoute: (agent: ActiveAgent) => void;
  onDeviceDispatch: (cmd: DeviceDispatchCommand) => void;
  onMemorySaved: (memory: MemoryItem) => void;
  onInterrupted: () => void;
  onTurnComplete: () => void;
  onError: (message: string) => void;
  onClose: (code: number, reason: string) => void;
}

export class DoomWebSocketClient {
  private ws: WebSocket | null = null;
  private ready = false;
  private recvTimeoutId: ReturnType<typeof setTimeout> | null = null;

  private clearRecvTimeout(): void {
    if (this.recvTimeoutId !== null) {
      clearTimeout(this.recvTimeoutId);
      this.recvTimeoutId = null;
    }
  }

  connect(
    backendWsUrl: string,
    initPayload: WsInitPayload,
    handlers: WsServerHandlers,
    timeoutMs: number = DEFAULT_RECV_TIMEOUT_MS
  ): void {
    this.disconnect();

    const targetUrl = backendWsUrl.trim() || DEFAULT_BACKEND_WS_URL;
    const ws = new WebSocket(targetUrl);
    this.ws = ws;

    this.recvTimeoutId = setTimeout(() => {
      if (this.ws !== ws || this.ready) return;
      handlers.onError('WebSocket response timed out waiting for session_ready.');
      this.disconnect();
    }, timeoutMs);

    ws.onopen = () => {
      if (this.ws !== ws) return;
      const initMessage: Record<string, unknown> = {
        type: 'init',
        idToken: initPayload.idToken,
        timezone: initPayload.timezone || DEFAULT_TIMEZONE,
        utcOffsetMinutes:
          initPayload.utcOffsetMinutes ?? DEFAULT_UTC_OFFSET_MINUTES,
        voiceName: initPayload.voiceName || DEFAULT_VOICE_NAME,
        deviceType: initPayload.deviceType || 'phone_android',
      };
      if (initPayload.workspaceToken) {
        initMessage.workspaceToken = initPayload.workspaceToken;
      }
      if (initPayload.initialPrompt) {
        initMessage.initialPrompt = initPayload.initialPrompt;
      }
      ws.send(JSON.stringify(initMessage));
    };

    ws.onmessage = (event) => {
      if (this.ws !== ws) return;
      this.clearRecvTimeout();
      try {
        const msg = JSON.parse(String(event.data));
        switch (msg.type) {
          case 'session_ready':
            this.ready = true;
            handlers.onSessionReady();
            break;
          case 'audio':
            if (msg.audio || msg.data) handlers.onAudioChunk(msg.audio || msg.data);
            break;
          case 'input_transcript':
            if (msg.text) handlers.onInputTranscript(msg.text);
            break;
          case 'output_transcript':
            if (msg.text) handlers.onOutputTranscript(msg.text);
            break;
          case 'agent_route':
            if (msg.agent) handlers.onAgentRoute(msg.agent as ActiveAgent);
            break;
          case 'device_dispatch':
            if (msg.command) handlers.onDeviceDispatch(msg.command);
            break;
          case 'memory_saved':
            if (msg.memory) handlers.onMemorySaved(msg.memory);
            break;
          case 'interrupted':
            handlers.onInterrupted();
            break;
          case 'turn_complete':
            handlers.onTurnComplete();
            break;
          case 'error':
            handlers.onError(msg.message || 'Voice session error.');
            break;
          default:
            console.warn('Unrecognized WebSocket message type received:', msg.type);
            break;
        }
      } catch (err) {
        console.warn('Failed to parse WebSocket message frame:', err);
      }
    };

    ws.onerror = () => {
      if (this.ws !== ws) return;
      this.clearRecvTimeout();
      handlers.onError('WebSocket connection error.');
    };

    ws.onclose = (ev) => {
      if (this.ws !== ws) return;
      this.clearRecvTimeout();
      this.ready = false;
      this.ws = null;
      handlers.onClose(ev.code, ev.reason || '');
    };
  }

  connectAndAwaitReady(
    initPayload: WsInitPayload,
    handlers: WsServerHandlers,
    backendWsUrl: string = DEFAULT_BACKEND_WS_URL,
    timeoutMs: number = DEFAULT_RECV_TIMEOUT_MS
  ): Promise<void> {
    return new Promise((resolve, reject) => {
      let settled = false;
      this.connect(
        backendWsUrl,
        initPayload,
        {
          ...handlers,
          onSessionReady: () => {
            if (!settled) {
              settled = true;
              resolve();
            }
            handlers.onSessionReady();
          },
          onError: (message) => {
            if (!settled) {
              settled = true;
              reject(new Error(message));
            }
            handlers.onError(message);
          },
          onClose: (code, reason) => {
            if (!settled) {
              settled = true;
              reject(new Error(reason || `WebSocket closed (${code})`));
            }
            handlers.onClose(code, reason);
          },
        },
        timeoutMs
      );
    });
  }

  sendAudioChunk(base64Pcm16: string): void {
    if (!this.ready || !this.ws || this.ws.readyState !== WebSocket.OPEN) return;
    this.ws.send(JSON.stringify({ type: 'audio', audio: base64Pcm16 }));
  }

  sendText(text: string): void {
    if (!this.ready || !this.ws || this.ws.readyState !== WebSocket.OPEN) return;
    this.ws.send(JSON.stringify({ type: 'text', text }));
  }

  sendWorkspaceToken(workspaceToken: string): void {
    if (!this.ready || !this.ws || this.ws.readyState !== WebSocket.OPEN) return;
    this.ws.send(JSON.stringify({ type: 'workspace_token', workspaceToken }));
  }

  disconnect(): void {
    this.clearRecvTimeout();
    this.ready = false;
    if (this.ws) {
      try {
        this.ws.close(1000, 'Client ended call');
      } catch {
        // ignore
      }
      this.ws = null;
    }
  }
}
