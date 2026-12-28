import tests_db_env  # noqa: F401
import io
import os
import re
import sqlite3
from app import app, DATABASE
from csrf_test_helper import CsrfClient

client = CsrfClient(app.test_client())

print("--- Testing SQLite Database Integration ---")

# Verify database file was initialized
assert os.path.exists(DATABASE), f"Database file {DATABASE} was not created!"
print(f"[PASS] 1. SQLite database file exists at: {DATABASE}")

# Connect to database directly and check schema
conn = sqlite3.connect(DATABASE)
cursor = conn.cursor()
cursor.execute("PRAGMA table_info(complaints)")
columns = {row[1]: row[2] for row in cursor.fetchall()}
print(f"[INFO] Detected columns in 'complaints' table: {list(columns.keys())}")

expected_columns = [
    'id', 'tracking_id', 'student_name', 'student_email',
    'issue_title', 'issue_description', 'issue_category',
    'campus_location', 'photo_filename', 'submitted_at', 'status'
]
for col in expected_columns:
    assert col in columns, f"Column '{col}' is missing from complaints table!"
print("[PASS] 2. Table 'complaints' has all required columns.")

# Record count before test submissions
cursor.execute("SELECT COUNT(*) FROM complaints")
initial_count = cursor.fetchone()[0]

# 1. Submit Complaint 1 (Electricity issue, without photo)
complaint1_data = {
    'name': 'Amina Khan',
    'email': 'amina.k@campus.edu',
    'title': 'Flickering ceiling light in Seminar Hall',
    'category': 'Electricity',
    'location': 'Main Academic Block, 3rd Floor, Room 305',
    'description': 'The front projector area lights keep blinking constantly, making lectures difficult.'
}
res1 = client.post('/report', data=complaint1_data)
assert res1.status_code == 200, f"Complaint 1 submission failed: {res1.status_code}"
assert b'Complaint Submitted Successfully!' in res1.data
assert b'Amina Khan' in res1.data
assert re.search(rb'AITM-\d{4}-\d{5}', res1.data)
assert b'Pending' in res1.data
print("[PASS] 3. First complaint submitted successfully via POST /report.")

# 2. Submit Complaint 2 (Cleanliness issue, with photo attachment)
photo_content = b'sample-photo-data-water-spill'
complaint2_data = {
    'name': 'Rahul Sharma',
    'email': 'rahul.s@campus.edu',
    'title': 'Spilled liquid and slippery floor near cafeteria stairs',
    'category': 'Cleanliness',
    'location': 'Student Center, Staircase between Floor 1 and 2',
    'description': 'Large puddle of sticky drink on the marble stairs. High risk of slipping.',
    'photo': (io.BytesIO(photo_content), 'cafeteria_spill.jpg')
}
res2 = client.post('/report', data=complaint2_data, content_type='multipart/form-data')
assert res2.status_code == 200, f"Complaint 2 submission failed: {res2.status_code}"
assert b'Complaint Submitted Successfully!' in res2.data
assert b'Rahul Sharma' in res2.data
assert re.search(rb'AITM-\d{4}-\d{5}', res2.data)
assert b'Pending' in res2.data
assert b'View Uploaded Photo' in res2.data
print("[PASS] 4. Second complaint (with photo) submitted successfully via POST /report.")

# 3. Direct verification from SQLite database
cursor.execute("SELECT * FROM complaints ORDER BY id DESC LIMIT 2")
rows = cursor.fetchall()

# Re-fetch column names to inspect values
col_names = [description[0] for description in cursor.description]
records = [dict(zip(col_names, row)) for row in rows]
records.reverse()  # Order from first test to second test

print(f"\n[INFO] Verified {len(records)} complaints retrieved directly from SQLite:")
for idx, rec in enumerate(records, start=1):
    print(f"\n--- Stored Complaint #{idx} in SQLite ---")
    print(f"  Internal DB ID : {rec['id']}")
    print(f"  Tracking ID    : {rec['tracking_id']}")
    print(f"  Student Name   : {rec['student_name']}")
    print(f"  Student Email  : {rec['student_email']}")
    print(f"  Title          : {rec['issue_title']}")
    print(f"  Category       : {rec['issue_category']}")
    print(f"  Location       : {rec['campus_location']}")
    print(f"  Description    : {rec['issue_description']}")
    print(f"  Photo Filename : {rec['photo_filename']}")
    print(f"  Submission Time: {rec['submitted_at']}")
    print(f"  Status         : {rec['status']}")

# Verify properties
assert records[0]['student_name'] == 'Amina Khan'
assert records[0]['status'] == 'Pending'
assert re.match(r'^AITM-\d{4}-\d{5,}$', records[0]['tracking_id'])
assert records[0]['photo_filename'] is None

assert records[1]['student_name'] == 'Rahul Sharma'
assert records[1]['status'] == 'Pending'
assert re.match(r'^AITM-\d{4}-\d{5,}$', records[1]['tracking_id'])
assert records[1]['photo_filename'] is not None

# Ensure tracking IDs are unique
assert records[0]['tracking_id'] != records[1]['tracking_id'], "Tracking IDs must be unique!"

# Verify the uploaded photo file actually exists in static/uploads
photo_path = os.path.join(app.config['UPLOAD_FOLDER'], records[1]['photo_filename'])
assert os.path.exists(photo_path), f"Uploaded photo file does not exist at {photo_path}!"
print(f"\n[PASS] 5. Uploaded photo confirmed on disk at: {photo_path}")

cursor.execute("SELECT COUNT(*) FROM complaints")
final_count = cursor.fetchone()[0]
assert final_count == initial_count + 2
print(f"[PASS] 6. Total complaint count in SQLite successfully incremented to {final_count}.")

conn.close()

print("\n=== ALL SQLITE TESTS PASSED SUCCESSFULLY! ===")
