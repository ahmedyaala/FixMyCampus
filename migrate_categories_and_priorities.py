import sqlite3
import os
from classifier import classify_complaint, OLD_CATEGORY_MAP, CATEGORIES

DATABASE = os.path.join(os.path.dirname(__file__), 'fixmycampus.db')

conn = sqlite3.connect(DATABASE)
conn.row_factory = sqlite3.Row
cursor = conn.cursor()

# 1. Total records before migration
total_before = cursor.execute("SELECT COUNT(*) FROM complaints").fetchone()[0]
print(f"Total complaints before normalization: {total_before}")

# 2. Update categories and priorities for all existing records
cursor.execute("SELECT id, tracking_id, issue_title, issue_description, issue_category, campus_location, priority FROM complaints ORDER BY id ASC")
rows = cursor.fetchall()

updated_count = 0
for row in rows:
    cid = row["id"]
    curr_cat = row["issue_category"]
    title = row["issue_title"] or ""
    desc = row["issue_description"] or ""
    loc = row["campus_location"] or ""
    
    # Map old category if needed
    normalized_cat = curr_cat
    if curr_cat in OLD_CATEGORY_MAP:
        normalized_cat = OLD_CATEGORY_MAP[curr_cat]
    elif curr_cat not in CATEGORIES:
        # Fallback to AI prediction or civil
        res = classify_complaint(title, desc, location=loc)
        normalized_cat = res["category"]
        
    # Recalculate priority based on safety risk, title, description, location
    ai_result = classify_complaint(title, desc, declared_category=normalized_cat, location=loc)
    computed_priority = ai_result["priority"]
    predicted_cat = ai_result["category"]
    suggested_dept = ai_result["department"]
    
    cursor.execute("""
        UPDATE complaints
        SET issue_category = ?,
            predicted_category = ?,
            suggested_department = ?,
            priority = ?
        WHERE id = ?
    """, (normalized_cat, predicted_cat, suggested_dept, computed_priority, cid))
    updated_count += 1

conn.commit()

# 3. Verify total records after migration
total_after = cursor.execute("SELECT COUNT(*) FROM complaints").fetchone()[0]
assert total_before == total_after, f"Data count mismatch! Before: {total_before}, After: {total_after}"
print(f"[PASS] All {total_after} complaints preserved without loss.")

# 4. Show distribution of categories and priorities
print("\n--- STANDARDIZED CATEGORIES IN SQLITE ---")
cat_dist = cursor.execute("SELECT issue_category, COUNT(*) FROM complaints GROUP BY issue_category ORDER BY COUNT(*) DESC").fetchall()
for cat, count in cat_dist:
    print(f"  {cat}: {count}")

print("\n--- STANDARDIZED PRIORITIES IN SQLITE ---")
prio_dist = cursor.execute("SELECT priority, COUNT(*) FROM complaints GROUP BY priority ORDER BY COUNT(*) DESC").fetchall()
for prio, count in prio_dist:
    print(f"  {prio}: {count}")

conn.close()
