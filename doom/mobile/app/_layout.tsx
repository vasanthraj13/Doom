import React, { useEffect } from 'react';
import { Stack, useRouter, useSegments } from 'expo-router';
import { StatusBar } from 'expo-status-bar';
import { subscribeAuthState } from '../src/services/auth';
import { useDoomStore } from '../src/store/doomStore';

export default function RootLayout() {
  const router = useRouter();
  const segments = useSegments();
  const { user, authReady, setUser, setAuthReady } = useDoomStore();

  useEffect(() => {
    const unsub = subscribeAuthState((fbUser) => {
      if (fbUser) {
        setUser({
          uid: fbUser.uid,
          displayName: fbUser.displayName || fbUser.email || 'DOOM User',
          email: fbUser.email,
        });
      } else {
        setUser(null);
      }
      setAuthReady(true);
    });
    return unsub;
  }, [setAuthReady, setUser]);

  useEffect(() => {
    if (!authReady) return;
    const onLoginScreen = segments[0] === 'login';
    if (!user && !onLoginScreen) {
      router.replace('/login');
    } else if (user && onLoginScreen) {
      router.replace('/');
    }
  }, [authReady, user, segments, router]);

  return (
    <>
      <StatusBar style="light" backgroundColor="#020805" />
      <Stack
        screenOptions={{
          headerStyle: { backgroundColor: '#020805' },
          headerTintColor: '#22ff88',
          headerTitleStyle: { fontWeight: '700' },
          contentStyle: { backgroundColor: '#020805' },
        }}
      >
        <Stack.Screen name="index" options={{ headerShown: false }} />
        <Stack.Screen name="login" options={{ headerShown: false }} />
        <Stack.Screen
          name="memory"
          options={{ title: 'DOOM Memory', headerBackTitle: 'Voice' }}
        />
      </Stack>
    </>
  );
}
