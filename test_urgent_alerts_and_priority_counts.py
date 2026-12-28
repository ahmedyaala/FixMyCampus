import tests_db_env  # noqa: F401
import sqlite3
import unittest
import re
from app import app, DATABASE
from csrf_test_helper import CsrfClient


class TestUrgentAlertsAndPriorityCounts(unittest.TestCase):
    def setUp(self):
        app.config["TESTING"] = True
        self.client = CsrfClient(app.test_client())
        res = self.client.post("/admin/login", data={"username": "admin", "password": "admin123"})
        self.assertEqual(res.status_code, 302)

    def _insert_temp_complaint(self, conn, tracking_id, priority, status="Pending", title="Urgent Test Issue"):
        cur = conn.cursor()
        cur.execute("""
            INSERT INTO complaints (
                tracking_id, student_name, student_email, issue_title, issue_category,
                campus_location, issue_description, status, submitted_at, priority,
                priority_source, priority_reason, work_progress
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            tracking_id,
            "Alert Test Student",
            "alert.tester@campus.edu",
            title,
            "Safety and Security" if priority == "Critical" else "Plumbing and Water",
            "Engineering Block Test Wing",
            "Automated test complaint for urgent alert and priority count verification.",
            status,
            "November 29, 2026 at 03:30 AM",
            priority,
            "Safety Rule" if priority == "Critical" else "Priority Classifier",
            f"Test {priority} reason for {tracking_id}",
            20 if status == "Pending" else (60 if status == "In Progress" else 100),
        ))
        cid = cur.lastrowid
        if priority in ("Critical", "High"):
            cur.execute("""
                INSERT INTO notifications (
                    recipient_role, recipient_id, title, message, notification_type,
                    related_type, related_id, is_read, created_at
                ) VALUES ('admin', NULL, ?, ?, 'urgent', 'complaint', ?, 0, '2026-11-29 03:30:00')
            """, (
                f"{priority} Priority Complaint Alert",
                f"{tracking_id}: {title} requires immediate attention.",
                cid,
            ))
        conn.commit()
        return cid

    def test_status_transitions_update_counts_and_clear_resolved_urgent_alerts(self):
        conn = sqlite3.connect(DATABASE)
        conn.row_factory = sqlite3.Row
        created_ids = []
        try:
            # Capture baseline SQLite counts before adding temporary records
            base_total = conn.execute("SELECT COUNT(*) FROM complaints").fetchone()[0]
            base_pending = conn.execute("SELECT COUNT(*) FROM complaints WHERE status = 'Pending'").fetchone()[0]
            base_in_prog = conn.execute("SELECT COUNT(*) FROM complaints WHERE status = 'In Progress'").fetchone()[0]
            base_resolved = conn.execute("SELECT COUNT(*) FROM complaints WHERE status = 'Resolved'").fetchone()[0]
            base_crit = conn.execute("SELECT COUNT(*) FROM complaints WHERE priority = 'Critical' AND status != 'Resolved'").fetchone()[0]
            base_high = conn.execute("SELECT COUNT(*) FROM complaints WHERE priority = 'High' AND status != 'Resolved'").fetchone()[0]

            crit1_tid = "AITM-TEST-CRIT-9001"
            crit2_tid = "AITM-TEST-CRIT-9002"
            high1_tid = "AITM-TEST-HIGH-9003"

            crit1_id = self._insert_temp_complaint(conn, crit1_tid, "Critical", "Pending", "Exposed live wire hazard")
            crit2_id = self._insert_temp_complaint(conn, crit2_tid, "Critical", "Pending", "Blocked fire exit alarm")
            high1_id = self._insert_temp_complaint(conn, high1_tid, "High", "Pending", "Major ceiling water leak")
            created_ids.extend([crit1_id, crit2_id, high1_id])

            # 1. Verify initial /admin/api/urgent-alerts and dashboard counters
            api_init = self.client.get("/admin/api/urgent-alerts").get_json()
            init_tids = [a["tracking_id"] for a in api_init["alerts"]]
            self.assertIn(crit1_tid, init_tids)
            self.assertIn(crit2_tid, init_tids)
            self.assertIn(high1_tid, init_tids)
            self.assertEqual(api_init["critical_count"], base_crit + 2)
            self.assertEqual(api_init["high_count"], base_high + 1)

            dash_html = self.client.get("/admin/dashboard").data.decode("utf-8")
            self.assertIn(f'id="prioCriticalCount" style="color:var(--danger);">{base_crit + 2}<', dash_html)
            self.assertIn(f'id="prioHighCount" style="color:#c2410c;">{base_high + 1}<', dash_html)
            self.assertIn("applyAdminLiveState", dash_html)
            self.assertIn("submitInlineStatusSelect", dash_html)
            # Confirm AJAX modal update no longer forces full-page reload and inline form serializes FormData before disabling select
            submit_fn = dash_html.split("function submitAdminUpdateForm")[1].split("function escapeDupHtml")[0]
            self.assertNotIn("window.location.href = window.location.pathname", submit_fn)
            inline_fn = dash_html.split("window.submitInlineStatusForm = function")[1].split("var urgentModal = document.getElementById")[0]
            self.assertLess(
                inline_fn.index("new FormData(formEl)"),
                inline_fn.index("selectEl.disabled = true"),
                "FormData must be built before disabling selectEl so status is submitted!",
            )

            # 2. Critical -> Resolved (crit1): clears crit1 alert & unread urgent notif, decreases Critical count, preserves crit2
            res_crit_resolved = self.client.post(
                f"/admin/complaint/{crit1_id}/update",
                data={"status": "Resolved", "admin_remarks": "Power isolated and cable insulated."},
                headers={"X-Requested-With": "XMLHttpRequest"},
            )
            self.assertEqual(res_crit_resolved.status_code, 200)
            payload1 = res_crit_resolved.get_json()
            self.assertTrue(payload1["success"])
            self.assertEqual(payload1["stats"]["total"], base_total + 3)
            self.assertEqual(payload1["stats"]["pending"], base_pending + 2)
            self.assertEqual(payload1["stats"]["resolved"], base_resolved + 1)
            self.assertEqual(payload1["stats"]["critical"], base_crit + 1)
            self.assertEqual(payload1["stats"]["high"], base_high + 1)

            crit_alert_tids_1 = [a["tracking_id"] for a in payload1["critical_alerts"]]
            self.assertNotIn(crit1_tid, crit_alert_tids_1)
            self.assertIn(crit2_tid, crit_alert_tids_1)

            # Verify SQLite state directly
            db_crit1 = conn.execute("SELECT status, work_progress FROM complaints WHERE id = ?", (crit1_id,)).fetchone()
            self.assertEqual(db_crit1["status"], "Resolved")
            self.assertEqual(db_crit1["work_progress"], 100)
            unread_crit1 = conn.execute(
                "SELECT COUNT(*) FROM notifications WHERE related_type = 'complaint' AND related_id = ? AND notification_type = 'urgent' AND is_read = 0",
                (crit1_id,),
            ).fetchone()[0]
            self.assertEqual(unread_crit1, 0)

            # Verify /admin/api/urgent-alerts & /admin/dashboard modal omit crit1 while preserving crit2
            api_after_1 = self.client.get("/admin/api/urgent-alerts").get_json()
            tids_after_1 = [a["tracking_id"] for a in api_after_1["alerts"]]
            self.assertNotIn(crit1_tid, tids_after_1)
            self.assertIn(crit2_tid, tids_after_1)
            self.assertEqual(api_after_1["critical_count"], base_crit + 1)

            dash_after_1 = self.client.get("/admin/dashboard").data.decode("utf-8")
            modal_block_1 = dash_after_1.split('id="urgentAlertModal"')[1].split('class="urgent-modal-footer"')[0]
            self.assertNotIn(crit1_tid, modal_block_1)
            self.assertIn(crit2_tid, modal_block_1)
            self.assertIn(f'id="prioCriticalCount" style="color:var(--danger);">{base_crit + 1}<', dash_after_1)

            # 3. Critical -> In Progress (crit2): Pending -> In Progress, remains active Critical & stays in urgent alerts
            res_crit_prog = self.client.post(
                f"/admin/complaint/{crit2_id}/update",
                data={"status": "In Progress", "admin_remarks": "Safety crew inspecting blocked exit."},
                headers={"X-Requested-With": "XMLHttpRequest"},
            )
            self.assertEqual(res_crit_prog.status_code, 200)
            payload2 = res_crit_prog.get_json()
            self.assertEqual(payload2["stats"]["in_progress"], base_in_prog + 1)
            self.assertEqual(payload2["stats"]["pending"], base_pending + 1)
            self.assertEqual(payload2["stats"]["critical"], base_crit + 1)
            self.assertIn(crit2_tid, [a["tracking_id"] for a in payload2["critical_alerts"]])
            db_crit2_prog = conn.execute("SELECT status, priority, work_progress FROM complaints WHERE id = ?", (crit2_id,)).fetchone()
            self.assertEqual(db_crit2_prog["status"], "In Progress")
            self.assertEqual(db_crit2_prog["priority"], "Critical")
            self.assertEqual(db_crit2_prog["work_progress"], 60)

            # 3b. Reopen Resolved complaint (crit1): Resolved -> In Progress preserves Critical priority and restores urgent alert
            res_reopen = self.client.post(
                f"/admin/complaint/{crit1_id}/update",
                data={"status": "In Progress", "admin_remarks": "Secondary inspection needed."},
                headers={"X-Requested-With": "XMLHttpRequest"},
            )
            self.assertEqual(res_reopen.status_code, 200)
            payload_reopen = res_reopen.get_json()
            self.assertEqual(payload_reopen["stats"]["resolved"], base_resolved)
            self.assertEqual(payload_reopen["stats"]["in_progress"], base_in_prog + 2)
            self.assertEqual(payload_reopen["stats"]["critical"], base_crit + 2)
            self.assertIn(crit1_tid, [a["tracking_id"] for a in payload_reopen["critical_alerts"]])
            db_crit1_reopen = conn.execute("SELECT status, priority FROM complaints WHERE id = ?", (crit1_id,)).fetchone()
            self.assertEqual(db_crit1_reopen["status"], "In Progress")
            self.assertEqual(db_crit1_reopen["priority"], "Critical")

            # Resolve crit1 back via In Progress -> Resolved so Step 4 & 5 expectations continue cleanly
            res_crit1_re_resolved = self.client.post(
                f"/admin/complaint/{crit1_id}/update",
                data={"status": "Resolved", "admin_remarks": "Secondary inspection passed."},
                headers={"X-Requested-With": "XMLHttpRequest"},
            )
            self.assertEqual(res_crit1_re_resolved.status_code, 200)
            self.assertEqual(res_crit1_re_resolved.get_json()["stats"]["critical"], base_crit + 1)
            self.assertNotIn(crit1_tid, [a["tracking_id"] for a in res_crit1_re_resolved.get_json()["critical_alerts"]])

            # 4. Critical -> Pending via /admin/update-status (crit2)
            res_crit_pend = self.client.post(
                "/admin/update-status",
                data={"complaint_id": crit2_id, "status": "Pending", "admin_remarks": "Awaiting replacement alarm panel."},
                headers={"X-Requested-With": "XMLHttpRequest"},
            )
            self.assertEqual(res_crit_pend.status_code, 200)
            payload3 = res_crit_pend.get_json()
            self.assertEqual(payload3["stats"]["pending"], base_pending + 2)
            self.assertEqual(payload3["stats"]["in_progress"], base_in_prog)
            self.assertEqual(payload3["stats"]["critical"], base_crit + 1)
            self.assertIn(crit2_tid, [a["tracking_id"] for a in payload3["critical_alerts"]])

            # 5. High -> Resolved (high1): clears high1 alert & unread urgent notif, decreases High count
            res_high_resolved = self.client.post(
                f"/admin/complaint/{high1_id}/update",
                data={"status": "Resolved", "admin_remarks": "Pipe sealed and ceiling dried."},
                headers={"X-Requested-With": "XMLHttpRequest"},
            )
            self.assertEqual(res_high_resolved.status_code, 200)
            payload4 = res_high_resolved.get_json()
            self.assertEqual(payload4["stats"]["high"], base_high)
            self.assertEqual(payload4["stats"]["resolved"], base_resolved + 2)
            self.assertNotIn(high1_tid, [a["tracking_id"] for a in payload4["high_alerts"]])
            unread_high1 = conn.execute(
                "SELECT COUNT(*) FROM notifications WHERE related_type = 'complaint' AND related_id = ? AND notification_type = 'urgent' AND is_read = 0",
                (high1_id,),
            ).fetchone()[0]
            self.assertEqual(unread_high1, 0)

            print("[PASS] Critical/High status transitions, live KPI/priority counters, and urgent alert cleanup verified.")
        finally:
            for cid in created_ids:
                conn.execute("DELETE FROM activity_logs WHERE related_type = 'complaint' AND related_id = ?", (cid,))
                conn.execute("DELETE FROM notifications WHERE related_type = 'complaint' AND related_id = ?", (cid,))
                conn.execute("DELETE FROM priority_audit_logs WHERE complaint_id = ?", (cid,))
                conn.execute("DELETE FROM complaints WHERE id = ?", (cid,))
            conn.commit()
            conn.close()

    def test_more_than_8_critical_alerts_do_not_truncate_and_non_ajax_redirects(self):
        conn = sqlite3.connect(DATABASE)
        conn.row_factory = sqlite3.Row
        created_ids = []
        try:
            base_crit = conn.execute("SELECT COUNT(*) FROM complaints WHERE priority = 'Critical' AND status != 'Resolved'").fetchone()[0]
            temp_tids = []
            for idx in range(9):
                tid = f"AITM-TEST-BULK-{9100 + idx}"
                temp_tids.append(tid)
                created_ids.append(self._insert_temp_complaint(conn, tid, "Critical", "Pending", f"Bulk safety check #{idx}"))

            api_before = self.client.get("/admin/api/urgent-alerts").get_json()
            self.assertEqual(api_before["critical_count"], base_crit + 9)
            before_tids = {a["tracking_id"] for a in api_before["critical_alerts"]}
            for tid in temp_tids:
                self.assertIn(tid, before_tids)

            # Resolve the newest one via non-AJAX POST (browser fallback)
            newest_id = created_ids[-1]
            newest_tid = temp_tids[-1]
            res_post = self.client.post(
                f"/admin/complaint/{newest_id}/update",
                data={"status": "Resolved", "admin_remarks": "Cleared bulk safety issue."},
            )
            self.assertEqual(res_post.status_code, 302)
            self.assertIn("/admin/dashboard#complaintsTableSection", res_post.headers.get("Location", ""))

            api_after = self.client.get("/admin/api/urgent-alerts").get_json()
            self.assertEqual(api_after["critical_count"], base_crit + 8)
            after_tids = {a["tracking_id"] for a in api_after["critical_alerts"]}
            self.assertNotIn(newest_tid, after_tids)
            for tid in temp_tids[:-1]:
                self.assertIn(tid, after_tids)
            print("[PASS] >8 active Critical alerts do not shift/truncate and non-AJAX POST redirects cleanly.")
        finally:
            for cid in created_ids:
                conn.execute("DELETE FROM activity_logs WHERE related_type = 'complaint' AND related_id = ?", (cid,))
                conn.execute("DELETE FROM notifications WHERE related_type = 'complaint' AND related_id = ?", (cid,))
                conn.execute("DELETE FROM priority_audit_logs WHERE complaint_id = ?", (cid,))
                conn.execute("DELETE FROM complaints WHERE id = ?", (cid,))
            conn.commit()
            conn.close()


if __name__ == "__main__":
    unittest.main()
