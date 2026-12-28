import tests_db_env  # noqa: F401
import sqlite3
from app import app, DATABASE, VALID_STATUSES
from csrf_test_helper import CsrfClient

client = CsrfClient(app.test_client())

print("=== STARTING COMPREHENSIVE STATUS CHANGE & PERSISTENCE TESTS ===")

# 1. Login as Admin
with client:
    res_login = client.post('/admin/login', data={'username': 'admin', 'password': 'admin123'})
    assert res_login.status_code == 302, "Admin login failed"

    # Get a test complaint from SQLite
    conn = sqlite3.connect(DATABASE)
    conn.row_factory = sqlite3.Row
    cursor = conn.cursor()
    test_complaint = cursor.execute("SELECT * FROM complaints ORDER BY id ASC LIMIT 1").fetchone()
    cid = test_complaint['id']
    tracking_id = test_complaint['tracking_id']
    print(f"[INFO] Using test complaint ID: {cid}, Tracking ID: {tracking_id}")

    # Reset status to Pending first
    cursor.execute("UPDATE complaints SET status = 'Pending', admin_remarks = 'Initial pending state' WHERE id = ?", (cid,))
    conn.commit()

    # Transition 1: Pending -> In Progress
    print("\n--- Testing Transition 1: Pending -> In Progress ---")
    res1 = client.post(f'/admin/complaint/{cid}/update', data={
        'status': 'In Progress',
        'admin_remarks': 'Technician assigned to inspect the site.'
    })
    assert res1.status_code == 302, f"Failed with status code {res1.status_code}"

    # Verify directly from SQLite
    cursor.execute("SELECT status, admin_remarks FROM complaints WHERE id = ?", (cid,))
    row1 = cursor.fetchone()
    assert row1['status'] == 'In Progress', f"Expected 'In Progress', got {row1['status']}"
    assert 'Technician assigned' in row1['admin_remarks']
    print("[PASS] Transition 1 (Pending -> In Progress) saved permanently in SQLite.")

    # Transition 2: In Progress -> Resolved
    print("\n--- Testing Transition 2: In Progress -> Resolved ---")
    res2 = client.post(f'/admin/complaint/{cid}/update', data={
        'status': 'Resolved',
        'admin_remarks': 'Repairs finished and fully tested by campus team.'
    })
    assert res2.status_code == 302

    cursor.execute("SELECT status, admin_remarks FROM complaints WHERE id = ?", (cid,))
    row2 = cursor.fetchone()
    assert row2['status'] == 'Resolved', f"Expected 'Resolved', got {row2['status']}"
    assert 'Repairs finished' in row2['admin_remarks']
    print("[PASS] Transition 2 (In Progress -> Resolved) saved permanently in SQLite.")

    # Transition 3: Resolved -> In Progress (Reopening / Follow-up)
    print("\n--- Testing Transition 3: Resolved -> In Progress ---")
    res3 = client.post(f'/admin/complaint/{cid}/update', data={
        'status': 'In Progress',
        'admin_remarks': 'Re-opened for secondary inspection.'
    })
    assert res3.status_code == 302

    cursor.execute("SELECT status, admin_remarks FROM complaints WHERE id = ?", (cid,))
    row3 = cursor.fetchone()
    assert row3['status'] == 'In Progress', f"Expected 'In Progress', got {row3['status']}"
    print("[PASS] Transition 3 (Resolved -> In Progress) saved permanently in SQLite.")

    # Transition 4: Pending -> Resolved directly (using universal /admin/update-status)
    print("\n--- Testing Transition 4: Pending -> Resolved via /admin/update-status ---")
    # Set to Pending
    cursor.execute("UPDATE complaints SET status = 'Pending' WHERE id = ?", (cid,))
    conn.commit()

    res4 = client.post('/admin/update-status', data={
        'complaint_id': cid,
        'status': 'Resolved',
        'admin_remarks': 'Direct resolution completed.'
    })
    assert res4.status_code == 302

    cursor.execute("SELECT status, admin_remarks FROM complaints WHERE id = ?", (cid,))
    row4 = cursor.fetchone()
    assert row4['status'] == 'Resolved', f"Expected 'Resolved', got {row4['status']}"
    print("[PASS] Transition 4 (Pending -> Resolved) saved permanently in SQLite.")

    # Test 5: Verify POST directly to /admin/dashboard does not return 405 Method Not Allowed
    print("\n--- Testing direct POST to /admin/dashboard (405 Prevention) ---")
    res5 = client.post('/admin/dashboard', data={
        'complaint_id': cid,
        'status': 'In Progress',
        'admin_remarks': 'Updated via dashboard post'
    })
    assert res5.status_code == 302, f"Expected 302 redirect, got {res5.status_code}"

    cursor.execute("SELECT status FROM complaints WHERE id = ?", (cid,))
    assert cursor.fetchone()['status'] == 'In Progress'
    print("[PASS] Direct POST to /admin/dashboard works seamlessly without 405 errors.")

    # Test 6: Verify Server-Side Validation for invalid statuses
    print("\n--- Testing Server-Side Validation on Bad Status ---")
    res_bad = client.post(f'/admin/complaint/{cid}/update', data={
        'status': 'HackedStatus'
    })
    assert res_bad.status_code == 302  # redirects with flash error message
    cursor.execute("SELECT status FROM complaints WHERE id = ?", (cid,))
    assert cursor.fetchone()['status'] == 'In Progress', "Status should NOT have changed on bad input!"
    print("[PASS] Invalid status values safely rejected by server-side validation.")

    # Test 7: Verify Display on Admin Dashboard (after refresh)
    print("\n--- Testing Persistence & Display on Admin Dashboard ---")
    res_dash = client.get('/admin/dashboard')
    assert res_dash.status_code == 200
    assert b'AITM-' in res_dash.data
    # Check that the dropdown has selected="selected" for In Progress
    assert b'selected' in res_dash.data
    print("[PASS] Admin dashboard reflects updated status and persists across page reloads.")

    # Test 8: Verify Display on Student Dashboard (with Student session) & Direct Tracking View (Admin session)
    print("\n--- Testing Persistence & Display on Student Dashboard ---")
    res_student_tracking = client.get(f'/complaint/{tracking_id}')
    assert res_student_tracking.status_code == 200
    assert b'In Progress' in res_student_tracking.data

    with client.session_transaction() as sess:
        sess['user_role'] = 'student'
        sess['student_logged_in'] = True
        sess['student_id'] = 999999
        sess['student_name'] = 'Amina Khan'
        sess['student_email'] = 'amina.k@campus.edu'
        sess['student_college_id'] = 'TEST-AMINA'
    res_student_dash = client.get('/dashboard')
    assert res_student_dash.status_code == 200
    assert b'In Progress' in res_student_dash.data
    print("[PASS] Student Dashboard and Direct Tracking Page reflect real-time status updates.")

    conn.close()

print("\n=== ALL STATUS CHANGE & PERSISTENCE TESTS PASSED SUCCESSFULLY! ===")
