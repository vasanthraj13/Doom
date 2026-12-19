import {
  collection,
  doc,
  onSnapshot,
  query,
  serverTimestamp,
  setDoc,
  updateDoc,
  where,
} from 'firebase/firestore';
import type {
  DeviceDispatchPayload,
  DeviceType,
  SavedContact,
} from '../types';
import { db, handleFirestoreError, OperationType } from './firebase';

export function detectDeviceType(): DeviceType {
  if (typeof navigator === 'undefined') return 'laptop';
  const ua = navigator.userAgent || '';
  return /Android|webOS|iPhone|iPad|iPod|BlackBerry|IEMobile|Opera Mini|Mobile/i.test(
    ua
  )
    ? 'mobile'
    : 'laptop';
}

export function getClientTimeContext(): {
  timezone: string;
  utcOffsetMinutes: number;
} {
  let timezone = 'UTC';
  try {
    timezone = Intl.DateTimeFormat().resolvedOptions().timeZone || 'UTC';
  } catch (err) {
    console.error('[DeviceBridge] getClientTimeContext failed:', err);
    timezone = 'UTC';
  }
  const utcOffsetMinutes = -new Date().getTimezoneOffset();
  return { timezone, utcOffsetMinutes };
}

function sanitizeDocId(raw: string, prefix: string): string {
  const cleaned = raw.replace(/[^a-zA-Z0-9_-]/g, '_').slice(0, 120);
  return cleaned || `${prefix}_${Date.now()}`;
}

function isSafeDeepLink(uri?: string): uri is string {
  if (!uri) return false;
  return /^(https?:|tel:|sms:|mailto:|vscode:)/i.test(uri.trim());
}

function launchSafeUri(uri: string) {
  if (!isSafeDeepLink(uri)) return;
  const trimmed = uri.trim();
  const anchor = document.createElement('a');
  anchor.href = trimmed;
  if (/^https?:/i.test(trimmed)) {
    anchor.target = '_blank';
    anchor.rel = 'noopener noreferrer';
  }
  anchor.style.display = 'none';
  document.body.appendChild(anchor);
  anchor.click();
  document.body.removeChild(anchor);
}

function playAlertChime() {
  try {
    const Ctx = window.AudioContext;
    if (!Ctx) return;
    const ctx = new Ctx();
    const notes = [659.25, 880, 1046.5];
    notes.forEach((freq, i) => {
      const osc = ctx.createOscillator();
      const gain = ctx.createGain();
      osc.type = 'sine';
      osc.frequency.value = freq;
      const start = ctx.currentTime + i * 0.14;
      gain.gain.setValueAtTime(0.001, start);
      gain.gain.exponentialRampToValueAtTime(0.18, start + 0.02);
      gain.gain.exponentialRampToValueAtTime(0.001, start + 0.28);
      osc.connect(gain);
      gain.connect(ctx.destination);
      osc.start(start);
      osc.stop(start + 0.3);
    });
    window.setTimeout(() => {
      void ctx.close().catch((err) => {
        console.error('[DeviceBridge] AudioContext close failed:', err);
      });
    }, 1200);
  } catch (err) {
    console.error('[DeviceBridge] playAlertChime failed:', err);
  }
}

export async function requestAlertNotificationPermission() {
  if (typeof Notification !== 'undefined' && Notification.permission === 'default') {
    try {
      await Notification.requestPermission();
    } catch (err) {
      console.error('[DeviceBridge] requestPermission failed:', err);
    }
  }
}

function showAlertNotification(title: string, body: string) {
  if (typeof Notification !== 'undefined' && Notification.permission === 'granted') {
    try {
      new Notification(title, { body });
    } catch (err) {
      console.error('[DeviceBridge] Notification failed:', err);
    }
  }
}

export async function upsertSavedContact(
  uid: string,
  contact: SavedContact
): Promise<void> {
  const contactId = sanitizeDocId(contact.id, 'ctc');
  const path = `users/${uid}/contacts/${contactId}`;
  const payload: Record<string, unknown> = {
    id: contactId,
    userId: uid,
    name: contact.name.trim().slice(0, 120) || 'Contact',
    source: contact.source === 'gmail' ? 'gmail' : 'manual',
    createdAt: serverTimestamp(),
    updatedAt: serverTimestamp(),
  };
  if (contact.phone) {
    payload.phone = contact.phone.trim().slice(0, 40);
  }
  if (contact.email) {
    payload.email = contact.email.trim().slice(0, 254);
  }

  try {
    await setDoc(doc(db, 'users', uid, 'contacts', contactId), payload);
  } catch (error) {
    handleFirestoreError(error, OperationType.WRITE, path);
  }
}

export function subscribeSavedContacts(
  uid: string,
  onUpdate: (contacts: SavedContact[]) => void
): () => void {
  const path = `users/${uid}/contacts`;
  const q = query(collection(db, 'users', uid, 'contacts'), where('userId', '==', uid));
  return onSnapshot(
    q,
    (snapshot) => {
      const items: SavedContact[] = snapshot.docs.map((d) => {
        const data = d.data() as Partial<SavedContact>;
        return {
          id: data.id || d.id,
          userId: data.userId || uid,
          name: data.name || 'Contact',
          ...(data.phone ? { phone: data.phone } : {}),
          ...(data.email ? { email: data.email } : {}),
          source: data.source === 'gmail' ? 'gmail' : 'manual',
        };
      });
      onUpdate(items);
    },
    (error) => {
      handleFirestoreError(error, OperationType.LIST, path);
    }
  );
}

const localDispatchedIds = new Set<string>();

export async function enqueueDeviceCommand(
  uid: string,
  cmd: DeviceDispatchPayload
): Promise<void> {
  const commandId = sanitizeDocId(cmd.id, 'cmd');
  localDispatchedIds.add(commandId);
  const path = `users/${uid}/deviceCommands/${commandId}`;
  const payload: Record<string, unknown> = {
    id: commandId,
    userId: uid,
    actionType: cmd.actionType,
    targetDevice: cmd.targetDevice,
    target: cmd.target.trim().slice(0, 500) || 'action',
    payloadSummary: cmd.payloadSummary.trim().slice(0, 1000) || 'DOOM command',
    status: 'queued',
    createdAt: serverTimestamp(),
    updatedAt: serverTimestamp(),
  };

  if (cmd.deepLinkUri && isSafeDeepLink(cmd.deepLinkUri)) {
    payload.deepLinkUri = cmd.deepLinkUri.trim().slice(0, 1000);
  }
  if (cmd.scheduledAtIso) {
    payload.scheduledAtIso = cmd.scheduledAtIso.trim().slice(0, 64);
  }

  try {
    await setDoc(doc(db, 'users', uid, 'deviceCommands', commandId), payload);
  } catch (error) {
    handleFirestoreError(error, OperationType.WRITE, path);
  }
}

export function subscribeQueuedDeviceCommands(
  uid: string,
  myDeviceType: DeviceType,
  onSettingAction: (setting: string, value: string) => void
): () => void {
  const path = `users/${uid}/deviceCommands`;
  const q = query(
    collection(db, 'users', uid, 'deviceCommands'),
    where('userId', '==', uid),
    where('status', '==', 'queued')
  );

  const processedIds = new Set<string>();
  const activeTimers: number[] = [];

  const markStatus = async (commandId: string, status: 'executed' | 'dismissed') => {
    try {
      await updateDoc(doc(db, 'users', uid, 'deviceCommands', commandId), {
        status,
        updatedAt: serverTimestamp(),
      });
    } catch (err) {
      console.error('[DeviceBridge] markStatus failed:', err);
    }
  };

  const unsub = onSnapshot(
    q,
    (snapshot) => {
      for (const docSnap of snapshot.docs) {
        const data = docSnap.data() as DeviceDispatchPayload & { id: string };
        const cmdId = data.id || docSnap.id;
        if (processedIds.has(cmdId)) continue;

        const targetsThisDevice =
          data.targetDevice === myDeviceType ||
          (data.targetDevice === 'active' && localDispatchedIds.has(cmdId));

        if (!targetsThisDevice) continue;
        processedIds.add(cmdId);

        if (data.actionType === 'set_alarm' || data.actionType === 'system_timer') {
          const triggerMs = data.scheduledAtIso
            ? Date.parse(data.scheduledAtIso)
            : NaN;
          const delayMs = Number.isFinite(triggerMs)
            ? Math.max(0, triggerMs - Date.now())
            : 0;

          if (delayMs <= 24 * 60 * 60 * 1000) {
            const timerId = window.setTimeout(() => {
              playAlertChime();
              showAlertNotification(
                data.actionType === 'set_alarm' ? 'DOOM Alarm' : 'DOOM Timer',
                data.target
              );
            }, delayMs);
            activeTimers.push(timerId);
          }
          void markStatus(cmdId, 'executed');
        } else if (
          data.actionType === 'make_phone_call' ||
          data.actionType === 'send_message' ||
          data.actionType === 'open_app'
        ) {
          if (data.deepLinkUri && isSafeDeepLink(data.deepLinkUri)) {
            launchSafeUri(data.deepLinkUri);
          }
          void markStatus(cmdId, 'executed');
        } else if (data.actionType === 'clipboard_copy') {
          const copyText = data.payloadSummary.replace(/^clipboard_copy:\s*/i, '');
          if (navigator.clipboard?.writeText) {
            void navigator.clipboard.writeText(copyText).catch((err) => {
              console.error('[DeviceBridge] clipboard.writeText failed:', err);
            });
          }
          void markStatus(cmdId, 'executed');
        } else if (
          data.actionType === 'device_setting' ||
          data.actionType === 'focus_mode'
        ) {
          onSettingAction(data.target, data.payloadSummary);
          void markStatus(cmdId, 'executed');
        }
      }
    },
    (error) => {
      handleFirestoreError(error, OperationType.LIST, path);
    }
  );

  return () => {
    unsub();
    for (const id of activeTimers) {
      window.clearTimeout(id);
    }
  };
}
