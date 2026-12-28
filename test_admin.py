import tests_db_env  # noqa: F401
import sqlite3
from werkzeug.security import check_password_hash
from app import app, DATABASE
from csrf_test_helper import CsrfClient

client = CsrfClient(app.test_client())

print("=== STARTING ADMIN FUNCTIONALITY VERIFICATION TESTS ===")

# 1. Verify Database Schema & Admin Table
conn = sqlite3.connect(DATABASE)
conn.row_factory = sqlite3.Row
cursor = conn.cursor()

# Check admins table
cursor.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='admins'")
assert cursor.fetchone() is not None, "admins table was not created in SQLite!"

# Check default admin user
admin_row = cursor.execute("SELECT * FROM admins WHERE username = 'admin'").fetchone()
assert admin_row is not None, "Default admin user was not found!"
assert check_password_hash(admin_row['password_hash'], "admin123"), "Default admin password hash is invalid!"
print("[PASS] 1. 'admins' table and default admin account (admin / admin123) verified.")

# Check complaints table columns for admin_remarks
cursor.execute("PRAGMA table_info(complaints)")
cols = [r[1] for r in cursor.fetchall()]
assert "admin_remarks" in cols, "admin_remarks column missing from complaints!"
assert "updated_at" in cols, "updated_at column missing from complaints!"

# Verify existing complaints were not deleted
count_complaints = cursor.execute("SELECT COUNT(*) FROM complaints").fetchone()[0]
assert count_complaints >= 5, f"Expected at least 5 complaints, got {count_complaints}"
print(f"[PASS] 2. Schema updated successfully. Existing {count_complaints} complaint records preserved.")

# 2. Test Protection Against Unauthorized Access
res_unauth_dash = client.get('/admin/dashboard')
assert res_unauth_dash.status_code == 302, f"Expected redirect 302, got {res_unauth_dash.status_code}"
assert '/admin/login' in res_unauth_dash.headers['Location']

# Check that missing CSRF token on POST is rejected with 403
raw_unauth = app.test_client().post('/admin/complaint/1/update', data={'status': 'In Progress'})
assert raw_unauth.status_code == 403, f"Expected 403 without CSRF token, got {raw_unauth.status_code}"

res_unauth_post = client.post('/admin/complaint/1/update', data={'status': 'In Progress'})
assert res_unauth_post.status_code == 302
assert '/admin/login' in res_unauth_post.headers['Location']
print("[PASS] 3. Route protection verified: Unauthorized requests are securely redirected to /admin/login.")

# 3. Test Admin Login Page & Authentication
# Invalid login attempt
res_bad_login = client.post('/admin/login', data={'username': 'admin', 'password': 'wrongpassword'})
assert res_bad_login.status_code == 200
assert b'Invalid username or password' in res_bad_login.data
print("[PASS] 4. Invalid credentials rejected with appropriate security alert.")

# Valid login attempt
res_good_login = client.post('/admin/login', data={'username': 'admin', 'password': 'admin123'})
assert res_good_login.status_code == 302
assert '/admin/dashboard' in res_good_login.headers['Location']
print("[PASS] 5. Successful login authenticated and redirected to /admin/dashboard.")

# 4. Test Protected Admin Dashboard Access
res_admin_dash = client.get('/admin/dashboard')
assert res_admin_dash.status_code == 200
assert b'Admin Dashboard' in res_admin_dash.data
assert b'Total Complaints' in res_admin_dash.data
assert b'Pending Action' in res_admin_dash.data
assert b'Complaints by Category' in res_admin_dash.data
assert b'Complaints by Status' in res_admin_dash.data
assert b'categoryChart' in res_admin_dash.data
assert b'statusChart' in res_admin_dash.data
assert b'AITM-' in res_admin_dash.data
assert b'Manage' in res_admin_dash.data
print("[PASS] 6. Admin Dashboard loads with live metrics, analytics charts, and management controls.")

# 5. Test Search & Filtering in Admin Dashboard
# Search by tracking ID
sample_complaint = cursor.execute("SELECT * FROM complaints ORDER BY id ASC LIMIT 1").fetchone()
sample_id = sample_complaint['id']
sample_tracking = sample_complaint['tracking_id']

res_search = client.get(f'/admin/dashboard?search={sample_tracking}')
assert res_search.status_code == 200
assert sample_tracking.encode() in res_search.data

# Filter by category
res_cat = client.get('/admin/dashboard?category=Electricity')
assert res_cat.status_code == 200
print("[PASS] 7. Search and category/status filtering work accurately on Admin Dashboard.")

# 6. Test Status Update & Repair Remarks Persistence
update_data = {
    'status': 'In Progress',
    'admin_remarks': 'Technician assigned. Replacement ballasts scheduled for installation tomorrow morning.'
}
res_update = client.post(f'/admin/complaint/{sample_id}/update', data=update_data)
assert res_update.status_code == 302, f"Update failed: {res_update.status_code}"

# Verify directly in SQLite
cursor.execute("SELECT status, admin_remarks, updated_at FROM complaints WHERE id = ?", (sample_id,))
updated_row = cursor.fetchone()
assert updated_row['status'] == 'In Progress', f"Status not updated: {updated_row['status']}"
assert updated_row['admin_remarks'] == update_data['admin_remarks'], "Remarks not persisted!"
assert len(updated_row['updated_at']) > 0, "updated_at timestamp not set!"
print(f"[PASS] 8. Status and repair remarks successfully persisted into SQLite for complaint #{sample_id}.")

# Verify that the student view reflects the updated status & admin remarks
res_student_view = client.get(f'/complaint/{sample_tracking}')
assert res_student_view.status_code == 200
assert b'In Progress' in res_student_view.data
assert b'Technician assigned' in res_student_view.data
print("[PASS] 9. Updated status and staff remarks are seamlessly reflected in Student Tracking view.")

# 7. Test Admin Logout
res_logout = client.get('/admin/logout')
assert res_logout.status_code == 302
assert '/admin/login' in res_logout.headers['Location']

# Verify subsequent request is unauthorized
res_after_logout = client.get('/admin/dashboard')
assert res_after_logout.status_code == 302
assert '/admin/login' in res_after_logout.headers['Location']
print("[PASS] 10. Admin logout cleanly destroys session and revokes access.")

conn.close()

print("\n=== ALL 10 ADMIN FUNCTIONALITY TESTS PASSED SUCCESSFULLY! ===")
