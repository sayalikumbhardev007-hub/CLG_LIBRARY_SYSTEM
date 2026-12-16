"""End-to-end tests. Run from the project folder with:   python -m unittest -v"""
import os
import sqlite3
import sys
import tempfile
import unittest
from datetime import date, timedelta

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import database  # noqa: E402
import services  # noqa: E402
from app import create_app  # noqa: E402

TOKEN = "test-token"
ADMIN = ("admin@library.com", "Admin@123")
STUDENT = ("student@example.com", "Student@123")


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.app = create_app({"DB_PATH": os.path.join(self.tmp.name, "t.db"), "TESTING": True,
                               "ENABLE_SCHEDULER": False, "SECRET_KEY": "x", "MAIL_ENABLED": False})
        self.client = self.app.test_client()

    def tearDown(self):
        self.tmp.cleanup()

    # helpers ---------------------------------------------------------------
    def db(self):
        conn = database.connect(self.app.config["DB_PATH"])
        return conn

    def post(self, path, data=None, client=None, follow=True):
        c = client or self.client
        with c.session_transaction() as s:
            s["_csrf"] = TOKEN
        data = dict(data or {}, csrf_token=TOKEN)
        return c.post(path, data=data, follow_redirects=follow)

    def login(self, creds, client=None):
        c = client or self.client
        r = self.post("/login", {"email": creds[0], "password": creds[1]}, client=c)
        self.assertEqual(r.status_code, 200)
        return c

    def new_client(self, creds):
        c = self.app.test_client()
        self.login(creds, c)
        return c

    def uid(self, email):
        db = self.db()
        try:
            return db.execute("SELECT id FROM users WHERE email=?", (email,)).fetchone()["id"]
        finally:
            db.close()

    def add_book(self, title="Test Book", copies=1, category="Testing"):
        db = self.db()
        db.execute("INSERT INTO books (title,author,category,total_copies,available_copies,created_at) "
                   "VALUES (?,?,?,?,?,'2026-01-01')", (title, "Tester", category, copies, copies))
        bid = db.execute("SELECT last_insert_rowid()").fetchone()[0]
        db.close()
        return bid

    def make_student(self, name, email, pw="Student@123"):
        self.post("/register", {"name": name, "email": email, "password": pw, "confirm": pw})
        return self.new_client((email, pw)), self.uid(email)


class TestPublicAndAuth(Base):
    def test_public_pages(self):
        for p in ("/", "/login", "/register", "/forgot-password"):
            self.assertEqual(self.client.get(p).status_code, 200, p)
        r = self.client.get("/dashboard")
        self.assertEqual(r.status_code, 302)
        self.assertIn("/login", r.headers["Location"])
        self.assertEqual(self.client.get("/nope").status_code, 404)

    def test_register_cannot_become_admin(self):
        self.post("/register", {"name": "Eve Hacker", "email": "eve@x.com", "password": "Passw0rd1",
                                "confirm": "Passw0rd1", "role": "Admin"})
        db = self.db()
        self.assertEqual(db.execute("SELECT role FROM users WHERE email='eve@x.com'").fetchone()["role"], "student")

    def test_weak_password_rejected(self):
        self.post("/register", {"name": "Weak User", "email": "w@x.com", "password": "short", "confirm": "short"})
        self.assertIsNone(self.db().execute("SELECT 1 FROM users WHERE email='w@x.com'").fetchone())

    def test_csrf_blocks_post(self):
        self.client.get("/login")
        r = self.client.post("/register", data={"name": "No Token", "email": "nt@x.com",
                                                "password": "Passw0rd1", "confirm": "Passw0rd1"})
        self.assertEqual(r.status_code, 302)
        self.assertIsNone(self.db().execute("SELECT 1 FROM users WHERE email='nt@x.com'").fetchone())

    def test_login_logout_and_bad_login(self):
        r = self.post("/login", {"email": ADMIN[0], "password": "wrong"})
        self.assertIn(b"Invalid email or password", r.data)  # rendered in flash json
        self.login(ADMIN)
        self.assertEqual(self.client.get("/dashboard").status_code, 200)
        self.post("/logout")
        self.assertEqual(self.client.get("/dashboard").status_code, 302)

    def test_open_redirect_blocked(self):
        r = self.client.post("/login", data={"email": ADMIN[0], "password": ADMIN[1], "csrf_token": TOKEN,
                                             "next": "https://evil.com"})
        # token mismatch -> redirected back, still safe
        self.assertNotIn("evil.com", r.headers.get("Location", ""))
        with self.client.session_transaction() as s:
            s["_csrf"] = TOKEN
        r = self.client.post("/login", data={"email": ADMIN[0], "password": ADMIN[1], "csrf_token": TOKEN,
                                             "next": "//evil.com"})
        self.assertNotIn("evil.com", r.headers["Location"])

    def test_brute_force_lock(self):
        for _ in range(5):
            self.post("/login", {"email": ADMIN[0], "password": "bad"})
        r = self.post("/login", {"email": ADMIN[0], "password": ADMIN[1]})
        self.assertEqual(r.status_code, 429)

    def test_deactivated_cannot_login(self):
        _, uid = self.make_student("Temp User", "temp@x.com")
        admin = self.new_client(ADMIN)
        self.post(f"/members/{uid}/toggle-active", client=admin)
        r = self.post("/login", {"email": "temp@x.com", "password": "Student@123"}, client=self.app.test_client())
        self.assertIn(b"deactivated", r.data)


class TestAdminPages(Base):
    def test_all_admin_pages_render(self):
        a = self.new_client(ADMIN)
        paths = ["/dashboard", "/books", "/books?q=python&sort=rating", "/books?category=Programming&availability=available&sort=popular",
                 "/books?page=2", "/books?view=archived", "/books/add", "/books/1/edit", "/book/1",
                 "/members", "/members?q=sneha&role=student&status=active", "/issue", "/issue?user_id=2&book_id=3",
                 "/transactions", "/transactions?status=overdue", "/transactions?status=returned&page=2",
                 "/transactions?status=fine_due", "/transactions?q=clean", "/reservations", "/reports",
                 "/settings", "/profile/1", "/profile/2", "/index"]
        for p in paths:
            r = a.get(p, follow_redirects=True)
            self.assertEqual(r.status_code, 200, p)

    def test_dashboard_has_chart_data(self):
        a = self.new_client(ADMIN)
        html = a.get("/dashboard").get_data(as_text=True)
        self.assertIn('id="chart-data"', html)
        self.assertIn("Programming", html)

    def test_exports(self):
        a = self.new_client(ADMIN)
        for kind in ("books", "members", "transactions", "overdue", "fines"):
            csv = a.get(f"/export/{kind}/csv")
            self.assertEqual(csv.status_code, 200, kind)
            self.assertIn("text/csv", csv.content_type)
            pdf = a.get(f"/export/{kind}/pdf")
            self.assertEqual(pdf.status_code, 200, kind)
            self.assertTrue(pdf.data.startswith(b"%PDF"), kind)
        r = a.get("/export/transactions/csv?from=2020-01-01&to=2030-01-01&status=returned")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(a.get("/export/hack/csv").status_code, 404)

    def test_students_cannot_open_admin_pages(self):
        s = self.new_client(STUDENT)
        for p in ("/members", "/reports", "/issue", "/books/add", "/export/books/csv", "/books/1/edit"):
            self.assertEqual(s.get(p).status_code, 403, p)
        self.assertEqual(self.post(f"/books/1/delete", client=s).status_code, 403)

    def test_student_pages_render(self):
        s = self.new_client(STUDENT)
        for p in ("/dashboard", "/books", "/book/1", "/transactions", "/reservations", "/settings",
                  f"/profile/{self.uid(STUDENT[0])}"):
            self.assertEqual(s.get(p).status_code, 200, p)

    def test_add_edit_delete_book(self):
        a = self.new_client(ADMIN)
        r = self.post("/books/add", {"title": "New One", "author": "Me", "category": "Misc", "total_copies": "3",
                                     "isbn": "978-0-13-235088-4", "published_year": "2020"}, client=a)
        self.assertEqual(r.status_code, 200)
        db = self.db()
        b = db.execute("SELECT * FROM books WHERE title='New One'").fetchone()
        self.assertEqual((b["total_copies"], b["available_copies"], b["isbn"]), (3, 3, "9780132350884"))
        self.post(f"/books/{b['id']}/edit", {"title": "New One!", "author": "Me", "category": "Misc", "total_copies": "5"}, client=a)
        b = db.execute("SELECT * FROM books WHERE id=?", (b["id"],)).fetchone()
        self.assertEqual((b["title"], b["total_copies"], b["available_copies"]), ("New One!", 5, 5))
        bad = self.post("/books/add", {"title": "", "author": "x", "category": "y", "total_copies": "0"}, client=a)
        self.assertEqual(bad.status_code, 200)
        self.assertIsNone(db.execute("SELECT 1 FROM books WHERE author='x'").fetchone())
        self.post(f"/books/{b['id']}/delete", client=a)
        self.assertIsNone(db.execute("SELECT 1 FROM books WHERE id=?", (b["id"],)).fetchone())

    def test_delete_with_history_archives(self):
        a = self.new_client(ADMIN)
        db = self.db()
        bid = db.execute("SELECT book_id FROM transactions WHERE status='returned' LIMIT 1").fetchone()["book_id"]
        active = db.execute("SELECT 1 FROM transactions WHERE book_id=? AND status='issued'", (bid,)).fetchone()
        if active:  # pick a book with only history
            bid = db.execute("SELECT book_id FROM transactions WHERE book_id NOT IN "
                             "(SELECT book_id FROM transactions WHERE status='issued') LIMIT 1").fetchone()["book_id"]
        self.post(f"/books/{bid}/delete", client=a)
        self.assertEqual(db.execute("SELECT archived FROM books WHERE id=?", (bid,)).fetchone()["archived"], 1)
        self.assertEqual(a.get(f"/book/{bid}").status_code, 200)
        s = self.new_client(STUDENT)
        self.assertEqual(s.get(f"/book/{bid}").status_code, 404)
        self.post(f"/books/{bid}/restore", client=a)
        self.assertEqual(db.execute("SELECT archived FROM books WHERE id=?", (bid,)).fetchone()["archived"], 0)

    def test_cannot_lower_copies_below_issued(self):
        a = self.new_client(ADMIN)
        c, uid = self.make_student("Copy Tester", "copy@x.com")
        bid = self.add_book(copies=2)
        c2, _ = self.make_student("Copy Tester 2", "copy2@x.com")
        self.post(f"/book/{bid}/borrow", client=c)
        self.post(f"/book/{bid}/borrow", client=c2)
        self.assertEqual(self.db().execute("SELECT COUNT(*) FROM transactions WHERE book_id=?", (bid,)).fetchone()[0], 2)
        self.post(f"/books/{bid}/edit", {"title": "Test Book", "author": "Tester", "category": "Testing", "total_copies": "1"}, client=a)
        self.assertEqual(self.db().execute("SELECT total_copies FROM books WHERE id=?", (bid,)).fetchone()[0], 2)

    def test_member_management(self):
        a = self.new_client(ADMIN)
        _, uid = self.make_student("Promote Me", "pm@x.com")
        self.post(f"/members/{uid}/role", {"role": "admin"}, client=a)
        self.assertEqual(self.db().execute("SELECT role FROM users WHERE id=?", (uid,)).fetchone()[0], "admin")
        me = self.uid(ADMIN[0])
        self.post(f"/members/{me}/role", {"role": "student"}, client=a)   # cannot demote self
        self.assertEqual(self.db().execute("SELECT role FROM users WHERE id=?", (me,)).fetchone()[0], "admin")
        r = self.post(f"/members/{self.uid(STUDENT[0])}/remind", client=a)
        self.assertEqual(r.status_code, 200)
        self.assertTrue(self.db().execute("SELECT 1 FROM email_log WHERE kind='manual'").fetchone())


class TestLoans(Base):
    def test_borrow_renew_return(self):
        c, uid = self.make_student("Loan Tester", "loan@x.com")
        bid = self.add_book(copies=2)
        self.post(f"/book/{bid}/borrow", client=c)
        db = self.db()
        t = db.execute("SELECT * FROM transactions WHERE user_id=? AND book_id=?", (uid, bid)).fetchone()
        self.assertEqual(t["due_date"], (date.today() + timedelta(days=7)).isoformat())   # fixed 7-day loan
        self.assertEqual(db.execute("SELECT available_copies FROM books WHERE id=?", (bid,)).fetchone()[0], 1)
        # borrowing the same book twice is refused
        self.post(f"/book/{bid}/borrow", client=c)
        self.assertEqual(db.execute("SELECT COUNT(*) FROM transactions WHERE user_id=? AND book_id=?", (uid, bid)).fetchone()[0], 1)
        # renew once, for 1 week
        self.post(f"/transaction/{t['id']}/renew", {"days": 7}, client=c)
        t2 = db.execute("SELECT * FROM transactions WHERE id=?", (t["id"],)).fetchone()
        self.assertEqual(t2["due_date"], (date.today() + timedelta(days=14)).isoformat())
        self.assertEqual((t2["renewed"], t2["renewed_days"]), (1, 7))
        self.post(f"/transaction/{t['id']}/renew", {"days": 2}, client=c)      # second renew must fail
        self.assertEqual(db.execute("SELECT due_date FROM transactions WHERE id=?", (t["id"],)).fetchone()[0],
                         (date.today() + timedelta(days=14)).isoformat())
        # return
        self.assertEqual(c.get(f"/transaction/{t['id']}/return").status_code, 200)
        self.post(f"/transaction/{t['id']}/return", {"reason": "Completed reading"}, client=c)
        t3 = db.execute("SELECT * FROM transactions WHERE id=?", (t["id"],)).fetchone()
        self.assertEqual((t3["status"], t3["fine_amount"]), ("returned", 0))
        self.assertEqual(db.execute("SELECT available_copies FROM books WHERE id=?", (bid,)).fetchone()[0], 2)

    def test_max_loans(self):
        c, uid = self.make_student("Greedy", "greedy@x.com")
        ids = [self.add_book(f"B{i}") for i in range(4)]
        for bid in ids:
            self.post(f"/book/{bid}/borrow", client=c)
        n = self.db().execute("SELECT COUNT(*) FROM transactions WHERE user_id=? AND status='issued'", (uid,)).fetchone()[0]
        self.assertEqual(n, 3)

    def test_overdue_fine_and_blocking(self):
        c, uid = self.make_student("Late Larry", "late@x.com")
        b1, b2 = self.add_book("Late 1"), self.add_book("Late 2")
        self.post(f"/book/{b1}/borrow", client=c)
        db = self.db()
        past = (date.today() - timedelta(days=20)).isoformat()
        due = (date.today() - timedelta(days=5)).isoformat()
        db.execute("UPDATE transactions SET issue_date=?, due_date=? WHERE user_id=?", (past, due, uid))
        tid = db.execute("SELECT id FROM transactions WHERE user_id=?", (uid,)).fetchone()["id"]
        # overdue: cannot borrow another, cannot renew
        self.post(f"/book/{b2}/borrow", client=c)
        self.assertEqual(db.execute("SELECT COUNT(*) FROM transactions WHERE user_id=?", (uid,)).fetchone()[0], 1)
        self.post(f"/transaction/{tid}/renew", client=c)
        self.assertEqual(db.execute("SELECT renewed FROM transactions WHERE id=?", (tid,)).fetchone()[0], 0)
        self.assertEqual(c.get("/dashboard").status_code, 200)
        self.post(f"/transaction/{tid}/return", {"reason": "Other"}, client=c)
        t = db.execute("SELECT * FROM transactions WHERE id=?", (tid,)).fetchone()
        self.assertEqual((t["fine_amount"], t["fine_paid"]), (10, 0))     # 5 days x Rs.2
        # unpaid fine still blocks borrowing
        self.post(f"/book/{b2}/borrow", client=c)
        self.assertEqual(db.execute("SELECT COUNT(*) FROM transactions WHERE user_id=?", (uid,)).fetchone()[0], 1)
        admin = self.new_client(ADMIN)
        self.post(f"/transaction/{tid}/fine-paid", client=admin)
        self.post(f"/book/{b2}/borrow", client=c)
        self.assertEqual(db.execute("SELECT COUNT(*) FROM transactions WHERE user_id=?", (uid,)).fetchone()[0], 2)

    def test_admin_issue_book(self):
        a = self.new_client(ADMIN)
        _, uid = self.make_student("Issue Me", "issue@x.com")
        bid = self.add_book()
        self.post("/issue", {"user_id": uid, "book_id": bid}, client=a)
        self.assertTrue(self.db().execute("SELECT 1 FROM transactions WHERE user_id=? AND book_id=?", (uid, bid)).fetchone())

    def test_ownership_checks(self):
        c1, u1 = self.make_student("Owner One", "o1@x.com")
        c2, u2 = self.make_student("Owner Two", "o2@x.com")
        bid = self.add_book(copies=2)
        self.post(f"/book/{bid}/borrow", client=c1)
        tid = self.db().execute("SELECT id FROM transactions WHERE user_id=?", (u1,)).fetchone()["id"]
        self.assertEqual(c2.get(f"/transaction/{tid}/return").status_code, 403)
        self.post(f"/transaction/{tid}/return", {"reason": "Other"}, client=c2)
        self.assertEqual(self.db().execute("SELECT status FROM transactions WHERE id=?", (tid,)).fetchone()[0], "issued")
        self.post(f"/transaction/{tid}/renew", client=c2)
        self.assertEqual(self.db().execute("SELECT renewed FROM transactions WHERE id=?", (tid,)).fetchone()[0], 0)
        self.assertEqual(c2.get(f"/profile/{u1}").status_code, 403)
        self.assertEqual(c2.get(f"/profile/{u2}").status_code, 200)


class TestWaitlist(Base):
    def test_full_waitlist_flow(self):
        a, ua = self.make_student("Student A", "a@x.com")
        b, ub = self.make_student("Student B", "b@x.com")
        c, uc = self.make_student("Student C", "c@x.com")
        bid = self.add_book("Hot Book", copies=1)
        db = self.db()
        self.post(f"/book/{bid}/borrow", client=a)
        # B cannot renew-snipe; B joins waitlist, C joins too
        self.post(f"/book/{bid}/reserve", client=b)
        self.post(f"/book/{bid}/reserve", client=c)
        self.post(f"/book/{bid}/reserve", client=b)  # duplicate ignored
        self.assertEqual(db.execute("SELECT COUNT(*) FROM reservations WHERE book_id=?", (bid,)).fetchone()[0], 2)
        # A cannot renew because people are waiting
        tid = db.execute("SELECT id FROM transactions WHERE user_id=?", (ua,)).fetchone()["id"]
        self.post(f"/transaction/{tid}/renew", client=a)
        self.assertEqual(db.execute("SELECT renewed FROM transactions WHERE id=?", (tid,)).fetchone()[0], 0)
        # A returns -> B becomes ready, C still waiting, email logged
        self.post(f"/transaction/{tid}/return", {"reason": "Completed reading"}, client=a)
        rb = db.execute("SELECT * FROM reservations WHERE user_id=?", (ub,)).fetchone()
        rc = db.execute("SELECT * FROM reservations WHERE user_id=?", (uc,)).fetchone()
        self.assertEqual((rb["status"], rc["status"]), ("ready", "waiting"))
        self.assertTrue(db.execute("SELECT 1 FROM email_log WHERE kind='reservation' AND recipient='b@x.com'").fetchone())
        # held copy: C cannot borrow it, the book page shows B has it reserved
        self.post(f"/book/{bid}/borrow", client=c)
        self.assertEqual(db.execute("SELECT COUNT(*) FROM transactions WHERE user_id=?", (uc,)).fetchone()[0], 0)
        self.assertEqual(b.get(f"/book/{bid}").status_code, 200)
        self.assertEqual(b.get("/reservations").status_code, 200)
        self.assertEqual(self.new_client(ADMIN).get("/reservations").status_code, 200)
        # B borrows -> reservation fulfilled
        self.post(f"/book/{bid}/borrow", client=b)
        self.assertEqual(db.execute("SELECT status FROM reservations WHERE user_id=?", (ub,)).fetchone()[0], "fulfilled")
        self.assertEqual(db.execute("SELECT COUNT(*) FROM transactions WHERE user_id=? AND status='issued'", (ub,)).fetchone()[0], 1)

    def test_reserve_not_allowed_when_available(self):
        c, uid = self.make_student("Eager", "eager@x.com")
        bid = self.add_book(copies=2)
        self.post(f"/book/{bid}/reserve", client=c)
        self.assertEqual(self.db().execute("SELECT COUNT(*) FROM reservations WHERE user_id=?", (uid,)).fetchone()[0], 0)

    def test_hold_expiry_promotes_next(self):
        a, ua = self.make_student("Hold A", "ha@x.com")
        b, ub = self.make_student("Hold B", "hb@x.com")
        c, uc = self.make_student("Hold C", "hc@x.com")
        bid = self.add_book(copies=1)
        db = self.db()
        self.post(f"/book/{bid}/borrow", client=a)
        self.post(f"/book/{bid}/reserve", client=b)
        self.post(f"/book/{bid}/reserve", client=c)
        tid = db.execute("SELECT id FROM transactions WHERE user_id=?", (ua,)).fetchone()["id"]
        self.post(f"/transaction/{tid}/return", {"reason": "Other"}, client=a)
        db.execute("UPDATE reservations SET hold_until=? WHERE user_id=?", ((date.today() - timedelta(days=1)).isoformat(), ub))
        with self.app.app_context():
            self.assertEqual(services.expire_holds(database.get_db()), 1)
        self.assertEqual(db.execute("SELECT status FROM reservations WHERE user_id=?", (ub,)).fetchone()[0], "expired")
        self.assertEqual(db.execute("SELECT status FROM reservations WHERE user_id=?", (uc,)).fetchone()[0], "ready")

    def test_cancel_ready_hold_passes_it_on(self):
        a, ua = self.make_student("Can A", "ca@x.com")
        b, ub = self.make_student("Can B", "cb@x.com")
        c, uc = self.make_student("Can C", "cc@x.com")
        bid = self.add_book(copies=1)
        db = self.db()
        self.post(f"/book/{bid}/borrow", client=a)
        self.post(f"/book/{bid}/reserve", client=b)
        self.post(f"/book/{bid}/reserve", client=c)
        tid = db.execute("SELECT id FROM transactions WHERE user_id=?", (ua,)).fetchone()["id"]
        self.post(f"/transaction/{tid}/return", {"reason": "Other"}, client=a)
        rid = db.execute("SELECT id FROM reservations WHERE user_id=?", (ub,)).fetchone()["id"]
        self.post(f"/reservation/{rid}/cancel", client=b)
        self.assertEqual(db.execute("SELECT status FROM reservations WHERE user_id=?", (uc,)).fetchone()[0], "ready")

    def test_admin_adding_copies_serves_waitlist(self):
        a, ua = self.make_student("Add A", "aa@x.com")
        b, ub = self.make_student("Add B", "ab@x.com")
        bid = self.add_book(copies=1)
        self.post(f"/book/{bid}/borrow", client=a)
        self.post(f"/book/{bid}/reserve", client=b)
        admin = self.new_client(ADMIN)
        self.post(f"/books/{bid}/edit", {"title": "Test Book", "author": "Tester", "category": "Testing", "total_copies": "2"}, client=admin)
        self.assertEqual(self.db().execute("SELECT status FROM reservations WHERE user_id=?", (ub,)).fetchone()[0], "ready")


class TestReviews(Base):
    def test_review_rules(self):
        c, uid = self.make_student("Reviewer", "rev@x.com")
        bid = self.add_book(copies=2)
        db = self.db()
        self.post(f"/book/{bid}/review", {"rating": "5", "comment": "no loan"}, client=c)
        self.assertEqual(db.execute("SELECT COUNT(*) FROM reviews WHERE book_id=?", (bid,)).fetchone()[0], 0)
        self.post(f"/book/{bid}/borrow", client=c)
        self.post(f"/book/{bid}/review", {"rating": "9"}, client=c)
        self.assertEqual(db.execute("SELECT COUNT(*) FROM reviews WHERE book_id=?", (bid,)).fetchone()[0], 0)
        self.post(f"/book/{bid}/review", {"rating": "4", "comment": "<b>nice</b>"}, client=c)
        self.post(f"/book/{bid}/review", {"rating": "5", "comment": "even better"}, client=c)   # update, not duplicate
        rows = db.execute("SELECT * FROM reviews WHERE book_id=?", (bid,)).fetchall()
        self.assertEqual((len(rows), rows[0]["rating"]), (1, 5))
        html = c.get(f"/book/{bid}").get_data(as_text=True)
        self.assertIn("even better", html)
        self.post(f"/book/{bid}/review", {"rating": "3", "comment": "<script>alert(1)</script>"}, client=c)
        self.assertNotIn("<script>alert(1)</script>", c.get(f"/book/{bid}").get_data(as_text=True))
        # other student cannot delete it, admin can
        other, _ = self.make_student("Other", "oth@x.com")
        self.assertEqual(self.post(f"/review/{rows[0]['id']}/delete", client=other).status_code, 403)
        self.post(f"/review/{rows[0]['id']}/delete", client=self.new_client(ADMIN))
        self.assertEqual(db.execute("SELECT COUNT(*) FROM reviews WHERE book_id=?", (bid,)).fetchone()[0], 0)


class TestBrowse(Base):
    def test_filters_sort_and_pagination(self):
        for i in range(30):
            self.add_book(f"Zed Book {i:02d}", category="Bulk")
        c = self.new_client(STUDENT)
        html = c.get("/books?category=Bulk&sort=title").get_data(as_text=True)
        self.assertIn("Zed Book 00", html)
        self.assertNotIn("Zed Book 20", html)           # page size 12
        self.assertIn("page=2", html)
        self.assertIn("Zed Book 12", c.get("/books?category=Bulk&sort=title&page=2").get_data(as_text=True))
        self.assertNotIn("Clean Code", c.get("/books?category=Bulk").get_data(as_text=True))
        self.assertIn("Clean Code", c.get("/books?q=clean+code").get_data(as_text=True))
        # wildcard characters are escaped
        self.assertNotIn("Clean Code", c.get("/books?q=%25").get_data(as_text=True))
        for s in ("title", "author", "newest", "rating", "popular", "available", "bogus"):
            self.assertEqual(c.get(f"/books?sort={s}").status_code, 200)
        self.assertEqual(c.get("/books?page=abc").status_code, 200)
        self.assertEqual(c.get("/books?page=9999").status_code, 200)
        html = c.get("/books?availability=unavailable").get_data(as_text=True)
        self.assertNotIn("Zed Book", html)


class TestAccount(Base):
    def test_settings_profile_and_password(self):
        c, uid = self.make_student("Change Me", "chg@x.com")
        self.post("/settings/profile", {"name": "Changed Name", "email": "chg2@x.com", "phone": "+91 98765 43210"}, client=c)
        row = self.db().execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone()
        self.assertEqual((row["name"], row["email"], row["email_reminders"]), ("Changed Name", "chg2@x.com", 0))
        self.post("/settings/profile", {"name": "X Y", "email": ADMIN[0]}, client=c)       # duplicate email
        self.assertEqual(self.db().execute("SELECT email FROM users WHERE id=?", (uid,)).fetchone()[0], "chg2@x.com")
        self.post("/settings/password", {"current": "wrong", "password": "NewPass123", "confirm": "NewPass123"}, client=c)
        self.assertEqual(self.new_client(("chg2@x.com", "Student@123")).get("/dashboard").status_code, 200)
        self.post("/settings/password", {"current": "Student@123", "password": "NewPass123", "confirm": "NewPass123"}, client=c)
        self.assertEqual(self.new_client(("chg2@x.com", "NewPass123")).get("/dashboard").status_code, 200)

    def test_forgot_and_reset_password(self):
        self.make_student("Forgetful", "fg@x.com")
        self.post("/logout")
        r = self.post("/forgot-password", {"email": "fg@x.com"})
        self.assertIn(b"reset link has been sent", r.data)
        self.assertTrue(self.db().execute("SELECT 1 FROM email_log WHERE kind='password_reset'").fetchone())
        self.post("/forgot-password", {"email": "nobody@x.com"})                           # same response, no leak
        # build a token like the app does
        from itsdangerous import URLSafeTimedSerializer
        db = self.db()
        u = db.execute("SELECT * FROM users WHERE email='fg@x.com'").fetchone()
        tok = URLSafeTimedSerializer("x", salt="password-reset").dumps({"id": u["id"], "h": u["password"][-12:]})
        self.assertEqual(self.client.get(f"/reset-password/{tok}").status_code, 200)
        self.post(f"/reset-password/{tok}", {"password": "Brand9New", "confirm": "Brand9New"})
        self.assertEqual(self.new_client(("fg@x.com", "Brand9New")).get("/dashboard").status_code, 200)
        r = self.client.get(f"/reset-password/{tok}", follow_redirects=True)               # single use
        self.assertIn(b"already been used", r.data)
        self.assertIn(b"invalid", self.client.get("/reset-password/garbage", follow_redirects=True).data)


class TestRenewOptions(Base):
    def _loan(self, email="ro@x.com"):
        c, uid = self.make_student("Renew Opt", email)
        bid = self.add_book(copies=2)
        self.post(f"/book/{bid}/borrow", client=c)
        db = self.db()
        t = db.execute("SELECT * FROM transactions WHERE user_id=? AND book_id=?", (uid, bid)).fetchone()
        return c, uid, bid, t, db

    def test_only_two_days_or_one_week(self):
        c, uid, bid, t, db = self._loan()
        due0 = date.today() + timedelta(days=7)
        for bad in ("3", "5", "8", "14", "30", "0", "-2", "abc", ""):
            self.post(f"/transaction/{t['id']}/renew", {"days": bad}, client=c)
        self.post(f"/transaction/{t['id']}/renew", client=c)                    # no choice at all
        row = db.execute("SELECT due_date, renewed FROM transactions WHERE id=?", (t["id"],)).fetchone()
        self.assertEqual((row["due_date"], row["renewed"]), (due0.isoformat(), 0))
        self.post(f"/transaction/{t['id']}/renew", {"days": 2}, client=c)
        row = db.execute("SELECT due_date, renewed, renewed_days FROM transactions WHERE id=?", (t["id"],)).fetchone()
        self.assertEqual((row["due_date"], row["renewed"], row["renewed_days"]),
                         ((due0 + timedelta(days=2)).isoformat(), 1, 2))

    def test_total_extension_never_more_than_one_week(self):
        c, uid, bid, t, db = self._loan("ro2@x.com")
        self.post(f"/transaction/{t['id']}/renew", {"days": 7}, client=c)
        self.post(f"/transaction/{t['id']}/renew", {"days": 7}, client=c)
        self.post(f"/transaction/{t['id']}/renew", {"days": 2}, client=c)
        due = db.execute("SELECT due_date FROM transactions WHERE id=?", (t["id"],)).fetchone()[0]
        self.assertEqual(due, (date.today() + timedelta(days=14)).isoformat())

    def test_renew_page(self):
        c, uid, bid, t, db = self._loan("ro3@x.com")
        page = c.get(f"/transaction/{t['id']}/renew?days=2").data.decode()
        self.assertIn("2 days", page)
        self.assertIn("1 week", page)
        self.assertNotIn('value="14"', page)
        # GET must never change anything
        self.assertEqual(db.execute("SELECT renewed FROM transactions WHERE id=?", (t["id"],)).fetchone()[0], 0)

    def test_renew_link_needs_login_and_ownership(self):
        c, uid, bid, t, db = self._loan("ro4@x.com")
        anon = self.app.test_client()
        r = anon.get(f"/transaction/{t['id']}/renew?days=2")
        self.assertEqual(r.status_code, 302)
        self.assertIn("/login", r.headers["Location"])
        self.assertIn("next=", r.headers["Location"])
        other, _ = self.make_student("Other Person", "other@x.com")
        self.assertEqual(other.get(f"/transaction/{t['id']}/renew").status_code, 403)
        self.post(f"/transaction/{t['id']}/renew", {"days": 7}, client=other)
        self.assertEqual(db.execute("SELECT renewed FROM transactions WHERE id=?", (t["id"],)).fetchone()[0], 0)

    def test_reminder_email_has_both_renew_links(self):
        import mailer
        c, uid, bid, t, db = self._loan("ro5@x.com")
        db.execute("UPDATE transactions SET due_date=? WHERE id=?", ((date.today() + timedelta(days=2)).isoformat(), t["id"]))
        sent = []
        orig = mailer.send_email
        mailer.send_email = lambda *a, **k: sent.append(k) or "simulated"
        try:
            with self.app.app_context():
                services.send_due_reminders(database.get_db())
        finally:
            mailer.send_email = orig
        # demo data also triggers other reminders - pick the one for OUR loan
        mine = [k for k in sent if k.get("kind") == "due_soon"
                and any(f"/transaction/{t['id']}/renew" in c["url"] for c in k.get("ctas", []))]
        self.assertEqual(len(mine), 1)
        urls = [x["url"] for x in mine[0]["ctas"]]
        self.assertEqual(len(urls), 2)
        self.assertTrue(urls[0].endswith(f"/transaction/{t['id']}/renew?days=2"))
        self.assertTrue(urls[1].endswith(f"/transaction/{t['id']}/renew?days=7"))

    def test_no_renew_buttons_when_someone_waits(self):
        import mailer
        c, uid, bid, t, db = self._loan("ro6@x.com")
        with self.app.app_context():
            self.assertIsNone(services.renew_blocker(database.get_db(), t))
        db.execute("INSERT INTO reservations (user_id,book_id,status,created_at) VALUES (1,?, 'waiting', '2026-01-01')", (bid,))
        with self.app.app_context():
            self.assertIn("waiting", services.renew_blocker(database.get_db(), t))

    def test_renewed_loan_gets_reminder_only_the_day_before(self):
        c, uid, bid, t, db = self._loan("ro7@x.com")
        self.post(f"/transaction/{t['id']}/renew", {"days": 2}, client=c)
        def due_mails():
            return db.execute("SELECT COUNT(*) FROM email_log WHERE kind='due_soon' AND recipient='ro7@x.com'").fetchone()[0]
        db.execute("UPDATE transactions SET due_date=? WHERE id=?", ((date.today() + timedelta(days=2)).isoformat(), t["id"]))
        with self.app.app_context():
            services.send_due_reminders(database.get_db())
        self.assertEqual(due_mails(), 0)                         # no instant reminder right after renewing
        db.execute("UPDATE transactions SET due_date=? WHERE id=?", ((date.today() + timedelta(days=1)).isoformat(), t["id"]))
        with self.app.app_context():
            services.send_due_reminders(database.get_db())
        self.assertEqual(due_mails(), 1)


class TestAnalyticsAndOps(Base):
    def test_admin_dashboard_ranges(self):
        a = self.new_client(ADMIN)
        for q in ("", "?range=30", "?range=90", "?range=365", "?range=7", "?range=abc"):
            r = a.get("/dashboard" + q)
            self.assertEqual(r.status_code, 200, q)
            self.assertIn(b"Analytics", r.data)
        self.assertIn(b"chart-weekday", a.get("/dashboard").data)

    def test_student_dashboard_stats(self):
        s = self.new_client(STUDENT)
        self.assertEqual(s.get("/dashboard").status_code, 200)

    def test_analytics_numbers(self):
        with self.app.app_context():
            an = services.analytics(database.get_db(), 365)
        self.assertEqual(len(an["weekday"]["values"]), 7)
        self.assertEqual(len(an["ageing"]["values"]), 4)
        self.assertTrue(0 <= an["kpi"]["utilization"] <= 100)

    def test_cron_endpoint(self):
        self.assertEqual(self.client.get("/cron/maintenance?key=anything").status_code, 404)   # off by default
        self.app.config["CRON_KEY"] = "s3cret"
        self.assertEqual(self.client.get("/cron/maintenance").status_code, 404)
        self.assertEqual(self.client.get("/cron/maintenance?key=wrong").status_code, 404)
        r = self.client.get("/cron/maintenance?key=s3cret")
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.get_json()["ok"])

    def test_loan_period_is_fixed_at_seven_days(self):
        self.assertEqual(self.app.config["LOAN_DAYS"], 7)
        self.assertEqual(tuple(self.app.config["RENEW_OPTIONS"]), (2, 7))
        a = self.new_client(ADMIN)
        page = a.get("/issue").data.decode()
        self.assertIn((date.today() + timedelta(days=7)).strftime("%d %b %Y"), page)

    def test_static_assets_are_cacheable(self):
        home = self.client.get("/").data.decode()
        import re
        m = re.search(r'/static/css/style\.css\?v=\d+', home)
        self.assertTrue(m, "css should be versioned")
        r = self.client.get(m.group(0))
        self.assertIn("immutable", r.headers.get("Cache-Control", ""))


class TestReminders(Base):
    def test_due_soon_and_overdue_reminders(self):
        c, uid = self.make_student("Remind Me", "rm@x.com")
        b1, b2 = self.add_book("R1"), self.add_book("R2")
        self.post(f"/book/{b1}/borrow", client=c)
        db = self.db()
        db.execute("UPDATE transactions SET due_date=? WHERE user_id=? AND book_id=?",
                   ((date.today() + timedelta(days=1)).isoformat(), uid, b1))
        def mails(kind):
            return db.execute("SELECT COUNT(*) FROM email_log WHERE kind=? AND recipient='rm@x.com'", (kind,)).fetchone()[0]
        with self.app.app_context():
            d = database.get_db()
            services.send_due_reminders(d)
            services.send_due_reminders(d)                       # second run must not repeat
        self.assertEqual(mails("due_soon"), 1)
        # overdue notice only after 3 days since the last reminder
        db.execute("UPDATE transactions SET due_date=?, last_reminder=? WHERE user_id=?",
                   ((date.today() - timedelta(days=2)).isoformat(), (date.today() - timedelta(days=3)).isoformat(), uid))
        with self.app.app_context():
            services.send_due_reminders(database.get_db())
        self.assertEqual(mails("overdue"), 1)
        # opted-out students get nothing
        db.execute("UPDATE users SET email_reminders=0 WHERE id=?", (uid,))
        db.execute("UPDATE transactions SET last_reminder=NULL WHERE user_id=?", (uid,))
        with self.app.app_context():
            services.send_due_reminders(database.get_db())
        self.assertEqual(mails("overdue"), 1)                    # still 1: opted out

    def test_send_now_button(self):
        a = self.new_client(ADMIN)
        r = self.post("/reports/send-reminders", client=a)
        self.assertEqual(r.status_code, 200)
        self.assertIn(b"Reminder run complete", r.data)


class TestMigration(unittest.TestCase):
    def test_old_database_is_upgraded(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "old.db")
            conn = sqlite3.connect(path)
            conn.executescript("""
              CREATE TABLE users (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT, email TEXT UNIQUE, password TEXT, role TEXT);
              CREATE TABLE books (id INTEGER PRIMARY KEY AUTOINCREMENT, title TEXT, author TEXT, category TEXT,
                                  total_copies INTEGER, available_copies INTEGER);
              CREATE TABLE transactions (id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER, book_id INTEGER,
                                  issue_date TEXT, return_date TEXT, return_reason TEXT, status TEXT);
              INSERT INTO users VALUES (1,'Old Admin','old@x.com','x','admin');
              INSERT INTO books VALUES (1,'Old Book','Old Author','Old',2,1);
              INSERT INTO transactions VALUES (1,1,1,'2026-01-01',NULL,NULL,'issued');
            """)
            conn.commit()
            conn.close()
            app = create_app({"DB_PATH": path, "TESTING": True, "SEED_DEMO": False, "SECRET_KEY": "x"})
            conn = database.connect(path)
            t = conn.execute("SELECT * FROM transactions").fetchone()
            self.assertEqual(t["due_date"], "2026-01-08")      # old loans without a due date get issue + 7 days
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM books").fetchone()[0], 1)      # not re-seeded
            conn.close()
            c = app.test_client()
            self.assertEqual(c.get("/login").status_code, 200)


if __name__ == "__main__":
    unittest.main()
