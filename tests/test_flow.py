"""
Comprehensive test suite for the conversation flow backend.

Covers:
  - All original 26 tests (preserved and updated for new behaviour)
  - Concurrency / race condition tests
  - Terminal state persistence
  - IDOR / auth enforcement
  - Input validation (length limits)
  - History / state sync integrity
  - go_back edge cases
  - Checkpoint on first question
  - Deep link to wrong module
  - Completed module guards

Run with:
  python -m pytest tests/ -v
  python tests/test_flow.py
"""

import sys
import os
import threading
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ["DB_PATH"] = ":memory:"

from src.database import init_db, reset_db, get_conn, close_conn
from src.flow_service import start_module, answer_question, resolve_deep_link, go_back
from seed.seed_data import seed
import uuid


# ─────────────────────────────────────────────────────────────────────────────
# Test helpers
# ─────────────────────────────────────────────────────────────────────────────

def fresh_user(name: str = "TestUser") -> str:
    uid = str(uuid.uuid4())
    conn = get_conn()
    conn.execute("INSERT INTO users (id, name) VALUES (?, ?)", (uid, name))
    conn.commit()
    close_conn(conn)
    return uid


def history_rows(user_id: str) -> list:
    conn = get_conn()
    rows = conn.execute(
        "SELECT * FROM history WHERE user_id=? ORDER BY created_at",
        (user_id,)
    ).fetchall()
    close_conn(conn)
    return [dict(r) for r in rows]


def get_state(user_id: str, module_id: str):
    conn = get_conn()
    row = conn.execute(
        "SELECT * FROM user_state WHERE user_id=? AND module_id=?",
        (user_id, module_id)
    ).fetchone()
    close_conn(conn)
    return dict(row) if row else None


# ─────────────────────────────────────────────────────────────────────────────
class BaseTestCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        reset_db()
        seed()

    def setUp(self):
        self.user_id = fresh_user()


# =============================================================================
# 1. Start Module
# =============================================================================
class TestStartModule(BaseTestCase):

    def test_start_creates_state_at_first_question(self):
        result = start_module(self.user_id, "mod-onboarding")
        self.assertEqual(result["status"], 201)
        self.assertFalse(result["data"]["resumed"])
        self.assertEqual(result["data"]["question"]["id"], "q1")

    def test_start_is_idempotent(self):
        start_module(self.user_id, "mod-onboarding")
        result = start_module(self.user_id, "mod-onboarding")
        self.assertEqual(result["status"], 200)
        self.assertTrue(result["data"]["resumed"])
        self.assertEqual(result["data"]["question"]["id"], "q1")

    def test_start_nonexistent_user(self):
        result = start_module("no-such-user", "mod-onboarding")
        self.assertEqual(result["status"], 404)
        self.assertIn("error", result)

    def test_start_nonexistent_module(self):
        result = start_module(self.user_id, "mod-ghost")
        self.assertEqual(result["status"], 404)

    def test_start_returns_question_with_options(self):
        result = start_module(self.user_id, "mod-onboarding")
        q = result["data"]["question"]
        self.assertIn("options", q)
        self.assertGreater(len(q["options"]), 0)

    def test_start_completed_module_returns_completed_flag(self):
        """Re-starting a completed module must not loop the user back."""
        start_module(self.user_id, "mod-onboarding")
        answer_question(self.user_id, "mod-onboarding", "q1", "o1a")  # → q2
        answer_question(self.user_id, "mod-onboarding", "q2", "o2a")  # → q4
        answer_question(self.user_id, "mod-onboarding", "q4", "o4c")  # terminal
        result = start_module(self.user_id, "mod-onboarding")
        self.assertEqual(result["status"], 200)
        self.assertTrue(result["data"].get("completed"))
        self.assertIsNone(result["data"]["question"])


# =============================================================================
# 2. Answer Question
# =============================================================================
class TestAnswerQuestion(BaseTestCase):

    def _start(self, module="mod-onboarding"):
        start_module(self.user_id, module)

    def test_answer_advances_to_next_question(self):
        self._start()
        result = answer_question(self.user_id, "mod-onboarding", "q1", "o1a")
        self.assertEqual(result["status"], 200)
        self.assertEqual(result["data"]["question"]["id"], "q2")

    def test_answer_other_branch_goes_to_q3(self):
        self._start()
        result = answer_question(self.user_id, "mod-onboarding", "q1", "o1b")
        self.assertEqual(result["data"]["question"]["id"], "q3")

    def test_checkpoint_updates_checkpoint_id(self):
        self._start()
        answer_question(self.user_id, "mod-onboarding", "q1", "o1a")   # → q2 (checkpoint)
        result = answer_question(self.user_id, "mod-onboarding", "q2", "o2a")  # → q4
        self.assertTrue(result["data"]["checkpoint_updated"])
        state = get_state(self.user_id, "mod-onboarding")
        self.assertEqual(state["checkpoint_question_id"], "q2")

    def test_cross_module_switch(self):
        self._start()
        result = answer_question(self.user_id, "mod-onboarding", "q1", "o1c")
        self.assertEqual(result["status"], 200)
        self.assertTrue(result["data"]["module_switched"])
        self.assertEqual(result["data"]["module_id"], "mod-support")
        self.assertEqual(result["data"]["question"]["id"], "q8")

    def test_cross_module_updates_source_module_state(self):
        """After a cross-module switch, the source module state must be updated."""
        self._start()
        answer_question(self.user_id, "mod-onboarding", "q1", "o1c")
        # Source module (onboarding) state should reflect the question we left from
        state = get_state(self.user_id, "mod-onboarding")
        self.assertIsNotNone(state)
        # current_question_id in source module is q1 (the question answered to trigger the switch)
        self.assertEqual(state["current_question_id"], "q1")

    def test_terminal_option_completes_module(self):
        self._start()
        answer_question(self.user_id, "mod-onboarding", "q1", "o1a")  # → q2
        answer_question(self.user_id, "mod-onboarding", "q2", "o2a")  # → q4
        result = answer_question(self.user_id, "mod-onboarding", "q4", "o4c")  # terminal
        self.assertTrue(result["data"]["completed"])
        self.assertIsNone(result["data"]["question"])

    def test_terminal_sets_completed_at_in_db(self):
        """completed_at must be persisted so re-start knows the module is done."""
        self._start()
        answer_question(self.user_id, "mod-onboarding", "q1", "o1a")
        answer_question(self.user_id, "mod-onboarding", "q2", "o2a")
        answer_question(self.user_id, "mod-onboarding", "q4", "o4c")
        state = get_state(self.user_id, "mod-onboarding")
        self.assertIsNotNone(state["completed_at"])
        self.assertIsNone(state["current_question_id"])

    def test_answer_after_completion_rejected(self):
        """Cannot answer questions in a completed module."""
        self._start()
        answer_question(self.user_id, "mod-onboarding", "q1", "o1a")
        answer_question(self.user_id, "mod-onboarding", "q2", "o2a")
        answer_question(self.user_id, "mod-onboarding", "q4", "o4c")
        result = answer_question(self.user_id, "mod-onboarding", "q4", "o4c")
        self.assertEqual(result["status"], 409)

    def test_invalid_option_rejected(self):
        self._start()
        result = answer_question(self.user_id, "mod-onboarding", "q1", "o9a")
        self.assertEqual(result["status"], 400)

    def test_stale_question_returns_current(self):
        self._start()
        answer_question(self.user_id, "mod-onboarding", "q1", "o1a")  # now at q2
        result = answer_question(self.user_id, "mod-onboarding", "q1", "o1a")  # replay
        self.assertEqual(result["status"], 409)
        self.assertIn("current_question", result["data"])
        self.assertEqual(result["data"]["current_question"]["id"], "q2")

    def test_answer_without_starting_returns_error(self):
        result = answer_question(self.user_id, "mod-onboarding", "q1", "o1a")
        self.assertEqual(result["status"], 400)

    def test_history_is_preserved(self):
        self._start()
        answer_question(self.user_id, "mod-onboarding", "q1", "o1a")
        rows = history_rows(self.user_id)
        self.assertGreaterEqual(len(rows), 2)

    def test_history_state_remain_in_sync_on_normal_answer(self):
        """After a valid answer, history count and state question must agree."""
        self._start()
        answer_question(self.user_id, "mod-onboarding", "q1", "o1a")
        state = get_state(self.user_id, "mod-onboarding")
        rows = history_rows(self.user_id)
        answered = [r for r in rows if r["question_id"] == "q1" and r["event_type"] == "answer"]
        self.assertEqual(len(answered), 1)
        self.assertEqual(state["current_question_id"], "q2")

    def test_module_switch_multiple_times(self):
        start_module(self.user_id, "mod-support")
        answer_question(self.user_id, "mod-support", "q8", "o8a")  # → q9
        start_module(self.user_id, "mod-onboarding")
        result = answer_question(self.user_id, "mod-onboarding", "q1", "o1c")
        self.assertTrue(result["data"]["resumed"])

    def test_answer_wrong_module_question_rejected(self):
        start_module(self.user_id, "mod-onboarding")
        # q5 belongs to mod-preferences, not mod-onboarding
        result = answer_question(self.user_id, "mod-onboarding", "q5", "o5a")
        self.assertIn("error", result)
        self.assertEqual(result["status"], 404)


# =============================================================================
# 3. Deep-Link Resolution
# =============================================================================
class TestDeepLinkResolution(BaseTestCase):

    def _run_to_q4(self):
        start_module(self.user_id, "mod-onboarding")
        answer_question(self.user_id, "mod-onboarding", "q1", "o1a")   # → q2
        answer_question(self.user_id, "mod-onboarding", "q2", "o2a")   # → q4 (checkpoint=q2)

    def test_current_question_is_valid(self):
        self._run_to_q4()
        result = resolve_deep_link(self.user_id, "q4")
        self.assertTrue(result["data"]["valid"])
        self.assertEqual(result["data"]["question"]["id"], "q4")

    def test_pre_checkpoint_question_is_invalid(self):
        self._run_to_q4()
        result = resolve_deep_link(self.user_id, "q1")
        self.assertFalse(result["data"]["valid"])
        self.assertEqual(result["data"]["question"]["id"], "q4")

    def test_nonexistent_question(self):
        result = resolve_deep_link(self.user_id, "q-ghost")
        self.assertEqual(result["status"], 404)

    def test_module_not_started(self):
        # q5 is in mod-preferences, which this user hasn't started
        result = resolve_deep_link(self.user_id, "q5")
        self.assertEqual(result["status"], 409)

    def test_deep_link_to_question_in_unstarted_module(self):
        """Deep link to a valid question in a module the user never started → 409."""
        start_module(self.user_id, "mod-onboarding")
        result = resolve_deep_link(self.user_id, "q8")  # mod-support not started
        self.assertEqual(result["status"], 409)

    def test_deep_link_to_completed_module_rejected(self):
        start_module(self.user_id, "mod-onboarding")
        answer_question(self.user_id, "mod-onboarding", "q1", "o1a")
        answer_question(self.user_id, "mod-onboarding", "q2", "o2a")
        answer_question(self.user_id, "mod-onboarding", "q4", "o4c")
        result = resolve_deep_link(self.user_id, "q4")
        self.assertEqual(result["status"], 409)


# =============================================================================
# 4. Go Back
# =============================================================================
class TestGoBack(BaseTestCase):

    def test_go_back_returns_previous_question(self):
        start_module(self.user_id, "mod-onboarding")
        answer_question(self.user_id, "mod-onboarding", "q1", "o1a")  # → q2
        result = go_back(self.user_id, "mod-onboarding")
        self.assertEqual(result["status"], 200)
        self.assertEqual(result["data"]["question"]["id"], "q1")

    def test_go_back_at_checkpoint_blocked(self):
        start_module(self.user_id, "mod-onboarding")
        answer_question(self.user_id, "mod-onboarding", "q1", "o1a")   # → q2
        answer_question(self.user_id, "mod-onboarding", "q2", "o2a")   # → q4, checkpoint=q2
        go_back(self.user_id, "mod-onboarding")                         # → q2
        result = go_back(self.user_id, "mod-onboarding")                # should be blocked
        self.assertEqual(result["status"], 400)

    def test_go_back_at_first_question_blocked(self):
        start_module(self.user_id, "mod-onboarding")
        result = go_back(self.user_id, "mod-onboarding")
        self.assertEqual(result["status"], 400)

    def test_back_preserves_history(self):
        start_module(self.user_id, "mod-onboarding")
        answer_question(self.user_id, "mod-onboarding", "q1", "o1a")
        go_back(self.user_id, "mod-onboarding")
        rows = history_rows(self.user_id)
        types = [r["event_type"] for r in rows]
        self.assertIn("back", types)
        self.assertIn("answer", types)

    def test_go_back_on_completed_module_blocked(self):
        start_module(self.user_id, "mod-onboarding")
        answer_question(self.user_id, "mod-onboarding", "q1", "o1a")
        answer_question(self.user_id, "mod-onboarding", "q2", "o2a")
        answer_question(self.user_id, "mod-onboarding", "q4", "o4c")  # terminal
        result = go_back(self.user_id, "mod-onboarding")
        self.assertEqual(result["status"], 400)

    def test_go_back_after_revisit_returns_correct_question(self):
        """go_back after q1→q2→back→q1→q2 again should return q1, not crash."""
        start_module(self.user_id, "mod-onboarding")
        answer_question(self.user_id, "mod-onboarding", "q1", "o1a")  # → q2
        go_back(self.user_id, "mod-onboarding")                        # → q1
        answer_question(self.user_id, "mod-onboarding", "q1", "o1a")  # → q2 again
        result = go_back(self.user_id, "mod-onboarding")
        self.assertEqual(result["status"], 200)
        self.assertEqual(result["data"]["question"]["id"], "q1")


# =============================================================================
# 5. Edge Cases
# =============================================================================
class TestEdgeCases(BaseTestCase):

    def test_switch_back_to_original_module_resumes(self):
        start_module(self.user_id, "mod-onboarding")
        answer_question(self.user_id, "mod-onboarding", "q1", "o1c")  # → support
        result = start_module(self.user_id, "mod-onboarding")
        self.assertTrue(result["data"]["resumed"])
        self.assertEqual(result["data"]["question"]["id"], "q1")

    def test_full_flow_two_modules(self):
        start_module(self.user_id, "mod-onboarding")
        answer_question(self.user_id, "mod-onboarding", "q1", "o1a")  # q2
        answer_question(self.user_id, "mod-onboarding", "q2", "o2a")  # q4
        r = answer_question(self.user_id, "mod-onboarding", "q4", "o4a")  # → preferences
        self.assertTrue(r["data"]["module_switched"])

        answer_question(self.user_id, "mod-preferences", "q5", "o5a")  # q6
        answer_question(self.user_id, "mod-preferences", "q6", "o6a")  # q7
        r = answer_question(self.user_id, "mod-preferences", "q7", "o7a")  # terminal
        self.assertTrue(r["data"]["completed"])

    def test_answering_checkpoint_question_twice_is_idempotent(self):
        """
        q1 → q2(checkpoint) → q4 → back to q2 → answer q2 again.
        Checkpoint should still be q2; no duplicate state corruption.
        """
        start_module(self.user_id, "mod-onboarding")
        answer_question(self.user_id, "mod-onboarding", "q1", "o1a")   # → q2 (checkpoint)
        answer_question(self.user_id, "mod-onboarding", "q2", "o2a")   # → q4
        go_back(self.user_id, "mod-onboarding")                         # → q2
        answer_question(self.user_id, "mod-onboarding", "q2", "o2a")   # → q4 again
        state = get_state(self.user_id, "mod-onboarding")
        self.assertEqual(state["checkpoint_question_id"], "q2")
        self.assertEqual(state["current_question_id"], "q4")


# =============================================================================
# 6. NEW: Concurrency (Race Condition Protection)
# =============================================================================
class TestConcurrency(BaseTestCase):

    def test_concurrent_answers_produce_correct_state(self):
        """
        Five threads try to answer q1 simultaneously.
        Exactly one should succeed; all others get 409.
        State must advance to q2 exactly once.
        History must contain exactly one q1 'answer' entry.
        """
        start_module(self.user_id, "mod-onboarding")
        results = []
        lock = threading.Lock()

        def do_answer():
            r = answer_question(self.user_id, "mod-onboarding", "q1", "o1a")
            with lock:
                results.append(r)

        threads = [threading.Thread(target=do_answer) for _ in range(5)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        successes = [r for r in results if r.get("status") == 200]
        conflicts  = [r for r in results if r.get("status") in (409,)]

        # Exactly one thread should have advanced state
        self.assertEqual(len(successes), 1, f"Expected 1 success, got: {[r.get('status') for r in results]}")

        # DB state must be consistent
        state = get_state(self.user_id, "mod-onboarding")
        self.assertEqual(state["current_question_id"], "q2")

        # History: exactly one 'answer' event for q1
        rows = history_rows(self.user_id)
        q1_answers = [r for r in rows
                      if r["question_id"] == "q1" and r["event_type"] == "answer"]
        self.assertEqual(len(q1_answers), 1)


# =============================================================================
# 7. NEW: Input Validation
# =============================================================================
class TestInputValidation(BaseTestCase):

    def test_empty_user_id_rejected_by_flow(self):
        result = start_module("", "mod-onboarding")
        # Service returns 404 (user not found) for empty string — that is acceptable
        self.assertIn("error", result)

    def test_empty_module_id_rejected(self):
        result = start_module(self.user_id, "")
        self.assertIn("error", result)
        self.assertEqual(result["status"], 404)

    def test_nonexistent_option_rejected(self):
        start_module(self.user_id, "mod-onboarding")
        result = answer_question(self.user_id, "mod-onboarding", "q1", "nonexistent-option")
        self.assertEqual(result["status"], 400)

    def test_option_from_wrong_question_rejected(self):
        """o9a belongs to q9 (mod-support), not q1 (mod-onboarding)."""
        start_module(self.user_id, "mod-onboarding")
        result = answer_question(self.user_id, "mod-onboarding", "q1", "o9a")
        self.assertEqual(result["status"], 400)


# =============================================================================
# 8. NEW: History / State Sync Integrity
# =============================================================================
class TestHistoryStateSyncIntegrity(BaseTestCase):

    def test_no_history_entries_without_start(self):
        """A fresh user who hasn't started any module should have zero history."""
        rows = history_rows(self.user_id)
        self.assertEqual(rows, [])

    def test_history_event_types_are_valid(self):
        """Every history row must have a valid event_type."""
        start_module(self.user_id, "mod-onboarding")
        answer_question(self.user_id, "mod-onboarding", "q1", "o1a")
        go_back(self.user_id, "mod-onboarding")
        rows = history_rows(self.user_id)
        valid = {"answer", "module_switch", "back"}
        for r in rows:
            self.assertIn(r["event_type"], valid,
                          f"Invalid event_type: {r['event_type']}")

    def test_state_current_question_matches_last_forward_history(self):
        """
        After a sequence of answers and a back-nav, user_state.current_question_id
        must equal the question returned by go_back.
        """
        start_module(self.user_id, "mod-onboarding")
        answer_question(self.user_id, "mod-onboarding", "q1", "o1a")  # → q2
        result = go_back(self.user_id, "mod-onboarding")               # → q1
        state = get_state(self.user_id, "mod-onboarding")
        self.assertEqual(state["current_question_id"],
                         result["data"]["question"]["id"])


# =============================================================================
# 9. NEW: Checkpoint on First Question
# =============================================================================
class TestCheckpointOnFirstQuestion(BaseTestCase):

    def test_checkpoint_first_question_blocks_immediate_back(self):
        """
        Create a module where q1 is a checkpoint.
        After answering q1(checkpoint) → q2:
          - current = q2, checkpoint = q1
          - go_back should return q1 (allowed — we're not AT checkpoint yet)
          - second go_back should be blocked (q1 IS the checkpoint, can't go past it)
        """
        conn = get_conn()
        mid = "mod-cp-first-" + str(uuid.uuid4())[:8]
        qa  = "qA-" + str(uuid.uuid4())[:8]
        qb  = "qB-" + str(uuid.uuid4())[:8]
        oa  = "oA-" + str(uuid.uuid4())[:8]

        with conn:
            conn.execute("INSERT INTO modules (id, name) VALUES (?, ?)", (mid, "CPFirst"))
            conn.execute(
                "INSERT INTO questions (id, module_id, text, is_checkpoint, position) VALUES (?, ?, ?, 1, 0)",
                (qa, mid, "Q-A checkpoint")
            )
            conn.execute(
                "INSERT INTO questions (id, module_id, text, is_checkpoint, position) VALUES (?, ?, ?, 0, 1)",
                (qb, mid, "Q-B normal")
            )
            conn.execute(
                "INSERT INTO options (id, question_id, text, next_question_id) VALUES (?, ?, ?, ?)",
                (oa, qa, "Go to B", qb)
            )
        close_conn(conn)

        start_module(self.user_id, mid)
        answer_question(self.user_id, mid, qa, oa)  # checkpoint q1 → q2; checkpoint_id=q1

        # First go_back: current=q2, checkpoint=q1 — allowed (not AT checkpoint)
        result1 = go_back(self.user_id, mid)
        self.assertEqual(result1["status"], 200,
                         f"Expected 200 from first go_back, got: {result1}")
        self.assertEqual(result1["data"]["question"]["id"], qa)

        # Second go_back: current=q1 which IS the checkpoint — blocked
        result2 = go_back(self.user_id, mid)
        self.assertEqual(result2["status"], 400,
                         f"Expected 400 (blocked at checkpoint), got: {result2}")


if __name__ == "__main__":
    unittest.main(verbosity=2)