import React, { useCallback, useEffect, useRef } from 'react';
import {
  Pressable,
  SafeAreaView,
  StyleSheet,
  Text,
  View,
} from 'react-native';
import { useRouter } from 'expo-router';
import { MobileMicCapture } from '../src/audio/micCapture';
import { MobileAudioPlayback } from '../src/audio/playback';
import { MobileWakeWordDetector } from '../src/audio/wakeWord';
import { VoiceOrb } from '../src/components/VoiceOrb';
import {
  getFirebaseIdToken,
  getWorkspaceAccessToken,
  signOutMobile,
} from '../src/services/auth';
import { executeDeviceCommand } from '../src/services/deviceExecutor';
import {
  DEFAULT_BACKEND_WS_URL,
  DoomWebSocketClient,
} from '../src/services/websocketClient';
import { useDoomStore } from '../src/store/doomStore';

const BACKEND_WS_URL =
  process.env.EXPO_PUBLIC_BACKEND_WS_URL || DEFAULT_BACKEND_WS_URL;

export default function VoiceHomeScreen() {
  const router = useRouter();
  const {
    user,
    status,
    activeAgent,
    muted,
    wakeEnabled,
    inputLevel,
    outputLevel,
    userTranscript,
    assistantTranscript,
    errorMessage,
    lastDispatchedAction,
    setStatus,
    setActiveAgent,
    setMuted,
    setWakeEnabled,
    setLevels,
    appendUserTranscript,
    appendAssistantTranscript,
    setErrorMessage,
    addMemory,
    setLastDispatchedAction,
  } = useDoomStore();

  const micRef = useRef(new MobileMicCapture());
  const playbackRef = useRef(new MobileAudioPlayback());
  const wsRef = useRef(new DoomWebSocketClient());
  const wakeRef = useRef(new MobileWakeWordDetector());

  const stopSession = useCallback(async () => {
    wsRef.current.disconnect();
    micRef.current.stop();
    await playbackRef.current.interrupt();
    setStatus('idle');
    setMuted(false);
    setLevels(0, 0);
  }, [setLevels, setMuted, setStatus]);

  const startSession = useCallback(async () => {
    if (!user || status === 'connecting') return;
    await wakeRef.current.stop();
    setErrorMessage(null);
    appendUserTranscript('', true);
    appendAssistantTranscript('', true);
    setStatus('connecting');

    try {
      const idToken = await getFirebaseIdToken();
      if (!idToken) {
        throw new Error('Authentication expired. Sign in again.');
      }

      playbackRef.current.setOnDrain(() => {
        setStatus('listening');
        setLevels(0, 0);
      });

      const timezone =
        Intl.DateTimeFormat().resolvedOptions().timeZone || 'UTC';
      const utcOffsetMinutes = -new Date().getTimezoneOffset();

      wsRef.current.connect(
        BACKEND_WS_URL,
        {
          idToken,
          workspaceToken: getWorkspaceAccessToken(),
          voiceName: 'Zephyr',
          timezone,
          utcOffsetMinutes,
        },
        {
          onSessionReady: () => {
            setStatus('listening');
            void micRef.current
              .start({
                onPcmChunk: (b64, rms) => {
                  setLevels(Math.min(1, rms * 5), playbackRef.current.isPlaying() ? 0.65 : 0);
                  wsRef.current.sendAudioChunk(b64);
                },
                isPlaybackActive: () => playbackRef.current.isPlaying(),
              })
              .catch((err) => {
                setErrorMessage(err instanceof Error ? err.message : 'Mic capture failed.');
                setStatus('error');
              });
          },
          onAudioChunk: (b64) => {
            setStatus('speaking');
            playbackRef.current.enqueueBase64Pcm24k(b64);
          },
          onInputTranscript: (t) => appendUserTranscript(t),
          onOutputTranscript: (t) => appendAssistantTranscript(t),
          onAgentRoute: (agent) => setActiveAgent(agent),
          onDeviceDispatch: (cmd) => {
            void executeDeviceCommand(cmd).then((summary) => {
              setLastDispatchedAction(summary);
            });
          },
          onMemorySaved: (mem) => addMemory(mem),
          onInterrupted: () => {
            void playbackRef.current.interrupt();
            setStatus('listening');
          },
          onTurnComplete: () => {
            if (!playbackRef.current.isPlaying()) {
              setStatus('listening');
            }
          },
          onError: (msg) => {
            setErrorMessage(msg);
            setStatus('error');
            micRef.current.stop();
          },
          onClose: () => {
            micRef.current.stop();
            setStatus('idle');
          },
        }
      );
    } catch (err) {
      setErrorMessage(err instanceof Error ? err.message : String(err));
      setStatus('error');
    }
  }, [
    user,
    status,
    setErrorMessage,
    appendUserTranscript,
    appendAssistantTranscript,
    setStatus,
    setLevels,
    setActiveAgent,
    setLastDispatchedAction,
    addMemory,
  ]);

  useEffect(() => {
    if (!user || !wakeEnabled || status !== 'idle') {
      void wakeRef.current.stop();
      return;
    }
    void wakeRef.current.start(() => {
      void startSession();
    });
    return () => {
      void wakeRef.current.stop();
    };
  }, [user, wakeEnabled, status, startSession]);

  const isActive = status !== 'idle' && status !== 'error';

  return (
    <SafeAreaView style={styles.container}>
      <View style={styles.topBar}>
        <Text style={styles.brand}>DOOM</Text>
        <View style={styles.topActions}>
          <Pressable
            style={styles.topButton}
            onPress={() => router.push('/memory')}
          >
            <Text style={styles.topButtonText}>Memory</Text>
          </Pressable>
          <Pressable
            style={styles.topButton}
            onPress={() => {
              void stopSession().then(() => signOutMobile());
            }}
          >
            <Text style={styles.topButtonText}>Sign Out</Text>
          </Pressable>
        </View>
      </View>

      <View style={styles.center}>
        <VoiceOrb
          status={status}
          inputLevel={inputLevel}
          outputLevel={outputLevel}
        />
        <Text style={styles.statusText}>
          {status.toUpperCase()} · {activeAgent.replace('_', ' ')}
        </Text>
        {lastDispatchedAction && (
          <Text style={styles.dispatchText}>{lastDispatchedAction}</Text>
        )}
        {errorMessage && <Text style={styles.errorText}>{errorMessage}</Text>}
      </View>

      {(userTranscript || assistantTranscript) && (
        <View style={styles.captionBox}>
          {userTranscript ? (
            <Text style={styles.userText}>You: {userTranscript}</Text>
          ) : null}
          {assistantTranscript ? (
            <Text style={styles.assistantText}>DOOM: {assistantTranscript}</Text>
          ) : null}
        </View>
      )}

      <View style={styles.dock}>
        {!isActive ? (
          <>
            <Pressable
              style={styles.primaryBtn}
              onPress={() => void startSession()}
            >
              <Text style={styles.primaryBtnText}>Call DOOM</Text>
            </Pressable>
            <Pressable
              style={styles.secondaryBtn}
              onPress={() => setWakeEnabled(!wakeEnabled)}
            >
              <Text style={styles.secondaryBtnText}>
                {wakeEnabled ? 'Wake On ("Doom")' : 'Wake Off'}
              </Text>
            </Pressable>
          </>
        ) : (
          <>
            <Pressable
              style={styles.endBtn}
              onPress={() => void stopSession()}
            >
              <Text style={styles.endBtnText}>End Call</Text>
            </Pressable>
            <Pressable
              style={styles.secondaryBtn}
              onPress={() => {
                const next = !muted;
                setMuted(next);
                micRef.current.setMuted(next);
              }}
            >
              <Text style={styles.secondaryBtnText}>
                {muted ? 'Unmute' : 'Mute'}
              </Text>
            </Pressable>
          </>
        )}
      </View>
    </SafeAreaView>
  );
}

const styles = StyleSheet.create({
  container: { flex: 1, backgroundColor: '#020805', paddingHorizontal: 20 },
  topBar: {
    flexDirection: 'row',
    alignItems: 'center',
    justifyContent: 'space-between',
    paddingVertical: 14,
  },
  brand: {
    fontSize: 20,
    fontWeight: '800',
    letterSpacing: 4,
    color: '#22ff88',
  },
  topActions: { flexDirection: 'row', gap: 10 },
  topButton: {
    borderWidth: 1,
    borderColor: 'rgba(22, 244, 128, 0.35)',
    borderRadius: 6,
    paddingHorizontal: 12,
    paddingVertical: 7,
    backgroundColor: '#040C07',
  },
  topButtonText: { color: '#d1fae5', fontSize: 12, fontWeight: '600' },
  center: { flex: 1, alignItems: 'center', justifyContent: 'center' },
  statusText: {
    marginTop: 22,
    color: '#6ee7b7',
    fontSize: 12,
    letterSpacing: 1.5,
  },
  dispatchText: {
    marginTop: 8,
    color: '#22ff88',
    fontSize: 12,
    textAlign: 'center',
  },
  errorText: {
    marginTop: 10,
    color: '#fca5a5',
    fontSize: 12,
    textAlign: 'center',
  },
  captionBox: {
    marginBottom: 14,
    padding: 12,
    borderRadius: 8,
    borderWidth: 1,
    borderColor: 'rgba(22, 244, 128, 0.25)',
    backgroundColor: '#040C07',
    gap: 4,
  },
  userText: { color: '#cbd5e1', fontSize: 12 },
  assistantText: { color: '#ecfdf5', fontSize: 13 },
  dock: {
    flexDirection: 'row',
    gap: 12,
    paddingBottom: 24,
  },
  primaryBtn: {
    flex: 1,
    backgroundColor: '#16f480',
    borderRadius: 8,
    paddingVertical: 14,
    alignItems: 'center',
  },
  primaryBtnText: { color: '#020805', fontWeight: '700', fontSize: 14 },
  endBtn: {
    flex: 1,
    backgroundColor: '#dc2626',
    borderRadius: 8,
    paddingVertical: 14,
    alignItems: 'center',
  },
  endBtnText: { color: '#ffffff', fontWeight: '700', fontSize: 14 },
  secondaryBtn: {
    borderWidth: 1,
    borderColor: 'rgba(22, 244, 128, 0.35)',
    backgroundColor: '#040C07',
    borderRadius: 8,
    paddingHorizontal: 16,
    paddingVertical: 14,
    alignItems: 'center',
  },
  secondaryBtnText: { color: '#a7f3d0', fontWeight: '600', fontSize: 13 },
});
