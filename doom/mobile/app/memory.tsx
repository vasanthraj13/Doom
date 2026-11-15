import React, { useEffect, useState } from 'react';
import {
  FlatList,
  Pressable,
  StyleSheet,
  Text,
  TextInput,
  View,
} from 'react-native';
import {
  collection,
  deleteDoc,
  doc,
  onSnapshot,
  query,
  where,
} from 'firebase/firestore';
import { db } from '../src/services/auth';
import { useDoomStore, type MemoryItem } from '../src/store/doomStore';

export default function MemoryScreen() {
  const { user, memories, setMemories, removeMemory } = useDoomStore();
  const [filter, setFilter] = useState('');
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (!user) return;
    const q = query(
      collection(db, 'users', user.uid, 'memories'),
      where('userId', '==', user.uid)
    );
    const unsub = onSnapshot(
      q,
      (snap) => {
        const items: MemoryItem[] = snap.docs.map((d) => {
          const data = d.data();
          return {
            id: String(data.id || d.id),
            userId: String(data.userId || user.uid),
            title: String(data.title || 'Memory'),
            content: String(data.content || ''),
            category: (data.category || 'fact') as MemoryItem['category'],
            source: String(data.source || 'voice_session'),
          };
        });
        setMemories(items);
      },
      (err) => {
        setError(err.message);
      }
    );
    return unsub;
  }, [user, setMemories]);

  const handleDelete = async (memoryId: string) => {
    if (!user) return;
    try {
      await deleteDoc(doc(db, 'users', user.uid, 'memories', memoryId));
      removeMemory(memoryId);
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Unable to delete memory.');
    }
  };

  const filtered = memories.filter((m) => {
    const q = filter.trim().toLowerCase();
    if (!q) return true;
    return `${m.title} ${m.content} ${m.category}`.toLowerCase().includes(q);
  });

  return (
    <View style={styles.container}>
      <TextInput
        value={filter}
        onChangeText={setFilter}
        placeholder="Search stored memories..."
        placeholderTextColor="#64748b"
        style={styles.searchInput}
      />
      {error && <Text style={styles.errorText}>{error}</Text>}
      <FlatList
        data={filtered}
        keyExtractor={(item) => item.id}
        contentContainerStyle={styles.listContent}
        ListEmptyComponent={
          <Text style={styles.emptyText}>
            No memories stored yet. Say "Doom, remember that..." during a call.
          </Text>
        }
        renderItem={({ item }) => (
          <View style={styles.card}>
            <View style={styles.cardHeader}>
              <Text style={styles.cardTitle}>{item.title}</Text>
              <Text style={styles.cardCategory}>{item.category}</Text>
            </View>
            <Text style={styles.cardBody}>{item.content}</Text>
            <Pressable
              style={styles.deleteBtn}
              onPress={() => void handleDelete(item.id)}
            >
              <Text style={styles.deleteText}>Delete</Text>
            </Pressable>
          </View>
        )}
      />
    </View>
  );
}

const styles = StyleSheet.create({
  container: { flex: 1, backgroundColor: '#020805', padding: 16 },
  searchInput: {
    borderWidth: 1,
    borderColor: 'rgba(22, 244, 128, 0.3)',
    borderRadius: 8,
    backgroundColor: '#040C07',
    color: '#ecfdf5',
    paddingHorizontal: 14,
    paddingVertical: 10,
    fontSize: 14,
    marginBottom: 12,
  },
  errorText: { color: '#fca5a5', fontSize: 12, marginBottom: 8 },
  listContent: { gap: 10, paddingBottom: 24 },
  emptyText: {
    marginTop: 40,
    color: '#94a3b8',
    fontSize: 13,
    textAlign: 'center',
  },
  card: {
    borderWidth: 1,
    borderColor: 'rgba(22, 244, 128, 0.25)',
    backgroundColor: '#040C07',
    borderRadius: 8,
    padding: 14,
    gap: 6,
  },
  cardHeader: {
    flexDirection: 'row',
    justifyContent: 'space-between',
    alignItems: 'center',
  },
  cardTitle: { color: '#22ff88', fontWeight: '700', fontSize: 14 },
  cardCategory: { color: '#6ee7b7', fontSize: 11, textTransform: 'uppercase' },
  cardBody: { color: '#e2e8f0', fontSize: 13, lineHeight: 19 },
  deleteBtn: { alignSelf: 'flex-end', marginTop: 4, paddingVertical: 4 },
  deleteText: { color: '#f87171', fontSize: 12, fontWeight: '600' },
});
