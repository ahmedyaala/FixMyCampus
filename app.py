import csv
import hmac
import io
import math
import os
import secrets
import shutil
import sqlite3
import tempfile
import time
import uuid
from collections import defaultdict, deque
from datetime import datetime
from functools import wraps
from urllib.parse import urlparse
from flask import Flask, render_template, request, redirect, url_for, session, flash, jsonify, send_from_directory
from werkzeug.utils import secure_filename
from werkzeug.security import generate_password_hash, check_password_hash
from classifier import (
    CATEGORIES as SMART_CATEGORIES,
    classify_complaint,
    classify_with_safety_fallback,
    CATEGORY_DEPARTMENT_MAP,
    OLD_CATEGORY_MAP
)
from complaint_classifier import classify_complaint_category
from priority_classifier import classify_priority_with_safety_fallback
from duplicate_detector import find_duplicate_complaints
from assignment import (
    match_and_assign_staff,
    manual_assign_staff,
    unassign_complaint,
    assign_priority_queue
)

# Create the Flask application instance
app = Flask(__name__)

# Configure session secret key strictly from the SECRET_KEY environment variable
_secret_key = os.environ.get("SECRET_KEY", "").strip()
if not _secret_key:
    raise RuntimeError(
        "SECRET_KEY environment variable is required. "
        "Set SECRET_KEY before starting FixMyCampus."
    )
app.config["SECRET_KEY"] = _secret_key
app.config.setdefault("SESSION_COOKIE_HTTPONLY", True)
app.config.setdefault("SESSION_COOKIE_SAMESITE", "Lax")
if app.config.get("MAX_CONTENT_LENGTH") is None:
    app.config["MAX_CONTENT_LENGTH"] = 16 * 1024 * 1024

# Detect Vercel serverless runtime where app.root_path (/var/task) is read-only and /tmp is writable
IS_VERCEL = bool(os.environ.get("VERCEL") or os.environ.get("VERCEL_ENV"))
_TMP_ROOT = "/tmp" if os.name != "nt" else tempfile.gettempdir()
_DATA_ROOT = os.path.join(_TMP_ROOT, "fixmycampus_data") if IS_VERCEL else app.root_path

# Configure upload folder for complaint photos
UPLOAD_FOLDER = os.environ.get(
    "UPLOAD_FOLDER",
    os.path.join(_DATA_ROOT, 'uploads') if IS_VERCEL else os.path.join(app.root_path, 'static', 'uploads')
)
os.makedirs(UPLOAD_FOLDER, exist_ok=True)
app.config['UPLOAD_FOLDER'] = UPLOAD_FOLDER

# Configure SQLite database path (uses writable /tmp on Vercel serverless)
DATABASE = os.environ.get("DATABASE_PATH", os.path.join(_DATA_ROOT, 'fixmycampus.db'))
_db_dir = os.path.dirname(DATABASE)
if _db_dir:
    os.makedirs(_db_dir, exist_ok=True)
if IS_VERCEL and not os.path.exists(DATABASE):
    _bundled_db = os.path.join(app.root_path, 'fixmycampus.db')
    if os.path.isfile(_bundled_db):
        shutil.copy2(_bundled_db, DATABASE)

# Allowed image extensions for photo uploads
ALLOWED_EXTENSIONS = {'png', 'jpg', 'jpeg', 'gif', 'webp'}

# Private storage & validation rules for staff repair expense receipts (outside static/ for access control)
RECEIPT_FOLDER = os.environ.get("RECEIPT_FOLDER", os.path.join(_DATA_ROOT, 'private_uploads', 'receipts'))
os.makedirs(RECEIPT_FOLDER, exist_ok=True)
ALLOWED_RECEIPT_EXTENSIONS = {'png', 'jpg', 'jpeg', 'gif', 'webp', 'pdf'}
MAX_RECEIPT_BYTES = 5 * 1024 * 1024  # 5 MB max file size
EXPENSE_CATEGORIES = ['Materials', 'Labour', 'Transport', 'Other']

# Private storage & validation rules for grievance evidence (outside static/ for strict access control)
EVIDENCE_FOLDER = os.environ.get("EVIDENCE_FOLDER", os.path.join(_DATA_ROOT, 'private_uploads', 'grievance_evidence'))
os.makedirs(EVIDENCE_FOLDER, exist_ok=True)
ALLOWED_EVIDENCE_EXTENSIONS = {'png', 'jpg', 'jpeg', 'gif', 'webp', 'pdf'}
MAX_EVIDENCE_BYTES = 5 * 1024 * 1024  # 5 MB max evidence upload size

STUDENT_GRIEVANCE_CATEGORIES = [
    "Harassment",
    "Discrimination",
    "Unfair grading or treatment",
    "Misuse of authority",
    "Other conduct-related issues",
]
STAFF_GRIEVANCE_CATEGORIES = [
    "Academic Dishonesty / Misconduct",
    "Harassment / Bullying",
    "Disruptive Classroom Conduct",
    "Property Vandalism / Tampering",
    "Safety / Code Violation",
    "Other Student Conduct Issue",
]
ALL_GRIEVANCE_CATEGORIES = STUDENT_GRIEVANCE_CATEGORIES + STAFF_GRIEVANCE_CATEGORIES
GRIEVANCE_STATUSES = ['Submitted', 'Under Review', 'Investigation', 'Resolved', 'Rejected']

# In-memory rate limiters keyed strictly without logging or storing anonymous IP addresses / PII
_PIN_ATTEMPT_WINDOW_SEC = 600
_MAX_PIN_ATTEMPTS_PER_WINDOW = 5
_pin_attempt_buckets = defaultdict(deque)

_ANON_SUBMIT_WINDOW_SEC = 600
_MAX_ANON_SUBMISSIONS_PER_WINDOW = 25
_anon_submit_timestamps = deque()

# Official 8 Smart Campus Issue Categories
VALID_CATEGORIES = SMART_CATEGORIES

# For backward compatibility with legacy automated tests and historical records
ALL_ACCEPTED_CATEGORIES = set(VALID_CATEGORIES) | {
    'Electricity', 'Water', 'Cleanliness', 'Furniture', 'Infrastructure', 'Other'
}

# Standard campus departments matching the 8 operational categories
DEFAULT_DEPARTMENTS = [
    ("Electrical Maintenance", "ELEC", "Handles electrical repairs, wiring, lighting, fans, AC units, and generators."),
    ("Plumbing & Water Supply", "PLUMB", "Handles water supply, pipe leaks, taps, drainage, washrooms, and drinking water."),
    ("Civil & Estate Works", "CIVIL", "Maintains building structures, walls, masonry, doors, windows, and campus furniture."),
    ("IT Services & Network Admin", "IT", "Manages campus Wi-Fi, LAN connectivity, computing labs, audio/video systems, and projectors."),
    ("Housekeeping & Sanitation", "HOUSE", "Oversees campus hygiene, garbage collection, pest control, and cleanliness."),
    ("Academic Affairs", "ACAD", "Coordinates lecture hall facilities, classroom issues, schedules, and exam logistics."),
    ("Library & Lab Management", "LIBLAB", "Manages library resources, reading rooms, laboratory apparatus, and research facilities."),
    ("Campus Security & Safety", "SEC", "Oversees campus security, surveillance systems, fire equipment, and emergency response.")
]

# Valid complaint status lifecycle states
VALID_STATUSES = [
    'Pending',
    'In Progress',
    'Resolved'
]

# Valid complaint priority levels
VALID_PRIORITIES = [
    'Critical',
    'High',
    'Medium',
    'Low'
]


def get_db_connection():
    """
    Creates and returns a connection to the SQLite database.
    row_factory = sqlite3.Row allows accessing columns by name (like a dictionary).
    """
    conn = sqlite3.connect(DATABASE, timeout=15)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def _safe_next_url(next_url, fallback_url):
    """Allow only relative in-app paths for post-login redirects."""
    if not next_url:
        return fallback_url
    candidate = str(next_url).strip()
    if not candidate.startswith("/") or candidate.startswith("//") or "\\" in candidate:
        return fallback_url
    parsed = urlparse(candidate)
    if parsed.scheme or parsed.netloc:
        return fallback_url
    return candidate


def init_db():
    """
    Initializes the SQLite database and ensures all required tables
    and columns exist without deleting or altering existing complaint records.
    """
    conn = get_db_connection()
    cursor = conn.cursor()

    # 1. Ensure complaints table exists
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS complaints (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            tracking_id TEXT UNIQUE NOT NULL,
            student_name TEXT NOT NULL,
            student_email TEXT NOT NULL,
            issue_title TEXT NOT NULL,
            issue_description TEXT NOT NULL,
            issue_category TEXT NOT NULL,
            campus_location TEXT NOT NULL,
            photo_filename TEXT,
            submitted_at TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'Pending'
        )
    """)

    # 2. Add extended maintenance, AI, and assignment columns if not already present
    cursor.execute("PRAGMA table_info(complaints)")
    existing_columns = [col[1] for col in cursor.fetchall()]

    new_complaints_columns = [
        ("admin_remarks", "TEXT DEFAULT ''"),
        ("updated_at", "TEXT DEFAULT ''"),
        ("predicted_category", "TEXT DEFAULT ''"),
        ("suggested_department", "TEXT DEFAULT ''"),
        ("priority", "TEXT DEFAULT 'Medium'"),
        ("ai_confidence", "REAL DEFAULT 0.0"),
        ("ai_review_status", "TEXT DEFAULT 'Auto-Classified'"),
        ("ai_classification_reason", "TEXT DEFAULT ''"),
        ("ai_matched_keywords", "TEXT DEFAULT ''"),
        ("assigned_staff_id", "INTEGER"),
        ("assigned_department_id", "INTEGER"),
        ("assignment_status", "TEXT DEFAULT 'Unassigned'"),
        ("work_progress", "INTEGER DEFAULT 0"),
        ("priority_source", "TEXT DEFAULT 'AI Classifier'"),
        ("priority_reason", "TEXT DEFAULT ''"),
        ("student_id", "INTEGER"),
        ("work_accepted", "INTEGER DEFAULT 0"),
        ("accepted_at", "TEXT DEFAULT ''"),
        ("accepted_by_staff_id", "INTEGER"),
        ("accepted_by_staff_name", "TEXT DEFAULT ''"),
        ("completion_remarks", "TEXT DEFAULT ''"),
        ("completion_photo_filename", "TEXT DEFAULT ''"),
        ("inspection_status", "TEXT DEFAULT 'Not Submitted'"),
        ("inspection_remarks", "TEXT DEFAULT ''"),
        ("inspected_by", "TEXT DEFAULT ''"),
        ("inspected_at", "TEXT DEFAULT ''"),
        ("rework_count", "INTEGER DEFAULT 0"),
        ("is_duplicate", "INTEGER DEFAULT 0"),
        ("duplicate_of_id", "INTEGER"),
        ("duplicate_score", "REAL DEFAULT 0.0"),
        ("potential_duplicate_of_id", "INTEGER"),
        ("duplicate_review_status", "TEXT DEFAULT 'None'")
    ]

    for col_name, col_type in new_complaints_columns:
        if col_name not in existing_columns:
            cursor.execute(f"ALTER TABLE complaints ADD COLUMN {col_name} {col_type}")

    # 2b. Create 'priority_audit_logs' table for admin priority oversight & audit trail
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS priority_audit_logs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            complaint_id INTEGER NOT NULL REFERENCES complaints(id),
            tracking_id TEXT NOT NULL,
            previous_priority TEXT NOT NULL,
            new_priority TEXT NOT NULL,
            admin_username TEXT NOT NULL,
            change_reason TEXT NOT NULL,
            changed_at TEXT NOT NULL
        )
    """)

    # 3. Create 'admins' table for secure authentication
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS admins (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            username TEXT UNIQUE NOT NULL,
            password_hash TEXT NOT NULL,
            created_at TEXT NOT NULL
        )
    """)

    # 4. Seed default administrator account if none exists
    cursor.execute("SELECT COUNT(*) FROM admins")
    admin_count = cursor.fetchone()[0]
    if admin_count == 0:
        default_hash = generate_password_hash("admin123")
        cursor.execute(
            "INSERT INTO admins (username, password_hash, created_at) VALUES (?, ?, ?)",
            ("admin", default_hash, datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
        )

    # 5. Create 'departments' table
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS departments (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT UNIQUE NOT NULL,
            code TEXT UNIQUE NOT NULL,
            description TEXT DEFAULT '',
            created_at TEXT NOT NULL
        )
    """)

    # Seed standard campus departments if empty
    cursor.execute("SELECT COUNT(*) FROM departments")
    if cursor.fetchone()[0] == 0:
        now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        for name, code, desc in DEFAULT_DEPARTMENTS:
            cursor.execute(
                "INSERT INTO departments (name, code, description, created_at) VALUES (?, ?, ?, ?)",
                (name, code, desc, now_str)
            )

    # 6. Create 'staff' table (starts with 0 dummy staff as required)
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS staff (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            email TEXT UNIQUE NOT NULL,
            phone TEXT DEFAULT '',
            department_id INTEGER NOT NULL REFERENCES departments(id),
            skills TEXT DEFAULT '',
            availability TEXT NOT NULL DEFAULT 'Available',
            active INTEGER NOT NULL DEFAULT 1,
            created_at TEXT NOT NULL
        )
    """)

    # 6b. Safely add staff login columns (staff_code, password_hash) if missing
    cursor.execute("PRAGMA table_info(staff)")
    existing_staff_cols = [col[1] for col in cursor.fetchall()]
    for col_name, col_type in [
        ("staff_code", "TEXT DEFAULT ''"),
        ("password_hash", "TEXT DEFAULT ''")
    ]:
        if col_name not in existing_staff_cols:
            cursor.execute(f"ALTER TABLE staff ADD COLUMN {col_name} {col_type}")

    # Backfill empty staff_code values safely without modifying existing codes
    empty_staff_codes = cursor.execute(
        "SELECT id FROM staff WHERE staff_code IS NULL OR TRIM(staff_code) = ''"
    ).fetchall()
    for s_row in empty_staff_codes:
        cursor.execute(
            "UPDATE staff SET staff_code = ? WHERE id = ?",
            (f"STF-{s_row[0]:03d}", s_row[0])
        )

    # 7. Create 'students' table (starts with 0 fake students; Admin creates student accounts)
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS students (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            college_id TEXT UNIQUE NOT NULL,
            name TEXT NOT NULL,
            email TEXT UNIQUE NOT NULL,
            department TEXT DEFAULT '',
            password_hash TEXT NOT NULL,
            active INTEGER NOT NULL DEFAULT 1,
            created_at TEXT NOT NULL
        )
    """)

    # 8. Phase 3: Create 'repair_expenses' table for repair expense & payment approval tracking
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS repair_expenses (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            complaint_id INTEGER NOT NULL,
            staff_id INTEGER NOT NULL,
            item_description TEXT NOT NULL,
            expense_category TEXT NOT NULL CHECK (expense_category IN ('Materials', 'Labour', 'Transport', 'Other')),
            quantity REAL NOT NULL CHECK (quantity > 0),
            unit_cost REAL NOT NULL CHECK (unit_cost > 0),
            total_amount REAL NOT NULL CHECK (total_amount > 0),
            vendor_name TEXT DEFAULT '',
            receipt_filename TEXT DEFAULT NULL,
            approval_status TEXT NOT NULL DEFAULT 'Pending' CHECK (approval_status IN ('Pending', 'Approved', 'Rejected')),
            payment_status TEXT NOT NULL DEFAULT 'Unpaid' CHECK (payment_status IN ('Unpaid', 'Paid')),
            submitted_at TEXT NOT NULL,
            reviewed_by TEXT DEFAULT NULL,
            reviewed_at TEXT DEFAULT NULL,
            review_remarks TEXT DEFAULT '',
            paid_at TEXT DEFAULT NULL,
            FOREIGN KEY (complaint_id) REFERENCES complaints(id) ON DELETE CASCADE,
            FOREIGN KEY (staff_id) REFERENCES staff(id) ON DELETE CASCADE
        )
    """)
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_repair_expenses_complaint ON repair_expenses(complaint_id)")
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_repair_expenses_staff ON repair_expenses(staff_id)")

    # 9. Phase 4: Dual Campus Conduct & Grievance tables (strictly separated from maintenance complaints)
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS grievances (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            tracking_code TEXT UNIQUE NOT NULL,
            reporter_role TEXT NOT NULL CHECK (reporter_role IN ('student', 'staff')),
            reporting_mode TEXT NOT NULL CHECK (reporting_mode IN ('Anonymous', 'Confidential', 'Staff Report')),
            reporter_student_id INTEGER DEFAULT NULL,
            reporter_staff_id INTEGER DEFAULT NULL,
            accused_person_type TEXT NOT NULL DEFAULT 'Faculty / Staff',
            accused_person_id INTEGER DEFAULT NULL,
            accused_person_name TEXT DEFAULT '',
            grievance_category TEXT NOT NULL,
            incident_date TEXT NOT NULL,
            location TEXT NOT NULL,
            description TEXT NOT NULL,
            evidence_filename TEXT DEFAULT NULL,
            status TEXT NOT NULL DEFAULT 'Submitted' CHECK (status IN ('Submitted', 'Under Review', 'Investigation', 'Resolved', 'Rejected')),
            admin_remarks TEXT DEFAULT '',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            resolved_by TEXT DEFAULT NULL,
            resolved_at TEXT DEFAULT NULL,
            recovery_pin_hash TEXT DEFAULT NULL,
            FOREIGN KEY (reporter_student_id) REFERENCES students(id) ON DELETE SET NULL,
            FOREIGN KEY (reporter_staff_id) REFERENCES staff(id) ON DELETE SET NULL
        )
    """)
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS grievance_updates (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            grievance_id INTEGER NOT NULL,
            updated_by TEXT NOT NULL,
            update_type TEXT NOT NULL,
            remarks TEXT DEFAULT '',
            created_at TEXT NOT NULL,
            FOREIGN KEY (grievance_id) REFERENCES grievances(id) ON DELETE CASCADE
        )
    """)
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_grievances_tracking ON grievances(tracking_code)")
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_grievances_status ON grievances(status)")
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_grievance_updates_gid ON grievance_updates(grievance_id)")

    # 10. Phase 5: Unified Notifications & Activity History tables
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS notifications (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            recipient_role TEXT NOT NULL CHECK (recipient_role IN ('student', 'staff', 'admin')),
            recipient_id INTEGER DEFAULT NULL,
            title TEXT NOT NULL,
            message TEXT NOT NULL,
            notification_type TEXT NOT NULL DEFAULT 'info',
            related_type TEXT DEFAULT '',
            related_id INTEGER DEFAULT NULL,
            is_read INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL
        )
    """)
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_notifications_recipient ON notifications(recipient_role, recipient_id, is_read)")

    cursor.execute("""
        CREATE TABLE IF NOT EXISTS activity_logs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            actor_role TEXT NOT NULL,
            actor_id INTEGER DEFAULT NULL,
            action TEXT NOT NULL,
            description TEXT NOT NULL,
            related_type TEXT DEFAULT '',
            related_id INTEGER DEFAULT NULL,
            created_at TEXT NOT NULL
        )
    """)
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_activity_logs_created ON activity_logs(id DESC)")

    conn.commit()
    conn.close()


# Initialize database and tables on startup
init_db()


def create_notification(conn, recipient_role, recipient_id, title, message, notification_type="info", related_type="", related_id=None):
    """Inserts a targeted role/account notification safely using parameterized SQL."""
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M")
    conn.execute("""
        INSERT INTO notifications (
            recipient_role, recipient_id, title, message,
            notification_type, related_type, related_id, is_read, created_at
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, 0, ?)
    """, (
        recipient_role,
        recipient_id,
        str(title)[:150],
        str(message)[:500],
        str(notification_type)[:40],
        str(related_type)[:50],
        related_id,
        now_str,
    ))


def log_activity(conn, actor_role, actor_id, action, description, related_type="", related_id=None):
    """Records auditable system actions while keeping anonymous/sensitive PII excluded."""
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M")
    conn.execute("""
        INSERT INTO activity_logs (
            actor_role, actor_id, action, description, related_type, related_id, created_at
        )
        VALUES (?, ?, ?, ?, ?, ?, ?)
    """, (
        str(actor_role)[:40],
        actor_id,
        str(action)[:120],
        str(description)[:500],
        str(related_type)[:50],
        related_id,
        now_str,
    ))


def _sanitize_csv_cell(value):
    """Prevents spreadsheet CSV formula injection by prefixing leading dangerous characters with a single quote."""
    if value is None:
        return ""
    if isinstance(value, (int, float)):
        return value
    text = str(value)
    if text and text[0] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + text
    return text


def _parse_campus_timestamp(ts_str):
    """Parses stored FixMyCampus timestamps (pretty 12-hour or ISO format) into datetime objects."""
    if not ts_str:
        return None
    clean = str(ts_str).strip()
    for fmt in ("%B %d, %Y at %I:%M %p", "%Y-%m-%d %H:%M", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d"):
        try:
            return datetime.strptime(clean, fmt)
        except ValueError:
            continue
    return None


def _get_current_notification_actor():
    """Returns (recipient_role, recipient_id) strictly matching the authenticated session, or (None, None)."""
    if session.get("admin_logged_in") and session.get("user_role") in (None, "admin"):
        return "admin", None
    if session.get("staff_logged_in") and session.get("user_role") == "staff" and session.get("staff_id"):
        return "staff", session.get("staff_id")
    if session.get("student_logged_in") and session.get("user_role") == "student" and session.get("student_id"):
        return "student", session.get("student_id")
    return None, None


@app.context_processor
def inject_notification_count():
    """Provides unread notification count for Student, Staff, and Admin navigation bars."""
    role, uid = _get_current_notification_actor()
    if not role:
        return {"unread_notifications_count": 0}
    try:
        conn = get_db_connection()
        if role == "admin":
            count = conn.execute(
                "SELECT COUNT(*) FROM notifications WHERE recipient_role = 'admin' AND is_read = 0"
            ).fetchone()[0]
        else:
            count = conn.execute(
                "SELECT COUNT(*) FROM notifications WHERE recipient_role = ? AND recipient_id = ? AND is_read = 0",
                (role, uid),
            ).fetchone()[0]
        conn.close()
        return {"unread_notifications_count": count}
    except sqlite3.Error:
        return {"unread_notifications_count": 0}


def generate_csrf_token():
    """Generates or returns a per-session cryptographically random CSRF token."""
    token = session.get("_csrf_token")
    if not token:
        token = secrets.token_urlsafe(32)
        session["_csrf_token"] = token
    return token


app.jinja_env.globals["csrf_token"] = generate_csrf_token


@app.before_request
def verify_csrf_token():
    """Enforces session-based CSRF validation on every state-changing request across all portals."""
    if request.method not in ("POST", "PUT", "PATCH", "DELETE"):
        return None

    session_token = session.get("_csrf_token")
    submitted_token = (
        request.form.get("csrf_token")
        or request.headers.get("X-CSRFToken")
        or request.headers.get("X-CSRF-Token")
    )
    if not submitted_token and request.is_json:
        json_body = request.get_json(silent=True)
        if isinstance(json_body, dict):
            submitted_token = json_body.get("csrf_token")

    if not session_token or not submitted_token or not hmac.compare_digest(str(session_token), str(submitted_token)):
        is_ajax = request.headers.get("X-Requested-With") == "XMLHttpRequest" or request.is_json
        if is_ajax:
            return jsonify({"success": False, "error": "Missing or invalid CSRF security token."}), 403
        current_role = (session.get("user_role") or "Visitor").title()
        return render_template(
            "access_denied.html",
            required_role="Valid Security Token (CSRF Check)",
            current_role=current_role,
            custom_message="Missing or invalid CSRF security token. Please refresh the page and submit the form again.",
        ), 403
    return None


@app.before_request
def enforce_student_password_change():
    """Redirects students who are still on their initial USN password to set a personal password."""
    if (
        session.get("user_role") == "student"
        and session.get("student_logged_in")
        and session.get("force_password_change")
    ):
        if request.endpoint not in {"student_change_password", "student_logout", "static", "serve_uploaded_photo"}:
            return redirect(url_for("student_change_password"))
    return None


def clear_auth_session():
    """Clears all role authentication session variables safely."""
    for key in [
        "user_role",
        "admin_logged_in", "admin_username",
        "student_logged_in", "student_id", "student_name", "student_email", "student_college_id", "student_department",
        "force_password_change",
        "staff_logged_in", "staff_id", "staff_name", "staff_email", "staff_code", "staff_department_id"
    ]:
        session.pop(key, None)


def admin_required(f):
    """Decorator that protects admin routes against unauthorized or cross-role access."""
    @wraps(f)
    def decorated_function(*args, **kwargs):
        if session.get("admin_logged_in") and session.get("user_role") in (None, "admin"):
            session["user_role"] = "admin"
            return f(*args, **kwargs)
        if session.get("user_role") in ("student", "staff"):
            return render_template(
                "access_denied.html",
                required_role="Administrator",
                current_role=session.get("user_role").title()
            ), 403
        flash("Please sign in to access the Admin Console.", "warning")
        return redirect(url_for("admin_login", next=request.path))
    return decorated_function


def student_required(f):
    """Decorator that protects Student Dashboard routes against unauthorized or cross-role access."""
    @wraps(f)
    def decorated_function(*args, **kwargs):
        if session.get("student_logged_in") and session.get("user_role") == "student":
            return f(*args, **kwargs)
        if session.get("admin_logged_in") or session.get("user_role") in ("admin", "staff"):
            current = "Admin" if session.get("admin_logged_in") or session.get("user_role") == "admin" else "Staff"
            return render_template(
                "access_denied.html",
                required_role="Student",
                current_role=current
            ), 403
        flash("Please sign in with your Student account to access the Student Dashboard.", "warning")
        return redirect(url_for("student_login", next=request.path))
    return decorated_function


def staff_required(f):
    """Decorator that protects Staff Dashboard routes against unauthorized or cross-role access."""
    @wraps(f)
    def decorated_function(*args, **kwargs):
        if session.get("staff_logged_in") and session.get("user_role") == "staff":
            return f(*args, **kwargs)
        if session.get("admin_logged_in") or session.get("user_role") in ("admin", "student"):
            current = "Admin" if session.get("admin_logged_in") or session.get("user_role") == "admin" else "Student"
            return render_template(
                "access_denied.html",
                required_role="Staff",
                current_role=current
            ), 403
        flash("Please sign in with your Staff account to access the Staff Dashboard.", "warning")
        return redirect(url_for("staff_login", next=request.path))
    return decorated_function


def allowed_file(filename):
    """Check if the uploaded file has a permitted image extension."""
    return '.' in filename and filename.rsplit('.', 1)[1].lower() in ALLOWED_EXTENSIONS


def allowed_receipt_file(filename):
    """Check if an uploaded expense receipt has a permitted image or PDF extension."""
    return '.' in filename and filename.rsplit('.', 1)[1].lower() in ALLOWED_RECEIPT_EXTENSIONS


# -------------------------------------------------------------
# Public / Student Routes
# -------------------------------------------------------------

@app.route("/")
def home():
    """Renders the modern FixMyCampus landing page."""
    return render_template("index.html")


@app.route("/privacy")
def privacy_policy():
    """Renders the FixMyCampus Privacy Policy page."""
    return render_template("privacy.html")


@app.route("/terms")
def terms_conditions():
    """Renders the FixMyCampus Terms and Conditions page."""
    return render_template("terms.html")


def _get_recent_complaints_for_duplicate_check(conn, limit: int = 150):
    """Fetches recent open-first complaints for local duplicate comparison."""
    rows = conn.execute("""
        SELECT id, tracking_id, issue_title, issue_description, issue_category,
               predicted_category, campus_location, status, submitted_at
        FROM complaints
        ORDER BY
            CASE WHEN status != 'Resolved' THEN 0 ELSE 1 END ASC,
            id DESC
        LIMIT ?
    """, (limit,)).fetchall()
    return [dict(r) for r in rows]


@app.route("/report/check-duplicate", methods=["POST"])
def report_check_duplicate():
    """
    Pre-submission duplicate check endpoint for Student complaint reporting.
    Returns privacy-safe match summary (never exposing another student's PII).
    """
    if session.get("user_role") == "staff" and session.get("staff_logged_in"):
        return jsonify({"error": "Staff accounts cannot submit student complaints."}), 403

    title = request.form.get("title", "").strip()
    description = request.form.get("description", "").strip()
    category = OLD_CATEGORY_MAP.get(request.form.get("category", "").strip(), request.form.get("category", "").strip())
    location = request.form.get("location", "").strip()

    if not description:
        return jsonify({"is_potential_duplicate": False, "matches": [], "best_match": None})

    conn = get_db_connection()
    recent = _get_recent_complaints_for_duplicate_check(conn)
    conn.close()

    dup_res = find_duplicate_complaints(
        title=title,
        description=description,
        existing_complaints=recent,
        category=category,
        location=location
    )
    safe_matches = []
    for m in dup_res["matches"]:
        safe_matches.append({
            "tracking_id": m["tracking_id"],
            "title": m["title"],
            "category": m["category"],
            "status": m["status"],
            "location": m["location"],
            "similarity_score": m["similarity_score"],
            "similarity_pct": m["similarity_pct"],
            "view_url": url_for("issue_public_status", tracking_id=m["tracking_id"])
        })
    return jsonify({
        "is_potential_duplicate": bool(safe_matches),
        "best_match": safe_matches[0] if safe_matches else None,
        "matches": safe_matches,
        "similarity_threshold": dup_res["similarity_threshold"]
    })


@app.route("/issue-status/<tracking_id>")
def issue_public_status(tracking_id):
    """
    Privacy-safe status summary for a complaint reference (e.g., when cancelling a duplicate submission).
    Never exposes another student's name, email, or student_id.
    """
    conn = get_db_connection()
    row = conn.execute("""
        SELECT c.id, c.tracking_id, c.student_id, c.student_email, c.issue_title,
               c.issue_category, c.campus_location, c.priority, c.status, c.work_progress,
               c.submitted_at, c.suggested_department, c.admin_remarks,
               c.is_duplicate, c.duplicate_of_id,
               d.name AS department_name,
               orig.tracking_id AS duplicate_of_tracking_id
        FROM complaints c
        LEFT JOIN departments d ON c.assigned_department_id = d.id
        LEFT JOIN complaints orig ON c.duplicate_of_id = orig.id
        WHERE LOWER(c.tracking_id) = LOWER(?)
    """, (tracking_id.strip(),)).fetchone()
    conn.close()

    if not row:
        return render_template(
            "access_denied.html",
            required_role="Valid Tracking ID",
            current_role=(session.get("user_role") or "Visitor").title(),
            custom_message=f"No complaint found with Tracking ID '{tracking_id}'."
        ), 404

    issue = dict(row)
    is_owner = (
        session.get("user_role") == "student"
        and (
            issue["student_id"] == session.get("student_id")
            or (issue["student_email"] or "").lower() == (session.get("student_email") or "").lower()
        )
    )
    if session.get("admin_logged_in") or is_owner:
        return redirect(url_for("complaint_details", tracking_id=issue["tracking_id"]))

    return render_template("issue_public_status.html", issue=issue)


def generate_complaint_tracking_id(conn):
    """Generates a unique sequential complaint tracking ID formatted as AITM-YYYY-NNNNN."""
    year_str = datetime.now().strftime("%Y")
    prefix = f"AITM-{year_str}-"
    max_seq = 0
    for row in conn.execute("SELECT tracking_id FROM complaints WHERE tracking_id LIKE ?", (f"{prefix}%",)).fetchall():
        tail = (row["tracking_id"] or "")[len(prefix):]
        if tail.isdigit():
            max_seq = max(max_seq, int(tail))
    max_id_row = conn.execute("SELECT COALESCE(MAX(id), 0) FROM complaints").fetchone()
    max_id = int(max_id_row[0]) if max_id_row else 0
    next_seq = max(max_seq, max_id) + 1
    while True:
        candidate = f"{prefix}{next_seq:05d}"
        if not conn.execute("SELECT 1 FROM complaints WHERE tracking_id = ?", (candidate,)).fetchone():
            return candidate
        next_seq += 1


@app.route("/report", methods=["GET", "POST"])
def report():
    """Handles displaying the issue form (GET) and processing complaint submissions (POST)."""
    # If logged in as staff, redirect to staff dashboard (staff manage assigned repairs, not submit student complaints)
    if session.get("user_role") == "staff" and session.get("staff_logged_in"):
        flash("Please use the Staff Dashboard to manage assigned repairs.", "warning")
        return redirect(url_for("staff_dashboard"))

    logged_student = None
    if session.get("user_role") == "student" and session.get("student_logged_in"):
        logged_student = {
            "id": session.get("student_id"),
            "name": session.get("student_name", ""),
            "email": session.get("student_email", ""),
            "college_id": session.get("student_college_id", "")
        }

    if request.method == "POST":
        # 1. Retrieve data submitted via the form (bind authenticated student identity if logged in)
        if logged_student:
            name = logged_student["name"]
            email = logged_student["email"]
            student_id = logged_student["id"]
        else:
            name = request.form.get("name", "").strip()
            email = request.form.get("email", "").strip()
            student_id = None

        title = request.form.get("title", "").strip()
        category = request.form.get("category", "").strip()
        location = request.form.get("location", "").strip()
        description = request.form.get("description", "").strip()
        photo = request.files.get("photo")

        # 2. Server-side validation of required fields
        errors = []
        if not name:
            errors.append("Student Name is required.")
        if not email or "@" not in email:
            errors.append("A valid Student Email address is required.")
        if not title:
            errors.append("Issue Title is required.")
        if not category or (category not in VALID_CATEGORIES and category not in ALL_ACCEPTED_CATEGORIES):
            errors.append("Please select a valid Issue Category.")
        if not location:
            errors.append("Campus Location is required.")
        if not description:
            errors.append("Issue Description is required.")

        # 3. Handle photo upload securely if provided
        photo_filename = None
        if photo and photo.filename.strip():
            if allowed_file(photo.filename):
                safe_name = secure_filename(photo.filename)
                unique_prefix = uuid.uuid4().hex[:8]
                photo_filename = f"{unique_prefix}_{safe_name}"
                photo_path = os.path.join(app.config['UPLOAD_FOLDER'], photo_filename)
                photo.save(photo_path)
            else:
                errors.append("Photo must be an image file (PNG, JPG, JPEG, GIF, or WEBP).")

        # 4. If any validation failed, re-render form with error messages and entered values
        if errors:
            return render_template(
                "report.html",
                errors=errors,
                form_data=request.form,
                categories=VALID_CATEGORIES,
                logged_student=logged_student
            ), 400

        # 5. Capture the current timestamp and initial status
        submitted_at = datetime.now().strftime("%B %d, %Y at %I:%M %p")
        status = "Pending"

        # Standardize category to official 8 categories if legacy name passed
        standardized_category = OLD_CATEGORY_MAP.get(category, category)

        # 5b. Run local duplicate detection against recent open-first complaints before saving
        conn_dup = get_db_connection()
        recent_for_dup = _get_recent_complaints_for_duplicate_check(conn_dup)
        conn_dup.close()
        dup_check = find_duplicate_complaints(
            title=title,
            description=description,
            existing_complaints=recent_for_dup,
            category=standardized_category,
            location=location
        )
        best_dup = dup_check["best_match"]

        # If submitted via interactive form precheck and a likely duplicate is found without acknowledgment,
        # warn the student and let them choose: Continue submitting OR Cancel and view existing complaint.
        if (
            best_dup
            and request.form.get("ui_duplicate_check") == "1"
            and request.form.get("duplicate_acknowledged") != "1"
        ):
            return render_template(
                "report.html",
                duplicate_warning=best_dup,
                form_data=request.form,
                categories=VALID_CATEGORIES,
                logged_student=logged_student
            )

        potential_duplicate_of_id = best_dup["complaint_id"] if best_dup else None
        duplicate_score = best_dup["similarity_score"] if best_dup else 0.0
        duplicate_review_status = "Potential Duplicate" if best_dup else "None"

        # 6. Evaluate category (complaint_classifier.py) and priority (priority_classifier.py)
        # independently server-side. Priority NEVER overwrites predicted_category, and students
        # cannot select or override complaint priority.
        cat_res = classify_complaint_category(title, description)
        category_for_priority = (
            cat_res["recommended_category"]
            if cat_res["recommended_category"] in VALID_CATEGORIES
            else standardized_category
        )
        prio_res = classify_priority_with_safety_fallback(
            title,
            description,
            category=category_for_priority,
            location=location
        )

        predicted_category = cat_res["recommended_category"]
        if predicted_category in VALID_CATEGORIES:
            suggested_dept = cat_res["suggested_department"] or CATEGORY_DEPARTMENT_MAP.get(standardized_category, "Civil & Estate Works")
        else:
            suggested_dept = CATEGORY_DEPARTMENT_MAP.get(standardized_category, "Civil & Estate Works")

        priority = prio_res["recommended_priority"]
        confidence = cat_res["confidence_score"]
        ai_classification_reason = cat_res["matching_reason"]
        ai_matched_keywords = ", ".join(cat_res["matched_keywords"])
        priority_source = prio_res.get("priority_source", "Priority Classifier")
        priority_reason = prio_res.get("priority_reason", "")

        if (
            cat_res["recommended_category"] == "Needs Admin Review"
            or cat_res["admin_review_required"]
            or prio_res.get("needs_review")
            or prio_res.get("review_status") == "Needs Admin Review"
        ):
            review_status = "Needs Admin Review"
        else:
            review_status = "Auto-Classified"
        work_progress = 15

        # 7. Save complaint permanently into SQLite (original issue_description preserved verbatim)
        conn = get_db_connection()
        cursor = conn.cursor()
        tracking_id = generate_complaint_tracking_id(conn)

        # If submitted anonymously/unauthenticated with an email matching a registered student, link student_id cleanly
        if student_id is None and email:
            matched_student = cursor.execute(
                "SELECT id FROM students WHERE LOWER(email) = LOWER(?)", (email,)
            ).fetchone()
            if matched_student:
                student_id = matched_student["id"]

        # Lookup target department ID
        cursor.execute("SELECT id FROM departments WHERE name = ?", (suggested_dept,))
        dept_row = cursor.fetchone()
        dept_id = dept_row["id"] if dept_row else None

        cursor.execute("""
            INSERT INTO complaints (
                tracking_id,
                student_id,
                student_name,
                student_email,
                issue_title,
                issue_description,
                issue_category,
                campus_location,
                photo_filename,
                submitted_at,
                status,
                admin_remarks,
                predicted_category,
                suggested_department,
                priority,
                ai_confidence,
                ai_review_status,
                ai_classification_reason,
                ai_matched_keywords,
                assigned_department_id,
                assignment_status,
                work_progress,
                priority_source,
                priority_reason,
                is_duplicate,
                duplicate_of_id,
                duplicate_score,
                potential_duplicate_of_id,
                duplicate_review_status
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            tracking_id,
            student_id,
            name,
            email,
            title,
            description,
            standardized_category,
            location,
            photo_filename,
            submitted_at,
            status,
            "",
            predicted_category,
            suggested_dept,
            priority,
            confidence,
            review_status,
            ai_classification_reason,
            ai_matched_keywords,
            dept_id,
            "Unassigned",
            work_progress,
            priority_source,
            priority_reason,
            0,
            None,
            duplicate_score,
            potential_duplicate_of_id,
            duplicate_review_status
        ))
        complaint_id = cursor.lastrowid
        conn.commit()

        # 8. Attempt intelligent staff matching based on department, skills, and availability
        match_success, match_msg, assigned_id = match_and_assign_staff(complaint_id, conn)

        # Phase 5: Log complaint submission, notify Urgent Admins, and notify auto-assigned staff
        log_activity(
            conn,
            "student",
            student_id,
            "Complaint Submitted",
            f"Submitted complaint {tracking_id}: {title} (Priority: {priority})",
            "complaint",
            complaint_id,
        )
        if priority in ("Critical", "High"):
            create_notification(
                conn,
                "admin",
                None,
                f"{priority} Priority Complaint Alert",
                f"{tracking_id}: {title} at {location} requires immediate attention.",
                notification_type="urgent",
                related_type="complaint",
                related_id=complaint_id,
            )
        if assigned_id:
            create_notification(
                conn,
                "staff",
                assigned_id,
                "New Work Assignment",
                f"You were assigned complaint {tracking_id}: {title} ({priority} priority).",
                notification_type="assignment",
                related_type="complaint",
                related_id=complaint_id,
            )
            log_activity(
                conn,
                "system",
                None,
                "Staff Assigned",
                f"Auto-assigned complaint {tracking_id} to staff #{assigned_id}.",
                "complaint",
                complaint_id,
            )
        conn.commit()

        # Refresh complaint record after potential assignment
        cursor.execute("SELECT * FROM complaints WHERE id = ?", (complaint_id,))
        saved_row = cursor.fetchone()
        conn.close()

        # 9. Prepare complaint dictionary to render on the confirmation view
        new_complaint = dict(saved_row)

        # 10. Render confirmation state with the submitted complaint details
        return render_template(
            "report.html",
            success=True,
            complaint=new_complaint,
            categories=VALID_CATEGORIES,
            logged_student=logged_student
        )

    # For GET requests, render the empty report form
    return render_template("report.html", categories=VALID_CATEGORIES, logged_student=logged_student)


@app.route("/student/register", methods=["GET", "POST"])
def student_register():
    """Allows students to self-register an account securely with hashed passwords."""
    import re
    if session.get("user_role") == "student" and session.get("student_logged_in"):
        return redirect(url_for("dashboard"))
    if session.get("admin_logged_in") or session.get("user_role") in ("admin", "staff"):
        current = "Admin" if session.get("admin_logged_in") or session.get("user_role") == "admin" else "Staff"
        return render_template(
            "access_denied.html",
            required_role="Unauthenticated Visitor (Sign out first to register a Student account)",
            current_role=current,
            custom_message="Please log out of your current session before registering a new Student account."
        ), 403

    error = None
    form_data = {}
    if request.method == "POST":
        college_id = request.form.get("college_id", "").strip().upper()
        name = request.form.get("name", "").strip()
        email = request.form.get("email", "").strip().lower()
        department = request.form.get("department", "").strip()
        password = request.form.get("password", "")
        confirm_password = request.form.get("confirm_password")
        form_data = {
            "college_id": college_id,
            "name": name,
            "email": email,
            "department": department
        }

        if not college_id or not re.match(r"^[A-Z0-9_-]{3,30}$", college_id):
            error = "Please enter a valid College ID (3-30 letters/numbers, e.g., 2AB24CI007)."
        elif len(name) < 2:
            error = "Please enter your full name."
        elif not email or not re.match(r"^[^@\s]+@[^@\s]+\.[^@\s]+$", email):
            error = "Please enter a valid student email address."
        elif len(department) < 2:
            error = "Please enter or select your department."
        elif len(password) < 6:
            error = "Password must be at least 6 characters long."
        elif confirm_password is not None and password != confirm_password:
            error = "Passwords do not match. Please re-enter carefully."
        else:
            conn = get_db_connection()
            existing = conn.execute("""
                SELECT id FROM students
                WHERE LOWER(college_id) = LOWER(?) OR LOWER(email) = LOWER(?)
            """, (college_id, email)).fetchone()
            if existing:
                conn.close()
                error = "A student account with this College ID or Email already exists."
            else:
                now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                try:
                    conn.execute("""
                        INSERT INTO students (college_id, name, email, department, password_hash, active, created_at)
                        VALUES (?, ?, ?, ?, ?, 1, ?)
                    """, (college_id, name, email, department, generate_password_hash(password), now_str))
                    conn.commit()
                    conn.close()
                    return redirect(url_for("student_login") + "?registered=1")
                except sqlite3.IntegrityError:
                    conn.close()
                    error = "A student account with this College ID or Email already exists."

        return render_template("student_register.html", error=error, form_data=form_data), 400

    return render_template("student_register.html", error=error, form_data=form_data)


@app.route("/student/login", methods=["GET", "POST"])
def student_login():
    """Handles Student authentication using email or college ID and password."""
    if session.get("user_role") == "student" and session.get("student_logged_in"):
        if session.get("force_password_change"):
            return redirect(url_for("student_change_password"))
        return redirect(url_for("dashboard"))

    error = None
    if request.method == "POST":
        identifier = request.form.get("identifier", "").strip()
        password = request.form.get("password", "")

        if not identifier or not password:
            error = "Please enter your Student Email or College ID and password."
        else:
            conn = get_db_connection()
            candidates = conn.execute("""
                SELECT * FROM students
                WHERE LOWER(email) = LOWER(?)
                   OR LOWER(college_id) = LOWER(?)
                   OR LOWER(TRIM(name)) = LOWER(?)
            """, (identifier, identifier, identifier)).fetchall()
            conn.close()

            def _verify_student_password(row, raw_pw):
                if not raw_pw or not row["password_hash"]:
                    return False
                if check_password_hash(row["password_hash"], raw_pw):
                    return True
                cid = (row["college_id"] or "").strip()
                if cid and raw_pw.strip().upper() == cid.upper() and check_password_hash(row["password_hash"], cid):
                    return True
                return False

            student = next(
                (c for c in candidates if c["active"] == 1 and _verify_student_password(c, password)),
                None,
            )
            inactive_match = next(
                (c for c in candidates if c["active"] != 1 and _verify_student_password(c, password)),
                None,
            )

            if student:
                clear_auth_session()
                session["user_role"] = "student"
                session["student_logged_in"] = True
                session["student_id"] = student["id"]
                session["student_name"] = student["name"]
                session["student_email"] = student["email"]
                session["student_college_id"] = student["college_id"]
                session["student_department"] = student["department"] or ""
                needs_pw_change = bool(student["college_id"]) and check_password_hash(student["password_hash"], student["college_id"])
                session["force_password_change"] = needs_pw_change
                from flask import get_flashed_messages
                get_flashed_messages()
                if needs_pw_change:
                    flash("First login detected: please set a new personal password before accessing your dashboard.", "warning")
                    return redirect(url_for("student_change_password"))
                flash(f"Welcome back, {student['name']}!", "success")
                next_url = _safe_next_url(request.args.get("next"), url_for("dashboard"))
                return redirect(next_url)
            elif inactive_match:
                error = "Your student account is currently inactive. Please contact the Administrator."
            else:
                error = "Invalid Student Name / USN / Email or password. Please try again."

    return render_template("student_login.html", error=error)


@app.route("/student/change-password", methods=["GET", "POST"])
@student_required
def student_change_password():
    """Forces first-time imported students (and allows students) to set a new personal password."""
    student_id = session.get("student_id")
    college_id = (session.get("student_college_id") or "").strip().upper()
    student_name = session.get("student_name", "")
    error = None

    if request.method == "POST":
        new_password = request.form.get("new_password", "")
        confirm_password = request.form.get("confirm_password", "")

        if len(new_password) < 6:
            error = "New password must be at least 6 characters long."
        elif new_password != confirm_password:
            error = "Passwords do not match. Please re-enter carefully."
        elif college_id and new_password.strip().upper() == college_id:
            error = "For security, your new password cannot be the same as your USN / College ID."
        else:
            conn = get_db_connection()
            conn.execute(
                "UPDATE students SET password_hash = ? WHERE id = ?",
                (generate_password_hash(new_password), student_id),
            )
            log_activity(
                conn,
                "student",
                student_id,
                "Student Password Updated",
                f"Student {college_id} updated their password.",
                "student",
                student_id,
            )
            conn.commit()
            conn.close()
            session["force_password_change"] = False
            flash("Password updated successfully! Welcome to FixMyCampus.", "success")
            return redirect(url_for("dashboard"))

        return render_template(
            "student_change_password.html",
            error=error,
            student_name=student_name,
            college_id=college_id,
            forced=bool(session.get("force_password_change")),
        ), 400

    return render_template(
        "student_change_password.html",
        error=error,
        student_name=student_name,
        college_id=college_id,
        forced=bool(session.get("force_password_change")),
    )


@app.route("/student/logout")
def student_logout():
    """Logs the student out cleanly."""
    clear_auth_session()
    return redirect(url_for("student_login") + "?signed_out=1")


@app.route("/dashboard")
@student_required
def dashboard():
    """
    Protected Student Dashboard:
    Displays ONLY the logged-in student's own complaints and personal metrics.
    """
    student_id = session.get("student_id")
    student_email = session.get("student_email", "")

    search_query = request.args.get("search", "").strip()
    status_filter = request.args.get("status", "All").strip()
    category_filter = request.args.get("category", "All").strip()
    priority_filter = request.args.get("priority", "All").strip()

    conn = get_db_connection()

    ownership_clause = "(c.student_id = ? OR LOWER(c.student_email) = LOWER(?))"
    own_params = [student_id, student_email]

    # 1. Fetch live summary statistics strictly for this student's complaints
    total_count = conn.execute(f"SELECT COUNT(*) FROM complaints c WHERE {ownership_clause}", own_params).fetchone()[0]
    pending_count = conn.execute(f"SELECT COUNT(*) FROM complaints c WHERE {ownership_clause} AND c.status = 'Pending'", own_params).fetchone()[0]
    in_progress_count = conn.execute(f"SELECT COUNT(*) FROM complaints c WHERE {ownership_clause} AND c.status = 'In Progress'", own_params).fetchone()[0]
    resolved_count = conn.execute(f"SELECT COUNT(*) FROM complaints c WHERE {ownership_clause} AND c.status = 'Resolved'", own_params).fetchone()[0]

    stats = {
        "total": total_count,
        "pending": pending_count,
        "in_progress": in_progress_count,
        "resolved": resolved_count
    }

    # 2. Build dynamic SQL query scoped strictly to this student
    query = f"""
        SELECT c.*,
               s.name AS staff_name,
               s.email AS staff_email,
               d.name AS department_name,
               d.code AS department_code
        FROM complaints c
        LEFT JOIN staff s ON c.assigned_staff_id = s.id
        LEFT JOIN departments d ON c.assigned_department_id = d.id
        WHERE {ownership_clause}
    """
    params = list(own_params)

    # Filter by status if selected
    if status_filter in VALID_STATUSES:
        query += " AND c.status = ?"
        params.append(status_filter)

    # Filter by category if selected
    if category_filter in VALID_CATEGORIES:
        query += " AND c.issue_category = ?"
        params.append(category_filter)

    # Filter by priority if selected
    if priority_filter in ["Critical", "High", "Medium", "Low"]:
        query += " AND c.priority = ?"
        params.append(priority_filter)

    # Search by tracking ID, issue title, or category
    if search_query:
        query += " AND (c.tracking_id LIKE ? OR c.issue_title LIKE ? OR c.predicted_category LIKE ? OR c.issue_category LIKE ?)"
        wildcard = f"%{search_query}%"
        params.extend([wildcard, wildcard, wildcard, wildcard])

    # Sort Critical first, then High, Medium, Low, newest first within same priority
    query += """
        ORDER BY 
            CASE c.priority
                WHEN 'Critical' THEN 1
                WHEN 'High' THEN 2
                WHEN 'Medium' THEN 3
                WHEN 'Low' THEN 4
                ELSE 5
            END ASC,
            c.id DESC
    """

    rows = conn.execute(query, params).fetchall()
    conn.close()

    # Convert sqlite3.Row objects to standard Python dictionaries
    complaints = [dict(row) for row in rows]

    student_info = {
        "name": session.get("student_name", "Student"),
        "email": student_email,
        "college_id": session.get("student_college_id", ""),
        "department": session.get("student_department", "")
    }

    return render_template(
        "dashboard.html",
        complaints=complaints,
        stats=stats,
        search_query=search_query,
        status_filter=status_filter,
        category_filter=category_filter,
        priority_filter=priority_filter,
        categories=VALID_CATEGORIES,
        student_info=student_info
    )


@app.route("/complaint/<tracking_id>")
def complaint_details(tracking_id):
    """
    Role-protected complaint detail route:
    - Admin can inspect any complaint.
    - Student can inspect only their own complaints.
    - Staff can inspect only complaints assigned to them.
    """
    user_role = session.get("user_role")
    if not user_role:
        if session.get("admin_logged_in"):
            user_role = "admin"
        else:
            flash("Please sign in to view complaint details.", "warning")
            return redirect(url_for("student_login", next=request.path))

    conn = get_db_connection()
    row = conn.execute("""
        SELECT c.*,
               s.name AS staff_name,
               s.email AS staff_email,
               s.phone AS staff_phone,
               d.name AS department_name,
               d.code AS department_code
        FROM complaints c
        LEFT JOIN staff s ON c.assigned_staff_id = s.id
        LEFT JOIN departments d ON c.assigned_department_id = d.id
        WHERE LOWER(c.tracking_id) = LOWER(?)
    """, (tracking_id.strip(),)).fetchone()
    conn.close()

    if row is None:
        return render_template(
            "access_denied.html",
            required_role="Valid Tracking ID",
            current_role=user_role.title(),
            custom_message=f"No complaint found with Tracking ID '{tracking_id}'."
        ), 404

    if user_role == "student":
        if row["student_id"] != session.get("student_id") and (row["student_email"] or "").lower() != (session.get("student_email") or "").lower():
            return render_template(
                "access_denied.html",
                required_role="Complaint Owner",
                current_role="Student",
                custom_message="You are only permitted to view complaints submitted under your own student account."
            ), 403
    elif user_role == "staff":
        if row["assigned_staff_id"] != session.get("staff_id"):
            return render_template(
                "access_denied.html",
                required_role="Assigned Staff Member",
                current_role="Staff",
                custom_message="You are only permitted to view complaints assigned to you."
            ), 403

    return render_template("complaint_details.html", complaint=dict(row))


# -------------------------------------------------------------
# Staff Authentication & Dashboard Routes
# -------------------------------------------------------------

@app.route("/staff/login", methods=["GET", "POST"])
def staff_login():
    """Handles Staff authentication using staff email or staff ID and password."""
    if session.get("user_role") == "staff" and session.get("staff_logged_in"):
        return redirect(url_for("staff_dashboard"))

    error = None
    if request.method == "POST":
        identifier = request.form.get("identifier", "").strip()
        password = request.form.get("password", "")

        if not identifier or not password:
            error = "Please enter your Staff Email or Staff ID and password."
        else:
            conn = get_db_connection()
            staff = conn.execute("""
                SELECT * FROM staff
                WHERE LOWER(email) = LOWER(?)
                   OR (staff_code != '' AND LOWER(staff_code) = LOWER(?))
                   OR LOWER('STF-' || id) = LOWER(?)
                   OR LOWER('STF-' || printf('%03d', id)) = LOWER(?)
            """, (identifier, identifier, identifier, identifier)).fetchone()
            conn.close()

            if staff and staff["active"] == 1 and staff["password_hash"] and check_password_hash(staff["password_hash"], password):
                clear_auth_session()
                session["user_role"] = "staff"
                session["staff_logged_in"] = True
                session["staff_id"] = staff["id"]
                session["staff_name"] = staff["name"]
                session["staff_email"] = staff["email"]
                session["staff_code"] = staff["staff_code"] or f"STF-{staff['id']:03d}"
                session["staff_department_id"] = staff["department_id"]
                from flask import get_flashed_messages
                get_flashed_messages()
                flash(f"Welcome back, {staff['name']}!", "success")
                next_url = _safe_next_url(request.args.get("next"), url_for("staff_dashboard"))
                return redirect(next_url)
            elif staff and staff["active"] != 1:
                error = "Your staff account is currently inactive. Please contact the Administrator."
            elif staff and not staff["password_hash"]:
                error = "Login password has not been set for this staff account yet. Please contact the Administrator."
            else:
                error = "Invalid Staff Email / Staff ID or password. Please try again."

    return render_template("staff_login.html", error=error)


@app.route("/staff/logout")
def staff_logout():
    """Logs the staff member out cleanly."""
    clear_auth_session()
    return redirect(url_for("staff_login") + "?signed_out=1")


def _build_staff_dashboard_context(conn, staff_id, status_filter="All", view_filter=""):
    """Collects assigned complaints, KPI metrics, and Phase 3 repair expenses for Staff Dashboard."""
    staff_row = conn.execute("""
        SELECT s.*, d.name AS department_name, d.code AS department_code
        FROM staff s
        LEFT JOIN departments d ON s.department_id = d.id
        WHERE s.id = ?
    """, (staff_id,)).fetchone()

    total_assigned = conn.execute("SELECT COUNT(*) FROM complaints WHERE assigned_staff_id = ?", (staff_id,)).fetchone()[0]
    pending_accept = conn.execute("SELECT COUNT(*) FROM complaints WHERE assigned_staff_id = ? AND work_accepted = 0 AND status != 'Resolved'", (staff_id,)).fetchone()[0]
    in_progress = conn.execute("SELECT COUNT(*) FROM complaints WHERE assigned_staff_id = ? AND status = 'In Progress'", (staff_id,)).fetchone()[0]
    resolved = conn.execute("SELECT COUNT(*) FROM complaints WHERE assigned_staff_id = ? AND status = 'Resolved'", (staff_id,)).fetchone()[0]

    query = """
        SELECT c.*, d.name AS department_name, d.code AS department_code
        FROM complaints c
        LEFT JOIN departments d ON c.assigned_department_id = d.id
        WHERE c.assigned_staff_id = ?
    """
    params = [staff_id]
    if view_filter == "assigned":
        query += " AND c.status != 'Resolved'"
    elif status_filter in VALID_STATUSES:
        query += " AND c.status = ?"
        params.append(status_filter)

    query += """
        ORDER BY
            CASE c.priority
                WHEN 'Critical' THEN 1
                WHEN 'High' THEN 2
                WHEN 'Medium' THEN 3
                WHEN 'Low' THEN 4
                ELSE 5
            END ASC,
            c.id DESC
    """
    rows = conn.execute(query, params).fetchall()

    # Always supply all complaints assigned to this staff member for the expense submission selector
    assigned_complaint_rows = conn.execute("""
        SELECT id, tracking_id, issue_title, campus_location, status
        FROM complaints
        WHERE assigned_staff_id = ?
        ORDER BY id DESC
    """, (staff_id,)).fetchall()

    expense_rows = conn.execute("""
        SELECT re.*, c.tracking_id, c.issue_title, c.status AS complaint_status
        FROM repair_expenses re
        JOIN complaints c ON re.complaint_id = c.id
        WHERE re.staff_id = ?
        ORDER BY re.id DESC
    """, (staff_id,)).fetchall()
    staff_expenses = [dict(r) for r in expense_rows]

    expense_stats = {
        "total_count": len(staff_expenses),
        "pending_count": sum(1 for e in staff_expenses if e["approval_status"] == "Pending"),
        "approved_count": sum(1 for e in staff_expenses if e["approval_status"] == "Approved"),
        "rejected_count": sum(1 for e in staff_expenses if e["approval_status"] == "Rejected"),
        "paid_count": sum(1 for e in staff_expenses if e["payment_status"] == "Paid"),
        "approved_amount": round(sum(float(e["total_amount"] or 0) for e in staff_expenses if e["approval_status"] == "Approved"), 2),
        "paid_amount": round(sum(float(e["total_amount"] or 0) for e in staff_expenses if e["payment_status"] == "Paid"), 2),
    }

    return {
        "staff": dict(staff_row) if staff_row else {},
        "complaints": [dict(r) for r in rows],
        "assigned_complaints": [dict(r) for r in assigned_complaint_rows],
        "staff_expenses": staff_expenses,
        "expense_stats": expense_stats,
        "expense_categories": EXPENSE_CATEGORIES,
        "stats": {
            "total": total_assigned,
            "pending_accept": pending_accept,
            "in_progress": in_progress,
            "resolved": resolved
        },
        "status_filter": status_filter,
        "view_filter": view_filter,
    }


@app.route("/staff/dashboard")
@staff_required
def staff_dashboard():
    """
    Protected Staff Dashboard:
    Displays ONLY complaints assigned to the currently signed-in staff member,
    along with repair expense submission and tracking.
    """
    staff_id = session.get("staff_id")
    status_filter = request.args.get("status", "All").strip()
    view_filter = request.args.get("view", "").strip().lower()

    conn = get_db_connection()
    ctx = _build_staff_dashboard_context(conn, staff_id, status_filter, view_filter)
    conn.close()

    return render_template("staff_dashboard.html", **ctx)


@app.route("/staff/expenses/submit", methods=["POST"])
@staff_required
def staff_submit_expense():
    """Allows assigned staff members to submit a repair expense claim for Admin review."""
    staff_id = session.get("staff_id")

    # Block any staff attempt to supply or tamper with approval or payment status fields
    forbidden_fields = {"approval_status", "payment_status", "reviewed_by", "reviewed_at", "paid_at"}
    if any(field in request.form for field in forbidden_fields):
        return render_template(
            "access_denied.html",
            required_role="Administrator",
            current_role="Staff",
            custom_message="Staff cannot supply or modify expense approval or payment status fields."
        ), 403

    raw_complaint_id = request.form.get("complaint_id", "").strip()
    item_description = request.form.get("item_description", "").strip()
    expense_category = request.form.get("expense_category", "").strip()
    raw_quantity = request.form.get("quantity", "").strip()
    raw_unit_cost = request.form.get("unit_cost", "").strip()
    vendor_name = request.form.get("vendor_name", "").strip()

    try:
        complaint_id = int(raw_complaint_id)
        if complaint_id <= 0:
            raise ValueError
    except (TypeError, ValueError):
        conn = get_db_connection()
        flash("Please select a valid assigned complaint for this expense.", "error")
        ctx = _build_staff_dashboard_context(conn, staff_id)
        conn.close()
        return render_template("staff_dashboard.html", **ctx), 400

    conn = get_db_connection()
    comp = conn.execute("SELECT id, tracking_id, assigned_staff_id FROM complaints WHERE id = ?", (complaint_id,)).fetchone()
    if not comp:
        flash("Selected complaint was not found.", "error")
        ctx = _build_staff_dashboard_context(conn, staff_id)
        conn.close()
        return render_template("staff_dashboard.html", **ctx), 404

    if comp["assigned_staff_id"] != staff_id:
        conn.close()
        return render_template(
            "access_denied.html",
            required_role="Assigned Staff Member",
            current_role="Staff",
            custom_message="You can only submit repair expenses for complaints assigned to your staff account."
        ), 403

    error_msg = None
    if not item_description or len(item_description) < 2:
        error_msg = "Please provide a clear item or repair expense description."
    elif len(item_description) > 300:
        error_msg = "Item description must be 300 characters or fewer."
    elif expense_category not in EXPENSE_CATEGORIES:
        error_msg = "Invalid expense category. Choose Materials, Labour, Transport, or Other."

    qty = None
    unit_cost = None
    if not error_msg:
        try:
            qty = float(raw_quantity)
            unit_cost = float(raw_unit_cost)
            if not (math.isfinite(qty) and math.isfinite(unit_cost)):
                raise ValueError
        except (TypeError, ValueError):
            error_msg = "Quantity and unit cost must be valid numeric values."
        else:
            if qty <= 0 or unit_cost <= 0:
                error_msg = "Quantity and unit cost must both be greater than zero."

    receipt_file = request.files.get("receipt")
    if not error_msg and receipt_file and receipt_file.filename and receipt_file.filename.strip():
        if not allowed_receipt_file(receipt_file.filename):
            error_msg = "Unsupported receipt format. Allowed types: PNG, JPG, JPEG, GIF, WEBP, or PDF."
        else:
            receipt_file.stream.seek(0, os.SEEK_END)
            receipt_size = receipt_file.stream.tell()
            receipt_file.stream.seek(0)
            if receipt_size <= 0:
                error_msg = "Uploaded receipt file is empty."
            elif receipt_size > MAX_RECEIPT_BYTES:
                error_msg = "Receipt file exceeds the 5 MB size limit."

    if error_msg:
        flash(error_msg, "error")
        ctx = _build_staff_dashboard_context(conn, staff_id)
        conn.close()
        return render_template("staff_dashboard.html", **ctx), 400

    # Recompute total strictly on server from validated quantity and unit cost
    total_amount = round(qty * unit_cost, 2)
    if total_amount <= 0:
        flash("Calculated total expense amount must be greater than zero.", "error")
        ctx = _build_staff_dashboard_context(conn, staff_id)
        conn.close()
        return render_template("staff_dashboard.html", **ctx), 400

    saved_receipt_name = None
    if receipt_file and receipt_file.filename and receipt_file.filename.strip():
        clean_name = secure_filename(receipt_file.filename)
        saved_receipt_name = f"receipt_{uuid.uuid4().hex[:10]}_{clean_name}"
        receipt_file.save(os.path.join(RECEIPT_FOLDER, saved_receipt_name))

    now_str = datetime.now().strftime("%Y-%m-%d %H:%M")
    cur_exp = conn.execute("""
        INSERT INTO repair_expenses (
            complaint_id, staff_id, item_description, expense_category,
            quantity, unit_cost, total_amount, vendor_name, receipt_filename,
            approval_status, payment_status, submitted_at
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'Pending', 'Unpaid', ?)
    """, (
        complaint_id, staff_id, item_description, expense_category,
        qty, unit_cost, total_amount, vendor_name[:150], saved_receipt_name,
        now_str
    ))
    expense_id = cur_exp.lastrowid
    create_notification(
        conn,
        "admin",
        None,
        "Pending Expense Approval",
        f"Staff submitted a Rs. {total_amount:.2f} expense claim ({expense_category}) for {comp['tracking_id']}.",
        notification_type="expense",
        related_type="expense",
        related_id=expense_id,
    )
    log_activity(
        conn,
        "staff",
        staff_id,
        "Expense Submitted",
        f"Submitted Rs. {total_amount:.2f} {expense_category} expense for {comp['tracking_id']}.",
        "expense",
        expense_id,
    )
    conn.commit()
    conn.close()

    flash(
        f"Repair expense of Rs. {total_amount:.2f} for {comp['tracking_id']} submitted for Admin approval.",
        "success"
    )
    return redirect(url_for("staff_dashboard") + "#expensesSection")


@app.route("/expenses/receipt/<int:expense_id>")
def view_expense_receipt(expense_id):
    """Serves uploaded expense receipts ONLY to authenticated Admins or the submitting Staff member."""
    is_admin = bool(session.get("admin_logged_in") and session.get("user_role") in (None, "admin"))
    is_staff = bool(session.get("staff_logged_in") and session.get("user_role") == "staff")
    is_student = bool(session.get("student_logged_in") or session.get("user_role") == "student")

    if not (is_admin or is_staff):
        if is_student:
            return render_template(
                "access_denied.html",
                required_role="Admin or Submitting Staff",
                current_role="Student",
                custom_message="Students do not have permission to view staff repair expense receipts."
            ), 403
        flash("Please sign in to access repair expense receipts.", "warning")
        return redirect(url_for("staff_login", next=request.path))

    conn = get_db_connection()
    expense = conn.execute(
        "SELECT id, staff_id, receipt_filename FROM repair_expenses WHERE id = ?",
        (expense_id,)
    ).fetchone()
    conn.close()

    if not expense:
        return "Receipt record not found.", 404

    if is_staff and not is_admin and expense["staff_id"] != session.get("staff_id"):
        return render_template(
            "access_denied.html",
            required_role="Admin or Submitting Staff",
            current_role="Staff",
            custom_message="You can only view receipts attached to your own expense submissions."
        ), 403

    filename = expense["receipt_filename"]
    if not filename:
        return "No receipt was uploaded for this expense.", 404

    safe_filename = os.path.basename(filename)
    full_path = os.path.join(RECEIPT_FOLDER, safe_filename)
    if not os.path.isfile(full_path):
        return "Receipt file not found on server.", 404

    return send_from_directory(RECEIPT_FOLDER, safe_filename)


@app.route("/staff/complaint/<int:complaint_id>/accept", methods=["POST"])
@staff_required
def staff_accept_complaint(complaint_id):
    """Allows assigned staff to accept work assigned to them."""
    staff_id = session.get("staff_id")
    now_str = datetime.now().strftime("%B %d, %Y at %I:%M %p")

    conn = get_db_connection()
    comp = conn.execute("SELECT * FROM complaints WHERE id = ?", (complaint_id,)).fetchone()
    if not comp or comp["assigned_staff_id"] != staff_id:
        conn.close()
        return render_template(
            "access_denied.html",
            required_role="Assigned Staff Member",
            current_role="Staff",
            custom_message="You can only accept complaints assigned to you."
        ), 403

    staff_row = conn.execute("SELECT name FROM staff WHERE id = ?", (staff_id,)).fetchone()
    staff_name = staff_row["name"] if staff_row else session.get("staff_name", "")
    new_status = "In Progress" if comp["status"] == "Pending" else comp["status"]
    new_progress = 60 if new_status == "In Progress" else (100 if new_status == "Resolved" else 20)
    conn.execute("""
        UPDATE complaints
        SET work_accepted = 1,
            accepted_at = ?,
            accepted_by_staff_id = ?,
            accepted_by_staff_name = ?,
            status = ?,
            work_progress = ?,
            updated_at = ?
        WHERE id = ?
    """, (now_str, staff_id, staff_name, new_status, new_progress, now_str, complaint_id))
    conn.commit()
    conn.close()

    flash(f"Work order #{comp['tracking_id']} accepted and moved to '{new_status}'.", "success")
    return redirect(url_for("staff_dashboard"))


@app.route("/staff/complaint/<int:complaint_id>/update", methods=["POST"])
@staff_required
def staff_update_complaint(complaint_id):
    """
    Allows assigned staff to update work status ('In Progress' or submit completion
    for Admin inspection as 'Pending Inspection'), save completion remarks, and upload
    optional completion photographs.
    Staff cannot approve their own work, mark tickets Resolved, modify priority, or reassign staff.
    """
    staff_id = session.get("staff_id")

    # Enforce strict security rule: Staff cannot modify priority, reassign staff, or self-approve inspections
    forbidden_fields = ("priority", "assigned_staff_id", "inspection_status", "inspected_by", "inspected_at")
    if any(field in request.form for field in forbidden_fields):
        return render_template(
            "access_denied.html",
            required_role="Administrator",
            current_role="Staff",
            custom_message="Staff members are not permitted to modify priority, reassign tickets, or approve inspections."
        ), 403

    conn = get_db_connection()
    comp = conn.execute("SELECT * FROM complaints WHERE id = ?", (complaint_id,)).fetchone()
    if not comp or comp["assigned_staff_id"] != staff_id:
        conn.close()
        return render_template(
            "access_denied.html",
            required_role="Assigned Staff Member",
            current_role="Staff",
            custom_message="You can only update complaints assigned to you."
        ), 403

    requested_status = request.form.get("status", "In Progress").strip()
    if requested_status not in ("In Progress", "Pending Inspection", "Resolved"):
        conn.close()
        flash("Staff can only update work to 'In Progress' or submit for 'Pending Inspection'.", "error")
        return redirect(url_for("staff_dashboard"))

    is_submitting_completion = requested_status in ("Pending Inspection", "Resolved")
    completion_remarks = request.form.get("completion_remarks", "").strip()
    if is_submitting_completion and not completion_remarks:
        conn.close()
        flash("Please enter completion remarks before submitting work for Admin inspection.", "error")
        return redirect(url_for("staff_dashboard"))

    photo = request.files.get("completion_photo")
    completion_photo_filename = comp["completion_photo_filename"] or ""

    if photo and photo.filename.strip():
        if allowed_file(photo.filename):
            safe_name = secure_filename(photo.filename)
            unique_prefix = uuid.uuid4().hex[:8]
            completion_photo_filename = f"completion_{unique_prefix}_{safe_name}"
            photo.save(os.path.join(app.config['UPLOAD_FOLDER'], completion_photo_filename))
        else:
            conn.close()
            flash("Completion photo must be a valid image (PNG, JPG, JPEG, GIF, WEBP).", "error")
            return redirect(url_for("staff_dashboard"))

    now_str = datetime.now().strftime("%B %d, %Y at %I:%M %p")
    # Never allow staff submission to mark complaint Resolved automatically; set In Progress + Pending Inspection
    new_status = "In Progress"
    if is_submitting_completion:
        new_inspection_status = "Pending Inspection"
        work_progress = 85
        flash_msg = f"Work order #{comp['tracking_id']} submitted for Admin inspection (Pending Inspection)."
    else:
        curr_insp = comp["inspection_status"] or "Not Submitted"
        new_inspection_status = curr_insp if curr_insp in ("Pending Inspection", "Rework Requested", "Approved") else "Not Submitted"
        work_progress = 60
        flash_msg = f"Work order #{comp['tracking_id']} progress updated ('In Progress')."

    combined_remarks = completion_remarks or (comp["admin_remarks"] or "")

    staff_row = conn.execute("SELECT name FROM staff WHERE id = ?", (staff_id,)).fetchone()
    staff_name = staff_row["name"] if staff_row else session.get("staff_name", "")

    conn.execute("""
        UPDATE complaints
        SET status = ?,
            inspection_status = ?,
            work_accepted = 1,
            accepted_at = CASE WHEN accepted_at = '' OR accepted_at IS NULL THEN ? ELSE accepted_at END,
            accepted_by_staff_id = CASE WHEN accepted_by_staff_id IS NULL THEN ? ELSE accepted_by_staff_id END,
            accepted_by_staff_name = CASE WHEN accepted_by_staff_name = '' OR accepted_by_staff_name IS NULL THEN ? ELSE accepted_by_staff_name END,
            completion_remarks = ?,
            admin_remarks = ?,
            completion_photo_filename = ?,
            work_progress = ?,
            updated_at = ?
        WHERE id = ?
    """, (
        new_status,
        new_inspection_status,
        now_str,
        staff_id,
        staff_name,
        completion_remarks,
        combined_remarks,
        completion_photo_filename,
        work_progress,
        now_str,
        complaint_id
    ))
    if is_submitting_completion:
        create_notification(
            conn,
            "admin",
            None,
            "Pending Work Inspection",
            f"Work order {comp['tracking_id']} was submitted for inspection by {staff_name or 'Staff'}.",
            notification_type="inspection",
            related_type="complaint",
            related_id=complaint_id,
        )
        if comp["student_id"]:
            create_notification(
                conn,
                "student",
                comp["student_id"],
                "Repair Work Submitted for Inspection",
                f"Repair work on your complaint {comp['tracking_id']} has been submitted for Admin inspection.",
                notification_type="status",
                related_type="complaint",
                related_id=complaint_id,
            )
        log_activity(
            conn,
            "staff",
            staff_id,
            "Work Completion Submitted",
            f"Submitted {comp['tracking_id']} for Admin inspection.",
            "complaint",
            complaint_id,
        )
    else:
        log_activity(
            conn,
            "staff",
            staff_id,
            "Work Progress Updated",
            f"Updated {comp['tracking_id']} work progress (In Progress).",
            "complaint",
            complaint_id,
        )
    conn.commit()
    conn.close()

    flash(flash_msg, "success")
    return redirect(url_for("staff_dashboard"))


# -------------------------------------------------------------
# Admin Authentication & Management Routes
# -------------------------------------------------------------

@app.route("/admin/login", methods=["GET", "POST"])
def admin_login():
    """Handles admin authentication with secure password verification."""
    # If admin is already logged in, redirect directly to dashboard
    if session.get("user_role") == "admin" and session.get("admin_logged_in"):
        return redirect(url_for("admin_dashboard"))

    error = None
    if request.method == "POST":
        username = request.form.get("username", "").strip()
        password = request.form.get("password", "")

        conn = get_db_connection()
        admin = conn.execute(
            "SELECT * FROM admins WHERE username = ?",
            (username,)
        ).fetchone()
        conn.close()

        if admin and check_password_hash(admin["password_hash"], password):
            clear_auth_session()
            session["user_role"] = "admin"
            session["admin_logged_in"] = True
            session["admin_username"] = admin["username"]
            # Clear any residual flash messages (e.g. leftover sign-out notice)
            # so only the welcome message appears on the dashboard.
            from flask import get_flashed_messages
            get_flashed_messages()  # Consume and discard all queued messages
            flash(f"Welcome back, {admin['username']}!", "success")
            next_url = _safe_next_url(request.args.get("next"), url_for("admin_dashboard"))
            return redirect(next_url)
        else:
            error = "Invalid username or password. Please try again."

    return render_template("admin_login.html", error=error)


@app.route("/admin/logout")
def admin_logout():
    """Logs the admin out by clearing session variables."""
    clear_auth_session()
    return redirect(url_for("admin_login") + "?signed_out=1")


def execute_status_update(complaint_identifier, new_status, admin_remarks=None):
    """
    Helper function to safely validate and perform SQLite status & remarks update
    by either internal database ID or public tracking ID.
    """
    if new_status not in VALID_STATUSES:
        return False, f"Invalid status '{new_status}'. Allowed: {', '.join(VALID_STATUSES)}"

    updated_at = datetime.now().strftime("%B %d, %Y at %I:%M %p")
    conn = get_db_connection()
    cursor = conn.cursor()

    # Look up complaint by integer ID or string tracking_id
    if str(complaint_identifier).isdigit():
        complaint = cursor.execute("SELECT * FROM complaints WHERE id = ?", (int(complaint_identifier),)).fetchone()
    else:
        complaint = cursor.execute("SELECT * FROM complaints WHERE LOWER(tracking_id) = LOWER(?)", (str(complaint_identifier).strip(),)).fetchone()

    if not complaint:
        conn.close()
        return False, f"Complaint with ID '{complaint_identifier}' was not found in the database."

    target_id = complaint["id"]
    tracking_id = complaint["tracking_id"]

    # If admin_remarks is not provided in form, preserve previous remarks
    if admin_remarks is None:
        final_remarks = complaint["admin_remarks"] or ""
    else:
        final_remarks = admin_remarks.strip()

    # Calculate updated work_progress based on status
    if new_status == "Resolved":
        work_progress = 100
    elif new_status == "In Progress":
        work_progress = 60
    else:
        work_progress = 20

    cursor.execute("""
        UPDATE complaints
        SET status = ?, admin_remarks = ?, updated_at = ?, work_progress = ?
        WHERE id = ?
    """, (new_status, final_remarks, updated_at, work_progress, target_id))

    prev_status = complaint["status"] or "Pending"
    if prev_status != new_status and complaint["student_id"]:
        create_notification(
            conn,
            "student",
            complaint["student_id"],
            "Complaint Status Updated",
            f"Your complaint {tracking_id} status changed from '{prev_status}' to '{new_status}'.",
            notification_type="status",
            related_type="complaint",
            related_id=target_id,
        )
    if prev_status != new_status:
        actor_role = "admin" if session.get("admin_logged_in") else "system"
        log_activity(
            conn,
            actor_role,
            None,
            "Complaint Status Changed",
            f"Complaint {tracking_id} status changed from {prev_status} to {new_status}.",
            "complaint",
            target_id,
        )

    if new_status == "Resolved":
        # Stop already-resolved complaints from remaining as unread urgent admin notifications
        cursor.execute("""
            UPDATE notifications
            SET is_read = 1
            WHERE recipient_role = 'admin'
              AND notification_type = 'urgent'
              AND related_type = 'complaint'
              AND related_id = ?
        """, (target_id,))

    conn.commit()
    conn.close()

    return True, f"Status for #{tracking_id} successfully updated to '{new_status}'."


def get_admin_live_metrics(complaint_id=None):
    """Fetch fresh dashboard counters, active priority counts, and unresolved urgent alerts from SQLite."""
    conn = get_db_connection()
    total = conn.execute("SELECT COUNT(*) FROM complaints").fetchone()[0]
    pending = conn.execute("SELECT COUNT(*) FROM complaints WHERE status = 'Pending'").fetchone()[0]
    in_progress = conn.execute("SELECT COUNT(*) FROM complaints WHERE status = 'In Progress'").fetchone()[0]
    resolved = conn.execute("SELECT COUNT(*) FROM complaints WHERE status = 'Resolved'").fetchone()[0]
    remaining = max(0, total - resolved)
    resolution_pct = round((resolved / total) * 100, 1) if total > 0 else 0

    critical = conn.execute("SELECT COUNT(*) FROM complaints WHERE priority = 'Critical' AND status != 'Resolved'").fetchone()[0]
    high = conn.execute("SELECT COUNT(*) FROM complaints WHERE priority = 'High' AND status != 'Resolved'").fetchone()[0]
    medium = conn.execute("SELECT COUNT(*) FROM complaints WHERE priority = 'Medium' AND status != 'Resolved'").fetchone()[0]
    low = conn.execute("SELECT COUNT(*) FROM complaints WHERE priority = 'Low' AND status != 'Resolved'").fetchone()[0]

    crit_rows = conn.execute("""
        SELECT c.id, c.tracking_id, c.issue_title, c.campus_location, c.priority,
               c.priority_reason, c.suggested_department, c.submitted_at, c.status,
               d.name AS department_name
        FROM complaints c
        LEFT JOIN departments d ON c.assigned_department_id = d.id
        WHERE c.priority = 'Critical' AND c.status != 'Resolved'
        ORDER BY c.id DESC
    """).fetchall()
    high_rows = conn.execute("""
        SELECT c.id, c.tracking_id, c.issue_title, c.campus_location, c.priority,
               c.priority_reason, c.suggested_department, c.submitted_at, c.status,
               d.name AS department_name
        FROM complaints c
        LEFT JOIN departments d ON c.assigned_department_id = d.id
        WHERE c.priority = 'High' AND c.status != 'Resolved'
        ORDER BY c.id DESC
    """).fetchall()

    critical_alerts = [dict(r) for r in crit_rows]
    high_alerts = [dict(r) for r in high_rows]
    urgent_alerts = critical_alerts + high_alerts

    complaint_data = None
    if complaint_id is not None:
        comp_row = conn.execute("""
            SELECT c.id, c.tracking_id, c.status, c.priority, c.priority_source, c.priority_reason,
                   c.issue_category, c.admin_remarks, c.assigned_staff_id, c.work_progress,
                   s.name AS staff_name
            FROM complaints c
            LEFT JOIN staff s ON c.assigned_staff_id = s.id
            WHERE c.id = ?
        """, (complaint_id,)).fetchone()
        if comp_row:
            complaint_data = dict(comp_row)

    conn.close()
    return {
        "stats": {
            "total": total,
            "pending": pending,
            "in_progress": in_progress,
            "resolved": resolved,
            "remaining": remaining,
            "resolution_pct": resolution_pct,
            "critical": critical,
            "high": high,
            "medium": medium,
            "low": low,
        },
        "urgent_count": len(urgent_alerts),
        "critical_count": len(critical_alerts),
        "high_count": len(high_alerts),
        "critical_alerts": critical_alerts,
        "high_alerts": high_alerts,
        "urgent_alerts": urgent_alerts,
        "complaint": complaint_data,
    }


def execute_priority_update(complaint_identifier, new_priority, change_reason, admin_username):
    """
    Updates complaint priority on behalf of an administrator and logs
    previous priority, new priority, admin username, and change reason into priority_audit_logs.
    """
    if new_priority not in VALID_PRIORITIES:
        return False, f"Invalid priority '{new_priority}'. Allowed: {', '.join(VALID_PRIORITIES)}"

    clean_reason = (change_reason or "").strip()
    updated_at = datetime.now().strftime("%B %d, %Y at %I:%M %p")
    conn = get_db_connection()
    cursor = conn.cursor()

    if str(complaint_identifier).isdigit():
        complaint = cursor.execute("SELECT * FROM complaints WHERE id = ?", (int(complaint_identifier),)).fetchone()
    else:
        complaint = cursor.execute("SELECT * FROM complaints WHERE tracking_id = ?", (str(complaint_identifier).strip(),)).fetchone()

    if not complaint:
        conn.close()
        return False, f"Complaint with ID '{complaint_identifier}' was not found."

    prev_priority = complaint["priority"] or "Medium"
    if prev_priority == new_priority:
        conn.close()
        return True, f"Priority for #{complaint['tracking_id']} remains '{new_priority}'."

    if not clean_reason:
        conn.close()
        return False, "A reason is required when changing a complaint's priority."

    cursor.execute("""
        UPDATE complaints
        SET priority = ?, priority_source = 'Admin Override', priority_reason = ?, ai_review_status = 'Admin Reviewed', updated_at = ?
        WHERE id = ?
    """, (new_priority, f"Admin override ({prev_priority} -> {new_priority}): {clean_reason}", updated_at, complaint["id"]))

    cursor.execute("""
        INSERT INTO priority_audit_logs (
            complaint_id, tracking_id, previous_priority, new_priority, admin_username, change_reason, changed_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?)
    """, (
        complaint["id"],
        complaint["tracking_id"],
        prev_priority,
        new_priority,
        admin_username or "Admin",
        clean_reason,
        updated_at
    ))

    log_activity(
        conn,
        "admin",
        None,
        "Priority Changed",
        f"Priority for {complaint['tracking_id']} changed from {prev_priority} to {new_priority} ({clean_reason}).",
        "complaint",
        complaint["id"],
    )
    if complaint["student_id"]:
        create_notification(
            conn,
            "student",
            complaint["student_id"],
            "Complaint Priority Updated",
            f"Priority for complaint {complaint['tracking_id']} was updated from {prev_priority} to {new_priority}.",
            notification_type="priority",
            related_type="complaint",
            related_id=complaint["id"],
        )
    if complaint["assigned_staff_id"]:
        create_notification(
            conn,
            "staff",
            complaint["assigned_staff_id"],
            "Assigned Ticket Priority Changed",
            f"Priority for assigned ticket {complaint['tracking_id']} changed from {prev_priority} to {new_priority}.",
            notification_type="priority",
            related_type="complaint",
            related_id=complaint["id"],
        )

    conn.commit()
    conn.close()
    return True, f"Priority for #{complaint['tracking_id']} changed from '{prev_priority}' to '{new_priority}'."


@app.route("/admin/dashboard", methods=["GET", "POST"])
@admin_required
def admin_dashboard():
    """
    Protected Admin Dashboard:
    Supports both GET viewing/filtering and direct POST status updates.
    """
    # If a status update was submitted directly to /admin/dashboard
    if request.method == "POST":
        complaint_id = request.form.get("complaint_id") or request.form.get("id")
        new_status = request.form.get("status", "").strip()
        admin_remarks = request.form.get("admin_remarks")

        if not complaint_id:
            flash("Error: No complaint ID provided for status update.", "error")
        else:
            success, msg = execute_status_update(complaint_id, new_status, admin_remarks)
            flash(msg, "success" if success else "error")

        return redirect(url_for("admin_dashboard"))

    # GET Request: Fetch live stats and filtered list
    search_query = request.args.get("search", "").strip()
    status_filter = request.args.get("status", "All").strip()
    category_filter = request.args.get("category", "All").strip()
    priority_filter = request.args.get("priority", "All").strip()

    conn = get_db_connection()

    # 1. Live Summary Metrics
    total_count = conn.execute("SELECT COUNT(*) FROM complaints").fetchone()[0]
    pending_count = conn.execute("SELECT COUNT(*) FROM complaints WHERE status = 'Pending'").fetchone()[0]
    in_progress_count = conn.execute("SELECT COUNT(*) FROM complaints WHERE status = 'In Progress'").fetchone()[0]
    resolved_count = conn.execute("SELECT COUNT(*) FROM complaints WHERE status = 'Resolved'").fetchone()[0]

    unassigned_count = conn.execute("SELECT COUNT(*) FROM complaints WHERE assignment_status = 'Unassigned'").fetchone()[0]
    assigned_count = conn.execute("SELECT COUNT(*) FROM complaints WHERE assignment_status = 'Assigned'").fetchone()[0]
    staff_count = conn.execute("SELECT COUNT(*) FROM staff WHERE active = 1").fetchone()[0]

    critical_count = conn.execute("SELECT COUNT(*) FROM complaints WHERE priority = 'Critical' AND status != 'Resolved'").fetchone()[0]
    high_count = conn.execute("SELECT COUNT(*) FROM complaints WHERE priority = 'High' AND status != 'Resolved'").fetchone()[0]
    medium_count = conn.execute("SELECT COUNT(*) FROM complaints WHERE priority = 'Medium' AND status != 'Resolved'").fetchone()[0]
    low_count = conn.execute("SELECT COUNT(*) FROM complaints WHERE priority = 'Low' AND status != 'Resolved'").fetchone()[0]
    needs_review_count = conn.execute("SELECT COUNT(*) FROM complaints WHERE ai_review_status = 'Needs Admin Review'").fetchone()[0]

    stats = {
        "total": total_count,
        "pending": pending_count,
        "in_progress": in_progress_count,
        "resolved": resolved_count,
        "unassigned": unassigned_count,
        "assigned": assigned_count,
        "staff_count": staff_count,
        "critical": critical_count,
        "high": high_count,
        "medium": medium_count,
        "low": low_count,
        "needs_review": needs_review_count,
        "approved_expense_total": round(float(conn.execute("SELECT COALESCE(SUM(total_amount), 0) FROM repair_expenses WHERE approval_status = 'Approved'").fetchone()[0]), 2),
        "paid_expense_total": round(float(conn.execute("SELECT COALESCE(SUM(total_amount), 0) FROM repair_expenses WHERE approval_status = 'Approved' AND payment_status = 'Paid'").fetchone()[0]), 2),
        "pending_expense_count": conn.execute("SELECT COUNT(*) FROM repair_expenses WHERE approval_status = 'Pending'").fetchone()[0],
    }

    priority_counts = {
        "Critical": critical_count,
        "High": high_count,
        "Medium": medium_count,
        "Low": low_count
    }

    # Fetch active Critical and High priority alerts separately so Critical alerts never crowd out High warnings
    critical_rows = conn.execute("""
        SELECT c.*, d.name AS department_name
        FROM complaints c
        LEFT JOIN departments d ON c.assigned_department_id = d.id
        WHERE c.priority = 'Critical' AND c.status != 'Resolved'
        ORDER BY c.id DESC
    """).fetchall()
    high_rows = conn.execute("""
        SELECT c.*, d.name AS department_name
        FROM complaints c
        LEFT JOIN departments d ON c.assigned_department_id = d.id
        WHERE c.priority = 'High' AND c.status != 'Resolved'
        ORDER BY c.id DESC
    """).fetchall()
    critical_alerts = [dict(r) for r in critical_rows]
    high_alerts = [dict(r) for r in high_rows]
    urgent_alerts = critical_alerts + high_alerts

    # 2. Analytics Breakdown by Category
    category_rows = conn.execute("""
        SELECT issue_category, COUNT(*) as count
        FROM complaints
        GROUP BY issue_category
        ORDER BY count DESC
    """).fetchall()

    category_counts = {cat: 0 for cat in VALID_CATEGORIES}
    for row in category_rows:
        cat_name = row["issue_category"]
        if cat_name in category_counts:
            category_counts[cat_name] = row["count"]
        elif cat_name in OLD_CATEGORY_MAP:
            mapped = OLD_CATEGORY_MAP[cat_name]
            category_counts[mapped] = category_counts.get(mapped, 0) + row["count"]

    # 3. Analytics Breakdown by Status
    status_counts = {
        "Pending": pending_count,
        "In Progress": in_progress_count,
        "Resolved": resolved_count
    }

    # 4. Filtered Complaints List joined with staff and departments
    query = """
        SELECT c.*,
               s.name AS staff_name,
               d.name AS department_name,
               d.code AS department_code,
               orig.tracking_id AS duplicate_of_tracking_id,
               COALESCE((SELECT SUM(re.total_amount) FROM repair_expenses re WHERE re.complaint_id = c.id), 0) AS expense_total,
               COALESCE((SELECT SUM(CASE WHEN re.approval_status = 'Approved' THEN re.total_amount ELSE 0 END) FROM repair_expenses re WHERE re.complaint_id = c.id), 0) AS approved_expense_total,
               COALESCE((SELECT COUNT(*) FROM repair_expenses re WHERE re.complaint_id = c.id), 0) AS expense_count
        FROM complaints c
        LEFT JOIN staff s ON c.assigned_staff_id = s.id
        LEFT JOIN departments d ON c.assigned_department_id = d.id
        LEFT JOIN complaints orig ON c.duplicate_of_id = orig.id
        WHERE 1=1
    """
    params = []

    if status_filter in VALID_STATUSES:
        query += " AND c.status = ?"
        params.append(status_filter)

    if category_filter in VALID_CATEGORIES:
        query += " AND c.issue_category = ?"
        params.append(category_filter)

    if priority_filter in ["Critical", "High", "Medium", "Low"]:
        query += " AND c.priority = ?"
        params.append(priority_filter)

    if search_query:
        query += " AND (c.tracking_id LIKE ? OR c.issue_title LIKE ? OR c.student_name LIKE ?)"
        wildcard = f"%{search_query}%"
        params.extend([wildcard, wildcard, wildcard])

    # Sort Critical first, then High, Medium, Low
    query += """
        ORDER BY 
            CASE c.priority
                WHEN 'Critical' THEN 1
                WHEN 'High' THEN 2
                WHEN 'Medium' THEN 3
                WHEN 'Low' THEN 4
                ELSE 5
            END ASC,
            c.id DESC
    """

    rows = conn.execute(query, params).fetchall()
    pending_inspection_rows = conn.execute("""
        SELECT c.*,
               s.name AS staff_name,
               s.email AS staff_email,
               d.name AS department_name
        FROM complaints c
        LEFT JOIN staff s ON c.assigned_staff_id = s.id
        LEFT JOIN departments d ON c.assigned_department_id = d.id
        WHERE c.inspection_status = 'Pending Inspection'
        ORDER BY
            CASE c.priority
                WHEN 'Critical' THEN 1
                WHEN 'High' THEN 2
                WHEN 'Medium' THEN 3
                WHEN 'Low' THEN 4
                ELSE 5
            END ASC,
            c.id DESC
    """).fetchall()
    potential_duplicate_rows = conn.execute("""
        SELECT c.*,
               orig.id AS orig_id,
               orig.tracking_id AS orig_tracking_id,
               orig.issue_title AS orig_title,
               orig.issue_description AS orig_description,
               orig.issue_category AS orig_category,
               orig.campus_location AS orig_location,
               orig.status AS orig_status,
               orig.submitted_at AS orig_submitted_at
        FROM complaints c
        JOIN complaints orig ON c.potential_duplicate_of_id = orig.id
        WHERE c.duplicate_review_status = 'Potential Duplicate'
          AND COALESCE(c.is_duplicate, 0) = 0
        ORDER BY c.id DESC
    """).fetchall()
    linked_duplicate_rows = conn.execute("""
        SELECT c.*,
               orig.tracking_id AS orig_tracking_id,
               orig.issue_title AS orig_title,
               orig.status AS orig_status
        FROM complaints c
        JOIN complaints orig ON c.duplicate_of_id = orig.id
        WHERE COALESCE(c.is_duplicate, 0) = 1
        ORDER BY c.id DESC
        LIMIT 25
    """).fetchall()
    active_staff_rows = conn.execute("""
        SELECT s.id, s.name, s.email, s.staff_code, s.availability, d.name AS department_name,
               (SELECT COUNT(*) FROM complaints c WHERE c.assigned_staff_id = s.id AND c.status != 'Resolved') AS active_tickets
        FROM staff s
        LEFT JOIN departments d ON s.department_id = d.id
        WHERE s.active = 1
        ORDER BY s.name ASC
    """).fetchall()
    conn.close()

    complaints = [dict(row) for row in rows]
    pending_inspections = [dict(row) for row in pending_inspection_rows]
    potential_duplicates = [dict(row) for row in potential_duplicate_rows]
    linked_duplicates = [dict(row) for row in linked_duplicate_rows]
    staff_list = [dict(s) for s in active_staff_rows]

    return render_template(
        "admin_dashboard.html",
        complaints=complaints,
        pending_inspections=pending_inspections,
        pending_inspection_count=len(pending_inspections),
        potential_duplicates=potential_duplicates,
        linked_duplicates=linked_duplicates,
        pending_duplicate_count=len(potential_duplicates),
        staff_list=staff_list,
        stats=stats,
        category_counts=category_counts,
        status_counts=status_counts,
        priority_counts=priority_counts,
        urgent_alerts=urgent_alerts,
        critical_alerts=critical_alerts,
        high_alerts=high_alerts,
        search_query=search_query,
        status_filter=status_filter,
        category_filter=category_filter,
        priority_filter=priority_filter,
        categories=VALID_CATEGORIES,
        admin_username=session.get("admin_username", "Admin"),
        resolution_pct=round((resolved_count / total_count * 100), 1) if total_count > 0 else 0,
        remaining_count=total_count - resolved_count,
        unassigned_count=unassigned_count,
        assigned_count=assigned_count
    )


@app.route("/admin/complaint/<complaint_id>/update", methods=["POST"])
@app.route("/admin/update-status", methods=["POST"])
@admin_required
def admin_update_complaint(complaint_id=None):
    """
    Dedicated endpoint to update status, admin remarks, category, staff assignment,
    and optional priority override (requiring a reason and recording an audit trail entry).
    Supports both URL path ID (/admin/complaint/<id>/update)
    and form data (/admin/update-status).
    """
    target_id = complaint_id or request.form.get("complaint_id") or request.form.get("id")
    new_status = request.form.get("status", "").strip()
    admin_remarks = request.form.get("admin_remarks")
    new_priority = request.form.get("priority", "").strip()
    priority_reason = request.form.get("priority_reason", "").strip()
    new_category = request.form.get("category", "").strip()
    assigned_staff_raw = request.form.get("assigned_staff_id")

    if not target_id:
        if request.headers.get("X-Requested-With") == "XMLHttpRequest" or request.is_json:
            return jsonify({"success": False, "error": "Complaint ID is required", "message": "Complaint ID is required."}), 400
        flash("Error: Missing complaint identifier.", "error")
        return redirect(url_for("admin_dashboard"))

    # If a priority review/change was submitted alongside the status form, validate & audit it first
    prio_msg = ""
    if new_priority:
        p_success, p_message = execute_priority_update(
            target_id,
            new_priority,
            priority_reason,
            session.get("admin_username", "Admin")
        )
        if not p_success:
            if request.headers.get("X-Requested-With") == "XMLHttpRequest" or request.is_json:
                return jsonify({"success": False, "message": p_message}), 400
            flash(p_message, "error")
            return redirect(url_for("admin_dashboard"))
        if "changed from" in p_message:
            prio_msg = " " + p_message

    # Validate & apply category / staff assignment updates if provided from Manage modal
    extra_msg = ""
    if new_category or assigned_staff_raw is not None:
        conn = get_db_connection()
        if str(target_id).isdigit():
            comp_row = conn.execute("SELECT * FROM complaints WHERE id = ?", (int(target_id),)).fetchone()
        else:
            comp_row = conn.execute("SELECT * FROM complaints WHERE tracking_id = ?", (str(target_id).strip(),)).fetchone()
        if comp_row:
            cid_int = comp_row["id"]
            if new_category and new_category in VALID_CATEGORIES and (
                new_category != comp_row["issue_category"]
                or comp_row["ai_review_status"] in ("Needs Admin Review", "Review Required")
            ):
                dept_name = CATEGORY_DEPARTMENT_MAP.get(new_category, comp_row["suggested_department"])
                dept_row = conn.execute("SELECT id FROM departments WHERE name = ?", (dept_name,)).fetchone()
                dept_id = dept_row["id"] if dept_row else comp_row["assigned_department_id"]
                conn.execute("""
                    UPDATE complaints
                    SET issue_category = ?, suggested_department = ?, assigned_department_id = ?, ai_review_status = 'Admin Reviewed'
                    WHERE id = ?
                """, (new_category, dept_name, dept_id, cid_int))
                conn.commit()
                extra_msg += f" Category updated to '{new_category}'."

            if assigned_staff_raw is not None:
                staff_val = assigned_staff_raw.strip()
                if staff_val == "" or staff_val.lower() == "unassigned":
                    if comp_row["assigned_staff_id"] is not None:
                        prev_sid = comp_row["assigned_staff_id"]
                        unassign_complaint(cid_int, conn)
                        create_notification(
                            conn,
                            "staff",
                            prev_sid,
                            "Work Order Unassigned",
                            f"Complaint {comp_row['tracking_id']} was moved back to the Unassigned Queue.",
                            notification_type="assignment",
                            related_type="complaint",
                            related_id=cid_int,
                        )
                        log_activity(
                            conn,
                            "admin",
                            None,
                            "Staff Unassigned",
                            f"Unassigned staff #{prev_sid} from complaint {comp_row['tracking_id']}.",
                            "complaint",
                            cid_int,
                        )
                        conn.commit()
                        extra_msg += " Moved to Unassigned Queue."
                elif staff_val.isdigit():
                    sid = int(staff_val)
                    if sid != comp_row["assigned_staff_id"]:
                        prev_sid = comp_row["assigned_staff_id"]
                        ok_assign, msg_assign = manual_assign_staff(cid_int, sid, conn)
                        if not ok_assign:
                            conn.close()
                            if request.headers.get("X-Requested-With") == "XMLHttpRequest" or request.is_json:
                                return jsonify({"success": False, "message": msg_assign}), 400
                            flash(msg_assign, "error")
                            return redirect(url_for("admin_dashboard"))
                        create_notification(
                            conn,
                            "staff",
                            sid,
                            "New Work Assignment" if not prev_sid else "Reassigned Work Order",
                            f"Complaint {comp_row['tracking_id']}: {comp_row['issue_title']} has been assigned to you.",
                            notification_type="assignment",
                            related_type="complaint",
                            related_id=cid_int,
                        )
                        if prev_sid:
                            create_notification(
                                conn,
                                "staff",
                                prev_sid,
                                "Ticket Reassigned",
                                f"Complaint {comp_row['tracking_id']} was reassigned to another technician.",
                                notification_type="assignment",
                                related_type="complaint",
                                related_id=cid_int,
                            )
                        log_activity(
                            conn,
                            "admin",
                            None,
                            "Staff Assigned",
                            f"Assigned complaint {comp_row['tracking_id']} to staff #{sid}" + (f" (reassigned from #{prev_sid})" if prev_sid else ""),
                            "complaint",
                            cid_int,
                        )
                        conn.commit()
                        extra_msg += f" {msg_assign}"
        conn.close()

    success, message = execute_status_update(target_id, new_status, admin_remarks)
    full_message = (message + prio_msg + extra_msg).strip() if success else message

    # Handle AJAX response if requested
    if request.headers.get("X-Requested-With") == "XMLHttpRequest" or request.is_json:
        cid_lookup = int(target_id) if str(target_id).isdigit() else None
        if cid_lookup is None:
            conn_lookup = get_db_connection()
            row_lookup = conn_lookup.execute("SELECT id FROM complaints WHERE tracking_id = ?", (str(target_id).strip(),)).fetchone()
            conn_lookup.close()
            if row_lookup:
                cid_lookup = row_lookup["id"]
        live_metrics = get_admin_live_metrics(cid_lookup) if success else None
        payload = {
            "success": success,
            "message": full_message,
            "status": new_status,
            "admin_remarks": admin_remarks,
            "priority": new_priority or None,
            "category": new_category or None
        }
        if live_metrics:
            payload.update(live_metrics)
        return jsonify(payload), (200 if success else 400)

    # Standard browser form submission
    flash(full_message, "success" if success else "error")
    return redirect(url_for("admin_dashboard") + "#complaintsTableSection")


@app.route("/admin/complaint/<complaint_id>/priority", methods=["POST"])
@admin_required
def admin_change_priority(complaint_id):
    """Dedicated endpoint for administrator priority override with mandatory audit reason."""
    new_priority = request.form.get("priority", "").strip()
    reason = request.form.get("priority_reason", "").strip()
    admin_user = session.get("admin_username", "Admin")

    success, msg = execute_priority_update(complaint_id, new_priority, reason, admin_user)
    if request.headers.get("X-Requested-With") == "XMLHttpRequest" or request.is_json:
        return jsonify({"success": success, "message": msg}), (200 if success else 400)
    flash(msg, "success" if success else "error")
    return redirect(request.referrer or url_for("admin_dashboard"))


@app.route("/admin/complaint/<int:complaint_id>/priority-history")
@admin_required
def admin_priority_history(complaint_id):
    """Returns priority evaluation source and administrator override audit history."""
    conn = get_db_connection()
    comp = conn.execute(
        "SELECT id, tracking_id, priority, priority_source, ai_review_status FROM complaints WHERE id = ?",
        (complaint_id,)
    ).fetchone()
    logs = conn.execute("""
        SELECT previous_priority, new_priority, admin_username, change_reason, changed_at
        FROM priority_audit_logs
        WHERE complaint_id = ?
        ORDER BY id DESC
    """, (complaint_id,)).fetchall()
    conn.close()

    if not comp:
        return jsonify({"error": "Complaint not found"}), 404

    return jsonify({
        "complaint": dict(comp),
        "history": [dict(r) for r in logs]
    })


@app.route("/admin/complaint/<int:complaint_id>/inspect", methods=["POST"])
@admin_required
def admin_inspect_complaint(complaint_id):
    """
    Allows an administrator to inspect completed staff work:
    - action == 'approve': sets status='Resolved', inspection_status='Approved', work_progress=100
    - action == 'rework': sets status='In Progress', inspection_status='Rework Requested', increments rework_count
    Requires inspection_remarks and records inspected_by and inspected_at.
    """
    action = request.form.get("action", "").strip().lower()
    inspection_remarks = request.form.get("inspection_remarks", "").strip()
    admin_user = session.get("admin_username", "Admin")
    is_ajax = request.headers.get("X-Requested-With") == "XMLHttpRequest" or request.is_json

    if action not in ("approve", "rework"):
        msg = "Invalid inspection action. Choose 'approve' or 'rework'."
        if is_ajax:
            return jsonify({"success": False, "message": msg}), 400
        flash(msg, "error")
        return redirect(url_for("admin_dashboard"))

    if not inspection_remarks:
        msg = "Inspection remarks are required when approving or requesting rework."
        if is_ajax:
            return jsonify({"success": False, "message": msg}), 400
        flash(msg, "error")
        return redirect(url_for("admin_dashboard") + "#pendingInspectionsSection")

    conn = get_db_connection()
    comp = conn.execute("SELECT * FROM complaints WHERE id = ?", (complaint_id,)).fetchone()
    if not comp:
        conn.close()
        msg = f"Complaint #{complaint_id} not found."
        if is_ajax:
            return jsonify({"success": False, "message": msg}), 404
        flash(msg, "error")
        return redirect(url_for("admin_dashboard"))

    now_str = datetime.now().strftime("%B %d, %Y at %I:%M %p")
    if action == "approve":
        conn.execute("""
            UPDATE complaints
            SET status = 'Resolved',
                inspection_status = 'Approved',
                inspection_remarks = ?,
                inspected_by = ?,
                inspected_at = ?,
                work_progress = 100,
                updated_at = ?
            WHERE id = ?
        """, (inspection_remarks, admin_user, now_str, now_str, complaint_id))
        msg = f"Work order #{comp['tracking_id']} approved and marked Resolved."
    else:
        conn.execute("""
            UPDATE complaints
            SET status = 'In Progress',
                inspection_status = 'Rework Requested',
                inspection_remarks = ?,
                inspected_by = ?,
                inspected_at = ?,
                rework_count = COALESCE(rework_count, 0) + 1,
                work_progress = 60,
                updated_at = ?
            WHERE id = ?
        """, (inspection_remarks, admin_user, now_str, now_str, complaint_id))
        msg = f"Rework requested for #{comp['tracking_id']}. Ticket returned to In Progress."

    if action == "approve":
        if comp["student_id"]:
            create_notification(
                conn,
                "student",
                comp["student_id"],
                "Complaint Resolved",
                f"Your complaint {comp['tracking_id']} passed Admin inspection and is now Resolved.",
                notification_type="status",
                related_type="complaint",
                related_id=complaint_id,
            )
        if comp["assigned_staff_id"]:
            create_notification(
                conn,
                "staff",
                comp["assigned_staff_id"],
                "Work Inspection Approved",
                f"Your completed work for {comp['tracking_id']} was approved by {admin_user}.",
                notification_type="inspection",
                related_type="complaint",
                related_id=complaint_id,
            )
        log_activity(
            conn,
            "admin",
            None,
            "Inspection Approved",
            f"Approved completed work for {comp['tracking_id']} and marked Resolved.",
            "complaint",
            complaint_id,
        )
        conn.execute("""
            UPDATE notifications
            SET is_read = 1
            WHERE recipient_role = 'admin'
              AND notification_type = 'urgent'
              AND related_type = 'complaint'
              AND related_id = ?
        """, (complaint_id,))
    else:
        if comp["assigned_staff_id"]:
            create_notification(
                conn,
                "staff",
                comp["assigned_staff_id"],
                "Rework Requested by Admin",
                f"Admin requested rework for {comp['tracking_id']}: {inspection_remarks}",
                notification_type="inspection",
                related_type="complaint",
                related_id=complaint_id,
            )
        if comp["student_id"]:
            create_notification(
                conn,
                "student",
                comp["student_id"],
                "Complaint Rework Scheduled",
                f"Additional repair verification was requested for {comp['tracking_id']}.",
                notification_type="status",
                related_type="complaint",
                related_id=complaint_id,
            )
        log_activity(
            conn,
            "admin",
            None,
            "Inspection Rework Requested",
            f"Requested rework for {comp['tracking_id']}.",
            "complaint",
            complaint_id,
        )

    conn.commit()
    conn.close()

    if is_ajax:
        return jsonify({"success": True, "message": msg}), 200
    flash(msg, "success")
    return redirect(url_for("admin_dashboard") + "#pendingInspectionsSection")


@app.route("/admin/complaint/<int:complaint_id>/duplicate-review", methods=["POST"])
@admin_required
def admin_duplicate_review(complaint_id):
    """
    Allows an administrator to confirm a duplicate link or mark two complaints as separate.
    - action == 'confirm': sets is_duplicate = 1, saves duplicate_of_id, preserves both complaints
    - action == 'separate': keeps is_duplicate = 0, sets duplicate_of_id = NULL, duplicate_review_status = 'Kept Separate'
    """
    action = request.form.get("action", "").strip().lower()
    duplicate_of_raw = request.form.get("duplicate_of_id", "").strip()
    is_ajax = request.headers.get("X-Requested-With") == "XMLHttpRequest" or request.is_json

    if action not in ("confirm", "separate"):
        msg = "Invalid duplicate review action. Choose 'confirm' or 'separate'."
        if is_ajax:
            return jsonify({"success": False, "message": msg}), 400
        flash(msg, "error")
        return redirect(url_for("admin_dashboard") + "#duplicateReviewSection")

    conn = get_db_connection()
    comp = conn.execute("SELECT * FROM complaints WHERE id = ?", (complaint_id,)).fetchone()
    if not comp:
        conn.close()
        msg = f"Complaint #{complaint_id} not found."
        if is_ajax:
            return jsonify({"success": False, "message": msg}), 404
        flash(msg, "error")
        return redirect(url_for("admin_dashboard") + "#duplicateReviewSection")

    now_str = datetime.now().strftime("%B %d, %Y at %I:%M %p")
    already_processed = False
    linked_item = None

    if action == "confirm":
        target_parent_id = int(duplicate_of_raw) if duplicate_of_raw.isdigit() else comp["potential_duplicate_of_id"]
        if not target_parent_id or target_parent_id == complaint_id:
            conn.close()
            msg = "A valid original complaint ID (different from this complaint) is required to link duplicates."
            if is_ajax:
                return jsonify({"success": False, "message": msg}), 400
            flash(msg, "error")
            return redirect(url_for("admin_dashboard") + "#duplicateReviewSection")

        parent_row = conn.execute("SELECT id, tracking_id FROM complaints WHERE id = ?", (target_parent_id,)).fetchone()
        if not parent_row:
            conn.close()
            msg = f"Original complaint #{target_parent_id} was not found."
            if is_ajax:
                return jsonify({"success": False, "message": msg}), 404
            flash(msg, "error")
            return redirect(url_for("admin_dashboard") + "#duplicateReviewSection")

        if comp["is_duplicate"] == 1 and comp["duplicate_of_id"] == parent_row["id"]:
            already_processed = True
        else:
            conn.execute("""
                UPDATE complaints
                SET is_duplicate = 1,
                    duplicate_of_id = ?,
                    duplicate_review_status = 'Confirmed Duplicate',
                    updated_at = ?
                WHERE id = ?
            """, (parent_row["id"], now_str, complaint_id))
        msg = f"Confirmed #{comp['tracking_id']} as duplicate of #{parent_row['tracking_id']} (both records preserved)."
        linked_item = {
            "id": complaint_id,
            "tracking_id": comp["tracking_id"],
            "issue_title": comp["issue_title"],
            "orig_tracking_id": parent_row["tracking_id"],
            "similarity_pct": int(round((comp["duplicate_score"] or 0) * 100)),
        }
    else:
        if comp["is_duplicate"] == 0 and comp["duplicate_of_id"] is None and comp["duplicate_review_status"] == "Kept Separate":
            already_processed = True
        else:
            conn.execute("""
                UPDATE complaints
                SET is_duplicate = 0,
                    duplicate_of_id = NULL,
                    duplicate_review_status = 'Kept Separate',
                    updated_at = ?
                WHERE id = ?
            """, (now_str, complaint_id))
        msg = f"Marked #{comp['tracking_id']} as an independent complaint (Kept Separate)."

    if not already_processed:
        log_activity(
            conn,
            "admin",
            None,
            "Duplicate Confirmed" if action == "confirm" else "Duplicate Rejected",
            msg,
            "complaint",
            complaint_id,
        )
        conn.commit()

    pending_dup_count = conn.execute("""
        SELECT COUNT(*) FROM complaints c
        JOIN complaints orig ON c.potential_duplicate_of_id = orig.id
        WHERE c.duplicate_review_status = 'Potential Duplicate'
          AND COALESCE(c.is_duplicate, 0) = 0
    """).fetchone()[0]
    conn.close()

    if is_ajax:
        return jsonify({
            "success": True,
            "action": action,
            "complaint_id": complaint_id,
            "pending_duplicate_count": pending_dup_count,
            "linked_item": linked_item,
            "message": msg,
        }), 200
    flash(msg, "success")
    return redirect(url_for("admin_dashboard") + "#duplicateReviewSection")


# -------------------------------------------------------------
# Smart Campus Management Sections: Staff, Departments, Queues
# -------------------------------------------------------------

@app.route("/admin/staff")
@admin_required
def admin_staff():
    """Staff Management section: view, add, edit staff, skills, and availability."""
    conn = get_db_connection()
    staff_rows = conn.execute("""
        SELECT s.*,
               d.name AS department_name,
               d.code AS department_code,
               (SELECT COUNT(*) FROM complaints WHERE assigned_staff_id = s.id AND status != 'Resolved') AS active_tickets,
               (SELECT COUNT(*) FROM complaints WHERE assigned_staff_id = s.id) AS total_tickets
        FROM staff s
        LEFT JOIN departments d ON s.department_id = d.id
        ORDER BY s.id DESC
    """).fetchall()

    departments = conn.execute("SELECT * FROM departments ORDER BY name ASC").fetchall()
    conn.close()

    return render_template(
        "admin_staff.html",
        staff_list=[dict(r) for r in staff_rows],
        departments=[dict(d) for d in departments],
        admin_username=session.get("admin_username", "Admin")
    )


@app.route("/admin/staff/add", methods=["POST"])
@admin_required
def admin_staff_add():
    """Register actual staff member with staff ID, login password, department, skills, and availability."""
    name = request.form.get("name", "").strip()
    email = request.form.get("email", "").strip()
    staff_code = request.form.get("staff_code", "").strip().upper()
    password = request.form.get("password", "")
    phone = request.form.get("phone", "").strip()
    department_id = request.form.get("department_id")
    skills = request.form.get("skills", "").strip()
    availability = request.form.get("availability", "Available").strip()

    if not name or not email or not department_id:
        flash("Name, Email, and Department are required.", "error")
        return redirect(url_for("admin_staff"))

    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    password_hash = generate_password_hash(password) if password else ""
    conn = get_db_connection()
    try:
        cursor = conn.cursor()
        cursor.execute("""
            INSERT INTO staff (name, email, staff_code, password_hash, phone, department_id, skills, availability, active, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1, ?)
        """, (name, email, staff_code, password_hash, phone, int(department_id), skills, availability, now_str))
        new_id = cursor.lastrowid
        if not staff_code:
            generated_code = f"STF-{new_id:03d}"
            cursor.execute("UPDATE staff SET staff_code = ? WHERE id = ?", (generated_code, new_id))
        conn.commit()
        flash(f"Staff member '{name}' added successfully.", "success")
    except sqlite3.IntegrityError:
        flash(f"A staff member with email '{email}' already exists.", "error")
    finally:
        conn.close()

    return redirect(url_for("admin_staff"))


@app.route("/admin/staff/<int:staff_id>/edit", methods=["POST"])
@admin_required
def admin_staff_edit(staff_id):
    """Edit existing staff member details, login ID/password, department, skills, and availability."""
    name = request.form.get("name", "").strip()
    email = request.form.get("email", "").strip()
    staff_code = request.form.get("staff_code", "").strip().upper()
    password = request.form.get("password", "")
    phone = request.form.get("phone", "").strip()
    department_id = request.form.get("department_id")
    skills = request.form.get("skills", "").strip()
    availability = request.form.get("availability", "Available").strip()
    active = 1 if request.form.get("active") else 0

    if not name or not email or not department_id:
        flash("Name, Email, and Department are required.", "error")
        return redirect(url_for("admin_staff"))

    conn = get_db_connection()
    try:
        if password:
            conn.execute("""
                UPDATE staff
                SET name = ?, email = ?, staff_code = ?, password_hash = ?, phone = ?, department_id = ?, skills = ?, availability = ?, active = ?
                WHERE id = ?
            """, (name, email, staff_code, generate_password_hash(password), phone, int(department_id), skills, availability, active, staff_id))
        else:
            conn.execute("""
                UPDATE staff
                SET name = ?, email = ?, staff_code = ?, phone = ?, department_id = ?, skills = ?, availability = ?, active = ?
                WHERE id = ?
            """, (name, email, staff_code, phone, int(department_id), skills, availability, active, staff_id))
        conn.commit()
        flash(f"Staff member '{name}' updated successfully.", "success")
    except sqlite3.IntegrityError:
        flash(f"A staff member with email '{email}' already exists.", "error")
    finally:
        conn.close()

    return redirect(url_for("admin_staff"))


# -------------------------------------------------------------
# Admin Student Account Management Routes
# -------------------------------------------------------------

@app.route("/admin/students")
@admin_required
def admin_students():
    """Student Account Management section: Admin registers and manages student logins."""
    conn = get_db_connection()
    students = conn.execute("""
        SELECT st.*,
               (SELECT COUNT(*) FROM complaints c WHERE c.student_id = st.id OR LOWER(c.student_email) = LOWER(st.email)) AS ticket_count
        FROM students st
        ORDER BY st.id DESC
    """).fetchall()
    conn.close()

    return render_template(
        "admin_students.html",
        students=[dict(s) for s in students],
        admin_username=session.get("admin_username", "Admin")
    )


@app.route("/admin/students/add", methods=["POST"])
@admin_required
def admin_students_add():
    """Allows Admin to securely register a real student account with hashed password."""
    college_id = request.form.get("college_id", "").strip().upper()
    name = request.form.get("name", "").strip()
    email = request.form.get("email", "").strip()
    department = request.form.get("department", "").strip()
    password = request.form.get("password", "")

    if not college_id or not name or not email or not password:
        flash("College ID, Full Name, Email, and Password are required.", "error")
        return redirect(url_for("admin_students"))

    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    conn = get_db_connection()
    try:
        conn.execute("""
            INSERT INTO students (college_id, name, email, department, password_hash, active, created_at)
            VALUES (?, ?, ?, ?, ?, 1, ?)
        """, (college_id, name, email, department, generate_password_hash(password), now_str))
        conn.commit()
        flash(f"Student account for '{name}' ({college_id}) created successfully.", "success")
    except sqlite3.IntegrityError:
        flash("A student with this College ID or Email already exists.", "error")
    finally:
        conn.close()

    return redirect(url_for("admin_students"))


@app.route("/admin/students/<int:student_id>/edit", methods=["POST"])
@admin_required
def admin_students_edit(student_id):
    """Allows Admin to update student details or reset student password."""
    college_id = request.form.get("college_id", "").strip().upper()
    name = request.form.get("name", "").strip()
    email = request.form.get("email", "").strip()
    department = request.form.get("department", "").strip()
    password = request.form.get("password", "")
    active = 1 if request.form.get("active") else 0

    if not college_id or not name or not email:
        flash("College ID, Name, and Email are required.", "error")
        return redirect(url_for("admin_students"))

    conn = get_db_connection()
    try:
        if password:
            conn.execute("""
                UPDATE students
                SET college_id = ?, name = ?, email = ?, department = ?, password_hash = ?, active = ?
                WHERE id = ?
            """, (college_id, name, email, department, generate_password_hash(password), active, student_id))
        else:
            conn.execute("""
                UPDATE students
                SET college_id = ?, name = ?, email = ?, department = ?, active = ?
                WHERE id = ?
            """, (college_id, name, email, department, active, student_id))
        conn.commit()
        flash(f"Student account '{name}' updated successfully.", "success")
    except sqlite3.IntegrityError:
        flash("Another student already uses this College ID or Email.", "error")
    finally:
        conn.close()

    return redirect(url_for("admin_students"))


def _parse_xlsx_rows(file_bytes):
    """Minimal stdlib-only .xlsx reader returning rows of cell strings from the first sheet."""
    import zipfile
    import xml.etree.ElementTree as ET

    with zipfile.ZipFile(io.BytesIO(file_bytes)) as zf:
        shared_strings = []
        if "xl/sharedStrings.xml" in zf.namelist():
            sst_root = ET.fromstring(zf.read("xl/sharedStrings.xml"))
            for si in sst_root.iter():
                if si.tag.endswith("}si") or si.tag == "si":
                    parts = [t.text or "" for t in si.iter() if t.tag.endswith("}t") or t.tag == "t"]
                    shared_strings.append("".join(parts))

        sheet_name = "xl/worksheets/sheet1.xml"
        if sheet_name not in zf.namelist():
            candidates = sorted(n for n in zf.namelist() if n.startswith("xl/worksheets/sheet") and n.endswith(".xml"))
            if not candidates:
                return []
            sheet_name = candidates[0]

        sheet_root = ET.fromstring(zf.read(sheet_name))
        rows = []
        for row_el in sheet_root.iter():
            if not (row_el.tag.endswith("}row") or row_el.tag == "row"):
                continue
            row_cells = {}
            max_col = -1
            for c_el in row_el:
                if not (c_el.tag.endswith("}c") or c_el.tag == "c"):
                    continue
                ref = c_el.attrib.get("r", "")
                col_idx = 0
                for ch in ref:
                    if ch.isalpha():
                        col_idx = col_idx * 26 + (ord(ch.upper()) - ord("A") + 1)
                    else:
                        break
                col_idx = max(0, col_idx - 1) if ref else (max_col + 1)
                max_col = max(max_col, col_idx)

                cell_type = c_el.attrib.get("t", "")
                val = ""
                if cell_type == "inlineStr":
                    val = "".join(t.text or "" for t in c_el.iter() if t.tag.endswith("}t") or t.tag == "t")
                else:
                    v_el = next((ch for ch in c_el if ch.tag.endswith("}v") or ch.tag == "v"), None)
                    if v_el is not None and v_el.text is not None:
                        if cell_type == "s":
                            idx = int(v_el.text)
                            val = shared_strings[idx] if 0 <= idx < len(shared_strings) else ""
                        else:
                            val = v_el.text
                row_cells[col_idx] = val.strip()
            if row_cells:
                rows.append([row_cells.get(i, "") for i in range(max_col + 1)])
        return rows


@app.route("/admin/students/import", methods=["POST"])
@admin_required
def admin_students_import():
    """Imports student accounts from an uploaded .xlsx or .csv file without duplicating existing USNs."""
    upload = request.files.get("student_file")
    if not upload or not upload.filename:
        flash("Please choose an .xlsx or .csv student list file.", "error")
        return redirect(url_for("admin_students"))

    filename = secure_filename(upload.filename).lower()
    if not (filename.endswith(".xlsx") or filename.endswith(".csv")):
        flash("Unsupported file type. Please upload an .xlsx or .csv file.", "error")
        return redirect(url_for("admin_students"))

    raw_bytes = upload.read()
    try:
        if filename.endswith(".xlsx"):
            rows = _parse_xlsx_rows(raw_bytes)
        else:
            text_stream = io.StringIO(raw_bytes.decode("utf-8-sig", errors="replace"))
            rows = [[cell.strip() for cell in r] for r in csv.reader(text_stream)]
    except Exception:
        flash("Could not read the uploaded student file. Please verify the file format.", "error")
        return redirect(url_for("admin_students"))

    if len(rows) < 2:
        flash("The uploaded file contains no student rows.", "error")
        return redirect(url_for("admin_students"))

    headers = [h.strip().lower() for h in rows[0]]
    def _find_col(candidates):
        for idx, h in enumerate(headers):
            if any(c in h for c in candidates):
                return idx
        return None

    usn_idx = _find_col(["usn", "college_id", "college id", "roll"])
    name_idx = _find_col(["student name", "name"])
    branch_idx = _find_col(["branch", "department", "dept"])
    email_idx = _find_col(["email"])

    if usn_idx is None or name_idx is None:
        flash("Missing required columns. Expected 'USN' and 'Student Name' headers.", "error")
        return redirect(url_for("admin_students"))

    conn = get_db_connection()
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    inserted = 0
    skipped = 0
    try:
        for r in rows[1:]:
            usn = (r[usn_idx] if usn_idx < len(r) else "").strip().upper()
            name = (r[name_idx] if name_idx < len(r) else "").strip().upper()
            if not usn or not name:
                continue
            dept = (r[branch_idx] if branch_idx is not None and branch_idx < len(r) else "").strip().upper()
            email = (r[email_idx] if email_idx is not None and email_idx < len(r) else "").strip().lower()
            if not email:
                email = f"{usn.lower()}@anjuman.edu"

            existing = conn.execute(
                "SELECT id FROM students WHERE LOWER(college_id) = LOWER(?) OR LOWER(email) = LOWER(?)",
                (usn, email),
            ).fetchone()
            if existing:
                skipped += 1
                continue

            conn.execute(
                """
                INSERT INTO students (college_id, name, email, department, password_hash, active, created_at)
                VALUES (?, ?, ?, ?, ?, 1, ?)
                """,
                (usn, name, email, dept, generate_password_hash(usn), now_str),
            )
            inserted += 1

        log_activity(
            conn,
            "admin",
            None,
            "Bulk Student Import",
            f"Imported {inserted} student account(s) ({skipped} existing skipped).",
            "student",
            None,
        )
        conn.commit()
        flash(f"Imported {inserted} student account(s) successfully ({skipped} already existed).", "success")
    except Exception:
        conn.rollback()
        flash("Student import failed and was rolled back.", "error")
    finally:
        conn.close()

    return redirect(url_for("admin_students"))


@app.route("/admin/students/<int:student_id>/toggle-status", methods=["POST"])
@admin_required
def admin_students_toggle(student_id):
    """Activates or deactivates a student login account."""
    conn = get_db_connection()
    student = conn.execute("SELECT * FROM students WHERE id = ?", (student_id,)).fetchone()
    if student:
        new_active = 0 if student["active"] == 1 else 1
        conn.execute("UPDATE students SET active = ? WHERE id = ?", (new_active, student_id))
        conn.commit()
        state_lbl = "Activated" if new_active == 1 else "Deactivated"
        flash(f"Student account '{student['name']}' {state_lbl}.", "success")
    conn.close()
    return redirect(url_for("admin_students"))


@app.route("/admin/staff/<int:staff_id>/toggle-status", methods=["POST"])
@admin_required
def admin_staff_toggle_status(staff_id):
    """Quick toggle staff availability: Available -> Busy -> On Leave."""
    conn = get_db_connection()
    staff = conn.execute("SELECT * FROM staff WHERE id = ?", (staff_id,)).fetchone()
    if staff:
        curr = staff["availability"]
        nxt = "Busy" if curr == "Available" else ("On Leave" if curr == "Busy" else "Available")
        conn.execute("UPDATE staff SET availability = ? WHERE id = ?", (nxt, staff_id))
        conn.commit()
        flash(f"Availability for '{staff['name']}' set to '{nxt}'.", "success")
    conn.close()
    return redirect(url_for("admin_staff"))


@app.route("/admin/departments")
@admin_required
def admin_departments():
    """Department Management section: view and manage campus facilities departments."""
    conn = get_db_connection()
    dept_rows = conn.execute("""
        SELECT d.*,
               (SELECT COUNT(*) FROM staff WHERE department_id = d.id) AS staff_count,
               (SELECT COUNT(*) FROM complaints WHERE assigned_department_id = d.id AND status != 'Resolved') AS active_tickets,
               (SELECT COUNT(*) FROM complaints WHERE assigned_department_id = d.id) AS total_tickets
        FROM departments d
        ORDER BY d.id ASC
    """).fetchall()
    conn.close()

    return render_template(
        "admin_departments.html",
        departments=[dict(r) for r in dept_rows],
        admin_username=session.get("admin_username", "Admin")
    )


@app.route("/admin/departments/add", methods=["POST"])
@admin_required
def admin_department_add():
    """Add a new campus facilities department."""
    name = request.form.get("name", "").strip()
    code = request.form.get("code", "").strip().upper()
    description = request.form.get("description", "").strip()

    if not name or not code:
        flash("Department Name and Code are required.", "error")
        return redirect(url_for("admin_departments"))

    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    conn = get_db_connection()
    try:
        conn.execute("""
            INSERT INTO departments (name, code, description, created_at)
            VALUES (?, ?, ?, ?)
        """, (name, code, description, now_str))
        conn.commit()
        flash(f"Department '{name}' ({code}) created successfully.", "success")
    except sqlite3.IntegrityError:
        flash("A department with this Name or Code already exists.", "error")
    finally:
        conn.close()

    return redirect(url_for("admin_departments"))


@app.route("/admin/departments/<int:dept_id>/edit", methods=["POST"])
@admin_required
def admin_department_edit(dept_id):
    """Edit existing department details."""
    name = request.form.get("name", "").strip()
    code = request.form.get("code", "").strip().upper()
    description = request.form.get("description", "").strip()

    conn = get_db_connection()
    try:
        conn.execute("""
            UPDATE departments
            SET name = ?, code = ?, description = ?
            WHERE id = ?
        """, (name, code, description, dept_id))
        conn.commit()
        flash(f"Department '{name}' updated successfully.", "success")
    except sqlite3.IntegrityError:
        flash("A department with this Name or Code already exists.", "error")
    finally:
        conn.close()

    return redirect(url_for("admin_departments"))


@app.route("/admin/categories")
@admin_required
def admin_categories():
    """Issue Categories & AI Rules Overview."""
    conn = get_db_connection()
    cat_counts = {}
    for cat in VALID_CATEGORIES:
        cnt = conn.execute("""
            SELECT COUNT(*) FROM complaints
            WHERE predicted_category = ? OR issue_category = ?
        """, (cat, cat)).fetchone()[0]
        cat_counts[cat] = cnt
    conn.close()

    return render_template(
        "admin_categories.html",
        categories=VALID_CATEGORIES,
        category_dept_map=CATEGORY_DEPARTMENT_MAP,
        cat_counts=cat_counts,
        admin_username=session.get("admin_username", "Admin")
    )


@app.route("/admin/unassigned")
@admin_required
def admin_unassigned():
    """Unassigned Complaints Queue: triage, auto-match, and manual staff assignment."""
    conn = get_db_connection()
    rows = conn.execute("""
        SELECT c.*,
               d.name AS department_name,
               d.code AS department_code
        FROM complaints c
        LEFT JOIN departments d ON c.assigned_department_id = d.id
        WHERE c.assignment_status = 'Unassigned'
        ORDER BY
            CASE c.priority
                WHEN 'Critical' THEN 1
                WHEN 'High' THEN 2
                WHEN 'Medium' THEN 3
                WHEN 'Low' THEN 4
                ELSE 5
            END ASC,
            c.id DESC
    """).fetchall()

    # Active staff for assignment dropdown
    staff_rows = conn.execute("""
        SELECT s.*, d.name AS department_name,
               (SELECT COUNT(*) FROM complaints c WHERE c.assigned_staff_id = s.id AND c.status != 'Resolved') AS active_tickets
        FROM staff s
        LEFT JOIN departments d ON s.department_id = d.id
        WHERE s.active = 1
        ORDER BY s.name ASC
    """).fetchall()
    conn.close()

    return render_template(
        "admin_unassigned.html",
        complaints=[dict(r) for r in rows],
        staff_list=[dict(s) for s in staff_rows],
        admin_username=session.get("admin_username", "Admin")
    )


@app.route("/admin/api/urgent-alerts")
@admin_required
def admin_api_urgent_alerts():
    """Returns active unresolved Critical and High complaints and live priority/status stats."""
    live = get_admin_live_metrics()
    return jsonify({
        "count": live["urgent_count"],
        "critical_count": live["critical_count"],
        "high_count": live["high_count"],
        "alerts": live["urgent_alerts"],
        "critical_alerts": live["critical_alerts"],
        "high_alerts": live["high_alerts"],
        "stats": live["stats"]
    })


@app.route("/admin/assigned")
@admin_required
def admin_assigned():
    """Assigned Complaints: track active work orders, reassign, or unassign."""
    conn = get_db_connection()
    rows = conn.execute("""
        SELECT c.*,
               s.name AS staff_name,
               s.email AS staff_email,
               d.name AS department_name,
               d.code AS department_code
        FROM complaints c
        LEFT JOIN staff s ON c.assigned_staff_id = s.id
        LEFT JOIN departments d ON c.assigned_department_id = d.id
        WHERE c.assignment_status = 'Assigned'
        ORDER BY
            CASE c.priority
                WHEN 'Critical' THEN 1
                WHEN 'High' THEN 2
                WHEN 'Medium' THEN 3
                WHEN 'Low' THEN 4
                ELSE 5
            END ASC,
            c.id DESC
    """).fetchall()

    staff_rows = conn.execute("""
        SELECT s.*, d.name AS department_name,
               (SELECT COUNT(*) FROM complaints c WHERE c.assigned_staff_id = s.id AND c.status != 'Resolved') AS active_tickets
        FROM staff s
        LEFT JOIN departments d ON s.department_id = d.id
        WHERE s.active = 1
        ORDER BY s.name ASC
    """).fetchall()
    conn.close()

    return render_template(
        "admin_assigned.html",
        complaints=[dict(r) for r in rows],
        staff_list=[dict(s) for s in staff_rows],
        admin_username=session.get("admin_username", "Admin")
    )


@app.route("/admin/complaint/<int:complaint_id>/auto-assign", methods=["POST"])
@admin_required
def admin_auto_assign(complaint_id):
    """Triggers smart matching algorithm by priority, department, skills, and availability."""
    conn = get_db_connection()
    comp = conn.execute("SELECT tracking_id, issue_title, assigned_staff_id FROM complaints WHERE id = ?", (complaint_id,)).fetchone()
    success, message, assigned_id = match_and_assign_staff(complaint_id, conn)
    if success and assigned_id and comp:
        create_notification(
            conn,
            "staff",
            assigned_id,
            "New Work Assignment",
            f"Complaint {comp['tracking_id']}: {comp['issue_title']} was assigned to you.",
            notification_type="assignment",
            related_type="complaint",
            related_id=complaint_id,
        )
        log_activity(
            conn,
            "admin",
            None,
            "Staff Assigned",
            f"Auto-assigned {comp['tracking_id']} to staff #{assigned_id}.",
            "complaint",
            complaint_id,
        )
        conn.commit()
    conn.close()
    flash(message, "success" if success else "warning")
    return redirect(request.referrer or url_for("admin_unassigned"))


@app.route("/admin/unassigned/auto-assign-priority", methods=["POST"])
@admin_required
def admin_auto_assign_priority_queue():
    """Processes all unassigned complaints in strict priority order: Critical -> High -> Medium -> Low."""
    conn = get_db_connection()
    before_unassigned = {
        row["id"]: row["tracking_id"]
        for row in conn.execute("SELECT id, tracking_id FROM complaints WHERE assigned_staff_id IS NULL").fetchall()
    }
    summary = assign_priority_queue(conn)
    if before_unassigned:
        placeholders = ",".join("?" for _ in before_unassigned)
        newly_assigned = conn.execute(
            f"SELECT id, tracking_id, issue_title, assigned_staff_id FROM complaints WHERE id IN ({placeholders}) AND assigned_staff_id IS NOT NULL",
            list(before_unassigned.keys()),
        ).fetchall()
        for row in newly_assigned:
            create_notification(
                conn,
                "staff",
                row["assigned_staff_id"],
                "New Priority Work Assignment",
                f"Priority Dispatch assigned {row['tracking_id']}: {row['issue_title']} to you.",
                notification_type="assignment",
                related_type="complaint",
                related_id=row["id"],
            )
            log_activity(
                conn,
                "admin",
                None,
                "Staff Assigned",
                f"Priority Dispatch assigned {row['tracking_id']} to staff #{row['assigned_staff_id']}.",
                "complaint",
                row["id"],
            )
        if newly_assigned:
            conn.commit()
    conn.close()
    flash(
        f"Priority Dispatch completed: assigned {summary['assigned']} of {summary['processed']} unassigned tickets (Critical & High prioritized first).",
        "success" if summary["assigned"] > 0 else "info"
    )
    return redirect(url_for("admin_unassigned"))


@app.route("/admin/complaint/<int:complaint_id>/assign", methods=["POST"])
@admin_required
def admin_manual_assign(complaint_id):
    """Manually assigns a complaint to a selected staff member."""
    staff_id = request.form.get("staff_id")
    if not staff_id:
        flash("Please select a staff member to assign.", "error")
        return redirect(request.referrer or url_for("admin_unassigned"))

    conn = get_db_connection()
    comp = conn.execute("SELECT tracking_id, issue_title, assigned_staff_id FROM complaints WHERE id = ?", (complaint_id,)).fetchone()
    prev_sid = comp["assigned_staff_id"] if comp else None
    new_sid = int(staff_id)
    success, message = manual_assign_staff(complaint_id, new_sid, conn)
    if success and comp:
        create_notification(
            conn,
            "staff",
            new_sid,
            "New Work Assignment" if not prev_sid else "Work Order Reassigned",
            f"Complaint {comp['tracking_id']}: {comp['issue_title']} has been assigned to you.",
            notification_type="assignment",
            related_type="complaint",
            related_id=complaint_id,
        )
        if prev_sid and prev_sid != new_sid:
            create_notification(
                conn,
                "staff",
                prev_sid,
                "Work Order Reassigned",
                f"Complaint {comp['tracking_id']} was reassigned to another staff member.",
                notification_type="assignment",
                related_type="complaint",
                related_id=complaint_id,
            )
        log_activity(
            conn,
            "admin",
            None,
            "Staff Assigned",
            f"Assigned complaint {comp['tracking_id']} to staff #{new_sid}" + (f" (previously #{prev_sid})" if prev_sid else ""),
            "complaint",
            complaint_id,
        )
        conn.commit()
    conn.close()
    flash(message, "success" if success else "error")
    return redirect(request.referrer or url_for("admin_unassigned"))


@app.route("/admin/complaint/<int:complaint_id>/unassign", methods=["POST"])
@admin_required
def admin_unassign(complaint_id):
    """Unassigns staff from a complaint, moving it back to the unassigned queue."""
    conn = get_db_connection()
    comp = conn.execute("SELECT tracking_id, assigned_staff_id FROM complaints WHERE id = ?", (complaint_id,)).fetchone()
    prev_sid = comp["assigned_staff_id"] if comp else None
    success, message = unassign_complaint(complaint_id, conn)
    if success and comp:
        if prev_sid:
            create_notification(
                conn,
                "staff",
                prev_sid,
                "Work Order Unassigned",
                f"Complaint {comp['tracking_id']} was moved back to the Unassigned Queue.",
                notification_type="assignment",
                related_type="complaint",
                related_id=complaint_id,
            )
        log_activity(
            conn,
            "admin",
            None,
            "Staff Unassigned",
            f"Unassigned staff from complaint {comp['tracking_id']}.",
            "complaint",
            complaint_id,
        )
        conn.commit()
    conn.close()
    flash(message, "info")
    return redirect(request.referrer or url_for("admin_assigned"))


def _build_admin_expenses_context(conn, status_filter="All", search_query="", complaint_id_filter=""):
    """Collects filtered repair expenses, summary metrics, and per-complaint totals for Admin view."""
    where_clauses = ["1=1"]
    params = []

    if status_filter in ("Pending", "Approved", "Rejected"):
        where_clauses.append("re.approval_status = ?")
        params.append(status_filter)
    elif status_filter == "Paid":
        where_clauses.append("re.payment_status = 'Paid'")

    if complaint_id_filter:
        try:
            cid = int(complaint_id_filter)
            where_clauses.append("re.complaint_id = ?")
            params.append(cid)
        except (TypeError, ValueError):
            pass

    if search_query:
        like = f"%{search_query}%"
        where_clauses.append(
            "(c.tracking_id LIKE ? OR c.issue_title LIKE ? OR re.item_description LIKE ? OR re.vendor_name LIKE ? OR s.name LIKE ?)"
        )
        params.extend([like, like, like, like, like])

    expenses_query = f"""
        SELECT re.*,
               c.tracking_id,
               c.issue_title,
               c.campus_location,
               c.status AS complaint_status,
               s.name AS staff_name,
               s.staff_code AS staff_code,
               s.email AS staff_email
        FROM repair_expenses re
        JOIN complaints c ON re.complaint_id = c.id
        JOIN staff s ON re.staff_id = s.id
        WHERE {' AND '.join(where_clauses)}
        ORDER BY CASE re.approval_status WHEN 'Pending' THEN 1 WHEN 'Approved' THEN 2 ELSE 3 END ASC, re.id DESC
    """
    expense_rows = conn.execute(expenses_query, params).fetchall()

    # Global metrics across all expenses
    agg_row = conn.execute("""
        SELECT COUNT(*) AS total_count,
               SUM(CASE WHEN approval_status = 'Pending' THEN 1 ELSE 0 END) AS pending_count,
               COALESCE(SUM(CASE WHEN approval_status = 'Pending' THEN total_amount ELSE 0 END), 0) AS pending_amount,
               SUM(CASE WHEN approval_status = 'Approved' THEN 1 ELSE 0 END) AS approved_count,
               COALESCE(SUM(CASE WHEN approval_status = 'Approved' THEN total_amount ELSE 0 END), 0) AS approved_amount,
               SUM(CASE WHEN approval_status = 'Rejected' THEN 1 ELSE 0 END) AS rejected_count,
               SUM(CASE WHEN payment_status = 'Paid' THEN 1 ELSE 0 END) AS paid_count,
               COALESCE(SUM(CASE WHEN payment_status = 'Paid' THEN total_amount ELSE 0 END), 0) AS paid_amount,
               COALESCE(SUM(CASE WHEN approval_status = 'Approved' AND payment_status = 'Unpaid' THEN total_amount ELSE 0 END), 0) AS unpaid_approved_amount
        FROM repair_expenses
    """).fetchone()

    # Per-complaint summary totals
    complaint_totals_rows = conn.execute("""
        SELECT c.id AS complaint_id,
               c.tracking_id,
               c.issue_title,
               c.status AS complaint_status,
               COALESCE(s.name, 'Unassigned') AS staff_name,
               COUNT(re.id) AS expense_count,
               COALESCE(SUM(re.total_amount), 0) AS total_submitted,
               COALESCE(SUM(CASE WHEN re.approval_status = 'Approved' THEN re.total_amount ELSE 0 END), 0) AS total_approved,
               COALESCE(SUM(CASE WHEN re.payment_status = 'Paid' THEN re.total_amount ELSE 0 END), 0) AS total_paid
        FROM repair_expenses re
        JOIN complaints c ON re.complaint_id = c.id
        LEFT JOIN staff s ON c.assigned_staff_id = s.id
        GROUP BY c.id
        ORDER BY total_submitted DESC, c.id DESC
    """).fetchall()

    complaint_totals = [dict(r) for r in complaint_totals_rows]
    complaint_total_map = {row["complaint_id"]: row for row in complaint_totals}

    summary = {
        "total_count": agg_row["total_count"] or 0,
        "pending_count": agg_row["pending_count"] or 0,
        "pending_amount": round(float(agg_row["pending_amount"] or 0), 2),
        "approved_count": agg_row["approved_count"] or 0,
        "approved_amount": round(float(agg_row["approved_amount"] or 0), 2),
        "rejected_count": agg_row["rejected_count"] or 0,
        "paid_count": agg_row["paid_count"] or 0,
        "paid_amount": round(float(agg_row["paid_amount"] or 0), 2),
        "unpaid_approved_amount": round(float(agg_row["unpaid_approved_amount"] or 0), 2),
    }

    return {
        "expenses": [dict(r) for r in expense_rows],
        "summary": summary,
        "complaint_totals": complaint_totals,
        "complaint_total_map": complaint_total_map,
        "status_filter": status_filter,
        "search_query": search_query,
        "complaint_id_filter": complaint_id_filter,
        "admin_username": session.get("admin_username", "Admin"),
    }


@app.route("/admin/expenses")
@admin_required
def admin_expenses():
    """Dedicated Admin page to review, approve/reject, and mark repair expenses Paid."""
    status_filter = request.args.get("status", "All").strip()
    if status_filter not in ("All", "Pending", "Approved", "Rejected", "Paid"):
        status_filter = "All"
    search_query = request.args.get("search", "").strip()
    complaint_id_filter = request.args.get("complaint_id", "").strip()

    conn = get_db_connection()
    ctx = _build_admin_expenses_context(conn, status_filter, search_query, complaint_id_filter)
    conn.close()
    return render_template("admin_expenses.html", **ctx)


@app.route("/admin/expenses/<int:expense_id>/review", methods=["POST"])
@admin_required
def admin_review_expense(expense_id):
    """Admin action to approve, reject (with required reason), or mark an approved expense Paid."""
    raw_action = request.form.get("action", "").strip().lower()
    action_map = {
        "approve": "approve",
        "approved": "approve",
        "reject": "reject",
        "rejected": "reject",
        "mark_paid": "mark_paid",
        "paid": "mark_paid",
    }
    action = action_map.get(raw_action)
    review_remarks = request.form.get("review_remarks", "").strip()
    admin_user = session.get("admin_username", "Admin")
    is_ajax = request.headers.get("X-Requested-With") == "XMLHttpRequest" or request.is_json

    conn = get_db_connection()
    expense = conn.execute("""
        SELECT re.*, c.tracking_id
        FROM repair_expenses re
        JOIN complaints c ON re.complaint_id = c.id
        WHERE re.id = ?
    """, (expense_id,)).fetchone()

    if not expense:
        conn.close()
        if is_ajax:
            return jsonify({"success": False, "message": "Expense record not found."}), 404
        flash("Expense record not found.", "error")
        return redirect(url_for("admin_expenses")), 404

    if not action:
        flash("Invalid action. Use approve, reject, or mark_paid.", "error")
        if is_ajax:
            conn.close()
            return jsonify({"success": False, "message": "Invalid expense action."}), 400
        ctx = _build_admin_expenses_context(conn)
        conn.close()
        return render_template("admin_expenses.html", **ctx), 400

    now_str = datetime.now().strftime("%Y-%m-%d %H:%M")

    if action == "approve":
        conn.execute("""
            UPDATE repair_expenses
            SET approval_status = 'Approved',
                reviewed_by = ?,
                reviewed_at = ?,
                review_remarks = ?
            WHERE id = ?
        """, (admin_user, now_str, review_remarks[:300], expense_id))
        create_notification(
            conn,
            "staff",
            expense["staff_id"],
            "Repair Expense Approved",
            f"Your Rs. {float(expense['total_amount']):.2f} expense claim for {expense['tracking_id']} was approved.",
            notification_type="expense",
            related_type="expense",
            related_id=expense_id,
        )
        log_activity(
            conn,
            "admin",
            None,
            "Expense Approved",
            f"Approved expense #{expense_id} (Rs. {float(expense['total_amount']):.2f}) for {expense['tracking_id']}.",
            "expense",
            expense_id,
        )
        conn.commit()
        conn.close()
        msg = f"Expense #{expense_id} ({expense['tracking_id']}) marked as Approved."
        if is_ajax:
            return jsonify({"success": True, "message": msg, "approval_status": "Approved"})
        flash(msg, "success")
        return redirect(request.referrer or url_for("admin_expenses"))

    if action == "reject":
        if not review_remarks:
            msg = "A rejection reason is required before rejecting a repair expense."
            if is_ajax:
                conn.close()
                return jsonify({"success": False, "message": msg}), 400
            flash(msg, "error")
            ctx = _build_admin_expenses_context(conn)
            conn.close()
            return render_template("admin_expenses.html", **ctx), 400

        conn.execute("""
            UPDATE repair_expenses
            SET approval_status = 'Rejected',
                payment_status = 'Unpaid',
                paid_at = NULL,
                reviewed_by = ?,
                reviewed_at = ?,
                review_remarks = ?
            WHERE id = ?
        """, (admin_user, now_str, review_remarks[:300], expense_id))
        create_notification(
            conn,
            "staff",
            expense["staff_id"],
            "Repair Expense Rejected",
            f"Your Rs. {float(expense['total_amount']):.2f} expense claim for {expense['tracking_id']} was rejected: {review_remarks[:120]}",
            notification_type="expense",
            related_type="expense",
            related_id=expense_id,
        )
        log_activity(
            conn,
            "admin",
            None,
            "Expense Rejected",
            f"Rejected expense #{expense_id} for {expense['tracking_id']} ({review_remarks[:120]}).",
            "expense",
            expense_id,
        )
        conn.commit()
        conn.close()
        msg = f"Expense #{expense_id} ({expense['tracking_id']}) rejected."
        if is_ajax:
            return jsonify({"success": True, "message": msg, "approval_status": "Rejected"})
        flash(msg, "warning")
        return redirect(request.referrer or url_for("admin_expenses"))

    # action == "mark_paid"
    if expense["approval_status"] != "Approved":
        msg = f"Only Approved expenses can be marked as Paid (current status: {expense['approval_status']})."
        if is_ajax:
            conn.close()
            return jsonify({"success": False, "message": msg}), 400
        flash(msg, "error")
        ctx = _build_admin_expenses_context(conn)
        conn.close()
        return render_template("admin_expenses.html", **ctx), 400

    conn.execute("""
        UPDATE repair_expenses
        SET payment_status = 'Paid',
            paid_at = COALESCE(paid_at, ?)
        WHERE id = ?
    """, (now_str, expense_id))
    create_notification(
        conn,
        "staff",
        expense["staff_id"],
        "Repair Expense Marked Paid",
        f"Your approved Rs. {float(expense['total_amount']):.2f} claim for {expense['tracking_id']} was marked Paid.",
        notification_type="expense",
        related_type="expense",
        related_id=expense_id,
    )
    log_activity(
        conn,
        "admin",
        None,
        "Expense Paid",
        f"Marked expense #{expense_id} (Rs. {float(expense['total_amount']):.2f}) for {expense['tracking_id']} as Paid.",
        "expense",
        expense_id,
    )
    conn.commit()
    conn.close()
    msg = f"Expense #{expense_id} ({expense['tracking_id']}) marked as Paid."
    if is_ajax:
        return jsonify({"success": True, "message": msg, "payment_status": "Paid"})
    flash(msg, "success")
    return redirect(request.referrer or url_for("admin_expenses"))


# -------------------------------------------------------------
# Phase 4: Dual Campus Conduct & Grievance Management System
# -------------------------------------------------------------

def allowed_evidence_file(filename):
    """Check if an uploaded grievance evidence file has an allowed extension."""
    return '.' in filename and filename.rsplit('.', 1)[1].lower() in ALLOWED_EVIDENCE_EXTENSIONS


def _save_private_evidence(file_obj):
    """Validates and stores grievance evidence strictly outside static/. Returns (filename, error_msg)."""
    if not file_obj or not file_obj.filename or not file_obj.filename.strip():
        return None, None
    if not allowed_evidence_file(file_obj.filename):
        return None, "Unsupported evidence file type. Allowed formats: PNG, JPG, JPEG, GIF, WEBP, or PDF."
    file_obj.stream.seek(0, os.SEEK_END)
    file_size = file_obj.stream.tell()
    file_obj.stream.seek(0)
    if file_size <= 0:
        return None, "Uploaded evidence file cannot be empty."
    if file_size > MAX_EVIDENCE_BYTES:
        return None, "Evidence file exceeds the maximum 5 MB limit."
    clean_name = secure_filename(file_obj.filename)
    stored_name = f"evidence_{uuid.uuid4().hex[:12]}_{clean_name}"
    file_obj.save(os.path.join(EVIDENCE_FOLDER, stored_name))
    return stored_name, None


def _generate_grievance_tracking_code(conn):
    """Generates a unique non-sequential tracking code (e.g., GRV-8F2A91C4)."""
    for _ in range(25):
        candidate = f"GRV-{secrets.token_hex(4).upper()}"
        exists = conn.execute("SELECT 1 FROM grievances WHERE tracking_code = ?", (candidate,)).fetchone()
        if not exists:
            return candidate
    return f"GRV-{uuid.uuid4().hex[:8].upper()}"


def _generate_recovery_pin():
    """Generates an 8-character cryptographic PIN using unambiguous alphanumeric characters."""
    alphabet = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
    return "".join(secrets.choice(alphabet) for _ in range(8))


def _prune_deque(bucket, window_sec, now_mono):
    while bucket and (now_mono - bucket[0]) > window_sec:
        bucket.popleft()


def _is_pin_rate_limited(tracking_code):
    now_mono = time.monotonic()
    bucket = _pin_attempt_buckets[tracking_code.upper()]
    _prune_deque(bucket, _PIN_ATTEMPT_WINDOW_SEC, now_mono)
    return len(bucket) >= _MAX_PIN_ATTEMPTS_PER_WINDOW


def _record_pin_failure(tracking_code):
    now_mono = time.monotonic()
    bucket = _pin_attempt_buckets[tracking_code.upper()]
    _prune_deque(bucket, _PIN_ATTEMPT_WINDOW_SEC, now_mono)
    bucket.append(now_mono)


def _clear_pin_failures(tracking_code):
    _pin_attempt_buckets.pop(tracking_code.upper(), None)


def _is_anon_submit_rate_limited():
    now_mono = time.monotonic()
    _prune_deque(_anon_submit_timestamps, _ANON_SUBMIT_WINDOW_SEC, now_mono)
    return len(_anon_submit_timestamps) >= _MAX_ANON_SUBMISSIONS_PER_WINDOW


def _build_student_grievance_context(conn):
    """Builds context for /grievance/student without mixing complaints or exposing sensitive rows."""
    staff_rows = conn.execute("""
        SELECT s.id, s.name, COALESCE(d.name, 'Campus Staff') AS department_name
        FROM staff s
        LEFT JOIN departments d ON s.department_id = d.id
        WHERE s.active = 1
        ORDER BY s.name ASC
    """).fetchall()

    is_student = bool(session.get("student_logged_in") and session.get("user_role") == "student")
    my_confidential = []
    if is_student and session.get("student_id"):
        rows = conn.execute("""
            SELECT tracking_code, grievance_category, accused_person_type, accused_person_name,
                   incident_date, location, status, admin_remarks, created_at, updated_at, resolved_at
            FROM grievances
            WHERE reporter_role = 'student'
              AND reporting_mode = 'Confidential'
              AND reporter_student_id = ?
            ORDER BY id DESC
        """, (session.get("student_id"),)).fetchall()
        my_confidential = [dict(r) for r in rows]

    return {
        "categories": STUDENT_GRIEVANCE_CATEGORIES,
        "staff_members": [dict(r) for r in staff_rows],
        "is_student_logged_in": is_student,
        "student_name": session.get("student_name", ""),
        "my_confidential_grievances": my_confidential,
    }


@app.route("/grievance/student", methods=["GET", "POST"])
def student_grievance():
    """
    Phase 4 Student Conduct & Grievance Portal.
    Supports:
    - Anonymous Mode: zero reporter identifiers saved; generates tracking code + one-time recovery PIN hash.
    - Confidential Mode: requires authenticated student session; links student_id visible ONLY to Admin.
    """
    if session.get("admin_logged_in") or session.get("user_role") in ("admin", "staff"):
        current_role = "Admin" if (session.get("admin_logged_in") or session.get("user_role") == "admin") else "Staff"
        return render_template(
            "access_denied.html",
            required_role="Student or Anonymous Reporter",
            current_role=current_role,
            custom_message="Administrators and staff members cannot submit reports through the Student Grievance Portal."
        ), 403

    conn = get_db_connection()

    if request.method == "POST":
        reporting_mode = request.form.get("reporting_mode", "").strip()
        grievance_category = request.form.get("grievance_category", "").strip()
        accused_person_type = request.form.get("accused_person_type", "Faculty / Staff").strip()
        raw_accused_id = request.form.get("accused_person_id", "").strip()
        accused_person_name = request.form.get("accused_person_name", "").strip()
        incident_date = request.form.get("incident_date", "").strip()
        location = request.form.get("location", "").strip()
        description = request.form.get("description", "").strip()

        if reporting_mode not in ("Anonymous", "Confidential"):
            ctx = _build_student_grievance_context(conn)
            conn.close()
            ctx["error"] = "Please choose either Anonymous or Confidential reporting mode."
            return render_template("student_grievance.html", **ctx), 400

        is_student = bool(session.get("student_logged_in") and session.get("user_role") == "student" and session.get("student_id"))
        if reporting_mode == "Confidential" and not is_student:
            ctx = _build_student_grievance_context(conn)
            conn.close()
            ctx["error"] = "Please sign in with your Student account to submit a Confidential report, or switch to Anonymous Mode."
            return render_template("student_grievance.html", **ctx), 403

        if reporting_mode == "Anonymous" and _is_anon_submit_rate_limited():
            ctx = _build_student_grievance_context(conn)
            conn.close()
            ctx["error"] = "Anonymous submission rate limit reached temporarily. Please wait a few minutes before submitting again."
            return render_template("student_grievance.html", **ctx), 429

        error_msg = None
        if grievance_category not in STUDENT_GRIEVANCE_CATEGORIES:
            error_msg = "Please select a valid conduct or grievance category."
        elif accused_person_type not in ("Faculty / Staff", "Student", "Administration", "Other"):
            error_msg = "Please select a valid role/type for the reported individual."
        elif not incident_date or len(incident_date) > 40:
            error_msg = "Please specify the incident date."
        elif not location or len(location) < 2 or len(location) > 200:
            error_msg = "Please provide the campus location where the incident occurred."
        elif not description or len(description) < 10:
            error_msg = "Please provide a factual, detailed description of the incident (at least 10 characters)."

        accused_person_id = None
        if not error_msg and raw_accused_id:
            try:
                accused_person_id = int(raw_accused_id)
                if accused_person_type == "Faculty / Staff":
                    st_row = conn.execute("SELECT id, name FROM staff WHERE id = ?", (accused_person_id,)).fetchone()
                    if st_row and not accused_person_name:
                        accused_person_name = st_row["name"]
            except (TypeError, ValueError):
                accused_person_id = None

        if not error_msg and not accused_person_name and not accused_person_id:
            error_msg = "Please identify the person or role involved (name or selection from directory)."

        evidence_filename = None
        if not error_msg:
            evidence_filename, upload_err = _save_private_evidence(request.files.get("evidence"))
            if upload_err:
                error_msg = upload_err

        if error_msg:
            ctx = _build_student_grievance_context(conn)
            conn.close()
            ctx["error"] = error_msg
            return render_template("student_grievance.html", **ctx), 400

        tracking_code = _generate_grievance_tracking_code(conn)
        now_str = datetime.now().strftime("%Y-%m-%d %H:%M")

        # Strict privacy separation: Anonymous mode MUST never retain reporter_student_id or identifiers
        if reporting_mode == "Anonymous":
            reporter_student_id = None
            raw_pin = _generate_recovery_pin()
            recovery_pin_hash = generate_password_hash(raw_pin)
            _anon_submit_timestamps.append(time.monotonic())
            actor_label = "Anonymous Reporter"
            update_note = "Anonymous conduct grievance submitted securely."
        else:
            reporter_student_id = session.get("student_id")
            raw_pin = None
            recovery_pin_hash = None
            actor_label = "Confidential Student Reporter"
            update_note = "Confidential student conduct grievance submitted."

        cur = conn.execute("""
            INSERT INTO grievances (
                tracking_code, reporter_role, reporting_mode,
                reporter_student_id, reporter_staff_id,
                accused_person_type, accused_person_id, accused_person_name,
                grievance_category, incident_date, location, description,
                evidence_filename, status, admin_remarks,
                created_at, updated_at, recovery_pin_hash
            )
            VALUES (?, 'student', ?, ?, NULL, ?, ?, ?, ?, ?, ?, ?, ?, 'Submitted', '', ?, ?, ?)
        """, (
            tracking_code, reporting_mode, reporter_student_id,
            accused_person_type, accused_person_id, accused_person_name[:150],
            grievance_category, incident_date[:40], location[:200], description,
            evidence_filename, now_str, now_str, recovery_pin_hash
        ))
        grievance_id = cur.lastrowid

        conn.execute("""
            INSERT INTO grievance_updates (grievance_id, updated_by, update_type, remarks, created_at)
            VALUES (?, ?, 'Submitted', ?, ?)
        """, (grievance_id, actor_label, update_note, now_str))

        # Phase 5: Notify Admin & record activity log strictly WITHOUT reporter identifiers for Anonymous mode
        create_notification(
            conn,
            "admin",
            None,
            f"New {reporting_mode} Grievance",
            f"Conduct grievance {tracking_code} ({grievance_category}) submitted for Admin review.",
            notification_type="grievance",
            related_type="grievance",
            related_id=grievance_id,
        )
        log_activity(
            conn,
            "anonymous" if reporting_mode == "Anonymous" else "student",
            None if reporting_mode == "Anonymous" else reporter_student_id,
            "Grievance Submitted",
            f"{reporting_mode} conduct grievance {tracking_code} ({grievance_category}) submitted.",
            "grievance",
            grievance_id,
        )
        conn.commit()

        ctx = _build_student_grievance_context(conn)
        conn.close()

        if reporting_mode == "Anonymous":
            ctx["anonymous_receipt"] = {
                "tracking_code": tracking_code,
                "recovery_pin": raw_pin,
            }
            return render_template("student_grievance.html", **ctx), 200

        ctx["confidential_receipt"] = {"tracking_code": tracking_code}
        return render_template("student_grievance.html", **ctx), 200

    ctx = _build_student_grievance_context(conn)
    conn.close()
    return render_template("student_grievance.html", **ctx)


@app.route("/grievance/track", methods=["POST"])
def track_anonymous_grievance():
    """Allows anonymous grievance status lookup strictly using Tracking Code + Recovery PIN."""
    if session.get("admin_logged_in") or session.get("user_role") in ("admin", "staff"):
        current_role = "Admin" if (session.get("admin_logged_in") or session.get("user_role") == "admin") else "Staff"
        return render_template(
            "access_denied.html",
            required_role="Anonymous Reporter",
            current_role=current_role,
            custom_message="Use the Admin Conduct Management console instead of the anonymous PIN tracker."
        ), 403

    tracking_code = request.form.get("tracking_code", "").strip().upper()
    recovery_pin = request.form.get("recovery_pin", "").strip()

    conn = get_db_connection()
    ctx = _build_student_grievance_context(conn)

    if not tracking_code or not recovery_pin:
        conn.close()
        ctx["track_error"] = "Please provide both your Grievance Tracking Code and Recovery PIN."
        return render_template("student_grievance.html", **ctx), 400

    if _is_pin_rate_limited(tracking_code):
        conn.close()
        ctx["track_error"] = "Too many failed PIN attempts for this tracking code. Please wait 10 minutes before trying again."
        return render_template("student_grievance.html", **ctx), 429

    row = conn.execute("""
        SELECT id, tracking_code, reporting_mode, grievance_category, incident_date,
               location, status, admin_remarks, created_at, updated_at, resolved_at, recovery_pin_hash
        FROM grievances
        WHERE UPPER(tracking_code) = ? AND reporting_mode = 'Anonymous'
    """, (tracking_code,)).fetchone()

    if not row or not row["recovery_pin_hash"] or not check_password_hash(row["recovery_pin_hash"], recovery_pin):
        _record_pin_failure(tracking_code)
        conn.close()
        ctx["track_error"] = "Invalid tracking code or recovery PIN."
        return render_template("student_grievance.html", **ctx), 401

    _clear_pin_failures(tracking_code)
    updates = conn.execute("""
        SELECT update_type, remarks, created_at
        FROM grievance_updates
        WHERE grievance_id = ?
        ORDER BY id DESC
    """, (row["id"],)).fetchall()
    conn.close()

    ctx["tracked_grievance"] = {
        "tracking_code": row["tracking_code"],
        "grievance_category": row["grievance_category"],
        "incident_date": row["incident_date"],
        "location": row["location"],
        "status": row["status"],
        "admin_remarks": row["admin_remarks"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
        "resolved_at": row["resolved_at"],
        "updates": [dict(u) for u in updates],
    }
    return render_template("student_grievance.html", **ctx), 200


@app.route("/grievance/staff", methods=["GET", "POST"])
@staff_required
def staff_grievance():
    """
    Phase 4 Staff/Faculty Student Misconduct Reporting Portal.
    Strictly accessible to authenticated Staff/Faculty. Reports can ONLY be reviewed by Admin.
    """
    staff_id = session.get("staff_id")
    conn = get_db_connection()

    students_rows = conn.execute("""
        SELECT id, college_id, name, department
        FROM students
        WHERE active = 1
        ORDER BY name ASC
    """).fetchall()
    staff_row = conn.execute("SELECT id, name, staff_code FROM staff WHERE id = ?", (staff_id,)).fetchone()
    ctx = {
        "staff": dict(staff_row) if staff_row else {},
        "students": [dict(s) for s in students_rows],
        "categories": STAFF_GRIEVANCE_CATEGORIES,
    }

    if request.method == "POST":
        raw_student_id = request.form.get("accused_student_id", "").strip()
        accused_person_name = request.form.get("accused_person_name", "").strip()
        grievance_category = request.form.get("grievance_category", "").strip()
        incident_date = request.form.get("incident_date", "").strip()
        location = request.form.get("location", "").strip()
        description = request.form.get("description", "").strip()

        accused_person_id = None
        if raw_student_id:
            try:
                candidate_sid = int(raw_student_id)
                stu = conn.execute("SELECT id, college_id, name FROM students WHERE id = ?", (candidate_sid,)).fetchone()
                if not stu:
                    ctx["error"] = "Selected student record was not found."
                    conn.close()
                    return render_template("staff_grievance.html", **ctx), 400
                accused_person_id = stu["id"]
                if not accused_person_name:
                    accused_person_name = f"{stu['name']} ({stu['college_id']})"
            except (TypeError, ValueError):
                ctx["error"] = "Invalid student selection."
                conn.close()
                return render_template("staff_grievance.html", **ctx), 400

        error_msg = None
        if not accused_person_id and not accused_person_name:
            error_msg = "Please select or enter the accused student's name or College ID."
        elif grievance_category not in STAFF_GRIEVANCE_CATEGORIES:
            error_msg = "Please select a valid conduct report category."
        elif not incident_date or len(incident_date) > 40:
            error_msg = "Please provide the incident date."
        elif not location or len(location) < 2 or len(location) > 200:
            error_msg = "Please enter the incident location."
        elif not description or len(description) < 10:
            error_msg = "Please enter a factual description (at least 10 characters)."

        evidence_filename = None
        if not error_msg:
            evidence_filename, upload_err = _save_private_evidence(request.files.get("evidence"))
            if upload_err:
                error_msg = upload_err

        if error_msg:
            ctx["error"] = error_msg
            conn.close()
            return render_template("staff_grievance.html", **ctx), 400

        tracking_code = _generate_grievance_tracking_code(conn)
        now_str = datetime.now().strftime("%Y-%m-%d %H:%M")

        cur = conn.execute("""
            INSERT INTO grievances (
                tracking_code, reporter_role, reporting_mode,
                reporter_student_id, reporter_staff_id,
                accused_person_type, accused_person_id, accused_person_name,
                grievance_category, incident_date, location, description,
                evidence_filename, status, admin_remarks,
                created_at, updated_at, recovery_pin_hash
            )
            VALUES (?, 'staff', 'Staff Report', NULL, ?, 'Student', ?, ?, ?, ?, ?, ?, ?, 'Submitted', '', ?, ?, NULL)
        """, (
            tracking_code, staff_id, accused_person_id, accused_person_name[:150],
            grievance_category, incident_date[:40], location[:200], description,
            evidence_filename, now_str, now_str
        ))
        grievance_id = cur.lastrowid

        staff_label = staff_row["name"] if staff_row else session.get("staff_name", "Staff Member")
        conn.execute("""
            INSERT INTO grievance_updates (grievance_id, updated_by, update_type, remarks, created_at)
            VALUES (?, ?, 'Submitted', 'Staff conduct report submitted for Admin review.', ?)
        """, (grievance_id, f"Staff: {staff_label}", now_str))
        create_notification(
            conn,
            "admin",
            None,
            "New Staff Conduct Report",
            f"Staff conduct report {tracking_code} ({grievance_category}) submitted for review.",
            notification_type="grievance",
            related_type="grievance",
            related_id=grievance_id,
        )
        log_activity(
            conn,
            "staff",
            staff_id,
            "Grievance Submitted",
            f"Staff conduct report {tracking_code} ({grievance_category}) submitted.",
            "grievance",
            grievance_id,
        )
        conn.commit()
        conn.close()

        ctx["submitted_receipt"] = {"tracking_code": tracking_code}
        return render_template("staff_grievance.html", **ctx), 200

    conn.close()
    return render_template("staff_grievance.html", **ctx)


def _build_admin_grievances_context(conn, status_filter="All", category_filter="All", mode_filter="All"):
    """Collects separated grievance records and audit histories strictly for authorized Admins."""
    where_clauses = ["1=1"]
    params = []

    if status_filter in GRIEVANCE_STATUSES:
        where_clauses.append("g.status = ?")
        params.append(status_filter)
    if category_filter and category_filter != "All":
        where_clauses.append("g.grievance_category = ?")
        params.append(category_filter)
    if mode_filter in ("Anonymous", "Confidential", "Staff Report"):
        where_clauses.append("g.reporting_mode = ?")
        params.append(mode_filter)

    rows = conn.execute(f"""
        SELECT g.*,
               stu.name AS reporter_student_name,
               stu.college_id AS reporter_student_college_id,
               stu.email AS reporter_student_email,
               stu.department AS reporter_student_department,
               st.name AS reporter_staff_name,
               st.staff_code AS reporter_staff_code,
               st.email AS reporter_staff_email,
               acc_stu.name AS accused_student_name,
               acc_stu.college_id AS accused_student_college_id,
               acc_st.name AS accused_staff_name
        FROM grievances g
        LEFT JOIN students stu ON g.reporter_student_id = stu.id AND g.reporting_mode = 'Confidential'
        LEFT JOIN staff st ON g.reporter_staff_id = st.id AND g.reporting_mode = 'Staff Report'
        LEFT JOIN students acc_stu ON g.accused_person_id = acc_stu.id AND g.accused_person_type = 'Student'
        LEFT JOIN staff acc_st ON g.accused_person_id = acc_st.id AND g.accused_person_type = 'Faculty / Staff'
        WHERE {' AND '.join(where_clauses)}
        ORDER BY CASE g.status
            WHEN 'Submitted' THEN 1
            WHEN 'Under Review' THEN 2
            WHEN 'Investigation' THEN 3
            ELSE 4
        END ASC, g.id DESC
    """, params).fetchall()

    grievances = [dict(r) for r in rows]
    gids = [g["id"] for g in grievances]
    updates_map = defaultdict(list)
    if gids:
        placeholders = ",".join("?" for _ in gids)
        upd_rows = conn.execute(f"""
            SELECT id, grievance_id, updated_by, update_type, remarks, created_at
            FROM grievance_updates
            WHERE grievance_id IN ({placeholders})
            ORDER BY id DESC
        """, gids).fetchall()
        for u in upd_rows:
            updates_map[u["grievance_id"]].append(dict(u))

    for g in grievances:
        g["updates"] = updates_map.get(g["id"], [])
        # Extra defense-in-depth: ensure Anonymous mode shows no identity fields
        if g["reporting_mode"] == "Anonymous":
            g["reporter_student_id"] = None
            g["reporter_student_name"] = None
            g["reporter_student_college_id"] = None
            g["reporter_student_email"] = None

    agg = conn.execute("""
        SELECT COUNT(*) AS total,
               SUM(CASE WHEN status IN ('Submitted', 'Under Review') THEN 1 ELSE 0 END) AS awaiting_review,
               SUM(CASE WHEN status = 'Investigation' THEN 1 ELSE 0 END) AS in_investigation,
               SUM(CASE WHEN status IN ('Resolved', 'Rejected') THEN 1 ELSE 0 END) AS closed,
               SUM(CASE WHEN reporting_mode = 'Anonymous' THEN 1 ELSE 0 END) AS anon_count
        FROM grievances
    """).fetchone()

    return {
        "grievances": grievances,
        "summary": {
            "total": agg["total"] or 0,
            "awaiting_review": agg["awaiting_review"] or 0,
            "in_investigation": agg["in_investigation"] or 0,
            "closed": agg["closed"] or 0,
            "anon_count": agg["anon_count"] or 0,
        },
        "statuses": GRIEVANCE_STATUSES,
        "categories": ALL_GRIEVANCE_CATEGORIES,
        "status_filter": status_filter,
        "category_filter": category_filter,
        "mode_filter": mode_filter,
        "admin_username": session.get("admin_username", "Admin"),
    }


@app.route("/admin/grievances")
@admin_required
def admin_grievances():
    """Admin-only Conduct & Grievance Management console."""
    status_filter = request.args.get("status", "All").strip()
    if status_filter not in GRIEVANCE_STATUSES:
        status_filter = "All"
    category_filter = request.args.get("category", "All").strip()
    mode_filter = request.args.get("mode", "All").strip()
    if mode_filter not in ("Anonymous", "Confidential", "Staff Report"):
        mode_filter = "All"

    conn = get_db_connection()
    ctx = _build_admin_grievances_context(conn, status_filter, category_filter, mode_filter)
    conn.close()
    return render_template("admin_grievances.html", **ctx)


@app.route("/admin/grievances/<int:grievance_id>/update", methods=["POST"])
@admin_required
def admin_update_grievance(grievance_id):
    """Updates grievance status/investigation notes and records audit log in grievance_updates."""
    new_status = request.form.get("status", "").strip()
    remarks = request.form.get("admin_remarks", "").strip()
    update_type = request.form.get("update_type", "").strip() or "Status Update"
    admin_user = session.get("admin_username", "Admin")

    conn = get_db_connection()
    existing = conn.execute("SELECT * FROM grievances WHERE id = ?", (grievance_id,)).fetchone()
    if not existing:
        conn.close()
        flash("Grievance record not found.", "error")
        return redirect(url_for("admin_grievances")), 404

    if update_type == "Investigation Note":
        target_status = new_status if new_status in GRIEVANCE_STATUSES else existing["status"]
        if not remarks:
            flash("Please enter investigation notes before saving.", "error")
            ctx = _build_admin_grievances_context(conn)
            conn.close()
            return render_template("admin_grievances.html", **ctx), 400
    else:
        target_status = new_status
        if target_status not in GRIEVANCE_STATUSES:
            flash("Invalid grievance status.", "error")
            ctx = _build_admin_grievances_context(conn)
            conn.close()
            return render_template("admin_grievances.html", **ctx), 400
        if target_status in ("Resolved", "Rejected") and not remarks:
            flash("Closing remarks are required when marking a grievance Resolved or Rejected.", "error")
            ctx = _build_admin_grievances_context(conn)
            conn.close()
            return render_template("admin_grievances.html", **ctx), 400
        if target_status in ("Resolved", "Rejected"):
            update_type = target_status
        else:
            update_type = "Status Update"

    now_str = datetime.now().strftime("%Y-%m-%d %H:%M")
    stored_remarks = remarks if remarks else existing["admin_remarks"]
    resolved_by = admin_user if target_status in ("Resolved", "Rejected") else None
    resolved_at = now_str if target_status in ("Resolved", "Rejected") else None

    conn.execute("""
        UPDATE grievances
        SET status = ?,
            admin_remarks = ?,
            updated_at = ?,
            resolved_by = ?,
            resolved_at = ?
        WHERE id = ?
    """, (target_status, stored_remarks[:1000], now_str, resolved_by, resolved_at, grievance_id))

    history_remark = remarks or f"Status updated to {target_status}."
    conn.execute("""
        INSERT INTO grievance_updates (grievance_id, updated_by, update_type, remarks, created_at)
        VALUES (?, ?, ?, ?, ?)
    """, (grievance_id, admin_user, update_type, history_remark[:1000], now_str))

    if existing["reporting_mode"] == "Confidential" and existing["reporter_student_id"]:
        create_notification(
            conn,
            "student",
            existing["reporter_student_id"],
            "Conduct Report Status Updated",
            f"Your confidential report {existing['tracking_code']} is now '{target_status}'.",
            notification_type="grievance",
            related_type="grievance",
            related_id=grievance_id,
        )
    log_activity(
        conn,
        "admin",
        None,
        "Grievance Status Updated",
        f"Grievance {existing['tracking_code']} updated to {target_status} ({update_type}).",
        "grievance",
        grievance_id,
    )

    conn.commit()
    conn.close()
    flash(f"Grievance {existing['tracking_code']} updated ({target_status}).", "success")
    return redirect(request.referrer or url_for("admin_grievances"))


@app.route("/admin/grievances/<int:grievance_id>/evidence")
@admin_required
def admin_grievance_evidence(grievance_id):
    """Serves grievance evidence files strictly to authorized Admin users."""
    conn = get_db_connection()
    row = conn.execute(
        "SELECT evidence_filename FROM grievances WHERE id = ?",
        (grievance_id,)
    ).fetchone()
    conn.close()

    if not row or not row["evidence_filename"]:
        return "Evidence file not found.", 404

    safe_filename = os.path.basename(row["evidence_filename"])
    full_path = os.path.join(EVIDENCE_FOLDER, safe_filename)
    if not os.path.isfile(full_path):
        return "Evidence file missing from private storage.", 404

    return send_from_directory(EVIDENCE_FOLDER, safe_filename)


# -------------------------------------------------------------
# Phase 5: Unified Notifications, Activity History, Analytics & CSV Reports
# -------------------------------------------------------------

@app.route("/notifications")
def view_notifications():
    """Displays notifications strictly belonging to the currently logged-in role/account."""
    role, uid = _get_current_notification_actor()
    if not role:
        flash("Please sign in to view your notifications.", "warning")
        return redirect(url_for("home"))

    filter_mode = request.args.get("filter", "all").strip().lower()
    if filter_mode not in ("all", "unread"):
        filter_mode = "all"

    conn = get_db_connection()
    if role == "admin":
        where = "recipient_role = 'admin'"
        params = []
    else:
        where = "recipient_role = ? AND recipient_id = ?"
        params = [role, uid]

    if filter_mode == "unread":
        where += " AND is_read = 0"

    rows = conn.execute(
        f"SELECT * FROM notifications WHERE {where} ORDER BY is_read ASC, id DESC LIMIT 150",
        params,
    ).fetchall()
    unread_count = conn.execute(
        "SELECT COUNT(*) FROM notifications WHERE recipient_role = 'admin' AND is_read = 0"
        if role == "admin"
        else "SELECT COUNT(*) FROM notifications WHERE recipient_role = ? AND recipient_id = ? AND is_read = 0",
        [] if role == "admin" else [role, uid],
    ).fetchone()[0]
    conn.close()

    dashboard_url = (
        url_for("admin_dashboard") if role == "admin"
        else (url_for("staff_dashboard") if role == "staff" else url_for("dashboard"))
    )
    return render_template(
        "notifications.html",
        notifications=[dict(r) for r in rows],
        role=role,
        unread_count=unread_count,
        filter_mode=filter_mode,
        dashboard_url=dashboard_url,
    )


@app.route("/notifications/<int:notif_id>/read", methods=["POST"])
def mark_notification_read(notif_id):
    """Marks a single notification as read strictly if owned by the logged-in user/role."""
    role, uid = _get_current_notification_actor()
    is_ajax = request.headers.get("X-Requested-With") == "XMLHttpRequest" or request.is_json
    if not role:
        if is_ajax:
            return jsonify({"success": False, "message": "Authentication required."}), 401
        return redirect(url_for("home"))

    conn = get_db_connection()
    notif = conn.execute("SELECT * FROM notifications WHERE id = ?", (notif_id,)).fetchone()
    if not notif:
        conn.close()
        if is_ajax:
            return jsonify({"success": False, "message": "Notification not found."}), 404
        flash("Notification not found.", "error")
        return redirect(url_for("view_notifications")), 404

    owns_notif = (
        (role == "admin" and notif["recipient_role"] == "admin")
        or (role in ("student", "staff") and notif["recipient_role"] == role and notif["recipient_id"] == uid)
    )
    if not owns_notif:
        conn.close()
        if is_ajax:
            return jsonify({"success": False, "message": "Access denied."}), 403
        return render_template(
            "access_denied.html",
            required_role="Notification Owner",
            current_role=role.title(),
            custom_message="You cannot modify notifications belonging to another account or role.",
        ), 403

    conn.execute("UPDATE notifications SET is_read = 1 WHERE id = ?", (notif_id,))
    conn.commit()
    conn.close()

    if is_ajax:
        return jsonify({"success": True, "id": notif_id})
    return redirect(request.referrer or url_for("view_notifications"))


@app.route("/notifications/mark-all-read", methods=["POST"])
def mark_all_notifications_read():
    """Marks all notifications belonging solely to the logged-in user/role as read."""
    role, uid = _get_current_notification_actor()
    is_ajax = request.headers.get("X-Requested-With") == "XMLHttpRequest" or request.is_json
    if not role:
        if is_ajax:
            return jsonify({"success": False, "message": "Authentication required."}), 401
        return redirect(url_for("home"))

    conn = get_db_connection()
    if role == "admin":
        conn.execute("UPDATE notifications SET is_read = 1 WHERE recipient_role = 'admin' AND is_read = 0")
    else:
        conn.execute(
            "UPDATE notifications SET is_read = 1 WHERE recipient_role = ? AND recipient_id = ? AND is_read = 0",
            (role, uid),
        )
    conn.commit()
    conn.close()

    if is_ajax:
        return jsonify({"success": True})
    flash("All notifications marked as read.", "success")
    return redirect(request.referrer or url_for("view_notifications"))


@app.route("/admin/activity-logs")
@admin_required
def admin_activity_logs():
    """Admin-only view of system audit activity history."""
    actor_filter = request.args.get("actor_role", "All").strip().lower()
    related_filter = request.args.get("related_type", "All").strip().lower()
    search_q = request.args.get("search", "").strip()

    where_clauses = ["1=1"]
    params = []
    if actor_filter in ("student", "staff", "admin", "system", "anonymous"):
        where_clauses.append("actor_role = ?")
        params.append(actor_filter)
    if related_filter in ("complaint", "expense", "grievance"):
        where_clauses.append("related_type = ?")
        params.append(related_filter)
    if search_q:
        like = f"%{search_q}%"
        where_clauses.append("(action LIKE ? OR description LIKE ?)")
        params.extend([like, like])

    conn = get_db_connection()
    rows = conn.execute(
        f"SELECT * FROM activity_logs WHERE {' AND '.join(where_clauses)} ORDER BY id DESC LIMIT 250",
        params,
    ).fetchall()
    conn.close()

    return render_template(
        "admin_activity_logs.html",
        logs=[dict(r) for r in rows],
        actor_filter=actor_filter,
        related_filter=related_filter,
        search_q=search_q,
        admin_username=session.get("admin_username", "Admin"),
    )


def _validate_report_date_range(start_raw, end_raw):
    """Validates optional YYYY-MM-DD start/end filter dates. Returns (start_dt, end_dt, error_msg)."""
    start_dt = None
    end_dt = None
    if start_raw:
        try:
            start_dt = datetime.strptime(start_raw.strip(), "%Y-%m-%d")
        except ValueError:
            return None, None, "Invalid start_date format. Use YYYY-MM-DD."
    if end_raw:
        try:
            end_dt = datetime.strptime(end_raw.strip(), "%Y-%m-%d").replace(hour=23, minute=59, second=59)
        except ValueError:
            return None, None, "Invalid end_date format. Use YYYY-MM-DD."
    if start_dt and end_dt and start_dt > end_dt:
        return None, None, "start_date cannot be after end_date."
    return start_dt, end_dt, None


def _in_date_range(ts_str, start_dt, end_dt):
    if not start_dt and not end_dt:
        return True
    parsed = _parse_campus_timestamp(ts_str)
    if not parsed:
        return False
    if start_dt and parsed < start_dt:
        return False
    if end_dt and parsed > end_dt:
        return False
    return True


def _compute_admin_analytics(conn, start_dt=None, end_dt=None, category_filter="All"):
    """Computes live SQLite analytics across complaints, staff workload, expenses, and grievances."""
    complaint_query = """
        SELECT c.*, COALESCE(s.name, 'Unassigned') AS staff_name
        FROM complaints c
        LEFT JOIN staff s ON c.assigned_staff_id = s.id
        WHERE 1=1
    """
    comp_params = []
    if category_filter and category_filter != "All":
        complaint_query += " AND c.issue_category = ?"
        comp_params.append(category_filter)
    complaint_rows = [
        dict(r) for r in conn.execute(complaint_query, comp_params).fetchall()
        if _in_date_range(r["submitted_at"], start_dt, end_dt)
    ]

    total_complaints = len(complaint_rows)
    resolved_complaints = sum(1 for c in complaint_rows if c["status"] == "Resolved")
    open_complaints = total_complaints - resolved_complaints
    pending_inspections = sum(1 for c in complaint_rows if c.get("inspection_status") == "Pending Inspection")

    cat_counts = {cat: 0 for cat in VALID_CATEGORIES}
    prio_counts = {"Critical": 0, "High": 0, "Medium": 0, "Low": 0}
    monthly_complaints = defaultdict(lambda: {"total": 0, "open": 0, "resolved": 0})
    resolution_hours = []

    for c in complaint_rows:
        cat_name = c.get("issue_category") or ""
        if cat_name in cat_counts:
            cat_counts[cat_name] += 1
        elif cat_name in OLD_CATEGORY_MAP:
            mapped = OLD_CATEGORY_MAP[cat_name]
            cat_counts[mapped] = cat_counts.get(mapped, 0) + 1

        pr = c.get("priority") or "Medium"
        if pr in prio_counts:
            prio_counts[pr] += 1

        sub_dt = _parse_campus_timestamp(c.get("submitted_at"))
        if sub_dt:
            ym = sub_dt.strftime("%Y-%m")
            monthly_complaints[ym]["total"] += 1
            if c["status"] == "Resolved":
                monthly_complaints[ym]["resolved"] += 1
            else:
                monthly_complaints[ym]["open"] += 1

            if c["status"] == "Resolved":
                upd_dt = _parse_campus_timestamp(c.get("updated_at") or c.get("inspected_at"))
                if upd_dt and upd_dt >= sub_dt:
                    resolution_hours.append((upd_dt - sub_dt).total_seconds() / 3600.0)

    avg_resolution_hours = round(sum(resolution_hours) / len(resolution_hours), 1) if resolution_hours else None

    # Staff workload & completed work from live SQLite
    staff_rows = conn.execute("""
        SELECT s.id, s.name, s.staff_code, COALESCE(d.name, 'Campus Staff') AS department_name
        FROM staff s
        LEFT JOIN departments d ON s.department_id = d.id
        WHERE s.active = 1
        ORDER BY s.name ASC
    """).fetchall()
    staff_workload = []
    for st in staff_rows:
        sid = st["id"]
        st_comps = [c for c in complaint_rows if c.get("assigned_staff_id") == sid]
        active_cnt = sum(1 for c in st_comps if c["status"] != "Resolved")
        done_cnt = sum(1 for c in st_comps if c["status"] == "Resolved")
        staff_workload.append({
            "id": sid,
            "name": st["name"],
            "staff_code": st["staff_code"] or f"STF-{sid:03d}",
            "department_name": st["department_name"],
            "active_tickets": active_cnt,
            "resolved_tickets": done_cnt,
            "total_assigned": len(st_comps),
        })

    # Repair expenses totals
    exp_rows = [
        dict(r) for r in conn.execute("SELECT * FROM repair_expenses").fetchall()
        if _in_date_range(r["submitted_at"], start_dt, end_dt)
    ]
    expense_summary = {
        "total_amount": round(sum(float(e["total_amount"] or 0) for e in exp_rows), 2),
        "approved_amount": round(sum(float(e["total_amount"] or 0) for e in exp_rows if e["approval_status"] == "Approved"), 2),
        "paid_amount": round(sum(float(e["total_amount"] or 0) for e in exp_rows if e["payment_status"] == "Paid"), 2),
        "total_count": len(exp_rows),
        "pending_count": sum(1 for e in exp_rows if e["approval_status"] == "Pending"),
    }

    # Grievances aggregate counts ONLY (zero PII / anonymous reporter exposure)
    grv_rows = [
        dict(r) for r in conn.execute("SELECT grievance_category, status, created_at FROM grievances").fetchall()
        if _in_date_range(r["created_at"], start_dt, end_dt)
    ]
    grievance_by_status = {st: 0 for st in GRIEVANCE_STATUSES}
    grievance_by_category = {}
    for g in grv_rows:
        st = g["status"]
        if st in grievance_by_status:
            grievance_by_status[st] += 1
        cat = g["grievance_category"] or "Other"
        grievance_by_category[cat] = grievance_by_category.get(cat, 0) + 1

    sorted_months = sorted(monthly_complaints.keys())
    monthly_trends = [
        {
            "month": m,
            "total": monthly_complaints[m]["total"],
            "open": monthly_complaints[m]["open"],
            "resolved": monthly_complaints[m]["resolved"],
        }
        for m in sorted_months
    ]

    return {
        "total_complaints": total_complaints,
        "open_complaints": open_complaints,
        "resolved_complaints": resolved_complaints,
        "pending_inspections": pending_inspections,
        "avg_resolution_hours": avg_resolution_hours,
        "resolution_sample_count": len(resolution_hours),
        "category_counts": cat_counts,
        "priority_counts": prio_counts,
        "monthly_trends": monthly_trends,
        "staff_workload": staff_workload,
        "expense_summary": expense_summary,
        "grievance_total": len(grv_rows),
        "grievance_by_status": grievance_by_status,
        "grievance_by_category": grievance_by_category,
    }


@app.route("/admin/analytics")
@admin_required
def admin_analytics():
    """Admin-only Analytics & Downloadable Reports dashboard backed by live SQLite data."""
    start_date = request.args.get("start_date", "").strip()
    end_date = request.args.get("end_date", "").strip()
    category_filter = request.args.get("category", "All").strip()
    if category_filter != "All" and category_filter not in VALID_CATEGORIES:
        category_filter = "All"

    start_dt, end_dt, date_err = _validate_report_date_range(start_date, end_date)
    if date_err:
        flash(date_err, "error")
        return render_template(
            "admin_analytics.html",
            analytics={
                "total_complaints": 0, "open_complaints": 0, "resolved_complaints": 0,
                "pending_inspections": 0, "avg_resolution_hours": None, "resolution_sample_count": 0,
                "category_counts": {}, "priority_counts": {}, "monthly_trends": [],
                "staff_workload": [], "expense_summary": {"total_amount": 0, "approved_amount": 0, "paid_amount": 0, "total_count": 0, "pending_count": 0},
                "grievance_total": 0, "grievance_by_status": {}, "grievance_by_category": {},
            },
            categories=VALID_CATEGORIES,
            start_date=start_date,
            end_date=end_date,
            category_filter=category_filter,
            admin_username=session.get("admin_username", "Admin"),
        ), 400

    conn = get_db_connection()
    analytics = _compute_admin_analytics(conn, start_dt, end_dt, category_filter)
    conn.close()

    return render_template(
        "admin_analytics.html",
        analytics=analytics,
        categories=VALID_CATEGORIES,
        start_date=start_date,
        end_date=end_date,
        category_filter=category_filter,
        admin_username=session.get("admin_username", "Admin"),
    )


def _csv_response(headers, rows, filename):
    """Generates a formula-injection-safe downloadable CSV HTTP response."""
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow([_sanitize_csv_cell(h) for h in headers])
    for r in rows:
        writer.writerow([_sanitize_csv_cell(c) for c in r])
    return app.response_class(
        buf.getvalue(),
        mimetype="text/csv; charset=utf-8",
        headers={"Content-Disposition": f"attachment; filename={filename}"},
    )


@app.route("/admin/reports/complaints.csv")
@admin_required
def export_complaints_csv():
    """Exports maintenance complaints report as formula-safe CSV (Admin only)."""
    start_date = request.args.get("start_date", "").strip()
    end_date = request.args.get("end_date", "").strip()
    status_filter = request.args.get("status", "All").strip()
    category_filter = request.args.get("category", "All").strip()

    start_dt, end_dt, err = _validate_report_date_range(start_date, end_date)
    if err:
        return err, 400

    query = """
        SELECT c.tracking_id, c.issue_title, c.issue_category, c.priority, c.status,
               c.campus_location, COALESCE(d.name, c.suggested_department, ''),
               COALESCE(s.name, 'Unassigned'), c.submitted_at, COALESCE(c.updated_at, '')
        FROM complaints c
        LEFT JOIN departments d ON c.assigned_department_id = d.id
        LEFT JOIN staff s ON c.assigned_staff_id = s.id
        WHERE 1=1
    """
    params = []
    if status_filter in VALID_STATUSES:
        query += " AND c.status = ?"
        params.append(status_filter)
    if category_filter in VALID_CATEGORIES:
        query += " AND c.issue_category = ?"
        params.append(category_filter)
    query += " ORDER BY c.id DESC"

    conn = get_db_connection()
    rows = conn.execute(query, params).fetchall()
    conn.close()

    filtered = [tuple(r) for r in rows if _in_date_range(r[8], start_dt, end_dt)]
    headers = [
        "Tracking ID", "Issue Title", "Category", "Priority", "Status",
        "Campus Location", "Department", "Assigned Staff", "Submitted At", "Updated At",
    ]
    return _csv_response(headers, filtered, "fixmycampus_complaints_report.csv")


@app.route("/admin/reports/expenses.csv")
@admin_required
def export_expenses_csv():
    """Exports repair expenses report as formula-safe CSV (Admin only)."""
    start_date = request.args.get("start_date", "").strip()
    end_date = request.args.get("end_date", "").strip()
    status_filter = request.args.get("status", "All").strip()

    start_dt, end_dt, err = _validate_report_date_range(start_date, end_date)
    if err:
        return err, 400

    query = """
        SELECT re.id, c.tracking_id, s.name, COALESCE(s.staff_code, ''),
               re.item_description, re.expense_category, re.quantity, re.unit_cost,
               re.total_amount, COALESCE(re.vendor_name, ''), re.approval_status,
               re.payment_status, re.submitted_at, COALESCE(re.reviewed_by, ''),
               COALESCE(re.reviewed_at, ''), COALESCE(re.paid_at, '')
        FROM repair_expenses re
        JOIN complaints c ON re.complaint_id = c.id
        JOIN staff s ON re.staff_id = s.id
        WHERE 1=1
    """
    params = []
    if status_filter in ("Pending", "Approved", "Rejected"):
        query += " AND re.approval_status = ?"
        params.append(status_filter)
    elif status_filter == "Paid":
        query += " AND re.payment_status = 'Paid'"
    query += " ORDER BY re.id DESC"

    conn = get_db_connection()
    rows = conn.execute(query, params).fetchall()
    conn.close()

    filtered = [tuple(r) for r in rows if _in_date_range(r[12], start_dt, end_dt)]
    headers = [
        "Expense ID", "Complaint Tracking ID", "Staff Name", "Staff Code",
        "Item Description", "Category", "Quantity", "Unit Cost", "Total Amount",
        "Vendor Name", "Approval Status", "Payment Status", "Submitted At",
        "Reviewed By", "Reviewed At", "Paid At",
    ]
    return _csv_response(headers, filtered, "fixmycampus_expenses_report.csv")


@app.route("/admin/reports/grievances.csv")
@admin_required
def export_grievances_csv():
    """Exports anonymized grievance summary CSV excluding all reporter identities and sensitive fields."""
    start_date = request.args.get("start_date", "").strip()
    end_date = request.args.get("end_date", "").strip()
    status_filter = request.args.get("status", "All").strip()

    start_dt, end_dt, err = _validate_report_date_range(start_date, end_date)
    if err:
        return err, 400

    # Strictly project ONLY non-identifying summary fields (zero reporter IDs, names, emails, PIN hashes, or evidence names)
    query = """
        SELECT tracking_code, reporting_mode, grievance_category, accused_person_type,
               incident_date, location, status, created_at, updated_at, COALESCE(resolved_at, '')
        FROM grievances
        WHERE 1=1
    """
    params = []
    if status_filter in GRIEVANCE_STATUSES:
        query += " AND status = ?"
        params.append(status_filter)
    query += " ORDER BY id DESC"

    conn = get_db_connection()
    rows = conn.execute(query, params).fetchall()
    conn.close()

    filtered = [tuple(r) for r in rows if _in_date_range(r[7], start_dt, end_dt)]
    headers = [
        "Tracking Code", "Reporting Mode", "Grievance Category", "Reported Role Type",
        "Incident Date", "Location", "Status", "Created At", "Updated At", "Resolved At",
    ]
    return _csv_response(headers, filtered, "fixmycampus_grievances_summary.csv")


@app.route("/admin/reports/monthly-summary.csv")
@admin_required
def export_monthly_summary_csv():
    """Exports monthly aggregated campus maintenance & expense summary CSV (Admin only)."""
    start_date = request.args.get("start_date", "").strip()
    end_date = request.args.get("end_date", "").strip()
    start_dt, end_dt, err = _validate_report_date_range(start_date, end_date)
    if err:
        return err, 400

    conn = get_db_connection()
    comp_rows = conn.execute("SELECT status, submitted_at FROM complaints").fetchall()
    exp_rows = conn.execute("SELECT total_amount, approval_status, payment_status, submitted_at FROM repair_expenses").fetchall()
    grv_rows = conn.execute("SELECT created_at FROM grievances").fetchall()
    conn.close()

    buckets = defaultdict(lambda: {
        "total_complaints": 0, "open_complaints": 0, "resolved_complaints": 0,
        "approved_expenses": 0.0, "paid_expenses": 0.0, "grievance_count": 0,
    })

    for c in comp_rows:
        if not _in_date_range(c["submitted_at"], start_dt, end_dt):
            continue
        dt = _parse_campus_timestamp(c["submitted_at"])
        if not dt:
            continue
        ym = dt.strftime("%Y-%m")
        buckets[ym]["total_complaints"] += 1
        if c["status"] == "Resolved":
            buckets[ym]["resolved_complaints"] += 1
        else:
            buckets[ym]["open_complaints"] += 1

    for e in exp_rows:
        if not _in_date_range(e["submitted_at"], start_dt, end_dt):
            continue
        dt = _parse_campus_timestamp(e["submitted_at"])
        if not dt:
            continue
        ym = dt.strftime("%Y-%m")
        if e["approval_status"] == "Approved":
            buckets[ym]["approved_expenses"] += float(e["total_amount"] or 0)
        if e["payment_status"] == "Paid":
            buckets[ym]["paid_expenses"] += float(e["total_amount"] or 0)

    for g in grv_rows:
        if not _in_date_range(g["created_at"], start_dt, end_dt):
            continue
        dt = _parse_campus_timestamp(g["created_at"])
        if not dt:
            continue
        buckets[dt.strftime("%Y-%m")]["grievance_count"] += 1

    rows = [
        (
            m,
            buckets[m]["total_complaints"],
            buckets[m]["open_complaints"],
            buckets[m]["resolved_complaints"],
            round(buckets[m]["approved_expenses"], 2),
            round(buckets[m]["paid_expenses"], 2),
            buckets[m]["grievance_count"],
        )
        for m in sorted(buckets.keys())
    ]
    headers = [
        "Month", "Total Complaints", "Open Complaints", "Resolved Complaints",
        "Approved Expenses (Rs.)", "Paid Expenses (Rs.)", "Conduct Grievances",
    ]
    return _csv_response(headers, rows, "fixmycampus_monthly_summary.csv")


@app.route("/static/uploads/<path:filename>")
def serve_uploaded_photo(filename):
    """Serves uploaded complaint/completion photos from writable UPLOAD_FOLDER or bundled static/uploads."""
    safe_name = os.path.basename(filename)
    candidate = os.path.join(app.config["UPLOAD_FOLDER"], safe_name)
    if os.path.isfile(candidate):
        return send_from_directory(app.config["UPLOAD_FOLDER"], safe_name)
    bundled_dir = os.path.join(app.root_path, "static", "uploads")
    return send_from_directory(bundled_dir, safe_name)


# Run the development server when this script is run directly
if __name__ == "__main__":
    app.run(debug=os.environ.get("FLASK_DEBUG", "1").lower() in ("1", "true", "yes"))
