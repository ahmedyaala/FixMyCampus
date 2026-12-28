import tests_db_env  # noqa: F401
import os
import secrets
import subprocess
import sys
import unittest


class TestSecretKeySecurity(unittest.TestCase):
    def test_no_hardcoded_secret_key_in_app_source(self):
        with open("app.py", "r", encoding="utf-8") as f:
            src = f.read()
        self.assertNotIn("fixmycampus-super-secret-key-2026", src)
        self.assertIn('os.environ.get("SECRET_KEY"', src)
        self.assertIn('app.config["SECRET_KEY"]', src)

    def test_missing_or_blank_secret_key_raises_error(self):
        for bad_val in (None, "", "   "):
            env = {k: v for k, v in os.environ.items() if k != "SECRET_KEY"}
            if bad_val is not None:
                env["SECRET_KEY"] = bad_val
            proc = subprocess.run(
                [sys.executable, "-c", "import app"],
                env=env,
                capture_output=True,
                text=True,
            )
            self.assertNotEqual(proc.returncode, 0, f"App must refuse startup when SECRET_KEY={bad_val!r}")
            self.assertIn("SECRET_KEY environment variable is required", proc.stderr)

    def test_valid_random_env_secret_key_enables_sessions_and_csrf(self):
        random_key = secrets.token_hex(32)
        env = os.environ.copy()
        env["SECRET_KEY"] = random_key
        script = (
            "import os; from app import app; "
            "from csrf_test_helper import CsrfClient; "
            "assert app.secret_key == os.environ['SECRET_KEY']; "
            "c = CsrfClient(app.test_client()); "
            "r = c.get('/admin/login'); assert r.status_code == 200; "
            "res = c.post('/admin/login', data={'username': 'admin', 'password': 'admin123'}); "
            "assert res.status_code == 302; "
            "print('ENV_SECRET_OK')"
        )
        proc = subprocess.run(
            [sys.executable, "-c", script],
            env=env,
            capture_output=True,
            text=True,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("ENV_SECRET_OK", proc.stdout)
        # Never leak secret key in output
        self.assertNotIn(random_key, proc.stdout)
        self.assertNotIn(random_key, proc.stderr)


if __name__ == "__main__":
    unittest.main()
