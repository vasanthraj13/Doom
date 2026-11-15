import { create } from 'zustand';

export type AssistantStatus =
  | 'idle'
  | 'connecting'
  | 'listening'
  | 'thinking'
  | 'speaking'
  | 'error';

export type ActiveAgent =
  | 'orchestrator'
  | 'workspace_agent'
  | 'research_agent'
  | 'memory_agent'
  | 'device_commands';

export interface MemoryItem {
  id: string;
  userId: string;
  title: string;
  content: string;
  category: 'fact' | 'preference' | 'file_note' | 'research';
  source: string;
  createdAt?: string;
}

export interface MobileUser {
  uid: string;
  displayName: string;
  email: string | null;
}

interface DoomState {
  user: MobileUser | null;
  authReady: boolean;
  status: AssistantStatus;
  activeAgent: ActiveAgent;
  muted: boolean;
  wakeEnabled: boolean;
  inputLevel: number;
  outputLevel: number;
  userTranscript: string;
  assistantTranscript: string;
  errorMessage: string | null;
  memories: MemoryItem[];
  lastDispatchedAction: string | null;

  setUser: (user: MobileUser | null) => void;
  setAuthReady: (ready: boolean) => void;
  setStatus: (status: AssistantStatus) => void;
  setActiveAgent: (agent: ActiveAgent) => void;
  setMuted: (muted: boolean) => void;
  setWakeEnabled: (enabled: boolean) => void;
  setLevels: (input: number, output: number) => void;
  appendUserTranscript: (chunk: string, reset?: boolean) => void;
  appendAssistantTranscript: (chunk: string, reset?: boolean) => void;
  setErrorMessage: (message: string | null) => void;
  setMemories: (memories: MemoryItem[]) => void;
  addMemory: (memory: MemoryItem) => void;
  removeMemory: (id: string) => void;
  setLastDispatchedAction: (summary: string | null) => void;
}

export const useDoomStore = create<DoomState>((set) => ({
  user: null,
  authReady: false,
  status: 'idle',
  activeAgent: 'orchestrator',
  muted: false,
  wakeEnabled: true,
  inputLevel: 0,
  outputLevel: 0,
  userTranscript: '',
  assistantTranscript: '',
  errorMessage: null,
  memories: [],
  lastDispatchedAction: null,

  setUser: (user) => set({ user }),
  setAuthReady: (authReady) => set({ authReady }),
  setStatus: (status) => set({ status }),
  setActiveAgent: (activeAgent) => set({ activeAgent }),
  setMuted: (muted) => set({ muted }),
  setWakeEnabled: (wakeEnabled) => set({ wakeEnabled }),
  setLevels: (inputLevel, outputLevel) => set({ inputLevel, outputLevel }),
  appendUserTranscript: (chunk, reset = false) =>
    set((s) => ({ userTranscript: reset ? chunk : `${s.userTranscript}${chunk}` })),
  appendAssistantTranscript: (chunk, reset = false) =>
    set((s) => ({
      assistantTranscript: reset ? chunk : `${s.assistantTranscript}${chunk}`,
    })),
  setErrorMessage: (errorMessage) => set({ errorMessage }),
  setMemories: (memories) => set({ memories }),
  addMemory: (memory) =>
    set((s) => ({
      memories: [memory, ...s.memories.filter((m) => m.id !== memory.id)],
    })),
  removeMemory: (id) =>
    set((s) => ({ memories: s.memories.filter((m) => m.id !== id) })),
  setLastDispatchedAction: (lastDispatchedAction) => set({ lastDispatchedAction }),
}));
