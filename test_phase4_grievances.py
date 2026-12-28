import tests_db_env  # noqa: F401
import io
import os
import re
import sqlite3
import unittest
from datetime import datetime
from werkzeug.security import check_password_hash, generate_password_hash
from app import app, DATABASE, EVIDENCE_FOLDER, init_db, _pin_attempt_buckets, _anon_submit_timestamps
from csrf_test_helper import CsrfClient


class TestPhase4Grievances(unittest.TestCase):
    def setUp(self):
        self.app = app
        self.app.config["TESTING"] = True
        self.client = CsrfClient(self.app.test_client())
        init_db()
        _pin_attempt_buckets.clear()
        _anon_submit_timestamps.clear()

    def test_01_tables_and_separation(self):
        """Verify grievances and grievance_updates tables exist separately from complaints."""
        conn = sqlite3.connect(DATABASE)
        g_cols = {row[1] for row in conn.execute("PRAGMA table_info(grievances)").fetchall()}
        u_cols = {row[1] for row in conn.execute("PRAGMA table_info(grievance_updates)").fetchall()}
        conn.close()

        expected_g = {
            "id", "tracking_code", "reporter_role", "reporting_mode",
            "reporter_student_id", "reporter_staff_id", "accused_person_type",
            "accused_person_id", "accused_person_name", "grievance_category",
            "incident_date", "location", "description", "evidence_filename",
            "status", "admin_remarks", "created_at", "updated_at",
            "resolved_by", "resolved_at", "recovery_pin_hash",
        }
        expected_u = {"id", "grievance_id", "updated_by", "update_type", "remarks", "created_at"}
        self.assertTrue(expected_g.issubset(g_cols), f"Missing grievances columns: {expected_g - g_cols}")
        self.assertTrue(expected_u.issubset(u_cols), f"Missing grievance_updates columns: {expected_u - u_cols}")
        print("[PASS] 0. Grievances and grievance_updates tables created separately from complaints.")

    def test_02_to_13_end_to_end_grievances_privacy_and_rbac(self):
        """
        End-to-end verification of Phase 4:
        1. Anonymous grievance submission (even when logged in)
        2. Anonymous records retain zero reporter identity
        3. Confidential grievance links to student account (visible ONLY to Admin)
        4. Staff submits student misconduct grievance
        5. Students blocked from Admin grievance pages & evidence (403)
        6. Staff & accused persons blocked from Admin grievance pages & evidence (403)
        7. Admin reviews, filters, updates statuses, resolves/rejects with remarks
        8. Anonymous tracking code + PIN lookup returns status updates cleanly
        9. Invalid PIN rejected (401) and repeated attempts rate-limited (429)
        10. Evidence upload validation (.exe / >5MB rejected) & private storage access control
        11. Grievance audit history recorded in grievance_updates
        12. Maintenance complaints table untouched and UI nav links present
        """
        conn = sqlite3.connect(DATABASE)
        conn.row_factory = sqlite3.Row
        before_complaints = conn.execute("SELECT COUNT(*) FROM complaints").fetchone()[0]
        before_students = conn.execute("SELECT COUNT(*) FROM students").fetchone()[0]
        before_staff = conn.execute("SELECT COUNT(*) FROM staff").fetchone()[0]
        before_expenses = conn.execute("SELECT COUNT(*) FROM repair_expenses").fetchone()[0]

        dept_row = conn.execute("SELECT id FROM departments LIMIT 1").fetchone()
        dept_id = dept_row["id"] if dept_row else None

        created_student_ids = []
        created_staff_ids = []
        created_grievance_ids = []
        created_evidence_paths = []

        try:
            now_str = datetime.now().strftime("%Y-%m-%d %H:%M")
            pw_hash = generate_password_hash("Phase4Pass@123")

            # Create 2 test students and 1 test staff member
            cur = conn.execute(
                """
                INSERT INTO students (college_id, name, email, department, password_hash, active, created_at)
                VALUES (?, ?, ?, ?, ?, 1, ?)
                """,
                ("P4-STU-001", "Phase4 Reporter Student", "p4stu1@test.local", "CSE", pw_hash, now_str),
            )
            stu1_id = cur.lastrowid
            created_student_ids.append(stu1_id)

            cur = conn.execute(
                """
                INSERT INTO students (college_id, name, email, department, password_hash, active, created_at)
                VALUES (?, ?, ?, ?, ?, 1, ?)
                """,
                ("P4-STU-002", "Phase4 Other Student", "p4stu2@test.local", "ECE", pw_hash, now_str),
            )
            stu2_id = cur.lastrowid
            created_student_ids.append(stu2_id)

            cur = conn.execute(
                """
                INSERT INTO staff (name, email, phone, department_id, active, created_at, staff_code, password_hash, availability)
                VALUES (?, ?, ?, ?, 1, ?, ?, ?, 'Available')
                """,
                ("Phase4 Accused Faculty", "p4staff@test.local", "9000000401", dept_id, now_str, "STF-P401", pw_hash),
            )
            staff1_id = cur.lastrowid
            created_staff_ids.append(staff1_id)
            conn.commit()

            # Sign in as Student 1 and verify Student Dashboard nav link
            self.client.post("/student/login", data={"identifier": "p4stu1@test.local", "password": "Phase4Pass@123"})
            stu_dash = self.client.get("/dashboard").data.decode("utf-8")
            self.assertIn("Report a Grievance", stu_dash)

            # 10a. Upload validation: reject .exe and >5MB files
            bad_ext = self.client.post(
                "/grievance/student",
                data={
                    "reporting_mode": "Anonymous",
                    "grievance_category": "Harassment",
                    "accused_person_type": "Faculty / Staff",
                    "accused_person_name": "Test Faculty",
                    "incident_date": "2026-11-20",
                    "location": "Main Block",
                    "description": "Detailed conduct incident description for file extension check.",
                    "evidence": (io.BytesIO(b"MZ_bad_exec"), "malware.exe"),
                },
                content_type="multipart/form-data",
            )
            self.assertEqual(bad_ext.status_code, 400)

            oversize = self.client.post(
                "/grievance/student",
                data={
                    "reporting_mode": "Anonymous",
                    "grievance_category": "Harassment",
                    "accused_person_type": "Faculty / Staff",
                    "accused_person_name": "Test Faculty",
                    "incident_date": "2026-11-20",
                    "location": "Main Block",
                    "description": "Detailed conduct incident description for file size limit check.",
                    "evidence": (io.BytesIO(b"X" * (5 * 1024 * 1024 + 128)), "huge.png"),
                },
                content_type="multipart/form-data",
            )
            self.assertEqual(oversize.status_code, 400)

            # 1 & 2 & 10b. Anonymous grievance submission (WHILE signed in as stu1) with valid evidence PNG
            valid_png = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x02"
            res_anon = self.client.post(
                "/grievance/student",
                data={
                    "reporting_mode": "Anonymous",
                    "grievance_category": "Unfair grading or treatment",
                    "accused_person_type": "Faculty / Staff",
                    "accused_person_id": str(staff1_id),
                    "accused_person_name": "Phase4 Accused Faculty",
                    "incident_date": "2026-11-21",
                    "location": "CS Block Room 302",
                    "description": "Marks deduction threat reported without disclosing reporter identity.",
                    "evidence": (io.BytesIO(valid_png), "grading_sheet.png"),
                },
                content_type="multipart/form-data",
            )
            self.assertEqual(res_anon.status_code, 200)
            anon_html = res_anon.data.decode("utf-8")

            m_code = re.search(r'id="anonTrackingCode">(GRV-[A-F0-9]+)<', anon_html)
            m_pin = re.search(r'id="anonRecoveryPin">([A-Z0-9]+)<', anon_html)
            self.assertIsNotNone(m_code, "Anonymous tracking code should appear once after submission.")
            self.assertIsNotNone(m_pin, "Anonymous one-time recovery PIN should appear once after submission.")
            anon_code = m_code.group(1)
            anon_pin = m_pin.group(1)

            anon_row = conn.execute("SELECT * FROM grievances WHERE tracking_code = ?", (anon_code,)).fetchone()
            self.assertIsNotNone(anon_row)
            created_grievance_ids.append(anon_row["id"])
            self.assertEqual(anon_row["reporting_mode"], "Anonymous")
            self.assertIsNone(anon_row["reporter_student_id"], "Anonymous mode MUST NOT store reporter_student_id.")
            self.assertIsNone(anon_row["reporter_staff_id"])
            self.assertNotEqual(anon_row["recovery_pin_hash"], anon_pin)
            self.assertTrue(check_password_hash(anon_row["recovery_pin_hash"], anon_pin))
            self.assertIsNotNone(anon_row["evidence_filename"])
            ev_path1 = os.path.join(EVIDENCE_FOLDER, anon_row["evidence_filename"])
            self.assertTrue(os.path.isfile(ev_path1))
            created_evidence_paths.append(ev_path1)
            self.assertFalse(os.path.exists(os.path.join(app.root_path, "static", "uploads", anon_row["evidence_filename"])))

            # Verify initial history entry does not leak student identity
            anon_hist = conn.execute("SELECT * FROM grievance_updates WHERE grievance_id = ?", (anon_row["id"],)).fetchall()
            self.assertEqual(len(anon_hist), 1)
            self.assertNotIn("Phase4 Reporter Student", anon_hist[0]["updated_by"])
            self.assertNotIn("p4stu1@test.local", anon_hist[0]["remarks"])
            print("[PASS] 1 & 2. Anonymous submission retains zero reporter identity and hashes recovery PIN.")

            # 3. Confidential grievance submission linked to Student 1
            res_conf = self.client.post(
                "/grievance/student",
                data={
                    "reporting_mode": "Confidential",
                    "grievance_category": "Misuse of authority",
                    "accused_person_type": "Faculty / Staff",
                    "accused_person_id": str(staff1_id),
                    "accused_person_name": "Phase4 Accused Faculty",
                    "incident_date": "2026-11-22",
                    "location": "Admin Corridor",
                    "description": "Confidential report regarding misuse of lab access privileges.",
                },
            )
            self.assertEqual(res_conf.status_code, 200)
            conf_row = conn.execute(
                "SELECT * FROM grievances WHERE reporting_mode = 'Confidential' AND reporter_student_id = ? ORDER BY id DESC LIMIT 1",
                (stu1_id,),
            ).fetchone()
            self.assertIsNotNone(conf_row)
            created_grievance_ids.append(conf_row["id"])
            self.assertEqual(conf_row["reporter_student_id"], stu1_id)

            # 5. Students cannot access Admin grievance pages or private evidence (403)
            self.assertEqual(self.client.get("/admin/grievances").status_code, 403)
            self.assertEqual(self.client.post(f"/admin/grievances/{anon_row['id']}/update", data={"status": "Resolved", "admin_remarks": "Hack"}).status_code, 403)
            self.assertEqual(self.client.get(f"/admin/grievances/{anon_row['id']}/evidence").status_code, 403)
            self.client.get("/student/logout")

            # Another student cannot view Student 1's confidential grievance on their portal or admin page
            self.client.post("/student/login", data={"identifier": "p4stu2@test.local", "password": "Phase4Pass@123"})
            other_stu_portal = self.client.get("/grievance/student").data.decode("utf-8")
            self.assertNotIn(conf_row["tracking_code"], other_stu_portal)
            self.assertNotIn(anon_code, other_stu_portal)
            self.assertEqual(self.client.get("/admin/grievances").status_code, 403)
            self.client.get("/student/logout")
            print("[PASS] 3 & 5. Confidential student grievance linked properly; students blocked (403) from Admin pages.")

            # 4 & 6. Staff logs in (also accused in anon_row/conf_row):
            # - Blocked (403) from Admin grievance console & evidence about themselves
            # - Can submit Staff Conduct Report against Student 2 via /grievance/staff
            self.client.post("/staff/login", data={"identifier": "p4staff@test.local", "password": "Phase4Pass@123"})
            staff_dash = self.client.get("/staff/dashboard").data.decode("utf-8")
            self.assertIn("Report Student Misconduct", staff_dash)
            self.assertNotIn(anon_code, staff_dash)
            self.assertNotIn(conf_row["tracking_code"], staff_dash)

            self.assertEqual(self.client.get("/admin/grievances").status_code, 403)
            self.assertEqual(self.client.get(f"/admin/grievances/{anon_row['id']}/evidence").status_code, 403)
            self.assertEqual(self.client.get(f"/admin/grievances/{conf_row['id']}/evidence").status_code, 403)

            res_staff_rep = self.client.post(
                "/grievance/staff",
                data={
                    "accused_student_id": str(stu2_id),
                    "grievance_category": "Academic Dishonesty / Misconduct",
                    "incident_date": "2026-11-23",
                    "location": "Exam Hall 2",
                    "description": "Unauthorized device observed during internal assessment.",
                },
            )
            self.assertEqual(res_staff_rep.status_code, 200)
            staff_rep_row = conn.execute(
                "SELECT * FROM grievances WHERE reporting_mode = 'Staff Report' AND reporter_staff_id = ? ORDER BY id DESC LIMIT 1",
                (staff1_id,),
            ).fetchone()
            self.assertIsNotNone(staff_rep_row)
            created_grievance_ids.append(staff_rep_row["id"])
            self.assertEqual(staff_rep_row["accused_person_type"], "Student")
            self.assertEqual(staff_rep_row["accused_person_id"], stu2_id)
            self.client.get("/staff/logout")
            print("[PASS] 4 & 6. Staff misconduct submission succeeded; Staff/accused blocked (403) from Admin grievance pages.")

            # Anonymous visitor cannot download private evidence (302)
            self.assertEqual(self.client.get(f"/admin/grievances/{anon_row['id']}/evidence").status_code, 302)

            # 7 & 11 & 12. Admin logs in, views /admin/dashboard nav, /admin/grievances, filters, updates, and accesses evidence
            self.client.post("/admin/login", data={"username": "admin", "password": "admin123"})
            adm_dash = self.client.get("/admin/dashboard").data.decode("utf-8")
            self.assertIn("Conduct &amp; Grievance Management", adm_dash)
            self.assertNotIn(anon_code, adm_dash, "Grievances must not mix into maintenance complaints dashboard.")

            adm_grv = self.client.get("/admin/grievances").data.decode("utf-8")
            self.assertIn(anon_code, adm_grv)
            self.assertIn("Anonymous Reporter (Identity Not Stored)", adm_grv)
            self.assertNotIn("Phase4 Reporter Student", adm_grv.split(conf_row["tracking_code"])[0] if conf_row["tracking_code"] in adm_grv else "")
            self.assertIn(conf_row["tracking_code"], adm_grv)
            self.assertIn("Phase4 Reporter Student", adm_grv)  # Visible in Confidential record for Admin only
            self.assertIn(staff_rep_row["tracking_code"], adm_grv)

            # Admin filters work
            filt_html = self.client.get("/admin/grievances?mode=Staff+Report").data.decode("utf-8")
            self.assertIn(staff_rep_row["tracking_code"], filt_html)
            self.assertNotIn(anon_code, filt_html)

            # Admin downloads private evidence (200)
            ev_resp = self.client.get(f"/admin/grievances/{anon_row['id']}/evidence")
            self.assertEqual(ev_resp.status_code, 200)
            self.assertEqual(ev_resp.data, valid_png)
            ev_resp.close()

            # Admin cannot resolve without remarks (400)
            bad_resolve = self.client.post(
                f"/admin/grievances/{anon_row['id']}/update",
                data={"status": "Resolved", "admin_remarks": "   "},
            )
            self.assertEqual(bad_resolve.status_code, 400)

            # Admin adds Investigation Note then Resolves anon_row
            self.client.post(
                f"/admin/grievances/{anon_row['id']}/update",
                data={
                    "status": "Investigation",
                    "update_type": "Investigation Note",
                    "admin_remarks": "Committee formed to verify grading records neutrally.",
                },
                follow_redirects=True,
            )
            self.client.post(
                f"/admin/grievances/{anon_row['id']}/update",
                data={
                    "status": "Resolved",
                    "admin_remarks": "Re-evaluation completed and corrective steps communicated.",
                },
                follow_redirects=True,
            )

            anon_updated = conn.execute("SELECT * FROM grievances WHERE id = ?", (anon_row["id"],)).fetchone()
            self.assertEqual(anon_updated["status"], "Resolved")
            self.assertEqual(anon_updated["resolved_by"], "admin")
            self.assertIsNotNone(anon_updated["resolved_at"])

            history_rows = conn.execute(
                "SELECT * FROM grievance_updates WHERE grievance_id = ? ORDER BY id ASC",
                (anon_row["id"],),
            ).fetchall()
            self.assertEqual(len(history_rows), 3)
            self.assertEqual([h["update_type"] for h in history_rows], ["Submitted", "Investigation Note", "Resolved"])
            self.client.get("/admin/logout")
            print("[PASS] 7, 10 & 11. Admin review, category/mode filtering, private evidence, and audit history verified.")

            # 8 & 9. Anonymous tracking code + PIN verification and rate limiting
            # Valid PIN works and returns Resolved status + admin remarks + updates, with zero reporter identity
            track_ok = self.client.post(
                "/grievance/track",
                data={"tracking_code": anon_code, "recovery_pin": anon_pin},
            )
            self.assertEqual(track_ok.status_code, 200)
            track_html = track_ok.data.decode("utf-8")
            self.assertIn(anon_code, track_html)
            self.assertIn("Status: Resolved", track_html)
            self.assertIn("Re-evaluation completed and corrective steps communicated.", track_html)
            self.assertNotIn("Phase4 Reporter Student", track_html)
            self.assertNotIn("p4stu1@test.local", track_html)

            # Invalid PIN rejected (401), then 5 failed attempts trigger 429 rate limit
            for attempt in range(5):
                bad_pin_res = self.client.post(
                    "/grievance/track",
                    data={"tracking_code": anon_code, "recovery_pin": "WRONGPIN"},
                )
                self.assertEqual(bad_pin_res.status_code, 401)

            locked_res = self.client.post(
                "/grievance/track",
                data={"tracking_code": anon_code, "recovery_pin": anon_pin},
            )
            self.assertEqual(locked_res.status_code, 429)
            print("[PASS] 8 & 9. Anonymous tracking code + PIN works; wrong PIN rejected (401) & brute force rate-limited (429).")
        finally:
            for p in created_evidence_paths:
                if os.path.isfile(p):
                    os.remove(p)
            for gid in created_grievance_ids:
                conn.execute("DELETE FROM grievance_updates WHERE grievance_id = ?", (gid,))
                conn.execute("DELETE FROM grievances WHERE id = ?", (gid,))
            for sid in created_staff_ids:
                conn.execute("DELETE FROM staff WHERE id = ?", (sid,))
            for stuid in created_student_ids:
                conn.execute("DELETE FROM students WHERE id = ?", (stuid,))
            conn.commit()

            after_complaints = conn.execute("SELECT COUNT(*) FROM complaints").fetchone()[0]
            after_students = conn.execute("SELECT COUNT(*) FROM students").fetchone()[0]
            after_staff = conn.execute("SELECT COUNT(*) FROM staff").fetchone()[0]
            after_expenses = conn.execute("SELECT COUNT(*) FROM repair_expenses").fetchone()[0]
            conn.close()

            self.assertEqual(after_complaints, before_complaints)
            self.assertEqual(after_students, before_students)
            self.assertEqual(after_staff, before_staff)
            self.assertEqual(after_expenses, before_expenses)
            print("[PASS] 12 & 13. Existing complaints, expenses, and user accounts remain untouched.")


if __name__ == "__main__":
    unittest.main()
