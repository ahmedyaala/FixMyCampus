import tests_db_env  # noqa: F401
import sqlite3
import unittest
from datetime import datetime
from werkzeug.security import check_password_hash, generate_password_hash
from app import app, DATABASE
from csrf_test_helper import CsrfClient


class TestStudentImportAndFirstLogin(unittest.TestCase):
    def test_imported_228_students_and_schema_preserved(self):
        conn = sqlite3.connect(DATABASE)
        conn.row_factory = sqlite3.Row
        cols = [r[1] for r in conn.execute("PRAGMA table_info(students)").fetchall()]
        self.assertEqual(
            cols,
            ["id", "college_id", "name", "email", "department", "password_hash", "active", "created_at"],
        )

        total = conn.execute("SELECT COUNT(*) FROM students").fetchone()[0]
        self.assertEqual(total, 228)

        dept_counts = {
            r["department"]: r["cnt"]
            for r in conn.execute("SELECT department, COUNT(*) AS cnt FROM students GROUP BY department").fetchall()
        }
        self.assertEqual(
            dept_counts,
            {"CS": 85, "CI": 59, "EC": 32, "CD": 29, "RI": 17, "CV": 4, "EE": 2},
        )

        ahmed = conn.execute("SELECT * FROM students WHERE UPPER(college_id) = '2AB24CI006'").fetchone()
        self.assertIsNotNone(ahmed)
        self.assertEqual(ahmed["id"], 2)
        self.assertEqual(ahmed["email"], "2ab24ci006@anjuman.edu")
        self.assertEqual(ahmed["name"], "AHMED YAALA")
        self.assertEqual(ahmed["department"], "CI")
        self.assertFalse(check_password_hash(ahmed["password_hash"], "2AB24CI006"))

        sample_new = conn.execute("SELECT * FROM students WHERE college_id = '2AB24CD001'").fetchone()
        self.assertIsNotNone(sample_new)
        self.assertEqual(sample_new["email"], "2ab24cd001@anjuman.edu")
        self.assertEqual(sample_new["name"], "ABDUL SATTAR DAMDA")
        self.assertEqual(sample_new["department"], "CD")
        self.assertTrue(check_password_hash(sample_new["password_hash"], "2AB24CD001"))
        conn.close()

    def test_forced_password_change_on_first_login_for_usn_password(self):
        app.config["TESTING"] = True
        conn = sqlite3.connect(DATABASE)
        conn.row_factory = sqlite3.Row
        now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        usn = "TMP25CS999"
        email = "tmp25cs999@anjuman.edu"
        stu_id = None
        try:
            stu_id = conn.execute(
                """
                INSERT INTO students (college_id, name, email, department, password_hash, active, created_at)
                VALUES (?, ?, ?, ?, ?, 1, ?)
                """,
                (usn, "TEMP IMPORTED STUDENT", email, "CS", generate_password_hash(usn), now_str),
            ).lastrowid
            conn.commit()

            client = CsrfClient(app.test_client())
            # 1. Login with initial USN password redirects to forced password change
            res_login = client.post("/student/login", data={"identifier": usn, "password": usn})
            self.assertEqual(res_login.status_code, 302)
            self.assertIn("/student/change-password", res_login.headers.get("Location", ""))

            # 2. Cannot bypass to /dashboard while force_password_change is pending
            res_dash_blocked = client.get("/dashboard")
            self.assertEqual(res_dash_blocked.status_code, 302)
            self.assertIn("/student/change-password", res_dash_blocked.headers.get("Location", ""))

            # 3. Missing CSRF token on /student/change-password is rejected
            raw_client = app.test_client()
            res_no_csrf = raw_client.post("/student/change-password", data={"new_password": "NewPass@99", "confirm_password": "NewPass@99"})
            self.assertEqual(res_no_csrf.status_code, 403)

            # 4. Reusing USN as new password is rejected
            res_same_usn = client.post("/student/change-password", data={"new_password": usn, "confirm_password": usn})
            self.assertEqual(res_same_usn.status_code, 400)

            # 5. Valid new password updates SQLite hash and opens /dashboard
            res_ok = client.post("/student/change-password", data={"new_password": "NewPass@99", "confirm_password": "NewPass@99"})
            self.assertEqual(res_ok.status_code, 302)
            self.assertIn("/dashboard", res_ok.headers.get("Location", ""))

            updated = conn.execute("SELECT password_hash FROM students WHERE id = ?", (stu_id,)).fetchone()
            self.assertTrue(check_password_hash(updated["password_hash"], "NewPass@99"))

            res_dash_ok = client.get("/dashboard")
            self.assertEqual(res_dash_ok.status_code, 200)

            # 6. Subsequent login with updated password goes directly to /dashboard
            client.get("/student/logout")
            res_relogin = client.post("/student/login", data={"identifier": email, "password": "NewPass@99"})
            self.assertEqual(res_relogin.status_code, 302)
            self.assertIn("/dashboard", res_relogin.headers.get("Location", ""))
            self.assertNotIn("/student/change-password", res_relogin.headers.get("Location", ""))
        finally:
            if stu_id is not None:
                conn.execute("DELETE FROM activity_logs WHERE actor_role = 'student' AND actor_id = ?", (stu_id,))
                conn.execute("DELETE FROM students WHERE id = ?", (stu_id,))
                conn.commit()
            conn.close()


if __name__ == "__main__":
    unittest.main()
