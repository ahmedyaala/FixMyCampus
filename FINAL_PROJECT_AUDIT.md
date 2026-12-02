# FixMyCampus — Final Project Audit Report (Pre-Debugging)

**Audit Date:** 2026-11-28  
**Project Scope Audited:** Phases 1–5 (`app.py`, AI/assignment modules, `fixmycampus.db`, 25 Jinja templates, 17 automated test suites)  
**Audit Mode:** Strictly read-only inspection and test execution — no application features or fixes were altered during this audit.

---

## 1. Overall Project Condition

**Condition:** **Functionally Complete & Stable Across All 5 Phases (with Security, Database Hygiene, and UI Polish Items Needed Before Production)**

- The Flask application (`app.py`, 4,920 lines) starts cleanly without import, syntax, or runtime crashes.
- All **25 HTML templates** parse without Jinja2 syntax errors and have **zero broken internal `href` or `action` links**.
- All parameterless `GET` routes were probed across Anonymous, Student, Staff, and Admin sessions and returned **zero `500 Internal Server Error` responses**.
- All **17 automated test suites** executed cleanly with **exit code `0`** (`ALL TEST SUITES PASSED!`).
- SQLite `PRAGMA integrity_check` passed (`ok`) and `PRAGMA foreign_key_check` reported **0 FK violations**, though several structural database, security, UI, and test-isolation issues were identified below for targeted debugging.

---

## 2. Features Verified

| Phase / Area | Verified Capabilities & Evidence |
| :--- | :--- |
| **Core Portal & Tracking** | Landing page (`/`), issue reporting (`/report`), student dashboard (`/dashboard`), status lifecycle (`Pending`, `In Progress`, `Resolved`), dedicated detail view (`/complaint/<tracking_id>`), Manage modal stay-open AJAX handling. |
| **AI & Smart Assignment** | Local category classifier (`complaint_classifier.py`, `classifier.py`), local safety/priority classifier (`priority_classifier.py`), priority override + audit trail (`priority_audit_logs`), staff matching engine (`assignment.py`), department/staff/student management (`/admin/staff`, `/admin/students`, `/admin/departments`, `/admin/categories`, `/admin/unassigned`, `/admin/assigned`). |
| **Phase 1: Registration & Inspection** | Student self-registration (`/student/register`) with Werkzeug password hashing and duplicate email/College ID rejection; Staff completion submission (`Pending Inspection`); Admin inspection approval & rework cycling (`rework_count`). |
| **Phase 2: Duplicate Detection** | Local TF-IDF + cosine duplicate detector (`duplicate_detector.py`), pre-submit check (`/report/check-duplicate`), public status link (`/issue-status/<tracking_id>`), Admin side-by-side Confirm Duplicate / Keep Separate actions (`/admin/complaint/<id>/duplicate-review`). |
| **Phase 3: Repair Expenses** | `repair_expenses` table, Staff assigned-complaint expense submission (`/staff/expenses/submit`) with server-side `quantity * unit_cost` verification, validation blocking negative/zero/tampered values, Admin review console (`/admin/expenses`, `/admin/expenses/<id>/review`) requiring rejection remarks and `Approved` gate before `Paid`, private receipt delivery (`/expenses/receipt/<id>`). |
| **Phase 4: Conduct & Grievances** | Separated `grievances` & `grievance_updates` tables, Student portal (`/grievance/student`) with `Anonymous` (zero-PII storage + hashed one-time PIN) and `Confidential` (Admin-only identity) modes, anonymous PIN lookup (`/grievance/track`) with brute-force `429` throttling, Staff misconduct reporting (`/grievance/staff`), Admin console (`/admin/grievances`), and Admin-only private evidence serving (`/admin/grievances/<id>/evidence`). |
| **Phase 5: Notifications, Logs, Analytics & CSV** | Role-isolated `notifications` (`/notifications`, `/notifications/<id>/read`, `/notifications/mark-all-read`) and navbar unread badges; Admin audit trail (`activity_logs`, `/admin/activity-logs`) keeping anonymous grievances PII-free; live SQLite Analytics Dashboard (`/admin/analytics`) with Chart.js visualizations and date validation; Admin-only formula-sanitized CSV exports (`/admin/reports/complaints.csv`, `expenses.csv`, `grievances.csv` excluding reporter identity, and `monthly-summary.csv`). |

---

## 3. Features Not Verified (Automated Tests vs Live Browser Verification)

- **Live Browser Execution Blocked (`chrome_devtools` MCP Unavailable):** Attempted a live browser audit of `http://127.0.0.1:5000` via the `browser` subagent, which failed immediately because Google Chrome remote debugging was not active (`DevToolsActivePort` missing / `ENOENT` at `C:\Users\ahmed\AppData\Local\Google\Chrome\User Data\DevToolsActivePort`).
- **Explicit Distinction:**
  - **Verified ONLY via Automated Flask `test_client()` & Code/Template Inspection (NOT Live Chrome Click-Through):**
    - Chart.js canvas rendering (`#categoryChart`, `#statusChart`, `#priorityChart`, `#monthlyChart`, `#grievanceChart`) in `admin_dashboard.html` and `admin_analytics.html`.
    - Interactive Admin Manage modal dropdown behavior (`openAdminModal`, priority-change reason display, AJAX save) and Urgent Alert Web Audio chime (`playAlertChime()`).
    - Pre-submit duplicate-check JS modal in `report.html`, receipt image/PDF preview modal in `admin_expenses.html`, live expense calculation JS in `staff_dashboard.html`, and mobile/desktop CSS responsiveness across the 25 templates.
  - All backend routes, authentication, RBAC (`403`/`302`), SQLite persistence, CSV exports, and Jinja2 template parsing were verified directly through the 17 automated test suites (`test_client()`) and read-only audit scripts.

---

## 4. Runtime Errors

- **No Python runtime exceptions or `500` HTTP errors** occurred during startup or across any tested GET/POST endpoints.
- **Observed Background Polling Noise in Live Dev Server (`task-1438` logs):** When an Admin dashboard tab remains open in a browser after logout or session expiry, the 15-second `setInterval` poller (`templates/admin_dashboard.html`) repeatedly hits `GET /admin/api/urgent-alerts` -> `302 /admin/login` and calls `r.json()` on the HTML redirect unless `r.redirected` / status `401` is checked (caught by `.catch(() => {})`, causing unnecessary server traffic).

---

## 5. UI Problems

1. **No Direct Link on Homepage (`index.html`) to Anonymous Student Grievance Portal (`/grievance/student`):** Although `/grievance/student` allows unauthenticated anonymous reporting (`GET -> 200`), `templates/index.html` only exposes maintenance reporting (`/report`) and login links, forcing anonymous students to discover `/grievance/student` via `/dashboard`.
2. **Confusing Footer Link Label in `templates/index.html` (Line 386):** Footer links `/admin/login` with text `"Staff Admin Login"`, which mixes terminology with `/staff/login` (`Staff Login`).
3. **Missing Mobile Sidebar Toggle on Secondary Admin Pages:** `admin_dashboard.html` provides a mobile drawer toggle, whereas subpages (`admin_expenses.html`, `admin_grievances.html`, `admin_activity_logs.html`, `admin_analytics.html`, `admin_unassigned.html`, `admin_assigned.html`, `admin_staff.html`, `admin_departments.html`, `admin_categories.html`) hide `.admin-sidebar` below `960px` width without a hamburger toggle button, making sidebar links unreachable on narrow screens.
4. **No Custom `404.html` / `500.html` Error Pages:** Nonexistent URLs render Flask's raw default HTML error page (and Werkzeug debugger tracebacks when `debug=True` is active).
5. **Minor Role UX Mismatch on `/report` for Signed-in Admins:** Staff are redirected away from `/report` to `/staff/dashboard`, whereas an Admin receives `200` on `/report` and sees confirmation buttons pointing to `/dashboard` (which returns `403` for Admin).

---

## 6. Security Issues

1. **No CSRF Protection on All 38 HTML `POST` Forms (High):** None of the POST forms across 17 templates include CSRF tokens, and `SESSION_COOKIE_HTTPONLY` / `SESSION_COOKIE_SAMESITE` are not explicitly set in `app.py`.
2. **Open Redirect via Unvalidated `next` Query Parameter (High):** `student_login()`, `staff_login()`, and `admin_login()` in `app.py` redirect directly to `request.args.get("next")` without verifying that the target is a safe local relative path (allowing external redirects such as `?next=https://evil.example`).
3. **Unescaped `innerHTML` in `admin_dashboard.html` Priority History Modal (High):** In `openAdminModal()`, `histList.innerHTML` interpolates `h.change_reason`, `h.admin_username`, `h.previous_priority`, `h.new_priority`, and `h.changed_at` directly without HTML-escaping (`&lt;`/`&gt;`).
4. **Hardcoded Fallback `SECRET_KEY`, `debug=True`, and Default `admin / admin123` Credential (High):** `app.secret_key` falls back to `"fixmycampus-super-secret-key-2026"`, `app.run(debug=True)` enables the interactive debugger if launched via `python app.py`, and the seeded default admin account still uses `admin123`.
5. **No Global `MAX_CONTENT_LENGTH` Upload Limit or Photo Size Limit on `/report` & `/staff/complaint/<id>/update` (Medium):** While Phase 3/4 receipt and evidence uploads enforce 5 MB after stream inspection, `app.config['MAX_CONTENT_LENGTH']` is unset and student/staff complaint photos have no server-side size limit.
6. **Decorators Do Not Re-Verify `active = 1` on Existing Sessions (Medium):** `@student_required` and `@staff_required` trust session cookies until logout rather than re-checking `active = 1` in SQLite if an Admin disables an account mid-session.
7. **Global In-Memory Anonymous Rate Limiter Can Cause Cross-User `429` & Resets on Restart (Medium):** `_anon_submit_timestamps` limits total anonymous grievance submissions globally across all anonymous reporters (by design to avoid IP logging), meaning a burst from one user could temporarily throttle others; both rate-limit deques reset on server restart.

---

## 7. Database Issues

1. **`PRAGMA foreign_keys` Disabled (`0`) on Connections (High):** `get_db_connection()` does not execute `PRAGMA foreign_keys = ON`. Declared `FOREIGN KEY` constraints (`ON DELETE CASCADE` / `ON DELETE SET NULL`) on `repair_expenses`, `grievance_updates`, and `grievances` are not enforced at SQLite runtime.
2. **17 Orphaned `complaints.student_id` Rows in `fixmycampus.db` (High):** Historical non-cleaning tests left 17 complaint rows referencing non-existent `student_id` values (`999999` and `1`).
3. **Legacy Test Suites Mutate Live `fixmycampus.db` and `static/uploads/` (Medium):** While newer suites (`test_phase1` through `test_phase5`, `test_priority_classifier.py`, `test_role_auth_and_modal.py`) clean up their synthetic records, older test scripts (`test_admin.py`, `test_dashboard.py`, `test_report.py`, `test_sqlite.py`, `test_status_change.py`, etc.) permanently insert test complaints and upload images into `static/uploads/` on every full run (total complaints rose from `233` pre-audit to `242` post-test-run; `activity_logs` at `205` rows; `notifications` at `146` rows).
4. **Legacy Staff Account `STF-001` Has Empty `password_hash` (Low):** `Ramesh Electrician` (`id=1`, `STF-001`) has `has_hash: False`, so login via `/staff/login` fails until Admin assigns a password in `/admin/staff`.

---

## 8. Failed Tests

- **0 Failed Test Suites (`17 / 17 Passed`).**
- Command executed during audit: `run_all_tests.py` across all 17 suites:
  - `test_admin.py` (EXIT CODE 0)
  - `test_complaint_classifier.py` (Ran 5 tests, OK, EXIT CODE 0)
  - `test_dashboard.py` (EXIT CODE 0)
  - `test_features.py` (Ran 5 tests, OK, EXIT CODE 0)
  - `test_phase1_registration_and_inspection.py` (Ran 2 tests, OK, EXIT CODE 0)
  - `test_phase2_duplicate_detection.py` (Ran 6 tests, OK, EXIT CODE 0)
  - `test_phase3_expenses.py` (Ran 2 tests, OK, EXIT CODE 0)
  - `test_phase4_grievances.py` (Ran 2 tests, OK, EXIT CODE 0)
  - `test_phase5_notifications_analytics.py` (Ran 2 tests, OK, EXIT CODE 0)
  - `test_priority_and_categories.py` (Ran 10 tests, OK, EXIT CODE 0)
  - `test_priority_classifier.py` (Ran 6 tests, OK, EXIT CODE 0)
  - `test_report.py` (EXIT CODE 0)
  - `test_role_auth_and_modal.py` (Ran 3 tests, OK, EXIT CODE 0)
  - `test_saas_dashboard.py` (EXIT CODE 0)
  - `test_smart_campus.py` (Ran 7 tests, OK, EXIT CODE 0)
  - `test_sqlite.py` (EXIT CODE 0)
  - `test_status_change.py` (EXIT CODE 0)
- **Existing Accounts Preserved:** Student `ahmed yaala` (`2AB24CI006`) and Staff `Ramesh Electrician` (`STF-001`), `patil` (`STF-002`), and `awla` (`AITM-69`) remain intact.

---

## 9. Priority-Wise Bug & Issue List

### Critical
- *None observed causing application crash, unauthenticated private grievance/receipt leaks, or data loss across the audited baseline.*

### High
1. **No CSRF token protection across all 38 `POST` forms** and missing `SESSION_COOKIE_HTTPONLY` / `SESSION_COOKIE_SAMESITE` defaults.
2. **Open Redirect vulnerability** via unvalidated `?next=` parameter on `/student/login`, `/staff/login`, and `/admin/login`.
3. **Unescaped `innerHTML` DOM XSS vector** in `templates/admin_dashboard.html` (`histList.innerHTML` in `openAdminModal()`).
4. **Weak production configuration defaults:** hardcoded `SECRET_KEY` fallback, `debug=True`, and default `admin / admin123` credentials.
5. **`PRAGMA foreign_keys = ON` missing in `get_db_connection()`**, leaving SQLite FK cascades inactive at runtime, plus **17 orphaned `student_id` rows** in `complaints`.

### Medium
6. **Legacy test suites pollute live `fixmycampus.db` & `static/uploads/`** instead of rolling back or isolating against a temporary test database copy.
7. **Missing global `MAX_CONTENT_LENGTH`** and missing file size limits on `/report` & staff completion photo uploads.
8. **`@student_required` / `@staff_required` do not check `active = 1` in SQLite** for active sessions if an account is disabled mid-session.
9. **Homepage (`index.html`) lacks a direct Anonymous Grievance Portal (`/grievance/student`) link** and mislabels `/admin/login` in the footer as `"Staff Admin Login"`.
10. **Admin alert poller (`/admin/api/urgent-alerts`) continues polling on `302` redirect** after session expiration.

### Low
11. **Missing mobile sidebar drawer button** on secondary Admin pages (`admin_expenses.html`, `admin_grievances.html`, `admin_activity_logs.html`, `admin_analytics.html`, etc.).
12. **Missing custom `404.html` / `500.html` error handlers** and minor Admin `/report` post-confirmation `/dashboard` link mismatch.
13. **Legacy Staff `STF-001` lacks a `password_hash`** (`has_hash: False`) until updated by Admin.
14. **In-memory Phase 4 rate limiters** reset on restart and share a global window for anonymous submissions.

---

## 10. Recommended Debugging Order

1. **Step 1 — Security Hardening (`app.py` & `templates/`):**
   - Enforce safe relative URL validation on all login `?next=` redirects (`urlparse` scheme/netloc empty check).
   - Escape all values inserted via `innerHTML` in `admin_dashboard.html` (`histList.innerHTML`), `admin_expenses.html`, and `report.html` (or use `textContent` / DOM nodes).
   - Add lightweight built-in session CSRF token generation/verification (`csrf_token` template global + `before_request`/form checks) and set `SESSION_COOKIE_HTTPONLY = True`, `SESSION_COOKIE_SAMESITE = "Lax"`.
   - Set `app.config["MAX_CONTENT_LENGTH"] = 10 * 1024 * 1024` (or `5 * 1024 * 1024` + photo limit on `/report`), disable `debug=True` by default via env flag (`FLASK_DEBUG=1`), and encourage changing default `admin123` / `SECRET_KEY`.
2. **Step 2 — Database & Session Integrity (`app.py` + `fixmycampus.db`):**
   - Enable `conn.execute("PRAGMA foreign_keys = ON")` inside `get_db_connection()`.
   - Safely clean up the 17 orphaned test `student_id` rows (`NULL` or delete strictly verified test rows without touching real student `ahmed yaala` or legitimate complaints), and set a password for `STF-001` via Admin Staff Edit if needed for testing.
   - Re-check `active = 1` in `@student_required` / `@staff_required` and stop `/admin/api/urgent-alerts` JS polling when `r.redirected || r.status === 401 || r.status === 403`.
3. **Step 3 — Test Isolation & Cleanup:**
   - Update legacy test scripts (`test_admin.py`, `test_dashboard.py`, `test_report.py`, `test_sqlite.py`, `test_status_change.py`, `test_priority_and_categories.py`, etc.) or test harness to use temporary DB copies / cleanup hooks so running tests no longer adds rows/files to production `fixmycampus.db` or `static/uploads/`.
4. **Step 4 — UI & Error Handling Polish:**
   - Fix `index.html` footer label (`"Admin Login"`), optionally add an `"Anonymous Conduct Grievance"` link on `index.html`, add responsive mobile sidebar toggle buttons to secondary Admin pages, and add custom `@app.errorhandler(404)` / `@app.errorhandler(500)` handlers.
5. **Step 5 — Final Post-Debug Verification:**
   - Re-run all 17 test suites + manual live browser smoke pass across Student, Staff, and Admin portals (confirming Charts, Modals, Notifications, Grievances, and CSV downloads end-to-end).
