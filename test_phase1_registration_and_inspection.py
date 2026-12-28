import tests_db_env  # noqa: F401
import io
import os
import sqlite3
import unittest
from werkzeug.security import check_password_hash, generate_password_hash
from app import app, DATABASE
from csrf_test_helper import CsrfClient


class TestPhase1RegistrationAndInspection(unittest.TestCase):
    def setUp(self):
        self.app = app
        self.app.config["TESTING"] = True
        self.client = CsrfClient(self.app.test_client())

    def test_01_student_self_registration_validation_duplicates_and_login(self):
        """TASK 1: /student/register validates inputs, prevents duplicates, hashes password, and redirects to login."""
        res_login_page = self.client.get("/student/login")
        self.assertEqual(res_login_page.status_code, 200)
        self.assertIn('href="/student/register"', res_login_page.data.decode("utf-8"))

        res_reg_page = self.client.get("/student/register")
        self.assertEqual(res_reg_page.status_code, 200)

        # Invalid inputs rejected (mismatch password, bad email)
        res_bad = self.client.post("/student/register", data={
            "college_id": "2AB24CI999",
            "name": "Phase One Student",
            "email": "not-an-email",
            "department": "CSE",
            "password": "StrongPass999",
            "confirm_password": "DifferentPass"
        })
        self.assertEqual(res_bad.status_code, 400)

        conn = sqlite3.connect(DATABASE)
        conn.row_factory = sqlite3.Row
        try:
            # Valid self-registration redirects to /student/login
            res_ok = self.client.post("/student/register", data={
                "college_id": "2AB24CI999",
                "name": "Phase One Student",
                "email": "phase1.stu.999@campus.edu",
                "department": "Computer Science",
                "password": "StrongPass999",
                "confirm_password": "StrongPass999"
            })
            self.assertEqual(res_ok.status_code, 302)
            self.assertIn("/student/login", res_ok.headers["Location"])

            stu = conn.execute("SELECT * FROM students WHERE college_id = '2AB24CI999'").fetchone()
            self.assertIsNotNone(stu)
            self.assertNotEqual(stu["password_hash"], "StrongPass999")
            self.assertTrue(check_password_hash(stu["password_hash"], "StrongPass999"))

            # Duplicate College ID or Email prevented
            res_dup_id = self.client.post("/student/register", data={
                "college_id": "2AB24CI999",
                "name": "Duplicate Student",
                "email": "other999@campus.edu",
                "department": "CSE",
                "password": "StrongPass999",
                "confirm_password": "StrongPass999"
            })
            self.assertEqual(res_dup_id.status_code, 400)
            self.assertIn(b"already exists", res_dup_id.data)

            res_dup_email = self.client.post("/student/register", data={
                "college_id": "2AB24CI998",
                "name": "Duplicate Email Student",
                "email": "PHASE1.STU.999@campus.edu",
                "department": "CSE",
                "password": "StrongPass999",
                "confirm_password": "StrongPass999"
            })
            self.assertEqual(res_dup_email.status_code, 400)

            # Newly registered student can log in and access Student Dashboard
            res_login = self.client.post("/student/login", data={
                "identifier": "2AB24CI999",
                "password": "StrongPass999"
            })
            self.assertEqual(res_login.status_code, 302)
            self.assertIn("/dashboard", res_login.headers["Location"])
            self.client.get("/student/logout")
            print("[PASS] 1. Student self-registration, validation, password hashing, duplicate checks, and login verified.")
        finally:
            conn.execute("DELETE FROM students WHERE college_id IN ('2AB24CI999', '2AB24CI998')")
            conn.commit()
            conn.close()

    def test_02_staff_completion_pending_inspection_admin_rework_and_approval_security(self):
        """TASKS 2, 3, 4, 5: Staff submits for inspection (not Resolved), Admin requests rework + approves, RBAC enforced."""
        conn = sqlite3.connect(DATABASE)
        conn.row_factory = sqlite3.Row

        # Verify Phase 1 DB columns exist idempotently
        cols = [r[1] for r in conn.execute("PRAGMA table_info(complaints)").fetchall()]
        for required_col in ("inspection_status", "inspection_remarks", "inspected_by", "inspected_at", "rework_count"):
            self.assertIn(required_col, cols)

        dept_id = conn.execute("SELECT id FROM departments WHERE code = 'ELEC'").fetchone()[0]
        conn.execute(
            "INSERT INTO students (college_id, name, email, department, password_hash, active, created_at) VALUES (?, ?, ?, ?, ?, 1, '2026-11-27')",
            ("INSP-STU-101", "Inspection Student", "insp.stu.101@campus.edu", "ECE", generate_password_hash("StuPass!101"))
        )
        conn.execute(
            "INSERT INTO staff (name, email, staff_code, password_hash, department_id, skills, availability, active, created_at) VALUES (?, ?, ?, ?, ?, ?, 'Available', 1, '2026-11-27')",
            ("Inspect Tech 1", "insp.tech1@campus.edu", "INSP-STF-1", generate_password_hash("StfPass!101"), dept_id, "fan, wiring")
        )
        conn.execute(
            "INSERT INTO staff (name, email, staff_code, password_hash, department_id, skills, availability, active, created_at) VALUES (?, ?, ?, ?, ?, ?, 'Available', 1, '2026-11-27')",
            ("Inspect Tech 2", "insp.tech2@campus.edu", "INSP-STF-2", generate_password_hash("StfPass!102"), dept_id, "fan")
        )
        conn.commit()

        stu_id = conn.execute("SELECT id FROM students WHERE college_id = 'INSP-STU-101'").fetchone()["id"]
        stf1_id = conn.execute("SELECT id FROM staff WHERE staff_code = 'INSP-STF-1'").fetchone()["id"]
        stf2_id = conn.execute("SELECT id FROM staff WHERE staff_code = 'INSP-STF-2'").fetchone()["id"]

        cid = None
        saved_photos = []
        try:
            # 1. Student submits complaint & Admin assigns to Staff 1
            self.client.post("/student/login", data={"identifier": "INSP-STU-101", "password": "StuPass!101"})
            self.client.post("/report", data={
                "title": "Classroom ceiling fan loose",
                "category": "Electrical and Electronics",
                "location": "Block A Room 101",
                "description": "One classroom fan is wobbling and stopped rotating."
            })
            comp = conn.execute("SELECT * FROM complaints WHERE student_id = ? ORDER BY id DESC LIMIT 1", (stu_id,)).fetchone()
            cid = comp["id"]

            # Student cannot call Admin inspection route
            self.assertEqual(self.client.post(f"/admin/complaint/{cid}/inspect", data={"action": "approve", "inspection_remarks": "Hack"}).status_code, 403)
            self.client.get("/student/logout")

            conn.execute("UPDATE complaints SET assigned_staff_id = ?, assignment_status = 'Assigned' WHERE id = ?", (stf1_id, cid))
            conn.commit()

            # 2. Unassigned Staff 2 cannot submit completion for Staff 1's ticket (403)
            self.client.post("/staff/login", data={"identifier": "INSP-STF-2", "password": "StfPass!102"})
            res_wrong_staff = self.client.post(f"/staff/complaint/{cid}/update", data={
                "status": "Pending Inspection",
                "completion_remarks": "Not my ticket"
            })
            self.assertEqual(res_wrong_staff.status_code, 403)
            self.client.get("/staff/logout")

            # 3. Assigned Staff 1 cannot self-approve inspection_status='Approved' (403)
            self.client.post("/staff/login", data={"identifier": "INSP-STF-1", "password": "StfPass!101"})
            res_self_approve = self.client.post(f"/staff/complaint/{cid}/update", data={
                "status": "Pending Inspection",
                "inspection_status": "Approved",
                "completion_remarks": "Self-approving"
            })
            self.assertEqual(res_self_approve.status_code, 403)

            # Staff 1 submits completion with photo -> Pending Inspection, status remains In Progress (NOT Resolved!)
            res_sub = self.client.post(f"/staff/complaint/{cid}/update", data={
                "status": "Pending Inspection",
                "completion_remarks": "Tightened fan mount and replaced capacitor.",
                "completion_photo": (io.BytesIO(b"fake-img-bytes"), "fan_repaired.jpg")
            }, content_type="multipart/form-data", follow_redirects=True)
            self.assertEqual(res_sub.status_code, 200)
            after_staff = conn.execute("SELECT * FROM complaints WHERE id = ?", (cid,)).fetchone()
            self.assertEqual(after_staff["status"], "In Progress")
            self.assertEqual(after_staff["inspection_status"], "Pending Inspection")
            self.assertEqual(after_staff["completion_remarks"], "Tightened fan mount and replaced capacitor.")
            self.assertTrue(after_staff["completion_photo_filename"].startswith("completion_"))
            saved_photos.append(after_staff["completion_photo_filename"])

            # Staff cannot invoke Admin inspect endpoint (403)
            self.assertEqual(self.client.post(f"/admin/complaint/{cid}/inspect", data={"action": "approve", "inspection_remarks": "Self"}).status_code, 403)
            self.client.get("/staff/logout")

            # 4. Admin logs in, sees Pending Inspections with completion photo preview & remarks
            self.client.post("/admin/login", data={"username": "admin", "password": "admin123"})
            adm_html = self.client.get("/admin/dashboard").data.decode("utf-8")
            self.assertIn("Pending Work Inspections", adm_html)
            self.assertIn(after_staff["completion_photo_filename"], adm_html)
            self.assertIn("Tightened fan mount and replaced capacitor.", adm_html)

            # Missing inspection remarks rejected (400)
            res_no_rem = self.client.post(f"/admin/complaint/{cid}/inspect", data={
                "action": "rework",
                "inspection_remarks": ""
            }, headers={"X-Requested-With": "XMLHttpRequest"})
            self.assertEqual(res_no_rem.status_code, 400)

            # Request Rework -> In Progress, Rework Requested, rework_count increments to 1
            res_rework = self.client.post(f"/admin/complaint/{cid}/inspect", data={
                "action": "rework",
                "inspection_remarks": "Fan speed regulator still loose; tighten switch plate."
            }, headers={"X-Requested-With": "XMLHttpRequest"})
            self.assertEqual(res_rework.status_code, 200)
            reworked = conn.execute("SELECT * FROM complaints WHERE id = ?", (cid,)).fetchone()
            self.assertEqual(reworked["status"], "In Progress")
            self.assertEqual(reworked["inspection_status"], "Rework Requested")
            self.assertEqual(reworked["rework_count"], 1)
            self.assertEqual(reworked["inspected_by"], "admin")
            self.assertTrue(len(reworked["inspected_at"]) > 0)

            # Staff resubmits after rework -> Admin approves & closes -> Resolved & Approved
            self.client.get("/admin/logout")
            self.client.post("/staff/login", data={"identifier": "INSP-STF-1", "password": "StfPass!101"})
            self.client.post(f"/staff/complaint/{cid}/update", data={
                "status": "Pending Inspection",
                "completion_remarks": "Tightened speed regulator and re-tested full speed."
            })
            self.client.get("/staff/logout")

            self.client.post("/admin/login", data={"username": "admin", "password": "admin123"})
            res_approve = self.client.post(f"/admin/complaint/{cid}/inspect", data={
                "action": "approve",
                "inspection_remarks": "Inspected on site; operating smoothly."
            }, headers={"X-Requested-With": "XMLHttpRequest"})
            self.assertEqual(res_approve.status_code, 200)

            approved = conn.execute("SELECT * FROM complaints WHERE id = ?", (cid,)).fetchone()
            self.assertEqual(approved["status"], "Resolved")
            self.assertEqual(approved["inspection_status"], "Approved")
            self.assertEqual(approved["rework_count"], 1)
            self.assertEqual(approved["inspected_by"], "admin")
            self.client.get("/admin/logout")
            print("[PASS] 2. Staff Pending Inspection submission, Admin Rework/Approval, rework_count, and RBAC verified.")
        finally:
            for p in saved_photos:
                fp = os.path.join("static", "uploads", p)
                if os.path.exists(fp):
                    os.remove(fp)
            if cid is not None:
                conn.execute("DELETE FROM priority_audit_logs WHERE complaint_id = ?", (cid,))
                conn.execute("DELETE FROM complaints WHERE id = ?", (cid,))
            conn.execute("DELETE FROM staff WHERE id IN (?, ?)", (stf1_id, stf2_id))
            conn.execute("DELETE FROM students WHERE id = ?", (stu_id,))
            conn.commit()
            conn.close()


if __name__ == "__main__":
    unittest.main()
