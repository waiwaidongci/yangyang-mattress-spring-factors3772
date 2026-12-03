from uuid import uuid4

from psycopg.types.json import Jsonb


SUMMARY = (
    "id, run_id, supplier_id, created_by, request_key, groups, group_count, "
    "sheet_total, plan_status, created_at"
)


def insert(conn, run_id, supplier_id, actor_id, request_key, groups, plan_status):
    created = conn.execute(
        f"""INSERT INTO supplier_dispatches
        (id,run_id,supplier_id,created_by,request_key,groups,group_count,sheet_total,plan_status)
        VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)
        ON CONFLICT(supplier_id,request_key) DO NOTHING RETURNING {SUMMARY}""",
        (uuid4(), run_id, supplier_id, actor_id, request_key, Jsonb(groups),
         len(groups), sum(group["sheet_count"] for group in groups), plan_status),
    ).fetchone()
    if created:
        return created, True
    return conn.execute(
        f"SELECT {SUMMARY} FROM supplier_dispatches WHERE supplier_id=%s AND request_key=%s",
        (supplier_id, request_key),
    ).fetchone(), False


def by_request_key(conn, supplier_id, request_key):
    return conn.execute(
        f"SELECT {SUMMARY} FROM supplier_dispatches WHERE supplier_id=%s AND request_key=%s",
        (supplier_id, request_key),
    ).fetchone()


def ledger_for_report(conn, run_id, supplier_id):
    """All sends of one report to one supplier, in posting (entry) order."""
    return conn.execute(
        f"""SELECT {SUMMARY} FROM supplier_dispatches
        WHERE run_id=%s AND supplier_id=%s ORDER BY created_at, id""", (run_id, supplier_id),
    ).fetchall()


def retrieve(conn, dispatch_id):
    return conn.execute(
        f"SELECT {SUMMARY} FROM supplier_dispatches WHERE id=%s", (dispatch_id,),
    ).fetchone()
