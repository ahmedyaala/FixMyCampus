import tests_db_env  # noqa: F401
import re
import sqlite3
import unittest
from datetime import datetime
from werkzeug.security import generate_password_hash
from app import app, DATABASE, init_db
from csrf_test_helper import CsrfClient


class TestTrackingIdPrefix(unittest.TestCase):
    def setUp(self):
        self.app = app
        self.app.config["TESTING"] = True
        init_db()
        self.client = CsrfClient(self.app.test_client())

    def test_01_new_aitm_format_across_all_portals_and_legacy_fmc_compatibility(self):
        """New complaints receive AITM- IDs across success, Student, Staff, Admin & tracking views; old FMC- IDs still work."""
        conn = sqlite3.connect(DATABASE)
        conn.row_factory = sqlite3.Row
        before_complaints = conn.execute("SELECT COUNT(*) FROM complaints").fetchone()[0]
        max_notif_id = conn.execute("SELECT COALESCE(MAX(id), 0) FROM notifications").fetchone()[0]
        max_act_id = conn.execute("SELECT COALESCE(MAX(id), 0) FROM activity_logs").fetchone()[0]
        dept_row = conn.execute("SELECT id FROM departments LIMIT 1").fetchone()
        dept_id = dept_row["id"] if dept_row else None

        created_cids = []
        created_stu_id = None
        created_stf_id = None

        try:
            year_str = datetime.now().strftime("%Y")
            now_str = datetime.now().strftime("%Y-%m-%d %H:%M")
            pw_hash = generate_password_hash("TrackPass@123")

            created_stu_id = conn.execute(
                "INSERT INTO students (college_id, name, email, department, password_hash, active, created_at) VALUES (?, ?, ?, ?, ?, 1, ?)",
                ("AITM-STU-01", "AITM Track Student", "aitm.stu@test.local", "CSE", pw_hash, now_str),
            ).lastrowid
            created_stf_id = conn.execute(
                "INSERT INTO staff (name, email, phone, department_id, active, created_at, staff_code, password_hash, availability) VALUES (?, ?, ?, ?, 1, ?, ?, ?, 'Available')",
                ("AITM Track Staff", "aitm.stf@test.local", "9000000777", dept_id, now_str, "STF-AITM", pw_hash),
            ).lastrowid
            conn.commit()

            # 1. Student submits complaint -> verify AITM- ID on complaint success page & Student Dashboard
            self.client.post("/student/login", data={"identifier": "aitm.stu@test.local", "password": "TrackPass@123"})
            r_sub = self.client.post(
                "/report",
                data={
                    "name": "AITM Track Student",
                    "email": "aitm.stu@test.local",
                    "title": "AITM Portal Propagation Check",
                    "category": "IT and Networking",
                    "location": "Block A Lab",
                    "description": "Testing new AITM tracking ID visibility across all dashboards.",
                },
            )
            self.assertEqual(r_sub.status_code, 200)
            c1 = conn.execute("SELECT * FROM complaints ORDER BY id DESC LIMIT 1").fetchone()
            created_cids.append(c1["id"])
            self.assertRegex(c1["tracking_id"], rf"^AITM-{year_str}-\d{{5,}}$")
            self.assertTrue(c1["tracking_id"].startswith("AITM-"))
            self.assertIn(c1["tracking_id"], r_sub.data.decode("utf-8"))

            stu_dash_html = self.client.get("/dashboard").data.decode("utf-8")
            self.assertIn(c1["tracking_id"], stu_dash_html)
            self.assertNotIn("FMC-...", stu_dash_html)
            self.assertEqual(self.client.get(f"/complaint/{c1['tracking_id']}").status_code, 200)
            self.client.get("/student/logout")

            # 2. Second complaint -> sequential increment
            self.client.post(
                "/report",
                data={
                    "name": "AITM Tester Two",
                    "email": "aitm.test2@campus.edu",
                    "title": "AITM Sequential Check Two",
                    "category": "Library and Laboratory",
                    "location": "Library Floor 2",
                    "description": "Testing sequential increment for second AITM tracking ID.",
                },
            )
            c2 = conn.execute("SELECT * FROM complaints ORDER BY id DESC LIMIT 1").fetchone()
            created_cids.append(c2["id"])
            self.assertRegex(c2["tracking_id"], rf"^AITM-{year_str}-\d{{5,}}$")
            self.assertEqual(int(c2["tracking_id"].split("-")[-1]), int(c1["tracking_id"].split("-")[-1]) + 1)

            # 3. Admin Dashboard shows AITM- ID and assigns c1 -> Staff; also verifies migrated AITM- IDs and zero FMC- remaining
            legacy_count = conn.execute("SELECT COUNT(*) FROM complaints WHERE UPPER(tracking_id) LIKE 'FMC-%'").fetchone()[0]
            self.assertEqual(legacy_count, 0, f"Found {legacy_count} unmigrated FMC- complaints!")
            migrated_row = conn.execute("SELECT tracking_id FROM complaints WHERE tracking_id LIKE 'AITM-%' ORDER BY id ASC LIMIT 1").fetchone()
            self.assertIsNotNone(migrated_row)
            migrated_tid = migrated_row["tracking_id"]

            r_mig_pub = self.client.get(f"/issue-status/{migrated_tid}")
            self.assertEqual(r_mig_pub.status_code, 200)
            self.assertIn(migrated_tid, r_mig_pub.data.decode("utf-8"))

            r_new_pub = self.client.get(f"/issue-status/{c1['tracking_id']}")
            self.assertEqual(r_new_pub.status_code, 200)
            self.assertIn(c1["tracking_id"], r_new_pub.data.decode("utf-8"))

            self.client.post("/admin/login", data={"username": "admin", "password": "admin123"})
            adm_dash_html = self.client.get("/admin/dashboard").data.decode("utf-8")
            self.assertIn(c1["tracking_id"], adm_dash_html)
            self.assertIn("AITM-000000", adm_dash_html)

            self.client.post(f"/admin/complaint/{c1['id']}/assign", data={"staff_id": str(created_stf_id)})
            self.assertEqual(self.client.get(f"/complaint/{migrated_tid}").status_code, 200)
            self.assertEqual(self.client.get(f"/complaint/{migrated_tid.lower()}").status_code, 200)
            self.assertEqual(self.client.get(f"/complaint/{c1['tracking_id']}").status_code, 200)
            csv_text = self.client.get("/admin/reports/complaints.csv").data.decode("utf-8")
            self.assertIn(c1["tracking_id"], csv_text)
            self.assertNotIn("FMC-", csv_text)
            self.client.get("/admin/logout")

            # 4. Staff Dashboard displays new AITM- ID
            self.client.post("/staff/login", data={"identifier": "aitm.stf@test.local", "password": "TrackPass@123"})
            stf_dash_html = self.client.get("/staff/dashboard").data.decode("utf-8")
            self.assertIn(c1["tracking_id"], stf_dash_html)
            self.assertEqual(self.client.get(f"/complaint/{c1['tracking_id']}").status_code, 200)
            self.client.get("/staff/logout")

            # 5. Anonymous grievance continues using GRV- prefix
            r_grv = self.client.post(
                "/grievance/student",
                data={
                    "reporting_mode": "Anonymous",
                    "grievance_category": "Harassment",
                    "accused_person_type": "Other",
                    "accused_person_name": "Grievance Prefix Check",
                    "incident_date": "2026-11-28",
                    "location": "Campus Yard",
                    "description": "Verifying grievance tracking code remains GRV-XXXXXXXX.",
                },
            )
            self.assertEqual(r_grv.status_code, 200)
            m_grv = re.search(r'id="anonTrackingCode">(GRV-[A-F0-9]+)<', r_grv.data.decode("utf-8"))
            self.assertIsNotNone(m_grv)
            g_row = conn.execute("SELECT id FROM grievances WHERE tracking_code = ?", (m_grv.group(1),)).fetchone()
            if g_row:
                conn.execute("DELETE FROM grievance_updates WHERE grievance_id = ?", (g_row["id"],))
                conn.execute("DELETE FROM grievances WHERE id = ?", (g_row["id"],))
                conn.commit()
            print(f"[PASS] AITM IDs ({c1['tracking_id']}, {c2['tracking_id']}) verified across success, Student, Staff, Admin, CSV & tracking views; {migrated_tid} migrated with 0 FMC- left.")
        finally:
            conn.execute("DELETE FROM activity_logs WHERE id > ?", (max_act_id,))
            conn.execute("DELETE FROM notifications WHERE id > ?", (max_notif_id,))
            for cid in created_cids:
                conn.execute("DELETE FROM priority_audit_logs WHERE complaint_id = ?", (cid,))
                conn.execute("DELETE FROM complaints WHERE id = ?", (cid,))
            if created_stf_id:
                conn.execute("DELETE FROM staff WHERE id = ?", (created_stf_id,))
            if created_stu_id:
                conn.execute("DELETE FROM students WHERE id = ?", (created_stu_id,))
            conn.commit()
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM complaints").fetchone()[0], before_complaints)
            conn.close()


if __name__ == "__main__":
    unittest.main()
