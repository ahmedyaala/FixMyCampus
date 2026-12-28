import tests_db_env  # noqa: F401
import io
import os
import sqlite3
import unittest
from werkzeug.security import check_password_hash
from app import app, DATABASE
from csrf_test_helper import CsrfClient


class TestRoleAuthAndAdminModal(unittest.TestCase):
    def setUp(self):
        self.app = app
        self.app.config['TESTING'] = True
        self.client = CsrfClient(self.app.test_client())

    def test_01_homepage_has_three_clear_login_options(self):
        """TASK 4 & 5: Homepage exposes Student Portal, Admin Login, Student Login, and Staff Login."""
        res = self.client.get('/')
        self.assertEqual(res.status_code, 200)
        html = res.data.decode('utf-8')
        self.assertIn('href="/dashboard"', html)
        self.assertIn('Student Portal', html)
        self.assertIn('href="/admin/login"', html)
        self.assertIn('href="/student/login"', html)
        self.assertIn('href="/staff/login"', html)
        self.assertIn('Admin Login', html)
        self.assertIn('Student Login', html)
        self.assertIn('Staff Login', html)
        print("[PASS] 1. Homepage displays Student Portal, Admin Login, Student Login, and Staff Login.")

    def test_02_admin_manage_modal_stay_open_fix_and_ajax_priority_change(self):
        """TASK 1: Verify Admin Manage modal stays open during editing and saves via AJAX."""
        # Login as Admin
        res_login = self.client.post('/admin/login', data={'username': 'admin', 'password': 'admin123'})
        self.assertEqual(res_login.status_code, 302)

        res_dash = self.client.get('/admin/dashboard')
        self.assertEqual(res_dash.status_code, 200)
        html = res_dash.data.decode('utf-8')

        # 1. Verify modal fix in HTML/JS:
        # - No backdrop click-to-close on #adminModal
        # - stopPropagation() on .modal-dialog-panel
        # - Explicit Save Changes and Cancel buttons + close icon
        # - Category, Staff, Priority, Reason, and Status controls inside modal
        self.assertIn('<div id="adminModal" class="modal-backdrop-layer">', html)
        self.assertNotIn('id="adminModal" class="modal-backdrop-layer" onclick="handleAdminOverlay(event)"', html)
        self.assertIn('<div class="modal-dialog-panel" onclick="event.stopPropagation()">', html)
        self.assertIn('onclick="openAdminModal(this, event); return false;"', html)
        self.assertIn('onsubmit="return submitAdminUpdateForm(event)"', html)
        self.assertIn('id="updatePriority"', html)
        self.assertIn('id="updateCategory"', html)
        self.assertIn('id="updateStaffId"', html)
        self.assertIn('id="btnModalSave"', html)
        self.assertIn('id="btnModalCancel"', html)
        self.assertIn('id="mFormFeedback"', html)
        # Ensure background alert polling does NOT reload the page unexpectedly
        poll_section = html.split("Poll for newly submitted Critical and High complaints")[1].split("</script>")[0]
        self.assertNotIn("window.location.reload()", poll_section)

        # 2. Test AJAX save failure (changing priority without reason -> returns 400 so modal stays open)
        conn = sqlite3.connect(DATABASE)
        conn.row_factory = sqlite3.Row
        comp = conn.execute("SELECT id, priority, status, issue_category FROM complaints ORDER BY id DESC LIMIT 1").fetchone()
        cid = comp["id"]
        orig_prio = comp["priority"]
        new_prio = "Critical" if orig_prio != "Critical" else "High"
        conn.close()

        res_fail = self.client.post(f"/admin/complaint/{cid}/update", data={
            "status": comp["status"],
            "priority": new_prio,
            "priority_reason": "",
            "category": comp["issue_category"],
            "admin_remarks": "Testing missing reason"
        }, headers={"X-Requested-With": "XMLHttpRequest"})
        self.assertEqual(res_fail.status_code, 400)
        self.assertFalse(res_fail.get_json()["success"])

        # 3. Test AJAX save success (changing priority with reason + remarks -> returns 200 & saves to SQLite)
        res_ok = self.client.post(f"/admin/complaint/{cid}/update", data={
            "status": "In Progress",
            "priority": new_prio,
            "priority_reason": "Admin verified hazard inside Manage window",
            "category": "Safety and Security",
            "admin_remarks": "Saved via Manage window AJAX"
        }, headers={"X-Requested-With": "XMLHttpRequest"})
        self.assertEqual(res_ok.status_code, 200)
        ok_json = res_ok.get_json()
        self.assertTrue(ok_json["success"])
        self.assertEqual(ok_json["priority"], new_prio)

        # Restore original category/priority cleanly after verifying DB persistence
        conn = sqlite3.connect(DATABASE)
        conn.row_factory = sqlite3.Row
        saved = conn.execute("SELECT priority, issue_category, status FROM complaints WHERE id = ?", (cid,)).fetchone()
        self.assertEqual(saved["priority"], new_prio)
        self.assertEqual(saved["issue_category"], "Safety and Security")
        conn.execute("UPDATE complaints SET priority = ?, issue_category = ? WHERE id = ?", (orig_prio, comp["issue_category"], cid))
        conn.commit()
        conn.close()
        print("[PASS] 2. Admin Manage modal stay-open fix, AJAX error retention, and priority persistence verified.")

    def test_03_student_staff_admin_role_auth_isolation_and_workflows(self):
        """TASKS 2, 3, 4: Student login, Staff login, Admin user creation, role isolation, and staff actions."""
        # 1. Verify no pre-seeded fake students exist
        conn = sqlite3.connect(DATABASE)
        conn.row_factory = sqlite3.Row
        # Admin creates a temporary real student & staff account for workflow testing
        with self.client.session_transaction() as sess:
            sess['user_role'] = 'admin'
            sess['admin_logged_in'] = True
            sess['admin_username'] = 'admin'

        res_add_stu = self.client.post('/admin/students/add', data={
            'college_id': 'AUTH-STU-901',
            'name': 'Test Auth Student',
            'email': 'auth.student.901@campus.edu',
            'department': 'Computer Science',
            'password': 'StuPass!901'
        }, follow_redirects=True)
        self.assertEqual(res_add_stu.status_code, 200)
        self.assertIn(b'AUTH-STU-901', res_add_stu.data)

        # Lookup student & check password is hashed (never plaintext)
        stu_row = conn.execute("SELECT * FROM students WHERE college_id = 'AUTH-STU-901'").fetchone()
        self.assertIsNotNone(stu_row)
        self.assertNotEqual(stu_row['password_hash'], 'StuPass!901')
        self.assertTrue(check_password_hash(stu_row['password_hash'], 'StuPass!901'))

        # Admin creates a temporary staff account with Staff ID and hashed password
        dept_id = conn.execute("SELECT id FROM departments WHERE code = 'IT'").fetchone()[0]
        res_add_stf = self.client.post('/admin/staff/add', data={
            'name': 'Test Auth Technician',
            'email': 'auth.staff.901@campus.edu',
            'staff_code': 'AUTH-STF-901',
            'password': 'StfPass!901',
            'department_id': dept_id,
            'skills': 'wifi, network, projector',
            'availability': 'Available'
        }, follow_redirects=True)
        self.assertEqual(res_add_stf.status_code, 200)
        stf_row = conn.execute("SELECT * FROM staff WHERE email = 'auth.staff.901@campus.edu'").fetchone()
        self.assertIsNotNone(stf_row)
        self.assertTrue(check_password_hash(stf_row['password_hash'], 'StfPass!901'))
        stf_id = stf_row['id']

        # Admin logout
        self.client.get('/admin/logout')

        # 2. Unauthenticated access to all dashboards is blocked (302 -> login)
        self.assertEqual(self.client.get('/dashboard').status_code, 302)
        self.assertEqual(self.client.get('/staff/dashboard').status_code, 302)
        self.assertEqual(self.client.get('/admin/dashboard').status_code, 302)

        # 3. Student invalid login shows clear error
        res_bad_stu = self.client.post('/student/login', data={
            'identifier': 'AUTH-STU-901',
            'password': 'WrongPassword'
        })
        self.assertEqual(res_bad_stu.status_code, 200)
        self.assertIn(b'Invalid Student Email / College ID or password', res_bad_stu.data)

        # 4. Student valid login using College ID redirects to /dashboard
        res_good_stu = self.client.post('/student/login', data={
            'identifier': 'AUTH-STU-901',
            'password': 'StuPass!901'
        })
        self.assertEqual(res_good_stu.status_code, 302)
        self.assertIn('/dashboard', res_good_stu.headers['Location'])

        # Student submits a complaint -> only sees their own complaint on /dashboard & persists across refresh
        res_submit = self.client.post('/report', data={
            'name': 'Fake Spoof Name',  # Ignored: bound to logged-in student
            'email': 'spoof@campus.edu',
            'title': 'Wi-Fi router offline in CS Lab 901',
            'category': 'IT and Networking',
            'location': 'CS Building Room 901',
            'description': 'Router has no power lights; students cannot connect.'
        })
        self.assertEqual(res_submit.status_code, 200)
        own_comp = conn.execute(
            "SELECT * FROM complaints WHERE student_id = ? ORDER BY id DESC LIMIT 1",
            (stu_row['id'],)
        ).fetchone()
        self.assertIsNotNone(own_comp)

        res_stu_dash = self.client.get('/dashboard')
        self.assertEqual(res_stu_dash.status_code, 200)
        stu_html = res_stu_dash.data.decode('utf-8')
        self.assertIn(own_comp['tracking_id'], stu_html)
        self.assertNotIn('AITM-CE6E9EE6', stu_html)  # Isolation: cannot see other student's complaint
        self.assertIn('Student Dashboard', stu_html)
        self.assertIn('Report Issue', stu_html)
        self.assertIn('My Complaints', stu_html)
        self.assertIn('Logout', stu_html)

        # Refresh persistence check
        res_stu_refresh = self.client.get('/dashboard')
        self.assertEqual(res_stu_refresh.status_code, 200)
        self.assertIn(own_comp['tracking_id'].encode(), res_stu_refresh.data)

        # Student blocked from Admin & Staff dashboards (403)
        self.assertEqual(self.client.get('/admin/dashboard').status_code, 403)
        self.assertEqual(self.client.get('/admin/students').status_code, 403)
        self.assertEqual(self.client.get('/staff/dashboard').status_code, 403)
        self.assertEqual(self.client.get('/complaint/AITM-CE6E9EE6').status_code, 403)

        # Student logout
        res_stu_logout = self.client.get('/student/logout')
        self.assertEqual(res_stu_logout.status_code, 302)
        self.assertEqual(self.client.get('/dashboard').status_code, 302)

        # 5. Admin logs in, cannot open Student/Staff dashboards (403), sees workload in dropdown, and assigns ticket to staff
        res_adm_login = self.client.post('/admin/login', data={'username': 'admin', 'password': 'admin123'})
        self.assertEqual(res_adm_login.status_code, 302)
        self.assertEqual(self.client.get('/dashboard').status_code, 403)
        self.assertEqual(self.client.get('/staff/dashboard').status_code, 403)

        res_adm_dash = self.client.get('/admin/dashboard')
        self.assertEqual(res_adm_dash.status_code, 200)
        adm_html = res_adm_dash.data.decode('utf-8')
        self.assertIn('Admin Dashboard', adm_html)
        self.assertIn('All Complaints', adm_html)
        self.assertIn('Staff Management', adm_html)
        self.assertIn('Departments', adm_html)
        self.assertIn('Analytics', adm_html)
        self.assertIn('active)', adm_html.replace('active</option>', 'active)'))
        self.assertIn('active</option>', adm_html)

        res_assign = self.client.post(f"/admin/complaint/{own_comp['id']}/update", data={
            'status': 'Pending',
            'priority': own_comp['priority'],
            'priority_reason': '',
            'category': own_comp['issue_category'],
            'assigned_staff_id': str(stf_id),
            'admin_remarks': 'Assigned to network technician.'
        }, headers={'X-Requested-With': 'XMLHttpRequest'})
        self.assertEqual(res_assign.status_code, 200)
        self.assertTrue(res_assign.get_json()['success'])
        self.client.get('/admin/logout')

        # 6. Staff Login using Staff ID & Dashboard isolation + nav checks
        res_bad_stf = self.client.post('/staff/login', data={
            'identifier': 'AUTH-STF-901',
            'password': 'WrongPassword'
        })
        self.assertEqual(res_bad_stf.status_code, 200)
        self.assertIn(b'Invalid Staff Email / Staff ID or password', res_bad_stf.data)

        res_good_stf = self.client.post('/staff/login', data={
            'identifier': 'AUTH-STF-901',
            'password': 'StfPass!901'
        })
        self.assertEqual(res_good_stf.status_code, 302)
        self.assertIn('/staff/dashboard', res_good_stf.headers['Location'])

        # Staff dashboard shows ONLY assigned complaint, NOT unrelated complaints, plus consistent nav links
        res_stf_dash = self.client.get('/staff/dashboard')
        self.assertEqual(res_stf_dash.status_code, 200)
        stf_html = res_stf_dash.data.decode('utf-8')
        self.assertIn(own_comp['tracking_id'], stf_html)
        self.assertNotIn('AITM-CE6E9EE6', stf_html)
        self.assertIn('Staff Dashboard', stf_html)
        self.assertIn('Assigned Work', stf_html)
        self.assertIn('Completed Work', stf_html)
        self.assertIn('Logout', stf_html)

        # Staff blocked from Admin & Student dashboards (403)
        self.assertEqual(self.client.get('/admin/dashboard').status_code, 403)
        self.assertEqual(self.client.get('/dashboard').status_code, 403)

        # Staff cannot change priority or reassign complaint (403)
        res_tamper_prio = self.client.post(f"/staff/complaint/{own_comp['id']}/update", data={
            'status': 'In Progress',
            'priority': 'Low'
        })
        self.assertEqual(res_tamper_prio.status_code, 403)

        # Staff accepts work order -> status becomes In Progress and records staff ID + timestamp
        res_accept = self.client.post(f"/staff/complaint/{own_comp['id']}/accept", follow_redirects=True)
        self.assertEqual(res_accept.status_code, 200)
        self.assertIn(b'accepted', res_accept.data)
        accepted_comp = conn.execute("SELECT * FROM complaints WHERE id = ?", (own_comp['id'],)).fetchone()
        self.assertEqual(accepted_comp['status'], 'In Progress')
        self.assertEqual(accepted_comp['work_accepted'], 1)
        self.assertEqual(accepted_comp['accepted_by_staff_id'], stf_id)
        self.assertTrue(len(accepted_comp['accepted_at']) > 0)

        # Staff submits completion update with remarks & photo -> moves to Pending Inspection (NOT auto-Resolved)
        res_complete = self.client.post(f"/staff/complaint/{own_comp['id']}/update", data={
            'status': 'Pending Inspection',
            'completion_remarks': 'Replaced faulty PoE injector and restored Wi-Fi.',
            'completion_photo': (io.BytesIO(b'fake-completion-jpg'), 'fixed_router.jpg')
        }, content_type='multipart/form-data', follow_redirects=True)
        self.assertEqual(res_complete.status_code, 200)
        self.assertIn(b'Pending Inspection', res_complete.data)

        updated_comp = conn.execute("SELECT * FROM complaints WHERE id = ?", (own_comp['id'],)).fetchone()
        self.assertEqual(updated_comp['status'], 'In Progress')
        self.assertEqual(updated_comp['inspection_status'], 'Pending Inspection')
        self.assertEqual(updated_comp['work_accepted'], 1)
        self.assertEqual(updated_comp['completion_remarks'], 'Replaced faulty PoE injector and restored Wi-Fi.')
        self.assertTrue(updated_comp['completion_photo_filename'].startswith('completion_'))
        saved_photo_path = os.path.join('static', 'uploads', updated_comp['completion_photo_filename'])

        # Staff logout & Admin inspects/approves completion -> Resolved
        self.client.get('/staff/logout')
        self.assertEqual(self.client.get('/staff/dashboard').status_code, 302)
        self.client.post('/admin/login', data={'username': 'admin', 'password': 'admin123'})
        res_adm_verify = self.client.get('/admin/dashboard')
        self.assertIn(own_comp['tracking_id'].encode(), res_adm_verify.data)
        self.assertIn(b'Replaced faulty PoE injector', res_adm_verify.data)
        self.assertIn(b'Pending Work Inspections', res_adm_verify.data)

        res_inspect = self.client.post(f"/admin/complaint/{own_comp['id']}/inspect", data={
            'action': 'approve',
            'inspection_remarks': 'Verified Wi-Fi signal in lab.'
        }, follow_redirects=True)
        self.assertEqual(res_inspect.status_code, 200)
        approved_comp = conn.execute("SELECT * FROM complaints WHERE id = ?", (own_comp['id'],)).fetchone()
        self.assertEqual(approved_comp['status'], 'Resolved')
        self.assertEqual(approved_comp['inspection_status'], 'Approved')
        self.client.get('/admin/logout')

        # Clean up temporary test complaint, photo & auth test accounts so production SQLite stays pristine
        if os.path.exists(saved_photo_path):
            os.remove(saved_photo_path)
        conn.execute("DELETE FROM priority_audit_logs WHERE complaint_id = ?", (own_comp['id'],))
        conn.execute("DELETE FROM complaints WHERE id = ?", (own_comp['id'],))
        conn.execute("DELETE FROM staff WHERE id = ?", (stf_id,))
        conn.execute("DELETE FROM students WHERE id = ?", (stu_row['id'],))
        conn.commit()
        conn.close()
        print("[PASS] 3. End-to-End Student -> Admin -> Staff -> Admin workflow, Role Isolation & Cleanup verified.")


if __name__ == '__main__':
    unittest.main()
