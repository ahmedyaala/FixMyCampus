"""
Safe Database Migration Script for Smart Campus Upgrade
-------------------------------------------------------
Extends SQLite database with departments and staff tables,
and adds AI & assignment columns to complaints table.
All existing 39+ records are 100% preserved.
"""

import sqlite3
import os
from datetime import datetime
from classifier import classify_complaint, CATEGORY_DEPARTMENT_MAP

DB_PATH = os.path.join(os.path.dirname(__file__), "fixmycampus.db")

DEFAULT_DEPARTMENTS = [
    ("Electrical Maintenance", "ELEC", "Handles electrical repairs, wiring, lighting, fans, AC units, and generators."),
    ("Plumbing & Water Supply", "PLUMB", "Handles water supply, pipe leaks, taps, drainage, washrooms, and drinking water."),
    ("Civil & Estate Works", "CIVIL", "Maintains building structures, walls, masonry, doors, windows, and campus furniture."),
    ("IT Services & Network Admin", "IT", "Manages campus Wi-Fi, LAN connectivity, computing labs, audio/video systems, and projectors."),
    ("Housekeeping & Sanitation", "HOUSE", "Oversees campus hygiene, garbage collection, pest control, and cleanliness."),
    ("Academic Affairs", "ACAD", "Coordinates lecture hall facilities, classroom issues, schedules, and exam logistics."),
    ("Library & Lab Management", "LIBLAB", "Manages library resources, reading rooms, laboratory apparatus, and research facilities."),
    ("Campus Security & Safety", "SEC", "Oversees campus security, surveillance systems, fire equipment, and emergency response.")
]

def upgrade_database():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    cursor = conn.cursor()

    # 1. Create departments table
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS departments (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT UNIQUE NOT NULL,
            code TEXT UNIQUE NOT NULL,
            description TEXT DEFAULT '',
            created_at TEXT NOT NULL
        )
    """)

    # Pre-seed default operational departments if empty
    cursor.execute("SELECT COUNT(*) FROM departments")
    if cursor.fetchone()[0] == 0:
        now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        for name, code, desc in DEFAULT_DEPARTMENTS:
            cursor.execute(
                "INSERT INTO departments (name, code, description, created_at) VALUES (?, ?, ?, ?)",
                (name, code, desc, now_str)
            )
        print("Seeded 8 standard campus operational departments.")

    # 2. Create staff table (NO dummy staff created!)
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS staff (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            email TEXT UNIQUE NOT NULL,
            phone TEXT DEFAULT '',
            department_id INTEGER NOT NULL REFERENCES departments(id),
            skills TEXT DEFAULT '',
            availability TEXT NOT NULL DEFAULT 'Available',
            active INTEGER NOT NULL DEFAULT 1,
            created_at TEXT NOT NULL
        )
    """)

    # 3. Add AI and Assignment columns to complaints table
    cursor.execute("PRAGMA table_info(complaints)")
    existing_cols = [row[1] for row in cursor.fetchall()]

    new_columns = [
        ("predicted_category", "TEXT DEFAULT ''"),
        ("suggested_department", "TEXT DEFAULT ''"),
        ("priority", "TEXT DEFAULT 'Medium'"),
        ("ai_confidence", "REAL DEFAULT 0.0"),
        ("ai_review_status", "TEXT DEFAULT 'Auto-Classified'"),
        ("assigned_staff_id", "INTEGER"),
        ("assigned_department_id", "INTEGER"),
        ("assignment_status", "TEXT DEFAULT 'Unassigned'"),
        ("work_progress", "INTEGER DEFAULT 0")
    ]

    for col_name, col_def in new_columns:
        if col_name not in existing_cols:
            cursor.execute(f"ALTER TABLE complaints ADD COLUMN {col_name} {col_def}")
            print(f"Added column to complaints: {col_name}")

    # 4. Map department names to IDs for quick lookup
    cursor.execute("SELECT id, name FROM departments")
    dept_map = {row["name"]: row["id"] for row in cursor.fetchall()}

    # 5. Backfill existing complaints that lack AI classifications
    cursor.execute("SELECT * FROM complaints")
    complaints = cursor.fetchall()
    backfilled_count = 0

    for c in complaints:
        needs_update = False
        updates = {}

        if not c["predicted_category"]:
            ai_res = classify_complaint(c["issue_title"], c["issue_description"], c["issue_category"])
            updates["predicted_category"] = ai_res["category"]
            updates["suggested_department"] = ai_res["department"]
            updates["priority"] = ai_res["priority"]
            updates["ai_confidence"] = ai_res["confidence"]
            updates["ai_review_status"] = ai_res["review_status"]
            updates["assigned_department_id"] = dept_map.get(ai_res["department"])
            needs_update = True

        if not c["assignment_status"]:
            updates["assignment_status"] = "Assigned" if c["assigned_staff_id"] else "Unassigned"
            needs_update = True

        if c["work_progress"] is None or c["work_progress"] == 0:
            if c["status"] == "Resolved":
                updates["work_progress"] = 100
            elif c["status"] == "In Progress":
                updates["work_progress"] = 50
            else:
                updates["work_progress"] = 15
            needs_update = True

        if needs_update and updates:
            set_clause = ", ".join([f"{k} = ?" for k in updates.keys()])
            cursor.execute(f"UPDATE complaints SET {set_clause} WHERE id = ?", list(updates.values()) + [c["id"]])
            backfilled_count += 1

    conn.commit()
    conn.close()
    print(f"Database upgrade finished successfully! Backfilled {backfilled_count} existing complaints.")

if __name__ == "__main__":
    upgrade_database()
