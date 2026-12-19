import {
  collection,
  deleteDoc,
  doc,
  onSnapshot,
  query,
  serverTimestamp,
  setDoc,
  where,
} from 'firebase/firestore';
import type { MemoryCategory, MemoryItem } from '../types';
import { db, handleFirestoreError, OperationType } from './firebase';

function sanitizeId(raw: string, prefix: string): string {
  const cleaned = raw.replace(/[^a-zA-Z0-9_-]/g, '_').slice(0, 120);
  return cleaned || `${prefix}_${Date.now()}`;
}

export function subscribeUserMemories(
  uid: string,
  onUpdate: (items: MemoryItem[]) => void
): () => void {
  const path = `users/${uid}/memories`;
  const q = query(collection(db, 'users', uid, 'memories'), where('userId', '==', uid));
  return onSnapshot(
    q,
    (snapshot) => {
      const items: MemoryItem[] = snapshot.docs.map((d) => {
        const data = d.data() as Partial<MemoryItem>;
        const cat =
          data.category === 'preference' ||
          data.category === 'file_note' ||
          data.category === 'research'
            ? data.category
            : 'fact';
        return {
          id: data.id || d.id,
          userId: data.userId || uid,
          title: (data.title || 'User Fact').slice(0, 200),
          content: (data.content || '').slice(0, 8000),
          category: cat,
          source: (data.source || 'voice_session').slice(0, 300),
        };
      });
      onUpdate(items);
    },
    (error) => {
      handleFirestoreError(error, OperationType.LIST, path);
    }
  );
}

export async function upsertUserMemory(
  uid: string,
  memory: MemoryItem
): Promise<void> {
  const memoryId = sanitizeId(memory.id, 'mem');
  const path = `users/${uid}/memories/${memoryId}`;
  const validCat: MemoryCategory =
    memory.category === 'preference' ||
    memory.category === 'file_note' ||
    memory.category === 'research'
      ? memory.category
      : 'fact';

  const payload = {
    id: memoryId,
    userId: uid,
    title: memory.title.trim().slice(0, 200) || 'User Fact',
    content: memory.content.trim().slice(0, 8000) || 'Remembered note',
    category: validCat,
    source: memory.source.trim().slice(0, 300) || 'memory_agent',
    createdAt: serverTimestamp(),
    updatedAt: serverTimestamp(),
  };

  try {
    await setDoc(doc(db, 'users', uid, 'memories', memoryId), payload);
  } catch (error) {
    handleFirestoreError(error, OperationType.WRITE, path);
  }
}

export async function deleteUserMemoryDoc(
  uid: string,
  memoryId: string
): Promise<void> {
  const safeId = sanitizeId(memoryId, 'mem');
  const path = `users/${uid}/memories/${safeId}`;
  try {
    await deleteDoc(doc(db, 'users', uid, 'memories', safeId));
  } catch (error) {
    handleFirestoreError(error, OperationType.DELETE, path);
  }
}
