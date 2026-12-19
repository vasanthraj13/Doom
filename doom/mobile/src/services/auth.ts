import { initializeApp, getApps } from 'firebase/app';
import {
  getAuth,
  GoogleAuthProvider,
  onAuthStateChanged,
  signInWithCredential,
  signOut,
  type User,
} from 'firebase/auth';
import { getFirestore } from 'firebase/firestore';
import { GoogleSignin } from '@react-native-google-signin/google-signin';

const firebaseConfig = {
  apiKey: process.env.EXPO_PUBLIC_FIREBASE_API_KEY || '',
  authDomain:
    process.env.EXPO_PUBLIC_FIREBASE_AUTH_DOMAIN ||
    'gen-lang-client-0058566544.firebaseapp.com',
  projectId:
    process.env.EXPO_PUBLIC_FIREBASE_PROJECT_ID || 'gen-lang-client-0058566544',
  appId: process.env.EXPO_PUBLIC_FIREBASE_APP_ID || '',
};

const app = getApps().length ? getApps()[0] : initializeApp(firebaseConfig);
export const auth = getAuth(app);
export const db = getFirestore(
  app,
  process.env.EXPO_PUBLIC_FIRESTORE_DATABASE_ID ||
    'ai-studio-26b0fd32-f0da-428e-b44e-da6a2599e8fe'
);

export const WORKSPACE_SCOPES = [
  'https://www.googleapis.com/auth/gmail.readonly',
  'https://www.googleapis.com/auth/gmail.compose',
  'https://www.googleapis.com/auth/calendar.events',
  'https://www.googleapis.com/auth/drive.readonly',
];

let configured = false;
let cachedWorkspaceAccessToken: string | null = null;

export function configureGoogleSignIn(): void {
  if (configured) return;
  GoogleSignin.configure({
    webClientId: process.env.EXPO_PUBLIC_GOOGLE_WEB_CLIENT_ID || '',
    scopes: WORKSPACE_SCOPES,
    offlineAccess: false,
  });
  configured = true;
}

export async function signInWithGoogleMobile(): Promise<{
  user: User;
  workspaceToken: string | null;
}> {
  configureGoogleSignIn();
  await GoogleSignin.hasPlayServices({ showPlayServicesUpdateDialog: true });
  const signInRes = await GoogleSignin.signIn();
  const idToken = signInRes.data?.idToken;
  if (!idToken) {
    throw new Error('Google Sign-In did not return an ID token.');
  }

  const tokens = await GoogleSignin.getTokens();
  cachedWorkspaceAccessToken = tokens.accessToken || null;

  const credential = GoogleAuthProvider.credential(idToken);
  const userCred = await signInWithCredential(auth, credential);
  return {
    user: userCred.user,
    workspaceToken: cachedWorkspaceAccessToken,
  };
}

export function getWorkspaceAccessToken(): string | null {
  return cachedWorkspaceAccessToken;
}

export async function getFirebaseIdToken(): Promise<string | null> {
  if (!auth.currentUser) return null;
  return await auth.currentUser.getIdToken();
}

export function subscribeAuthState(cb: (user: User | null) => void): () => void {
  return onAuthStateChanged(auth, (u) => {
    if (!u) cachedWorkspaceAccessToken = null;
    cb(u);
  });
}

export async function signOutMobile(): Promise<void> {
  cachedWorkspaceAccessToken = null;
  try {
    await GoogleSignin.signOut();
  } catch {
    // ignore if not signed in via native module
  }
  await signOut(auth);
}
