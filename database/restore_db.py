"""
DS Capstone: restore a backup into a database

RUN
    .venv/bin/python db/restore_db.py --target test --from backups/capstone_2026-11-09 --recreate

Every file is checksummed against manifest.json BEFORE anything is loaded, so a
corrupt or half-copied backup is refused rather than half-restored.

NULL handling mirrors backup_db.py: the two characters \\N mean NULL and nothing
else does, so an empty field restores as an empty string, not as NULL.

--target is read from .env like every other script here, and it REFUSES to
restore over the production database unless --i-mean-it is passed as well. The
point of a restore drill is to prove the backup works, not to risk the thing it
is backing up.
"""
import argparse
import csv
import gzip
import hashlib
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import dbconfig

NULL = "\\N"
PROTECTED = {"capstone"}
BATCH = 5_000


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def verify(src, manifest):
    """Check every checksum before touching the target."""
    print("verifying the backup before loading anything")
    bad = []
    if sha256(src / "schema.sql") != manifest["schema_sha256"]:
        bad.append("schema.sql")
    for t, e in manifest["tables"].items():
        p = src / e["file"]
        if not p.exists():
            bad.append(f"{e['file']} (missing)")
        elif sha256(p) != e["sha256"]:
            bad.append(f"{e['file']} (checksum)")
    if bad:
        raise SystemExit("backup is not intact, refusing to restore:\n  "
                         + "\n  ".join(bad))
    print(f"   schema.sql and {len(manifest['tables'])} data files all match their checksums")


def run_schema(conn, src):
    stmts = dbconfig.statements((src / "schema.sql").read_text())
    made = {"table": 0, "view": 0, "fk": 0, "other": 0}
    with conn.cursor() as cur:
        for st in stmts:
            u = st.upper().lstrip()
            cur.execute(st)
            if u.startswith("CREATE TABLE"):
                made["table"] += 1
            elif u.startswith("CREATE ALGORITHM") or u.startswith("CREATE VIEW"):
                made["view"] += 1          # DROP VIEW must not count here
            elif u.startswith("ALTER TABLE"):
                made["fk"] += 1
            else:
                made["other"] += 1
    conn.commit()
    print(f"schema applied: {made['table']} tables, {made['view']} views, "
          f"{made['fk']} foreign keys")


def load_table(link, src, table, entry):
    """Stream one gzipped CSV in, committing each batch through the reconnecting
    link so a dropped socket costs one batch and not the whole restore."""
    path = src / entry["file"]
    with gzip.open(path, "rt", newline="", encoding="utf-8") as fh:
        r = csv.reader(fh)
        cols = next(r)
        sql = (f"INSERT INTO `{table}` ({', '.join('`' + c + '`' for c in cols)}) "
               f"VALUES ({', '.join(['%s'] * len(cols))})")
        n = 0
        buf = []
        for row in r:
            buf.append(tuple(None if v == NULL else v for v in row))
            if len(buf) >= BATCH:
                n += link.batch(sql, buf, label=f"{table} near row {n:,}")
                buf = []
        if buf:
            n += link.batch(sql, buf, label=table)
    return n


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--target", required=True, help="name in .env: test, local, ...")
    ap.add_argument("--from", dest="src", required=True, help="a backups/<db>_<date> directory")
    ap.add_argument("--recreate", action="store_true",
                    help="required: the target's tables and views are replaced")
    ap.add_argument("--i-mean-it", action="store_true",
                    help="allow restoring over a protected database")
    args = ap.parse_args()

    # Check the destination and the flags FIRST. Everything after this reads
    # files or the network, and there is no point doing any of it if the restore
    # is pointed somewhere it must not go.
    env = dbconfig.load_env()
    target_db = dbconfig.settings(args.target, env)["database"]
    if target_db in PROTECTED and not args.i_mean_it:
        raise SystemExit(
            f"--target {args.target} points at `{target_db}`, which is protected.\n"
            f"A restore drill belongs in a scratch database. Pass --i-mean-it only if "
            f"you really intend to overwrite production.")
    if not args.recreate:
        raise SystemExit("--recreate is required: a restore replaces the target's objects")

    src = Path(args.src).resolve()
    mpath = src / "manifest.json"
    if not mpath.exists():
        raise SystemExit(f"no manifest.json in {src} -- is that a backup directory?")
    manifest = json.loads(mpath.read_text())
    print(f"backup: {manifest['database']} taken {manifest['taken']}")
    print(f"        {manifest['total_rows']:,} rows, "
          f"{manifest['total_bytes']/1048576:,.1f} MB, "
          f"commit {str(manifest['source']['commit'])[:8]}")

    verify(src, manifest)
    link = dbconfig.Reconnecting(args.target, env)
    conn = link.conn
    print(f"restoring into `{target_db}`\n")
    run_schema(conn, src)

    # Hold foreign key checks OFF across the whole data load. The tables are
    # loaded in the manifest's (alphabetical) order, so a child lands before its
    # parent -- board_year before firm -- and every FK would fire. mysqldump
    # does the same thing for the same reason. Integrity is not taken on trust:
    # the checks go back on afterwards and validate_db.py re-proves it with 13
    # explicit anti-joins.
    # FOREIGN_KEY_CHECKS is per session, so it is re-applied after every
    # reconnect, not just here.
    link.execute("SET FOREIGN_KEY_CHECKS = 0")
    link.on_reconnect = "SET FOREIGN_KEY_CHECKS = 0"
    print("   (foreign key checks off for the load; re-enabled and re-proved after)\n")

    total = 0
    try:
        for t, e in manifest["tables"].items():
            n = load_table(link, src, t, e)
            ok = "ok" if n == e["rows"] else f"MISMATCH expected {e['rows']:,}"
            print(f"   {t:20s} {n:>10,} rows  {ok}")
            if n != e["rows"]:
                raise SystemExit(f"{t}: loaded {n} rows, manifest says {e['rows']}")
            total += n
    finally:
        # must never mask the real failure: a dead socket here would otherwise
        # replace "lost connection" with a bare InterfaceError, which is what
        # happened on the first attempt.
        try:
            link.execute("SET FOREIGN_KEY_CHECKS = 1")
        except Exception as e:
            print(f"   note: could not re-enable foreign key checks ({e}); "
                  f"the session is ending anyway")

    print(f"\nrestored {total:,} rows into `{target_db}`")
    print(f"now run: .venv/bin/python db/validate_db.py --target {args.target}")
    link.close()


if __name__ == "__main__":
    main()
