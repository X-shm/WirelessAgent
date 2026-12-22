"""Create a database snapshot before deployment and check continuity on restart."""
import argparse
import asyncio
import contextlib
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import subprocess

from dotenv import dotenv_values
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import create_async_engine


TABLES = ("users", "sessions", "messages")


def service_url(pid):
    """Match the running systemd service, including its actual working directory."""
    if pid <= 0:
        raise ValueError("service is not running")
    proc = Path("/proc") / str(pid)
    cwd = (proc / "cwd").resolve(strict=True)
    env = dict(pair.split(b"=", 1) for pair in (proc / "environ").read_bytes().split(b"\0") if b"=" in pair)
    raw = env.get(b"DATABASE_URL", b"").decode() or dotenv_values(cwd / ".env").get("DATABASE_URL")
    url = make_url(raw)
    if url.get_backend_name() == "sqlite":
        if not url.database or url.database == ":memory:" or url.query:
            raise ValueError("expected a persistent SQLite file")
        url = url.set(database=str((cwd / url.database).resolve(strict=True)))
    return url


async def inspect_database(url, *, after=False):
    backend = url.get_backend_name()
    if backend not in {"sqlite", "postgresql"}:
        raise ValueError("unsupported database")
    if backend == "sqlite" and not Path(url.database).is_file():
        raise FileNotFoundError("database does not exist")
    engine = create_async_engine(url)
    try:
        async with engine.connect() as conn:
            counts = {}
            for table in TABLES:
                counts[table] = await conn.scalar(text(f"SELECT count(*) FROM {table}"))
            if after:
                for query in ("SELECT mode FROM sessions", "SELECT tool_calls FROM messages",
                              "SELECT day, kind, actor, hits FROM daily_usage",
                              "SELECT browser, account, seen FROM site_presence",
                              "SELECT username, enabled, revision, password_hash, manager, activate_by FROM monitor_accounts"):
                    await conn.execute(text(query + " WHERE 1=0"))
            target = [backend, url.host, url.port, url.database]
            if backend == "postgresql":
                target.append(await conn.scalar(text("SELECT current_schema()")))
            identity = hashlib.sha256(json.dumps(target).encode()).hexdigest()
            return {"identity": identity, "counts": counts}
    finally:
        await engine.dispose()


def snapshot(url, directory):
    if url.get_backend_name() == "sqlite":
        source = Path(url.database).resolve(strict=True)
        output = directory / "database.sqlite"
        with contextlib.closing(sqlite3.connect(source.as_uri() + "?mode=ro", uri=True)) as src:
            with contextlib.closing(sqlite3.connect(output)) as dest:
                src.backup(dest)
                if dest.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
                    raise ValueError("database integrity check failed")
    elif url.get_backend_name() == "postgresql":
        output = directory / "database.dump"
        env = {k: v for k, v in os.environ.items() if not k.startswith("PG")}
        values = {
            "PGHOST": url.host, "PGPORT": url.port, "PGUSER": url.username,
            "PGPASSWORD": url.password, "PGDATABASE": url.database,
            "PGSSLMODE": url.query.get("sslmode", url.query.get("ssl")),
        }
        if set(url.query) - {"ssl", "sslmode"} or not url.database:
            raise ValueError("unsupported PostgreSQL URL options")
        env.update({k: str(v) for k, v in values.items() if v is not None})
        subprocess.run(["pg_dump", "--no-password", "-Fc", "-f", str(output)],
                       env=env, check=True, stderr=subprocess.PIPE)
        listing = subprocess.run(["pg_restore", "--list", str(output)], check=True,
                                 capture_output=True, env=env).stdout
        for table in TABLES:
            if not any(b" TABLE DATA " in line and table.encode() in line.split()
                       for line in listing.splitlines()):
                raise ValueError("required table missing in dump")
    else:
        raise ValueError("unsupported database")
    if not output.stat().st_size:
        raise ValueError("empty backup")
    return output


def checksum(path):
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


async def check_release(action, url, directory):
    if action == "backup":
        directory.mkdir(mode=0o700, parents=True, exist_ok=False)
        before = await inspect_database(url)
        output = snapshot(url, directory)
        before.update(file=output.name, sha256=checksum(output))
        # Only a complete snapshot gets a manifest.
        (directory / "manifest.json").write_text(json.dumps(before), encoding="utf-8")
        return
    before = json.loads((directory / "manifest.json").read_text(encoding="utf-8"))
    if checksum(directory / before["file"]) != before["sha256"]:
        raise ValueError("snapshot checksum mismatch")
    after = await inspect_database(url, after=True)
    if after["identity"] != before["identity"]:
        raise ValueError("database target changed")
    for table in TABLES:
        if after["counts"][table] < before["counts"][table]:
            raise ValueError(f"{table} count decreased")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["backup", "verify"])
    parser.add_argument("--service-pid", type=int, required=True)
    parser.add_argument("--directory", type=Path, required=True)
    args = parser.parse_args()
    os.umask(0o077)
    try:
        asyncio.run(check_release(args.action, service_url(args.service_pid), args.directory))
    except Exception as exc:
        # Do not print DSNs, process environments or credentials in Actions logs.
        parser.exit(1, f"Database {args.action} failed ({type(exc).__name__}). Inspect {args.directory} privately.\n")
    print(f"Database {args.action} completed: {args.directory}")
