"""
Seed realistic sample data for demonstration and manual testing.

Flow overview:
  Module A: "Onboarding" — 4 questions
    Q1 → Q2 (developer) or Q3 (designer) or cross-module to Support
    Q2 (checkpoint) → Q4
    Q3 → Q4
    Q4 → terminal (20+ people) OR cross-module to Preferences

  Module B: "Product Preferences" — 3 questions
    Q5 → Q6
    Q6 (checkpoint) → Q7
    Q7 → terminal

  Module C: "Support" — 2 questions (reachable via cross-module option)
    Q8 → Q9
    Q9 → terminal

Notes:
  - `position` is the authoritative ordering column; `created_at` is a fallback.
  - The terminal option on Q4 (o4c) genuinely ends the onboarding module.
    Clients receiving `completed: true` should NOT call /start again on this
    module — they should instead surface a "flow complete" screen.
"""

from src.database import get_conn, close_conn


MODULES = [
    {"id": "mod-onboarding",   "name": "Onboarding",         "description": "Welcome flow"},
    {"id": "mod-preferences",  "name": "Product Preferences", "description": "Understand user needs"},
    {"id": "mod-support",      "name": "Support",             "description": "Help and troubleshooting"},
]

QUESTIONS = [
    # Module A  (position makes ordering deterministic)
    {"id": "q1", "module_id": "mod-onboarding",  "position": 0, "text": "Welcome! What best describes your role?",     "is_checkpoint": 0},
    {"id": "q2", "module_id": "mod-onboarding",  "position": 1, "text": "As a developer, what's your main language?",  "is_checkpoint": 1},
    {"id": "q3", "module_id": "mod-onboarding",  "position": 2, "text": "As a designer, what tools do you use?",       "is_checkpoint": 0},
    {"id": "q4", "module_id": "mod-onboarding",  "position": 3, "text": "Great! What's your team size?",               "is_checkpoint": 0},
    # Module B
    {"id": "q5", "module_id": "mod-preferences", "position": 0, "text": "Which product area interests you most?",      "is_checkpoint": 0},
    {"id": "q6", "module_id": "mod-preferences", "position": 1, "text": "What is your budget range?",                  "is_checkpoint": 1},
    {"id": "q7", "module_id": "mod-preferences", "position": 2, "text": "How soon do you need to start?",              "is_checkpoint": 0},
    # Module C
    {"id": "q8", "module_id": "mod-support",     "position": 0, "text": "What kind of support do you need?",           "is_checkpoint": 0},
    {"id": "q9", "module_id": "mod-support",     "position": 1, "text": "Can you describe the issue in one sentence?", "is_checkpoint": 0},
]

OPTIONS = [
    # q1 → q2 | q3 | cross-module to support
    {"id": "o1a", "question_id": "q1", "text": "Developer",            "next_question_id": "q2",             "display_order": 0},
    {"id": "o1b", "question_id": "q1", "text": "Designer",             "next_question_id": "q3",             "display_order": 1},
    {"id": "o1c", "question_id": "q1", "text": "I need support first", "next_module_id":  "mod-support",     "display_order": 2},
    # q2 (checkpoint) → q4
    {"id": "o2a", "question_id": "q2", "text": "Python",               "next_question_id": "q4",             "display_order": 0},
    {"id": "o2b", "question_id": "q2", "text": "JS/TS",                "next_question_id": "q4",             "display_order": 1},
    {"id": "o2c", "question_id": "q2", "text": "Other",                "next_question_id": "q4",             "display_order": 2},
    # q3 → q4
    {"id": "o3a", "question_id": "q3", "text": "Figma",                "next_question_id": "q4",             "display_order": 0},
    {"id": "o3b", "question_id": "q3", "text": "Sketch",               "next_question_id": "q4",             "display_order": 1},
    # q4 → preferences (cross-module) or terminal
    {"id": "o4a", "question_id": "q4", "text": "1–5 people",           "next_module_id":  "mod-preferences", "display_order": 0},
    {"id": "o4b", "question_id": "q4", "text": "6–20 people",          "next_module_id":  "mod-preferences", "display_order": 1},
    {"id": "o4c", "question_id": "q4", "text": "20+ people",           "next_question_id": None,             "display_order": 2},  # terminal
    # q5 → q6
    {"id": "o5a", "question_id": "q5", "text": "Analytics",            "next_question_id": "q6",             "display_order": 0},
    {"id": "o5b", "question_id": "q5", "text": "Collaboration",        "next_question_id": "q6",             "display_order": 1},
    # q6 (checkpoint) → q7
    {"id": "o6a", "question_id": "q6", "text": "Under $500/mo",        "next_question_id": "q7",             "display_order": 0},
    {"id": "o6b", "question_id": "q6", "text": "$500–$2000/mo",        "next_question_id": "q7",             "display_order": 1},
    {"id": "o6c", "question_id": "q6", "text": "Enterprise",           "next_question_id": "q7",             "display_order": 2},
    # q7 → terminal
    {"id": "o7a", "question_id": "q7", "text": "Immediately",          "next_question_id": None,             "display_order": 0},
    {"id": "o7b", "question_id": "q7", "text": "Within 3 months",      "next_question_id": None,             "display_order": 1},
    # q8 → q9
    {"id": "o8a", "question_id": "q8", "text": "Technical issue",      "next_question_id": "q9",             "display_order": 0},
    {"id": "o8b", "question_id": "q8", "text": "Billing query",        "next_question_id": "q9",             "display_order": 1},
    # q9 → terminal
    {"id": "o9a", "question_id": "q9", "text": "Done",                 "next_question_id": None,             "display_order": 0},
]

DEMO_USERS = [
    {"id": "user-demo-1", "name": "Alice"},
    {"id": "user-demo-2", "name": "Bob"},
]


def seed():
    conn = get_conn()

    existing = conn.execute("SELECT id FROM modules LIMIT 1").fetchone()
    if existing:
        close_conn(conn)
        print("  Seed data already present — skipping.")
        return

    with conn:
        for m in MODULES:
            conn.execute(
                "INSERT OR IGNORE INTO modules (id, name, description) VALUES (?, ?, ?)",
                (m["id"], m["name"], m.get("description"))
            )
        for q in QUESTIONS:
            conn.execute(
                """INSERT OR IGNORE INTO questions
                   (id, module_id, text, is_checkpoint, position)
                   VALUES (?, ?, ?, ?, ?)""",
                (q["id"], q["module_id"], q["text"], q["is_checkpoint"], q["position"])
            )
        for o in OPTIONS:
            conn.execute(
                """INSERT OR IGNORE INTO options
                   (id, question_id, text, next_question_id, next_module_id, display_order)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                (o["id"], o["question_id"], o["text"],
                 o.get("next_question_id"), o.get("next_module_id"),
                 o.get("display_order", 0))
            )
        for u in DEMO_USERS:
            conn.execute(
                "INSERT OR IGNORE INTO users (id, name) VALUES (?, ?)",
                (u["id"], u["name"])
            )

    close_conn(conn)
    print(f"  Seeded {len(MODULES)} modules, {len(QUESTIONS)} questions, "
          f"{len(OPTIONS)} options, {len(DEMO_USERS)} demo users.")