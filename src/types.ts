export type VoiceName = 'Zephyr' | 'Puck' | 'Charon' | 'Kore' | 'Fenrir';
export type ThinkingMode = 'standard' | 'extended';

export type AssistantStatus =
  | 'idle'
  | 'connecting'
  | 'listening'
  | 'thinking'
  | 'speaking'
  | 'error';

export type DeviceType = 'mobile' | 'laptop';
export type TargetDevice = DeviceType | 'active';

export type DeviceActionType =
  | 'make_phone_call'
  | 'send_message'
  | 'set_alarm'
  | 'system_timer'
  | 'open_app'
  | 'device_setting'
  | 'clipboard_copy'
  | 'focus_mode';

export interface DeviceDispatchPayload {
  id: string;
  actionType: DeviceActionType;
  targetDevice: TargetDevice;
  target: string;
  payloadSummary: string;
  deepLinkUri?: string;
  scheduledAtIso?: string;
}

export interface SavedContact {
  id: string;
  userId?: string;
  name: string;
  phone?: string;
  email?: string;
  source: 'manual' | 'gmail';
}

export interface UserProfile {
  uid: string;
  displayName: string;
  voicePreference: VoiceName;
  thinkingMode: ThinkingMode;
}

export type MemoryCategory = 'fact' | 'preference' | 'file_note' | 'research';

export interface MemoryItem {
  id: string;
  userId?: string;
  title: string;
  content: string;
  category: MemoryCategory;
  source: string;
}

export type ActiveAgent =
  | 'orchestrator'
  | 'workspace_agent'
  | 'research_agent'
  | 'memory_agent'
  | 'device_commands';
