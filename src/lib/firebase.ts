import { initializeApp } from 'firebase/app';
import {
  browserLocalPersistence,
  browserSessionPersistence,
  getAuth,
  GoogleAuthProvider,
  inMemoryPersistence,
  onAuthStateChanged,
  setPersistence,
  signInWithPopup,
  User,
} from 'firebase/auth';
import {
  doc,
  getDoc,
  getDocFromServer,
  getFirestore,
  initializeFirestore,
  serverTimestamp,
  setDoc,
  updateDoc,
} from 'firebase/firestore';
import firebaseConfig from '../../firebase-applet-config.json';
import type { ThinkingMode, UserProfile, VoiceName } from '../types';

const app = initializeApp(firebaseConfig);
export const db = (() => {
  try {
    return initializeFirestore(
      app,
      { experimentalForceLongPolling: true },
      firebaseConfig.firestoreDatabaseId
    );
  } catch {
    return getFirestore(app, firebaseConfig.firestoreDatabaseId);
  }
})();
export const auth = getAuth(app);

export const WORKSPACE_SCOPES = [
  'https://www.googleapis.com/auth/gmail.readonly',
  'https://www.googleapis.com/auth/gmail.compose',
  'https://www.googleapis.com/auth/calendar.events',
  'https://www.googleapis.com/auth/drive.readonly',
  'https://www.googleapis.com/auth/drive.file',
  'https://www.googleapis.com/auth/documents.readonly',
] as const;

const provider = new GoogleAuthProvider();
for (const scope of WORKSPACE_SCOPES) {
  provider.addScope(scope);
}
provider.setCustomParameters({ prompt: 'select_account' });

// Strict in-memory cache ONLY (never stored in localStorage/sessionStorage)
let cachedAccessToken: string | null = null;

async function ensureAuthPersistence() {
  for (const mode of [
    browserLocalPersistence,
    browserSessionPersistence,
    inMemoryPersistence,
  ]) {
    try {
      await setPersistence(auth, mode);
      return;
    } catch (err) {
      console.error('[Firebase] setPersistence mode failed, trying fallback:', err);
    }
  }
}

export enum OperationType {
  CREATE = 'create',
  UPDATE = 'update',
  DELETE = 'delete',
  LIST = 'list',
  GET = 'get',
  WRITE = 'write',
}

interface FirestoreErrorInfo {
  error: string;
  operationType: OperationType;
  path: string | null;
  authInfo: {
    userId?: string | null;
    email?: string | null;
    emailVerified?: boolean | null;
    isAnonymous?: boolean | null;
    tenantId?: string | null;
    providerInfo?: {
      providerId?: string | null;
      email?: string | null;
    }[];
  };
}

export function handleFirestoreError(
  error: unknown,
  operationType: OperationType,
  path: string | null
): never {
  const errInfo: FirestoreErrorInfo = {
    error: error instanceof Error ? error.message : String(error),
    authInfo: {
      userId: auth.currentUser?.uid,
      email: auth.currentUser?.email,
      emailVerified: auth.currentUser?.emailVerified,
      isAnonymous: auth.currentUser?.isAnonymous,
      tenantId: auth.currentUser?.tenantId,
      providerInfo:
        auth.currentUser?.providerData?.map((p) => ({
          providerId: p.providerId,
          email: p.email,
        })) || [],
    },
    operationType,
    path,
  };
  console.error('Firestore Error:', JSON.stringify(errInfo));
  throw new Error(JSON.stringify(errInfo));
}

async function testConnection() {
  try {
    await getDocFromServer(doc(db, 'test', 'connection'));
  } catch (error) {
    if (error instanceof Error && error.message.includes('the client is offline')) {
      console.error('Please check your Firebase configuration.');
    }
  }
}
void testConnection();

export function initAuth(onUserChange: (user: User | null) => void) {
  return onAuthStateChanged(auth, (user) => {
    if (!user) {
      cachedAccessToken = null;
    }
    onUserChange(user);
  });
}

export function formatAuthError(err: unknown): {
  message: string;
  suggestNewTab: boolean;
} {
  const code =
    typeof err === 'object' && err !== null && 'code' in err
      ? String((err as { code?: string }).code || '')
      : '';
  const raw = err instanceof Error ? err.message : String(err);

  if (code === 'auth/popup-blocked') {
    return {
      message:
        'Google Sign-In popup was blocked by your browser. Allow popups or open the app in a new tab.',
      suggestNewTab: true,
    };
  }
  if (
    code === 'auth/popup-closed-by-user' ||
    code === 'auth/cancelled-popup-request'
  ) {
    return {
      message:
        'Google Sign-In window was closed before completing sign-in. Please try again or open in a new tab.',
      suggestNewTab: true,
    };
  }
  if (code === 'auth/operation-not-supported-in-this-environment') {
    return {
      message:
        'Browser storage or popups are restricted in this embedded preview. Open the app in a new tab to sign in with Google.',
      suggestNewTab: true,
    };
  }
  if (code === 'auth/unauthorized-domain') {
    return {
      message: `This host (${window.location.hostname}) is not authorized for Google Sign-In.`,
      suggestNewTab: false,
    };
  }
  return {
    message: raw || 'Google sign-in failed.',
    suggestNewTab: true,
  };
}

export async function googleSignIn(): Promise<{
  user: User;
  accessToken: string | null;
}> {
  await ensureAuthPersistence();
  const result = await signInWithPopup(auth, provider);
  const credential = GoogleAuthProvider.credentialFromResult(result);
  cachedAccessToken = credential?.accessToken ?? null;
  return { user: result.user, accessToken: cachedAccessToken };
}

export function getAccessToken(): string | null {
  return cachedAccessToken;
}

export async function getFirebaseIdToken(forceRefresh = false): Promise<string | null> {
  if (!auth.currentUser) return null;
  return await auth.currentUser.getIdToken(forceRefresh);
}

export async function logout() {
  cachedAccessToken = null;
  await auth.signOut();
}

export async function ensureUserProfile(user: User): Promise<UserProfile> {
  const userPath = `users/${user.uid}`;
  const userRef = doc(db, 'users', user.uid);
  try {
    const snap = await getDoc(userRef);
    if (snap.exists()) {
      const data = snap.data() as Partial<UserProfile>;
      return {
        uid: data.uid || user.uid,
        displayName: data.displayName || user.displayName || 'DOOM User',
        voicePreference: data.voicePreference || 'Zephyr',
        thinkingMode: data.thinkingMode || 'standard',
      };
    }

    const displayName = (user.displayName || user.email?.split('@')[0] || 'DOOM User')
      .trim()
      .slice(0, 120);
    const profilePayload = {
      uid: user.uid,
      displayName,
      voicePreference: 'Zephyr' as VoiceName,
      thinkingMode: 'standard' as ThinkingMode,
      createdAt: serverTimestamp(),
      updatedAt: serverTimestamp(),
    };
    await setDoc(userRef, profilePayload);

    if (user.email) {
      const privateRef = doc(db, 'users', user.uid, 'private', 'account');
      await setDoc(privateRef, {
        userId: user.uid,
        email: user.email.slice(0, 254),
        createdAt: serverTimestamp(),
        updatedAt: serverTimestamp(),
      });
    }

    return {
      uid: user.uid,
      displayName,
      voicePreference: 'Zephyr',
      thinkingMode: 'standard',
    };
  } catch (error) {
    handleFirestoreError(error, OperationType.WRITE, userPath);
  }
}

export async function updateUserPreferences(
  uid: string,
  updates: { voicePreference?: VoiceName; thinkingMode?: ThinkingMode }
) {
  const path = `users/${uid}`;
  try {
    await updateDoc(doc(db, 'users', uid), {
      ...updates,
      updatedAt: serverTimestamp(),
    });
  } catch (error) {
    handleFirestoreError(error, OperationType.UPDATE, path);
  }
}
