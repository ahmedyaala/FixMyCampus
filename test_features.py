import tests_db_env  # noqa: F401
import os
import unittest
import sqlite3
import re
from app import app, get_db_connection, VALID_CATEGORIES, VALID_STATUSES
from csrf_test_helper import CsrfClient


class TestNewFeatures(unittest.TestCase):
    def setUp(self):
        self.app = app
        self.app.config['TESTING'] = True
        self.client = CsrfClient(self.app.test_client())

    def test_feature1_resolution_percentage_and_counts(self):
        """Feature 1: Verify Resolution Percentage, Progress Bar, and Remaining Count from live SQLite."""
        # 1. Query live SQLite directly
        conn = get_db_connection()
        total = conn.execute("SELECT COUNT(*) FROM complaints").fetchone()[0]
        resolved = conn.execute("SELECT COUNT(*) FROM complaints WHERE status = 'Resolved'").fetchone()[0]
        conn.close()

        expected_pct = round((resolved / total * 100), 1) if total > 0 else 0
        expected_remaining = total - resolved

        # 2. Login as admin and fetch dashboard
        with self.client.session_transaction() as sess:
            sess["admin_logged_in"] = True
            sess["admin_username"] = "admin"

        response = self.client.get("/admin/dashboard")
        self.assertEqual(response.status_code, 200)
        html = response.data.decode("utf-8")

        # 3. Verify presence of Resolution Analytics Panel
        self.assertIn("Complaint Resolution Rate", html)
        self.assertIn(f"{expected_pct}%", html)
        self.assertIn(f"Resolved: <strong>{resolved}</strong>", html)
        self.assertIn(f"Remaining: <strong>{expected_remaining}</strong>", html)
        self.assertIn(f"Total: <strong>{total}</strong>", html)

        # 4. Verify progress bar element with data-pct
        self.assertIn('id="resolutionBar"', html)
        self.assertIn(f'data-pct="{expected_pct}"', html)
        print(f"[PASS] Feature 1.1: Resolution Rate verified at {expected_pct}% ({resolved}/{total}), remaining {expected_remaining}.")

    def test_feature1_project_development_progress(self):
        """Feature 1: Verify Project Development Progress indicator and genuine milestones."""
        with self.client.session_transaction() as sess:
            sess["admin_logged_in"] = True
            sess["admin_username"] = "admin"

        response = self.client.get("/admin/dashboard")
        self.assertEqual(response.status_code, 200)
        html = response.data.decode("utf-8")

        # Verify Development Progress section
        self.assertIn("Project Development Progress", html)
        self.assertIn("10 / 10 Done", html)
        self.assertIn("Homepage &amp; Landing Page", html)
        self.assertIn("Complaint Report Form + Photo Upload", html)
        self.assertIn("SQLite Database Persistence", html)
        self.assertIn("Unique Tracking ID Generation", html)
        self.assertIn("Student Dashboard + Search &amp; Filters", html)
        self.assertIn("Admin Authentication (Login / Logout)", html)
        self.assertIn("Admin Dashboard with Status Management", html)
        self.assertIn("Inline &amp; Modal Status Updates + Remarks", html)
        self.assertIn("Analytics Charts (Category + Status)", html)
        self.assertIn("Responsive SaaS UI Redesign", html)
        print("[PASS] Feature 1.2: Project Development Progress with genuine completed milestones verified.")

    def test_feature2_admin_authentication_and_flash_fix(self):
        """Feature 2: Verify login, logout, password hashing, route protection, and flash fix."""
        # 1. Unauthorized redirect
        res_unauth = self.client.get("/admin/dashboard")
        self.assertEqual(res_unauth.status_code, 302)
        self.assertIn("/admin/login", res_unauth.headers["Location"])

        # 2. Invalid credentials rejected
        res_bad = self.client.post("/admin/login", data={"username": "admin", "password": "wrongpassword"})
        self.assertEqual(res_bad.status_code, 200)
        self.assertIn("Invalid username or password", res_bad.data.decode("utf-8"))

        # 3. Successful login with correct hashed credentials
        res_login = self.client.post("/admin/login", data={"username": "admin", "password": "admin123"}, follow_redirects=True)
        self.assertEqual(res_login.status_code, 200)
        login_html = res_login.data.decode("utf-8")
        self.assertIn("Welcome back, admin!", login_html)

        # 4. Logout cleanly destroys session and redirects with ?signed_out=1
        res_logout = self.client.get("/admin/logout", follow_redirects=True)
        self.assertEqual(res_logout.status_code, 200)
        logout_html = res_logout.data.decode("utf-8")
        self.assertIn("You have been signed out successfully", logout_html)

        # 5. Crucial Bug Fix Test: Log in immediately after logout.
        # Ensure 'signed out' message does NOT appear together with 'Welcome back' on the dashboard!
        res_relogin = self.client.post("/admin/login", data={"username": "admin", "password": "admin123"}, follow_redirects=True)
        self.assertEqual(res_relogin.status_code, 200)
        relogin_html = res_relogin.data.decode("utf-8")
        self.assertIn("Welcome back, admin!", relogin_html)
        self.assertNotIn("You have been signed out successfully", relogin_html)
        print("[PASS] Feature 2.1: Admin auth verified. Flash double-message bug confirmed fixed!")

    def test_feature2_no_passwords_hardcoded_in_frontend(self):
        """Feature 2: Security check - Verify no passwords hardcoded in JavaScript or form attributes."""
        # Check admin_login.html source
        with open("templates/admin_login.html", "r", encoding="utf-8") as f:
            login_content = f.read()

        # Check admin_dashboard.html source
        with open("templates/admin_dashboard.html", "r", encoding="utf-8") as f:
            dash_content = f.read()

        # Ensure no input fields have value="admin123"
        self.assertNotIn('value="admin123"', login_content)
        self.assertNotIn('value="admin123"', dash_content)
        self.assertNotIn("var password =", login_content)
        self.assertNotIn("let password =", login_content)
        self.assertNotIn("const password =", login_content)
        print("[PASS] Feature 2.2: Zero hardcoded passwords in frontend scripts or form values.")

    def test_feature3_charts_configuration_and_real_data(self):
        """Feature 3: Verify Chart.js loading, canvas elements, bar chart & doughnut chart config, and real data."""
        with self.client.session_transaction() as sess:
            sess["admin_logged_in"] = True
            sess["admin_username"] = "admin"

        response = self.client.get("/admin/dashboard")
        self.assertEqual(response.status_code, 200)
        html = response.data.decode("utf-8")

        # 1. Canvas elements exist
        self.assertIn('id="categoryChart"', html)
        self.assertIn('id="statusChart"', html)

        # 2. Chart.js CDN script included
        self.assertIn("https://cdn.jsdelivr.net/npm/chart.js", html)

        # 3. Chart types configured correctly: Category = bar, Status = doughnut
        self.assertIn("type: 'bar'", html)
        self.assertIn("type: 'doughnut'", html)

        # 4. Empty state logic included
        self.assertIn("No complaint data yet", html)

        # 5. Check real data injected in template
        conn = get_db_connection()
        pending = conn.execute("SELECT COUNT(*) FROM complaints WHERE status = 'Pending'").fetchone()[0]
        in_progress = conn.execute("SELECT COUNT(*) FROM complaints WHERE status = 'In Progress'").fetchone()[0]
        resolved = conn.execute("SELECT COUNT(*) FROM complaints WHERE status = 'Resolved'").fetchone()[0]
        conn.close()

        # The JSON data embedded in the template must accurately match SQLite numbers
        self.assertIn(f"statusPending   = {pending};", html)
        self.assertIn(f"statusProgress  = {in_progress};", html)
        self.assertIn(f"statusResolved  = {resolved};", html)
        print(f"[PASS] Feature 3: Analytics charts correctly configured with real SQLite data (Pending: {pending}, In Progress: {in_progress}, Resolved: {resolved}).")


if __name__ == "__main__":
    unittest.main()
