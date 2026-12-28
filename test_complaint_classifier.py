import tests_db_env  # noqa: F401
import sqlite3
import unittest
from werkzeug.security import generate_password_hash
from app import app, DATABASE
from csrf_test_helper import CsrfClient
from complaint_classifier import (
    OFFICIAL_CATEGORIES,
    classify_complaint_category,
)


class TestComplaintCategoryClassifier(unittest.TestCase):
    def setUp(self):
        self.app = app
        self.app.config["TESTING"] = True
        self.client = CsrfClient(self.app.test_client())

    def test_01_all_eight_categories_classified_accurately(self):
        """Verify local rule-based classifier accurately classifies all 8 official categories."""
        samples = [
            (
                "Electrical and Electronics",
                "Classroom ceiling fan and tube light not working",
                "The ceiling fan is dead and the switch board has a tripped MCB breaker.",
            ),
            (
                "Plumbing and Water",
                "Water tap leaking in washroom",
                "Drinking water purifier tap is dripping and the sink drain is clogged.",
            ),
            (
                "Infrastructure and Civil Maintenance",
                "Broken wooden bench and cracked wall plaster",
                "Two benches have broken legs and window glass hinges are damaged in Room 204.",
            ),
            (
                "IT and Networking",
                "Campus Wi-Fi and projector not working",
                "Router shows no internet signal and the HDMI projector display fails to connect.",
            ),
            (
                "Cleanliness and Sanitation",
                "Overflowing garbage dustbin and foul smell",
                "Corridor floor has spilled trash, cockroaches, and needs sweeping and mopping.",
            ),
            (
                "Teaching and Academic Issues",
                "Timetable clash and missed lectures",
                "Faculty was absent for two lectures and internal marks and syllabus schedule need review.",
            ),
            (
                "Library and Laboratory",
                "Missing reference books and damaged microscope",
                "The physics laboratory oscilloscope and chemistry lab reagent apparatus are faulty.",
            ),
            (
                "Safety and Security",
                "CCTV camera offline near main gate",
                "Dark pathway has no security guard patrol and fire extinguisher alarm is missing.",
            ),
        ]

        self.assertEqual(len(OFFICIAL_CATEGORIES), 8)
        for expected_cat, title, desc in samples:
            res = classify_complaint_category(title, desc)
            self.assertEqual(res["recommended_category"], expected_cat, f"Failed for {expected_cat}: {res}")
            self.assertTrue(len(res["matching_reason"]) > 0)
            self.assertTrue(len(res["matched_keywords"]) >= 1)
            self.assertGreaterEqual(res["confidence_score"], 0.60)
            self.assertFalse(res["admin_review_required"])
            self.assertIn("Rule-Based", res["classifier_type"])
        print("[PASS] 1. All 8 official complaint categories classified with keywords, reason, and confidence.")

    def test_02_handles_spelling_variations_and_common_expressions(self):
        """Verify spelling typos and informal expressions still normalize cleanly."""
        typo_elec = classify_complaint_category(
            "No electricty and tubelight dead",
            "Wireing near switchbord is spaking and ac aircon won't turn on."
        )
        self.assertEqual(typo_elec["recommended_category"], "Electrical and Electronics")

        typo_it = classify_complaint_category(
            "Wifii and projecor issue",
            "Netwrok intenet down on computr lab routr."
        )
        self.assertEqual(typo_it["recommended_category"], "IT and Networking")

        typo_clean = classify_complaint_category(
            "Garbge and diry floor",
            "Dustbn overflowing with unhygenic smell and cockroch."
        )
        self.assertEqual(typo_clean["recommended_category"], "Cleanliness and Sanitation")
        print("[PASS] 2. Spelling typos and campus expression variations handled accurately.")

    def test_03_unclear_or_insufficient_returns_needs_admin_review(self):
        """Verify unclear/short descriptions return 'Needs Admin Review' instead of guessing."""
        unclear_cases = [
            ("Help needed", "Something is wrong here please fix it soon."),
            ("Room 10", "Issue"),
            ("Problem", "Needs check in block B."),
        ]
        for title, desc in unclear_cases:
            res = classify_complaint_category(title, desc)
            self.assertEqual(res["recommended_category"], "Needs Admin Review", f"Should not guess for '{title}': {res}")
            self.assertTrue(res["admin_review_required"])
            self.assertEqual(res["review_status"], "Needs Admin Review")
            self.assertLess(res["confidence_score"], 0.60)
        print("[PASS] 3. Unclear and insufficient complaints reliably flagged as 'Needs Admin Review'.")

    def test_04_multi_category_ambiguous_returns_needs_admin_review(self):
        """Verify multi-category descriptions without a clear winner return 'Needs Admin Review'."""
        multi_cases = [
            (
                "Wi-Fi router and leaking water tap",
                "The network router is offline and the plumbing pipe leak is dripping near the sink.",
            ),
            (
                "Broken bench and overflowing garbage bin",
                "Classroom wooden bench chair is broken while dirty trash garbage dustbin has foul smell.",
            ),
        ]
        for title, desc in multi_cases:
            res = classify_complaint_category(title, desc)
            self.assertEqual(res["recommended_category"], "Needs Admin Review", f"Ambiguous text should need review: {res}")
            self.assertTrue(res["admin_review_required"])
            self.assertIn("Matched multiple categories", res["matching_reason"])
        print("[PASS] 4. Multi-category ambiguous complaints flagged as 'Needs Admin Review'.")

    def test_05_end_to_end_submission_storage_display_and_admin_correction(self):
        """Verify /report saves AI classification in SQLite, displays in Student/Admin dashboards, and allows Admin correction while preserving description."""
        conn = sqlite3.connect(DATABASE)
        conn.row_factory = sqlite3.Row
        conn.execute(
            "INSERT INTO students (college_id, name, email, department, password_hash, active, created_at) VALUES (?, ?, ?, ?, ?, 1, '2026-11-27')",
            ("CLS-STU-777", "Classifier Test Student", "cls.student.777@campus.edu", "IT", generate_password_hash("Pass777!")),
        )
        conn.commit()
        stu_row = conn.execute("SELECT id FROM students WHERE college_id = 'CLS-STU-777'").fetchone()
        stu_id = stu_row["id"]

        created_ids = []
        try:
            # 1. Student login & clear IT complaint submission
            res_login = self.client.post("/student/login", data={"identifier": "CLS-STU-777", "password": "Pass777!"})
            self.assertEqual(res_login.status_code, 302)

            orig_desc = "The Wi-Fi router has no internet connection and HDMI projector fails in Lab 2."
            res_sub1 = self.client.post("/report", data={
                "title": "Wi-Fi and projector not working",
                "category": "Electrical and Electronics",  # student picks wrong dropdown; AI recommends IT and Networking
                "location": "IT Block Lab 2",
                "description": orig_desc,
            })
            self.assertEqual(res_sub1.status_code, 200)
            self.assertIn(b"AI Recommended Category", res_sub1.data)
            self.assertIn(b"IT and Networking", res_sub1.data)

            c1 = conn.execute("SELECT * FROM complaints WHERE student_id = ? ORDER BY id DESC LIMIT 1", (stu_id,)).fetchone()
            self.assertIsNotNone(c1)
            created_ids.append(c1["id"])
            self.assertEqual(c1["predicted_category"], "IT and Networking")
            self.assertEqual(c1["issue_description"], orig_desc)
            self.assertTrue(len(c1["ai_classification_reason"]) > 0)
            self.assertTrue(len(c1["ai_matched_keywords"]) > 0)

            # 2. Submit unclear complaint -> saved as Needs Admin Review
            unclear_desc = "Something looks off in block C today, please check when free."
            res_sub2 = self.client.post("/report", data={
                "title": "Need check",
                "category": "Infrastructure and Civil Maintenance",
                "location": "Block C",
                "description": unclear_desc,
            })
            self.assertEqual(res_sub2.status_code, 200)
            c2 = conn.execute("SELECT * FROM complaints WHERE student_id = ? ORDER BY id DESC LIMIT 1", (stu_id,)).fetchone()
            created_ids.append(c2["id"])
            self.assertEqual(c2["predicted_category"], "Needs Admin Review")
            self.assertEqual(c2["ai_review_status"], "Needs Admin Review")

            # 3. Student Dashboard displays recommended categories
            res_stu_dash = self.client.get("/dashboard")
            self.assertEqual(res_stu_dash.status_code, 200)
            stu_html = res_stu_dash.data.decode("utf-8")
            self.assertIn("AI Rec: IT and Networking", stu_html)
            self.assertIn("AI Rec: Needs Admin Review", stu_html)

            self.client.get("/student/logout")

            # 4. Admin Dashboard shows recommended category + review status & allows manual correction
            self.client.post("/admin/login", data={"username": "admin", "password": "admin123"})
            res_adm_dash = self.client.get("/admin/dashboard")
            self.assertEqual(res_adm_dash.status_code, 200)
            adm_html = res_adm_dash.data.decode("utf-8")
            self.assertIn("AI Rec: IT and Networking", adm_html)
            self.assertIn("Needs Admin Review", adm_html)

            # Admin manually corrects category of c2 and c1 without altering issue_description
            res_corr = self.client.post(f"/admin/complaint/{c1['id']}/update", data={
                "status": "In Progress",
                "priority": c1["priority"],
                "priority_reason": "",
                "category": "IT and Networking",
                "admin_remarks": "Admin confirmed IT and Networking.",
            }, headers={"X-Requested-With": "XMLHttpRequest"})
            self.assertEqual(res_corr.status_code, 200)
            self.assertTrue(res_corr.get_json()["success"])

            c1_after = conn.execute("SELECT * FROM complaints WHERE id = ?", (c1["id"],)).fetchone()
            self.assertEqual(c1_after["issue_category"], "IT and Networking")
            self.assertEqual(c1_after["ai_review_status"], "Admin Reviewed")
            self.assertEqual(c1_after["issue_description"], orig_desc)
            self.client.get("/admin/logout")
            print("[PASS] 5. End-to-end submission, SQLite storage, Student/Admin display, and Admin category correction verified.")
        finally:
            for cid in created_ids:
                conn.execute("DELETE FROM priority_audit_logs WHERE complaint_id = ?", (cid,))
                conn.execute("DELETE FROM complaints WHERE id = ?", (cid,))
            conn.execute("DELETE FROM students WHERE id = ?", (stu_id,))
            conn.commit()
            conn.close()


if __name__ == "__main__":
    unittest.main()
