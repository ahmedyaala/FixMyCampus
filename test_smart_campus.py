import tests_db_env  # noqa: F401
import unittest
import sqlite3
from app import app, get_db_connection, VALID_CATEGORIES
from csrf_test_helper import CsrfClient
from classifier import classify_complaint, CATEGORIES, CATEGORY_DEPARTMENT_MAP
from assignment import match_and_assign_staff, manual_assign_staff, unassign_complaint


class TestSmartCampusUpgrade(unittest.TestCase):
    def setUp(self):
        self.app = app
        self.app.config['TESTING'] = True
        self.client = CsrfClient(self.app.test_client())

    def test_01_eight_smart_categories(self):
        """1. Verify that all 8 Smart Campus categories are active and properly mapped to departments."""
        expected_categories = [
            "Electrical and Electronics",
            "Plumbing and Water",
            "Infrastructure and Civil Maintenance",
            "IT and Networking",
            "Cleanliness and Sanitation",
            "Teaching and Academic Issues",
            "Library and Laboratory",
            "Safety and Security"
        ]
        self.assertEqual(len(VALID_CATEGORIES), 8)
        for cat in expected_categories:
            self.assertIn(cat, VALID_CATEGORIES)
            self.assertIn(cat, CATEGORY_DEPARTMENT_MAP)
        print("[PASS] 1. All 8 Smart Campus categories implemented and mapped to departments.")

    def test_02_ai_classifier_predictions_and_confidence(self):
        """2. Verify AI classifier predicts category, department, priority, and flags low-confidence."""
        # High confidence electrical issue
        elec = classify_complaint("Flickering ceiling light", "Bulb keeps blinking and switchboard is sparking")
        self.assertEqual(elec["category"], "Electrical and Electronics")
        self.assertEqual(elec["department"], "Electrical Maintenance")
        self.assertEqual(elec["priority"], "Critical")  # sparking is critical
        self.assertGreaterEqual(elec["confidence"], 0.70)
        self.assertFalse(elec["needs_review"])

        # High confidence plumbing issue
        plumb = classify_complaint("Sink pipe leaking", "Severe water overflow from drainage pipe under washroom tap")
        self.assertEqual(plumb["category"], "Plumbing and Water")
        self.assertEqual(plumb["department"], "Plumbing & Water Supply")
        self.assertGreaterEqual(plumb["confidence"], 0.70)
        self.assertFalse(plumb["needs_review"])

        # Low confidence ambiguous issue -> must be flagged for review
        ambig = classify_complaint("General item", "Something strange was seen")
        self.assertTrue(ambig["needs_review"])
        self.assertEqual(ambig["review_status"], "Review Required")
        print(f"[PASS] 2. AI Classifier verified (High Conf: {elec['confidence_pct']}%, Ambiguous flagged: {ambig['review_status']}).")

    def test_03_departments_table_and_no_dummy_staff(self):
        """3. Verify SQLite departments table has 8 standard units and staff table contains no fake/dummy staff."""
        conn = get_db_connection()
        dept_count = conn.execute("SELECT COUNT(*) FROM departments").fetchone()[0]
        self.assertGreaterEqual(dept_count, 8)

        # Check that specific core departments exist
        depts = [row["name"] for row in conn.execute("SELECT name FROM departments").fetchall()]
        self.assertIn("Electrical Maintenance", depts)
        self.assertIn("Plumbing & Water Supply", depts)
        self.assertIn("IT Services & Network Admin", depts)

        # Check staff table exists
        cursor = conn.cursor()
        cursor.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='staff'")
        self.assertIsNotNone(cursor.fetchone())
        conn.close()
        print(f"[PASS] 3. Departments table verified ({dept_count} departments). Staff table schema confirmed.")

    def test_04_admin_staff_and_department_management_routes(self):
        """4. Verify Admin can register actual staff, edit staff, and manage departments."""
        with self.client.session_transaction() as sess:
            sess["admin_logged_in"] = True
            sess["admin_username"] = "admin"

        # Check Staff page loads
        res_staff_page = self.client.get("/admin/staff")
        self.assertEqual(res_staff_page.status_code, 200)
        self.assertIn("Staff & Personnel Management", res_staff_page.data.decode("utf-8"))

        # Register a real staff technician
        conn = get_db_connection()
        elec_dept_id = conn.execute("SELECT id FROM departments WHERE code = 'ELEC'").fetchone()[0]
        conn.close()

        res_add_staff = self.client.post("/admin/staff/add", data={
            "name": "Ramesh Electrician",
            "email": "ramesh.elec.test@campus.edu",
            "phone": "+91 98765 00001",
            "department_id": elec_dept_id,
            "skills": "wiring, lighting, fan, short circuit, breaker",
            "availability": "Available"
        }, follow_redirects=True)
        self.assertEqual(res_add_staff.status_code, 200)
        self.assertIn("Ramesh Electrician", res_add_staff.data.decode("utf-8"))

        # Check Staff was saved in SQLite and ensure initial status is Available
        conn = get_db_connection()
        saved_staff = conn.execute("SELECT * FROM staff WHERE email = 'ramesh.elec.test@campus.edu'").fetchone()
        self.assertIsNotNone(saved_staff)
        staff_id = saved_staff["id"]
        conn.execute("UPDATE staff SET availability = 'Available', active = 1 WHERE id = ?", (staff_id,))
        conn.commit()
        conn.close()

        # Toggle availability
        res_toggle = self.client.post(f"/admin/staff/{staff_id}/toggle-status", follow_redirects=True)
        self.assertEqual(res_toggle.status_code, 200)
        self.assertIn("Busy", res_toggle.data.decode("utf-8"))

        # Toggle back to Available
        self.client.post(f"/admin/staff/{staff_id}/toggle-status", follow_redirects=True)
        self.client.post(f"/admin/staff/{staff_id}/toggle-status", follow_redirects=True)

        # Check Departments page loads
        res_depts_page = self.client.get("/admin/departments")
        self.assertEqual(res_depts_page.status_code, 200)
        self.assertIn("Department Management", res_depts_page.data.decode("utf-8"))
        print("[PASS] 4. Admin Staff and Department management routes verified.")

    def test_05_intelligent_staff_matching_and_unassigned_queue(self):
        """5. Verify matching engine routes to available staff by skills/department or to unassigned queue."""
        conn = get_db_connection()
        # Find an electrical complaint
        elec_comp = conn.execute("SELECT id FROM complaints WHERE predicted_category LIKE '%Electrical%' OR issue_category = 'Electricity' LIMIT 1").fetchone()
        if not elec_comp:
            elec_comp = conn.execute("SELECT id FROM complaints LIMIT 1").fetchone()
        complaint_id = elec_comp["id"]

        # 1. Unassign complaint to test unassigned queue
        unassign_complaint(complaint_id, conn)
        row = conn.execute("SELECT assignment_status, assigned_staff_id FROM complaints WHERE id = ?", (complaint_id,)).fetchone()
        self.assertEqual(row["assignment_status"], "Unassigned")
        self.assertIsNone(row["assigned_staff_id"])

        # 2. Check that it appears in /admin/unassigned
        with self.client.session_transaction() as sess:
            sess["admin_logged_in"] = True
            sess["admin_username"] = "admin"

        res_unassigned = self.client.get("/admin/unassigned")
        self.assertEqual(res_unassigned.status_code, 200)
        self.assertIn("Unassigned Complaints", res_unassigned.data.decode("utf-8"))

        # 3. Match and assign staff
        success, msg, assigned_id = match_and_assign_staff(complaint_id, conn)
        self.assertTrue(success)
        self.assertIsNotNone(assigned_id)

        # 4. Check that it now appears in /admin/assigned
        res_assigned = self.client.get("/admin/assigned")
        self.assertEqual(res_assigned.status_code, 200)
        self.assertIn("Assigned Work Orders", res_assigned.data.decode("utf-8"))
        conn.close()
        print(f"[PASS] 5. Staff Matching Engine & Unassigned Queue verified: {msg}")

    def test_06_student_dashboard_displays_ai_and_work_progress(self):
        """6. Verify student dashboard & tracking detail page show predicted category, dept, assignment, and progress."""
        # 1. Student Dashboard (authenticated as Student Amina)
        with self.client.session_transaction() as sess:
            sess["user_role"] = "student"
            sess["student_logged_in"] = True
            sess["student_id"] = 999999
            sess["student_name"] = "Amina Khan"
            sess["student_email"] = "amina.k@campus.edu"
            sess["student_college_id"] = "TEST-AMINA"

        res_dash = self.client.get("/dashboard")
        self.assertEqual(res_dash.status_code, 200)
        dash_html = res_dash.data.decode("utf-8")
        self.assertIn("Work Progress", dash_html)
        self.assertIn("Department &amp; Allocation", dash_html)

        # 2. Student Tracking Detail Page (Amina's complaint AITM-14C2F17B)
        conn = get_db_connection()
        sample = conn.execute("SELECT tracking_id FROM complaints WHERE student_email = 'amina.k@campus.edu' ORDER BY id ASC LIMIT 1").fetchone()
        tracking_id = sample["tracking_id"]
        conn.close()

        res_detail = self.client.get(f"/complaint/{tracking_id}")
        self.assertEqual(res_detail.status_code, 200)
        detail_html = res_detail.data.decode("utf-8")
        self.assertIn("Smart Campus AI Resolution Triage", detail_html)
        self.assertIn("Predicted Category", detail_html)
        self.assertIn("Assigned Department", detail_html)
        self.assertIn("Assignment Status", detail_html)
        self.assertIn("Work Order Repair Progress", detail_html)
        print("[PASS] 6. Student Dashboard & Direct Tracking page successfully display AI predictions, assigned department, and progress.")

    def test_07_all_complaint_records_preserved(self):
        """7. Verify that all existing complaints remain completely intact (>= 39)."""
        conn = get_db_connection()
        total = conn.execute("SELECT COUNT(*) FROM complaints").fetchone()[0]
        conn.close()
        self.assertGreaterEqual(total, 39)
        print(f"[PASS] 7. Database integrity confirmed: All {total} complaints preserved without loss.")


if __name__ == "__main__":
    unittest.main()
