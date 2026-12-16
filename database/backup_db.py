"""
DS Capstone: back up a loaded database to local files

RUN
    .venv/bin/python db/backup_db.py --target cloud

WHY PYTHON AND NOT mysqldump OR DUMPLING
    Neither is installed, and neither can be installed cheaply here: Homebrew
    has no Monterey bottle for mysql-client (same wall as MySQL 8), and TiDB
    Dumpling means downloading a Go binary. pymysql, gzip and the stdlib csv
    module are already present and already carry this project's connection
    handling, so the backup needs no new software at all.

WHAT IT WRITES  backups/<database>_<date>/
    schema.sql          every CREATE TABLE and CREATE VIEW, then the foreign
                        keys as ALTER statements
    data/<table>.csv.gz one gzipped CSV per table
    manifest.json       row counts, SHA-256 per file, the git commit, the
                        server version, and the exact restore command

NULL vs EMPTY STRING
    A plain CSV cannot tell NULL from '', and this database has columns where
    the difference matters -- delete_flag, the junk dates that must arrive NULL,
    the 33 injury rows with no inspection. So NULL is written as the two
    characters \\N and every other value is written literally. Before relying on
    that, the export CHECKS that no real string value is itself \\N and aborts
    if one ever is. The restore reads with that sentinel and nothing else, so ''
    stays '' and only \\N becomes NULL.

The database is only read. Nothing is written to it.
"""
import argparse
import csv
import gzip
import hashlib
import json
import re
import subprocess
import sys
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import dbconfig

ROOT = dbconfig.ROOT
NULL = "\\N"
CHUNK = 50_000

# views must be created after the views they read
VIEW_ORDER = ["v_osha_firm_year", "v_osha_firm_year_high", "v_osha_firm_year_high_medium",
              "v_match_accuracy", "v_benchmark", "v_firm_profile"]


def git_commit():
    try:
        out = subprocess.run(["git", "rev-parse", "HEAD"], cwd=ROOT,
                             capture_output=True, text=True, timeout=10)
        sha = out.stdout.strip()
        dirty = subprocess.run(["git", "status", "--porcelain"], cwd=ROOT,
                               capture_output=True, text=True, timeout=10).stdout.strip()
        return {"commit": sha, "clean_tree": not dirty}
    except Exception:
        return {"commit": None, "clean_tree": None}


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def cell(v, table, col):
    """One CSV field. NULL becomes the sentinel; everything else is literal."""
    if v is None:
        return NULL
    if isinstance(v, (datetime, date)):
        return v.strftime("%Y-%m-%d")
    if isinstance(v, Decimal):
        return str(v)
    s = str(v)
    if s == NULL:
        raise SystemExit(
            f"{table}.{col} contains the literal {NULL!r}, which this export uses "
            f"to mean NULL. Change the sentinel before backing up.")
    return s


def dump_schema(conn, db, tables, views, out):
    """CREATE statements, with the two things that stop a restore removed:
    inline foreign keys (which force a creation order) and the schema
    qualification and DEFINER that views carry (which would point a restored
    view back at the database it came from)."""
    parts = [f"-- {db} schema, captured {datetime.now():%Y-%m-%d %H:%M}",
             "-- Foreign keys are at the end so the tables can be created in any order.",
             "-- NOTE: this file re-enables FOREIGN_KEY_CHECKS on its last line, which is",
             "-- right for creating the schema and wrong for the bulk load that follows.",
             "-- restore_db.py turns them off again around the data and back on after;",
             "-- if you load by hand, do the same or load parents before children.",
             "SET FOREIGN_KEY_CHECKS = 0;", ""]
    alters = []
    with conn.cursor() as cur:
        for t in tables:
            cur.execute(f"SHOW CREATE TABLE `{t}`")
            ddl = cur.fetchone()[1]
            # pull the FK constraints out into ALTERs
            fks = re.findall(r"^\s*CONSTRAINT\s+`[^`]+`\s+FOREIGN KEY[^,]*?\)(?:\s*,)?$",
                             ddl, re.M)
            for fk in fks:
                clean = fk.strip().rstrip(",").strip()
                alters.append(f"ALTER TABLE `{t}` ADD {clean};")
            ddl = re.sub(r",?\n\s*CONSTRAINT\s+`[^`]+`\s+FOREIGN KEY[^\n]*?(?=\n)", "", ddl)
            parts += [f"DROP TABLE IF EXISTS `{t}`;", ddl.rstrip().rstrip(",") + ";", ""]
        for v in views:
            cur.execute(f"SHOW CREATE VIEW `{v}`")
            ddl = cur.fetchone()[1]
            ddl = ddl.replace(f"`{db}`.", "")                      # unqualify
            ddl = re.sub(r"DEFINER=`[^`]*`@`[^`]*`\s*", "", ddl)   # drop the definer
            ddl = re.sub(r"SQL SECURITY DEFINER\s*", "", ddl)
            parts += [f"DROP VIEW IF EXISTS `{v}`;", ddl.rstrip() + ";", ""]
    parts += ["-- foreign keys", *alters, "", "SET FOREIGN_KEY_CHECKS = 1;"]
    out.write_text("\n".join(parts))
    return len(alters)


def dump_table(conn, table, path):
    """Stream one table to gzipped CSV. SSCursor so 2.8M rows never all sit in
    memory at once."""
    import pymysql.cursors

    with conn.cursor() as cur:
        cur.execute(f"SELECT * FROM `{table}` LIMIT 0")
        cols = [d[0] for d in cur.description]
    n = 0
    with gzip.open(path, "wt", newline="", encoding="utf-8", compresslevel=6) as fh:
        w = csv.writer(fh)
        w.writerow(cols)
        cur = conn.cursor(pymysql.cursors.SSCursor)
        cur.execute(f"SELECT * FROM `{table}`")
        while True:
            rows = cur.fetchmany(CHUNK)
            if not rows:
                break
            w.writerows([[cell(v, table, cols[i]) for i, v in enumerate(r)] for r in rows])
            n += len(rows)
        cur.close()
    return n, cols


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--target", default="cloud", help="name in .env (default: cloud)")
    ap.add_argument("--out", default="backups", help="directory to write into")
    args = ap.parse_args()

    env = dbconfig.load_env()
    db = dbconfig.settings(args.target, env)["database"]
    conn, engine = dbconfig.connect(args.target, env)
    with conn.cursor() as cur:
        cur.execute("SELECT VERSION()")
        version = cur.fetchone()[0]
        cur.execute("""SELECT table_name FROM information_schema.tables
                       WHERE table_schema=%s AND table_type='BASE TABLE'
                       ORDER BY table_name""", (db,))
        tables = [r[0] for r in cur.fetchall()]
        cur.execute("""SELECT table_name FROM information_schema.views
                       WHERE table_schema=%s""", (db,))
        found_views = {r[0] for r in cur.fetchall()}
    views = [v for v in VIEW_ORDER if v in found_views] + sorted(found_views - set(VIEW_ORDER))
    print(f"\n{db}: {len(tables)} tables, {len(views)} views")

    dest = Path(args.out).resolve() / f"{db}_{date.today():%Y-%m-%d}"
    (dest / "data").mkdir(parents=True, exist_ok=True)
    print(f"writing to {dest}\n")

    n_fk = dump_schema(conn, db, tables, views, dest / "schema.sql")
    print(f"schema.sql: {len(tables)} tables, {len(views)} views, {n_fk} foreign keys")

    entries = {}
    for t in tables:
        path = dest / "data" / f"{t}.csv.gz"
        n, cols = dump_table(conn, t, path)
        size = path.stat().st_size
        entries[t] = {"rows": n, "columns": len(cols), "bytes": size,
                      "sha256": sha256(path), "file": f"data/{t}.csv.gz"}
        print(f"   {t:20s} {n:>10,} rows  {size/1048576:>8.1f} MB")

    manifest = {
        "database": db, "taken": datetime.now().isoformat(timespec="seconds"),
        "server_version": version, "engine": engine,
        "null_sentinel": NULL,
        "source": git_commit(),
        "schema_sha256": sha256(dest / "schema.sql"),
        "tables": entries,
        "views": views,
        "total_rows": sum(e["rows"] for e in entries.values()),
        "total_bytes": sum(e["bytes"] for e in entries.values()),
        "restore_with": ("`.venv/bin/python db/restore_db.py --target test "
                         f"--from backups/{dest.name} --recreate`"),
    }
    (dest / "manifest.json").write_text(json.dumps(manifest, indent=2))
    mb = manifest["total_bytes"] / 1048576
    print(f"\nmanifest.json written")
    print(f"total: {manifest['total_rows']:,} rows, {mb:,.1f} MB compressed")
    print(f"source commit: {manifest['source']['commit']} "
          f"(clean tree: {manifest['source']['clean_tree']})")
    conn.close()
    return dest


if __name__ == "__main__":
    main()
