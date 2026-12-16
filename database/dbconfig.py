"""
Connection handling shared by build_db.py and validate_db.py.

--target NAME reads DB_<NAME>_* from .env, so any MySQL-protocol host works:
    --target test    DB_TEST_*    capstone_test on TiDB Cloud (sampled subset)
    --target cloud   DB_CLOUD_*   capstone on TiDB Cloud (the team database)
    --target local   DB_LOCAL_*   a plain MySQL 8.0 server, if we move
Switching engines is a change to .env plus a rerun. Nothing here is TiDB-only.

.env is never printed. Passwords are not logged, not echoed, and not included
in any error message this module raises.
"""
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def load_env(path=None):
    """Minimal .env reader: KEY=VALUE per line, # comments, no export, no quotes
    required. Avoids a python-dotenv dependency."""
    path = Path(path) if path else ROOT / ".env"
    if not path.exists():
        raise SystemExit(
            f"No {path.name} found at {path.parent}.\n"
            f"Copy .env.example to .env and fill it in (it is git-ignored)."
        )
    env = {}
    for raw in path.read_text().splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        env[k.strip()] = v.strip().strip('"').strip("'")
    return env


def settings(target, env=None):
    """Return the connection kwargs for one target, or explain what is missing."""
    env = env or load_env()
    pre = f"DB_{target.upper()}_"
    need = ["HOST", "PORT", "USER", "PASSWORD", "NAME"]
    missing = [pre + k for k in need if not env.get(pre + k)]
    if missing:
        raise SystemExit(
            f"--target {target} needs these set in .env: {', '.join(missing)}"
        )
    cfg = dict(
        host=env[pre + "HOST"],
        port=int(env[pre + "PORT"]),
        user=env[pre + "USER"],
        password=env[pre + "PASSWORD"],
        database=env[pre + "NAME"],
        charset="utf8mb4",
        autocommit=False,
    )
    # TiDB Cloud requires TLS with a verified certificate. A plain local MySQL
    # normally has no certificate, so TLS is requested only for remote hosts.
    # This is the one place the engine move shows up, and it is driven entirely
    # by .env: point DB_LOCAL_HOST at 127.0.0.1 and TLS is simply not used.
    is_local = cfg["host"] in ("127.0.0.1", "localhost", "::1")
    ca = env.get(pre + "SSL_CA", "").strip()
    if not is_local:
        if not ca:
            ca = "/etc/ssl/cert.pem"          # macOS system CA bundle
            if not Path(ca).exists():
                raise SystemExit(
                    f"--target {target} is a remote host so TLS is required, but no CA "
                    f"bundle was found. Set {pre}SSL_CA in .env to a CA file path."
                )
        cfg["ssl_ca"] = ca
        cfg["ssl_verify_cert"] = True
        cfg["ssl_verify_identity"] = True
    return cfg


def connect(target, env=None, create=True):
    """Connect to one target, creating the database if it is not there yet.

    TiDB Cloud and MySQL both hand you a server, not a database. Creating it
    here means capstone and capstone_test need no manual setup step.
    """
    import pymysql

    cfg = settings(target, env)
    name = cfg["database"]
    print(f"connecting: {cfg['user']}@{cfg['host']}:{cfg['port']}/{name}")

    def _open(**over):
        kw = dict(cfg)
        kw.update(over)
        return pymysql.connect(**kw)

    try:
        conn = _open()
    except Exception as first:
        if not create:
            msg = str(first).replace(cfg["password"], "***") if cfg["password"] else str(first)
            raise SystemExit(f"could not connect to --target {target}: {msg}")
        # the server may be fine and only the database missing: try to create it
        try:
            boot = _open(database=None)
            with boot.cursor() as cur:
                cur.execute(f"CREATE DATABASE IF NOT EXISTS `{name}` "
                            f"DEFAULT CHARACTER SET utf8mb4 COLLATE utf8mb4_general_ci")
            boot.commit()
            boot.close()
            print(f"created database `{name}`")
            conn = _open()
        except Exception as e:
            pw = cfg["password"]
            msg = str(e).replace(pw, "***") if pw else str(e)
            raise SystemExit(f"could not connect to --target {target}: {msg}")
    with conn.cursor() as cur:
        cur.execute("SELECT VERSION()")
        ver = cur.fetchone()[0]
        cur.execute("SELECT @@collation_server, @@sql_mode")
        coll, mode = cur.fetchone()
    print(f"server: {ver}   collation_server={coll}")
    engine = "TiDB" if "tidb" in ver.lower() else "MySQL"
    print(f"engine detected: {engine}")
    return conn, engine


class Reconnecting:
    """A connection that survives TiDB Serverless dropping it mid-load.

    A long bulk load gets "(2013, Lost connection to MySQL server during query)"
    now and then -- it happened at 705,000 rows of osha_inspection. Because
    every batch is committed, the rows already in are durable, so the right
    response is to reconnect and retry the batch that failed: it was never
    committed, so it cannot double-insert. If the retry hits a duplicate-key
    error the batch had in fact landed before the socket died, and it is
    skipped.
    """

    FATAL = (1062,)      # duplicate entry: the batch was already applied

    def __init__(self, target, env=None, tries=5):
        self.target, self.env, self.tries = target, env, tries
        self.on_reconnect = None     # a session SET to replay after reconnecting
        self.conn, self.engine = connect(target, env)

    def _reconnect(self):
        try:
            self.conn.close()
        except Exception:
            pass
        self.conn, _ = connect(self.target, self.env)
        # session variables do not survive a new connection
        if self.on_reconnect:
            with self.conn.cursor() as cur:
                cur.execute(self.on_reconnect)
            self.conn.commit()

    def batch(self, sql, rows, label=""):
        """Run one executemany + commit, reconnecting if the socket dies.
        Returns the number of rows applied."""
        import pymysql
        for attempt in range(1, self.tries + 1):
            try:
                with self.conn.cursor() as cur:
                    cur.executemany(sql, rows)
                self.conn.commit()
                return len(rows)
            except (pymysql.err.OperationalError, pymysql.err.InterfaceError) as e:
                code = e.args[0] if e.args else 0
                if attempt == self.tries:
                    raise
                print(f"      connection lost{(' on ' + label) if label else ''} "
                      f"({code}); reconnecting, attempt {attempt + 1}/{self.tries}",
                      flush=True)
                self._reconnect()
            except pymysql.err.IntegrityError as e:
                if e.args and e.args[0] in self.FATAL and attempt > 1:
                    print(f"      batch had already landed before the drop; skipping",
                          flush=True)
                    return len(rows)
                raise
        return 0

    def execute(self, sql):
        with self.conn.cursor() as cur:
            cur.execute(sql)
        self.conn.commit()

    def close(self):
        try:
            self.conn.close()
        except Exception:
            pass


def statements(sql_text):
    """Split a .sql file into executable statements.

    Strips `--` line comments first. Safe for this schema: no string literal in
    schema.sql contains `--` or a semicolon.
    """
    out, buf = [], []
    for line in sql_text.splitlines():
        stripped = line.strip()
        if stripped.startswith("--") or not stripped:
            continue
        if "--" in line:
            line = line.split("--", 1)[0]
        buf.append(line)
        if line.rstrip().endswith(";"):
            stmt = "\n".join(buf).strip().rstrip(";").strip()
            if stmt:
                out.append(stmt)
            buf = []
    tail = "\n".join(buf).strip()
    if tail:
        out.append(tail)
    return out
