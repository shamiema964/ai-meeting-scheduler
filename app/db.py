import sqlite3
from contextlib import contextmanager
from . import config


@contextmanager
def conn():
    c = sqlite3.connect(config.DB_PATH)
    c.row_factory = sqlite3.Row
    try:
        yield c
        c.commit()
    finally:
        c.close()


def init():
    with conn() as c:
        c.executescript(
            """
            CREATE TABLE IF NOT EXISTS users(
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                email TEXT UNIQUE NOT NULL,
                name TEXT NOT NULL,
                balance_usd REAL NOT NULL DEFAULT 0,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP
            );
            CREATE TABLE IF NOT EXISTS usage(
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                input_tokens INTEGER NOT NULL,
                output_tokens INTEGER NOT NULL,
                provider_cost REAL NOT NULL,
                charge REAL NOT NULL,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP
            );
            CREATE TABLE IF NOT EXISTS bookings(
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                event_id TEXT,
                start TEXT,
                end TEXT,
                attendee_email TEXT,
                purpose TEXT,
                link TEXT,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP
            );
            """
        )
        # migration: add status column to old databases
        cols = [r["name"] for r in c.execute("PRAGMA table_info(bookings)").fetchall()]
        if "status" not in cols:
            c.execute("ALTER TABLE bookings ADD COLUMN status TEXT DEFAULT 'active'")


def get_user(email: str):
    with conn() as c:
        row = c.execute("SELECT * FROM users WHERE email=?", (email.lower().strip(),)).fetchone()
        return dict(row) if row else None


def create_user(email: str, name: str, credit: float):
    email = email.lower().strip()
    with conn() as c:
        c.execute(
            "INSERT OR IGNORE INTO users(email,name,balance_usd) VALUES(?,?,?)",
            (email, name.strip(), credit),
        )
    return get_user(email)


def save_booking(user_id, event):
    with conn() as c:
        c.execute(
            "INSERT INTO bookings(user_id,event_id,start,end,attendee_email,purpose,link,status) "
            "VALUES(?,?,?,?,?,?,?,'active')",
            (
                user_id,
                event.get("event_id"),
                event.get("start"),
                event.get("end"),
                event.get("attendee_email"),
                event.get("purpose"),
                event.get("link"),
            ),
        )


def list_bookings(user_id):
    with conn() as c:
        rows = c.execute(
            "SELECT * FROM bookings WHERE user_id=? ORDER BY id DESC LIMIT 20", (user_id,)
        ).fetchall()
        return [dict(r) for r in rows]


def list_active_bookings(user_id):
    with conn() as c:
        rows = c.execute(
            "SELECT * FROM bookings WHERE user_id=? AND COALESCE(status,'active')='active' ORDER BY start",
            (user_id,),
        ).fetchall()
        return [dict(r) for r in rows]


def get_booking(user_id, booking_id):
    """Only returns the booking if it belongs to this user and is still active."""
    with conn() as c:
        row = c.execute(
            "SELECT * FROM bookings WHERE id=? AND user_id=? AND COALESCE(status,'active')='active'",
            (booking_id, user_id),
        ).fetchone()
        return dict(row) if row else None


def update_booking_time(booking_id, start, end):
    with conn() as c:
        c.execute("UPDATE bookings SET start=?, end=? WHERE id=?", (start, end, booking_id))


def mark_cancelled(booking_id):
    with conn() as c:
        c.execute("UPDATE bookings SET status='cancelled' WHERE id=?", (booking_id,))