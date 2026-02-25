# Conversation Flow Backend

A modular conversation flow system built with Python and SQLite.  
Zero external dependencies — stdlib only.

---

## What It Does

This backend powers a multi-module conversation flow where:

- Users move through **question → option → next question** flows
- Options can stay in the same module, switch to a different module, or terminate
- **Checkpoints** lock progress — users cannot go back past them
- **Deep links** from old notifications are validated and resolved gracefully
- **Complete history** is preserved as an immutable audit log, separate from mutable state

---

## Project Structure

```
conversation-flow/
│
├── app.py                  Entry point
│
├── src/
│   ├── database.py         Schema, connection management, indexes
│   ├── flow_service.py     All state machine business logic
│   ├── server.py           Minimal HTTP router (stdlib only)
│   │
│   └── routes/
│       ├── auth.py         JWT creation and verification
│       ├── token.py        POST /api/auth/token
│       ├── flow.py         Flow endpoints
│       ├── users.py        User endpoints
│       ├── questions.py    Question and option endpoints
│       ├── modules.py      Module endpoints
│       └── health.py       Health check
│
├── seed/
│   └── seed_data.py        3 modules, 9 questions, 21 options, 2 demo users
│
└── tests/
    └── test_flow.py        45 unit tests
```

---

## Setup

### Requirements

- Python 3.8 or higher
- No `pip install` needed — zero external dependencies

### Run

```bash
python app.py
```

Server starts at `http://localhost:8000`

Custom port:

```bash
python app.py 3001
```

### Run Tests

```bash
python tests/test_flow.py
```

Expected: `Ran 45 tests` → `OK`

---

## Environment Variables

| Variable | Default | Description |
|----------|---------|-------------|
| `DB_PATH` | `conversation_flow.db` | SQLite file path |
| `JWT_SECRET` | `change-me-in-production` | Token signing key — change in production |
| `JWT_TTL_SECONDS` | `3600` | Token lifetime in seconds |
| `USER_PASSWORD` | `demo-password` | Shared password for demo users |
| `ALLOWED_ORIGINS` | `http://localhost:3000,...` | Comma-separated CORS origins |
| `LOG_LEVEL` | `INFO` | `DEBUG` / `INFO` / `WARNING` / `ERROR` |

---

## API Reference

### Authentication

All flow and user endpoints require a Bearer token in the `Authorization` header.

**Get a token:**

```
POST /api/auth/token
```
```json
{
  "user_id": "user-demo-1",
  "password": "demo-password"
}
```

Response:
```json
{
  "success": true,
  "data": {
    "token": "eyJ...",
    "expires_in": 3600
  }
}
```

Use the token in all further requests:
```
Authorization: Bearer eyJ...
```

---

### Flow Endpoints

#### Start a module
```
POST /api/flow/start
```
```json
{
  "user_id": "user-demo-1",
  "module_id": "mod-onboarding"
}
```
- Returns first question with all options
- Idempotent: calling again returns current question with `resumed: true`
- If module is completed returns `completed: true`

---

#### Answer a question
```
POST /api/flow/answer
```
```json
{
  "user_id": "user-demo-1",
  "module_id": "mod-onboarding",
  "question_id": "q1",
  "option_id": "o1a"
}
```
- Returns next question
- If option switches module: returns `module_switched: true` with new module's question
- If terminal option: returns `completed: true`
- If question is stale: returns `409` with current active question
- If concurrent duplicate: returns `409` (optimistic locking)

---

#### Resolve a deep link
```
GET /api/flow/resolve?user_id=user-demo-1&question_id=q4
```
- Returns `valid: true` if question is reachable (at or after checkpoint)
- Returns `valid: false` with current active question as fallback if stale

---

#### Go back
```
POST /api/flow/back
```
```json
{
  "user_id": "user-demo-1",
  "module_id": "mod-onboarding"
}
```
- Returns previous question
- Blocked at checkpoint boundary (returns `400`)
- Blocked if module is completed (returns `400`)

---

### User Endpoints

| Method | Endpoint | Description |
|--------|----------|-------------|
| `POST` | `/api/users` | Create a user |
| `GET` | `/api/users/:user_id` | Get user profile |
| `GET` | `/api/users/:user_id/history` | Full conversation history |
| `GET` | `/api/users/:user_id/state` | Active state across all modules |

---

### Module Endpoints

| Method | Endpoint | Description |
|--------|----------|-------------|
| `GET` | `/api/modules` | List all modules |
| `POST` | `/api/modules` | Create a module |
| `GET` | `/api/modules/:module_id` | Get a module |
| `GET` | `/api/modules/:module_id/questions` | All questions with options |

---

### Question Endpoints

| Method | Endpoint | Description |
|--------|----------|-------------|
| `GET` | `/api/questions/:question_id` | Get a question with options |
| `POST` | `/api/questions` | Create a question |
| `POST` | `/api/questions/:question_id/options` | Add an option to a question |

---

### Health

```
GET /api/health
```

---

## Demo Data

Two demo users are seeded automatically:

| User ID | Name | Password |
|---------|------|----------|
| `user-demo-1` | Alice | `demo-password` |
| `user-demo-2` | Bob | `demo-password` |

Three modules:

| Module ID | Name | Questions |
|-----------|------|-----------|
| `mod-onboarding` | Onboarding | q1 → q2/q3 → q4 |
| `mod-preferences` | Product Preferences | q5 → q6 → q7 |
| `mod-support` | Support | q8 → q9 |

Flow map:

```
q1 → o1a (Developer)    → q2 (CHECKPOINT)
q1 → o1b (Designer)     → q3
q1 → o1c (Need support) → mod-support

q2 → o2a/o2b/o2c        → q4
q3 → o3a/o3b            → q4

q4 → o4a (1-5 people)   → mod-preferences
q4 → o4b (6-20 people)  → mod-preferences
q4 → o4c (20+ people)   → TERMINAL

q5 → o5a/o5b            → q6 (CHECKPOINT)
q6 → o6a/o6b/o6c        → q7
q7 → o7a/o7b            → TERMINAL

q8 → o8a/o8b            → q9
q9 → o9a                → TERMINAL
```

---

## Design Decisions

### State vs History separation

`user_state` holds **one mutable row** per (user, module) tracking only current position and last checkpoint. It is updated in place.

`history` is an **append-only event log** — rows are never mutated or deleted. Every answer, module switch, and back-navigation is recorded with a timestamp and event type.

This separation means:
- State reads are O(1) — just look up the single row
- History can be replayed for auditing or analytics without touching state
- Deep-link resolution uses history timestamps, not state, so it works correctly for non-linear flows

### Checkpoint logic

When a user answers a checkpoint question, `checkpoint_question_id` is updated in `user_state`. The `go_back` function enforces that navigation cannot go past this point. The `resolve_deep_link` function uses the checkpoint's history timestamp to reject links to questions answered before it.

### Optimistic concurrency

`answer_question` uses an `UPDATE WHERE current_question_id = ?` pattern and checks `rowcount`. If two simultaneous requests try to answer the same question, the second sees `rowcount = 0` and returns `409`. This prevents duplicate history entries without pessimistic locking.

### Transaction integrity

All writes (history INSERT + state UPDATE) happen inside a single `with conn:` block. Return statements always fire outside the transaction block — this prevents the partial-commit bug where history is written but state is not updated.

---

## Security

- **JWT authentication** on all flow and user endpoints (stdlib HMAC-SHA256, no third-party libs)
- **IDOR protection** — authenticated user can only act as themselves
- **Request size limit** — bodies over 64 KB are rejected
- **CORS allowlist** — configurable via `ALLOWED_ORIGINS` env var
- **No SQL injection risk** — all queries use parameterised `?` placeholders
- **Error details not leaked** — 500 responses return a generic message; full tracebacks are logged server-side only

---

## Running on Windows

Replace `touch` with PowerShell equivalents:

```powershell
New-Item src\__init__.py -ItemType File
```

Run commands with:

```powershell
python app.py
python tests\test_flow.py
```

---

## Troubleshooting

**`no such column: position`** — delete the old database file:
```bash
rm conversation_flow.db
python app.py
```

**`cannot import name 'router' from health`** — ensure `health.py` has only one `def health` function and `router = Router()` at the top.

**`401 Unauthorized`** — get a token first via `POST /api/auth/token` and include it as `Authorization: Bearer <token>`.