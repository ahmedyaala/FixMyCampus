import tests_db_env  # noqa: F401
import sqlite3
import unittest
from werkzeug.security import generate_password_hash
from app import app, DATABASE
from csrf_test_helper import CsrfClient
from priority_classifier import (
    detect_complaint_priority,
    classify_priority_with_safety_fallback,
)
from complaint_classifier import classify_complaint_category


class TestPriorityClassifierFeature2(unittest.TestCase):
    def setUp(self):
        self.app = app
        self.app.config["TESTING"] = True
        self.client = CsrfClient(self.app.test_client())

    def test_01_critical_exposed_wires_and_safety_emergencies(self):
        """Critical: exposed live electrical wires, fire/smoke, electric shock, major structural danger."""
        cases = [
            ("Exposed live electrical wires", "Exposed live electrical wires hanging near corridor wall."),
            ("Fire and smoke in lab", "Heavy smoke and fire near electrical panel."),
            ("Electric shock hazard", "Student felt electric shock touching switch board."),
            ("Major structural danger", "Ceiling collapse risk with deep structural crack."),
        ]
        for title, desc in cases:
            res = classify_priority_with_safety_fallback(title, desc)
            self.assertEqual(res["recommended_priority"], "Critical", f"Expected Critical for {title}: {res}")
            self.assertEqual(res["priority_source"], "Safety Rule")
            self.assertTrue(res["safety_escalated"])
        print("[PASS] 1. Critical safety complaints (exposed wires, fire/smoke, shock, structural danger) escalated.")

    def test_02_high_major_water_leakage_and_multi_room_failures(self):
        """High: major water leakage, multiple classroom electrical failures, unsafe broken equipment."""
        leak = detect_complaint_priority(
            "Major water leakage",
            "Burst pipe causing major water leakage and flooding across hallway."
        )
        self.assertEqual(leak["recommended_priority"], "High")

        multi = detect_complaint_priority(
            "Multiple classroom electrical failures",
            "Power outage affecting multiple classrooms on the entire floor."
        )
        self.assertEqual(multi["recommended_priority"], "High")

        equip = detect_complaint_priority(
            "Broken equipment creating safety risks",
            "Loose ceiling fan and shattered glass creating safety risk for students."
        )
        self.assertEqual(equip["recommended_priority"], "High")
        print("[PASS] 2. High priority complaints (major water leakage, multi-room failures, safety risks) detected.")

    def test_03_medium_one_classroom_fan_and_standard_maintenance(self):
        """Medium: one classroom fan not working, projector not working, minor plumbing, broken furniture."""
        fan = detect_complaint_priority(
            "One classroom fan not working",
            "One classroom fan in Room 204 is not rotating.",
            category="Electrical and Electronics",
        )
        self.assertEqual(fan["recommended_priority"], "Medium")

        proj = detect_complaint_priority(
            "Projector not working",
            "Classroom projector does not display lecture slides.",
            category="IT and Networking",
        )
        self.assertEqual(proj["recommended_priority"], "Medium")

        chair = detect_complaint_priority(
            "Broken classroom furniture",
            "Two student desks and a wooden bench need repair.",
            category="Infrastructure and Civil Maintenance",
        )
        self.assertEqual(chair["recommended_priority"], "Medium")
        print("[PASS] 3. Medium priority complaints (one classroom fan, projector, furniture) detected.")

    def test_04_low_minor_paint_problem_and_cosmetic_issues(self):
        """Low: minor cosmetic damage, small paint problems, non-urgent/minor cleanliness issues."""
        paint = detect_complaint_priority(
            "Small paint problem",
            "Faded paint mark near corridor wall, minor cosmetic touchup when convenient.",
            category="Infrastructure and Civil Maintenance",
        )
        self.assertEqual(paint["recommended_priority"], "Low")

        clean = detect_complaint_priority(
            "Minor cleanliness issue",
            "Small litter near bulletin board, non-urgent suggestion.",
            category="Cleanliness and Sanitation",
        )
        self.assertEqual(clean["recommended_priority"], "Low")
        print("[PASS] 4. Low priority complaints (small paint problem, minor cosmetic/cleanliness) detected.")

    def test_05_unclear_complaint_safe_fallback_needs_admin_review(self):
        """Unclear complaint must trigger Needs Admin Review fallback instead of unreliable priority."""
        unclear = classify_priority_with_safety_fallback(
            "Need help",
            "Something looks off in block C today."
        )
        self.assertTrue(unclear["needs_review"])
        self.assertEqual(unclear["review_status"], "Needs Admin Review")
        self.assertEqual(unclear["priority_source"], "Needs Admin Review")
        print("[PASS] 5. Unclear complaint flagged as Needs Admin Review via safe fallback.")

    def test_06_student_cannot_change_priority_admin_can_override_and_category_preserved(self):
        """Verify Student tampering fails, Admin override logs history, alerts separate Critical/High, and predicted_category stays intact."""
        conn = sqlite3.connect(DATABASE)
        conn.row_factory = sqlite3.Row
        conn.execute(
            "INSERT INTO students (college_id, name, email, department, password_hash, active, created_at) VALUES (?, ?, ?, ?, ?, 1, '2026-11-27')",
            ("PRIO-STU-888", "Priority Test Student", "prio.student.888@campus.edu", "ECE", generate_password_hash("Pass888!")),
        )
        conn.commit()
        stu_id = conn.execute("SELECT id FROM students WHERE college_id = 'PRIO-STU-888'").fetchone()["id"]
        created_ids = []
        try:
            self.client.post("/student/login", data={"identifier": "PRIO-STU-888", "password": "Pass888!"})

            # Student form has no priority select
            form_html = self.client.get("/report").data.decode("utf-8")
            self.assertNotIn('name="priority"', form_html)

            # Student submits exposed electrical wires while trying to tamper priority='Low'
            cat_expected = classify_complaint_category(
                "Exposed live electrical wires near lab door",
                "Exposed live electrical wires sparking beside water cooler.",
            )["recommended_category"]
            res_sub = self.client.post("/report", data={
                "title": "Exposed live electrical wires near lab door",
                "category": "Electrical and Electronics",
                "location": "ECE Lab 1",
                "description": "Exposed live electrical wires sparking beside water cooler.",
                "priority": "Low",  # Must be ignored by server
            })
            self.assertEqual(res_sub.status_code, 200)
            self.assertIn(b"Critical", res_sub.data)
            self.assertIn(b"Immediate safety escalation triggered", res_sub.data)

            row = conn.execute("SELECT * FROM complaints WHERE student_id = ? ORDER BY id DESC LIMIT 1", (stu_id,)).fetchone()
            created_ids.append(row["id"])
            self.assertEqual(row["priority"], "Critical")
            self.assertEqual(row["priority_source"], "Safety Rule")
            self.assertEqual(row["predicted_category"], cat_expected)  # Category classifier output preserved!

            # Also submit a High-priority major water leakage so both alert tiers appear
            self.client.post("/report", data={
                "title": "Major water leakage in hallway",
                "category": "Plumbing and Water",
                "location": "Admin Block",
                "description": "Burst pipe causing major water leakage and flooding across corridor.",
            })
            high_row = conn.execute("SELECT * FROM complaints WHERE student_id = ? ORDER BY id DESC LIMIT 1", (stu_id,)).fetchone()
            created_ids.append(high_row["id"])
            self.assertEqual(high_row["priority"], "High")

            # Student dashboard displays assigned priority
            stu_dash = self.client.get("/dashboard").data.decode("utf-8")
            self.assertIn("Critical", stu_dash)

            # Student cannot invoke admin priority update endpoint
            res_stu_override = self.client.post(f"/admin/complaint/{row['id']}/priority", data={
                "priority": "Low",
                "priority_reason": "Student trying to change priority",
            })
            self.assertEqual(res_stu_override.status_code, 403)
            self.client.get("/student/logout")

            # Admin dashboard separates Critical Safety Alerts & High-Priority Warnings + shows reason
            self.client.post("/admin/login", data={"username": "admin", "password": "admin123"})
            adm_html = self.client.get("/admin/dashboard").data.decode("utf-8")
            self.assertIn("Critical Safety Alerts", adm_html)
            self.assertIn("High-Priority Warnings", adm_html)
            self.assertIn("seenUrgentPopupIds", adm_html)
            self.assertIn(row["priority_reason"], adm_html)

            # Admin overrides Critical -> High with audit log
            res_adm_ovr = self.client.post(f"/admin/complaint/{row['id']}/priority", data={
                "priority": "High",
                "priority_reason": "Power isolated by technician; remaining repair scheduled.",
            }, headers={"X-Requested-With": "XMLHttpRequest"})
            self.assertEqual(res_adm_ovr.status_code, 200)

            updated = conn.execute("SELECT * FROM complaints WHERE id = ?", (row["id"],)).fetchone()
            self.assertEqual(updated["priority"], "High")
            self.assertEqual(updated["priority_source"], "Admin Override")
            self.assertEqual(updated["predicted_category"], cat_expected)  # Still preserved!

            audit = conn.execute("SELECT * FROM priority_audit_logs WHERE complaint_id = ? ORDER BY id DESC LIMIT 1", (row["id"],)).fetchone()
            self.assertIsNotNone(audit)
            self.assertEqual(audit["previous_priority"], "Critical")
            self.assertEqual(audit["new_priority"], "High")
            self.assertEqual(audit["admin_username"], "admin")
            self.client.get("/admin/logout")
            print("[PASS] 6. Student priority block, Admin override + audit log, distinct alerts, and category preservation verified.")
        finally:
            for cid in created_ids:
                conn.execute("DELETE FROM priority_audit_logs WHERE complaint_id = ?", (cid,))
                conn.execute("DELETE FROM complaints WHERE id = ?", (cid,))
            conn.execute("DELETE FROM students WHERE id = ?", (stu_id,))
            conn.commit()
            conn.close()


if __name__ == "__main__":
    unittest.main()
