from uuid import uuid4


SUMMARY = "id, code, name, active, created_at"


def insert(conn, code, name):
    created = conn.execute(
        f"INSERT INTO suppliers(id,code,name) VALUES (%s,%s,%s) "
        f"ON CONFLICT(code) DO NOTHING RETURNING {SUMMARY}",
        (uuid4(), code, name),
    ).fetchone()
    if created:
        return created, True
    return conn.execute(f"SELECT {SUMMARY} FROM suppliers WHERE code=%s", (code,)).fetchone(), False


def by_id(conn, supplier_id):
    return conn.execute(f"SELECT {SUMMARY} FROM suppliers WHERE id=%s", (supplier_id,)).fetchone()


def by_code(conn, code):
    return conn.execute(f"SELECT {SUMMARY} FROM suppliers WHERE code=%s", (code,)).fetchone()


def latest(conn, limit, offset):
    return conn.execute(
        f"SELECT {SUMMARY} FROM suppliers WHERE active ORDER BY created_at DESC, id DESC "
        "LIMIT %s OFFSET %s", (limit, offset),
    ).fetchall()
