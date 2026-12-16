"""College Library Management System - Flask application.

Run:  python app.py      then open  http://127.0.0.1:5000
"""
import hmac
import os
import sqlite3
import threading
import time
from datetime import date, datetime, timedelta
from urllib.parse import urlparse

from flask import (Flask, abort, flash, g, redirect, render_template, request, session,
                   url_for)
from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer
from werkzeug.security import check_password_hash, generate_password_hash

import database
import exports
import mailer
import services
from config import Config
from database import get_db, tx
from helpers import (Pager, admin_required, clean, csrf_field, csrf_token, csrf_valid, get_page,
                     icon, like, login_required, password_problem, safe_next, student_required,
                     valid_email, valid_url)
from services import LibraryError

# ─── Shared SQL ───────────────────────────────────────────────────────────────
BOOK_SELECT = """
SELECT b.*,
  MAX(0, b.available_copies - (SELECT COUNT(*) FROM reservations r
                               WHERE r.book_id = b.id AND r.status = 'ready')) AS free_copies,
  (SELECT ROUND(AVG(v.rating), 1) FROM reviews v WHERE v.book_id = b.id) AS avg_rating,
  (SELECT COUNT(*) FROM reviews v WHERE v.book_id = b.id) AS review_count,
  (SELECT COUNT(*) FROM transactions t WHERE t.book_id = b.id) AS loans_count,
  (SELECT COUNT(*) FROM reservations r2 WHERE r2.book_id = b.id
                                          AND r2.status IN ('waiting','ready')) AS queue_count
FROM books b"""

BOOK_SORTS = {
    "title": ("Title A–Z", "title COLLATE NOCASE ASC"),
    "author": ("Author A–Z", "author COLLATE NOCASE ASC, title COLLATE NOCASE ASC"),
    "newest": ("Newest first", "id DESC"),
    "rating": ("Top rated", "COALESCE(avg_rating, 0) DESC, review_count DESC, title COLLATE NOCASE ASC"),
    "popular": ("Most borrowed", "loans_count DESC, title COLLATE NOCASE ASC"),
    "available": ("Most available", "free_copies DESC, title COLLATE NOCASE ASC"),
}

LOAN_SELECT = """
SELECT t.*, u.name AS member_name, u.email AS member_email,
       b.title AS book_title, b.author AS book_author, b.cover_url, b.category AS book_category
FROM transactions t
JOIN users u ON u.id = t.user_id
JOIN books b ON b.id = t.book_id"""

TX_STATUSES = [("all", "All"), ("issued", "Issued"), ("overdue", "Overdue"),
               ("returned", "Returned"), ("fine_due", "Fine due")]


def create_app(test_config=None):
    app = Flask(__name__)
    app.config.from_object(Config)
    if test_config:
        app.config.update(test_config)
    database.init_db(app)
    app.teardown_appcontext(database.close_db)
    mailer.mail.init_app(app)
    try:                                   # gzip / brotli for pages, css and js (much faster on mobile data)
        from flask_compress import Compress
        Compress(app)
    except ImportError:                    # optional: the app still works without it
        pass
    login_attempts = {}   # (ip, email) -> [timestamps]   (simple brute-force guard)
    state = {"last_maintenance": 0.0}

    # ─── Jinja helpers ────────────────────────────────────────────────────────
    static_root = os.path.join(app.root_path, "static")

    def asset(filename):
        """URL of a static file with ?v=<mtime>, so browsers cache it for a year and still
        pick up a new version the moment the file changes."""
        try:
            version = int(os.path.getmtime(os.path.join(static_root, filename)))
        except OSError:
            version = 0
        return url_for("static", filename=filename, v=version)

    app.jinja_env.globals.update(asset=asset, timedelta=timedelta, icon=icon, csrf_field=csrf_field, csrf_token=csrf_token,
                                 BOOK_SORTS=BOOK_SORTS, TX_STATUSES=TX_STATUSES)

    @app.template_filter("datefmt")
    def datefmt(value, fmt="%d %b %Y"):
        if not value:
            return "—"
        try:
            return date.fromisoformat(str(value)[:10]).strftime(fmt)
        except ValueError:
            return str(value)

    @app.template_filter("dt")
    def dtfmt(value):
        if not value:
            return "—"
        try:
            return datetime.fromisoformat(str(value)).strftime("%d %b %Y, %I:%M %p")
        except ValueError:
            return str(value)

    @app.template_filter("money")
    def money(value):
        return f"₹{int(value or 0):,}"

    def back_url(default):
        """Go back to the page the request came from (same site only)."""
        ref = request.referrer
        if ref:
            p = urlparse(ref)
            if p.netloc == request.host:
                return p.path + (f"?{p.query}" if p.query else "")
        return default

    # ─── Request hooks ────────────────────────────────────────────────────────
    @app.before_request
    def load_user_and_guard():
        if request.endpoint == "static":
            return None
        g.user = None
        uid = session.get("user_id")
        if uid:
            row = get_db().execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone()
            if row and row["is_active"]:
                g.user = row
            else:
                session.pop("user_id", None)
        if request.method in ("POST", "PUT", "PATCH", "DELETE") and not csrf_valid():
            flash("Your session expired or the form was invalid. Please try again.", "warning")
            return redirect(back_url(url_for("home")))
        # lightweight housekeeping: release expired holds at most once a minute
        if time.time() - state["last_maintenance"] > 60:
            state["last_maintenance"] = time.time()
            try:
                services.expire_holds(get_db())
            except sqlite3.Error as exc:  # never block a page because of housekeeping
                app.logger.warning("Maintenance skipped: %s", exc)
        return None

    @app.context_processor
    def inject_globals():
        badge = 0
        if g.get("user"):
            db = get_db()
            if g.user["role"] == "student":
                badge = db.execute("SELECT COUNT(*) FROM reservations WHERE user_id=? AND status='ready'",
                                   (g.user["id"],)).fetchone()[0]
            else:
                badge = db.execute("SELECT COUNT(*) FROM transactions WHERE status='issued' AND due_date < ?",
                                   (date.today().isoformat(),)).fetchone()[0]

        def page_url(n):
            args = request.args.to_dict()
            args["page"] = n
            return url_for(request.endpoint, **(request.view_args or {}), **args)

        return {"current_user": g.get("user"), "today": date.today(), "page_url": page_url,
                "nav_badge": badge, "app_name": app.config["LIBRARY_NAME"], "conf": app.config}

    @app.after_request
    def security_headers(resp):
        resp.headers.setdefault("X-Content-Type-Options", "nosniff")
        resp.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
        resp.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
        if request.endpoint != "static":
            resp.headers["Cache-Control"] = "no-store"
        elif request.args.get("v") or request.path.startswith("/static/fonts/"):
            resp.headers["Cache-Control"] = "public, max-age=31536000, immutable"
        return resp

    # ─── Error pages ──────────────────────────────────────────────────────────
    def _error(code, title, message):
        return render_template("errors/error.html", code=code, title=title, message=message), code

    @app.errorhandler(403)
    def forbidden(_e):
        return _error(403, "Access denied", "You do not have permission to open this page.")

    @app.errorhandler(404)
    def not_found(_e):
        return _error(404, "Page not found", "The page you are looking for does not exist or was moved.")

    @app.errorhandler(413)
    def too_large(_e):
        return _error(413, "Request too large", "The data you sent is too large.")

    @app.errorhandler(500)
    def server_error(_e):
        return _error(500, "Something went wrong", "An unexpected error occurred. Please try again.")

    # ═══════════════════════════ PUBLIC / AUTH ═══════════════════════════════
    @app.route("/")
    def home():
        if g.user:
            return redirect(url_for("index"))
        db = get_db()
        stats = {
            "books": db.execute("SELECT COUNT(*) FROM books WHERE archived=0").fetchone()[0],
            "members": db.execute("SELECT COUNT(*) FROM users WHERE role='student'").fetchone()[0],
            "loans": db.execute("SELECT COUNT(*) FROM transactions").fetchone()[0],
        }
        return render_template("index.html", stats=stats)

    @app.route("/login", methods=["GET", "POST"])
    def login():
        if g.user:
            return redirect(url_for("index"))
        nxt = request.values.get("next", "")
        if request.method == "POST":
            email = clean(request.form.get("email"), 120).lower()
            password = request.form.get("password", "")
            key = (request.remote_addr, email)
            recent = [t for t in login_attempts.get(key, []) if time.time() - t < 300]
            login_attempts[key] = recent
            if len(recent) >= 5:
                flash("Too many failed attempts. Please wait 5 minutes and try again.", "danger")
                return render_template("login.html", next=nxt, email=email), 429
            user = get_db().execute("SELECT * FROM users WHERE email=?", (email,)).fetchone()
            if user and check_password_hash(user["password"], password):
                if not user["is_active"]:
                    flash("Your account is deactivated. Please contact the library.", "danger")
                    return render_template("login.html", next=nxt, email=email)
                login_attempts.pop(key, None)
                session.clear()
                session["user_id"] = user["id"]
                session.permanent = bool(request.form.get("remember"))
                flash(f"Welcome back, {user['name'].split()[0]}!", "success")
                return redirect(safe_next(nxt, url_for("index")))
            login_attempts[key].append(time.time())
            flash("Invalid email or password.", "danger")
            return render_template("login.html", next=nxt, email=email)
        return render_template("login.html", next=nxt, email="")

    @app.route("/register", methods=["GET", "POST"])
    def register():
        if g.user:
            return redirect(url_for("index"))
        form = {"name": "", "email": ""}
        if request.method == "POST":
            form["name"] = clean(request.form.get("name"), 60)
            form["email"] = clean(request.form.get("email"), 120).lower()
            pw, pw2 = request.form.get("password", ""), request.form.get("confirm", "")
            error = None
            if len(form["name"]) < 2:
                error = "Please enter your full name."
            elif not valid_email(form["email"]):
                error = "Please enter a valid email address."
            elif password_problem(pw):
                error = password_problem(pw)
            elif pw != pw2:
                error = "Passwords do not match."
            if error:
                flash(error, "danger")
            else:
                try:
                    # Role is ALWAYS student here. Admins are promoted by another admin.
                    get_db().execute(
                        "INSERT INTO users (name,email,password,role,created_at) VALUES (?,?,?,?,?)",
                        (form["name"], form["email"], generate_password_hash(pw), "student",
                         services.now_iso()))
                    flash("Account created! You can log in now.", "success")
                    return redirect(url_for("login"))
                except sqlite3.IntegrityError:
                    flash("An account with this email already exists.", "danger")
        return render_template("register.html", form=form)

    @app.route("/logout", methods=["POST"])
    def logout():
        session.clear()
        flash("You have been logged out.", "info")
        return redirect(url_for("home"))

    # ---- password reset ----
    def _serializer():
        return URLSafeTimedSerializer(app.config["SECRET_KEY"], salt="password-reset")

    @app.route("/forgot-password", methods=["GET", "POST"])
    def forgot_password():
        if g.user:
            return redirect(url_for("index"))
        dev_link = None
        if request.method == "POST":
            email = clean(request.form.get("email"), 120).lower()
            db = get_db()
            user = db.execute("SELECT * FROM users WHERE email=? AND is_active=1", (email,)).fetchone()
            if user:
                token = _serializer().dumps({"id": user["id"], "h": user["password"][-12:]})
                link = f"{app.config['SITE_URL']}{url_for('reset_password', token=token)}"
                status = mailer.send_reset_link(db, user, link)
                local = request.remote_addr in ("127.0.0.1", "::1")
                if (status == "simulated" and local and app.config["SHOW_RESET_LINK_ON_SCREEN"]
                        and not app.config["MAIL_ENABLED"]):
                    dev_link = url_for("reset_password", token=token)
            flash("If that email is registered, a password reset link has been sent.", "info")
        return render_template("forgot_password.html", dev_link=dev_link)

    @app.route("/reset-password/<token>", methods=["GET", "POST"])
    def reset_password(token):
        try:
            data = _serializer().loads(token, max_age=3600)
        except SignatureExpired:
            flash("This reset link has expired. Please request a new one.", "danger")
            return redirect(url_for("forgot_password"))
        except BadSignature:
            flash("This reset link is invalid.", "danger")
            return redirect(url_for("forgot_password"))
        db = get_db()
        user = db.execute("SELECT * FROM users WHERE id=?", (data["id"],)).fetchone()
        if not user or user["password"][-12:] != data["h"]:  # already used or password changed
            flash("This reset link has already been used or is no longer valid.", "danger")
            return redirect(url_for("forgot_password"))
        if request.method == "POST":
            pw, pw2 = request.form.get("password", ""), request.form.get("confirm", "")
            problem = password_problem(pw) or (None if pw == pw2 else "Passwords do not match.")
            if problem:
                flash(problem, "danger")
            else:
                db.execute("UPDATE users SET password=? WHERE id=?", (generate_password_hash(pw), user["id"]))
                flash("Password updated. Please log in with your new password.", "success")
                return redirect(url_for("login"))
        return render_template("reset_password.html", token=token)

    # ═══════════════════════════ DASHBOARD ═══════════════════════════════════
    def _months(n=6):
        d = date.today().replace(day=1)
        out = []
        for i in range(n - 1, -1, -1):
            y, m = d.year, d.month - i
            while m <= 0:
                m += 12
                y -= 1
            out.append((f"{y:04d}-{m:02d}", date(y, m, 1).strftime("%b %Y")))
        return out

    @app.route("/index")
    def index_redirect():
        return redirect(url_for("index"))

    @app.route("/dashboard")
    @login_required
    def index():
        db = get_db()
        on = date.today().isoformat()
        if g.user["role"] == "admin":
            stats = {
                "books": db.execute("SELECT COUNT(*) FROM books WHERE archived=0").fetchone()[0],
                "copies": db.execute("SELECT COALESCE(SUM(total_copies),0) FROM books WHERE archived=0").fetchone()[0],
                "members": db.execute("SELECT COUNT(*) FROM users WHERE role='student' AND is_active=1").fetchone()[0],
                "issued": db.execute("SELECT COUNT(*) FROM transactions WHERE status='issued'").fetchone()[0],
                "overdue": db.execute("SELECT COUNT(*) FROM transactions WHERE status='issued' AND due_date < ?",
                                      (on,)).fetchone()[0],
                "waiting": db.execute("SELECT COUNT(*) FROM reservations WHERE status IN ('waiting','ready')").fetchone()[0],
                "fines": services.fines_summary(db)["total"],
            }
            months = _months(6)
            issued = dict(db.execute("SELECT substr(issue_date,1,7), COUNT(*) FROM transactions GROUP BY 1").fetchall())
            returned = dict(db.execute(
                "SELECT substr(return_date,1,7), COUNT(*) FROM transactions WHERE return_date IS NOT NULL GROUP BY 1").fetchall())
            cats = db.execute("SELECT category, COUNT(*) c FROM books WHERE archived=0 GROUP BY category ORDER BY c DESC").fetchall()
            top = db.execute(
                "SELECT b.title, COUNT(*) c FROM transactions t JOIN books b ON b.id=t.book_id "
                "GROUP BY b.id ORDER BY c DESC, b.title LIMIT 6").fetchall()
            an = services.analytics(db, request.args.get("range", 90, type=int))
            charts = {
                "weekday": an["weekday"], "ageing": an["ageing"], "demand": an["demand"],
                "renew_split": an["renew_split"],
                "fines_labels": [m[1] for m in months],
                "fines_values": [an["fines_by_month"].get(m[0], 0) for m in months],
                "months": [m[1] for m in months],
                "issued": [issued.get(m[0], 0) for m in months],
                "returned": [returned.get(m[0], 0) for m in months],
                "cat_labels": [c["category"] for c in cats],
                "cat_values": [c["c"] for c in cats],
                "top_labels": [t["title"] if len(t["title"]) < 28 else t["title"][:26] + "…" for t in top],
                "top_values": [t["c"] for t in top],
            }
            recent = services.decorate_loans(db.execute(LOAN_SELECT + " ORDER BY t.id DESC LIMIT 6").fetchall())
            overdue = services.decorate_loans(db.execute(
                LOAN_SELECT + " WHERE t.status='issued' AND t.due_date < ? ORDER BY t.due_date LIMIT 5",
                (on,)).fetchall())
            default_pw = (g.user["email"] == app.config["DEFAULT_ADMIN_EMAIL"] and
                          check_password_hash(g.user["password"], app.config["DEFAULT_ADMIN_PASSWORD"]))
            return render_template("dashboard_admin.html", stats=stats, charts=charts, recent=recent,
                                   overdue=overdue, default_pw=default_pw, an=an,
                                   ranges=services.ANALYTICS_RANGES)

        # ---- student dashboard ----
        uid = g.user["id"]
        loans = services.decorate_loans(db.execute(
            LOAN_SELECT + " WHERE t.user_id=? AND t.status='issued' ORDER BY t.due_date", (uid,)).fetchall())
        fines = services.fines_summary(db, uid)
        reservations = []
        for r in db.execute(
                "SELECT r.*, b.title, b.author, b.cover_url, b.category FROM reservations r "
                "JOIN books b ON b.id=r.book_id WHERE r.user_id=? AND r.status IN ('waiting','ready') "
                "ORDER BY r.status ASC, r.created_at", (uid,)).fetchall():
            d = dict(r)
            d["position"] = services.queue_position(db, r)
            reservations.append(d)
        cats = [r[0] for r in db.execute(
            "SELECT b.category FROM transactions t JOIN books b ON b.id=t.book_id WHERE t.user_id=? "
            "GROUP BY b.category ORDER BY COUNT(*) DESC LIMIT 3", (uid,)).fetchall()]
        recs = []
        if cats:
            marks = ",".join("?" * len(cats))
            recs = db.execute(
                f"SELECT * FROM ({BOOK_SELECT}) WHERE archived=0 AND category IN ({marks}) AND free_copies > 0 "
                "AND id NOT IN (SELECT book_id FROM transactions WHERE user_id=?) "
                "ORDER BY COALESCE(avg_rating,0) DESC, loans_count DESC LIMIT 4", (*cats, uid)).fetchall()
        if len(recs) < 4:
            have = [r["id"] for r in recs] or [0]
            marks = ",".join("?" * len(have))
            recs = list(recs) + list(db.execute(
                f"SELECT * FROM ({BOOK_SELECT}) WHERE archived=0 AND free_copies > 0 AND id NOT IN ({marks}) "
                "AND id NOT IN (SELECT book_id FROM transactions WHERE user_id=?) "
                "ORDER BY loans_count DESC, COALESCE(avg_rating,0) DESC LIMIT ?",
                (*have, uid, 4 - len(recs))).fetchall())
        new_books = db.execute(f"SELECT * FROM ({BOOK_SELECT}) WHERE archived=0 ORDER BY id DESC LIMIT 6").fetchall()
        summary = {
            "active": len(loans),
            "due_soon": sum(1 for l in loans if not l["is_overdue"] and l["days_left"] <= 3),
            "overdue": sum(1 for l in loans if l["is_overdue"]),
            "read": db.execute("SELECT COUNT(*) FROM transactions WHERE user_id=? AND status='returned'",
                               (uid,)).fetchone()[0],
        }
        return render_template("dashboard_student.html", loans=loans, fines=fines, reservations=reservations,
                               recs=recs, new_books=new_books, summary=summary,
                               sstats=services.student_stats(db, uid))

    # ═══════════════════════════ BOOKS ═══════════════════════════════════════
    def _book_filters(args, admin):
        where, params = [], []
        view = args.get("view", "")
        where.append("archived = ?")
        params.append(1 if (admin and view == "archived") else 0)
        q = clean(args.get("q"), 100)
        if q:
            where.append("(title LIKE ? ESCAPE '\\' OR author LIKE ? ESCAPE '\\' OR category LIKE ? ESCAPE '\\' "
                         "OR COALESCE(isbn,'') LIKE ? ESCAPE '\\')")
            params += [like(q)] * 4
        cat = clean(args.get("category"), 60)
        if cat:
            where.append("category = ?")
            params.append(cat)
        avail = args.get("availability", "")
        if avail == "available":
            where.append("free_copies > 0")
        elif avail == "unavailable":
            where.append("free_copies <= 0")
        return " AND ".join(where), params

    @app.route("/books")
    @login_required
    def books():
        db = get_db()
        where, params = _book_filters(request.args, g.user["role"] == "admin")
        sort = request.args.get("sort", "title")
        if sort not in BOOK_SORTS:
            sort = "title"
        total = db.execute(f"SELECT COUNT(*) FROM ({BOOK_SELECT}) WHERE {where}", params).fetchone()[0]
        pager = Pager(get_page(), app.config["PER_PAGE"], total)
        rows = db.execute(
            f"SELECT * FROM ({BOOK_SELECT}) WHERE {where} ORDER BY {BOOK_SORTS[sort][1]} LIMIT ? OFFSET ?",
            (*params, pager.per_page, pager.offset)).fetchall()
        categories = [r[0] for r in db.execute(
            "SELECT DISTINCT category FROM books WHERE archived=0 ORDER BY category COLLATE NOCASE").fetchall()]
        return render_template("books.html", books=rows, pager=pager, categories=categories, sort=sort,
                               q=clean(request.args.get("q"), 100),
                               category=clean(request.args.get("category"), 60),
                               availability=request.args.get("availability", ""),
                               view=request.args.get("view", ""))

    @app.route("/book/<int:book_id>")
    @login_required
    def book_detail(book_id):
        db = get_db()
        book = db.execute(f"SELECT * FROM ({BOOK_SELECT}) WHERE id=?", (book_id,)).fetchone()
        if not book or (book["archived"] and g.user["role"] != "admin"):
            abort(404)
        uid, is_student = g.user["id"], g.user["role"] == "student"
        my_loan = my_res = my_review = None
        can_review, blockers = False, None
        if is_student:
            my_loan = db.execute("SELECT * FROM transactions WHERE user_id=? AND book_id=? AND status='issued'",
                                 (uid, book_id)).fetchone()
            r = db.execute("SELECT * FROM reservations WHERE user_id=? AND book_id=? AND status IN ('waiting','ready')",
                           (uid, book_id)).fetchone()
            if r:
                my_res = dict(r)
                my_res["position"] = services.queue_position(db, r)
            my_review = db.execute("SELECT * FROM reviews WHERE user_id=? AND book_id=?", (uid, book_id)).fetchone()
            can_review = bool(db.execute("SELECT 1 FROM transactions WHERE user_id=? AND book_id=?",
                                         (uid, book_id)).fetchone())
            overdue, unpaid = services.user_blockers(db, uid)
            if app.config["BLOCK_ON_FINES"] and overdue:
                blockers = "You have overdue books. Return them to borrow again."
            elif app.config["BLOCK_ON_FINES"] and unpaid:
                blockers = f"Please clear your pending fine of ₹{unpaid} to borrow again."
        reviews = db.execute(
            "SELECT v.*, u.name FROM reviews v JOIN users u ON u.id=v.user_id WHERE v.book_id=? "
            "ORDER BY v.created_at DESC", (book_id,)).fetchall()
        dist = {i: 0 for i in range(1, 6)}
        for r in reviews:
            dist[r["rating"]] += 1
        similar = db.execute(
            f"SELECT * FROM ({BOOK_SELECT}) WHERE archived=0 AND category=? AND id<>? "
            "ORDER BY COALESCE(avg_rating,0) DESC, loans_count DESC LIMIT 4", (book["category"], book_id)).fetchall()
        active_loans = db.execute("SELECT COUNT(*) FROM transactions WHERE book_id=? AND status='issued'",
                                  (book_id,)).fetchone()[0]
        return render_template("book_detail.html", book=book, my_loan=my_loan, my_res=my_res,
                               my_review=my_review, can_review=can_review, reviews=reviews, dist=dist,
                               similar=similar, blockers=blockers, active_loans=active_loans)

    @app.route("/book/<int:book_id>/borrow", methods=["POST"])
    @student_required
    def borrow_book(book_id):
        try:
            due = services.borrow(get_db(), g.user["id"], book_id)
            flash(f"Book borrowed! Please return it by {due.strftime('%d %b %Y')}.", "success")
        except LibraryError as exc:
            flash(str(exc), "danger")
        return redirect(url_for("book_detail", book_id=book_id))

    @app.route("/book/<int:book_id>/reserve", methods=["POST"])
    @student_required
    def reserve_book(book_id):
        db = get_db()
        try:
            r = services.reserve(db, g.user["id"], book_id)
            flash(f"You joined the waitlist (position {services.queue_position(db, r)}). "
                  "We will email you when it is ready.", "success")
        except LibraryError as exc:
            flash(str(exc), "danger")
        return redirect(url_for("book_detail", book_id=book_id))

    @app.route("/reservation/<int:rid>/cancel", methods=["POST"])
    @login_required
    def cancel_reservation(rid):
        try:
            r = services.cancel_reservation(get_db(), rid, g.user)
            flash("Reservation cancelled.", "info")
        except LibraryError as exc:
            flash(str(exc), "danger")
        return redirect(back_url(url_for("reservations")))

    @app.route("/book/<int:book_id>/review", methods=["POST"])
    @student_required
    def review_book(book_id):
        db = get_db()
        if not db.execute("SELECT 1 FROM transactions WHERE user_id=? AND book_id=?",
                          (g.user["id"], book_id)).fetchone():
            flash("You can review a book after you have borrowed it.", "warning")
            return redirect(url_for("book_detail", book_id=book_id))
        try:
            rating = int(request.form.get("rating", 0))
        except ValueError:
            rating = 0
        if rating not in range(1, 6):
            flash("Please choose a star rating from 1 to 5.", "danger")
            return redirect(url_for("book_detail", book_id=book_id) + "#reviews")
        comment = clean(request.form.get("comment"), 1000)
        db.execute(
            """INSERT INTO reviews (user_id,book_id,rating,comment,created_at) VALUES (?,?,?,?,?)
               ON CONFLICT(user_id, book_id) DO UPDATE SET rating=excluded.rating,
                    comment=excluded.comment, created_at=excluded.created_at""",
            (g.user["id"], book_id, rating, comment, services.now_iso()))
        flash("Thanks! Your review has been saved.", "success")
        return redirect(url_for("book_detail", book_id=book_id) + "#reviews")

    @app.route("/review/<int:rid>/delete", methods=["POST"])
    @login_required
    def delete_review(rid):
        db = get_db()
        rev = db.execute("SELECT * FROM reviews WHERE id=?", (rid,)).fetchone()
        if not rev:
            abort(404)
        if g.user["role"] != "admin" and rev["user_id"] != g.user["id"]:
            abort(403)
        db.execute("DELETE FROM reviews WHERE id=?", (rid,))
        flash("Review deleted.", "info")
        return redirect(url_for("book_detail", book_id=rev["book_id"]) + "#reviews")

    # ---- add / edit / delete (admin) ----
    def _parse_book_form(form):
        data = {"title": clean(form.get("title"), 200), "author": clean(form.get("author"), 200),
                "category": clean(form.get("category"), 60), "publisher": clean(form.get("publisher"), 120),
                "cover_url": clean(form.get("cover_url"), 500), "description": clean(form.get("description"), 2000)}
        isbn = "".join(ch for ch in clean(form.get("isbn"), 20) if ch.isalnum()).upper()
        data["isbn"] = isbn or None
        errors = []
        if not data["title"]:
            errors.append("Title is required.")
        if not data["author"]:
            errors.append("Author is required.")
        if not data["category"]:
            errors.append("Category is required.")
        if isbn and len(isbn) not in (10, 13):
            errors.append("ISBN must have 10 or 13 characters.")
        if not valid_url(data["cover_url"]):
            errors.append("Cover image URL must start with http:// or https://")
        try:
            data["total_copies"] = int(form.get("total_copies", ""))
            if not 1 <= data["total_copies"] <= 1000:
                raise ValueError
        except ValueError:
            errors.append("Total copies must be a number between 1 and 1000.")
            data["total_copies"] = 1
        year = clean(form.get("published_year"), 4)
        try:
            data["published_year"] = int(year) if year else None
            if data["published_year"] and not 1000 <= data["published_year"] <= date.today().year + 1:
                raise ValueError
        except ValueError:
            errors.append("Published year is not valid.")
            data["published_year"] = None
        data["publisher"] = data["publisher"] or None
        data["cover_url"] = data["cover_url"] or None
        data["description"] = data["description"] or None
        return data, errors

    def _book_form(book_id=None):
        db = get_db()
        book = None
        if book_id:
            book = db.execute("SELECT * FROM books WHERE id=?", (book_id,)).fetchone()
            if not book:
                abort(404)
        categories = [r[0] for r in db.execute(
            "SELECT DISTINCT category FROM books ORDER BY category COLLATE NOCASE").fetchall()]
        if request.method == "POST":
            data, errors = _parse_book_form(request.form)
            if not errors:
                try:
                    promoted = []
                    with tx(db):
                        if book:
                            db.execute(
                                """UPDATE books SET title=?, author=?, category=?, isbn=?, publisher=?,
                                          published_year=?, description=?, cover_url=? WHERE id=?""",
                                (data["title"], data["author"], data["category"], data["isbn"],
                                 data["publisher"], data["published_year"], data["description"],
                                 data["cover_url"], book_id))
                            promoted = services.update_book_copies(db, book_id, data["total_copies"])
                            new_id = book_id
                        else:
                            db.execute(
                                """INSERT INTO books (title,author,category,isbn,publisher,published_year,
                                          description,cover_url,total_copies,available_copies,created_at)
                                   VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
                                (data["title"], data["author"], data["category"], data["isbn"],
                                 data["publisher"], data["published_year"], data["description"],
                                 data["cover_url"], data["total_copies"], data["total_copies"],
                                 services.now_iso()))
                            new_id = db.execute("SELECT last_insert_rowid()").fetchone()[0]
                    services.notify_promoted(db, promoted)
                    flash("Book updated." if book else "Book added to the library.", "success")
                    return redirect(url_for("book_detail", book_id=new_id))
                except LibraryError as exc:
                    errors.append(str(exc))
            for e in errors:
                flash(e, "danger")
            form_book = dict(data, id=book_id)
            return render_template("book_form.html", book=form_book, categories=categories, editing=bool(book))
        return render_template("book_form.html", book=dict(book) if book else {}, categories=categories,
                               editing=bool(book))

    @app.route("/books/add", methods=["GET", "POST"])
    @admin_required
    def add_book():
        return _book_form()

    @app.route("/books/<int:book_id>/edit", methods=["GET", "POST"])
    @admin_required
    def edit_book(book_id):
        return _book_form(book_id)

    @app.route("/books/<int:book_id>/delete", methods=["POST"])
    @admin_required
    def delete_book(book_id):
        db = get_db()
        book = db.execute("SELECT * FROM books WHERE id=?", (book_id,)).fetchone()
        if not book:
            abort(404)
        if db.execute("SELECT 1 FROM transactions WHERE book_id=? AND status='issued'", (book_id,)).fetchone():
            flash("This book has copies issued to members. Wait until they are returned.", "danger")
            return redirect(url_for("book_detail", book_id=book_id))
        with tx(db):
            db.execute("UPDATE reservations SET status='cancelled' WHERE book_id=? AND status IN ('waiting','ready')",
                       (book_id,))
            if db.execute("SELECT 1 FROM transactions WHERE book_id=?", (book_id,)).fetchone():
                db.execute("UPDATE books SET archived=1 WHERE id=?", (book_id,))
                flash("The book has borrowing history, so it was archived instead of deleted.", "info")
            else:
                db.execute("DELETE FROM books WHERE id=?", (book_id,))
                flash("Book deleted.", "success")
        return redirect(url_for("books"))

    @app.route("/books/<int:book_id>/restore", methods=["POST"])
    @admin_required
    def restore_book(book_id):
        get_db().execute("UPDATE books SET archived=0 WHERE id=?", (book_id,))
        flash("Book restored to the catalogue.", "success")
        return redirect(url_for("book_detail", book_id=book_id))

    # ═══════════════════════════ MEMBERS & PROFILE ═══════════════════════════
    @app.route("/members")
    @admin_required
    def members():
        db = get_db()
        where, params = ["1=1"], []
        q = clean(request.args.get("q"), 100)
        role = request.args.get("role", "")
        status = request.args.get("status", "")
        if q:
            where.append("(u.name LIKE ? ESCAPE '\\' OR u.email LIKE ? ESCAPE '\\')")
            params += [like(q)] * 2
        if role in ("student", "admin"):
            where.append("u.role = ?")
            params.append(role)
        if status == "active":
            where.append("u.is_active = 1")
        elif status == "inactive":
            where.append("u.is_active = 0")
        w = " AND ".join(where)
        total = db.execute(f"SELECT COUNT(*) FROM users u WHERE {w}", params).fetchone()[0]
        pager = Pager(get_page(), 10, total)
        rows = db.execute(
            f"""SELECT u.*,
                (SELECT COUNT(*) FROM transactions t WHERE t.user_id=u.id AND t.status='issued') AS active_loans,
                (SELECT COUNT(*) FROM transactions t WHERE t.user_id=u.id AND t.status='issued'
                                                         AND t.due_date < ?) AS overdue_loans,
                (SELECT COALESCE(SUM(t.fine_amount),0) FROM transactions t WHERE t.user_id=u.id
                                    AND t.status='returned' AND t.fine_paid=0) AS unpaid_fines
                FROM users u WHERE {w} ORDER BY u.role, u.name COLLATE NOCASE LIMIT ? OFFSET ?""",
            (date.today().isoformat(), *params, pager.per_page, pager.offset)).fetchall()
        return render_template("members.html", members=rows, pager=pager, q=q, role=role, status=status)

    @app.route("/members/<int:uid>/role", methods=["POST"])
    @admin_required
    def member_role(uid):
        role = request.form.get("role")
        if role not in ("student", "admin") or uid == g.user["id"]:
            flash("You cannot change your own role.", "danger")
        else:
            db = get_db()
            if role == "admin" and db.execute("SELECT 1 FROM transactions WHERE user_id=? AND status='issued'",
                                              (uid,)).fetchone():
                flash("This member still has books issued. Ask them to return first.", "danger")
            else:
                db.execute("UPDATE users SET role=? WHERE id=?", (role, uid))
                flash(f"Role changed to {role}.", "success")
        return redirect(back_url(url_for("members")))

    @app.route("/members/<int:uid>/toggle-active", methods=["POST"])
    @admin_required
    def member_toggle(uid):
        db = get_db()
        user = db.execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone()
        if not user:
            abort(404)
        if uid == g.user["id"]:
            flash("You cannot deactivate your own account.", "danger")
        else:
            new = 0 if user["is_active"] else 1
            db.execute("UPDATE users SET is_active=? WHERE id=?", (new, uid))
            flash(f"{user['name']} was {'activated' if new else 'deactivated'}.", "success")
        return redirect(back_url(url_for("members")))

    @app.route("/members/<int:uid>/remind", methods=["POST"])
    @admin_required
    def member_remind(uid):
        try:
            status = services.send_member_reminder(get_db(), uid)
            msg = {"sent": "Reminder email sent.",
                   "simulated": "Reminder logged (email is in simulation mode - see Reports > Email log).",
                   "failed": "Could not send the email. Check the SMTP settings."}[status]
            flash(msg, "danger" if status == "failed" else "success")
        except LibraryError as exc:
            flash(str(exc), "warning")
        return redirect(back_url(url_for("members")))

    @app.route("/profile/<int:user_id>")
    @login_required
    def profile(user_id):
        if g.user["role"] != "admin" and user_id != g.user["id"]:
            abort(403)
        db = get_db()
        user = db.execute("SELECT * FROM users WHERE id=?", (user_id,)).fetchone()
        if not user:
            abort(404)
        loans = services.decorate_loans(db.execute(
            LOAN_SELECT + " WHERE t.user_id=? ORDER BY t.id DESC LIMIT 60", (user_id,)).fetchall())
        stats = {
            "total": db.execute("SELECT COUNT(*) FROM transactions WHERE user_id=?", (user_id,)).fetchone()[0],
            "active": sum(1 for l in loans if l["status"] == "issued"),
            "overdue": sum(1 for l in loans if l["is_overdue"]),
            "reviews": db.execute("SELECT COUNT(*) FROM reviews WHERE user_id=?", (user_id,)).fetchone()[0],
            "fines": services.fines_summary(db, user_id)["total"],
        }
        admin_stats = None
        if user["role"] == "admin":
            admin_stats = {
                "books": db.execute("SELECT COUNT(*) FROM books WHERE archived=0").fetchone()[0],
                "members": db.execute("SELECT COUNT(*) FROM users WHERE role='student'").fetchone()[0],
                "issued": db.execute("SELECT COUNT(*) FROM transactions WHERE status='issued'").fetchone()[0],
            }
        return render_template("profile.html", profile_user=user, loans=loans, stats=stats,
                               admin_stats=admin_stats)

    @app.route("/settings")
    @login_required
    def settings():
        return render_template("settings.html")

    @app.route("/settings/profile", methods=["POST"])
    @login_required
    def settings_profile():
        name = clean(request.form.get("name"), 60)
        email = clean(request.form.get("email"), 120).lower()
        phone = clean(request.form.get("phone"), 20)
        reminders = 1 if request.form.get("email_reminders") else 0
        if len(name) < 2:
            flash("Please enter your name.", "danger")
        elif not valid_email(email):
            flash("Please enter a valid email address.", "danger")
        elif phone and not all(ch.isdigit() or ch in "+- ()" for ch in phone):
            flash("Phone number can only contain digits, spaces, + and -.", "danger")
        else:
            try:
                get_db().execute("UPDATE users SET name=?, email=?, phone=?, email_reminders=? WHERE id=?",
                                 (name, email, phone or None, reminders, g.user["id"]))
                flash("Profile updated.", "success")
            except sqlite3.IntegrityError:
                flash("That email is already used by another account.", "danger")
        return redirect(url_for("settings"))

    @app.route("/settings/password", methods=["POST"])
    @login_required
    def settings_password():
        cur, new, conf = (request.form.get(k, "") for k in ("current", "password", "confirm"))
        if not check_password_hash(g.user["password"], cur):
            flash("Your current password is incorrect.", "danger")
        elif password_problem(new):
            flash(password_problem(new), "danger")
        elif new != conf:
            flash("New passwords do not match.", "danger")
        else:
            get_db().execute("UPDATE users SET password=? WHERE id=?", (generate_password_hash(new), g.user["id"]))
            flash("Password changed successfully.", "success")
        return redirect(url_for("settings"))

    # ═══════════════════════════ ISSUE / RETURN / RENEW ══════════════════════
    @app.route("/issue", methods=["GET", "POST"])
    @admin_required
    def issue_book():
        db = get_db()
        if request.method == "POST":
            try:
                due = services.borrow(db, int(request.form.get("user_id", 0)), int(request.form.get("book_id", 0)))
                flash(f"Book issued. Due on {due.strftime('%d %b %Y')}.", "success")
                return redirect(url_for("transactions"))
            except (LibraryError, ValueError) as exc:
                flash(str(exc) if isinstance(exc, LibraryError) else "Please select a member and a book.", "danger")
        members_list = db.execute("SELECT id,name,email FROM users WHERE role='student' AND is_active=1 "
                                  "ORDER BY name COLLATE NOCASE").fetchall()
        book_list = db.execute(f"SELECT * FROM ({BOOK_SELECT}) WHERE archived=0 AND available_copies > 0 "
                               "ORDER BY title COLLATE NOCASE").fetchall()
        return render_template("issue_book.html", members=members_list, books=book_list,
                               sel_user=request.values.get("user_id", type=int),
                               sel_book=request.values.get("book_id", type=int))

    def _tx_filters(args, user):
        where, params = [], []
        if user["role"] != "admin":
            where.append("t.user_id = ?")
            params.append(user["id"])
        q = clean(args.get("q"), 100)
        if q:
            where.append("(u.name LIKE ? ESCAPE '\\' OR b.title LIKE ? ESCAPE '\\' OR u.email LIKE ? ESCAPE '\\')")
            params += [like(q)] * 3
        status = args.get("status", "all")
        on = date.today().isoformat()
        if status == "issued":
            where.append("t.status = 'issued'")
        elif status == "overdue":
            where.append("t.status = 'issued' AND t.due_date < ?")
            params.append(on)
        elif status == "returned":
            where.append("t.status = 'returned'")
        elif status == "fine_due":
            where.append("(t.status = 'returned' AND t.fine_amount > 0 AND t.fine_paid = 0)")
        for key, op in (("from", ">="), ("to", "<=")):
            val = clean(args.get(key), 10)
            if val:
                try:
                    date.fromisoformat(val)
                    where.append(f"t.issue_date {op} ?")
                    params.append(val)
                except ValueError:
                    pass
        return (" WHERE " + " AND ".join(where)) if where else "", params, status

    @app.route("/transactions")
    @login_required
    def transactions():
        db = get_db()
        where, params, status = _tx_filters(request.args, g.user)
        joins = "FROM transactions t JOIN users u ON u.id=t.user_id JOIN books b ON b.id=t.book_id"
        total = db.execute(f"SELECT COUNT(*) {joins}{where}", params).fetchone()[0]
        pager = Pager(get_page(), 12, total)
        rows = services.decorate_loans(db.execute(
            f"{LOAN_SELECT}{where} ORDER BY t.id DESC LIMIT ? OFFSET ?", (*params, pager.per_page, pager.offset)).fetchall())
        return render_template("transactions.html", loans=rows, pager=pager, status=status,
                               q=clean(request.args.get("q"), 100))

    @app.route("/transaction/<int:trans_id>/return", methods=["GET", "POST"])
    @login_required
    def return_form(trans_id):
        db = get_db()
        row = db.execute(LOAN_SELECT + " WHERE t.id=?", (trans_id,)).fetchone()
        if not row:
            abort(404)
        if g.user["role"] != "admin" and row["user_id"] != g.user["id"]:
            abort(403)
        loan = services.loan_state(row)
        if loan["status"] != "issued":
            flash("This book has already been returned.", "info")
            return redirect(url_for("transactions"))
        if request.method == "POST":
            reason = clean(request.form.get("reason"), 60)
            if reason not in ("Completed reading", "No longer needed", "Returning before due date",
                              "Book damaged", "Other"):
                flash("Please select a reason for the return.", "danger")
            else:
                try:
                    fine = services.return_loan(db, trans_id, reason, g.user)
                    if fine:
                        flash(f"Book returned. Late fine: ₹{fine} - please pay it at the library desk.", "warning")
                    else:
                        flash("Book returned successfully. Thank you!", "success")
                    return redirect(url_for("transactions"))
                except LibraryError as exc:
                    flash(str(exc), "danger")
        return render_template("return_form.html", loan=loan)

    @app.route("/transaction/<int:trans_id>/renew", methods=["GET", "POST"])
    @login_required
    def renew(trans_id):
        """GET  = page with the two choices (2 days / 1 week) - this is where the e-mail buttons land.
        POST = confirm the chosen extension."""
        db = get_db()
        row = db.execute(LOAN_SELECT + " WHERE t.id=?", (trans_id,)).fetchone()
        if not row:
            abort(404)
        if g.user["role"] != "admin" and row["user_id"] != g.user["id"]:
            abort(403)
        if request.method == "POST":
            try:
                new_due = services.renew_loan(db, trans_id, g.user, request.form.get("days"))
                flash(f"Renewed! New due date: {new_due.strftime('%d %b %Y')}.", "success")
                return redirect(url_for("transactions"))
            except LibraryError as exc:
                flash(str(exc), "danger")
                row = db.execute(LOAN_SELECT + " WHERE t.id=?", (trans_id,)).fetchone()
        loan = services.loan_state(row)
        options = []
        for d in app.config["RENEW_OPTIONS"]:
            options.append({"days": d, "label": services.renew_label(d),
                            "new_due": date.fromisoformat(loan["due_date"]) + timedelta(days=d)})
        preselect = request.values.get("days", type=int)
        return render_template("renew.html", loan=loan, options=options, preselect=preselect,
                               blocker=services.renew_blocker(db, row))

    @app.route("/transaction/<int:trans_id>/fine-paid", methods=["POST"])
    @admin_required
    def fine_paid(trans_id):
        db = get_db()
        cur = db.execute("UPDATE transactions SET fine_paid=1 WHERE id=? AND status='returned'", (trans_id,))
        flash("Fine marked as paid." if cur.rowcount else "Nothing to update.", "success" if cur.rowcount else "warning")
        return redirect(back_url(url_for("transactions")))

    # ═══════════════════════════ RESERVATIONS ════════════════════════════════
    @app.route("/reservations")
    @login_required
    def reservations():
        db = get_db()
        where, params = "", []
        if g.user["role"] != "admin":
            where, params = " AND r.user_id = ?", [g.user["id"]]
        rows = []
        for r in db.execute(
                "SELECT r.*, u.name AS member_name, b.title, b.author, b.cover_url FROM reservations r "
                "JOIN users u ON u.id=r.user_id JOIN books b ON b.id=r.book_id "
                f"WHERE r.status IN ('waiting','ready'){where} ORDER BY r.book_id, r.created_at, r.id", params):
            d = dict(r)
            d["position"] = services.queue_position(db, r)
            rows.append(d)
        history = db.execute(
            "SELECT r.*, u.name AS member_name, b.title FROM reservations r JOIN users u ON u.id=r.user_id "
            f"JOIN books b ON b.id=r.book_id WHERE r.status IN ('fulfilled','cancelled','expired'){where} "
            "ORDER BY r.id DESC LIMIT 10", params).fetchall()
        return render_template("reservations.html", rows=rows, history=history)

    # ═══════════════════════════ REPORTS / EXPORT ════════════════════════════
    @app.route("/reports")
    @admin_required
    def reports():
        db = get_db()
        summary = {
            "books": db.execute("SELECT COUNT(*) FROM books WHERE archived=0").fetchone()[0],
            "members": db.execute("SELECT COUNT(*) FROM users").fetchone()[0],
            "loans": db.execute("SELECT COUNT(*) FROM transactions").fetchone()[0],
            "overdue": db.execute("SELECT COUNT(*) FROM transactions WHERE status='issued' AND due_date < ?",
                                  (date.today().isoformat(),)).fetchone()[0],
            "fines": services.fines_summary(db)["total"],
        }
        emails = db.execute("SELECT * FROM email_log ORDER BY id DESC LIMIT 12").fetchall()
        return render_template("reports.html", summary=summary, emails=emails)

    @app.route("/reports/send-reminders", methods=["POST"])
    @admin_required
    def send_reminders_now():
        db = get_db()
        expired, sent = services.run_maintenance(db)
        flash(f"Reminder run complete: {sent} email(s) processed, {expired} expired hold(s) released.",
              "success")
        return redirect(url_for("reports"))

    def _report(kind, args):
        db = get_db()
        on = date.today()
        if kind == "books":
            rows = db.execute(f"SELECT * FROM ({BOOK_SELECT}) WHERE archived=0 ORDER BY title COLLATE NOCASE").fetchall()
            return ("Books catalogue", f"{len(rows)} titles",
                    ["ID", "Title", "Author", "Category", "ISBN", "Total", "Available", "Rating", "Times borrowed"],
                    [(r["id"], r["title"], r["author"], r["category"], r["isbn"] or "", r["total_copies"],
                      r["available_copies"], r["avg_rating"] or "", r["loans_count"]) for r in rows],
                    [0.5, 4, 3, 2, 2, 0.8, 1, 0.8, 1.2])
        if kind == "members":
            rows = db.execute(
                """SELECT u.*, (SELECT COUNT(*) FROM transactions t WHERE t.user_id=u.id AND t.status='issued') AS active,
                          (SELECT COUNT(*) FROM transactions t WHERE t.user_id=u.id) AS total,
                          (SELECT COALESCE(SUM(fine_amount),0) FROM transactions t WHERE t.user_id=u.id
                                  AND t.status='returned' AND t.fine_paid=0) AS unpaid
                   FROM users u ORDER BY u.role, u.name COLLATE NOCASE""").fetchall()
            return ("Members list", f"{len(rows)} members",
                    ["ID", "Name", "Email", "Phone", "Role", "Status", "Joined", "Books now", "Total borrowed", "Unpaid fines (Rs.)"],
                    [(r["id"], r["name"], r["email"], r["phone"] or "", r["role"],
                      "Active" if r["is_active"] else "Inactive", (r["created_at"] or "")[:10], r["active"],
                      r["total"], r["unpaid"]) for r in rows],
                    [0.5, 2.5, 3.2, 1.6, 1, 1, 1.4, 1, 1.2, 1.4])
        # transaction based reports
        args = args.to_dict() if hasattr(args, "to_dict") else dict(args)
        if kind == "overdue":
            args["status"] = "overdue"
        elif kind == "fines":
            args["status"] = "fine_due"
        admin = {"role": "admin", "id": 0}
        where, params, status = _tx_filters(args, admin)
        rows = services.decorate_loans(db.execute(f"{LOAN_SELECT}{where} ORDER BY t.id DESC", params).fetchall())
        if kind == "fines":
            # include accruing fines on overdue loans too
            rows += services.decorate_loans(db.execute(
                LOAN_SELECT + " WHERE t.status='issued' AND t.due_date < ? ORDER BY t.due_date", (on.isoformat(),)).fetchall())
        title = {"transactions": "Transactions report", "overdue": "Overdue books",
                 "fines": "Pending fines"}[kind]
        sub = f"{len(rows)} records"
        if args.get("from") or args.get("to"):
            sub += f" · issued between {args.get('from') or 'start'} and {args.get('to') or 'today'}"
        if kind == "transactions" and status != "all":
            sub += f" · status: {status}"

        def state(l):
            return ("Overdue" if l["is_overdue"] else "Issued") if l["status"] == "issued" else "Returned"
        headers = ["ID", "Member", "Book", "Issued", "Due", "Returned", "Status", "Renewed", "Fine (Rs.)", "Fine paid"]
        data = [(l["id"], l["member_name"], l["book_title"], l["issue_date"], l["due_date"],
                 l["return_date"] or "", state(l), "Yes" if l["renewed"] else "No", l["fine"],
                 "-" if not l["fine"] else ("No" if l["fine_pending"] else "Yes")) for l in rows]
        return title, sub, headers, data, [0.5, 2.2, 3.3, 1.4, 1.4, 1.4, 1.1, 1.3, 1.1, 1.1]

    @app.route("/export/<kind>/<fmt>")
    @admin_required
    def export(kind, fmt):
        if kind not in ("books", "members", "transactions", "overdue", "fines") or fmt not in ("csv", "pdf"):
            abort(404)
        title, sub, headers, rows, weights = _report(kind, request.args)
        filename = f"{kind}_{date.today().isoformat()}"
        if fmt == "csv":
            return exports.as_csv(filename, headers, rows)
        return exports.as_pdf(filename, title, sub, headers, rows, app.config["LIBRARY_NAME"], weights)

    @app.route("/cron/maintenance")
    def cron_maintenance():
        """For free uptime pingers / cron jobs: GET /cron/maintenance?key=<CRON_KEY>.
        Sends due-date reminders and releases expired holds. Disabled when CRON_KEY is empty."""
        key = app.config.get("CRON_KEY") or ""
        given = request.args.get("key", "")
        if not key or not hmac.compare_digest(key.encode(), given.encode()):
            abort(404)
        expired, sent = services.run_maintenance(get_db())
        return {"ok": True, "holds_released": expired, "reminders": sent}

    # ═══════════════════════════ BACKGROUND JOB ══════════════════════════════
    if app.config["ENABLE_SCHEDULER"] and not app.config["TESTING"]:
        _start_scheduler(app)
    return app


def _start_scheduler(app):
    """One daemon thread: every hour release expired holds and send due-date emails.
    (When Flask's debug reloader is on, only the child process starts it.)"""
    if app.debug and os.environ.get("WERKZEUG_RUN_MAIN") != "true":
        return
    interval = max(1, app.config["SCHEDULER_INTERVAL_MIN"]) * 60

    def loop():
        time.sleep(20)
        while True:
            try:
                with app.app_context():
                    expired, sent = services.run_maintenance(get_db())
                    if expired or sent:
                        app.logger.info("Maintenance: %s holds released, %s reminders", expired, sent)
            except Exception:  # keep the thread alive no matter what
                app.logger.exception("Scheduled maintenance failed")
            time.sleep(interval)

    threading.Thread(target=loop, name="library-scheduler", daemon=True).start()


if __name__ == "__main__":
    application = create_app()
    application.run(host=os.environ.get("HOST", "127.0.0.1"), port=int(os.environ.get("PORT", 5000)))
