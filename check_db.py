import sqlite3
import json

db_path = r'c:\Users\ahmed\OneDrive\Desktop\FixMyCampus\fixmycampus.db'

conn = sqlite3.connect(db_path)
conn.row_factory = sqlite3.Row
cursor = conn.cursor()

# 1. Check tables
cursor.execute("SELECT name FROM sqlite_master WHERE type='table'")
tables = [row[0] for row in cursor.fetchall()]
print(f"TABLES FOUND: {tables}")

# 2. Check table columns
cursor.execute("PRAGMA table_info(complaints)")
columns = [row[1] for row in cursor.fetchall()]
print(f"COLUMNS FOUND ({len(columns)}): {columns}")

# 3. Total complaint count
cursor.execute("SELECT COUNT(*) FROM complaints")
total = cursor.fetchone()[0]
print(f"TOTAL COMPLAINTS STORED: {total}")

# 4. Fetch all complaints
cursor.execute("SELECT * FROM complaints ORDER BY id ASC")
rows = cursor.fetchall()
complaints_list = [dict(r) for r in rows]

print("\n--- DETAILED STORED COMPLAINTS ---")
for c in complaints_list:
    print(f"ID: {c['id']} | Tracking: {c['tracking_id']} | Name: {c['student_name']} | Title: {c['issue_title']} | Cat: {c['issue_category']} | Loc: {c['campus_location']} | Status: {c['status']} | Photo: {c['photo_filename']}")

conn.close()
