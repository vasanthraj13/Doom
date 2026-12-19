import React, { useEffect, useRef } from 'react';
import { Animated, Easing, StyleSheet, View } from 'react-native';
import type { AssistantStatus } from '../store/doomStore';

interface VoiceOrbProps {
  status: AssistantStatus;
  inputLevel: number;
  outputLevel: number;
}

export function VoiceOrb({ status, inputLevel, outputLevel }: VoiceOrbProps) {
  const pulse = useRef(new Animated.Value(1)).current;
  const spin = useRef(new Animated.Value(0)).current;

  useEffect(() => {
    const spinLoop = Animated.loop(
      Animated.timing(spin, {
        toValue: 1,
        duration: status === 'thinking' ? 3200 : 9000,
        easing: Easing.linear,
        useNativeDriver: true,
      })
    );
    spinLoop.start();
    return () => spinLoop.stop();
  }, [spin, status]);

  useEffect(() => {
    const energy = Math.min(1, Math.max(inputLevel, outputLevel));
    const targetScale =
      status === 'speaking'
        ? 1.08 + energy * 0.22
        : status === 'listening'
        ? 1.02 + energy * 0.14
        : status === 'thinking'
        ? 1.06
        : 1.0;

    Animated.spring(pulse, {
      toValue: targetScale,
      friction: 6,
      tension: 90,
      useNativeDriver: true,
    }).start();
  }, [pulse, status, inputLevel, outputLevel]);

  const rotate = spin.interpolate({
    inputRange: [0, 1],
    outputRange: ['0deg', '360deg'],
  });

  const ringColor =
    status === 'error'
      ? '#ef4444'
      : status === 'speaking'
      ? '#4dffaa'
      : '#16f480';

  return (
    <View style={styles.container}>
      <Animated.View
        style={[
          styles.outerRing,
          { borderColor: ringColor, transform: [{ rotate }, { scale: pulse }] },
        ]}
      />
      <Animated.View
        style={[
          styles.innerRing,
          { borderColor: '#22ff88', transform: [{ scale: pulse }] },
        ]}
      />
      <Animated.View
        style={[
          styles.core,
          {
            backgroundColor: status === 'error' ? '#991b1b' : '#16f480',
            transform: [{ scale: pulse }],
          },
        ]}
      />
    </View>
  );
}

const styles = StyleSheet.create({
  container: {
    width: 240,
    height: 240,
    alignItems: 'center',
    justifyContent: 'center',
  },
  outerRing: {
    position: 'absolute',
    width: 220,
    height: 220,
    borderRadius: 110,
    borderWidth: 1.5,
    borderStyle: 'dashed',
    opacity: 0.72,
  },
  innerRing: {
    position: 'absolute',
    width: 154,
    height: 154,
    borderRadius: 77,
    borderWidth: 2,
    opacity: 0.85,
  },
  core: {
    width: 58,
    height: 58,
    borderRadius: 29,
    opacity: 0.9,
    shadowColor: '#16f480',
    shadowOpacity: 0.75,
    shadowRadius: 22,
    elevation: 10,
  },
});
