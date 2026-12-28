import tests_db_env  # noqa: F401
import csv
import io
import sqlite3
import unittest
from datetime import datetime
from werkzeug.security import generate_password_hash
from app import app, DATABASE, init_db, _sanitize_csv_cell
from csrf_test_helper import CsrfClient


class TestPhase5NotificationsAnalyticsReports(unittest.TestCase):
    def setUp(self):
        self.app = app
        self.app.config["TESTING"] = True
        self.client = CsrfClient(self.app.test_client())
        init_db()

    def test_01_tables_and_csv_sanitizer(self):
        """Verify notifications & activity_logs tables exist and CSV formula sanitizer works."""
        conn = sqlite3.connect(DATABASE)
        n_cols = {r[1] for r in conn.execute("PRAGMA table_info(notifications)").fetchall()}
        a_cols = {r[1] for r in conn.execute("PRAGMA table_info(activity_logs)").fetchall()}
        conn.close()

        expected_n = {
            "id", "recipient_role", "recipient_id", "title", "message",
            "notification_type", "related_type", "related_id", "is_read", "created_at",
        }
        expected_a = {
            "id", "actor_role", "actor_id", "action", "description",
            "related_type", "related_id", "created_at",
        }
        self.assertTrue(expected_n.issubset(n_cols), f"Missing notifications columns: {expected_n - n_cols}")
        self.assertTrue(expected_a.issubset(a_cols), f"Missing activity_logs columns: {expected_a - a_cols}")

        # Test formula injection sanitizer
        self.assertEqual(_sanitize_csv_cell("=CMD('calc')"), "'=CMD('calc')")
        self.assertEqual(_sanitize_csv_cell("+1+1"), "'+1+1")
        self.assertEqual(_sanitize_csv_cell("-2+3"), "'-2+3")
        self.assertEqual(_sanitize_csv_cell("@SUM(A1:A2)"), "'@SUM(A1:A2)")
        self.assertEqual(_sanitize_csv_cell("\tcmd"), "'\tcmd")
        self.assertEqual(_sanitize_csv_cell("Normal Campus Text"), "Normal Campus Text")
        print("[PASS] 0 & 13a. notifications / activity_logs schemas and CSV sanitizer verified.")

    def test_02_end_to_end_notifications_activity_analytics_and_reports(self):
        """Tests 1-15 end-to-end across Student, Staff, and Admin portals."""
        conn = sqlite3.connect(DATABASE)
        conn.row_factory = sqlite3.Row

        before_complaints = conn.execute("SELECT COUNT(*) FROM complaints").fetchone()[0]
        before_students = conn.execute("SELECT COUNT(*) FROM students").fetchone()[0]
        before_staff = conn.execute("SELECT COUNT(*) FROM staff").fetchone()[0]
        before_expenses = conn.execute("SELECT COUNT(*) FROM repair_expenses").fetchone()[0]
        before_grievances = conn.execute("SELECT COUNT(*) FROM grievances").fetchone()[0]
        max_notif_id = conn.execute("SELECT COALESCE(MAX(id), 0) FROM notifications").fetchone()[0]
        max_act_id = conn.execute("SELECT COALESCE(MAX(id), 0) FROM activity_logs").fetchone()[0]

        dept_row = conn.execute("SELECT id FROM departments LIMIT 1").fetchone()
        dept_id = dept_row["id"] if dept_row else None

        created_student_ids = []
        created_staff_ids = []
        created_complaint_ids = []
        created_expense_ids = []
        created_grievance_ids = []

        try:
            now_str = datetime.now().strftime("%Y-%m-%d %H:%M")
            pw_hash = generate_password_hash("Phase5Pass@123")

            cur = conn.execute(
                """
                INSERT INTO students (college_id, name, email, department, password_hash, active, created_at)
                VALUES (?, ?, ?, ?, ?, 1, ?)
                """,
                ("P5-STU-001", "Phase5 Student One", "p5stu1@test.local", "CSE", pw_hash, now_str),
            )
            stu1_id = cur.lastrowid
            created_student_ids.append(stu1_id)

            cur = conn.execute(
                """
                INSERT INTO students (college_id, name, email, department, password_hash, active, created_at)
                VALUES (?, ?, ?, ?, ?, 1, ?)
                """,
                ("P5-STU-002", "Phase5 Student Two", "p5stu2@test.local", "ECE", pw_hash, now_str),
            )
            stu2_id = cur.lastrowid
            created_student_ids.append(stu2_id)

            cur = conn.execute(
                """
                INSERT INTO staff (name, email, phone, department_id, active, created_at, staff_code, password_hash, availability)
                VALUES (?, ?, ?, ?, 1, ?, ?, ?, 'Available')
                """,
                ("Phase5 Staff One", "p5staff1@test.local", "9000000501", dept_id, now_str, "STF-P501", pw_hash),
            )
            staff1_id = cur.lastrowid
            created_staff_ids.append(staff1_id)

            cur = conn.execute(
                """
                INSERT INTO staff (name, email, phone, department_id, active, created_at, staff_code, password_hash, availability)
                VALUES (?, ?, ?, ?, 1, ?, ?, ?, 'Available')
                """,
                ("Phase5 Staff Two", "p5staff2@test.local", "9000000502", dept_id, now_str, "STF-P502", pw_hash),
            )
            staff2_id = cur.lastrowid
            created_staff_ids.append(staff2_id)
            conn.commit()

            # 1. Trigger complaint submission with formula-like text in title to test CSV injection protection later too
            self.client.post("/student/login", data={"identifier": "p5stu1@test.local", "password": "Phase5Pass@123"})
            r_rep1 = self.client.post(
                "/report",
                data={
                    "name": "Phase5 Student One",
                    "email": "p5stu1@test.local",
                    "title": "=CMD('evil') Exposed live fire hazard wires",
                    "category": "Electrical and Electronics",
                    "location": "@SUM(Lab1) Switchboard",
                    "description": "Exposed live electrical wire sparking dangerously near water cooler.",
                    "duplicate_action": "submit_anyway",
                },
            )
            self.assertEqual(r_rep1.status_code, 200)
            c1 = conn.execute(
                "SELECT * FROM complaints WHERE student_id = ? ORDER BY id DESC LIMIT 1",
                (stu1_id,),
            ).fetchone()
            self.assertIsNotNone(c1)
            created_complaint_ids.append(c1["id"])

            # Submit second complaint for duplicate confirm test & Student 2 notification test
            self.client.get("/student/logout")
            self.client.post("/student/login", data={"identifier": "p5stu2@test.local", "password": "Phase5Pass@123"})
            r_rep2 = self.client.post(
                "/report",
                data={
                    "name": "Phase5 Student Two",
                    "email": "p5stu2@test.local",
                    "title": "+1+1 Water pipe tap leaking in block B",
                    "category": "Plumbing and Water",
                    "location": "Block B Ground Floor",
                    "description": "Water pipe leaking rapidly across floor.",
                    "duplicate_action": "submit_anyway",
                },
            )
            self.assertEqual(r_rep2.status_code, 200)
            c2 = conn.execute(
                "SELECT * FROM complaints WHERE student_id = ? ORDER BY id DESC LIMIT 1",
                (stu2_id,),
            ).fetchone()
            self.assertIsNotNone(c2)
            created_complaint_ids.append(c2["id"])

            # Student 1 anonymous grievance (must NOT expose identity in activity logs or grievance CSV)
            self.client.get("/student/logout")
            self.client.post("/student/login", data={"identifier": "p5stu1@test.local", "password": "Phase5Pass@123"})
            self.client.post(
                "/grievance/student",
                data={
                    "reporting_mode": "Anonymous",
                    "grievance_category": "Harassment",
                    "accused_person_type": "Faculty / Staff",
                    "accused_person_name": "Anonymous Subject",
                    "incident_date": "2026-11-24",
                    "location": "Block A Hallway",
                    "description": "Anonymous conduct report for Phase 5 privacy verification.",
                },
            )
            g_anon = conn.execute(
                "SELECT * FROM grievances WHERE reporting_mode = 'Anonymous' ORDER BY id DESC LIMIT 1"
            ).fetchone()
            self.assertIsNotNone(g_anon)
            created_grievance_ids.append(g_anon["id"])

            # Student 1 confidential grievance (must exclude reporter PII from grievance CSV!)
            self.client.post(
                "/grievance/student",
                data={
                    "reporting_mode": "Confidential",
                    "grievance_category": "Misuse of authority",
                    "accused_person_type": "Faculty / Staff",
                    "accused_person_name": "Confidential Subject",
                    "incident_date": "2026-11-24",
                    "location": "Library Office",
                    "description": "Confidential conduct report for Phase 5 CSV privacy check.",
                },
            )
            g_conf = conn.execute(
                "SELECT * FROM grievances WHERE reporting_mode = 'Confidential' AND reporter_student_id = ? ORDER BY id DESC LIMIT 1",
                (stu1_id,),
            ).fetchone()
            self.assertIsNotNone(g_conf)
            created_grievance_ids.append(g_conf["id"])
            self.client.get("/student/logout")

            # Admin assigns c1 -> staff1, changes priority, updates c2 status -> creates notifications for Student 1, Student 2, Staff 1
            self.client.post("/admin/login", data={"username": "admin", "password": "admin123"})
            self.client.post(f"/admin/complaint/{c1['id']}/assign", data={"staff_id": str(staff1_id)})
            self.client.post(
                f"/admin/complaint/{c1['id']}/priority",
                data={"priority": "High", "priority_reason": "Phase 5 audit test escalation"},
            )
            self.client.post(
                f"/admin/complaint/{c2['id']}/update",
                data={"status": "In Progress", "admin_remarks": "Technician dispatched"},
            )
            self.client.post(
                f"/admin/complaint/{c2['id']}/duplicate-review",
                data={"action": "confirm", "duplicate_of_id": str(c1["id"])},
            )
            self.client.get("/admin/logout")

            # Staff 1 submits work completion + expense, Staff 2 checks isolation
            self.client.post("/staff/login", data={"identifier": "p5staff1@test.local", "password": "Phase5Pass@123"})
            self.client.post(
                f"/staff/complaint/{c1['id']}/update",
                data={"status": "Pending Inspection", "completion_remarks": "Replaced hazard wiring"},
            )
            self.client.post(
                "/staff/expenses/submit",
                data={
                    "complaint_id": str(c1["id"]),
                    "item_description": "-100% Pure Copper Coil",
                    "expense_category": "Materials",
                    "quantity": "2",
                    "unit_cost": "150",
                    "vendor_name": "=VENDOR() Co",
                },
            )
            exp1 = conn.execute(
                "SELECT * FROM repair_expenses WHERE complaint_id = ? ORDER BY id DESC LIMIT 1",
                (c1["id"],),
            ).fetchone()
            self.assertIsNotNone(exp1)
            created_expense_ids.append(exp1["id"])
            self.client.get("/staff/logout")

            # Admin inspects c1 (Approve), approves expense & marks Paid, updates grievance
            self.client.post("/admin/login", data={"username": "admin", "password": "admin123"})
            self.client.post(
                f"/admin/complaint/{c1['id']}/inspect",
                data={"action": "approve", "inspection_remarks": "Verified safe wiring repair"},
            )
            self.client.post(f"/admin/expenses/{exp1['id']}/review", data={"action": "approve", "review_remarks": "OK"})
            self.client.post(f"/admin/expenses/{exp1['id']}/review", data={"action": "mark_paid"})
            self.client.post(
                f"/admin/grievances/{g_conf['id']}/update",
                data={"status": "Under Review", "admin_remarks": "Assigned to committee"},
            )
            self.client.get("/admin/logout")

            # 2, 4, 5. Student Notification Isolation & Read Controls
            stu1_notifs = conn.execute(
                "SELECT * FROM notifications WHERE recipient_role = 'student' AND recipient_id = ?",
                (stu1_id,),
            ).fetchall()
            stu2_notifs = conn.execute(
                "SELECT * FROM notifications WHERE recipient_role = 'student' AND recipient_id = ?",
                (stu2_id,),
            ).fetchall()
            self.assertGreaterEqual(len(stu1_notifs), 2)
            self.assertGreaterEqual(len(stu2_notifs), 1)

            self.client.post("/student/login", data={"identifier": "p5stu2@test.local", "password": "Phase5Pass@123"})
            s2_html = self.client.get("/notifications").data.decode("utf-8")
            self.assertIn(c2["tracking_id"], s2_html)
            self.assertNotIn(c1["tracking_id"], s2_html)
            # Student 2 CANNOT mark Student 1's notification read (403)
            self.assertEqual(self.client.post(f"/notifications/{stu1_notifs[0]['id']}/read").status_code, 403)
            self.client.get("/student/logout")

            # Student 1 marks one read, then marks all read without affecting Student 2
            self.client.post("/student/login", data={"identifier": "p5stu1@test.local", "password": "Phase5Pass@123"})
            self.assertEqual(self.client.post(f"/notifications/{stu1_notifs[0]['id']}/read").status_code, 302)
            self.assertEqual(
                conn.execute("SELECT is_read FROM notifications WHERE id = ?", (stu1_notifs[0]["id"],)).fetchone()[0],
                1,
            )
            self.assertEqual(self.client.post("/notifications/mark-all-read").status_code, 302)
            unread_s1 = conn.execute(
                "SELECT COUNT(*) FROM notifications WHERE recipient_role = 'student' AND recipient_id = ? AND is_read = 0",
                (stu1_id,),
            ).fetchone()[0]
            unread_s2 = conn.execute(
                "SELECT COUNT(*) FROM notifications WHERE recipient_role = 'student' AND recipient_id = ? AND is_read = 0",
                (stu2_id,),
            ).fetchone()[0]
            self.assertEqual(unread_s1, 0)
            self.assertGreaterEqual(unread_s2, 1, "Marking all read for Student 1 must NOT affect Student 2.")
            self.assertIn("🔔 Notifications", self.client.get("/dashboard").data.decode("utf-8"))
            self.client.get("/student/logout")
            print("[PASS] 1, 2, 4 & 5. Notification creation, Student isolation, Mark Read & Mark All Read verified.")

            # 3. Staff Notification Isolation
            staff1_notifs = conn.execute(
                "SELECT * FROM notifications WHERE recipient_role = 'staff' AND recipient_id = ?",
                (staff1_id,),
            ).fetchall()
            self.assertGreaterEqual(len(staff1_notifs), 2)

            self.client.post("/staff/login", data={"identifier": "p5staff2@test.local", "password": "Phase5Pass@123"})
            st2_html = self.client.get("/notifications").data.decode("utf-8")
            self.assertNotIn(c1["tracking_id"], st2_html)
            self.assertEqual(self.client.post(f"/notifications/{staff1_notifs[0]['id']}/read").status_code, 403)
            self.assertIn("🔔 Notifications", self.client.get("/staff/dashboard").data.decode("utf-8"))
            self.client.get("/staff/logout")
            print("[PASS] 3. Staff notification isolation verified.")

            # 8a. Student & Staff blocked (403) from Admin Analytics, Activity Logs, and CSV Reports
            for login_url, creds in [
                ("/student/login", {"identifier": "p5stu1@test.local", "password": "Phase5Pass@123"}),
                ("/staff/login", {"identifier": "p5staff1@test.local", "password": "Phase5Pass@123"}),
            ]:
                self.client.post(login_url, data=creds)
                for protected_url in [
                    "/admin/analytics",
                    "/admin/activity-logs",
                    "/admin/reports/complaints.csv",
                    "/admin/reports/expenses.csv",
                    "/admin/reports/grievances.csv",
                    "/admin/reports/monthly-summary.csv",
                ]:
                    self.assertEqual(self.client.get(protected_url).status_code, 403, f"Expected 403 on {protected_url}")
                self.client.get("/student/logout" if "student" in login_url else "/staff/logout")
            print("[PASS] 8. Students and Staff strictly blocked (403) from Admin analytics, logs, and CSV exports.")

            # 6 & 7. Activity Logs completeness and Anonymous Grievance Privacy
            self.client.post("/admin/login", data={"username": "admin", "password": "admin123"})
            logs_html = self.client.get("/admin/activity-logs").data.decode("utf-8")
            act_rows = conn.execute("SELECT * FROM activity_logs WHERE id > ?", (max_act_id,)).fetchall()
            actions_seen = {r["action"] for r in act_rows}
            for expected_act in [
                "Complaint Submitted", "Staff Assigned", "Priority Changed",
                "Complaint Status Changed", "Work Completion Submitted",
                "Inspection Approved", "Expense Submitted", "Expense Approved",
                "Expense Paid", "Grievance Submitted", "Grievance Status Updated",
                "Duplicate Confirmed",
            ]:
                self.assertIn(expected_act, actions_seen, f"Missing activity action: {expected_act}")

            anon_logs = [r for r in act_rows if g_anon["tracking_code"] in r["description"]]
            self.assertEqual(len(anon_logs), 1)
            self.assertEqual(anon_logs[0]["actor_role"], "anonymous")
            self.assertIsNone(anon_logs[0]["actor_id"])
            self.assertNotIn("Phase5 Student One", anon_logs[0]["description"])
            self.assertNotIn("p5stu1@test.local", anon_logs[0]["description"])
            self.assertIn("Notifications", self.client.get("/admin/dashboard").data.decode("utf-8"))
            self.assertIn("Activity History", logs_html)
            print("[PASS] 6 & 7. Activity logs recorded for all key actions with anonymous grievance privacy preserved.")

            # 9. Admin Analytics calculations match live SQLite + invalid date rejected (400)
            self.assertEqual(self.client.get("/admin/analytics?start_date=not-a-date").status_code, 400)
            analytics_res = self.client.get("/admin/analytics")
            self.assertEqual(analytics_res.status_code, 200)
            analytics_html = analytics_res.data.decode("utf-8")
            actual_total_complaints = conn.execute("SELECT COUNT(*) FROM complaints").fetchone()[0]
            self.assertIn(f">{actual_total_complaints}<", analytics_html)
            self.assertIn("Phase5 Staff One", analytics_html)
            print("[PASS] 9. Admin Analytics displays live SQLite metrics and rejects invalid filter dates.")

            # 10, 11, 12, 13. CSV Report Downloads, Privacy Exclusion, and Formula Injection Neutralization
            r_comp = self.client.get("/admin/reports/complaints.csv")
            self.assertEqual(r_comp.status_code, 200)
            self.assertIn("text/csv", r_comp.content_type)
            comp_csv_text = r_comp.data.decode("utf-8")
            self.assertIn(c1["tracking_id"], comp_csv_text)
            self.assertIn("'=CMD('evil') Exposed live fire hazard wires", comp_csv_text)
            self.assertIn("'@SUM(Lab1) Switchboard", comp_csv_text)
            self.assertIn("'+1+1 Water pipe tap leaking in block B", comp_csv_text)
            self.assertNotIn("password_hash", comp_csv_text)

            r_exp = self.client.get("/admin/reports/expenses.csv")
            self.assertEqual(r_exp.status_code, 200)
            exp_csv_text = r_exp.data.decode("utf-8")
            self.assertIn("'-100% Pure Copper Coil", exp_csv_text)
            self.assertIn("'=VENDOR() Co", exp_csv_text)
            self.assertIn("Paid", exp_csv_text)

            r_grv = self.client.get("/admin/reports/grievances.csv")
            self.assertEqual(r_grv.status_code, 200)
            grv_csv_text = r_grv.data.decode("utf-8")
            self.assertIn(g_anon["tracking_code"], grv_csv_text)
            self.assertIn(g_conf["tracking_code"], grv_csv_text)
            self.assertNotIn("Phase5 Student One", grv_csv_text)
            self.assertNotIn("p5stu1@test.local", grv_csv_text)
            self.assertNotIn("recovery_pin_hash", grv_csv_text)
            self.assertNotIn("evidence_filename", grv_csv_text)

            r_mon = self.client.get("/admin/reports/monthly-summary.csv")
            self.assertEqual(r_mon.status_code, 200)
            parsed_rows = list(csv.reader(io.StringIO(r_mon.data.decode("utf-8"))))
            self.assertGreaterEqual(len(parsed_rows), 2)
            self.assertEqual(parsed_rows[0][0], "Month")
            self.client.get("/admin/logout")
            print("[PASS] 10, 11, 12 & 13b. CSV downloads, formula neutralization, and grievance PII exclusion verified.")
        finally:
            conn.execute("DELETE FROM activity_logs WHERE id > ?", (max_act_id,))
            conn.execute("DELETE FROM notifications WHERE id > ?", (max_notif_id,))
            for gid in created_grievance_ids:
                conn.execute("DELETE FROM grievance_updates WHERE grievance_id = ?", (gid,))
                conn.execute("DELETE FROM grievances WHERE id = ?", (gid,))
            for eid in created_expense_ids:
                conn.execute("DELETE FROM repair_expenses WHERE id = ?", (eid,))
            for cid in created_complaint_ids:
                conn.execute("DELETE FROM priority_audit_logs WHERE complaint_id = ?", (cid,))
                conn.execute("DELETE FROM complaints WHERE id = ?", (cid,))
            for sid in created_staff_ids:
                conn.execute("DELETE FROM staff WHERE id = ?", (sid,))
            for stuid in created_student_ids:
                conn.execute("DELETE FROM students WHERE id = ?", (stuid,))
            conn.commit()

            self.assertEqual(conn.execute("SELECT COUNT(*) FROM complaints").fetchone()[0], before_complaints)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM students").fetchone()[0], before_students)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM staff").fetchone()[0], before_staff)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM repair_expenses").fetchone()[0], before_expenses)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM grievances").fetchone()[0], before_grievances)
            conn.close()
            print("[PASS] 15. Existing users, complaints, expenses, and grievances remained untouched.")


if __name__ == "__main__":
    unittest.main()
