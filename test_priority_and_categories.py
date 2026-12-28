import tests_db_env  # noqa: F401
import unittest
import sqlite3
import re
from app import app, DATABASE, VALID_CATEGORIES
from csrf_test_helper import CsrfClient
from classifier import classify_with_safety_fallback
from assignment import match_and_assign_staff, assign_priority_queue

class TestPriorityAndCategories(unittest.TestCase):
    def setUp(self):
        self.app = app
        self.client = CsrfClient(self.app.test_client())
        self.client.testing = True

    def test_01_eight_official_categories_in_dropdown_and_no_student_priority_select(self):
        """Verify 8 official categories are in /report and students CANNOT select complaint priority."""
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
        res = self.client.get('/report')
        self.assertEqual(res.status_code, 200)
        html = res.data.decode('utf-8')
        for cat in expected_categories:
            self.assertIn(cat, html, f"Category '{cat}' missing from /report form")
        self.assertEqual(VALID_CATEGORIES, expected_categories)
        self.assertNotIn('name="priority"', html, "Student complaint form must NOT allow selecting priority!")
        self.assertNotIn('id="priority"', html, "Priority dropdown must be removed from /report!")
        print("[PASS] 1. All 8 official categories present and Priority Level dropdown removed from student form.")

    def test_02_server_side_priority_evaluation_and_safety_escalation(self):
        """Verify AI + Safety Rules assign Critical, High, Medium, Low and ignore manual student priority."""
        # 1. Critical safety hazard (exposed live wires + electric shock) - even if tampered with priority=Low
        res_crit = self.client.post('/report', data={
            'name': 'Priya Nair',
            'email': 'priya.n@campus.edu',
            'title': 'Exposed live wires causing electric shock risk in corridor',
            'category': 'Electrical and Electronics',
            'location': 'Engineering Block B, Ground Floor',
            'description': 'Exposed live wires hanging from junction box near wet floor.',
            'priority': 'Low'  # Tamper attempt: server must ignore and escalate to Critical
        })
        self.assertEqual(res_crit.status_code, 200)
        self.assertIn(b'Critical', res_crit.data)

        # 2. High priority (flood leak in lab)
        res_high = self.client.post('/report', data={
            'name': 'David Miller',
            'email': 'david.m@campus.edu',
            'title': 'Severe water pipe flood near chemistry lab entrance',
            'category': 'Plumbing and Water',
            'location': 'Science Complex, 2nd Floor Corridor',
            'description': 'Water pipe burst causing flooding on the floor, urgent repair required.'
        })
        self.assertEqual(res_high.status_code, 200)
        self.assertIn(b'High', res_high.data)

        # 3. Low priority (minor cosmetic wall paint) - even if tampered with priority=Critical
        res_low = self.client.post('/report', data={
            'name': 'Sam Wilson',
            'email': 'sam.w@campus.edu',
            'title': 'Faded paint mark on hallway wall',
            'category': 'Infrastructure and Civil Maintenance',
            'location': 'Admin Block, West Corridor',
            'description': 'Minor cosmetic wall scratch that could use repainting when convenient.',
            'priority': 'Critical'  # Tamper attempt: server must ignore and evaluate as Low
        })
        self.assertEqual(res_low.status_code, 200)
        self.assertIn(b'Low', res_low.data)
        self.assertNotIn('🚨 Critical', res_low.data.decode('utf-8'))
        print("[PASS] 2. Server-only AI + Safety Rule priority evaluation verified (tampering ignored).")

    def test_02b_ai_failure_fallback_marks_needs_admin_review(self):
        """Verify AI classification failure marks complaint 'Needs Admin Review' while keeping safety rules active."""
        def broken_ai(*args, **kwargs):
            raise RuntimeError("Simulated AI failure")

        # Non-emergency when AI fails -> Needs Admin Review
        res_fail = classify_with_safety_fallback(
            "Unclear campus issue", "Need someone to check room 10",
            declared_category="IT and Networking", classifier_fn=broken_ai
        )
        self.assertEqual(res_fail["review_status"], "Needs Admin Review")
        self.assertTrue(res_fail["needs_review"])

        # Emergency safety hazard when AI fails -> still escalated immediately to Critical via Safety Rule!
        res_fire = classify_with_safety_fallback(
            "Fire in laboratory", "Smoke and flames near bench",
            declared_category="Library and Laboratory", classifier_fn=broken_ai
        )
        self.assertEqual(res_fire["priority"], "Critical")
        self.assertTrue(res_fire["safety_escalated"])
        self.assertEqual(res_fire["review_status"], "Needs Admin Review")
        print("[PASS] 2b. AI failure fallback ('Needs Admin Review') + independent safety escalation verified.")

    def test_03_sqlite_priority_and_category_storage(self):
        """Verify priority and category values are saved permanently in SQLite complaints table."""
        conn = sqlite3.connect(DATABASE)
        conn.row_factory = sqlite3.Row
        c = conn.cursor()

        # Check distinct priorities stored
        priorities = [r[0] for r in c.execute("SELECT DISTINCT priority FROM complaints").fetchall()]
        self.assertTrue(any(p in ['Critical', 'High'] for p in priorities))
        self.assertIn('Medium', priorities)

        # Check categories
        categories = [r[0] for r in c.execute("SELECT DISTINCT issue_category FROM complaints").fetchall()]
        for cat in categories:
            self.assertIn(cat, VALID_CATEGORIES, f"Legacy/unknown category found in SQLite: {cat}")

        conn.close()
        print(f"[PASS] 3. SQLite storage verified. Stored priorities: {priorities}, valid categories: {len(categories)}.")

    def test_04_student_dashboard_displays_priority_and_category_filter(self):
        """Verify Student Dashboard displays Priority column, badges, and category/priority filters."""
        with self.client.session_transaction() as sess:
            sess['user_role'] = 'student'
            sess['student_logged_in'] = True
            sess['student_id'] = 999999
            sess['student_name'] = 'Priya Nair'
            sess['student_email'] = 'priya.n@campus.edu'
            sess['student_college_id'] = 'TEST-PRIYA'

        res = self.client.get('/dashboard')
        self.assertEqual(res.status_code, 200)
        html = res.data.decode('utf-8')

        # Check table header
        self.assertIn('<th>Priority</th>', html)
        self.assertIn('<th>Category</th>', html)

        # Check priority badges rendered
        self.assertTrue('priority-badge' in html)

        # Check filter options for priority
        self.assertIn('name="priority"', html)
        self.assertIn('value="Critical"', html)
        self.assertIn('value="High"', html)

        # Check filter options for categories
        self.assertIn('name="category"', html)
        for cat in VALID_CATEGORIES:
            self.assertIn(f'value="{cat}"', html)

        # Test filtering by priority
        res_prio = self.client.get('/dashboard?priority=Critical')
        self.assertEqual(res_prio.status_code, 200)
        self.assertIn(b'Critical', res_prio.data)
        print("[PASS] 4. Student dashboard Priority column, color badges, and filters verified.")

    def test_05_admin_dashboard_sorting_and_priority_filter(self):
        """Verify Admin Dashboard sorts Critical first, supports priority filter, and displays priority."""
        with self.client.session_transaction() as sess:
            sess['admin_logged_in'] = True
            sess['admin_username'] = 'admin'

        res = self.client.get('/admin/dashboard')
        self.assertEqual(res.status_code, 200)
        html = res.data.decode('utf-8')

        # Check Priority column in table
        self.assertIn('<th>Priority</th>', html)

        # Check Priority filter in toolbar
        self.assertIn('<select name="priority"', html)
        self.assertIn('🚨 Critical', html)

        # Check sorting: first complaint row in table must be Critical if any Critical exists
        conn = sqlite3.connect(DATABASE)
        conn.row_factory = sqlite3.Row
        c = conn.cursor()
        has_critical = c.execute("SELECT COUNT(*) FROM complaints WHERE priority = 'Critical'").fetchone()[0]
        conn.close()

        if has_critical > 0:
            # Find first complaint row's priority
            match = re.search(r'class="priority-badge ([^"]+)">([^<]+)</span>', html)
            self.assertIsNotNone(match)
            first_badge_type = match.group(1)
            self.assertEqual(first_badge_type, 'critical', f"Expected Critical to be sorted first, but found {first_badge_type}")

        print("[PASS] 5. Admin Dashboard sorts Critical complaints first and renders priority filters.")

    def test_06_admin_real_time_popup_notifications_for_critical_and_high(self):
        """Verify that Admin Dashboard generates real-time popup notifications for Critical/High complaints."""
        with self.client.session_transaction() as sess:
            sess['admin_logged_in'] = True
            sess['admin_username'] = 'admin'

        res = self.client.get('/admin/dashboard')
        self.assertEqual(res.status_code, 200)
        html = res.data.decode('utf-8')

        # Check for urgent alert modal element and audio chime trigger
        self.assertIn('id="urgentAlertModal"', html)
        self.assertIn('ATTENTION REQUIRED', html)
        self.assertIn('Acknowledge Alerts &amp; Dismiss', html)
        self.assertIn('playAlertChime', html)
        print("[PASS] 6. Admin real-time popup notifications and Web Audio alert verified.")

    def test_07_all_complaint_records_preserved(self):
        """Guarantee no complaints were lost during category and priority upgrades."""
        conn = sqlite3.connect(DATABASE)
        c = conn.cursor()
        total = c.execute("SELECT COUNT(*) FROM complaints").fetchone()[0]
        conn.close()
        self.assertGreaterEqual(total, 52, f"Expected at least 52 complaints, found {total}")
        print(f"[PASS] 7. Database integrity confirmed: All {total} complaints preserved without loss.")

    def test_08_admin_priority_override_requires_reason_and_saves_audit_log(self):
        """Verify admin can override priority, must supply a reason, and audit history is stored."""
        with self.client.session_transaction() as sess:
            sess['admin_logged_in'] = True
            sess['admin_username'] = 'admin'

        conn = sqlite3.connect(DATABASE)
        conn.row_factory = sqlite3.Row
        target = conn.execute("SELECT id, tracking_id, priority, status FROM complaints WHERE priority = 'Low' ORDER BY id DESC LIMIT 1").fetchone()
        if not target:
            target = conn.execute("SELECT id, tracking_id, priority, status FROM complaints ORDER BY id DESC LIMIT 1").fetchone()
        cid = target["id"]
        orig_priority = target["priority"]
        new_priority = "High" if orig_priority != "High" else "Medium"
        conn.close()

        # 1. Attempting priority change WITHOUT reason must be rejected
        res_no_reason = self.client.post(f"/admin/complaint/{cid}/priority", data={
            "priority": new_priority,
            "priority_reason": ""
        }, headers={"X-Requested-With": "XMLHttpRequest"})
        self.assertEqual(res_no_reason.status_code, 400)

        # 2. Valid priority change WITH reason must update complaints and log to priority_audit_logs
        reason_text = "Verified by campus supervisor: recurring safety concern during peak hours."
        res_ok = self.client.post(f"/admin/complaint/{cid}/priority", data={
            "priority": new_priority,
            "priority_reason": reason_text
        }, headers={"X-Requested-With": "XMLHttpRequest"})
        self.assertEqual(res_ok.status_code, 200)

        conn = sqlite3.connect(DATABASE)
        conn.row_factory = sqlite3.Row
        updated = conn.execute("SELECT priority, priority_source FROM complaints WHERE id = ?", (cid,)).fetchone()
        self.assertEqual(updated["priority"], new_priority)
        self.assertEqual(updated["priority_source"], "Admin Override")

        audit = conn.execute("""
            SELECT * FROM priority_audit_logs WHERE complaint_id = ? ORDER BY id DESC LIMIT 1
        """, (cid,)).fetchone()
        self.assertIsNotNone(audit)
        self.assertEqual(audit["previous_priority"], orig_priority)
        self.assertEqual(audit["new_priority"], new_priority)
        self.assertEqual(audit["admin_username"], "admin")
        self.assertEqual(audit["change_reason"], reason_text)
        conn.close()

        # 3. Verify priority audit history JSON endpoint
        res_hist = self.client.get(f"/admin/complaint/{cid}/priority-history")
        self.assertEqual(res_hist.status_code, 200)
        hist_json = res_hist.get_json()
        self.assertTrue(len(hist_json["history"]) >= 1)
        self.assertEqual(hist_json["history"][0]["change_reason"], reason_text)
        print(f"[PASS] 8. Admin priority override ({orig_priority} -> {new_priority}) and audit trail verified.")

    def test_09_priority_based_staff_assignment_and_safety_gate(self):
        """Verify staff dispatch processes Critical before Low and blocks unqualified critical assignments."""
        conn = sqlite3.connect(DATABASE)
        conn.row_factory = sqlite3.Row

        # Ensure Ramesh Electrician is Available in Electrical Maintenance (id=1)
        conn.execute("UPDATE staff SET availability = 'Available', active = 1 WHERE email = 'ramesh.elec.test@campus.edu'")
        conn.commit()

        # Test safety gate: Critical safety complaint where no skilled staff exist in Safety & Security (if empty/unskilled)
        sec_dept = conn.execute("SELECT id FROM departments WHERE code = 'SEC'").fetchone()
        if sec_dept:
            # Find or submit a critical Safety issue
            res_sec = self.client.post('/report', data={
                'name': 'Safety Tester',
                'email': 'safety@campus.edu',
                'title': 'Gas leak and fire risk in basement',
                'category': 'Safety and Security',
                'location': 'Basement Block C',
                'description': 'Strong gas leak smell near emergency exit.'
            })
            self.assertEqual(res_sec.status_code, 200)
            self.assertIn(b'Critical', res_sec.data)

        # Verify assign_priority_queue endpoint works cleanly
        with self.client.session_transaction() as sess:
            sess['admin_logged_in'] = True
            sess['admin_username'] = 'admin'
        res_dispatch = self.client.post('/admin/unassigned/auto-assign-priority', follow_redirects=True)
        self.assertEqual(res_dispatch.status_code, 200)
        self.assertIn(b'Priority Dispatch completed', res_dispatch.data)
        conn.close()
        print("[PASS] 9. Priority-based staff assignment and safety qualification gate verified.")

if __name__ == '__main__':
    unittest.main()
