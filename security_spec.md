# DOOM AI Agent — Firestore Security Specification

## 1. Data Invariants
1. **Strict Ownership Isolation**: A user may only read, list, create, update, or delete documents under `/users/{userId}` where `request.auth.uid == userId` and `request.auth.token.email_verified == true`.
2. **PII Separation**: Email addresses are stored solely in `/users/{userId}/private/{docId}` and never exposed on `/users/{userId}` or listable collections.
3. **Master Gate Parent Existence**: Subcollection documents (`memories`, `conversations`, `deviceCommands`, `private`) can only be created when the parent `/users/{userId}` document exists.
4. **Temporal & Identity Immutability**: `uid`, `userId`, `id`, and `createdAt` are strictly validated on create (`createdAt == request.time`) and cannot be mutated on update.
5. **Terminal State Locking**: Once a `DeviceCommand` reaches `status == 'executed'` or `status == 'dismissed'`, no subsequent updates are permitted.
6. **Bounded Resource Sizes**: All IDs match `^[a-zA-Z0-9_-]+$` (`<= 128` chars), all strings enforce explicit `.size()` bounds, `embedding` arrays are capped at `<= 512` numeric elements, and `sources` arrays are capped at `<= 10` strings.

## 2. The "Dirty Dozen" Adversarial Payloads
1. **Shadow Field Injection on Profile Create**: `{ uid: "u1", displayName: "A", voicePreference: "Zephyr", thinkingMode: "standard", isAdmin: true, createdAt: serverTimestamp, updatedAt: serverTimestamp }` -> `PERMISSION_DENIED` (`hasOnly` rejects `isAdmin`).
2. **Unverified Email Write**: Authenticated token with `email_verified: false` creating `/users/u1` -> `PERMISSION_DENIED`.
3. **Identity Spoofing**: Authenticated as `u1`, attempting to create `/users/u1/memories/m1` with `userId: "u2"` -> `PERMISSION_DENIED`.
4. **Cross-Tenant Read**: Authenticated as `u1`, calling `get(/users/u2/memories/m1)` -> `PERMISSION_DENIED`.
5. **Blanket User List Scraping**: Authenticated as `u1`, calling `list(/users)` -> `PERMISSION_DENIED`.
6. **ID Poisoning**: Creating `/users/u1/memories/` with 500-char or invalid-character ID `bad/../../id` -> `PERMISSION_DENIED` (`isValidId` fails).
7. **Orphaned Subcollection Write**: Creating `/users/u1/memories/m1` when `/users/u1` does not exist -> `PERMISSION_DENIED` (Master Gate `exists()` fails).
8. **Backdated Timestamp Spoofing**: Creating `/users/u1/memories/m1` with `createdAt: Timestamp(2020-01-01)` -> `PERMISSION_DENIED` (`createdAt == request.time` fails).
9. **Terminal State Bypass**: Updating a `DeviceCommand` whose existing `status` is `'executed'` back to `'queued'` -> `PERMISSION_DENIED`.
10. **Array Exhaustion ("Denial of Wallet")**: Creating a `MemoryItem` with an `embedding` array of 2,000 floats -> `PERMISSION_DENIED` (`size() <= 512` fails).
11. **Type Poisoning in Array**: Creating a `MemoryItem` with `embedding: ["not-a-number"]` -> `PERMISSION_DENIED` (`embedding[0] is number` fails).
12. **Immutable Field Mutation**: Updating `/users/u1/memories/m1` to change `createdAt` or `id` -> `PERMISSION_DENIED` (`affectedKeys().hasOnly(...)` & immutability check fails).
