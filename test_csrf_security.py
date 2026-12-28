import tests_db_env  # noqa: F401
import re
import sqlite3
import unittest
from datetime import datetime
from werkzeug.security import generate_password_hash
from app import app, DATABASE, init_db
from csrf_test_helper import CsrfClient


class TestCsrfSecurity(unittest.TestCase):
    def setUp(self):
        self.app = app
        self.app.config["TESTING"] = True
        init_db()
        self.raw_client = self.app.test_client()
        self.client = CsrfClient(self.app.test_client())

    def _extract_form_token(self, client, path):
        resp = client.get(path)
        self.assertEqual(resp.status_code, 200, f"Expected 200 for {path}, got {resp.status_code}")
        html = resp.data.decode("utf-8", errors="ignore")
        match = re.search(r'name="csrf_token"\s+value="([^"]+)"', html)
        self.assertIsNotNone(match, f"CSRF hidden input missing on {path}")
        return match.group(1)

    def test_01_missing_and_invalid_tokens_rejected_public_and_ajax(self):
        """Missing, invalid, and cross-session CSRF tokens must be rejected with 403 even in TESTING=True."""
        # 1. Public & Auth endpoints reject missing CSRF token
        for path, payload in [
            ("/report", {"name": "A", "email": "a@b.com", "title": "T", "category": "IT and Networking", "location": "L", "description": "Valid test description here."}),
            ("/report/check-duplicate", {"description": "Water leak"}),
            ("/student/register", {"college_id": "X1", "name": "N", "email": "x1@b.com", "password": "Password1", "confirm_password": "Password1"}),
            ("/student/login", {"identifier": "x", "password": "y"}),
            ("/staff/login", {"identifier": "x", "password": "y"}),
            ("/admin/login", {"username": "admin", "password": "wrong"}),
            ("/grievance/student", {"reporting_mode": "Anonymous"}),
            ("/grievance/track", {"tracking_code": "GRV-NONE", "recovery_pin": "12345678"}),
        ]:
            r_missing = self.raw_client.post(path, data=payload)
            self.assertEqual(r_missing.status_code, 403, f"Expected 403 for missing CSRF on {path}, got {r_missing.status_code}")

        # 2. Invalid/forged token rejected on form POST and AJAX fetch POST
        token = self._extract_form_token(self.raw_client, "/admin/login")
        self.assertTrue(len(token) >= 20)

        r_forged = self.raw_client.post(
            "/admin/login",
            data={"username": "admin", "password": "admin123", "csrf_token": "forged-token-123"},
        )
        self.assertEqual(r_forged.status_code, 403)

        # AJAX POST without X-CSRFToken returns JSON 403
        r_ajax_missing = self.raw_client.post(
            "/report/check-duplicate",
            data={"description": "Switchboard spark"},
            headers={"X-Requested-With": "XMLHttpRequest"},
        )
        self.assertEqual(r_ajax_missing.status_code, 403)
        self.assertFalse(r_ajax_missing.get_json()["success"])

        # Cross-session token rejected (token from client A rejected in client B)
        other_client = self.app.test_client()
        other_token = self._extract_form_token(other_client, "/report")
        r_cross = self.raw_client.post(
            "/report/check-duplicate",
            data={"description": "Switchboard spark"},
            headers={"X-CSRFToken": other_token, "X-Requested-With": "XMLHttpRequest"},
        )
        self.assertEqual(r_cross.status_code, 403)

        # Valid X-CSRFToken passes AJAX check cleanly
        r_ajax_ok = self.raw_client.post(
            "/report/check-duplicate",
            data={"description": "Switchboard spark"},
            headers={"X-CSRFToken": token, "X-Requested-With": "XMLHttpRequest"},
        )
        self.assertEqual(r_ajax_ok.status_code, 200)
        print("[PASS] 1. Public, Login, and AJAX CSRF rejections + valid token enforcement verified.")

    def test_02_authenticated_role_routes_enforce_csrf_and_preserve_data(self):
        """Authenticated Admin, Staff, Student, and Notification POST routes enforce CSRF cleanly."""
        conn = sqlite3.connect(DATABASE)
        conn.row_factory = sqlite3.Row
        before_complaints = conn.execute("SELECT COUNT(*) FROM complaints").fetchone()[0]
        dept_row = conn.execute("SELECT id FROM departments LIMIT 1").fetchone()
        dept_id = dept_row["id"] if dept_row else None
        now_str = datetime.now().strftime("%Y-%m-%d %H:%M")
        pw_hash = generate_password_hash("CsrfPass@123")

        stu_id = None
        staff_id = None
        try:
            stu_id = conn.execute(
                "INSERT INTO students (college_id, name, email, department, password_hash, active, created_at) VALUES (?, ?, ?, ?, ?, 1, ?)",
                ("CSRF-STU-1", "CSRF Student", "csrf.stu@test.local", "CSE", pw_hash, now_str),
            ).lastrowid
            staff_id = conn.execute(
                "INSERT INTO staff (name, email, phone, department_id, active, created_at, staff_code, password_hash, availability) VALUES (?, ?, ?, ?, 1, ?, ?, ?, 'Available')",
                ("CSRF Staff", "csrf.staff@test.local", "9000000901", dept_id, now_str, "STF-CSRF", pw_hash),
            ).lastrowid
            conn.commit()

            # Admin session tests
            adm_c = self.app.test_client()
            adm_token = self._extract_form_token(adm_c, "/admin/login")
            r_adm_login = adm_c.post("/admin/login", data={"username": "admin", "password": "admin123", "csrf_token": adm_token})
            self.assertEqual(r_adm_login.status_code, 302)

            # Admin dashboard renders CSRF meta + forms
            dash_html = adm_c.get("/admin/dashboard").data.decode("utf-8")
            self.assertIn('meta name="csrf-token"', dash_html)
            self.assertIn('name="csrf_token"', dash_html)

            # Admin POST routes reject missing token (403)
            for adm_post_url in [
                "/admin/complaint/1/update",
                "/admin/complaint/1/priority",
                "/admin/complaint/1/inspect",
                "/admin/complaint/1/duplicate-review",
                "/admin/complaint/1/assign",
                "/admin/complaint/1/auto-assign",
                "/admin/complaint/1/unassign",
                "/admin/unassigned/auto-assign-priority",
                "/admin/expenses/1/review",
                "/admin/grievances/1/update",
                "/admin/departments/add",
                "/admin/staff/add",
                "/admin/students/add",
                "/notifications/mark-all-read",
            ]:
                r_bad = adm_c.post(adm_post_url, data={"status": "Pending"})
                self.assertEqual(r_bad.status_code, 403, f"Expected 403 without CSRF on {adm_post_url}, got {r_bad.status_code}")

            # Staff session tests
            stf_c = self.app.test_client()
            stf_token = self._extract_form_token(stf_c, "/staff/login")
            r_stf_login = stf_c.post("/staff/login", data={"identifier": "csrf.staff@test.local", "password": "CsrfPass@123", "csrf_token": stf_token})
            self.assertEqual(r_stf_login.status_code, 302)

            for stf_post_url in [
                "/staff/complaint/1/accept",
                "/staff/complaint/1/update",
                "/staff/expenses/submit",
                "/grievance/staff",
                "/notifications/mark-all-read",
            ]:
                self.assertEqual(stf_c.post(stf_post_url, data={"test": "1"}).status_code, 403)

            # Student session tests
            stu_c = self.app.test_client()
            stu_token = self._extract_form_token(stu_c, "/student/login")
            r_stu_login = stu_c.post("/student/login", data={"identifier": "csrf.stu@test.local", "password": "CsrfPass@123", "csrf_token": stu_token})
            self.assertEqual(r_stu_login.status_code, 302)
            self.assertEqual(stu_c.post("/notifications/1/read", data={}).status_code, 403)
            self.assertEqual(stu_c.post("/notifications/mark-all-read", data={}).status_code, 403)
            print("[PASS] 2. Authenticated Admin, Staff, Student, and Notification CSRF protections verified.")
        finally:
            if staff_id:
                conn.execute("DELETE FROM staff WHERE id = ?", (staff_id,))
            if stu_id:
                conn.execute("DELETE FROM students WHERE id = ?", (stu_id,))
            conn.commit()
            after_complaints = conn.execute("SELECT COUNT(*) FROM complaints").fetchone()[0]
            conn.close()
            self.assertEqual(after_complaints, before_complaints)


if __name__ == "__main__":
    unittest.main()
