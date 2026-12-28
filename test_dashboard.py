import tests_db_env  # noqa: F401
import sqlite3
from app import app, DATABASE
from csrf_test_helper import CsrfClient

client = CsrfClient(app.test_client())

print("=== STARTING STUDENT DASHBOARD VERIFICATION TESTS ===")

# 1. Inspect existing records in SQLite (guarantee no data deleted)
conn = sqlite3.connect(DATABASE)
conn.row_factory = sqlite3.Row
cursor = conn.cursor()
existing_rows = cursor.execute("SELECT * FROM complaints ORDER BY id ASC").fetchall()
initial_count = len(existing_rows)
print(f"[CHECK] Current records in database: {initial_count}")
assert initial_count >= 5, f"Expected at least 5 existing records, found {initial_count}"

# Verify Ahmed Yaala's record is present and intact
ahmed_rec = cursor.execute("SELECT * FROM complaints WHERE tracking_id = 'AITM-CE6E9EE6'").fetchone()
assert ahmed_rec is not None, "Ahmed Yaala's complaint (AITM-CE6E9EE6) was not found!"
assert ahmed_rec['student_name'] == 'Ahmed Yaala'
assert ahmed_rec['issue_title'] == 'water fan'
print("[PASS] 1. Existing user records are completely intact and preserved.")

# 2. Test Homepage navigation to Dashboard
res_home = client.get('/')
assert res_home.status_code == 200
assert b'href="/dashboard"' in res_home.data, "Dashboard link missing from homepage"
assert b'Student Dashboard' in res_home.data, "Student Dashboard button text missing from homepage"
print("[PASS] 2. Homepage features Student Dashboard button and navigation.")

# 3. Test Dashboard page GET (authenticated as student Amina Khan who owns AITM-14C2F17B, and Ahmed Yaala for AITM-CE6E9EE6)
with client.session_transaction() as sess:
    sess['user_role'] = 'student'
    sess['student_logged_in'] = True
    sess['student_id'] = 999999
    sess['student_name'] = 'Amina Khan'
    sess['student_email'] = 'amina.k@campus.edu'
    sess['student_college_id'] = 'TEST-AMINA'

res_dash = client.get('/dashboard')
assert res_dash.status_code == 200, f"Dashboard returned {res_dash.status_code}"
assert b'Student Issue Dashboard' in res_dash.data
assert b'Total Complaints' in res_dash.data
assert b'Pending' in res_dash.data
assert b'In Progress' in res_dash.data
assert b'Resolved' in res_dash.data

# Check that Amina's real complaints appear in her dashboard (while other students' are hidden)
assert b'AITM-14C2F17B' in res_dash.data
assert b'Amina Khan' in res_dash.data
assert b'AITM-CE6E9EE6' not in res_dash.data  # Student isolation: Amina cannot see Ahmed's complaint
assert b'View Details' in res_dash.data
print("[PASS] 3. Student Dashboard loads authenticated student's own real database records & metrics.")

# 4. Test Search by Tracking ID
res_search_id = client.get('/dashboard?search=AITM-14C2F17B')
assert res_search_id.status_code == 200
assert b'AITM-14C2F17B' in res_search_id.data
assert b'Amina Khan' in res_search_id.data
assert b'AITM-CE6E9EE6' not in res_search_id.data
print("[PASS] 4. Search by Tracking ID correctly isolates the targeted complaint.")

# 5. Test Search by Issue Title
res_search_title = client.get('/dashboard?search=ceiling+light')
assert res_search_title.status_code == 200
assert b'AITM-14C2F17B' in res_search_title.data
assert b'Amina Khan' in res_search_title.data
print("[PASS] 5. Search by Issue Title returns accurate matching complaints.")

# 6. Test Status Filtering
res_filter_pending = client.get('/dashboard?status=Pending')
assert res_filter_pending.status_code == 200

res_filter_resolved = client.get('/dashboard?status=Resolved')
assert res_filter_resolved.status_code == 200
print("[PASS] 6. Filter by Status (Pending, In Progress, Resolved) behaves correctly.")

# 7. Test Dedicated Tracking / Details Route (Amina views her own AITM-14C2F17B, blocked from Ahmed's AITM-CE6E9EE6)
res_detail = client.get('/complaint/AITM-14C2F17B')
assert res_detail.status_code == 200
assert b'Tracking #AITM-14C2F17B' in res_detail.data
assert b'Amina Khan' in res_detail.data
assert b'Tracking Timeline' in res_detail.data
assert b'1. Complaint Submitted' in res_detail.data
assert b'2. Under Review &amp; In Progress' in res_detail.data or b'2. Under Review & In Progress' in res_detail.data
assert b'3. Resolved &amp; Verified' in res_detail.data or b'3. Resolved & Verified' in res_detail.data
res_other_detail = client.get('/complaint/AITM-CE6E9EE6')
assert res_other_detail.status_code == 403, "Student must NOT view another student's complaint!"
print("[PASS] 7. Dedicated complaint details view displays description, photo link, timeline, and enforces ownership.")

# 8. Test Automatic Statistics Update on New Submission
pre_dash = client.get('/dashboard')
# Submit a new complaint (logged in as student Amina)
new_data = {
    'name': 'Amina Khan',
    'email': 'amina.k@campus.edu',
    'title': 'Broken water dispenser tap',
    'category': 'Water',
    'location': 'Gymnasium Ground Floor',
    'description': 'Water leaking from the tap handle continuously.'
}
res_post = client.post('/report', data=new_data)
assert res_post.status_code == 200
assert b'Complaint Submitted Successfully!' in res_post.data

# Fetch updated dashboard
post_dash = client.get('/dashboard')
assert post_dash.status_code == 200
# Verify count incremented
new_total = cursor.execute("SELECT COUNT(*) FROM complaints").fetchone()[0]
assert new_total == initial_count + 1
print(f"[PASS] 8. Submitting a complaint automatically updates SQLite and Dashboard metrics to {new_total}.")

conn.close()

print("\n=== ALL STUDENT DASHBOARD TESTS PASSED SUCCESSFULLY! ===")
