# DOOM — Proactive Multi-Agent 3D Voice Assistant & Security Architecture

DOOM is a real-time, proactive personal AI assistant operating across mobile and laptop devices. It is built with **React 19**, **Three.js**, **Express**, **WebSockets**, **Firebase Auth & Firestore**, and **Google Gemini Live** (`gemini-3.8-live` / `gemini-3.8-live-extended-thinking`), integrated with permissioned **Google Workspace** (Gmail, Google Calendar, Google Drive, Google Docs), **Long-Term Memory**, **Daily Briefings**, and **Live Vision Analysis**.

---

## 1. Security & Infrastructure

### Secrets Management & Environment Setup
- **Zero Secrets in Source Control**: The repository contains no hardcoded API keys, tokens, or private credentials.
- **Root `.env` and `.env.example`**: All sensitive variables (`GEMINI_API_KEY`, `APP_URL`, `FIREBASE_PROJECT_ID`, `NODE_ENV`) are loaded exclusively from `.env` in local development and injected securely into Cloud Run environments.
- **Git Ignore Safeguards**: `.gitignore` explicitly ignores `.env*` files while allowing only the sanitised template `!.env.example`.
- **Key Rotation Procedures**:
  1. If any key or credential was previously exposed or committed, immediately revoke and regenerate `GEMINI_API_KEY` in Google AI Studio or Google Cloud Console Credentials.
  2. Update the secret in your cloud deployment environment or local `.env`.
  3. For compromised OAuth credentials, revoke the client ID in Google Cloud Credentials and reissue consent credentials.
  4. Use `git filter-repo --invert-paths --path .env` to purge contaminated files from Git commit history before force-pushing to protected branches.

### Frontend Secrets Isolation
- **No Private Keys in Browser Bundles**: All calls to `@google/genai` and external APIs requiring private credentials are kept strictly on the Express/WebSocket server (`server/liveOrchestrator.ts`, `server/gemini.ts`, `server/workspaceService.ts`).
- **No `VITE_*` Secret Leakage**: The frontend bundle receives no API keys. The browser client communicates only with the server via `/api/workspace/*` and `/ws/live`.
- **Automated Source Enforcement**: An automated test suite in `tests/securityAndWorkspace.test.ts` scans all files in `src/` to guarantee that `GEMINI_API_KEY`, `@google/genai`, `localStorage.setItem`, `sessionStorage.setItem`, and `dangerouslySetInnerHTML` are never present in client-side code.

---

## 2. Authentication & Authorization

### Established Authentication Integration
- **Firebase Authentication**: User identity is managed using Firebase Auth (Google Sign-In with least-privilege OAuth scopes).
- **Server-Side Token Verification**: Every REST route (`/api/workspace/*`) and WebSocket initiation (`/ws/live`) verifies the caller's Firebase ID token cryptographically using Google's public JWKS via `jose` (`server/security.ts: verifyFirebaseIdToken`).
- **Email Verification Guard**: Requests are rejected if `email_verified !== true`, preventing unverified account takeovers.
- **In-Memory Token Lifecycle**: Google Workspace access tokens are stored strictly in-memory during active sessions and cleared immediately on sign-out (`signOutMobile`, `handleSignOut`).

### Data Isolation & Server-Side Authorization (IDOR Prevention)
- **Tenant Scoping**: All user data is isolated per-user under `/users/{userId}` in Firestore.
- **IDOR Assertion (`assertOwner`)**: All server-side data operations enforce that `req.authUser.uid === targetUserId`, preventing any user from reading, modifying, or deleting another user's records.
- **Granular Database Rules (`firestore.rules`)**:
  - `request.auth.uid == userId` enforced on every document path.
  - Subcollection writes require parent profile existence.
  - Documents enforce `createdAt == request.time` and immutable identifier fields.

---

## 3. Database & Input Validation

### Input Sanitization & Schema Validation
- **Strict Zod Schemas**: Every REST request payload, query string, route param, and WebSocket frame is validated against strict Zod schemas (`server/security.ts`):
  - `WsInitSchema`, `WsAudioSchema`, `WsTextSchema`, `WsVisionFrameSchema`, `WsMemoriesSyncSchema`, etc.
  - `GmailDraftSchema`, `CalendarCreateEventSchema`, `DocsReadSchema`, `DriveCreateNoteSchema`.
- **Injection Prevention**: Database interactions use parameterized Firestore queries with exact equality filters (`where('userId', '==', uid)`), eliminating SQL and NoSQL injection vulnerabilities.

### XSS & Output Encoding
- **No Dangerous DOM Injection**: Raw user-generated or external text is never inserted via `dangerouslySetInnerHTML`.
- **Sanitization Helper (`sanitizePlainText`)**: All incoming external emails, calendar events, search snippets, and notes are sanitized by stripping HTML tags, control characters (`\u0000`–`\u001f`), and trimming string lengths before saving or rendering.

---

## 4. API & Error Handling

### Endpoint Protection Audit
- **Default Authentication**: All `/api/workspace/*` routes are protected by the `requireAuth` and `requireWorkspaceToken` middleware pipeline.
- **WebSocket Handshake Validation**: The `/ws/live` endpoint requires a valid `init` frame with a verified Firebase ID token before accepting any audio, text, or vision frames.

### Global Error Handling & Logging
- **`globalErrorHandler` Middleware**: Uncaught errors and exceptions are caught by `globalErrorHandler` (`server/security.ts`).
- **Redacted Production Responses**: In production (`NODE_ENV=production`), error messages and stack traces are logged server-side only. Clients receive a generic message:
  ```json
  {
    "error": "Internal server error",
    "code": "INTERNAL_ERROR"
  }
  ```
- **Live Error Sanitization**: WebSocket error messages are cleaned (`sanitizeLiveErrorMessage`) to redact any transient API tokens or URL parameters.

---

## 5. Testing & Code Quality

### Comprehensive Test Suite (`tests/securityAndWorkspace.test.ts`)
1. **Secrets Isolation Test**: Scans `src/` to ensure no API keys or GenAI SDKs leak to the browser.
2. **XSS Sanitization Test**: Verifies HTML tags and control characters are stripped.
3. **IDOR Assertion Test**: Verifies `assertOwner` rejects cross-tenant requests.
4. **Schema Validation Tests**: Validates Zod schemas against valid and malicious payloads.
5. **Wake-Word Phonetic Matching Tests**: Tests recognition for "Doom", "Hey Doom", and Indian English speech recognition phonetic variants.
6. **Error Redaction Test**: Validates production error response sanitization.
7. **Workspace API Protection Tests**: Verifies 401 Unauthorized responses for missing authentication or workspace tokens.
8. **Live WebSocket Orchestrator Tests**: Tests WebSocket handshake, tool calls, 16kHz audio streaming, and fallback.
9. **Memory Agent Workflow Tests**: Tests `remember_user_fact`, `recall_user_memories`, and `delete_user_memory` via WebSocket.
10. **Client Handshake Defaults Test**: Tests Asia/Kolkata timezone defaults and connection setup.

Run the test suite:
```bash
npm test
```

---

## 6. Developer Setup & Onboarding

### Prerequisites
- **Node.js** `>= 20` and **npm**
- A **Gemini API Key** configured in `.env` (`GEMINI_API_KEY`)
- A **Firebase Project** configured in `firebase-applet-config.json`

### Local Development Commands
```bash
# 1. Install dependencies
npm install

# 2. Configure environment
cp .env.example .env
# Edit .env and supply GEMINI_API_KEY

# 3. Type check and lint
npm run lint

# 4. Run automated test suite
npm test

# 5. Start dev server (Express + Vite + Live WebSocket on port 3000)
npm run dev

# 6. Production build and execution
npm run build
NODE_ENV=production npm start
```

---

## 7. Code Review & Architecture Explainability

### Key Components
1. **`server/liveOrchestrator.ts`**:
   - Manages the bidirectional WebSocket bridge on `/ws/live`.
   - Bridges client 16kHz PCM audio and text into the Gemini Live API (`gemini-3.8-live`).
   - Routes tool calls dynamically across sub-agents: `workspace_agent`, `memory_agent`, `research_agent`, and `device_commands`.
   - Dispatches user confirmation dialogs for mutating actions (creating drafts, meetings, drive notes).

2. **`server/security.ts`**:
   - Centralizes Zod schemas for all REST and WebSocket inputs.
   - Handles Firebase ID token verification using Google's JWKS.
   - Enforces IDOR protection (`assertOwner`) and XSS sanitization (`sanitizePlainText`).
   - Provides `globalErrorHandler` for Express.

3. **`server/workspaceService.ts`**:
   - Executes authenticated Google Workspace REST requests (Gmail, Calendar, Drive, Docs) on behalf of the user using their OAuth token.
   - Sanitizes all returned summaries and fields before delivering to the client.

4. **`src/App.tsx`**:
   - Core React UI managing 3D holographic state, Web Audio 16kHz capture / 24kHz playback, wake-word detection, and memory drawer.
   - Uses zero `dangerouslySetInnerHTML` and stores zero secrets or permanent tokens in browser storage.
