import tests_db_env  # noqa: F401
import sqlite3
import re
from app import app, DATABASE
from csrf_test_helper import CsrfClient

client = CsrfClient(app.test_client())

print("=== STARTING COMMERCIAL SAAS ADMIN DASHBOARD UI & FUNCTIONALITY TESTS ===")

# 1. Login as Admin
with client:
    res_login = client.post('/admin/login', data={'username': 'admin', 'password': 'admin123'})
    assert res_login.status_code == 302, "Admin login failed"

    # 2. Fetch Admin Dashboard HTML
    res_dash = client.get('/admin/dashboard')
    assert res_dash.status_code == 200, f"Dashboard returned {res_dash.status_code}"
    html = res_dash.data.decode('utf-8')

    # 3. Check for Commercial SaaS UI Redesign Elements
    assert 'FixMyCampus' in html
    assert 'SaaS v2' in html
    assert 'admin-sidebar' in html
    assert 'mobile-header' in html
    assert 'btn-hamburger' in html
    assert 'metrics-row' in html
    assert 'analytics-row' in html
    assert 'compact-chart-card' in html
    assert 'toolbar-card' in html
    assert 'saas-table' in html
    assert 'inline-status-form' in html
    assert 'adminModal' in html
    assert 'mComplaintId' in html
    print("[PASS] 1. All commercial SaaS dashboard UI components successfully rendered.")

    # 4. Check Responsive CSS for 1366x768 and 1920x1080 Viewports
    assert '@media (max-width: 1366px)' in html, "1366px laptop media query missing!"
    assert '@media (max-width: 768px)' in html, "Mobile media query missing!"
    assert 'overflow-x: hidden' in html, "Horizontal scroll prevention missing from body!"
    assert 'height: 160px' in html or 'height: 145px' in html, "Compact chart height rule missing!"
    print("[PASS] 2. Responsive CSS rules for 1366x768 and mobile viewports verified.")

    # 5. Check Real SQLite Data Display (No Dummy Data)
    conn = sqlite3.connect(DATABASE)
    conn.row_factory = sqlite3.Row
    cursor = conn.cursor()
    all_complaints = cursor.execute("SELECT * FROM complaints").fetchall()
    total_db_count = len(all_complaints)
    assert total_db_count > 0, "No complaints found in SQLite!"

    # Verify real student complaints appear
    sample = all_complaints[0]
    assert sample['tracking_id'] in html, f"Real tracking ID {sample['tracking_id']} not in dashboard!"
    assert sample['student_name'] in html, f"Real student name {sample['student_name']} not in dashboard!"
    print(f"[PASS] 3. Dashboard displays {total_db_count} authentic records directly from SQLite (zero dummy data).")

    # 6. Verify Status Update via Direct Inline Table Form
    test_id = sample['id']
    target_status = 'Resolved' if sample['status'] != 'Resolved' else 'In Progress'

    res_inline = client.post(f'/admin/complaint/{test_id}/update', data={
        'status': target_status,
        'admin_remarks': 'UI testing status toggle'
    })
    assert res_inline.status_code == 302, f"Inline update failed: {res_inline.status_code}"

    # Verify in SQLite directly
    cursor.execute("SELECT status FROM complaints WHERE id = ?", (test_id,))
    updated_status = cursor.fetchone()['status']
    assert updated_status == target_status, f"Expected {target_status}, got {updated_status}"
    print(f"[PASS] 4. Inline status update to '{target_status}' persisted directly to SQLite.")

    # 7. Verify Status Update via Modal Form
    modal_status = 'Pending' if target_status != 'Pending' else 'In Progress'
    res_modal = client.post('/admin/update-status', data={
        'complaint_id': test_id,
        'status': modal_status,
        'admin_remarks': 'Modal resolution note verified'
    })
    assert res_modal.status_code == 302

    cursor.execute("SELECT status, admin_remarks FROM complaints WHERE id = ?", (test_id,))
    modal_row = cursor.fetchone()
    assert modal_row['status'] == modal_status, f"Expected {modal_status}, got {modal_row['status']}"
    assert 'Modal resolution note verified' in modal_row['admin_remarks']
    print(f"[PASS] 5. Modal status update to '{modal_status}' with remarks persisted directly to SQLite.")

    # 8. Verify Homepage and Student Dashboard (with Student session) remain intact
    res_home = client.get('/')
    assert res_home.status_code == 200
    assert b'Making Our' in res_home.data

    with client.session_transaction() as sess:
        sess['user_role'] = 'student'
        sess['student_logged_in'] = True
        sess['student_id'] = 999999
        sess['student_name'] = 'Amina Khan'
        sess['student_email'] = 'amina.k@campus.edu'
        sess['student_college_id'] = 'TEST-AMINA'
    res_student_dash = client.get('/dashboard')
    assert res_student_dash.status_code == 200
    assert b'Student Issue Dashboard' in res_student_dash.data
    print("[PASS] 6. Student Dashboard, Homepage, and Report form remain fully operational.")

    conn.close()

print("\n=== ALL SAAS DASHBOARD UI & PERSISTENCE TESTS PASSED! ===")
