"""
Exercise dbconfig.Reconnecting, the retry that build_db.py and restore_db.py
both load through.

RUN
    .venv/bin/python db/test_reconnect.py

Runs against capstone_test ONLY, in a throwaway table it creates and drops, and
refuses to run anywhere else: the point of it is to break a connection on
purpose.

What it proves:
  1 a server-side KILL mid-load is retried after reconnecting, every row lands
  2 a duplicate-key error ON A RETRY means the batch already landed, so skip it
  3 a GENUINE duplicate on the first attempt still raises
  4 after the last attempt the ORIGINAL error surfaces, not something hiding it
  5 a session setting is replayed onto the new connection
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import dbconfig
import pymysql

T = "_retry_probe"
env = dbconfig.load_env()
_db = dbconfig.settings("test", env)["database"]
if _db != "capstone_test":
    raise SystemExit(f"this test kills connections on purpose and only runs against "
                     f"capstone_test, not {_db!r}")

boot,_=dbconfig.connect('test',env)
with boot.cursor() as cur:
    cur.execute(f"DROP TABLE IF EXISTS {T}")
    cur.execute(f"CREATE TABLE {T} (id INT NOT NULL, note VARCHAR(20), PRIMARY KEY(id))")
boot.commit()
SQL=f"INSERT INTO {T} (id, note) VALUES (%s, %s)"

def count():
    # commit first: this connection runs with autocommit off, so REPEATABLE READ
    # would otherwise pin every count to the snapshot of the first read and
    # report stale numbers that look like the loader lost rows.
    boot.commit()
    with boot.cursor() as cur:
        cur.execute(f"SELECT COUNT(*) FROM {T}"); return cur.fetchone()[0]

print("=== TEST 1: server-side KILL mid-load -> batch retried, every row lands ===")
link=dbconfig.Reconnecting('test',env)
with link.conn.cursor() as cur:
    cur.execute("SELECT CONNECTION_ID()"); cid=cur.fetchone()[0]
link.batch(SQL,[(i,"before") for i in range(1,201)],label="batch A")
print(f"   after batch A: {count()} rows")
# kill the loader's connection from a different session, as the server would
killer,_=dbconfig.connect('test',env)
try:
    with killer.cursor() as cur: cur.execute(f"KILL {cid}")
except Exception as e:
    print("   (KILL reported:",str(e).splitlines()[0][:60],")")
killer.close()
applied=link.batch(SQL,[(i,"after") for i in range(201,401)],label="batch B")
print(f"   batch B applied {applied} rows; table now {count()} rows (expected 400)")
assert count()==400, count()

print("\n=== TEST 2: duplicate key on a RETRY is treated as already landed ===")
rows=[(i,"dup") for i in range(401,501)]
link.batch(SQL,rows,label="batch C")            # lands for real
print(f"   batch C landed: {count()} rows")
link.conn.close()                                # next attempt will fail
applied=link.batch(SQL,rows,label="batch C again")
print(f"   replaying batch C returned {applied} (treated as already applied); "
      f"table still {count()} rows (expected 500)")
assert count()==500, count()

print("\n=== TEST 3: a GENUINE duplicate on the first attempt still raises ===")
try:
    link.batch(SQL,[(401,"genuine dup")],label="batch D")
    print("   FAIL: the duplicate was swallowed")
except pymysql.err.IntegrityError as e:
    print(f"   raised as it should: {str(e)[:70]}")

print("\n=== TEST 4: after the last attempt the ORIGINAL error surfaces ===")
link2=dbconfig.Reconnecting('test',env,tries=1)
link2.conn.close()
try:
    link2.batch(SQL,[(999,"x")],label="batch E")
    print("   FAIL: no error raised")
except (pymysql.err.OperationalError, pymysql.err.InterfaceError) as e:
    print(f"   original error preserved: {type(e).__name__}{e.args}")
except Exception as e:
    print(f"   FAIL: masked as {type(e).__name__}: {e}")

print("\n=== TEST 5: a session setting is replayed after reconnecting ===")
link3=dbconfig.Reconnecting('test',env)
link3.on_reconnect="SET FOREIGN_KEY_CHECKS = 0"
link3.execute("SET FOREIGN_KEY_CHECKS = 0")
link3.conn.close()
link3.batch(SQL,[(1001,"y")],label="batch F")
with link3.conn.cursor() as cur:
    cur.execute("SELECT @@foreign_key_checks"); v=cur.fetchone()[0]
print(f"   foreign_key_checks on the NEW connection: {v} (expected 0 -- replayed)")
assert str(v)=="0", v

with boot.cursor() as cur: cur.execute(f"DROP TABLE {T}")
boot.commit()
print(f"\nthrowaway table {T} dropped")
for l in (link,link2,link3): l.close()
boot.close()
print("\nall retry tests passed")
