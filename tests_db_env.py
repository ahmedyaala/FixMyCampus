"""
Isolated test database and upload-folder bootstrap for FixMyCampus automated tests.
Import this module BEFORE importing `app` in test files so automated test runs never
read-write or pollute the real `fixmycampus.db` or `static/uploads/` directory.
"""

import atexit
import os
import secrets
import shutil
import sqlite3
import tempfile

if not os.environ.get("SECRET_KEY", "").strip():
    os.environ["SECRET_KEY"] = secrets.token_hex(32)

_ROOT_DIR = os.path.dirname(os.path.abspath(__file__))
_REAL_DB = os.path.join(_ROOT_DIR, "fixmycampus.db")

if os.environ.get("FMC_TEST_ISOLATED") != "1":
    _TEST_TMP_DIR = tempfile.mkdtemp(prefix="fmc_test_env_")
    TEST_DB_PATH = os.path.join(_TEST_TMP_DIR, "test_fixmycampus.db")
    _TEST_UPLOADS = os.path.join(_TEST_TMP_DIR, "uploads")
    _TEST_RECEIPTS = os.path.join(_TEST_TMP_DIR, "private_uploads", "receipts")
    _TEST_EVIDENCE = os.path.join(_TEST_TMP_DIR, "private_uploads", "grievance_evidence")
    os.makedirs(_TEST_UPLOADS, exist_ok=True)
    os.makedirs(_TEST_RECEIPTS, exist_ok=True)
    os.makedirs(_TEST_EVIDENCE, exist_ok=True)

    if os.path.isfile(_REAL_DB):
        src = sqlite3.connect(f"file:{_REAL_DB}?mode=ro", uri=True)
        dst = sqlite3.connect(TEST_DB_PATH)
        with dst:
            src.backup(dst)
        dst.close()
        src.close()

    os.environ["DATABASE_PATH"] = TEST_DB_PATH
    os.environ["UPLOAD_FOLDER"] = _TEST_UPLOADS
    os.environ["RECEIPT_FOLDER"] = _TEST_RECEIPTS
    os.environ["EVIDENCE_FOLDER"] = _TEST_EVIDENCE
    os.environ["FMC_TEST_ISOLATED"] = "1"

    def _cleanup_test_env():
        shutil.rmtree(_TEST_TMP_DIR, ignore_errors=True)

    atexit.register(_cleanup_test_env)
else:
    TEST_DB_PATH = os.environ["DATABASE_PATH"]


def ensure_test_fixture_complaints():
    """Seeds synthetic complaint fixtures strictly into the temporary test database when needed."""
    if os.path.abspath(TEST_DB_PATH) == os.path.abspath(_REAL_DB):
        raise RuntimeError("Refusing to seed test fixtures into the production database!")
    if not os.path.isfile(TEST_DB_PATH):
        return

    conn = sqlite3.connect(TEST_DB_PATH)
    conn.row_factory = sqlite3.Row
    cols = {r[1] for r in conn.execute("PRAGMA table_info(complaints)").fetchall()}
    if not cols:
        conn.close()
        return

    if not conn.execute("SELECT 1 FROM complaints WHERE tracking_id = 'AITM-14C2F17B'").fetchone():
        conn.execute(
            """
            INSERT OR IGNORE INTO complaints (
                id, tracking_id, student_name, student_email, issue_title, issue_description,
                issue_category, campus_location, status, submitted_at, predicted_category,
                suggested_department, priority, ai_confidence, ai_review_status, priority_source,
                priority_reason, work_progress
            ) VALUES (
                1, 'AITM-14C2F17B', 'Amina Khan', 'amina.k@campus.edu',
                'Flickering ceiling light in Seminar Hall',
                'The front projector area lights keep blinking constantly, making lectures difficult.',
                'Electrical and Electronics', 'Main Academic Block, 3rd Floor, Room 305',
                'Pending', 'November 22, 2026 at 11:42 AM', 'Electrical and Electronics',
                'Electrical Maintenance', 'Critical', 0.92, 'Auto-Classified', 'Safety Rule',
                'Critical safety hazard test fixture.', 20
            )
            """
        )

    if not conn.execute("SELECT 1 FROM complaints WHERE tracking_id = 'AITM-CE6E9EE6'").fetchone():
        conn.execute(
            """
            INSERT OR IGNORE INTO complaints (
                tracking_id, student_name, student_email, issue_title, issue_description,
                issue_category, campus_location, status, submitted_at, predicted_category,
                suggested_department, priority, ai_confidence, ai_review_status, priority_source,
                priority_reason, work_progress
            ) VALUES (
                'AITM-CE6E9EE6', 'Ahmed Yaala', 'ahmedyaala54@gmail.com',
                'water fan', 'demo', 'Electrical and Electronics', 'L5',
                'Pending', 'November 22, 2026 at 11:48 AM', 'Electrical and Electronics',
                'Electrical Maintenance', 'High', 0.85, 'Auto-Classified', 'Priority Classifier',
                'High priority test fixture.', 20
            )
            """
        )

    total = conn.execute("SELECT COUNT(*) FROM complaints").fetchone()[0]
    if total < 55:
        samples = [
            ("Electrical and Electronics", "Critical", "Live wire sparking near lab panel"),
            ("Plumbing and Water", "High", "Burst pipe flooding corridor"),
            ("Cleanliness and Sanitation", "Medium", "Overflowing dustbin in canteen"),
            ("Infrastructure and Civil Maintenance", "Low", "Loose chair bolt in Room 104"),
            ("IT and Networking", "High", "Wi-Fi router offline in CS Lab"),
            ("Teaching and Academic Issues", "Medium", "Projector bulb dim in Hall B"),
            ("Library and Laboratory", "Low", "Reading table lamp switch loose"),
            ("Safety and Security", "Critical", "Emergency exit lock jammed"),
        ]
        needed = 55 - total
        for idx in range(needed):
            cat, prio, title = samples[idx % len(samples)]
            tid = f"AITM-TST{idx + 1:05d}"
            conn.execute(
                """
                INSERT OR IGNORE INTO complaints (
                    tracking_id, student_name, student_email, issue_title, issue_description,
                    issue_category, campus_location, status, submitted_at, predicted_category,
                    suggested_department, priority, ai_confidence, ai_review_status, priority_source,
                    priority_reason, work_progress
                ) VALUES (?, ?, ?, ?, ?, ?, ?, 'Pending', 'November 22, 2026 at 01:00 PM', ?, ?, ?, 0.90, 'Auto-Classified', 'Priority Classifier', 'Synthetic test fixture.', 20)
                """,
                (tid, "Amina Khan" if idx % 2 == 0 else "Rahul Sharma", "amina.k@campus.edu" if idx % 2 == 0 else "rahul.s@campus.edu",
                 title, f"Synthetic test fixture description {idx + 1}.", cat, "Academic Block 1", cat, "Electrical Maintenance", prio),
            )
    conn.commit()
    conn.close()


ensure_test_fixture_complaints()
