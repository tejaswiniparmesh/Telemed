"""TeleMed - Telemedicine Management System (Flask).

Roles : doctor / patient
Features: role-first sign in, consent-based access to medical records,
          chat with permanent history, audio + video consultations (WebRTC).
Run   : python app.py   ->  http://127.0.0.1:5000
"""
import json
import os
import re
import secrets
import time
from datetime import date, datetime, timedelta
from functools import wraps

from flask import (Flask, abort, flash, g, jsonify, redirect, render_template,
                   request, send_from_directory, session, url_for)
from markupsafe import Markup, escape
from werkzeug.security import check_password_hash, generate_password_hash
from werkzeug.utils import secure_filename

import database

BASE_DIR = os.path.abspath(os.path.dirname(__file__))
app = Flask(__name__)


# --------------------------------------------------------------------------
# Configuration
# --------------------------------------------------------------------------
def _secret_key():
    key = os.environ.get("FLASK_SECRET_KEY")
    if key:
        return key
    path = os.path.join(BASE_DIR, ".secret_key")      # generated once, kept locally
    if not os.path.exists(path):
        with open(path, "w") as fh:
            fh.write(secrets.token_hex(32))
    with open(path) as fh:
        return fh.read().strip()


app.secret_key = _secret_key()
app.config.update(
    UPLOAD_FOLDER=os.path.join(BASE_DIR, "uploads"),
    MAX_CONTENT_LENGTH=10 * 1024 * 1024,
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    PERMANENT_SESSION_LIFETIME=timedelta(hours=8),
    TEMPLATES_AUTO_RELOAD=True,
)
os.makedirs(app.config["UPLOAD_FOLDER"], exist_ok=True)

ALLOWED_EXT = {"pdf", "jpg", "jpeg", "png"}
RECORD_CATEGORIES = ["Lab report", "Prescription", "Imaging / Scan", "Discharge summary",
                     "Vaccination", "Insurance", "Other"]
BLOOD_GROUPS = ["A+", "A-", "B+", "B-", "AB+", "AB-", "O+", "O-"]
GENDERS = ["Female", "Male", "Other", "Prefer not to say"]
RING_SECONDS = 45          # how long a call rings before it counts as missed
STALE_SECONDS = 20         # a call side that stops polling this long is considered gone

ACTION_TEXT = {
    "requested": "requested access to your records",
    "approved": "was granted access to your records",
    "rejected": "had an access request declined",
    "revoked": "had access revoked",
    "viewed_records": "opened your medical records",
    "viewed_record": "viewed a record",
    "added_note": "added a note to a record",
}


# --------------------------------------------------------------------------
# Database helpers
# --------------------------------------------------------------------------
def db():
    if "db" not in g:
        g.db = database.get_db()
    return g.db


@app.teardown_appcontext
def close_db(_exc):
    conn = g.pop("db", None)
    if conn is not None:
        conn.close()


def q(sql, args=()):
    return db().execute(sql, args).fetchall()


def q1(sql, args=()):
    return db().execute(sql, args).fetchone()


def ex(sql, args=()):
    cur = db().execute(sql, args)
    db().commit()
    return cur


def log_access(patient_id, doctor_id, action, record=None):
    db().execute(
        "INSERT INTO access_logs (patient_id, doctor_id, record_id, record_title, action) "
        "VALUES (?,?,?,?,?)",
        (patient_id, doctor_id, record["id"] if record else None,
         record["title"] if record else None, action))


# --------------------------------------------------------------------------
# Template helpers
# --------------------------------------------------------------------------
@app.template_filter("utc")
def utc_filter(value, fmt="datetime"):
    """Render a UTC timestamp as <time>; app.js converts it to the viewer's timezone."""
    if not value:
        return "—"
    iso = str(value).replace(" ", "T") + "Z"
    return Markup(f'<time class="dt" data-fmt="{escape(fmt)}" datetime="{escape(iso)}">'
                  f'{escape(value)} UTC</time>')


@app.template_filter("age")
def age_filter(dob):
    try:
        d = datetime.strptime(dob, "%Y-%m-%d").date()
    except (TypeError, ValueError):
        return "—"
    t = date.today()
    return t.year - d.year - ((t.month, t.day) < (d.month, d.day))


@app.template_filter("initials")
def initials(name):
    parts = [p for p in re.sub(r"^(dr\.?\s+)", "", name or "", flags=re.I).split() if p]
    return "".join(p[0] for p in parts[:2]).upper() or "?"


@app.template_filter("pid")
def pid_filter(user_id):
    return f"PT-{int(user_id):04d}"


@app.template_filter("did")
def did_filter(user_id):
    return f"DR-{int(user_id):04d}"


NAV = {
    "doctor": [
        ("doctor_home", "Dashboard", "home"),
        ("doctor_patients", "Patient List", "users"),
        ("doctor_search", "Search Patients", "search"),
        ("doctor_requests", "Consultation Requests", "inbox"),
        ("doctor_records", "Approved Patient Records", "folder"),
        ("consult", "Consultations", "video"),
        ("doctor_history", "Access History", "clock"),
        ("doctor_profile", "Doctor Profile", "user"),
    ],
    "patient": [
        ("patient_home", "Dashboard", "home"),
        ("patient_profile", "My Profile", "user"),
        ("patient_records", "My Medical Records", "file"),
        ("patient_doctors", "Find a Doctor", "search"),
        ("patient_requests", "My Consultations", "inbox"),
        ("patient_permissions", "Manage Permissions", "shield"),
        ("consult", "Consultations", "video"),
        ("patient_history", "Access History", "clock"),
        ("patient_security", "Security Settings", "lock"),
    ],
}


@app.context_processor
def inject_globals():
    ctx = {"csrf_token": session.get("csrf", ""), "nav": [], "badges": {},
           "i": app.jinja_env.get_template("_icons.html").module,
           "today": date.today().isoformat()}
    user = g.get("user")
    if user:
        ctx["nav"] = NAV[user["role"]]
        ctx["badges"] = counters(user)
    return ctx


def counters(user):
    unread = q1("SELECT COUNT(*) c FROM messages WHERE receiver_id=? AND read_at IS NULL",
                (user["id"],))["c"]
    if user["role"] == "doctor":      # consultation requests waiting for the doctor's reply
        pending = q1("SELECT COUNT(*) c FROM appointments WHERE doctor_id=? AND status='pending'",
                     (user["id"],))["c"]
    else:
        pending = 0
    return {"requests": pending, "messages": unread}


# --------------------------------------------------------------------------
# Security: sessions, CSRF, auth decorators, headers
# --------------------------------------------------------------------------
@app.before_request
def load_user():
    if "csrf" not in session:
        session["csrf"] = secrets.token_urlsafe(24)
    g.user = None
    uid = session.get("uid")
    if uid:
        g.user = q1("SELECT * FROM users WHERE id=?", (uid,))
        if not g.user:
            session.clear()
    if request.method == "POST":
        token = request.headers.get("X-CSRF-Token") or request.form.get("csrf", "")
        if not secrets.compare_digest(token, session.get("csrf", "")):
            if request.path.startswith("/api/"):
                return jsonify(ok=False, error="Session expired. Please refresh the page."), 400
            flash("Your session expired. Please try again.", "error")
            return redirect(request.referrer or url_for("landing"))


@app.after_request
def secure_headers(resp):
    resp.headers["X-Content-Type-Options"] = "nosniff"
    resp.headers["X-Frame-Options"] = "SAMEORIGIN"
    resp.headers["Referrer-Policy"] = "same-origin"
    resp.headers["Permissions-Policy"] = "camera=(self), microphone=(self)"
    if not request.path.startswith("/static/"):
        resp.headers["Cache-Control"] = "no-store"
    return resp


def login_required(role=None):
    def deco(fn):
        @wraps(fn)
        def wrapper(*a, **kw):
            if not g.user:
                if request.path.startswith("/api/"):
                    return jsonify(ok=False, error="Please sign in again."), 401
                return redirect(url_for("landing"))
            if role and g.user["role"] != role:
                if request.path.startswith("/api/"):
                    return jsonify(ok=False, error="Not allowed."), 403
                abort(403)
            return fn(*a, **kw)
        return wrapper
    return deco


def home_for(user):
    return url_for(f"{user['role']}_home")


@app.errorhandler(403)
def err403(_e):
    return render_template("error.html", code=403, title="Access denied",
                           text="You don't have permission to open this page."), 403


@app.errorhandler(404)
def err404(_e):
    return render_template("error.html", code=404, title="Page not found",
                           text="The page you are looking for doesn't exist."), 404


@app.errorhandler(413)
def err413(_e):
    flash("That file is too large. The limit is 10 MB.", "error")
    return redirect(request.referrer or url_for("landing"))


# simple in-memory brute-force guard
_failed = {}


def _throttled(key):
    now = time.time()
    hits = [t for t in _failed.get(key, []) if now - t < 300]
    _failed[key] = hits
    return len(hits) >= 5


# --------------------------------------------------------------------------
# Landing + authentication
# --------------------------------------------------------------------------
@app.route("/")
def landing():
    if g.user:
        return redirect(home_for(g.user))
    return render_template("landing.html")


def _check_role(role):
    if role not in ("doctor", "patient"):
        abort(404)


@app.route("/login/<role>", methods=["GET", "POST"])
def login(role):
    _check_role(role)
    if g.user:
        return redirect(home_for(g.user))
    if request.method == "POST":
        email = request.form.get("email", "").strip().lower()
        password = request.form.get("password", "")
        key = f"{request.remote_addr}|{email}"
        if _throttled(key):
            flash("Too many failed attempts. Please wait a few minutes and try again.", "error")
            return redirect(url_for("login", role=role))
        user = q1("SELECT * FROM users WHERE email=?", (email,))
        if user and check_password_hash(user["password_hash"], password):
            if user["role"] != role:
                other = user["role"]
                flash(f"This email is registered as a {other}. Please use the {other} sign in.", "error")
                return redirect(url_for("login", role=other))
            session.clear()
            session.permanent = True
            session["uid"] = user["id"]
            session["csrf"] = secrets.token_urlsafe(24)
            ex("UPDATE users SET last_login=datetime('now') WHERE id=?", (user["id"],))
            return redirect(url_for(f"{role}_home"))
        _failed.setdefault(key, []).append(time.time())
        flash("Incorrect email or password.", "error")
        return redirect(url_for("login", role=role))
    return render_template("auth.html", role=role, mode="login")


def _valid_password(pw):
    return len(pw) >= 8 and re.search(r"[A-Za-z]", pw) and re.search(r"\d", pw)


@app.route("/register/<role>", methods=["GET", "POST"])
def register(role):
    _check_role(role)
    if g.user:
        return redirect(home_for(g.user))
    if request.method == "POST":
        f = request.form
        name = f.get("name", "").strip()
        email = f.get("email", "").strip().lower()
        password = f.get("password", "")
        phone = f.get("phone", "").strip()
        error = None
        if len(name) < 2:
            error = "Please enter your full name."
        elif not re.match(r"^[^@\s]+@[^@\s]+\.[^@\s]+$", email):
            error = "Please enter a valid email address."
        elif not _valid_password(password):
            error = "Password must be at least 8 characters and include a letter and a number."
        elif password != f.get("confirm", ""):
            error = "The two passwords do not match."
        elif role == "doctor" and (not f.get("specialization", "").strip() or not f.get("license_no", "").strip()):
            error = "Specialization and medical licence number are required for doctors."
        elif q1("SELECT 1 FROM users WHERE email=?", (email,)):
            error = "An account with this email already exists. Try signing in."
        if error:
            flash(error, "error")
            return render_template("auth.html", role=role, mode="register", form=f), 400

        if role == "doctor":
            cur = ex("""INSERT INTO users (role,name,email,password_hash,phone,specialization,
                        license_no,experience_years,hospital) VALUES ('doctor',?,?,?,?,?,?,?,?)""",
                     (name if name.lower().startswith("dr") else f"Dr. {name}", email,
                      generate_password_hash(password), phone, f.get("specialization", "").strip(),
                      f.get("license_no", "").strip(), int(f.get("experience") or 0),
                      f.get("hospital", "").strip()))
        else:
            cur = ex("""INSERT INTO users (role,name,email,password_hash,phone,dob,gender,blood_group)
                        VALUES ('patient',?,?,?,?,?,?,?)""",
                     (name, email, generate_password_hash(password), phone,
                      f.get("dob", ""), f.get("gender", ""), f.get("blood_group", "")))
        flash("Account created. Please sign in.", "success")
        return redirect(url_for("login", role=role))
    return render_template("auth.html", role=role, mode="register", form={})


@app.route("/logout", methods=["POST"])
def logout():
    session.clear()
    flash("You have been signed out securely.", "success")
    return redirect(url_for("landing"))


# --------------------------------------------------------------------------
# Shared helpers for access control
# --------------------------------------------------------------------------
def access_row(patient_id, doctor_id):
    return q1("SELECT * FROM access_requests WHERE patient_id=? AND doctor_id=?",
              (patient_id, doctor_id))


def has_access(patient_id, doctor_id):
    row = access_row(patient_id, doctor_id)
    return bool(row and row["status"] == "approved")


def get_patient_or_404(pid):
    p = q1("SELECT * FROM users WHERE id=? AND role='patient'", (pid,))
    if not p:
        abort(404)
    return p


# --------------------------------------------------------------------------
# DOCTOR
# --------------------------------------------------------------------------
@app.route("/doctor")
@login_required("doctor")
def doctor_home():
    me = g.user["id"]
    stats = {
        "patients": q1("SELECT COUNT(*) c FROM users WHERE role='patient'")["c"],
        "approved": q1("SELECT COUNT(*) c FROM access_requests WHERE doctor_id=? AND status='approved'", (me,))["c"],
        "pending": q1("SELECT COUNT(*) c FROM appointments WHERE doctor_id=? AND status='pending'", (me,))["c"],
        "unread": counters(g.user)["messages"],
    }
    return render_template("doctor/home.html", stats=stats)


def _patient_rows(search=""):
    me = g.user["id"]
    sql = """SELECT u.*, ar.status AS access_status,
             EXISTS (SELECT 1 FROM appointments ap WHERE ap.patient_id=u.id AND ap.doctor_id=? AND ap.status='accepted') AS accepted
             FROM users u
             LEFT JOIN access_requests ar ON ar.patient_id=u.id AND ar.doctor_id=?
             WHERE u.role='patient'"""
    args = [me, me]
    if search:
        like = f"%{search}%"
        num = re.sub(r"\D", "", search)
        sql += " AND (u.name LIKE ? OR u.blood_group = ? OR u.gender LIKE ?" + (" OR u.id = ?" if num else "") + ")"
        args += [like, search.upper(), like] + ([int(num)] if num else [])
    sql += " ORDER BY u.name COLLATE NOCASE"
    return q(sql, args)


@app.route("/doctor/patients")
@login_required("doctor")
def doctor_patients():
    return render_template("doctor/patients.html", patients=_patient_rows())


@app.route("/doctor/search")
@login_required("doctor")
def doctor_search():
    term = request.args.get("q", "").strip()
    results = _patient_rows(term) if term else None
    return render_template("doctor/search.html", term=term, patients=results)


@app.route("/doctor/requests")
@login_required("doctor")
def doctor_requests():
    rows = q("""SELECT ap.*, u.name AS patient_name, u.blood_group, u.gender, u.dob
                FROM appointments ap JOIN users u ON u.id=ap.patient_id
                WHERE ap.doctor_id=? ORDER BY (ap.status='pending') DESC, ap.requested_at DESC""",
             (g.user["id"],))
    return render_template("doctor/requests.html", rows=rows)


@app.route("/doctor/requests/<int:appt_id>/<decision>", methods=["POST"])
@login_required("doctor")
def doctor_decide(appt_id, decision):
    """Doctor accepts or declines a consultation request sent by a patient."""
    if decision not in ("accept", "decline"):
        abort(404)
    me = g.user["id"]
    row = q1("SELECT * FROM appointments WHERE id=? AND doctor_id=?", (appt_id, me))
    if not row:
        abort(404)
    if row["status"] != "pending":
        flash("That request was already handled (or the patient cancelled it).", "info")
        return redirect(url_for("doctor_requests"))
    note = request.form.get("note", "").strip()[:300]
    status = "accepted" if decision == "accept" else "declined"
    db().execute("UPDATE appointments SET status=?, doctor_note=?, responded_at=datetime('now') WHERE id=?",
                 (status, note, appt_id))
    if status == "accepted" and row["share_records"]:
        # the patient agreed to share records when booking, so accepting opens them to this doctor
        ar = access_row(row["patient_id"], me)
        if ar:
            if ar["status"] != "approved":
                db().execute("UPDATE access_requests SET status='approved', responded_at=datetime('now') "
                             "WHERE id=?", (ar["id"],))
                log_access(row["patient_id"], me, "approved")
        else:
            db().execute("INSERT INTO access_requests (patient_id, doctor_id, status, message, responded_at) "
                         "VALUES (?,?, 'approved', 'Shared by patient with consultation request', datetime('now'))",
                         (row["patient_id"], me))
            log_access(row["patient_id"], me, "approved")
    db().commit()
    flash("Consultation accepted. You can now chat or call the patient." if status == "accepted"
          else "Consultation request declined.", "success")
    return redirect(url_for("doctor_requests"))


@app.route("/doctor/records")
@login_required("doctor")
def doctor_records():
    rows = q("""SELECT u.*, ar.responded_at,
                (SELECT COUNT(*) FROM records r WHERE r.patient_id=u.id) AS record_count
                FROM access_requests ar JOIN users u ON u.id=ar.patient_id
                WHERE ar.doctor_id=? AND ar.status='approved' ORDER BY u.name COLLATE NOCASE""",
            (g.user["id"],))
    return render_template("doctor/records.html", patients=rows)


@app.route("/doctor/records/<int:pid>")
@login_required("doctor")
def doctor_patient_records(pid):
    patient = get_patient_or_404(pid)
    if not has_access(pid, g.user["id"]):
        flash("The patient has not shared their records with you. They can do so when requesting a consultation.", "error")
        return redirect(url_for("doctor_requests"))
    records = q("SELECT * FROM records WHERE patient_id=? ORDER BY uploaded_at DESC", (pid,))
    notes = {}
    for n in q("""SELECT n.*, u.name AS doctor_name FROM record_notes n JOIN users u ON u.id=n.doctor_id
                  WHERE n.record_id IN (SELECT id FROM records WHERE patient_id=?) ORDER BY n.created_at""", (pid,)):
        notes.setdefault(n["record_id"], []).append(n)
    log_access(pid, g.user["id"], "viewed_records")
    db().commit()
    return render_template("doctor/patient_records.html", patient=patient, records=records, notes=notes)


@app.route("/doctor/records/<int:pid>/note/<int:rid>", methods=["POST"])
@login_required("doctor")
def doctor_add_note(pid, rid):
    if not has_access(pid, g.user["id"]):
        abort(403)
    rec = q1("SELECT * FROM records WHERE id=? AND patient_id=?", (rid, pid))
    note = request.form.get("note", "").strip()[:1000]
    if not rec:
        abort(404)
    if note:
        db().execute("INSERT INTO record_notes (record_id, doctor_id, note) VALUES (?,?,?)",
                     (rid, g.user["id"], note))
        log_access(pid, g.user["id"], "added_note", rec)
        db().commit()
        flash("Note added. The patient can see it next to the record.", "success")
    return redirect(url_for("doctor_patient_records", pid=pid) + f"#rec{rid}")


@app.route("/doctor/history")
@login_required("doctor")
def doctor_history():
    rows = q("""SELECT l.*, u.name AS patient_name FROM access_logs l JOIN users u ON u.id=l.patient_id
                WHERE l.doctor_id=? ORDER BY l.id DESC LIMIT 200""", (g.user["id"],))
    return render_template("doctor/history.html", rows=rows, ACTION_TEXT=ACTION_TEXT)


@app.route("/doctor/profile", methods=["GET", "POST"])
@login_required("doctor")
def doctor_profile():
    if request.method == "POST":
        f = request.form
        if len(f.get("name", "").strip()) < 2 or not f.get("specialization", "").strip():
            flash("Name and specialization are required.", "error")
        else:
            ex("""UPDATE users SET name=?, phone=?, specialization=?, license_no=?, experience_years=?,
                  hospital=?, bio=? WHERE id=?""",
               (f["name"].strip(), f.get("phone", "").strip(), f["specialization"].strip(),
                f.get("license_no", "").strip(), int(f.get("experience") or 0),
                f.get("hospital", "").strip(), f.get("bio", "").strip()[:600], g.user["id"]))
            flash("Profile updated.", "success")
        return redirect(url_for("doctor_profile"))
    return render_template("doctor/profile.html")


# --------------------------------------------------------------------------
# PATIENT
# --------------------------------------------------------------------------
@app.route("/patient")
@login_required("patient")
def patient_home():
    me = g.user["id"]
    stats = {
        "records": q1("SELECT COUNT(*) c FROM records WHERE patient_id=?", (me,))["c"],
        "pending": q1("SELECT COUNT(*) c FROM appointments WHERE patient_id=? AND status='pending'", (me,))["c"],
        "doctors": q1("SELECT COUNT(DISTINCT doctor_id) c FROM appointments WHERE patient_id=? AND status='accepted'", (me,))["c"],
        "unread": counters(g.user)["messages"],
    }
    return render_template("patient/home.html", stats=stats)


@app.route("/patient/profile", methods=["GET", "POST"])
@login_required("patient")
def patient_profile():
    if request.method == "POST":
        f = request.form
        if len(f.get("name", "").strip()) < 2:
            flash("Please enter your name.", "error")
        else:
            ex("""UPDATE users SET name=?, phone=?, dob=?, gender=?, blood_group=?, address=?,
                  emergency_contact=? WHERE id=?""",
               (f["name"].strip(), f.get("phone", "").strip(), f.get("dob", ""), f.get("gender", ""),
                f.get("blood_group", ""), f.get("address", "").strip()[:300],
                f.get("emergency_contact", "").strip(), g.user["id"]))
            flash("Your details were saved.", "success")
        return redirect(url_for("patient_profile"))
    return render_template("patient/profile.html", BLOOD_GROUPS=BLOOD_GROUPS, GENDERS=GENDERS)


def _sniff_ok(ext, head):
    return ((ext == "pdf" and head.startswith(b"%PDF")) or
            (ext == "png" and head.startswith(b"\x89PNG")) or
            (ext in ("jpg", "jpeg") and head.startswith(b"\xff\xd8")))


@app.route("/patient/records")
@login_required("patient")
def patient_records():
    me = g.user["id"]
    records = q("SELECT * FROM records WHERE patient_id=? ORDER BY uploaded_at DESC", (me,))
    notes = {}
    for n in q("""SELECT n.*, u.name AS doctor_name FROM record_notes n JOIN users u ON u.id=n.doctor_id
                  WHERE n.record_id IN (SELECT id FROM records WHERE patient_id=?) ORDER BY n.created_at""", (me,)):
        notes.setdefault(n["record_id"], []).append(n)
    return render_template("patient/records.html", records=records, notes=notes,
                           categories=RECORD_CATEGORIES)


@app.route("/patient/records/upload", methods=["POST"])
@login_required("patient")
def patient_upload():
    title = request.form.get("title", "").strip()[:120]
    category = request.form.get("category", "Other")
    file = request.files.get("file")
    if not title or not file or not file.filename:
        flash("Please add a title and choose a file.", "error")
        return redirect(url_for("patient_records"))
    ext = file.filename.rsplit(".", 1)[-1].lower() if "." in file.filename else ""
    head = file.stream.read(8)
    file.stream.seek(0)
    original = secure_filename(file.filename)
    if ext not in ALLOWED_EXT or not original or not _sniff_ok(ext, head):
        flash("Only genuine PDF, JPG or PNG files are accepted.", "error")
        return redirect(url_for("patient_records"))
    stored = f"{g.user['id']}_{secrets.token_hex(8)}_{original}"
    file.save(os.path.join(app.config["UPLOAD_FOLDER"], stored))
    ex("INSERT INTO records (patient_id,title,category,description,file_name,stored_name) VALUES (?,?,?,?,?,?)",
       (g.user["id"], title, category if category in RECORD_CATEGORIES else "Other",
        request.form.get("description", "").strip()[:500], original, stored))
    flash("Record uploaded.", "success")
    return redirect(url_for("patient_records"))


@app.route("/patient/records/<int:rid>/delete", methods=["POST"])
@login_required("patient")
def patient_delete_record(rid):
    rec = q1("SELECT * FROM records WHERE id=? AND patient_id=?", (rid, g.user["id"]))
    if not rec:
        abort(404)
    path = os.path.join(app.config["UPLOAD_FOLDER"], rec["stored_name"])
    ex("DELETE FROM records WHERE id=?", (rid,))
    if os.path.exists(path):
        os.remove(path)
    flash("Record deleted.", "success")
    return redirect(url_for("patient_records"))


@app.route("/file/<int:rid>")
@login_required()
def record_file(rid):
    rec = q1("SELECT * FROM records WHERE id=?", (rid,))
    if not rec:
        abort(404)
    if g.user["role"] == "patient":
        if rec["patient_id"] != g.user["id"]:
            abort(403)
    else:
        if not has_access(rec["patient_id"], g.user["id"]):
            abort(403)
        log_access(rec["patient_id"], g.user["id"], "viewed_record", rec)
        db().commit()
    return send_from_directory(app.config["UPLOAD_FOLDER"], rec["stored_name"],
                               download_name=rec["file_name"],
                               as_attachment=request.args.get("download") == "1")


@app.route("/patient/doctors")
@login_required("patient")
def patient_doctors():
    me = g.user["id"]
    term = request.args.get("q", "").strip()
    sql = """SELECT u.*,
               (SELECT status FROM appointments a WHERE a.patient_id=? AND a.doctor_id=u.id
                ORDER BY a.id DESC LIMIT 1) AS last_status
             FROM users u WHERE u.role='doctor'"""
    args = [me]
    if term:
        like = f"%{term}%"
        sql += " AND (u.name LIKE ? OR u.specialization LIKE ? OR u.hospital LIKE ?)"
        args += [like, like, like]
    sql += " ORDER BY u.name COLLATE NOCASE"
    return render_template("patient/doctors.html", doctors=q(sql, args), term=term)


@app.route("/patient/doctors/<int:did>/request", methods=["POST"])
@login_required("patient")
def patient_book(did):
    """Patient asks a doctor for a consultation."""
    doc = q1("SELECT * FROM users WHERE id=? AND role='doctor'", (did,))
    if not doc:
        abort(404)
    me = g.user["id"]
    f = request.form
    reason = f.get("reason", "").strip()[:500]
    pdate = f.get("date", "").strip()
    ptime = f.get("time", "").strip()
    mode = f.get("mode", "video")
    if mode not in ("video", "audio", "chat"):
        mode = "video"
    if not reason:
        flash("Please tell the doctor briefly what you need help with.", "error")
        return redirect(url_for("patient_doctors"))
    if pdate:
        try:
            if datetime.strptime(pdate, "%Y-%m-%d").date() < date.today():
                flash("Preferred date can't be in the past.", "error")
                return redirect(url_for("patient_doctors"))
        except ValueError:
            pdate = ""
    if ptime and not re.fullmatch(r"\d{2}:\d{2}", ptime):
        ptime = ""
    if q1("SELECT 1 FROM appointments WHERE patient_id=? AND doctor_id=? AND status='pending'", (me, did)):
        flash(f"You already have a request waiting for {doc['name']}.", "info")
        return redirect(url_for("patient_requests"))
    db().execute("""INSERT INTO appointments (patient_id, doctor_id, reason, preferred_date, preferred_time,
                    mode, share_records) VALUES (?,?,?,?,?,?,?)""",
                 (me, did, reason, pdate, ptime, mode, 1 if f.get("share_records") else 0))
    db().commit()
    flash(f"Consultation request sent to {doc['name']}. You'll see their reply here.", "success")
    return redirect(url_for("patient_requests"))


@app.route("/patient/consultations")
@app.route("/patient/requests")
@login_required("patient")
def patient_requests():
    rows = q("""SELECT ap.*, u.name AS doctor_name, u.specialization, u.hospital
                FROM appointments ap JOIN users u ON u.id=ap.doctor_id
                WHERE ap.patient_id=? ORDER BY (ap.status='pending') DESC, ap.requested_at DESC""",
             (g.user["id"],))
    return render_template("patient/requests.html", rows=rows)


@app.route("/patient/consultations/<int:appt_id>/cancel", methods=["POST"])
@login_required("patient")
def patient_cancel(appt_id):
    row = q1("SELECT * FROM appointments WHERE id=? AND patient_id=?", (appt_id, g.user["id"]))
    if not row:
        abort(404)
    if row["status"] == "pending":
        db().execute("UPDATE appointments SET status='cancelled', responded_at=datetime('now') WHERE id=?",
                     (appt_id,))
        db().commit()
        flash("Request cancelled.", "success")
    else:
        flash("That request was already answered.", "info")
    return redirect(url_for("patient_requests"))


@app.route("/patient/permissions")
@login_required("patient")
def patient_permissions():
    approved = q("""SELECT ar.*, u.name AS doctor_name, u.specialization, u.hospital FROM access_requests ar
                    JOIN users u ON u.id=ar.doctor_id WHERE ar.patient_id=? AND ar.status='approved'
                    ORDER BY ar.responded_at DESC""", (g.user["id"],))
    ended = q("""SELECT ar.*, u.name AS doctor_name, u.specialization FROM access_requests ar
                 JOIN users u ON u.id=ar.doctor_id WHERE ar.patient_id=? AND ar.status IN ('revoked','rejected')
                 ORDER BY ar.responded_at DESC""", (g.user["id"],))
    return render_template("patient/permissions.html", approved=approved, ended=ended)


@app.route("/patient/permissions/<int:doctor_id>/revoke", methods=["POST"])
@login_required("patient")
def patient_revoke(doctor_id):
    row = access_row(g.user["id"], doctor_id)
    if row and row["status"] == "approved":
        db().execute("UPDATE access_requests SET status='revoked', responded_at=datetime('now') WHERE id=?",
                     (row["id"],))
        log_access(g.user["id"], doctor_id, "revoked")
        db().commit()
        flash("Access revoked. The doctor can no longer open your records.", "success")
    return redirect(url_for("patient_permissions"))


@app.route("/patient/history")
@login_required("patient")
def patient_history():
    rows = q("""SELECT l.*, u.name AS doctor_name, u.specialization FROM access_logs l
                JOIN users u ON u.id=l.doctor_id WHERE l.patient_id=? ORDER BY l.id DESC LIMIT 200""",
             (g.user["id"],))
    return render_template("patient/history.html", rows=rows, ACTION_TEXT=ACTION_TEXT)


@app.route("/patient/security", methods=["GET", "POST"])
@login_required("patient")
def patient_security():
    return _security_page("patient/security.html", "patient_security")


@app.route("/doctor/security", methods=["GET", "POST"])
@login_required("doctor")
def doctor_security():
    if request.method == "GET":
        return redirect(url_for("doctor_profile") + "#security")
    return _security_page(None, "doctor_profile")


def _security_page(template, endpoint):
    if request.method == "POST":
        cur, new, conf = (request.form.get(k, "") for k in ("current", "new", "confirm"))
        if not check_password_hash(g.user["password_hash"], cur):
            flash("Your current password is incorrect.", "error")
        elif not _valid_password(new):
            flash("New password must be at least 8 characters and include a letter and a number.", "error")
        elif new != conf:
            flash("The new passwords do not match.", "error")
        elif cur == new:
            flash("Choose a password you haven't used here before.", "error")
        else:
            ex("UPDATE users SET password_hash=? WHERE id=?", (generate_password_hash(new), g.user["id"]))
            session["csrf"] = secrets.token_urlsafe(24)
            flash("Password changed successfully.", "success")
        return redirect(url_for(endpoint) + ("#security" if endpoint == "doctor_profile" else ""))
    return render_template(template)


# --------------------------------------------------------------------------
# CONSULTATIONS - chat history + WebRTC calls
# --------------------------------------------------------------------------
def _peer_role():
    return "patient" if g.user["role"] == "doctor" else "doctor"


def _can_consult(patient_id, doctor_id):
    """Chat/calls open once a doctor accepted the patient's request (or they already talked before)."""
    return bool(q1("SELECT 1 FROM appointments WHERE patient_id=? AND doctor_id=? AND status='accepted' "
                   "UNION SELECT 1 FROM messages WHERE (sender_id=? AND receiver_id=?) OR (sender_id=? AND receiver_id=?) "
                   "LIMIT 1", (patient_id, doctor_id, patient_id, doctor_id, doctor_id, patient_id)))


def _get_peer(peer_id):
    peer = q1("SELECT * FROM users WHERE id=? AND role=?", (peer_id, _peer_role()))
    if not peer:
        return None
    me = g.user
    pat, doc = (me["id"], peer["id"]) if me["role"] == "patient" else (peer["id"], me["id"])
    return peer if _can_consult(pat, doc) else None


@app.route("/consult")
@app.route("/consult/<int:peer_id>")
@login_required()
def consult(peer_id=None):
    peer = _get_peer(peer_id) if peer_id else None
    if peer_id and not peer:
        abort(404)
    boot = {
        "me": {"id": g.user["id"], "name": g.user["name"], "role": g.user["role"]},
        "peer": _user_json(peer) if peer else None,
        "answer": request.args.get("answer", type=int),
    }
    return render_template("consult.html", boot=boot, peer=peer)


def _user_json(u):
    if u["role"] == "doctor":
        sub = u["specialization"] or "Doctor"
    else:
        sub = pid_filter(u["id"])
    return {"id": u["id"], "name": u["name"], "sub": sub, "role": u["role"]}


def _message_json(m):
    d = {"id": m["id"], "mine": m["sender_id"] == g.user["id"], "kind": m["kind"],
         "created_at": m["created_at"].replace(" ", "T") + "Z"}
    if m["kind"] == "call":
        d["call"] = json.loads(m["body"])
    else:
        d["body"] = m["body"]
    return d


@app.get("/api/contacts")
@login_required()
def api_contacts():
    me = g.user["id"]
    users = [u for u in q("SELECT * FROM users WHERE role=? ORDER BY name COLLATE NOCASE", (_peer_role(),))
             if _can_consult(*((me, u["id"]) if g.user["role"] == "patient" else (u["id"], me)))]
    out = []
    for u in users:
        last = q1("""SELECT * FROM messages WHERE (sender_id=? AND receiver_id=?) OR (sender_id=? AND receiver_id=?)
                     ORDER BY id DESC LIMIT 1""", (me, u["id"], u["id"], me))
        unread = q1("SELECT COUNT(*) c FROM messages WHERE sender_id=? AND receiver_id=? AND read_at IS NULL",
                    (u["id"], me))["c"]
        item = _user_json(u)
        item["unread"] = unread
        if last:
            if last["kind"] == "call":
                c = json.loads(last["body"])
                preview = f"{'Video' if c['type'] == 'video' else 'Audio'} call"
            else:
                preview = ("You: " if last["sender_id"] == me else "") + last["body"]
            item.update(preview=preview[:60], last_at=last["created_at"].replace(" ", "T") + "Z",
                        last_id=last["id"])
        out.append(item)
    out.sort(key=lambda x: (-(x.get("last_id") or 0), x["name"].lower()))
    return jsonify(ok=True, contacts=out)


@app.get("/api/messages")
@login_required()
def api_messages():
    peer = _get_peer(request.args.get("peer", type=int) or 0)
    if not peer:
        return jsonify(ok=False, error="Unknown contact."), 404
    me, pid = g.user["id"], peer["id"]
    after = request.args.get("after", 0, type=int)
    before = request.args.get("before", 0, type=int)
    pair = "((sender_id=? AND receiver_id=?) OR (sender_id=? AND receiver_id=?))"
    if after:
        rows = q(f"SELECT * FROM messages WHERE {pair} AND id>? ORDER BY id", (me, pid, pid, me, after))
        has_more = False
    else:
        extra, args = ("AND id<?", [me, pid, pid, me, before]) if before else ("", [me, pid, pid, me])
        rows = q(f"SELECT * FROM messages WHERE {pair} {extra} ORDER BY id DESC LIMIT 61", args)
        has_more = len(rows) > 60
        rows = list(reversed(rows[:60]))
    if rows:
        db().execute("UPDATE messages SET read_at=datetime('now') WHERE sender_id=? AND receiver_id=? "
                     "AND read_at IS NULL", (pid, me))
        db().commit()
    return jsonify(ok=True, messages=[_message_json(m) for m in rows], has_more=has_more)


@app.post("/api/messages")
@login_required()
def api_send_message():
    data = request.get_json(silent=True) or {}
    peer = _get_peer(int(data.get("to") or 0))
    body = (data.get("body") or "").strip()
    if not peer:
        return jsonify(ok=False, error="Unknown contact."), 404
    if not body or len(body) > 2000:
        return jsonify(ok=False, error="Message must be 1–2000 characters."), 400
    cur = ex("INSERT INTO messages (sender_id, receiver_id, body) VALUES (?,?,?)", (g.user["id"], peer["id"], body))
    return jsonify(ok=True, message=_message_json(q1("SELECT * FROM messages WHERE id=?", (cur.lastrowid,))))


# ---- calls ----
def _finish_call(call, status):
    """Move a call to a final state exactly once and leave a summary in the chat history."""
    now = datetime.utcnow()
    cur = db().execute("UPDATE calls SET status=?, ended_at=? WHERE id=? AND status IN ('ringing','active')",
                       (status, now.strftime("%Y-%m-%d %H:%M:%S"), call["id"]))
    if cur.rowcount:
        duration = 0
        if call["answered_at"]:
            duration = int((now - datetime.strptime(call["answered_at"], "%Y-%m-%d %H:%M:%S")).total_seconds())
        summary = {"type": call["type"], "status": status, "duration": max(duration, 0)}
        db().execute("INSERT INTO messages (sender_id, receiver_id, kind, body) VALUES (?,?, 'call', ?)",
                     (call["caller_id"], call["callee_id"], json.dumps(summary)))
    db().commit()


def _expire_calls():
    """Ring timeout and 'other side vanished' clean-up. Runs on every poll."""
    now = time.time()
    for c in q("SELECT * FROM calls WHERE status IN ('ringing','active')"):
        created = datetime.strptime(c["created_at"], "%Y-%m-%d %H:%M:%S")
        age = (datetime.utcnow() - created).total_seconds()
        if c["status"] == "ringing":
            gone = c["caller_seen"] and now - c["caller_seen"] > STALE_SECONDS
            if age > RING_SECONDS or gone:
                _finish_call(c, "missed")
        else:
            seen = [s for s in (c["caller_seen"], c["callee_seen"]) if s]
            if len(seen) == 2 and now - min(seen) > STALE_SECONDS:
                _finish_call(c, "ended")


def _call_json(c):
    return {"id": c["id"], "type": c["type"], "status": c["status"],
            "caller_id": c["caller_id"], "callee_id": c["callee_id"]}


def _my_call(call_id):
    c = q1("SELECT * FROM calls WHERE id=? AND (caller_id=? OR callee_id=?)", (call_id, g.user["id"], g.user["id"]))
    if not c:
        abort(404)
    return c


@app.get("/api/poll")
@login_required()
def api_poll():
    _expire_calls()
    me = g.user["id"]
    incoming = q1("""SELECT c.*, u.name AS caller_name FROM calls c JOIN users u ON u.id=c.caller_id
                     WHERE c.callee_id=? AND c.status='ringing' ORDER BY c.id DESC LIMIT 1""", (me,))
    data = counters(g.user)
    data["incoming"] = ({"id": incoming["id"], "type": incoming["type"], "from_id": incoming["caller_id"],
                         "from_name": incoming["caller_name"]} if incoming else None)
    return jsonify(ok=True, **data)


@app.post("/api/call/start")
@login_required()
def api_call_start():
    data = request.get_json(silent=True) or {}
    peer = _get_peer(int(data.get("peer") or 0))
    ctype = data.get("type")
    if not peer or ctype not in ("audio", "video"):
        return jsonify(ok=False, error="Invalid call request."), 400
    _expire_calls()
    me = g.user["id"]
    busy = q1("""SELECT 1 FROM calls WHERE status IN ('ringing','active') AND
                 (caller_id IN (?,?) OR callee_id IN (?,?))""", (me, peer["id"], me, peer["id"]))
    if busy:
        return jsonify(ok=False, error=f"{peer['name']} or you are already in a call. Try again shortly."), 409
    cur = ex("INSERT INTO calls (caller_id, callee_id, type, caller_seen) VALUES (?,?,?,?)",
             (me, peer["id"], ctype, time.time()))
    return jsonify(ok=True, call=_call_json(q1("SELECT * FROM calls WHERE id=?", (cur.lastrowid,))))


@app.get("/api/call/<int:call_id>")
@login_required()
def api_call_get(call_id):
    return jsonify(ok=True, call=_call_json(_my_call(call_id)))


@app.post("/api/call/<int:call_id>/accept")
@login_required()
def api_call_accept(call_id):
    c = _my_call(call_id)
    if c["callee_id"] != g.user["id"] or c["status"] != "ringing":
        return jsonify(ok=False, error="This call has already ended."), 409
    ex("UPDATE calls SET status='active', answered_at=datetime('now'), callee_seen=? WHERE id=?",
       (time.time(), call_id))
    return jsonify(ok=True)


@app.post("/api/call/<int:call_id>/decline")
@login_required()
def api_call_decline(call_id):
    c = _my_call(call_id)
    if c["callee_id"] == g.user["id"]:
        _finish_call(c, "declined")
    return jsonify(ok=True)


@app.route("/api/call/<int:call_id>/end", methods=["POST"])
@login_required()
def api_call_end(call_id):
    c = _my_call(call_id)
    if c["status"] == "ringing":
        _finish_call(c, "cancelled" if c["caller_id"] == g.user["id"] else "declined")
    else:
        _finish_call(c, "ended")
    return jsonify(ok=True)


@app.post("/api/call/<int:call_id>/signal")
@login_required()
def api_call_signal(call_id):
    c = _my_call(call_id)
    data = request.get_json(silent=True) or {}
    if data.get("kind") not in ("offer", "answer", "ice") or c["status"] not in ("ringing", "active"):
        return jsonify(ok=False), 400
    to = c["callee_id"] if c["caller_id"] == g.user["id"] else c["caller_id"]
    ex("INSERT INTO signals (call_id, to_user, kind, payload) VALUES (?,?,?,?)",
       (call_id, to, data["kind"], json.dumps(data.get("payload"))))
    return jsonify(ok=True)


@app.get("/api/call/<int:call_id>/signals")
@login_required()
def api_call_signals(call_id):
    c = _my_call(call_id)
    me = g.user["id"]
    col = "caller_seen" if c["caller_id"] == me else "callee_seen"
    db().execute(f"UPDATE calls SET {col}=? WHERE id=?", (time.time(), call_id))
    db().commit()
    _expire_calls()
    c = _my_call(call_id)
    after = request.args.get("after", 0, type=int)
    sigs = q("SELECT * FROM signals WHERE call_id=? AND to_user=? AND id>? ORDER BY id", (call_id, me, after))
    return jsonify(ok=True, status=c["status"],
                   signals=[{"id": s["id"], "kind": s["kind"], "payload": json.loads(s["payload"])} for s in sigs])


# --------------------------------------------------------------------------
# Demo data
# --------------------------------------------------------------------------
def seed_demo():
    if q1("SELECT 1 FROM users LIMIT 1"):
        return
    d = db()
    docs = [
        ("Dr. Ananya Rao", "doctor@telemed.com", "Cardiology", "KMC-48213", 12, "Sunrise Heart Institute"),
        ("Dr. Rahul Mehta", "doctor2@telemed.com", "General Medicine", "KMC-55120", 8, "CityCare Clinic"),
    ]
    for name, email, spec, lic, exp, hosp in docs:
        d.execute("""INSERT INTO users (role,name,email,password_hash,specialization,license_no,experience_years,hospital)
                     VALUES ('doctor',?,?,?,?,?,?,?)""",
                  (name, email, generate_password_hash("Doctor@123"), spec, lic, exp, hosp))
    pats = [
        ("Priya Sharma", "patient@telemed.com", "1996-04-12", "Female", "O+"),
        ("Arjun Nair", "patient2@telemed.com", "1988-09-30", "Male", "B+"),
        ("Meera Iyer", "patient3@telemed.com", "2001-01-18", "Female", "A+"),
    ]
    for name, email, dob, gender, bg in pats:
        d.execute("""INSERT INTO users (role,name,email,password_hash,dob,gender,blood_group)
                     VALUES ('patient',?,?,?,?,?,?)""",
                  (name, email, generate_password_hash("Patient@123"), dob, gender, bg))
    d.commit()


database.init_db()
with app.app_context():
    seed_demo()

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 5000)), debug=False, threaded=True)
