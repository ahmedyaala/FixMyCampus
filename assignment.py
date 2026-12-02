"""
FixMyCampus - Staff Matching & Work Order Assignment Engine
------------------------------------------------------------
Matches campus maintenance complaints to qualified staff based on:
1. Department alignment
2. Skill keyword matching
3. Real-time availability ('Available', 'Busy', 'On Leave')
4. Workload balancing (minimizing active concurrent tickets)

If no suitable staff member is found or available, the complaint is
automatically routed to the Unassigned Admin Queue.
"""

import sqlite3
import re
from typing import Optional, Tuple, Dict, Any, List


def get_target_department_id(cursor, complaint: sqlite3.Row) -> Optional[int]:
    """Resolves target department ID from existing assignments or suggested category."""
    if complaint["assigned_department_id"]:
        return complaint["assigned_department_id"]

    suggested_dept = complaint["suggested_department"]
    if suggested_dept:
        cursor.execute("SELECT id FROM departments WHERE name = ?", (suggested_dept,))
        row = cursor.fetchone()
        if row:
            return row["id"]

    # Fallback to category name matching
    category = complaint["predicted_category"] or complaint["issue_category"]
    from classifier import CATEGORY_DEPARTMENT_MAP
    dept_name = CATEGORY_DEPARTMENT_MAP.get(category)
    if dept_name:
        cursor.execute("SELECT id FROM departments WHERE name = ?", (dept_name,))
        row = cursor.fetchone()
        if row:
            return row["id"]

    # Fallback to first department
    cursor.execute("SELECT id FROM departments LIMIT 1")
    first = cursor.fetchone()
    return first["id"] if first else None


CRITICAL_SAFETY_TERMS = {
    "fire", "flame", "smoke", "burning", "spark", "sparking", "short circuit",
    "shock", "electric shock", "electrocution", "exposed", "live wire",
    "high voltage", "wiring", "breaker", "gas leak", "chemical", "toxic",
    "collapse", "structural", "emergency", "security", "cctv", "hazard"
}


def match_and_assign_staff(complaint_id: int, conn: sqlite3.Connection) -> Tuple[bool, str, Optional[int]]:
    """
    Intelligently matches a complaint to the best available staff member,
    prioritizing complaint priority first, then department, skill match,
    real-time availability, and current active workload.
    Critical safety issues are never assigned to unqualified staff.
    Returns (success_bool, message, assigned_staff_id).
    """
    cursor = conn.cursor()

    cursor.execute("SELECT * FROM complaints WHERE id = ?", (complaint_id,))
    complaint = cursor.fetchone()
    if not complaint:
        return False, f"Complaint #{complaint_id} not found.", None

    priority = (complaint["priority"] or "Medium").strip()
    dept_id = get_target_department_id(cursor, complaint)
    if not dept_id:
        cursor.execute("""
            UPDATE complaints
            SET assignment_status = 'Unassigned', assigned_staff_id = NULL
            WHERE id = ?
        """, (complaint_id,))
        conn.commit()
        return False, "No valid department found. Complaint routed to unassigned queue.", None

    # Query active and available staff in the target department
    cursor.execute("""
        SELECT * FROM staff
        WHERE department_id = ? AND availability = 'Available' AND active = 1
    """, (dept_id,))
    candidates = cursor.fetchall()

    if not candidates:
        cursor.execute("""
            UPDATE complaints
            SET assigned_department_id = ?, assignment_status = 'Unassigned', assigned_staff_id = NULL
            WHERE id = ?
        """, (dept_id, complaint_id))
        conn.commit()
        return False, "No available staff in target department. Complaint placed in unassigned queue.", None

    complaint_text = f"{complaint['issue_title']} {complaint['issue_description']} {complaint['campus_location']}".lower()
    is_critical_safety = priority == "Critical" and any(term in complaint_text for term in CRITICAL_SAFETY_TERMS)

    scored_candidates: List[Tuple[float, int, sqlite3.Row]] = []
    for staff in candidates:
        # 1. Skill overlap score
        skills_str = staff["skills"] or ""
        skill_tokens = [s.strip().lower() for s in skills_str.split(",") if s.strip()]
        skill_matches = 0
        for skill in skill_tokens:
            if skill in complaint_text:
                skill_matches += 1
        skill_score = skill_matches * 15.0

        # Safety qualification gate: never assign Critical safety issues to completely unqualified staff
        # (staff with zero relevant skill tokens when safety terms are present)
        if is_critical_safety and skill_matches == 0:
            continue

        # 2. Current active workload (count unresolved complaints, weighting Critical/High)
        cursor.execute("""
            SELECT COUNT(*) FROM complaints
            WHERE assigned_staff_id = ? AND status != 'Resolved'
        """, (staff["id"],))
        active_tickets = cursor.fetchone()[0]

        # Priority-based weighting: Critical prioritizes skill expertise first,
        # while Medium/Low emphasize balanced workload distribution.
        workload_penalty = 3.0 if priority == "Critical" else (4.5 if priority == "High" else 7.0)
        total_score = skill_score - (active_tickets * workload_penalty)
        scored_candidates.append((total_score, -active_tickets, staff))

    if not scored_candidates:
        cursor.execute("""
            UPDATE complaints
            SET assigned_department_id = ?, assignment_status = 'Unassigned', assigned_staff_id = NULL
            WHERE id = ?
        """, (dept_id, complaint_id))
        conn.commit()
        return False, "No qualified safety staff available for Critical issue. Escalated to Unassigned Queue.", None

    # Pick the best scoring candidate (highest match score, fewest active tickets)
    scored_candidates.sort(key=lambda x: (x[0], x[1]), reverse=True)
    _, _, selected_staff = scored_candidates[0]

    # Assign staff and department
    cursor.execute("""
        UPDATE complaints
        SET assigned_staff_id = ?,
            assigned_department_id = ?,
            assignment_status = 'Assigned'
        WHERE id = ?
    """, (selected_staff["id"], dept_id, complaint_id))
    conn.commit()

    return True, f"[{priority} Priority] Matched and assigned to {selected_staff['name']} ({selected_staff['email']}).", selected_staff["id"]


def assign_priority_queue(conn: sqlite3.Connection) -> Dict[str, Any]:
    """
    Processes unassigned complaints in strict priority order:
    Critical -> High -> Medium -> Low, then oldest first within same priority.
    """
    cursor = conn.cursor()
    rows = cursor.execute("""
        SELECT id, tracking_id, priority
        FROM complaints
        WHERE assignment_status = 'Unassigned' AND status != 'Resolved'
        ORDER BY
            CASE priority
                WHEN 'Critical' THEN 1
                WHEN 'High' THEN 2
                WHEN 'Medium' THEN 3
                WHEN 'Low' THEN 4
                ELSE 5
            END ASC,
            id ASC
    """).fetchall()

    assigned_count = 0
    results = []
    for row in rows:
        ok, msg, staff_id = match_and_assign_staff(row["id"], conn)
        if ok:
            assigned_count += 1
            results.append({"tracking_id": row["tracking_id"], "priority": row["priority"], "message": msg})
    return {"processed": len(rows), "assigned": assigned_count, "details": results}


def manual_assign_staff(complaint_id: int, staff_id: int, conn: sqlite3.Connection) -> Tuple[bool, str]:
    """Manually assigns a complaint to a specific staff member."""
    cursor = conn.cursor()

    cursor.execute("SELECT * FROM staff WHERE id = ? AND active = 1", (staff_id,))
    staff = cursor.fetchone()
    if not staff:
        return False, "Selected staff member does not exist or is inactive."

    cursor.execute("""
        UPDATE complaints
        SET assigned_staff_id = ?,
            assigned_department_id = ?,
            assignment_status = 'Assigned'
        WHERE id = ?
    """, (staff["id"], staff["department_id"], complaint_id))
    conn.commit()

    return True, f"Complaint assigned to {staff['name']}."


def unassign_complaint(complaint_id: int, conn: sqlite3.Connection) -> Tuple[bool, str]:
    """Unassigns any staff from a complaint, moving it back to the unassigned queue."""
    cursor = conn.cursor()
    cursor.execute("""
        UPDATE complaints
        SET assigned_staff_id = NULL,
            assignment_status = 'Unassigned'
        WHERE id = ?
    """, (complaint_id,))
    conn.commit()
    return True, "Complaint unassigned and moved to triage queue."
