/**
 * Adversarial "Dirty Dozen" Firestore Rules Verification Spec
 * Maps each attack vector from security_spec.md to the rule gate in firestore.rules.
 */

export interface AdversarialCase {
  id: number;
  name: string;
  targetPath: string;
  operation: 'get' | 'list' | 'create' | 'update' | 'delete';
  payload: Record<string, unknown>;
  expectedResult: 'PERMISSION_DENIED';
  enforcingGate: string;
}

export const DIRTY_DOZEN_CASES: AdversarialCase[] = [
  {
    id: 1,
    name: 'Shadow Field Injection on Profile Create',
    targetPath: '/users/user_1',
    operation: 'create',
    payload: {
      uid: 'user_1',
      displayName: 'Test',
      voicePreference: 'Zephyr',
      thinkingMode: 'standard',
      isAdmin: true,
    },
    expectedResult: 'PERMISSION_DENIED',
    enforcingGate: 'isValidUserProfile -> data.keys().hasOnly(...)',
  },
  {
    id: 2,
    name: 'Unverified Email Write',
    targetPath: '/users/user_1',
    operation: 'create',
    payload: { uid: 'user_1', email_verified: false },
    expectedResult: 'PERMISSION_DENIED',
    enforcingGate: 'isVerified() -> request.auth.token.email_verified == true',
  },
  {
    id: 3,
    name: 'Identity Spoofing in Subcollection',
    targetPath: '/users/user_1/memories/mem_1',
    operation: 'create',
    payload: { id: 'mem_1', userId: 'user_2', title: 'Spoof' },
    expectedResult: 'PERMISSION_DENIED',
    enforcingGate: 'isValidMemoryItem -> data.userId == userId',
  },
  {
    id: 4,
    name: 'Cross-Tenant Read',
    targetPath: '/users/user_2/memories/mem_1',
    operation: 'get',
    payload: { callerUid: 'user_1' },
    expectedResult: 'PERMISSION_DENIED',
    enforcingGate: 'isOwner(userId) -> request.auth.uid == userId',
  },
  {
    id: 5,
    name: 'Blanket User List Scraping',
    targetPath: '/users',
    operation: 'list',
    payload: { callerUid: 'user_1' },
    expectedResult: 'PERMISSION_DENIED',
    enforcingGate: 'allow list: if false',
  },
  {
    id: 6,
    name: 'ID Poisoning',
    targetPath: '/users/user_1/memories/bad..id',
    operation: 'create',
    payload: { id: 'bad..id', userId: 'user_1' },
    expectedResult: 'PERMISSION_DENIED',
    enforcingGate: 'isValidId(id) -> matches(^[a-zA-Z0-9_\\-]+$)',
  },
  {
    id: 7,
    name: 'Orphaned Subcollection Write',
    targetPath: '/users/user_1/memories/mem_1',
    operation: 'create',
    payload: { id: 'mem_1', userId: 'user_1' },
    expectedResult: 'PERMISSION_DENIED',
    enforcingGate: 'parentUserExists(userId)',
  },
  {
    id: 8,
    name: 'Backdated Timestamp Spoofing',
    targetPath: '/users/user_1/memories/mem_1',
    operation: 'create',
    payload: { id: 'mem_1', createdAt: '2020-01-01T00:00:00Z' },
    expectedResult: 'PERMISSION_DENIED',
    enforcingGate: 'incoming().createdAt == request.time',
  },
  {
    id: 9,
    name: 'Terminal State Bypass on DeviceCommand',
    targetPath: '/users/user_1/deviceCommands/cmd_1',
    operation: 'update',
    payload: { status: 'queued' },
    expectedResult: 'PERMISSION_DENIED',
    enforcingGate: "existing().status == 'queued' && incoming().status in ['executed', 'dismissed']",
  },
  {
    id: 10,
    name: 'Array Exhaustion on Embedding',
    targetPath: '/users/user_1/memories/mem_1',
    operation: 'create',
    payload: { embeddingLength: 2000 },
    expectedResult: 'PERMISSION_DENIED',
    enforcingGate: 'data.embedding.size() <= 512',
  },
  {
    id: 11,
    name: 'Type Poisoning in Embedding Array',
    targetPath: '/users/user_1/memories/mem_1',
    operation: 'create',
    payload: { embedding: ['not-a-number'] },
    expectedResult: 'PERMISSION_DENIED',
    enforcingGate: 'data.embedding[0] is number',
  },
  {
    id: 12,
    name: 'Immutable Field Mutation',
    targetPath: '/users/user_1/memories/mem_1',
    operation: 'update',
    payload: { createdAt: '2026-01-01T00:00:00Z' },
    expectedResult: 'PERMISSION_DENIED',
    enforcingGate: 'incoming().createdAt == existing().createdAt && affectedKeys().hasOnly(...)',
  },
];
