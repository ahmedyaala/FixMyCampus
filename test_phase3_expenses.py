import tests_db_env  # noqa: F401
import io
import os
import sqlite3
import unittest
from datetime import datetime
from werkzeug.security import generate_password_hash
from app import app, DATABASE, RECEIPT_FOLDER, init_db
from csrf_test_helper import CsrfClient


class TestPhase3RepairExpenses(unittest.TestCase):
    def setUp(self):
        self.app = app
        self.app.config["TESTING"] = True
        self.client = CsrfClient(self.app.test_client())
        init_db()

    def test_01_repair_expenses_schema(self):
        """1. repair_expenses table exists with all required columns and foreign keys."""
        conn = sqlite3.connect(DATABASE)
        cols = {row[1] for row in conn.execute("PRAGMA table_info(repair_expenses)").fetchall()}
        fks = conn.execute("PRAGMA foreign_key_list(repair_expenses)").fetchall()
        conn.close()

        expected_cols = {
            "id", "complaint_id", "staff_id", "item_description",
            "expense_category", "quantity", "unit_cost", "total_amount",
            "vendor_name", "receipt_filename", "approval_status",
            "payment_status", "submitted_at", "reviewed_by",
            "reviewed_at", "review_remarks", "paid_at",
        }
        self.assertTrue(expected_cols.issubset(cols), f"Missing columns: {expected_cols - cols}")
        fk_tables = {row[2] for row in fks}
        self.assertIn("complaints", fk_tables)
        self.assertIn("staff", fk_tables)
        print("[PASS] 1. repair_expenses table schema and foreign keys verified.")

    def test_02_to_12_end_to_end_expenses_workflow_and_security(self):
        """
        Tests 2-12:
        2. Staff submits expense for assigned complaint & server calculates quantity * unit_cost
        3. Negative/zero/invalid quantities & amounts rejected
        4. Unassigned staff cannot submit expense (403)
        5. Admin approves expense
        6. Admin rejects expense; empty rejection reason rejected (400)
        7. Admin marks Approved expense Paid; unapproved (Pending/Rejected) cannot be marked Paid (400)
        8. Staff cannot approve, mark Paid, or tamper with approval_status/payment_status fields (403)
        9. Receipt validation rejects invalid extensions & >5MB files; accepts valid PNG/PDF in private storage
        10. Unauthorized receipt access blocked (Student 403, other Staff 403, anonymous 302; Admin & submitting Staff 200)
        11. Per-complaint totals & Admin filters work on /admin/expenses and /admin/dashboard analytics/modal
        12. Existing complaints and user accounts remain untouched
        """
        conn = sqlite3.connect(DATABASE)
        conn.row_factory = sqlite3.Row
        before_complaints = conn.execute("SELECT COUNT(*) FROM complaints").fetchone()[0]
        before_students = conn.execute("SELECT COUNT(*) FROM students").fetchone()[0]
        before_staff = conn.execute("SELECT COUNT(*) FROM staff").fetchone()[0]

        dept_row = conn.execute("SELECT id FROM departments LIMIT 1").fetchone()
        dept_id = dept_row["id"] if dept_row else None

        created_staff_ids = []
        created_student_ids = []
        created_complaint_ids = []
        created_expense_ids = []
        created_receipt_paths = []

        try:
            now_str = datetime.now().strftime("%Y-%m-%d %H:%M")
            pw_hash = generate_password_hash("TestPass@123")

            # Create two test staff members, one test student, and two test complaints
            cur = conn.execute(
                """
                INSERT INTO staff (name, email, phone, department_id, active, created_at, staff_code, password_hash, availability)
                VALUES (?, ?, ?, ?, 1, ?, ?, ?, 'Available')
                """,
                ("Phase3 Tech One", "p3staff1@test.local", "9000000101", dept_id, now_str, "STF-P301", pw_hash),
            )
            staff1_id = cur.lastrowid
            created_staff_ids.append(staff1_id)

            cur = conn.execute(
                """
                INSERT INTO staff (name, email, phone, department_id, active, created_at, staff_code, password_hash, availability)
                VALUES (?, ?, ?, ?, 1, ?, ?, ?, 'Available')
                """,
                ("Phase3 Tech Two", "p3staff2@test.local", "9000000102", dept_id, now_str, "STF-P302", pw_hash),
            )
            staff2_id = cur.lastrowid
            created_staff_ids.append(staff2_id)

            cur = conn.execute(
                """
                INSERT INTO students (college_id, name, email, department, password_hash, active, created_at)
                VALUES (?, ?, ?, ?, ?, 1, ?)
                """,
                ("P3-STU-001", "Phase3 Student", "p3student@test.local", "CSE", pw_hash, now_str),
            )
            stu_id = cur.lastrowid
            created_student_ids.append(stu_id)

            cur = conn.execute(
                """
                INSERT INTO complaints (
                    tracking_id, student_id, student_name, student_email, issue_title,
                    issue_category, campus_location, issue_description, status, submitted_at,
                    priority, assigned_department_id, assigned_staff_id
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'In Progress', ?, 'High', ?, ?)
                """,
                (
                    "AITM-P3T001", stu_id, "Phase3 Student", "p3student@test.local",
                    "Phase 3 Switchboard Burn Repair", "Electrical and Electronics",
                    "Block C Lab 2", "Switchboard burnt out and needs MCB and copper wire replacement.",
                    now_str, dept_id, staff1_id,
                ),
            )
            comp1_id = cur.lastrowid
            created_complaint_ids.append(comp1_id)

            cur = conn.execute(
                """
                INSERT INTO complaints (
                    tracking_id, student_id, student_name, student_email, issue_title,
                    issue_category, campus_location, issue_description, status, submitted_at,
                    priority, assigned_department_id, assigned_staff_id
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'In Progress', ?, 'Medium', ?, ?)
                """,
                (
                    "AITM-P3T002", stu_id, "Phase3 Student", "p3student@test.local",
                    "Phase 3 Pipe Valve Replacement", "Plumbing and Water",
                    "Block B Washroom", "Main valve leaking and needs replacement.",
                    now_str, dept_id, staff2_id,
                ),
            )
            comp2_id = cur.lastrowid
            created_complaint_ids.append(comp2_id)
            conn.commit()

            # Sign in as Staff 1
            login1 = self.client.post("/staff/login", data={"identifier": "p3staff1@test.local", "password": "TestPass@123"})
            self.assertIn(login1.status_code, (200, 302))

            # Staff 1 dashboard shows ONLY comp1 in expense selector, NOT comp2
            dash_html = self.client.get("/staff/dashboard").data.decode("utf-8")
            self.assertIn("AITM-P3T001", dash_html)
            self.assertNotIn("AITM-P3T002", dash_html)

            # 2 & 9 (Valid receipt): Staff 1 submits valid expense with receipt PNG
            valid_png = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01"
            res_sub1 = self.client.post(
                "/staff/expenses/submit",
                data={
                    "complaint_id": str(comp1_id),
                    "item_description": "Copper Wiring & 32A MCB",
                    "expense_category": "Materials",
                    "quantity": "3",
                    "unit_cost": "250.50",
                    "vendor_name": "Campus Electrical Depot",
                    "receipt": (io.BytesIO(valid_png), "bill_mcb.png"),
                },
                content_type="multipart/form-data",
                follow_redirects=True,
            )
            self.assertEqual(res_sub1.status_code, 200)
            exp1 = conn.execute(
                "SELECT * FROM repair_expenses WHERE complaint_id = ? ORDER BY id DESC LIMIT 1",
                (comp1_id,),
            ).fetchone()
            self.assertIsNotNone(exp1)
            created_expense_ids.append(exp1["id"])
            self.assertAlmostEqual(exp1["total_amount"], 751.50, places=2)
            self.assertEqual(exp1["approval_status"], "Pending")
            self.assertEqual(exp1["payment_status"], "Unpaid")
            self.assertIsNotNone(exp1["receipt_filename"])
            receipt_path1 = os.path.join(RECEIPT_FOLDER, exp1["receipt_filename"])
            self.assertTrue(os.path.isfile(receipt_path1))
            created_receipt_paths.append(receipt_path1)
            # Ensure receipt is NOT stored in static/uploads
            self.assertFalse(os.path.exists(os.path.join(app.root_path, "static", "uploads", exp1["receipt_filename"])))
            print("[PASS] 2. Staff expense submission & server-side total calculation verified.")

            # Submit second expense (no receipt) for multi-claim per-complaint totals and rejection test
            res_sub2 = self.client.post(
                "/staff/expenses/submit",
                data={
                    "complaint_id": str(comp1_id),
                    "item_description": "Emergency Transport Van",
                    "expense_category": "Transport",
                    "quantity": "1",
                    "unit_cost": "180.00",
                    "vendor_name": "Local Carrier",
                },
                follow_redirects=True,
            )
            self.assertEqual(res_sub2.status_code, 200)
            exp2 = conn.execute(
                "SELECT * FROM repair_expenses WHERE complaint_id = ? AND id != ? ORDER BY id DESC LIMIT 1",
                (comp1_id, exp1["id"]),
            ).fetchone()
            self.assertIsNotNone(exp2)
            created_expense_ids.append(exp2["id"])

            # 3. Negative, zero, and non-numeric quantities/amounts must be rejected (400)
            for bad_qty, bad_cost in [("-2", "100"), ("0", "100"), ("2", "-50"), ("2", "0"), ("abc", "100")]:
                bad_res = self.client.post(
                    "/staff/expenses/submit",
                    data={
                        "complaint_id": str(comp1_id),
                        "item_description": "Invalid Cost Probe",
                        "expense_category": "Other",
                        "quantity": bad_qty,
                        "unit_cost": bad_cost,
                    },
                )
                self.assertEqual(bad_res.status_code, 400, f"Expected 400 for qty={bad_qty}, cost={bad_cost}")
            print("[PASS] 3. Negative, zero, and non-numeric expense quantities/costs rejected.")

            # 9 (Invalid receipt extension & >5 MB receipt rejection)
            bad_ext_res = self.client.post(
                "/staff/expenses/submit",
                data={
                    "complaint_id": str(comp1_id),
                    "item_description": "Executable Upload Attempt",
                    "expense_category": "Other",
                    "quantity": "1",
                    "unit_cost": "100",
                    "receipt": (io.BytesIO(b"MZ_fake_exe"), "virus.exe"),
                },
                content_type="multipart/form-data",
            )
            self.assertEqual(bad_ext_res.status_code, 400)

            oversize_bytes = b"0" * (5 * 1024 * 1024 + 256)
            oversize_res = self.client.post(
                "/staff/expenses/submit",
                data={
                    "complaint_id": str(comp1_id),
                    "item_description": "Oversized Receipt Attempt",
                    "expense_category": "Other",
                    "quantity": "1",
                    "unit_cost": "100",
                    "receipt": (io.BytesIO(oversize_bytes), "huge_scan.png"),
                },
                content_type="multipart/form-data",
            )
            self.assertEqual(oversize_res.status_code, 400)
            print("[PASS] 9. Invalid receipt extension and >5MB upload rejected; private storage verified.")

            # 4. Staff 1 cannot submit expense for comp2 (assigned to Staff 2) -> 403
            unassigned_res = self.client.post(
                "/staff/expenses/submit",
                data={
                    "complaint_id": str(comp2_id),
                    "item_description": "Cross-staff attempt",
                    "expense_category": "Materials",
                    "quantity": "1",
                    "unit_cost": "120",
                },
            )
            self.assertEqual(unassigned_res.status_code, 403)
            print("[PASS] 4. Staff blocked (403) from submitting expense on complaint not assigned to them.")

            # 8. Staff cannot tamper with approval_status / payment_status OR invoke Admin review endpoint (403)
            tamper_res = self.client.post(
                "/staff/expenses/submit",
                data={
                    "complaint_id": str(comp1_id),
                    "item_description": "Status Tamper Probe",
                    "expense_category": "Labour",
                    "quantity": "1",
                    "unit_cost": "500",
                    "approval_status": "Approved",
                    "payment_status": "Paid",
                },
            )
            self.assertEqual(tamper_res.status_code, 403)

            staff_approve_res = self.client.post(
                f"/admin/expenses/{exp1['id']}/review",
                data={"action": "approve"},
            )
            self.assertEqual(staff_approve_res.status_code, 403)
            staff_pay_res = self.client.post(
                f"/admin/expenses/{exp1['id']}/review",
                data={"action": "mark_paid"},
            )
            self.assertEqual(staff_pay_res.status_code, 403)
            print("[PASS] 8. Staff blocked (403) from tampering statuses, approving, or marking paid.")

            # 10 (Submitting Staff CAN view own receipt 200; other staff & student 403; anon 302)
            own_receipt_res = self.client.get(f"/expenses/receipt/{exp1['id']}")
            self.assertEqual(own_receipt_res.status_code, 200)
            self.assertEqual(own_receipt_res.data, valid_png)
            own_receipt_res.close()
            self.client.get("/staff/logout")

            # Anonymous visitor cannot download receipt
            anon_receipt_res = self.client.get(f"/expenses/receipt/{exp1['id']}")
            self.assertIn(anon_receipt_res.status_code, (302, 401, 403))

            # Staff 2 cannot view Staff 1's receipt
            self.client.post("/staff/login", data={"identifier": "p3staff2@test.local", "password": "TestPass@123"})
            other_staff_receipt = self.client.get(f"/expenses/receipt/{exp1['id']}")
            self.assertEqual(other_staff_receipt.status_code, 403)
            self.client.get("/staff/logout")

            # Student cannot view repair expense receipt
            self.client.post("/student/login", data={"identifier": "p3student@test.local", "password": "TestPass@123"})
            student_receipt = self.client.get(f"/expenses/receipt/{exp1['id']}")
            self.assertEqual(student_receipt.status_code, 403)
            self.client.get("/student/logout")

            # Log in as Admin
            self.client.post("/admin/login", data={"username": "admin", "password": "admin123"})

            # Admin CAN view receipt (200)
            admin_receipt = self.client.get(f"/expenses/receipt/{exp1['id']}")
            self.assertEqual(admin_receipt.status_code, 200)
            self.assertEqual(admin_receipt.data, valid_png)
            admin_receipt.close()
            print("[PASS] 10. Protected receipt access control enforced for Admin, owner Staff, other Staff, Student, and Anon.")

            # 7 (Negative check): Cannot mark Pending expense Paid -> 400
            pay_pending_res = self.client.post(
                f"/admin/expenses/{exp1['id']}/review",
                data={"action": "mark_paid"},
            )
            self.assertEqual(pay_pending_res.status_code, 400)
            still_pending = conn.execute("SELECT approval_status, payment_status FROM repair_expenses WHERE id = ?", (exp1["id"],)).fetchone()
            self.assertEqual(still_pending["approval_status"], "Pending")
            self.assertEqual(still_pending["payment_status"], "Unpaid")

            # 5. Admin approves exp1
            approve_res = self.client.post(
                f"/admin/expenses/{exp1['id']}/review",
                data={"action": "approve", "review_remarks": "Verified bill & rates"},
                follow_redirects=True,
            )
            self.assertEqual(approve_res.status_code, 200)
            exp1_after = conn.execute("SELECT * FROM repair_expenses WHERE id = ?", (exp1["id"],)).fetchone()
            self.assertEqual(exp1_after["approval_status"], "Approved")
            self.assertEqual(exp1_after["reviewed_by"], "admin")
            self.assertIsNotNone(exp1_after["reviewed_at"])
            print("[PASS] 5. Admin approval workflow verified.")

            # 6. Admin rejects exp2; blank reason rejected (400), non-blank succeeds
            rej_empty_res = self.client.post(
                f"/admin/expenses/{exp2['id']}/review",
                data={"action": "reject", "review_remarks": "   "},
            )
            self.assertEqual(rej_empty_res.status_code, 400)
            exp2_still = conn.execute("SELECT approval_status FROM repair_expenses WHERE id = ?", (exp2["id"],)).fetchone()
            self.assertEqual(exp2_still["approval_status"], "Pending")

            rej_ok_res = self.client.post(
                f"/admin/expenses/{exp2['id']}/review",
                data={"action": "reject", "review_remarks": "Campus maintenance van already available."},
                follow_redirects=True,
            )
            self.assertEqual(rej_ok_res.status_code, 200)
            exp2_after = conn.execute("SELECT * FROM repair_expenses WHERE id = ?", (exp2["id"],)).fetchone()
            self.assertEqual(exp2_after["approval_status"], "Rejected")
            self.assertEqual(exp2_after["review_remarks"], "Campus maintenance van already available.")

            # Rejected expense cannot be marked Paid -> 400
            pay_rejected_res = self.client.post(
                f"/admin/expenses/{exp2['id']}/review",
                data={"action": "mark_paid"},
            )
            self.assertEqual(pay_rejected_res.status_code, 400)
            print("[PASS] 6. Admin rejection reason enforcement and payout block on rejected expense verified.")

            # 7 (Positive check): Admin marks Approved expense (exp1) Paid
            pay_ok_res = self.client.post(
                f"/admin/expenses/{exp1['id']}/review",
                data={"action": "mark_paid"},
                follow_redirects=True,
            )
            self.assertEqual(pay_ok_res.status_code, 200)
            exp1_paid = conn.execute("SELECT * FROM repair_expenses WHERE id = ?", (exp1["id"],)).fetchone()
            self.assertEqual(exp1_paid["payment_status"], "Paid")
            self.assertIsNotNone(exp1_paid["paid_at"])
            print("[PASS] 7. Mark Paid requires Approved status and updates Paid state & timestamp.")

            # 11. Filters & per-complaint totals on /admin/expenses + Admin Dashboard analytics & modal data
            for filt in ["All", "Pending", "Approved", "Rejected", "Paid"]:
                f_html = self.client.get(f"/admin/expenses?status={filt}").data.decode("utf-8")
                self.assertIn("Repair Expenses", f_html)
                if filt in ("All", "Approved", "Paid"):
                    self.assertIn("Copper Wiring &amp; 32A MCB", f_html)
                if filt in ("All", "Rejected"):
                    self.assertIn("Emergency Transport Van", f_html)

            all_exp_html = self.client.get("/admin/expenses").data.decode("utf-8")
            self.assertIn("931.50", all_exp_html)  # total submitted for AITM-P3T001 (751.50 + 180.00)
            self.assertIn("751.50", all_exp_html)  # approved / paid total

            adm_dash_html = self.client.get("/admin/dashboard").data.decode("utf-8")
            self.assertIn("Total Approved Repair Expenses", adm_dash_html)
            self.assertIn("Expenses &amp; Payments", adm_dash_html)
            self.assertIn('data-expense-total="931.50"', adm_dash_html)
            self.assertIn('data-approved-expense="751.50"', adm_dash_html)
            self.client.get("/admin/logout")
            print("[PASS] 11. /admin/expenses filters, per-complaint totals, Admin Dashboard analytics & modal attributes verified.")
        finally:
            for p in created_receipt_paths:
                if os.path.isfile(p):
                    os.remove(p)
            for eid in created_expense_ids:
                conn.execute("DELETE FROM repair_expenses WHERE id = ?", (eid,))
            for cid in created_complaint_ids:
                conn.execute("DELETE FROM repair_expenses WHERE complaint_id = ?", (cid,))
                conn.execute("DELETE FROM priority_audit_logs WHERE complaint_id = ?", (cid,))
                conn.execute("DELETE FROM complaints WHERE id = ?", (cid,))
            for sid in created_staff_ids:
                conn.execute("DELETE FROM staff WHERE id = ?", (sid,))
            for stuid in created_student_ids:
                conn.execute("DELETE FROM students WHERE id = ?", (stuid,))
            conn.commit()

            after_complaints = conn.execute("SELECT COUNT(*) FROM complaints").fetchone()[0]
            after_students = conn.execute("SELECT COUNT(*) FROM students").fetchone()[0]
            after_staff = conn.execute("SELECT COUNT(*) FROM staff").fetchone()[0]
            conn.close()

            self.assertEqual(after_complaints, before_complaints)
            self.assertEqual(after_students, before_students)
            self.assertEqual(after_staff, before_staff)
            print("[PASS] 12. Existing complaints and user accounts remained completely untouched.")


if __name__ == "__main__":
    unittest.main()
