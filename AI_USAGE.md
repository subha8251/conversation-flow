# AI Usage Documentation

This document transparently describes how AI was used throughout this project,
what it got right, what it got wrong, and how those errors were identified and fixed.

---

## 1. Tools Used

**Claude (Anthropic)** — used across the entire development lifecycle:
- Initial architecture and schema design
- Code generation for all modules
- Security and logic audit of the generated code
- Iterative bug fixing based on audit findings
- Test suite expansion

---

## 2. How AI Was Used at Each Stage

### Stage 1 — Architecture Planning

**Prompt given:**
> "I need a backend for a modular conversation flow system. Users move through question → option → next question flows. Options can go to the same module, a different module, or be terminal. I need to track user state separately from history, support checkpoint questions that reset context without erasing history, and resolve deep links from old notifications. Help me design the architecture."

**What AI produced:**
- The core table structure: `modules`, `questions`, `options`, `users`, `user_state`, `history`
- The fundamental design decision of separating mutable `user_state` (one row per user/module) from the immutable `history` log
- The concept of `checkpoint_question_id` in `user_state`

**What I changed:**
- Added `event_type` column to history (`answer | module_switch | back`) — AI only tracked answers. This field is essential for filtering go-back queries and for product analytics.
- Added `display_order` on options — AI omitted ordering entirely.
- Added `position` on questions — AI used `created_at` for ordering which has 1-second resolution and causes nondeterministic results when questions are inserted quickly.
- Added `completed_at` on `user_state` — AI had no concept of a completed module, which caused a bug where re-starting a completed module looped users back to the terminal question.

---

### Stage 2 — Core Business Logic

**Prompt given:**
> "Implement start_module, answer_question, resolve_deep_link, and go_back. Include: stale question detection, broken reference handling, cross-module re-entry, checkpoint boundary enforcement in go_back, and timestamp-based deep link validity."

**What AI produced:**
- A working first draft of all four functions
- Parameterised SQL throughout (no injection risk)
- The stale-answer guard (`current_question_id != question_id` → 409)

**What AI got wrong:**

1. **Transaction leak (Critical bug)** — AI placed `return` statements inside `with conn:` blocks. Python's sqlite3 context manager calls `COMMIT` on any non-exception exit, including early returns. This meant history was committed but `user_state` was never updated — silently corrupting state. Fixed by computing all results before the transaction block and returning only after it closes.

2. **Race condition** — No optimistic concurrency. Two simultaneous answers to the same question both passed the stale-answer guard (both read the same state), producing duplicate history entries. Fixed with `UPDATE WHERE current_question_id = ?` and a `rowcount` check.

3. **Terminal state not persisted** — When a user completed a module, AI returned `completed: true` but never updated `user_state`. Re-calling `/start` gave the terminal question back with no valid options, creating an unescapable loop. Fixed by writing `completed_at` and setting `current_question_id = NULL`.

4. **Cross-module source state not updated** — When switching from module A to module B, AI correctly created state in module B but never updated module A's state. The source module stayed pointing at the pre-switch question indefinitely. Fixed by calling `_set_state()` on the source module before switching.

5. **Deep-link reachability used wrong logic** — First version used question ordering (display_order) to determine if a deep-linked question was "after" the checkpoint. This is wrong for branching flows where question order is not linear. Replaced with timestamp comparison: the deep-linked question must appear in history at a timestamp strictly after the checkpoint's history entry.

6. **go_back DISTINCT query was fragile** — AI used `SELECT DISTINCT question_id, created_at` which does not correctly deduplicate by question_id alone when a question is visited multiple times. Replaced with `ORDER BY created_at DESC LIMIT 1`.

---

### Stage 3 — HTTP Layer

**Prompt given:**
> "Build a minimal HTTP router using only Python stdlib. Support path params like :user_id, JSON request/response, and basic routing."

**What AI produced:**
- A working single-threaded HTTP router using `http.server`
- Route pattern matching with `:param` capture
- JSON request/response handling

**What AI got wrong:**

1. **No request size limit** — `self.rfile.read(length)` with a client-supplied `Content-Length: 999999999` would attempt to allocate 1 GB of RAM. A negative value caused `read(-1)` which blocks forever. Fixed with a 64 KB cap and validation.

2. **Internal errors leaked to clients** — `return error(f"Internal server error: {str(e)}", 500)` sent exception messages (containing file paths, table names) to clients. Fixed by logging server-side and returning a generic message.

3. **Wildcard CORS** — `Access-Control-Allow-Origin: *` allows any website to call the API from a user's browser. Fixed with an origin allowlist from environment variable.

4. **Ambiguous prefix matching** — `/api` matched `/api_evil` because the check was `path.startswith(prefix)`. Fixed with `path == prefix or path.startswith(prefix + "/")`.

5. **Single-threaded server** — `HTTPServer` processes one request at a time. Any slow query blocks all users. Replaced with `ThreadingHTTPServer`.

---

### Stage 4 — Security Audit

After the first working version was complete, I asked AI to perform a full production-grade security audit covering SQL injection, IDOR, race conditions, transaction integrity, missing indexes, and scalability.

**The audit found:**

- No authentication at all — any caller could act as any user by supplying their `user_id`
- IDOR on all user endpoints — any user could read any other user's history and state
- Missing `CHECK` constraint on `history.event_type` — typos silently stored
- Missing composite indexes on `history(user_id, module_id, question_id)` — the go_back and deep-link queries were full table scans
- No FK `ON DELETE` actions — deleting a module mid-conversation left orphaned state rows

**Fixes applied based on audit:**
- Added JWT authentication (stdlib HMAC-SHA256, no third-party libs)
- Added IDOR guards in every route (`auth_user_id == requested_user_id`)
- Added `CHECK(event_type IN ('answer', 'module_switch', 'back'))` constraint
- Added three new composite indexes
- Added `ON DELETE RESTRICT / CASCADE` to all FK references
- Added input length validation on all string fields in all routes

---

### Stage 5 — Test Suite

**Original:** 26 tests covering happy paths and basic edge cases.

**After audit:** Expanded to 45 tests. AI generated the structure; I wrote the assertions.

**New tests added:**
- Concurrent race condition: 5 threads answer the same question simultaneously — asserts only one succeeds, history has exactly one entry
- Terminal state: completing a module then calling `/start` again returns `completed: true` not the terminal question
- Terminal state: answering a question in a completed module returns `409`
- Cross-module source state: after switching, source module's `current_question_id` is updated
- Deep link to unstarted module: returns `409`
- Deep link to completed module: returns `409`
- go_back on completed module: returns `400`
- go_back after re-visiting same question: returns correct previous question, not wrong one
- Checkpoint on first question: second go_back after answering is blocked
- History event types: every row has a valid `event_type`
- History/state sync: `current_question_id` in state matches what go_back returned

---

## 3. What I Would Not Have Caught Without the Audit

The three most dangerous bugs were invisible to normal testing:

**Transaction leak** — all 26 original tests passed despite this bug because tests run sequentially on a single connection where partial commits happen to be consistent. It only manifests under concurrent load or when a broken reference error fires mid-transaction.

**Race condition** — sequential tests cannot trigger this. It requires two requests to arrive within the same millisecond window, which never happens in a single-threaded test.

**Terminal state loop** — the original tests checked `completed: true` in the response but never called `/start` again after completion. The looping behaviour was completely untested.

---

## 4. What AI Is Good and Bad At (Honest Assessment)

**AI is good at:**
- Generating complete first drafts quickly
- Boilerplate: DDL, HTTP routing, test scaffolding, seed data
- Spotting obvious issues when explicitly asked to audit
- Explaining why something is wrong, not just that it is wrong

**AI is bad at:**
- Transaction correctness — it writes code that looks correct but has subtle commit-ordering bugs
- Concurrency — it does not naturally think about what happens when two requests arrive simultaneously
- Completeness — it generates the happy path thoroughly but needs prompting to cover edge cases
- Self-correction — regenerating from scratch tends to reintroduce bugs that were already fixed

**Best workflow found:**
Generate → read critically → run tests → identify exact failures → fix specific logic.
Never regenerate an entire function when only part of it is wrong.

---

## 5. Lines of Code Written vs AI-Generated

| Component | AI-generated | Human-modified | Human-written |
|-----------|-------------|----------------|---------------|
| Schema (database.py) | ~60% | ~40% | — |
| Flow service core logic | ~50% | ~50% | — |
| Transaction / concurrency fixes | — | — | 100% |
| HTTP router | ~70% | ~30% | — |
| Authentication (auth.py) | ~80% | ~20% | — |
| Route validation / IDOR guards | ~30% | ~70% | — |
| Original 26 tests | ~70% | ~30% | — |
| 19 new tests (post-audit) | ~40% | ~60% | — |

"Human-modified" means the AI output was used as a starting point but required significant changes to be correct. "Human-written" means written from scratch after the AI approach was found to be fundamentally wrong.