"""Email sending (Flask-Mail). If SMTP credentials are not configured the message is
NOT sent; it is written to the Email Log with status "simulated" and printed to the
console, so the whole system works out of the box for demos."""
import socket
from datetime import datetime

from flask import current_app, render_template
from flask_mail import Mail, Message

mail = Mail()

# Addresses that must never receive real email (demo data / reserved domains)
_FAKE_SUFFIXES = ("@example.com", "@example.org", "@example.net", "@localhost", ".demo", ".test")


def _is_fake(address):
    return address.lower().endswith(_FAKE_SUFFIXES)


def _log(db, to, subject, kind, status, error=None):
    db.execute(
        "INSERT INTO email_log (recipient,subject,kind,status,error,created_at) VALUES (?,?,?,?,?,?)",
        (to, subject, kind, status, error, datetime.now().isoformat(timespec="seconds")))


def send_email(db, to, subject, heading, paragraphs, kind="general", cta_text=None, cta_url=None,
               items=None, ctas=None):
    """Render the HTML template and send (or simulate) one email. Never raises."""
    html = render_template("email/layout.html", subject=subject, heading=heading,
                           paragraphs=paragraphs, cta_text=cta_text, cta_url=cta_url, items=items or [], ctas=ctas or [],
                           library=current_app.config["LIBRARY_NAME"])
    text = "\n\n".join(paragraphs)
    if items:
        text += "\n\n" + "\n".join(f"- {i['title']} ({i['note']})" for i in items)
    if cta_url:
        text += f"\n\n{cta_text or 'Open'}: {cta_url}"
    for c in ctas or []:
        text += f"\n{c['text']}: {c['url']}"

    if not current_app.config["MAIL_ENABLED"] or _is_fake(to):
        print(f"[EMAIL simulated] to={to} | {subject}")
        _log(db, to, subject, kind, "simulated")
        return "simulated"

    old_timeout = socket.getdefaulttimeout()
    socket.setdefaulttimeout(15)
    try:
        mail.send(Message(subject, recipients=[to], body=text, html=html))
        _log(db, to, subject, kind, "sent")
        return "sent"
    except Exception as exc:  # network / auth problems must never crash a request
        current_app.logger.warning("Email to %s failed: %s", to, exc)
        _log(db, to, subject, kind, "failed", str(exc)[:300])
        return "failed"
    finally:
        socket.setdefaulttimeout(old_timeout)


def _url(path):
    return current_app.config["SITE_URL"] + path


def send_due_soon(db, user, loan, days_left, can_renew=False):
    when = "today" if days_left == 0 else ("tomorrow" if days_left == 1 else f"in {days_left} days")
    fine = current_app.config["FINE_PER_DAY"]
    paragraphs = [f"Hi {user['name']},",
                  f"This is a friendly reminder that \"{loan['title']}\" is due {when} ({loan['due_date']})."]
    ctas = []
    if can_renew:
        paragraphs.append("Need more time? Pick one option below - it opens the library website where you "
                          "confirm the renewal. A book can be renewed only once, by 2 days or 1 week.")
        for days in current_app.config["RENEW_OPTIONS"]:
            label = "1 week" if days == 7 else f"{days} days"
            ctas.append({"text": f"Renew for {label}",
                         "url": _url(f"/transaction/{loan['id']}/renew?days={days}")})
    else:
        paragraphs.append("This book cannot be renewed (already renewed once, or someone is waiting for it), "
                          "so please return it on time.")
    paragraphs.append(f"Returning late costs Rs. {fine} per day.")
    return send_email(
        db, user["email"], f"Reminder: \"{loan['title']}\" is due {when}",
        "Your book is due soon", paragraphs, kind="due_soon",
        cta_text=None if ctas else "View my books", cta_url=None if ctas else _url("/transactions"),
        ctas=ctas)


def send_overdue(db, user, loan, days_over, fine):
    return send_email(
        db, user["email"], f"Overdue: \"{loan['title']}\" was due on {loan['due_date']}",
        "Your book is overdue",
        [f"Hi {user['name']},",
         f"\"{loan['title']}\" is {days_over} day{'s' if days_over != 1 else ''} overdue. "
         f"The fine so far is Rs. {fine} and grows by Rs. {current_app.config['FINE_PER_DAY']} every day.",
         "Please return it to the library as soon as possible."],
        kind="overdue", cta_text="View my books", cta_url=_url("/transactions"))


def send_member_summary(db, user, items):
    return send_email(
        db, user["email"], "Your library loans - reminder",
        "Your borrowed books",
        [f"Hi {user['name']},", "The library desk sent you a reminder about your current loans:"],
        kind="manual", items=items, cta_text="View my books", cta_url=_url("/transactions"))


def send_reservation_ready(db, user, book, hold_until):
    return send_email(
        db, user["email"], f"Good news! \"{book['title']}\" is ready for you",
        "Your reserved book is available",
        [f"Hi {user['name']},",
         f"\"{book['title']}\" by {book['author']} is now available and being held for you until {hold_until}.",
         "Borrow it before the hold expires, otherwise it goes to the next person in the queue."],
        kind="reservation", cta_text="Borrow now", cta_url=_url(f"/book/{book['id']}"))


def send_reset_link(db, user, link):
    return send_email(
        db, user["email"], "Reset your library password",
        "Password reset",
        [f"Hi {user['name']},",
         "We received a request to reset your password. This link is valid for 1 hour.",
         "If you did not ask for this, you can safely ignore this email."],
        kind="password_reset", cta_text="Choose a new password", cta_url=link)
