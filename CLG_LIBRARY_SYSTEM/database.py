"""SQLite helpers: connection handling, schema creation, safe migrations for
databases created by older versions, and first-run demo data."""
import random
import sqlite3
from contextlib import contextmanager
from datetime import date, datetime, timedelta

from flask import current_app, g
from werkzeug.security import generate_password_hash


# ─── Connection ───────────────────────────────────────────────────────────────
def connect(path):
    # isolation_level=None -> autocommit; we open explicit transactions with tx()
    conn = sqlite3.connect(path, timeout=20, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    try:
        conn.execute("PRAGMA journal_mode = WAL")
    except sqlite3.DatabaseError:  # some network drives do not support WAL
        pass
    return conn


def get_db():
    if "db" not in g:
        g.db = connect(current_app.config["DB_PATH"])
    return g.db


def close_db(_exc=None):
    db = g.pop("db", None)
    if db is not None:
        db.close()


@contextmanager
def tx(db):
    """BEGIN IMMEDIATE ... COMMIT block so two people cannot grab the last copy."""
    db.execute("BEGIN IMMEDIATE")
    try:
        yield db
    except BaseException:
        db.execute("ROLLBACK")
        raise
    else:
        db.execute("COMMIT")


# ─── Schema ───────────────────────────────────────────────────────────────────
SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    email TEXT UNIQUE NOT NULL,
    password TEXT NOT NULL,
    role TEXT NOT NULL DEFAULT 'student',
    phone TEXT,
    is_active INTEGER NOT NULL DEFAULT 1,
    email_reminders INTEGER NOT NULL DEFAULT 1,
    created_at TEXT
);

CREATE TABLE IF NOT EXISTS books (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    title TEXT NOT NULL,
    author TEXT NOT NULL,
    category TEXT NOT NULL,
    isbn TEXT,
    publisher TEXT,
    published_year INTEGER,
    description TEXT,
    cover_url TEXT,
    total_copies INTEGER NOT NULL DEFAULT 1,
    available_copies INTEGER NOT NULL DEFAULT 1,
    archived INTEGER NOT NULL DEFAULT 0,
    created_at TEXT
);

CREATE TABLE IF NOT EXISTS transactions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    book_id INTEGER NOT NULL,
    issue_date TEXT NOT NULL,
    due_date TEXT,
    return_date TEXT,
    return_reason TEXT,
    status TEXT NOT NULL DEFAULT 'issued',
    renewed INTEGER NOT NULL DEFAULT 0,
    renewed_days INTEGER NOT NULL DEFAULT 0,
    fine_amount INTEGER NOT NULL DEFAULT 0,
    fine_paid INTEGER NOT NULL DEFAULT 1,
    last_reminder TEXT,
    FOREIGN KEY (user_id) REFERENCES users(id),
    FOREIGN KEY (book_id) REFERENCES books(id)
);

CREATE TABLE IF NOT EXISTS reservations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    book_id INTEGER NOT NULL,
    status TEXT NOT NULL DEFAULT 'waiting',   -- waiting | ready | fulfilled | cancelled | expired
    created_at TEXT NOT NULL,
    notified_at TEXT,
    hold_until TEXT,
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE,
    FOREIGN KEY (book_id) REFERENCES books(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS reviews (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    book_id INTEGER NOT NULL,
    rating INTEGER NOT NULL CHECK (rating BETWEEN 1 AND 5),
    comment TEXT,
    created_at TEXT NOT NULL,
    UNIQUE (user_id, book_id),
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE,
    FOREIGN KEY (book_id) REFERENCES books(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS email_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    recipient TEXT NOT NULL,
    subject TEXT NOT NULL,
    kind TEXT,
    status TEXT NOT NULL,          -- sent | simulated | failed
    error TEXT,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_tx_user ON transactions(user_id, status);
CREATE INDEX IF NOT EXISTS idx_tx_book ON transactions(book_id, status);
CREATE INDEX IF NOT EXISTS idx_res_book ON reservations(book_id, status);
CREATE INDEX IF NOT EXISTS idx_rev_book ON reviews(book_id);
"""

# Columns added after version 1 – used to upgrade an old library.db in place.
MIGRATIONS = {
    "users": [("phone", "TEXT"), ("is_active", "INTEGER NOT NULL DEFAULT 1"),
              ("email_reminders", "INTEGER NOT NULL DEFAULT 1"), ("created_at", "TEXT")],
    "books": [("isbn", "TEXT"), ("publisher", "TEXT"), ("published_year", "INTEGER"),
              ("description", "TEXT"), ("cover_url", "TEXT"),
              ("archived", "INTEGER NOT NULL DEFAULT 0"), ("created_at", "TEXT")],
    "transactions": [("due_date", "TEXT"), ("renewed", "INTEGER NOT NULL DEFAULT 0"),
                     ("renewed_days", "INTEGER NOT NULL DEFAULT 0"),
                     ("fine_amount", "INTEGER NOT NULL DEFAULT 0"),
                     ("fine_paid", "INTEGER NOT NULL DEFAULT 1"), ("last_reminder", "TEXT")],
}


def _columns(db, table):
    return {r["name"] for r in db.execute(f"PRAGMA table_info({table})")}


def _migrate(db, loan_days):
    for table, cols in MIGRATIONS.items():
        existing = _columns(db, table)
        for name, decl in cols:
            if name not in existing:
                db.execute(f"ALTER TABLE {table} ADD COLUMN {name} {decl}")
    # indexes on columns that old databases only get from the migration above
    db.execute("CREATE INDEX IF NOT EXISTS idx_tx_due ON transactions(status, due_date)")
    db.execute("CREATE INDEX IF NOT EXISTS idx_tx_issue ON transactions(issue_date)")
    now = datetime.now().isoformat(timespec="seconds")
    db.execute("UPDATE users SET created_at = ? WHERE created_at IS NULL", (now,))
    db.execute("UPDATE books SET created_at = ? WHERE created_at IS NULL", (now,))
    db.execute("UPDATE transactions SET due_date = date(issue_date, ?) WHERE due_date IS NULL",
               (f"+{loan_days} days",))


def init_db(app):
    """Create tables, upgrade old databases and seed first-run data."""
    conn = connect(app.config["DB_PATH"])
    try:
        conn.executescript(SCHEMA)
        _migrate(conn, app.config["LOAN_DAYS"])
        _seed_admin(conn, app.config)
        if app.config["SEED_DEMO"]:
            _seed_demo(conn, app.config)
    finally:
        conn.close()


# ─── Seed data ────────────────────────────────────────────────────────────────
def _now():
    return datetime.now().isoformat(timespec="seconds")


def _seed_admin(db, cfg):
    if db.execute("SELECT 1 FROM users WHERE role='admin' LIMIT 1").fetchone():
        return
    db.execute(
        "INSERT OR IGNORE INTO users (name,email,password,role,created_at) VALUES (?,?,?,?,?)",
        (cfg["DEFAULT_ADMIN_NAME"], cfg["DEFAULT_ADMIN_EMAIL"],
         generate_password_hash(cfg["DEFAULT_ADMIN_PASSWORD"]), "admin", _now()))


DEMO_BOOKS = [
    # title, author, category, isbn, publisher, year, copies, description
    ("Clean Code", "Robert C. Martin", "Programming", "9780132350884", "Prentice Hall", 2008, 3,
     "A handbook of agile software craftsmanship: how to write readable, maintainable code and how to turn bad code into good code."),
    ("The Pragmatic Programmer", "Andrew Hunt, David Thomas", "Programming", "9780135957059", "Addison-Wesley", 2019, 2,
     "Timeless advice on becoming a better developer, from personal responsibility to career development and architectural techniques."),
    ("Introduction to Algorithms", "Thomas H. Cormen", "Computer Science", "9780262033848", "MIT Press", 2009, 4,
     "The standard textbook on algorithms: sorting, graphs, dynamic programming and more, with rigorous analysis."),
    ("Python Crash Course", "Eric Matthes", "Programming", "9781593279288", "No Starch Press", 2019, 4,
     "A fast-paced, hands-on introduction to Python with three real projects: a game, a data visualization and a web app."),
    ("Automate the Boring Stuff with Python", "Al Sweigart", "Programming", "9781593279929", "No Starch Press", 2019, 2,
     "Practical programming for total beginners: automate everyday computer tasks with a few lines of Python."),
    ("Eloquent JavaScript", "Marijn Haverbeke", "Programming", "9781593279509", "No Starch Press", 2018, 2,
     "A modern introduction to JavaScript, programming and the wonders of the digital world."),
    ("Head First Design Patterns", "Eric Freeman", "Computer Science", "9780596007126", "O'Reilly", 2004, 2,
     "A brain-friendly guide to design patterns using visuals, puzzles and real-world examples."),
    ("Database System Concepts", "Abraham Silberschatz", "Computer Science", "9780078022159", "McGraw-Hill", 2019, 3,
     "A widely used textbook covering relational databases, SQL, transactions and storage."),
    ("Operating System Concepts", "Abraham Silberschatz", "Computer Science", "9781118063330", "Wiley", 2012, 3,
     "The classic 'dinosaur book' on processes, memory, file systems and security."),
    ("Computer Networking: A Top-Down Approach", "James Kurose", "Computer Science", "9780133594140", "Pearson", 2016, 2,
     "Learn networking starting from the application layer and moving down to the physical layer."),
    ("Discrete Mathematics and Its Applications", "Kenneth H. Rosen", "Mathematics", "9780073383095", "McGraw-Hill", 2011, 2,
     "A comprehensive introduction to logic, sets, graphs and combinatorics for computer science students."),
    ("Let Us C", "Yashavant Kanetkar", "Programming", "9788183331630", "BPB Publications", 2008, 5,
     "One of India's most popular books for learning the C language from scratch."),
    ("Wings of Fire", "A. P. J. Abdul Kalam", "Biography", "9788173711466", "Universities Press", 1999, 3,
     "The autobiography of Dr. A. P. J. Abdul Kalam, from a small town in Rameswaram to India's missile programme and presidency."),
    ("The Discovery of India", "Jawaharlal Nehru", "History", "9780143031031", "Penguin", 2004, 2,
     "Nehru's sweeping account of India's history, philosophy and culture, written in prison."),
    ("A Brief History of Time", "Stephen Hawking", "Science", "9780553380163", "Bantam", 1998, 2,
     "From the Big Bang to black holes: a landmark introduction to cosmology for general readers."),
    ("Sapiens: A Brief History of Humankind", "Yuval Noah Harari", "History", "9780062316097", "Harper", 2015, 3,
     "How Homo sapiens came to rule the world, from the Cognitive Revolution to the present."),
    ("Atomic Habits", "James Clear", "Self-Help", "9780735211292", "Avery", 2018, 4,
     "A practical framework for building good habits and breaking bad ones through tiny changes."),
    ("The Psychology of Money", "Morgan Housel", "Business", "9780857197689", "Harriman House", 2020, 2,
     "Timeless lessons on wealth, greed and happiness told through short stories."),
    ("Rich Dad Poor Dad", "Robert T. Kiyosaki", "Business", "9781612680194", "Plata Publishing", 2011, 3,
     "What the rich teach their kids about money that the poor and middle class do not."),
    ("Ikigai", "Héctor García, Francesc Miralles", "Self-Help", "9780143130727", "Penguin", 2017, 2,
     "The Japanese secret to a long and happy life."),
    ("The Alchemist", "Paulo Coelho", "Fiction", "9780062315007", "HarperOne", 2014, 3,
     "A shepherd boy's journey to Egypt in search of treasure becomes a story about following your dreams."),
    ("Malgudi Days", "R. K. Narayan", "Fiction", "9780143039655", "Penguin", 2006, 2,
     "Classic short stories set in the imaginary South Indian town of Malgudi."),
    ("Harry Potter and the Philosopher's Stone", "J. K. Rowling", "Fiction", "9780747532699", "Bloomsbury", 1997, 3,
     "A boy discovers he is a wizard and begins his first year at Hogwarts."),
    ("Shrimanyogi", "Ranjit Desai", "Marathi Literature", None, "Mehta Publishing House", 1968, 2,
     "Ranjit Desai's celebrated Marathi novel on the life of Chhatrapati Shivaji Maharaj."),
    ("Mrityunjay", "Shivaji Sawant", "Marathi Literature", None, "Continental Prakashan", 1967, 2,
     "A landmark Marathi novel that retells the Mahabharata through the eyes of Karna."),
    ("Batatyachi Chal", "P. L. Deshpande", "Marathi Literature", None, "Mauj Prakashan", 1958, 2,
     "A much-loved collection of humorous sketches of Mumbai's chawl life by Pu. La. Deshpande."),
]

DEMO_STUDENTS = [
    ("Demo Student", "student@example.com"),
    ("Sneha Deshmukh", "sneha@example.com"),
    ("Rohan Jadhav", "rohan@example.com"),
    ("Priya Shinde", "priya@example.com"),
    ("Omkar Kulkarni", "omkar@example.com"),
]

DEMO_REVIEWS = [
    "Really helpful for my semester exams.", "Clear explanations, easy to follow.",
    "A must read for every student.", "Good book but a little long.",
    "Loved it! Would borrow again.", "Excellent examples and exercises.",
]


def _seed_demo(db, cfg):
    """Fill an empty library with sample books, students, loans and reviews so the
    dashboard and charts look alive on first run. Only runs when there are no books."""
    if db.execute("SELECT COUNT(*) FROM books").fetchone()[0] > 0:
        return
    rnd = random.Random(42)
    now = _now()
    today = date.today()
    loan_days, fine = cfg["LOAN_DAYS"], cfg["FINE_PER_DAY"]

    for (title, author, cat, isbn, pub, year, copies, desc) in DEMO_BOOKS:
        cover = f"https://covers.openlibrary.org/b/isbn/{isbn}-L.jpg?default=false" if isbn else None
        db.execute(
            """INSERT INTO books (title,author,category,isbn,publisher,published_year,description,
                                  cover_url,total_copies,available_copies,created_at)
               VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
            (title, author, cat, isbn, pub, year, desc, cover, copies, copies, now))

    pw = generate_password_hash("Student@123")
    for name, email in DEMO_STUDENTS:
        db.execute("INSERT OR IGNORE INTO users (name,email,password,role,created_at) VALUES (?,?,?,?,?)",
                   (name, email, pw, "student", now))
    student_ids = [r["id"] for r in db.execute("SELECT id FROM users WHERE role='student' ORDER BY id")]
    book_ids = [r["id"] for r in db.execute("SELECT id FROM books ORDER BY id")]

    def add_loan(uid, bid, issued, returned=None):
        due = issued + timedelta(days=loan_days)
        if returned:
            late = max(0, (returned - due).days)
            db.execute(
                """INSERT INTO transactions (user_id,book_id,issue_date,due_date,return_date,return_reason,
                                             status,fine_amount,fine_paid)
                   VALUES (?,?,?,?,?,?,'returned',?,1)""",
                (uid, bid, issued.isoformat(), due.isoformat(), returned.isoformat(),
                 rnd.choice(["Completed reading", "No longer needed", "Returning before due date"]),
                 late * fine))
        else:
            db.execute(
                """INSERT INTO transactions (user_id,book_id,issue_date,due_date,status)
                   VALUES (?,?,?,?, 'issued')""",
                (uid, bid, issued.isoformat(), due.isoformat()))
            db.execute("UPDATE books SET available_copies = available_copies - 1 WHERE id = ?", (bid,))

    # ~5 months of returned history so the charts have a shape
    for _ in range(38):
        uid, bid = rnd.choice(student_ids), rnd.choice(book_ids)
        issued = today - timedelta(days=rnd.randint(20, 165))
        returned = issued + timedelta(days=rnd.randint(4, loan_days + 5))
        if returned >= today:
            returned = today - timedelta(days=1)
        add_loan(uid, bid, issued, returned)

    # A few active loans: one overdue, some due soon, some fine
    demo = student_ids[0]
    add_loan(demo, book_ids[0], today - timedelta(days=loan_days + 4))   # overdue by 4 days
    add_loan(demo, book_ids[3], today - timedelta(days=loan_days - 2))   # due in 2 days
    add_loan(student_ids[1], book_ids[2], today - timedelta(days=5))
    add_loan(student_ids[2], book_ids[15], today - timedelta(days=3))
    add_loan(student_ids[3], book_ids[16], today - timedelta(days=loan_days + 1))  # overdue
    add_loan(student_ids[4], book_ids[19], today - timedelta(days=2))

    # Reviews from people who borrowed the book
    borrowed = db.execute("SELECT DISTINCT user_id, book_id FROM transactions").fetchall()
    for row in rnd.sample(list(borrowed), min(22, len(borrowed))):
        db.execute("INSERT OR IGNORE INTO reviews (user_id,book_id,rating,comment,created_at) VALUES (?,?,?,?,?)",
                   (row["user_id"], row["book_id"], rnd.choice([3, 4, 4, 5, 5]),
                    rnd.choice(DEMO_REVIEWS), now))

    # Make sure available_copies never goes below zero for the seeded data
    db.execute("""UPDATE books SET available_copies = total_copies -
                  (SELECT COUNT(*) FROM transactions t WHERE t.book_id = books.id AND t.status = 'issued')""")
