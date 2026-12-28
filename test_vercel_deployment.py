import json
import os
import secrets
import shutil
import subprocess
import sys
import tempfile
import unittest


class TestVercelDeploymentReadiness(unittest.TestCase):
    def test_vercel_config_files_exist_and_valid(self):
        self.assertTrue(os.path.isfile("vercel.json"))
        self.assertTrue(os.path.isfile("requirements.txt"))
        self.assertTrue(os.path.isfile(".vercelignore"))
        self.assertTrue(os.path.isfile(os.path.join("api", "index.py")))

        with open("vercel.json", "r", encoding="utf-8") as f:
            vc = json.load(f)
        self.assertIn("builds", vc)
        self.assertEqual(vc["builds"][0]["src"], "api/index.py")
        self.assertEqual(vc["builds"][0]["use"], "@vercel/python")
        self.assertIn("routes", vc)
        self.assertEqual(vc["routes"][0]["dest"], "api/index.py")

        with open("requirements.txt", "r", encoding="utf-8") as f:
            reqs = f.read()
        self.assertIn("Flask", reqs)
        self.assertIn("Werkzeug", reqs)
        self.assertIn("numpy", reqs)

    def test_api_entrypoint_imports_and_runs_under_vercel_env(self):
        temp_data_root = tempfile.mkdtemp(prefix="fmc_vercel_test_")
        try:
            db_path = os.path.join(temp_data_root, "fixmycampus.db")
            upload_dir = os.path.join(temp_data_root, "uploads")
            receipt_dir = os.path.join(temp_data_root, "receipts")
            evidence_dir = os.path.join(temp_data_root, "evidence")

            env = os.environ.copy()
            env["SECRET_KEY"] = secrets.token_hex(32)
            env["VERCEL"] = "1"
            env["VERCEL_ENV"] = "production"
            env["DATABASE_PATH"] = db_path
            env["UPLOAD_FOLDER"] = upload_dir
            env["RECEIPT_FOLDER"] = receipt_dir
            env["EVIDENCE_FOLDER"] = evidence_dir

            script = (
                "import io, os; "
                "from api.index import app as vercel_app; "
                "import app as app_mod; "
                "from csrf_test_helper import CsrfClient; "
                "assert vercel_app is app_mod.app; "
                "assert app_mod.IS_VERCEL is True; "
                "assert app_mod.DATABASE == os.environ['DATABASE_PATH']; "
                "client = CsrfClient(vercel_app.test_client()); "
                "r_home = client.get('/'); assert r_home.status_code == 200; "
                "r_css = client.get('/static/css/design-system.css'); assert r_css.status_code == 200; "
                "r_login = client.post('/admin/login', data={'username': 'admin', 'password': 'admin123'}); "
                "assert r_login.status_code == 302; "
                "r_dash = client.get('/admin/dashboard'); assert r_dash.status_code == 200; "
                "r_rep = client.post('/report', data={"
                "'name': 'Vercel Tester', 'email': 'v@campus.edu', "
                "'title': 'Broken projector in Hall A', 'category': 'IT and Networking', "
                "'location': 'Hall A', 'description': 'Projector screen is flickering on startup.', "
                "'photo': (io.BytesIO(b'\\x89PNG\\r\\n\\x1a\\nfake'), 'test_proj.png')"
                "}, content_type='multipart/form-data'); "
                "assert r_rep.status_code == 200; "
                "files = os.listdir(app_mod.UPLOAD_FOLDER); "
                "assert len(files) >= 1; "
                "r_img = client.get('/static/uploads/' + files[0]); "
                "assert r_img.status_code == 200; "
                "print('VERCEL_ENTRYPOINT_OK')"
            )
            proc = subprocess.run(
                [sys.executable, "-c", script],
                env=env,
                capture_output=True,
                text=True,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr + "\n" + proc.stdout)
            self.assertIn("VERCEL_ENTRYPOINT_OK", proc.stdout)
            self.assertTrue(os.path.isfile(db_path))
        finally:
            shutil.rmtree(temp_data_root, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
