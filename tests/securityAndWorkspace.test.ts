import fs from 'fs';
import path from 'path';
import { describe, expect, it, vi } from 'vitest';

import { connectAndAwaitReady, getBackendWsUrl } from '../src/App.tsx';
import {
  base64Pcm16ToFloat32,
  float32ToBase64Pcm16,
} from '../src/lib/audioEngine.ts';
import { extractWakeCommand } from '../src/lib/wakeWord.ts';

describe('Frontend Security Invariants & Unified Backend Wiring', () => {
  it('keeps server secrets isolated from frontend source files', () => {
    const srcDir = path.resolve(process.cwd(), 'src');
    const files: string[] = [];
    const walk = (dir: string) => {
      for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
        const full = path.join(dir, entry.name);
        if (entry.isDirectory()) walk(full);
        else files.push(full);
      }
    };
    walk(srcDir);

    for (const file of files) {
      const content = fs.readFileSync(file, 'utf-8');
      expect(content).not.toContain('GEMINI_API_KEY');
      expect(content).not.toContain('@google/genai');
      expect(content).not.toContain('dangerouslySetInnerHTML');
      expect(content).not.toContain('localStorage.setItem');
      expect(content).not.toContain('sessionStorage.setItem');
    }
  });

  it('routes WebSocket URL cleanly to the unified FastAPI /ws/live endpoint', () => {
    expect(getBackendWsUrl()).toMatch(/\/ws\/live$/);
  });

  it('allows the backend up to 30 seconds to establish a live session', async () => {
    vi.useFakeTimers();
    const send = vi.fn();
    const close = vi.fn();

    class MockWebSocket {
      static instance: MockWebSocket;
      onopen: ((event: Event) => void) | null = null;
      onmessage: ((event: MessageEvent) => void) | null = null;
      onclose: ((event: CloseEvent) => void) | null = null;
      onerror: ((event: Event) => void) | null = null;

      constructor(_url: string) {
        MockWebSocket.instance = this;
      }

      send(data: string) {
        send(data);
      }

      close(code?: number, reason?: string) {
        close(code, reason);
      }
    }

    vi.stubGlobal('WebSocket', MockWebSocket);
    try {
      const connection = connectAndAwaitReady(
        'ws://localhost:3000/ws/live',
        { type: 'init' },
        () => {},
        () => {},
        () => {}
      );
      const timeout = expect(connection).rejects.toThrow('within 30s');

      MockWebSocket.instance.onopen?.(new Event('open'));
      await vi.advanceTimersByTimeAsync(10_000);
      expect(close).not.toHaveBeenCalled();
      await vi.advanceTimersByTimeAsync(20_000);
      await timeout;
      expect(close).toHaveBeenCalledWith(4008, 'Session ready timeout');
      expect(send).toHaveBeenCalledWith(JSON.stringify({ type: 'init' }));
    } finally {
      vi.useRealTimers();
      vi.unstubAllGlobals();
    }
  });

  it('extracts wake-word phrases and trailing voice commands for Doom', () => {
    expect(extractWakeCommand('Doom')).toEqual({
      matched: true,
      commandText: '',
    });
    expect(extractWakeCommand('Are you there?')).toEqual({
      matched: true,
      commandText: '',
    });
    expect(extractWakeCommand('Hey Doom, are you there?')).toEqual({
      matched: true,
      commandText: '',
    });
    expect(extractWakeCommand('Hey Doom, call Karthik')).toEqual({
      matched: true,
      commandText: 'call Karthik',
    });
    expect(extractWakeCommand('Dhoom')).toEqual({
      matched: true,
      commandText: '',
    });
    expect(extractWakeCommand('Hey due what time is it')).toEqual({
      matched: true,
      commandText: 'what time is it',
    });
    expect(extractWakeCommand('Jarvis set a 5 minute timer')).toEqual({
      matched: true,
      commandText: 'set a 5 minute timer',
    });
    expect(extractWakeCommand('check my email inbox')).toEqual({
      matched: false,
      commandText: '',
    });
  });

  it('DoomWebSocketClient sends Asia/Kolkata init payload and defaults to ws://localhost:8000/ws/live', () => {
    const wsClientPath = path.resolve(
      process.cwd(),
      'doom/mobile/src/services/websocketClient.ts'
    );
    const content = fs.readFileSync(wsClientPath, 'utf-8');
    expect(content).toContain("export const DEFAULT_BACKEND_WS_URL = 'ws://localhost:8000/ws/live'");
    expect(content).toContain("export const DEFAULT_TIMEZONE = 'Asia/Kolkata'");
    expect(content).toContain('export const DEFAULT_UTC_OFFSET_MINUTES = 330');
    expect(content).toContain("export const DEFAULT_VOICE_NAME = 'Kore'");
    expect(content).toContain('export const DEFAULT_RECV_TIMEOUT_MS = 10_000');
    expect(content).toContain("type: 'init'");
  });

  it('encodes 16kHz PCM16 frames well below backend limits and decodes 24kHz PCM16 cleanly', () => {
    const samples = new Float32Array(683);
    for (let i = 0; i < samples.length; i++) {
      samples[i] = Math.sin((i / samples.length) * Math.PI * 2) * 0.5;
    }
    const b64 = float32ToBase64Pcm16(samples);
    expect(b64.length).toBeLessThan(262_144);
    const decoded = base64Pcm16ToFloat32(b64);
    expect(decoded.length).toBe(683);
    expect(Math.abs(decoded[100] - samples[100])).toBeLessThan(0.001);

    const viteCfg = fs.readFileSync(path.resolve(process.cwd(), 'vite.config.ts'), 'utf-8');
    expect(viteCfg).toContain("'/ws'");
    expect(viteCfg).toContain('ws: true');
  });
});
