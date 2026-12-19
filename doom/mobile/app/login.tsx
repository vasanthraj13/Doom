import React, { useState } from 'react';
import {
  ActivityIndicator,
  Pressable,
  StyleSheet,
  Text,
  View,
} from 'react-native';
import { signInWithGoogleMobile } from '../src/services/auth';

export default function LoginScreen() {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const handleSignIn = async () => {
    setBusy(true);
    setError(null);
    try {
      await signInWithGoogleMobile();
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Google Sign-In failed.');
    } finally {
      setBusy(false);
    }
  };

  return (
    <View style={styles.container}>
      <View style={styles.card}>
        <Text style={styles.brand}>DOOM</Text>
        <Text style={styles.subtitle}>
          Multi-agent voice assistant across Gmail, Calendar, Research, Memory, and Phone Actions.
        </Text>

        {error && <Text style={styles.errorText}>{error}</Text>}

        <Pressable
          style={[styles.button, busy && styles.buttonDisabled]}
          onPress={() => void handleSignIn()}
          disabled={busy}
        >
          {busy ? (
            <ActivityIndicator color="#020805" />
          ) : (
            <Text style={styles.buttonText}>Sign in with Google</Text>
          )}
        </Pressable>
      </View>
    </View>
  );
}

const styles = StyleSheet.create({
  container: {
    flex: 1,
    backgroundColor: '#020805',
    alignItems: 'center',
    justifyContent: 'center',
    padding: 24,
  },
  card: {
    width: '100%',
    maxWidth: 360,
    borderRadius: 12,
    borderWidth: 1,
    borderColor: 'rgba(22, 244, 128, 0.35)',
    backgroundColor: '#040C07',
    padding: 28,
    alignItems: 'center',
  },
  brand: {
    fontSize: 28,
    fontWeight: '800',
    letterSpacing: 6,
    color: '#22ff88',
  },
  subtitle: {
    marginTop: 12,
    fontSize: 14,
    lineHeight: 20,
    color: '#cbd5e1',
    textAlign: 'center',
  },
  errorText: {
    marginTop: 14,
    color: '#fca5a5',
    fontSize: 12,
    textAlign: 'center',
  },
  button: {
    marginTop: 24,
    width: '100%',
    borderRadius: 8,
    backgroundColor: '#16f480',
    paddingVertical: 14,
    alignItems: 'center',
  },
  buttonDisabled: {
    opacity: 0.6,
  },
  buttonText: {
    color: '#020805',
    fontWeight: '700',
    fontSize: 15,
  },
});
