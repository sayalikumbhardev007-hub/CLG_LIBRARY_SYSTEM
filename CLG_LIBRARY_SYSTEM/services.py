"""All library rules live here (borrow / return / renew / reserve / fines / reminders)
so the routes stay thin and the rules are easy to test."""
from datetime import date, datetime, timedelta

from flask import current_app

import mailer
from database import tx


class LibraryError(Exception):
    """A rule was broken; the message is safe to show to the user."""


def cfg(key):
    return current_app.config[key]


def today():
    return date.today()


def now_iso():
    return datetime.now().isoformat(timespec="seconds")


# ─── Loan helpers ─────────────────────────────────────────────────────────────
def loan_state(row, on=None):
    """Turn a transactions row into a dict with overdue / days_left / fine info."""
    on = on or today()
    d = dict(row)
    due = date.fromisoformat(d["due_date"]) if d.get("due_date") else None
    if d["status"] == "issued" and due:
        late = (on - due).days
        d["is_overdue"] = late > 0
        d["days_overdue"] = max(0, late)
        d["days_left"] = -late
        d["fine"] = max(0, late) * cfg("FINE_PER_DAY")
        d["fine_pending"] = d["fine"] > 0
        issue = date.fromisoformat(d["issue_date"])
        total = max(1, (due - issue).days)
        d["progress"] = min(100, max(0, round((on - issue).days / total * 100)))
    else:
        d["progress"] = 100
        d["is_overdue"] = False
        d["days_overdue"] = 0
        d["days_left"] = None
        d["fine"] = d.get("fine_amount") or 0
        d["fine_pending"] = d["fine"] > 0 and not d.get("fine_paid", 1)
    d["can_renew"] = (d["status"] == "issued" and not d["is_overdue"]
                      and (d.get("renewed") or 0) < cfg("MAX_RENEWALS"))
    d["loan_days"] = (due - date.fromisoformat(d["issue_date"])).days if due else None
    d["kept_days"] = ((date.fromisoformat(d["return_date"]) - date.fromisoformat(d["issue_date"])).days
                      if d.get("return_date") else None)
    return d


def decorate_loans(rows):
    on = today()
    return [loan_state(r, on) for r in rows]


def user_blockers(db, user_id):
    """Reasons a student may not borrow right now (overdue books / unpaid fines)."""
    on = today().isoformat()
    overdue = db.execute(
        "SELECT COUNT(*) FROM transactions WHERE user_id=? AND status='issued' AND due_date < ?",
        (user_id, on)).fetchone()[0]
    unpaid = db.execute(
        "SELECT COALESCE(SUM(fine_amount),0) FROM transactions "
        "WHERE user_id=? AND status='returned' AND fine_paid=0", (user_id,)).fetchone()[0]
    return overdue, unpaid


def fines_summary(db, user_id=None):
    """Money view: fines on returned books not yet paid + fines still growing on overdue loans."""
    where, params = "", []
    if user_id:
        where, params = " AND user_id = ?", [user_id]
    unpaid = db.execute(
        "SELECT COALESCE(SUM(fine_amount),0) FROM transactions "
        f"WHERE status='returned' AND fine_paid=0{where}", params).fetchone()[0]
    accruing = 0
    for r in db.execute(
            "SELECT due_date FROM transactions WHERE status='issued' AND due_date < ?" + where,
            [today().isoformat()] + params):
        accruing += (today() - date.fromisoformat(r["due_date"])).days * cfg("FINE_PER_DAY")
    return {"unpaid": unpaid, "accruing": accruing, "total": unpaid + accruing}


# ─── Reservations ─────────────────────────────────────────────────────────────
def holds_count(db, book_id):
    return db.execute("SELECT COUNT(*) FROM reservations WHERE book_id=? AND status='ready'",
                      (book_id,)).fetchone()[0]


def free_copies(db, book):
    """Copies a person WITHOUT a reservation could borrow right now."""
    return max(0, book["available_copies"] - holds_count(db, book["id"]))


def promote_waitlist(db, book_id):
    """Give free copies to the people waiting (oldest first). Call inside tx().
    Returns the reservation ids that just became 'ready' (notify after COMMIT)."""
    promoted = []
    book = db.execute("SELECT available_copies FROM books WHERE id=?", (book_id,)).fetchone()
    if not book:
        return promoted
    free = book["available_copies"] - holds_count(db, book_id)
    while free > 0:
        nxt = db.execute(
            "SELECT id FROM reservations WHERE book_id=? AND status='waiting' ORDER BY created_at, id LIMIT 1",
            (book_id,)).fetchone()
        if not nxt:
            break
        hold_until = (today() + timedelta(days=cfg("HOLD_DAYS"))).isoformat()
        db.execute("UPDATE reservations SET status='ready', notified_at=?, hold_until=? WHERE id=?",
                   (now_iso(), hold_until, nxt["id"]))
        promoted.append(nxt["id"])
        free -= 1
    return promoted


def notify_promoted(db, reservation_ids):
    for rid in reservation_ids:
        r = db.execute(
            """SELECT r.hold_until, u.name, u.email, b.id AS book_id, b.title, b.author
               FROM reservations r JOIN users u ON u.id = r.user_id JOIN books b ON b.id = r.book_id
               WHERE r.id = ?""", (rid,)).fetchone()
        if r:
            mailer.send_reservation_ready(
                db, {"name": r["name"], "email": r["email"]},
                {"id": r["book_id"], "title": r["title"], "author": r["author"]}, r["hold_until"])


def expire_holds(db):
    """Release held copies that were not picked up in time and offer them to the next person."""
    stale = db.execute("SELECT id, book_id FROM reservations WHERE status='ready' AND hold_until < ?",
                       (today().isoformat(),)).fetchall()
    if not stale:
        return 0
    promoted = []
    with tx(db):
        for r in stale:
            db.execute("UPDATE reservations SET status='expired' WHERE id=?", (r["id"],))
        for book_id in {r["book_id"] for r in stale}:
            promoted += promote_waitlist(db, book_id)
    notify_promoted(db, promoted)
    return len(stale)


def queue_position(db, reservation):
    if reservation["status"] == "ready":
        return 0
    return db.execute(
        "SELECT COUNT(*) FROM reservations WHERE book_id=? AND status IN ('ready','waiting') "
        "AND (created_at < ? OR (created_at = ? AND id < ?))",
        (reservation["book_id"], reservation["created_at"], reservation["created_at"],
         reservation["id"])).fetchone()[0] + 1


def reserve(db, user_id, book_id):
    with tx(db):
        book = db.execute("SELECT * FROM books WHERE id=? AND archived=0", (book_id,)).fetchone()
        user = db.execute("SELECT * FROM users WHERE id=?", (user_id,)).fetchone()
        if not book or not user or user["role"] != "student":
            raise LibraryError("Only students can join a waitlist for an existing book.")
        if db.execute("SELECT 1 FROM transactions WHERE user_id=? AND book_id=? AND status='issued'",
                      (user_id, book_id)).fetchone():
            raise LibraryError("You already have this book.")
        if db.execute("SELECT 1 FROM reservations WHERE user_id=? AND book_id=? AND status IN ('waiting','ready')",
                      (user_id, book_id)).fetchone():
            raise LibraryError("You are already in the waitlist for this book.")
        if free_copies(db, book) > 0:
            raise LibraryError("Copies are available right now - you can borrow it directly.")
        db.execute("INSERT INTO reservations (user_id,book_id,status,created_at) VALUES (?,?, 'waiting', ?)",
                   (user_id, book_id, now_iso()))
        rid = db.execute("SELECT last_insert_rowid()").fetchone()[0]
    return db.execute("SELECT * FROM reservations WHERE id=?", (rid,)).fetchone()


def cancel_reservation(db, reservation_id, actor):
    with tx(db):
        r = db.execute("SELECT * FROM reservations WHERE id=?", (reservation_id,)).fetchone()
        if not r or r["status"] not in ("waiting", "ready"):
            raise LibraryError("Reservation not found.")
        if actor["role"] != "admin" and r["user_id"] != actor["id"]:
            raise LibraryError("You can only cancel your own reservations.")
        db.execute("UPDATE reservations SET status='cancelled' WHERE id=?", (reservation_id,))
        promoted = promote_waitlist(db, r["book_id"]) if r["status"] == "ready" else []
    notify_promoted(db, promoted)
    return r


# ─── Borrow / return / renew ──────────────────────────────────────────────────
def borrow(db, user_id, book_id):
    """Issue one copy to a student. Raises LibraryError with a friendly message."""
    with tx(db):
        user = db.execute("SELECT * FROM users WHERE id=?", (user_id,)).fetchone()
        if not user or user["role"] != "student" or not user["is_active"]:
            raise LibraryError("This member cannot borrow books.")
        book = db.execute("SELECT * FROM books WHERE id=? AND archived=0", (book_id,)).fetchone()
        if not book:
            raise LibraryError("Book not found.")
        if db.execute("SELECT 1 FROM transactions WHERE user_id=? AND book_id=? AND status='issued'",
                      (user_id, book_id)).fetchone():
            raise LibraryError("This book is already issued to this member.")
        active = db.execute("SELECT COUNT(*) FROM transactions WHERE user_id=? AND status='issued'",
                            (user_id,)).fetchone()[0]
        if active >= cfg("MAX_LOANS"):
            raise LibraryError(f"Limit reached: a member can hold at most {cfg('MAX_LOANS')} books at a time.")
        if cfg("BLOCK_ON_FINES"):
            overdue, unpaid = user_blockers(db, user_id)
            if overdue:
                raise LibraryError("Return your overdue books before borrowing new ones.")
            if unpaid:
                raise LibraryError(f"Please clear the pending fine of Rs. {unpaid} first.")

        has_hold = db.execute("SELECT id FROM reservations WHERE user_id=? AND book_id=? AND status='ready'",
                              (user_id, book_id)).fetchone()
        if has_hold:
            if book["available_copies"] <= 0:
                raise LibraryError("No copy is available right now.")
        elif free_copies(db, book) <= 0:
            raise LibraryError("No copies available right now. You can join the waitlist.")

        issue = today()
        due = issue + timedelta(days=cfg("LOAN_DAYS"))
        db.execute(
            "INSERT INTO transactions (user_id,book_id,issue_date,due_date,status) VALUES (?,?,?,?, 'issued')",
            (user_id, book_id, issue.isoformat(), due.isoformat()))
        db.execute("UPDATE books SET available_copies = available_copies - 1 WHERE id=?", (book_id,))
        db.execute("UPDATE reservations SET status='fulfilled' WHERE user_id=? AND book_id=? "
                   "AND status IN ('ready','waiting')", (user_id, book_id))
    return due


def return_loan(db, loan_id, reason, actor):
    """Mark a loan returned, compute the fine and hand the copy to the waitlist."""
    with tx(db):
        loan = db.execute("SELECT * FROM transactions WHERE id=?", (loan_id,)).fetchone()
        if not loan or loan["status"] != "issued":
            raise LibraryError("This loan was not found or is already returned.")
        if actor["role"] != "admin" and loan["user_id"] != actor["id"]:
            raise LibraryError("You can only return your own books.")
        on = today()
        late = max(0, (on - date.fromisoformat(loan["due_date"])).days)
        fine = late * cfg("FINE_PER_DAY")
        db.execute(
            """UPDATE transactions SET status='returned', return_date=?, return_reason=?,
                      fine_amount=?, fine_paid=? WHERE id=?""",
            (on.isoformat(), reason, fine, 0 if fine else 1, loan_id))
        db.execute("UPDATE books SET available_copies = MIN(total_copies, available_copies + 1) WHERE id=?",
                   (loan["book_id"],))
        promoted = promote_waitlist(db, loan["book_id"])
    notify_promoted(db, promoted)
    return fine


def renew_loan(db, loan_id, actor, days=None):
    """Extend a loan ONCE by one of the allowed choices (2 days or 1 week).
    The extra time can never be more than 7 days in total."""
    options = tuple(cfg("RENEW_OPTIONS"))
    try:
        days = int(days)
    except (TypeError, ValueError):
        days = None
    if days not in options:
        raise LibraryError("Please choose how long to extend: " + " or ".join(renew_label(o) for o in options) + ".")
    with tx(db):
        loan = db.execute("SELECT * FROM transactions WHERE id=?", (loan_id,)).fetchone()
        if not loan or loan["status"] != "issued":
            raise LibraryError("Loan not found.")
        if actor["role"] != "admin" and loan["user_id"] != actor["id"]:
            raise LibraryError("You can only renew your own books.")
        if loan["renewed"] >= cfg("MAX_RENEWALS"):
            raise LibraryError("This book has already been renewed - a book can be renewed only once.")
        due = date.fromisoformat(loan["due_date"])
        if due < today():
            raise LibraryError("Overdue books cannot be renewed. Please return it.")
        waiting = db.execute("SELECT COUNT(*) FROM reservations WHERE book_id=? AND status IN ('waiting','ready')",
                             (loan["book_id"],)).fetchone()[0]
        if waiting:
            raise LibraryError("Someone is waiting for this book, so it cannot be renewed.")
        new_due = due + timedelta(days=days)
        db.execute("UPDATE transactions SET due_date=?, renewed=renewed+1, renewed_days=?, last_reminder=NULL WHERE id=?",
                   (new_due.isoformat(), days, loan_id))
    return new_due


def renew_label(days):
    return "1 week" if days == 7 else f"{days} days"


def renew_blocker(db, loan):
    """Why this loan can't be renewed right now (None if it can). Used by the renew page and e-mails."""
    if loan["status"] != "issued":
        return "This book has already been returned."
    if loan["renewed"] >= cfg("MAX_RENEWALS"):
        return "This book has already been renewed once."
    if date.fromisoformat(loan["due_date"]) < today():
        return "This book is overdue, so it cannot be renewed. Please return it."
    if db.execute("SELECT COUNT(*) FROM reservations WHERE book_id=? AND status IN ('waiting','ready')",
                  (loan["book_id"],)).fetchone()[0]:
        return "Someone is waiting for this book, so it cannot be renewed."
    return None


def update_book_copies(db, book_id, new_total):
    """Change total copies without breaking the availability count; inside tx()."""
    issued = db.execute("SELECT COUNT(*) FROM transactions WHERE book_id=? AND status='issued'",
                        (book_id,)).fetchone()[0]
    if new_total < issued:
        raise LibraryError(f"{issued} cop{'y is' if issued == 1 else 'ies are'} currently issued, "
                           "so total copies cannot be lower than that.")
    db.execute("UPDATE books SET total_copies=?, available_copies=? WHERE id=?",
               (new_total, new_total - issued, book_id))
    return promote_waitlist(db, book_id)


# ─── Reminders ────────────────────────────────────────────────────────────────
def send_due_reminders(db):
    """Email students whose books are due soon or overdue. Safe to run as often as you
    like: every loan is only reminded once per period (transactions.last_reminder)."""
    on = today()
    rows = db.execute(
        """SELECT t.id, t.book_id, t.status, t.due_date, t.last_reminder, t.renewed, u.name, u.email, b.title
           FROM transactions t JOIN users u ON u.id = t.user_id JOIN books b ON b.id = t.book_id
           WHERE t.status='issued' AND u.is_active=1 AND u.email_reminders=1""").fetchall()
    sent = 0
    for r in rows:
        due = date.fromisoformat(r["due_date"])
        days_left = (due - on).days
        last = date.fromisoformat(r["last_reminder"]) if r["last_reminder"] else None
        user = {"name": r["name"], "email": r["email"]}
        # a renewed loan gets one last reminder the day before it is due (not straight away)
        window = cfg("REMINDER_DAYS_BEFORE") if not r["renewed"] else 1
        if 0 <= days_left <= window and last is None:
            can_renew = renew_blocker(db, r) is None
            mailer.send_due_soon(db, user, r, days_left, can_renew=can_renew)
        elif days_left < 0 and (last is None or (on - last).days >= cfg("OVERDUE_REMINDER_EVERY")):
            late = -days_left
            mailer.send_overdue(db, user, r, late, late * cfg("FINE_PER_DAY"))
        else:
            continue
        db.execute("UPDATE transactions SET last_reminder=? WHERE id=?", (on.isoformat(), r["id"]))
        sent += 1
    return sent


def send_member_reminder(db, user_id):
    user = db.execute("SELECT * FROM users WHERE id=?", (user_id,)).fetchone()
    if not user:
        raise LibraryError("Member not found.")
    loans = decorate_loans(db.execute(
        "SELECT t.*, b.title FROM transactions t JOIN books b ON b.id=t.book_id "
        "WHERE t.user_id=? AND t.status='issued' ORDER BY t.due_date", (user_id,)).fetchall())
    if not loans:
        raise LibraryError(f"{user['name']} has no books to be reminded about.")
    items = []
    for l in loans:
        if l["is_overdue"]:
            note = f"overdue by {l['days_overdue']} day(s), fine Rs. {l['fine']}"
        else:
            note = f"due {l['due_date']}"
        items.append({"title": l["title"], "note": note})
    return mailer.send_member_summary(db, user, items)


def run_maintenance(db):
    """What the background scheduler does every hour."""
    expired = expire_holds(db)
    reminded = send_due_reminders(db)
    return expired, reminded


# ─── Analytics (admin dashboard) ──────────────────────────────────────────────
ANALYTICS_RANGES = (30, 90, 365)


def analytics(db, days=90):
    """Numbers + chart data for the admin dashboard, for loans issued in the last `days` days."""
    if days not in ANALYTICS_RANGES:
        days = 90
    on = today()
    since = (on - timedelta(days=days)).isoformat()
    one = lambda sql, *p: db.execute(sql, p).fetchone()[0]          # noqa: E731

    issued = one("SELECT COUNT(*) FROM transactions WHERE issue_date >= ?", since)
    returned = one("SELECT COUNT(*) FROM transactions WHERE status='returned' AND issue_date >= ?", since)
    on_time = one("SELECT COUNT(*) FROM transactions WHERE status='returned' AND issue_date >= ? "
                  "AND return_date <= due_date", since)
    renewed = one("SELECT COUNT(*) FROM transactions WHERE issue_date >= ? AND renewed > 0", since)
    avg_kept = db.execute(
        "SELECT AVG(julianday(return_date) - julianday(issue_date)) FROM transactions "
        "WHERE status='returned' AND issue_date >= ?", (since,)).fetchone()[0]
    copies = one("SELECT COALESCE(SUM(total_copies),0) FROM books WHERE archived=0")
    out_now = one("SELECT COUNT(*) FROM transactions WHERE status='issued'")
    fines_paid = one("SELECT COALESCE(SUM(fine_amount),0) FROM transactions WHERE status='returned' "
                     "AND fine_amount>0 AND fine_paid=1 AND return_date >= ?", since)
    kpi = {
        "issued": issued,
        "returned": returned,
        "readers": one("SELECT COUNT(DISTINCT user_id) FROM transactions WHERE issue_date >= ?", since),
        "on_time_rate": round(on_time * 100 / returned) if returned else None,
        "renewal_rate": round(renewed * 100 / issued) if issued else None,
        "avg_days_kept": round(avg_kept, 1) if avg_kept is not None else None,
        "utilization": round(out_now * 100 / copies) if copies else 0,
        "fines_collected": fines_paid,
        "never_borrowed": one("SELECT COUNT(*) FROM books b WHERE archived=0 AND NOT EXISTS "
                              "(SELECT 1 FROM transactions t WHERE t.book_id=b.id)"),
    }

    weekday_names = ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"]
    by_wd = dict(db.execute("SELECT CAST(strftime('%w', issue_date) AS INTEGER), COUNT(*) FROM transactions "
                            "WHERE issue_date >= ? GROUP BY 1", (since,)).fetchall())
    order = [1, 2, 3, 4, 5, 6, 0]                                   # Monday first

    buckets = [("1-3 days", 1, 3), ("4-7 days", 4, 7), ("8-14 days", 8, 14), ("15+ days", 15, 10 ** 6)]
    overdue_days = [(on - date.fromisoformat(r[0])).days for r in db.execute(
        "SELECT due_date FROM transactions WHERE status='issued' AND due_date < ?", (on.isoformat(),))]

    cats = db.execute(
        "SELECT b.category, COUNT(*) c FROM transactions t JOIN books b ON b.id=t.book_id "
        "WHERE t.issue_date >= ? GROUP BY b.category ORDER BY c DESC LIMIT 8", (since,)).fetchall()
    split = dict(db.execute("SELECT renewed_days, COUNT(*) FROM transactions WHERE renewed>0 AND issue_date >= ? "
                            "GROUP BY 1", (since,)).fetchall())
    fines_by_month = dict(db.execute(
        "SELECT substr(return_date,1,7), SUM(fine_amount) FROM transactions WHERE status='returned' "
        "AND fine_amount>0 GROUP BY 1").fetchall())

    return {
        "days": days,
        "kpi": kpi,
        "weekday": {"labels": [weekday_names[i] for i in order], "values": [by_wd.get(i, 0) for i in order]},
        "ageing": {"labels": [b[0] for b in buckets],
                   "values": [sum(1 for d in overdue_days if lo <= d <= hi) for _, lo, hi in buckets]},
        "demand": {"labels": [c["category"] for c in cats], "values": [c["c"] for c in cats]},
        "renew_split": {"labels": ["Renewed 2 days", "Renewed 1 week"],
                        "values": [split.get(2, 0), split.get(7, 0)]},
        "fines_by_month": fines_by_month,
        "top_readers": [dict(r) for r in db.execute(
            "SELECT u.id, u.name, COUNT(*) c FROM transactions t JOIN users u ON u.id=t.user_id "
            "WHERE t.issue_date >= ? GROUP BY u.id ORDER BY c DESC, u.name LIMIT 5", (since,))],
        "due_soon": decorate_loans(db.execute(
            "SELECT t.*, u.name AS member_name, b.title AS book_title, b.author AS book_author, "
            "b.cover_url, b.id AS book_id FROM transactions t JOIN users u ON u.id=t.user_id "
            "JOIN books b ON b.id=t.book_id WHERE t.status='issued' AND t.due_date BETWEEN ? AND ? "
            "ORDER BY t.due_date LIMIT 6",
            (on.isoformat(), (on + timedelta(days=3)).isoformat())).fetchall()),
        "most_wanted": [dict(r) for r in db.execute(
            "SELECT b.id, b.title, COUNT(*) q FROM reservations r JOIN books b ON b.id=r.book_id "
            "WHERE r.status IN ('waiting','ready') GROUP BY b.id ORDER BY q DESC, b.title LIMIT 5")],
    }


def student_stats(db, user_id):
    """Small personal analytics for a student's dashboard."""
    row = db.execute(
        "SELECT COUNT(*) n, SUM(CASE WHEN return_date <= due_date THEN 1 ELSE 0 END) on_time, "
        "AVG(julianday(return_date) - julianday(issue_date)) kept FROM transactions "
        "WHERE user_id=? AND status='returned'", (user_id,)).fetchone()
    cats = db.execute(
        "SELECT b.category, COUNT(*) c FROM transactions t JOIN books b ON b.id=t.book_id "
        "WHERE t.user_id=? GROUP BY b.category ORDER BY c DESC LIMIT 5", (user_id,)).fetchall()
    return {"returned": row["n"], "on_time_rate": round(row["on_time"] * 100 / row["n"]) if row["n"] else None,
            "avg_days_kept": round(row["kept"], 1) if row["kept"] is not None else None,
            "cats": [dict(c) for c in cats]}
