# 📚 College Library Management System

A complete, responsive library system built with **Flask + SQLite**.
Students browse, borrow, renew, reserve and review books. Librarians (admins) manage books, members,
loans, fines, analytics and reports.

> **Two parts, two places:** `index.html` (root) is the static home page for **GitHub Pages**.
> The working app (`app.py`, login, database, e-mail) is Python and runs on a Python host.
> Step-by-step: **[DEPLOY.md](DEPLOY.md)**.

## ✨ Features

| Area | What you get |
|---|---|
| **Fixed loan period** | Every book is due **exactly 7 days after the issue date**. The issue form shows *Issue date → Due date* before you confirm; tables show *Issued · Due · Returned* |
| **Renewals** | **One renewal per book, by 2 days or 1 week** (never more). Student opens the renew page, picks an option and sees the new due date before confirming. Not possible if overdue or if someone is waiting |
| **E-mail reminders** | Before the due date (2 days) the student gets an e-mail with **"Renew for 2 days" / "Renew for 1 week"** buttons → opens the website renew page (login required, so nobody else can renew). Overdue reminders every 3 days. A renewed book gets one last reminder the day before it is due |
| **Analytics dashboard** (admin) | 30 / 90 / 365-day range · on-time return rate · avg. days kept · copies out now · renewal rate · active readers · fines collected · busiest weekdays · overdue ageing · fines per month · demand by category · renewal choices · top readers · due in next 3 days · most-wanted books (waitlists) · borrowing activity · most borrowed |
| **Student stats** | On-time rate, average days kept and favourite categories on the student dashboard |
| **Reservations** | **Waitlist** when no copy is free. When a copy returns, the first person is notified and the copy is **held for 2 days** |
| **Fines** | ₹2 per overdue day, max 3 books per student, blocked from borrowing while overdue / unpaid |
| **Ratings & reviews** | 1–5 stars + comment (only after borrowing), rating summary, similar books |
| **Search & browse** | Search, **category** and **availability** filters, **sorting**, **pagination** |
| **Accounts** | Register, login, **forgot / reset password**, profile edit, change password, "remember me" |
| **Admin** | Add/edit/archive books, **ISBN/title auto-fill from Google Books**, members (promote, deactivate, remind), issue books, mark fines paid |
| **Reports** | **CSV and PDF** export: books, members, transactions (date range + status), overdue, fines |
| **UI** | Responsive from small phones to ultra-wide screens, **dark mode**, toast notifications, loading states, tap-friendly buttons |
| **Fast loading** | gzip/brotli compression, fonts shrunk from 475 KB to ~130 KB (woff2), CSS/JS/fonts cached for a year (versioned URLs), scripts deferred, charts only loaded on the dashboard, DB indexes |
| **Security** | CSRF on every form, POST-only changes, ownership checks, login rate limit, safe redirects, hashed passwords, secret key not in code |

## 🚀 Quick start

**Windows:** double-click `run.bat` · **Linux / macOS:** `./run.sh`

or manually:

```bash
python -m venv .venv
.venv\Scripts\activate          # Windows      (Linux/macOS: source .venv/bin/activate)
pip install -r requirements.txt
python app.py
```

Open **http://127.0.0.1:5000**

### Demo logins (created on first run)

| Role | Email | Password |
|---|---|---|
| Admin | `admin@library.com` | `Admin@123` |
| Student | `student@example.com` | `Student@123` |

> ⚠️ Change the admin password in **Settings** after your first login (a warning is shown until you do).
> **Never deploy publicly with the default admin password** – set `ADMIN_PASSWORD` in the environment first.
> The first run adds 26 sample books, 5 sample students and some loan history so the charts look alive.
> Start with an **empty** library with `SEED_DEMO=0` in `.env`.

## ✉️ Turning on real emails (optional)

Without setup, e-mails are **simulated**: they appear in *Reports → Email reminders*.
To send real e-mails:

1. Copy `.env.example` to `.env`
2. For Gmail: enable 2-Step Verification and create an **App password** (Google Account → Security → App passwords)
3. Fill in `MAIL_USERNAME`, `MAIL_PASSWORD` and `SITE_URL` (the public address of your site – the **Renew buttons in the e-mail use it**)
4. Restart. *Reports* now shows "Email is connected".

Demo students use `@example.com` addresses; the app never sends real mail to those.

## ⚙️ Library rules

Fixed in code (`config.py`): **loan = 7 days**, **renew once by 2 days or 1 week**.
Editable in `.env`: `MAX_LOANS=3` · `FINE_PER_DAY=2` · `HOLD_DAYS=2` · `REMINDER_DAYS_BEFORE=2`

Rules enforced: students with an overdue book or an unpaid fine cannot borrow; overdue books cannot be renewed;
a book cannot be renewed while someone is waiting for it; a held copy can only be borrowed by the person it is held for.

## 🔄 Upgrading your old project

Copy your old `library.db` into this folder. It is upgraded automatically (new columns/indexes are added, missing due
dates are filled in). **Books that are already issued keep the due date they had** – only new loans use the 7-day rule.

## 🗂️ Project structure

```
index.html      static home page for GitHub Pages     404.html       Pages "not found" page
app.py          routes (pages & actions)               services.py    library rules, renewals, reminders, analytics
database.py     schema, migrations, demo data          mailer.py      Flask-Mail + e-mail log
helpers.py      icons, CSRF, pagination, checks        exports.py     CSV & PDF generation
config.py       settings (.env)                        wsgi.py        production entry (gunicorn)
templates/      Flask pages (index.html = app home)    static/        css, js, woff2 fonts, Chart.js
render.yaml     Render deploy blueprint                .github/       Pages + test workflows
tests/          47 automated tests                     .env.example   settings template
```

## 🧪 Tests

```bash
python -m unittest -v
```

## 🌐 Deploying

See **[DEPLOY.md](DEPLOY.md)**: GitHub Pages for `index.html`, a Python host for the app, and the reminder pinger.

## ❓ Good to know

* Charts, fonts and Chart.js are bundled, so the site works offline. Only the **Google Books auto-fill** and book cover images need internet.
* PDF reports print English/Latin text and ₹ as "Rs."; Devanagari (Marathi) names appear as `?` in PDF only. Use **CSV** for Marathi text.
* Books that have borrowing history are **archived** instead of deleted (so old records stay correct); admins can restore them from *Books → Archived*.
