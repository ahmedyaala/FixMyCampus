import tests_db_env  # noqa: F401
import sqlite3
import unittest
from datetime import datetime
from werkzeug.security import generate_password_hash
from app import app, DATABASE
from csrf_test_helper import CsrfClient
from duplicate_detector import find_duplicate_complaints


class TestPhase2DuplicateDetection(unittest.TestCase):
    def setUp(self):
        self.app = app
        self.app.config["TESTING"] = True
        self.client = CsrfClient(self.app.test_client())

    def _sample_corpus(self):
        now_str = datetime.now().strftime("%B %d, %Y at %I:%M %p")
        return [
            {
                "id": 1001,
                "tracking_id": "AITM-DUP001",
                "issue_title": "Water tap leaking in 2nd floor boys washroom",
                "issue_description": "Water pipe tap is leaking continuously near the sink on 2nd floor boys washroom.",
                "issue_category": "Plumbing and Water",
                "campus_location": "Main Block 2nd Floor Washroom",
                "status": "Pending",
                "submitted_at": now_str,
            },
            {
                "id": 1002,
                "tracking_id": "AITM-DUP002",
                "issue_title": "Classroom ceiling fan broken in Room 304",
                "issue_description": "One classroom ceiling fan is not rotating and switch needs check.",
                "issue_category": "Electrical and Electronics",
                "campus_location": "Academic Block Room 304",
                "status": "Pending",
                "submitted_at": now_str,
            },
        ]

    def test_01_nearly_identical_descriptions(self):
        """1. Nearly identical descriptions must match above threshold."""
        res = find_duplicate_complaints(
            title="Water tap leaking in 2nd floor boys washroom",
            description="water pipe tap is leaking continuously near sink on 2nd floor boys washroom",
            existing_complaints=self._sample_corpus(),
            category="Plumbing and Water",
            location="Main Block 2nd Floor Washroom",
        )
        self.assertTrue(res["is_potential_duplicate"])
        self.assertEqual(res["best_match"]["tracking_id"], "AITM-DUP001")
        self.assertGreaterEqual(res["best_match"]["similarity_score"], 0.80)
        print("[PASS] 1. Nearly identical complaint detected.")

    def test_02_same_issue_different_wording_and_spelling(self):
        """2. Same issue with paraphrased wording and typos must still trigger duplicate detection."""
        res = find_duplicate_complaints(
            title="Taps leek in restrom on second floor",
            description="Continuous water drip from washrom faucet pipe in 2nd floor bathroom.",
            existing_complaints=self._sample_corpus(),
            category="Plumbing and Water",
            location="Main Block 2nd Floor Restroom",
        )
        self.assertTrue(res["is_potential_duplicate"], f"Expected duplicate match, got: {res}")
        self.assertEqual(res["best_match"]["tracking_id"], "AITM-DUP001")
        print("[PASS] 2. Same issue with different wording/typos detected.")

    def test_03_unrelated_complaints_not_flagged(self):
        """3. Unrelated complaints must not match as duplicates."""
        res = find_duplicate_complaints(
            title="Campus Wi-Fi offline in Library reading hall",
            description="Students cannot connect laptops to Wi-Fi router in central library.",
            existing_complaints=self._sample_corpus(),
            category="IT and Networking",
            location="Central Library",
        )
        self.assertFalse(res["is_potential_duplicate"])
        self.assertEqual(res["matches"], [])
        print("[PASS] 3. Unrelated complaints cleanly ignored.")

    def test_04_same_description_different_categories_penalized(self):
        """4. Same description across different categories must not falsely link as duplicate."""
        res = find_duplicate_complaints(
            title="Water tap leaking near sink",
            description="Water pipe tap is leaking continuously near the sink on 2nd floor boys washroom.",
            existing_complaints=self._sample_corpus(),
            category="Safety and Security",  # clearly different category
            location="Main Block",
        )
        self.assertFalse(res["is_potential_duplicate"], f"Different category should prevent duplicate match: {res}")
        print("[PASS] 4. Different category reduces similarity below threshold.")

    def test_05_empty_description_and_self_exclusion_safe(self):
        """5. Empty descriptions and self-matching are safely excluded without errors."""
        empty_res = find_duplicate_complaints(
            title="Broken tap",
            description="   ",
            existing_complaints=self._sample_corpus(),
            category="Plumbing and Water",
        )
        self.assertFalse(empty_res["is_potential_duplicate"])

        self_res = find_duplicate_complaints(
            title="Water tap leaking in 2nd floor boys washroom",
            description="Water pipe tap is leaking continuously near the sink on 2nd floor boys washroom.",
            existing_complaints=self._sample_corpus(),
            category="Plumbing and Water",
            exclude_id=1001,
            exclude_tracking_id="AITM-DUP001",
        )
        self.assertFalse(self_res["is_potential_duplicate"])
        print("[PASS] 5. Empty description & self-exclusion handled safely.")

    def test_06_db_end_to_end_warning_submission_privacy_and_admin_review(self):
        """6-11. Live SQLite duplicate detection, pre-submission warning, PII protection, Admin link/separate, and RBAC."""
        conn = sqlite3.connect(DATABASE)
        conn.row_factory = sqlite3.Row

        # Verify Phase 2 columns exist
        cols = [r[1] for r in conn.execute("PRAGMA table_info(complaints)").fetchall()]
        for col in ("is_duplicate", "duplicate_of_id", "duplicate_score", "potential_duplicate_of_id", "duplicate_review_status"):
            self.assertIn(col, cols)

        before_total = conn.execute("SELECT COUNT(*) FROM complaints").fetchone()[0]
        conn.execute(
            "INSERT INTO students (college_id, name, email, department, password_hash, active, created_at) VALUES (?, ?, ?, ?, ?, 1, '2026-11-27')",
            ("DUP-STU-1", "Original Reporter Private", "dup.stu1@campus.edu", "IT", generate_password_hash("PassDup1!"))
        )
        conn.execute(
            "INSERT INTO students (college_id, name, email, department, password_hash, active, created_at) VALUES (?, ?, ?, ?, ?, 1, '2026-11-27')",
            ("DUP-STU-2", "Second Reporter Student", "dup.stu2@campus.edu", "IT", generate_password_hash("PassDup2!"))
        )
        conn.commit()
        s1_id = conn.execute("SELECT id FROM students WHERE college_id = 'DUP-STU-1'").fetchone()["id"]
        s2_id = conn.execute("SELECT id FROM students WHERE college_id = 'DUP-STU-2'").fetchone()["id"]

        created_cids = []
        try:
            # Student 1 submits original complaint
            self.client.post("/student/login", data={"identifier": "DUP-STU-1", "password": "PassDup1!"})
            self.client.post("/report", data={
                "title": "Projector HDMI port damaged in Seminar Room 402",
                "category": "IT and Networking",
                "location": "Engineering Block Room 402",
                "description": "The HDMI cable port on the ceiling projector is loose and shows no signal in Room 402."
            })
            c1 = conn.execute("SELECT * FROM complaints WHERE student_id = ? ORDER BY id DESC LIMIT 1", (s1_id,)).fetchone()
            created_cids.append(c1["id"])
            self.client.get("/student/logout")

            # Student 2 runs pre-submit duplicate check -> detects c1 WITHOUT exposing Student 1's name/email
            self.client.post("/student/login", data={"identifier": "DUP-STU-2", "password": "PassDup2!"})
            res_chk = self.client.post("/report/check-duplicate", data={
                "title": "Loose HDMI port on projector in Room 402",
                "category": "IT and Networking",
                "location": "Engineering Block Room 402",
                "description": "Ceiling projector HDMI port is damaged and has no signal in Room 402."
            })
            self.assertEqual(res_chk.status_code, 200)
            chk_json = res_chk.get_json()
            self.assertTrue(chk_json["is_potential_duplicate"])
            self.assertEqual(chk_json["best_match"]["tracking_id"], c1["tracking_id"])
            self.assertNotIn("Original Reporter Private", res_chk.data.decode("utf-8"))
            self.assertNotIn("dup.stu1@campus.edu", res_chk.data.decode("utf-8"))

            # Privacy-safe "Cancel and view the existing complaint" view redacts Student 1 PII
            res_pub = self.client.get(chk_json["best_match"]["view_url"])
            self.assertEqual(res_pub.status_code, 200)
            pub_html = res_pub.data.decode("utf-8")
            self.assertIn(c1["tracking_id"], pub_html)
            self.assertNotIn("Original Reporter Private", pub_html)
            self.assertNotIn("dup.stu1@campus.edu", pub_html)

            # Interactive pre-submission warning via POST /report with ui_duplicate_check=1 & ack=0 shows 2 choices & does NOT drop DB
            res_warn = self.client.post("/report", data={
                "title": "Loose HDMI port on projector in Room 402",
                "category": "IT and Networking",
                "location": "Engineering Block Room 402",
                "description": "Ceiling projector HDMI port is damaged and has no signal in Room 402.",
                "ui_duplicate_check": "1",
                "duplicate_acknowledged": "0"
            })
            self.assertEqual(res_warn.status_code, 200)
            warn_html = res_warn.data.decode("utf-8")
            self.assertIn("Continue Submitting My Complaint", warn_html)
            self.assertIn("Cancel and View Existing Complaint", warn_html)
            self.assertIn(c1["tracking_id"], warn_html)

            # Student 2 chooses "Continue submitting my complaint" (duplicate_acknowledged=1) -> saves new ticket cleanly!
            res_cont = self.client.post("/report", data={
                "title": "Loose HDMI port on projector in Room 402",
                "category": "IT and Networking",
                "location": "Engineering Block Room 402",
                "description": "Ceiling projector HDMI port is damaged and has no signal in Room 402.",
                "ui_duplicate_check": "1",
                "duplicate_acknowledged": "1"
            })
            self.assertEqual(res_cont.status_code, 200)
            c2 = conn.execute("SELECT * FROM complaints WHERE student_id = ? ORDER BY id DESC LIMIT 1", (s2_id,)).fetchone()
            self.assertIsNotNone(c2)
            created_cids.append(c2["id"])
            self.assertEqual(c2["duplicate_review_status"], "Potential Duplicate")
            self.assertEqual(c2["potential_duplicate_of_id"], c1["id"])
            self.assertEqual(c2["is_duplicate"], 0)
            self.assertEqual(c2["predicted_category"], "IT and Networking")  # Category intact!

            # Student CANNOT confirm or reject duplicate review (403)
            res_stu_dup = self.client.post(f"/admin/complaint/{c2['id']}/duplicate-review", data={
                "action": "confirm",
                "duplicate_of_id": str(c1["id"])
            })
            self.assertEqual(res_stu_dup.status_code, 403)
            self.client.get("/student/logout")

            # Admin views Duplicate Complaints section, confirms duplicate link, then tests Keep Separate
            self.client.post("/admin/login", data={"username": "admin", "password": "admin123"})
            adm_html = self.client.get("/admin/dashboard").data.decode("utf-8")
            self.assertIn("Duplicate Complaints Review", adm_html)
            self.assertIn("submitDuplicateReviewForm", adm_html)
            self.assertIn("form.getAttribute('action')", adm_html)
            self.assertNotIn("fetch(form.action", adm_html)
            self.assertIn(f'data-review-url="/admin/complaint/{c2["id"]}/duplicate-review"', adm_html)
            self.assertIn(f'id="pendingDupCard-{c2["id"]}"', adm_html)
            self.assertIn(c1["tracking_id"], adm_html)
            self.assertIn(c2["tracking_id"], adm_html)

            res_confirm = self.client.post(f"/admin/complaint/{c2['id']}/duplicate-review", data={
                "action": "confirm",
                "duplicate_of_id": str(c1["id"])
            }, headers={"X-Requested-With": "XMLHttpRequest"})
            self.assertEqual(res_confirm.status_code, 200)
            confirm_json = res_confirm.get_json()
            self.assertTrue(confirm_json["success"])
            self.assertEqual(confirm_json["action"], "confirm")
            self.assertEqual(confirm_json["linked_item"]["id"], c2["id"])
            self.assertEqual(confirm_json["linked_item"]["orig_tracking_id"], c1["tracking_id"])

            # Repeated/duplicate AJAX confirm should be idempotent (single activity log entry)
            log_cnt_before = conn.execute(
                "SELECT COUNT(*) FROM activity_logs WHERE related_type = 'complaint' AND related_id = ? AND action = 'Duplicate Confirmed'",
                (c2["id"],),
            ).fetchone()[0]
            res_confirm_retry = self.client.post(f"/admin/complaint/{c2['id']}/duplicate-review", data={
                "action": "confirm",
                "duplicate_of_id": str(c1["id"])
            }, headers={"X-Requested-With": "XMLHttpRequest"})
            self.assertEqual(res_confirm_retry.status_code, 200)
            log_cnt_after = conn.execute(
                "SELECT COUNT(*) FROM activity_logs WHERE related_type = 'complaint' AND related_id = ? AND action = 'Duplicate Confirmed'",
                (c2["id"],),
            ).fetchone()[0]
            self.assertEqual(log_cnt_before, log_cnt_after)

            linked = conn.execute("SELECT * FROM complaints WHERE id = ?", (c2["id"],)).fetchone()
            self.assertEqual(linked["is_duplicate"], 1)
            self.assertEqual(linked["duplicate_of_id"], c1["id"])
            self.assertEqual(linked["duplicate_review_status"], "Confirmed Duplicate")
            # Original complaint preserved and removed from pending review cards
            self.assertIsNotNone(conn.execute("SELECT id FROM complaints WHERE id = ?", (c1["id"],)).fetchone())
            adm_after_confirm = self.client.get("/admin/dashboard").data.decode("utf-8")
            self.assertNotIn(f'id="pendingDupCard-{c2["id"]}"', adm_after_confirm)
            self.assertIn(f'id="linkedDupRow-{c2["id"]}"', adm_after_confirm)

            # Admin can also choose Keep Separate (without page reload via AJAX)
            res_sep = self.client.post(f"/admin/complaint/{c2['id']}/duplicate-review", data={
                "action": "separate"
            }, headers={"X-Requested-With": "XMLHttpRequest"})
            self.assertEqual(res_sep.status_code, 200)
            sep_json = res_sep.get_json()
            self.assertTrue(sep_json["success"])
            self.assertEqual(sep_json["action"], "separate")

            sep = conn.execute("SELECT * FROM complaints WHERE id = ?", (c2["id"],)).fetchone()
            self.assertEqual(sep["is_duplicate"], 0)
            self.assertIsNone(sep["duplicate_of_id"])
            self.assertEqual(sep["duplicate_review_status"], "Kept Separate")
            adm_after_sep = self.client.get("/admin/dashboard").data.decode("utf-8")
            self.assertNotIn(f'id="pendingDupCard-{c2["id"]}"', adm_after_sep)
            self.assertNotIn(f'id="linkedDupRow-{c2["id"]}"', adm_after_sep)

            # Non-AJAX fallback redirects cleanly to #duplicateReviewSection
            res_non_ajax = self.client.post(f"/admin/complaint/{c2['id']}/duplicate-review", data={
                "action": "confirm",
                "duplicate_of_id": str(c1["id"])
            })
            self.assertEqual(res_non_ajax.status_code, 302)
            self.assertIn("/admin/dashboard#duplicateReviewSection", res_non_ajax.headers.get("Location", ""))

            self.client.get("/admin/logout")
            print("[PASS] 6-11. DB duplicate detection, warning choices, privacy, Admin Confirm/Separate & RBAC verified.")
        finally:
            for cid in created_cids:
                conn.execute("DELETE FROM priority_audit_logs WHERE complaint_id = ?", (cid,))
                conn.execute("DELETE FROM activity_logs WHERE related_type = 'complaint' AND related_id = ?", (cid,))
                conn.execute("DELETE FROM complaints WHERE id = ?", (cid,))
            conn.execute("DELETE FROM students WHERE id IN (?, ?)", (s1_id, s2_id))
            conn.commit()
            after_total = conn.execute("SELECT COUNT(*) FROM complaints").fetchone()[0]
            conn.close()
            self.assertEqual(after_total, before_total)


if __name__ == "__main__":
    unittest.main()
