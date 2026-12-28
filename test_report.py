import tests_db_env  # noqa: F401
import io
import os
import re
from app import app, DATABASE
from csrf_test_helper import CsrfClient

client = CsrfClient(app.test_client())

# 1. Test Homepage
res_home = client.get('/')
assert res_home.status_code == 200, f"Home failed: {res_home.status_code}"
assert b'href="/report"' in res_home.data, "Report button link not found in home"
print("[PASS] 1. Homepage loads and button links to /report")

# 2. Test Report GET route
res_report_get = client.get('/report')
assert res_report_get.status_code == 200, f"Report GET failed: {res_report_get.status_code}"
assert b'Student Name' in res_report_get.data
assert b'Student Email' in res_report_get.data
assert b'Issue Title' in res_report_get.data
assert b'Issue Category' in res_report_get.data
assert b'Campus Location' in res_report_get.data
assert b'Issue Description' in res_report_get.data
assert b'Photo Upload' in res_report_get.data
for cat in ['Electrical and Electronics', 'Plumbing and Water', 'Infrastructure and Civil Maintenance', 'IT and Networking', 'Cleanliness and Sanitation', 'Teaching and Academic Issues', 'Library and Laboratory', 'Safety and Security']:
    assert cat.encode() in res_report_get.data, f"Category {cat} missing"
assert b'Submit Complaint' in res_report_get.data
print("[PASS] 2. Report GET loads all required fields and categories")

# 3. Test Validation Failure (empty submission)
res_invalid = client.post('/report', data={})
assert res_invalid.status_code == 400, f"Expected 400 on empty submit, got {res_invalid.status_code}"
assert b'Student Name is required.' in res_invalid.data
assert b'Student Email address is required.' in res_invalid.data
assert b'Issue Title is required.' in res_invalid.data
assert b'Please select a valid Issue Category.' in res_invalid.data
assert b'Campus Location is required.' in res_invalid.data
assert b'Issue Description is required.' in res_invalid.data
print("[PASS] 3. Server-side validation blocks invalid submissions with clear errors")

# 4. Test Valid Submission without photo
valid_data = {
    'name': 'Sarah Connor',
    'email': 'sarah@campus.edu',
    'title': 'Broken desk in Hall B',
    'category': 'Furniture',
    'location': 'Academic Block 1, Room 102',
    'description': 'The wooden desk leg is cracked and wobbling.'
}
res_valid = client.post('/report', data=valid_data)
assert res_valid.status_code == 200, f"Valid POST failed: {res_valid.status_code}"
assert b'Complaint Submitted Successfully!' in res_valid.data
assert re.search(rb'AITM-\d{4}-\d{5}', res_valid.data), "Expected AITM-YYYY-NNNNN tracking ID in response"
assert b'Sarah Connor' in res_valid.data
assert b'Broken desk in Hall B' in res_valid.data
assert b'Academic Block 1, Room 102' in res_valid.data
print("[PASS] 4. Valid complaint submitted and confirmation message displayed")

# 5. Test Valid Submission with Photo Upload
photo_content = b'fake-image-bytes-for-testing'
data_with_photo = {
    'name': 'John Doe',
    'email': 'john@campus.edu',
    'title': 'Water leakage under sink',
    'category': 'Water',
    'location': 'Science Building, 1st Floor Lab',
    'description': 'Pipe under the main sink is dripping continuously.',
    'photo': (io.BytesIO(photo_content), 'leak_evidence.jpg')
}
res_photo = client.post('/report', data=data_with_photo, content_type='multipart/form-data')
assert res_photo.status_code == 200
assert b'Complaint Submitted Successfully!' in res_photo.data
assert re.search(rb'AITM-\d{4}-\d{5}', res_photo.data), "Expected AITM-YYYY-NNNNN tracking ID in photo response"
assert b'View Uploaded Photo' in res_photo.data

uploaded_files = os.listdir(app.config['UPLOAD_FOLDER'])
photo_created = any('leak_evidence.jpg' in f for f in uploaded_files)
assert photo_created, f"Uploaded photo not found in {app.config['UPLOAD_FOLDER']}"
print(f"[PASS] 5. Photo upload processed and saved to static/uploads/ ({uploaded_files})")

print("\nALL 5 TESTS PASSED SUCCESSFULLY!")
