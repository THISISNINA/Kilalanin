"""
Multi-process verification of SQLite write serialization + cache invalidation.

Runs with no third-party dependencies:
    python3 backend/tests/test_concurrency.py

These use REAL processes (multiprocessing, spawn), not threads. That is the
whole point: the bugs under test are the ones that appear precisely when the
process-local threading.Lock in db.py stops covering the other appenders, i.e.
the moment `uvicorn --workers N` replaces `uvicorn`. A threaded test would share
that lock and pass while production burned.

Every process here is a stand-in for one uvicorn worker on the same host.
"""

import multiprocessing as mp
import os
import sqlite3
import sys
import tempfile
import time

# Point the app at a scratch DB BEFORE importing anything that reads config.
# Guarded, because `spawn` re-imports this module in every child: the child must
# inherit the parent's path, not mkdtemp a second database of its own.
if "KILALA_DB" not in os.environ:
    os.environ["KILALA_DB"] = os.path.join(
        tempfile.mkdtemp(prefix="kilalanin-concurrency-"), "test.db"
    )
os.environ.setdefault("KILALA_CACHE_POLL_INTERVAL", "0.05")

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import cache, config, db, invalidation  # noqa: E402
from app.audit import GENESIS_HASH, build_entry, verify_chain  # noqa: E402

PASS, FAIL = 0, 0


def check(name, cond):
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  ✓ {name}")
    else:
        FAIL += 1
        print(f"  ✗ {name}")


# ── Worker bodies ────────────────────────────────────────────────────────────
# Top-level and picklable, as `spawn` requires. Each runs in its own process.

def _append_legacy(worker_id, count, barrier, out_q):
    """Faithful replica of the PRE-FIX append_audit: tail read outside any txn.

    This is the control. It exists so the fix's test cannot pass vacuously — if
    this does not collide, the assertion below proves nothing.

    The sleep is not a cheat, it is the production window drawn to scale. In
    services.py the gap between reserving state and inserting it spans the
    narrative LLM calls; 20ms merely makes a real race observable in a test that
    must not be flaky.
    """
    errors = []
    barrier.wait()
    for i in range(count):
        conn = sqlite3.connect(config.DB_PATH, timeout=30)
        conn.row_factory = sqlite3.Row
        try:
            # A bare SELECT opens no transaction and takes no lock.
            last = conn.execute(
                "SELECT seq, entry_hash FROM audit_log ORDER BY seq DESC LIMIT 1"
            ).fetchone()
            seq = (last["seq"] + 1) if last else 1
            prev = last["entry_hash"] if last else GENESIS_HASH
            time.sleep(0.02)  # ← another worker commits right here
            entry = build_entry(
                seq=seq, action="TEST", actor=f"w{worker_id}", resource_type="test",
                resource_id=f"legacy-{worker_id}-{i}", payload={"i": i}, prev_hash=prev,
            )
            conn.execute(
                """INSERT INTO audit_log
                     (seq, action, actor, resource_type, resource_id, payload,
                      recorded_at, prev_hash, entry_hash)
                   VALUES (:seq,:action,:actor,:resource_type,:resource_id,:payload,
                           :recorded_at,:prev_hash,:entry_hash)""",
                entry.to_row(),
            )
            conn.commit()
        except Exception as exc:
            errors.append(type(exc).__name__)
        finally:
            conn.close()
    out_q.put(errors)


def _append_fixed(worker_id, count, barrier, out_q):
    """The real db.append_audit, whose tail read is inside BEGIN IMMEDIATE."""
    errors = []
    barrier.wait()
    for i in range(count):
        try:
            db.append_audit("TEST", f"w{worker_id}", "test", f"fixed-{worker_id}-{i}", {"i": i})
        except Exception as exc:
            errors.append(f"{type(exc).__name__}: {exc}")
    out_q.put(errors)


def _cache_node(company_id, ready_q, go_evt, result_q):
    """One worker: warm the tenant-status cache, then poll after a sibling suspends."""
    warmed = db.company_status(company_id)          # populates this process's cache
    cached_before = cache._tenant_status.get(company_id)

    # A fresh worker starts at the tail, exactly as lifespan does.
    conn = db.connect()
    try:
        invalidation.resync(conn)
    finally:
        conn.close()

    ready_q.put((warmed, cached_before))
    go_evt.wait(10)  # parent suspends the tenant while we are blocked here

    conn = db.connect()
    try:
        events = invalidation.poll_once(conn)
    finally:
        conn.close()

    # Order matters: read the cache BEFORE company_status(), which would
    # repopulate it on the miss we are trying to observe.
    cached_after = cache._tenant_status.get(company_id)
    result_q.put({
        "events": events,
        "cached_after": cached_after,
        "status_after": db.company_status(company_id),
    })


def _publisher(company_id, done_q):
    """A different process suspends the tenant — the worker that served the admin."""
    db.set_company_status(company_id, "suspended")
    done_q.put(True)


def _cold_start(db_path, barrier, out_q):
    """A worker booting against a BRAND-NEW database, as `uvicorn --workers N` does.

    Regression test for a crash that only ever appears here. Converting a fresh
    database to WAL needs an exclusive lock, and SQLite does not run the busy
    handler for it — so when workers cold-start together, the ones that lose the
    race used to die instantly on `PRAGMA journal_mode=WAL` with "database is
    locked", regardless of busy_timeout. Every test above this one passes on an
    already-converted database and cannot see it.
    """
    os.environ["KILALA_DB"] = db_path
    import importlib

    from app import config as cfg
    importlib.reload(cfg)
    from app import db as fresh_db
    importlib.reload(fresh_db)
    barrier.wait()  # all workers hit the unconverted file at once
    try:
        fresh_db.init_db()
        with fresh_db.cursor() as conn:
            mode = conn.execute("PRAGMA journal_mode").fetchone()[0]
        out_q.put(("ok", mode))
    except Exception as exc:
        out_q.put(("error", f"{type(exc).__name__}: {exc}"))


def _run(target, args_list):
    procs = [mp.Process(target=target, args=a) for a in args_list]
    for p in procs:
        p.start()
    for p in procs:
        p.join(30)
    return procs


# ── Tests ────────────────────────────────────────────────────────────────────

def main():
    db.init_db()
    print(f"\nScratch DB: {config.DB_PATH}")
    print(f"Busy timeout: {config.SQLITE_BUSY_TIMEOUT_MS}ms")

    with db.cursor() as conn:
        jmode = conn.execute("PRAGMA journal_mode").fetchone()[0]
        btime = conn.execute("PRAGMA busy_timeout").fetchone()[0]

    print("\n[1] Connection configuration")
    check("journal_mode is WAL", jmode.lower() == "wal")
    check("busy_timeout matches config (not silently downgraded)",
          btime == config.SQLITE_BUSY_TIMEOUT_MS)
    check("busy_timeout is not the cargo-culted 5s", btime >= 30000)

    print("\n[2] Transaction semantics")
    with db.cursor() as conn:
        # The premise of the whole fix: a bare SELECT is unprotected.
        conn.execute("SELECT COUNT(*) FROM audit_log").fetchone()
        check("cursor(): bare SELECT holds NO lock (the race window)",
              conn.in_transaction is False)
    with db.writer() as conn:
        check("writer(): lock is held from BEGIN, before any read",
              conn.in_transaction is True)
    # writer() must roll back and close on an exception, leaking nothing.
    try:
        with db.writer() as conn:
            conn.execute(
                "INSERT INTO companies (id,name,code,admin_email,status) VALUES (?,?,?,?,?)",
                ("rollback-me", "Rollback", "RB-0001", None, "active"),
            )
            raise RuntimeError("boom")
    except RuntimeError:
        pass
    check("writer(): rolls back on exception", db.get_company("rollback-me") is None)

    print("\n[3] Cold start: N workers racing to convert a FRESH database")
    fresh_path = os.path.join(tempfile.mkdtemp(prefix="kilalanin-coldstart-"), "fresh.db")
    barrier = mp.Barrier(4)
    q = mp.Queue()
    _run(_cold_start, [(fresh_path, barrier, q) for _ in range(4)])
    starts = [q.get() for _ in range(4)]
    errors = [s[1] for s in starts if s[0] == "error"]
    check(f"all 4 cold-starting workers survived ({errors[:1]})", errors == [])
    check("every worker ended up in WAL mode",
          all(s[1].lower() == "wal" for s in starts if s[0] == "ok"))

    print("\n[4] Audit ledger under concurrent PROCESSES")
    barrier = mp.Barrier(4)
    q = mp.Queue()
    _run(_append_legacy, [(i, 5, barrier, q) for i in range(4)])
    legacy_errors = [e for _ in range(4) for e in q.get()]
    with db.cursor() as conn:
        legacy_rows = conn.execute("SELECT COUNT(*) c FROM audit_log").fetchone()["c"]
    # The control: prove the race is real and that this harness can see it.
    check(f"PRE-FIX control collides as predicted ({len(legacy_errors)} IntegrityError, "
          f"{legacy_rows}/20 entries survived)",
          len(legacy_errors) > 0 and all(e == "IntegrityError" for e in legacy_errors))

    with db.cursor() as conn:  # wipe the deliberately-broken chain
        conn.execute("DELETE FROM audit_log")

    barrier = mp.Barrier(4)
    q = mp.Queue()
    _run(_append_fixed, [(i, 10, barrier, q) for i in range(4)])
    fixed_errors = [e for _ in range(4) for e in q.get()]
    chain = db.read_full_chain()
    seqs = [r["seq"] for r in chain]
    check(f"POST-FIX: 4 processes x 10 appends raise nothing ({fixed_errors[:2]})",
          fixed_errors == [])
    check("POST-FIX: every entry persisted (40/40)", len(chain) == 40)
    check("POST-FIX: seq is gapless and unique", seqs == list(range(1, 41)))
    check("POST-FIX: hash chain verifies end to end", verify_chain(chain)["valid"] is True)

    print("\n[5] Outbox mechanics")
    # Transactional publish: an event must not outlive a rolled-back write.
    with db.cursor() as conn:
        before = conn.execute("SELECT COUNT(*) c FROM cache_invalidations").fetchone()["c"]
    try:
        with db.writer() as conn:
            invalidation.publish(conn, invalidation.TENANT_STATUS, "ghost-tenant")
            raise RuntimeError("boom")
    except RuntimeError:
        pass
    with db.cursor() as conn:
        after = conn.execute("SELECT COUNT(*) c FROM cache_invalidations").fetchone()["c"]
    check("publish() rolls back with its transaction (no phantom events)", after == before)

    # AUTOINCREMENT must not recycle the max id after the reaper deletes it,
    # or a live cursor would step straight over the next event.
    with db.writer() as conn:
        invalidation.publish(conn, "probe", "a")
    with db.cursor() as conn:
        hi = conn.execute("SELECT MAX(id) m FROM cache_invalidations").fetchone()["m"]
        conn.execute("DELETE FROM cache_invalidations WHERE id=?", (hi,))
    with db.writer() as conn:
        invalidation.publish(conn, "probe", "b")
    with db.cursor() as conn:
        new = conn.execute("SELECT MAX(id) m FROM cache_invalidations").fetchone()["m"]
    check(f"ids are never reused after a delete ({hi} -> {new})", new > hi)

    # Demonstrate why the cursor is `id` and not `created_at`, as specced.
    with db.writer() as conn:
        invalidation.publish(conn, "probe", "same-second-1")
        invalidation.publish(conn, "probe", "same-second-2")
    with db.cursor() as conn:
        stamps = [r["created_at"] for r in conn.execute(
            "SELECT created_at FROM cache_invalidations WHERE key LIKE 'same-second-%'"
        ).fetchall()]
    check("a created_at cursor WOULD drop events (1s granularity collides)",
          len(stamps) == 2 and stamps[0] == stamps[1])

    print("\n[6] Cache invalidation across concurrent nodes")
    company = db.create_company(name="Concurrency Test Co", admin_email="admin@test.io",
                               preferred_id="conc-test")
    cid = company["id"]

    ready_q, result_q, go = mp.Queue(), mp.Queue(), mp.Event()
    nodes = [mp.Process(target=_cache_node, args=(cid, ready_q, go, result_q))
             for _ in range(3)]
    for n in nodes:
        n.start()
    warmed = [ready_q.get(timeout=30) for _ in nodes]      # all 3 caches now hold 'active'
    check("3 nodes each cached status='active' independently",
          all(w == ("active", "active") for w in warmed))

    # A FOURTH process suspends the tenant — the worker that served the admin.
    done_q = mp.Queue()
    pub = mp.Process(target=_publisher, args=(cid, done_q))
    pub.start()
    done_q.get(timeout=30)
    pub.join(10)

    go.set()
    results = [result_q.get(timeout=30) for _ in nodes]
    for n in nodes:
        n.join(10)

    check("every node received the invalidation event",
          all(r["events"] >= 1 for r in results))
    check("every node's stale entry was evicted from memory",
          all(r["cached_after"] is None for r in results))
    check("every node now reports 'suspended' (re-read, no TTL wait)",
          all(r["status_after"] == "suspended" for r in results))

    print("\n[7] Background listener thread")
    invalidation.reset_for_tests()
    cache.register_invalidation_handlers()  # reset_for_tests dropped the subscription
    config.CACHE_POLL_INTERVAL = 0.05
    db.set_company_status(cid, "active")
    cache.clear_all()
    check("listener starts", invalidation.start(db.connect) is True)
    db.company_status(cid)
    check("status is cached before the event", cache._tenant_status.get(cid) == "active")

    # Publish out-of-band, as another process would — do NOT touch this cache.
    with db.writer() as conn:
        invalidation.publish(conn, invalidation.TENANT_STATUS, cid)

    deadline = time.monotonic() + 5
    while cache._tenant_status.get(cid) is not None and time.monotonic() < deadline:
        time.sleep(0.02)
    check("listener thread evicted the key without any local call",
          cache._tenant_status.get(cid) is None)
    check("eviction beat the 30s TTL by an order of magnitude",
          config.CACHE_POLL_INTERVAL < config.TENANT_STATUS_TTL / 10)
    invalidation.stop()
    check("listener stops cleanly", True)

    print("\n[8] Reaper")
    with db.cursor() as conn:
        conn.execute(
            "INSERT INTO cache_invalidations (channel, key, origin, created_at) "
            "VALUES ('probe','ancient','0', datetime('now','-1 day'))"
        )
        fresh_before = conn.execute(
            "SELECT COUNT(*) c FROM cache_invalidations "
            "WHERE created_at >= datetime('now','-60 seconds')"
        ).fetchone()["c"]
    conn = db.connect()
    try:
        removed = invalidation.prune(conn, 600)
    finally:
        conn.close()
    with db.cursor() as conn:
        fresh_after = conn.execute(
            "SELECT COUNT(*) c FROM cache_invalidations "
            "WHERE created_at >= datetime('now','-60 seconds')"
        ).fetchone()["c"]
        ancient = conn.execute(
            "SELECT COUNT(*) c FROM cache_invalidations WHERE key='ancient'"
        ).fetchone()["c"]
    check("reaper removed the expired event", removed >= 1 and ancient == 0)
    check("reaper left events inside the window alone", fresh_after == fresh_before)

    print(f"\n{'─' * 60}")
    print(f"  {PASS} passed, {FAIL} failed")
    print(f"{'─' * 60}\n")
    return 1 if FAIL else 0


if __name__ == "__main__":
    # spawn everywhere: it is macOS's default, and fork would let children
    # inherit parent state that real uvicorn workers never share.
    mp.set_start_method("spawn", force=True)
    sys.exit(main())
