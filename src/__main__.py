"""Pullgate migrations using the public Python API of DBLift 5.3.0."""

import os
import re
import sys
from contextlib import redirect_stderr, redirect_stdout
from importlib.metadata import version
from pathlib import Path

import kit
import sqlwarn
from dblift.api import DBLiftClient
from dblift.config import DbliftConfig
from dblift.core.migration import Migration, MigrationType
from dblift.extensions.lint import lint_script

NAME = "dblift-postgresql"
VERSION = "0.1.6"
TOOL_TESTED = "DBLift OSS 5.3.0"
SETTINGS = {}
CAN = {
    "out_of_order": False,
    "repeatable": True,
    "status": "Read-only history and a strict DBLift dry run.",
    "transactions": "Per migration, except statements requiring autocommit.",
}


def isolated(handler):
    """Keep driver and migration output off Pullgate's protocol streams."""

    def run(req, work):
        os.chdir(work.dir)
        os.environ["HOME"] = work.dir
        if req["op"] == "inspect":
            os.environ.pop("PULLGATE_DB_URL", None)
        with redirect_stdout(sys.__stdout__), redirect_stderr(sys.__stderr__):
            try:
                return handler(req, work)
            except (Exception, SystemExit):
                if req["op"] == "status":
                    return dict(status="unknown", reason="Could not verify DBLift history.")
                raise kit.Fail("DBLift operation failed. Check the runtime and history.") from None

    return run


def version_key(version):
    """Order numeric and letter runs as DBLift does, with 1 equal to 1.0."""
    parts = [
        tuple(
            (0, int(s)) if s.isdigit() else (1, s.lower())
            for s in re.findall(r"\d+|[a-zA-Z]+", part)
        )
        for part in re.split(r"[._]", version)
    ]
    while parts and parts[-1] == ((0, 0),):
        parts.pop()
    return tuple(parts)


def catalog(files, refusals):
    forward, undo, repeatable = {}, {}, []
    for name in files:
        if len(name) > 200 or not name.isprintable() or not name.endswith((".sql", ".py")):
            refusals.append("Unsupported migration filename.")
            continue
        script = Migration(script_name=name, checksum=None)
        if script.type == MigrationType.REPEATABLE:
            repeatable.append(name)
        elif script.type in (MigrationType.SQL, MigrationType.UNDO_SQL):
            target = forward if script.type == MigrationType.SQL else undo
            key = version_key(script.version)
            if key in target:
                refusals.append(f"Duplicate migration version: {name}")
            target[key] = script
        else:
            refusals.append(f"Unsupported migration or callback: {name}")

    result = []
    for key, script in sorted(forward.items()):
        name = script.script_name
        pair = undo.pop(key, None)
        names = [name, pair.script_name] if pair else [name]
        kind = "code" if name.endswith(".py") else "sql"
        result.append(kit.migration(name, script.version, files, names, kind=kind))
    if undo:
        refusals.append("An undo migration has no matching forward version.")
    for name in sorted(repeatable, key=str.lower):
        kind = "code" if name.endswith(".py") else "sql"
        result.append(kit.migration(name, "", files, [name], kind=kind, run="repeatable"))
    return result


@isolated
def inspect(req, work):
    files = kit.listing(kit.migrations_folder(req))
    old = kit.listing(kit.migrations_folder(req, "old_tree"))
    refusals, warnings, summaries = [], [], []
    migrations = catalog(files, refusals)
    previous = catalog(old, refusals)
    for migration in migrations:
        name = migration["id"]
        if files[name] == old.get(name):
            continue
        if migration["kind"] == "code":
            summaries.append(f"+ {name}: Python migration")
            continue
        sql = files[name].decode("utf-8-sig")
        risks, summary = sqlwarn.lines(name, sql)
        warnings.extend(risks)
        summaries.append(summary)
        review = lint_script(sql, "postgresql", name)
        for finding in review.findings:
            warnings.append(
                f"WARN: {name} statement {finding.statement + 1}: {finding.severity} {finding.code}"
                + (" (allowed in script)" if finding.allowed else "")
            )
        if review.errors:
            warnings.append(f"WARN: {name} contains SQL DBLift could not fully analyse.")
    question = warnings + summaries
    if len(question) > 5000 or any(len(line) > 1000 for line in question):
        refusals.append("Approval summary exceeds the Pullgate display limit.")
        question = []
    return dict(
        migrations=migrations,
        old_migrations=previous,
        other_files=[],
        refusals=refusals[:5000],
        question=question,
    )


def client(folder):
    scheme, separator, address = kit.db_url().partition("://")
    if not separator or scheme not in ("postgres", "postgresql", "postgresql+psycopg"):
        raise kit.Fail("Expected a PostgreSQL URL.")
    config = DbliftConfig.from_dict(
        {
            "database": {
                "type": "postgresql",
                "url": f"postgresql+psycopg://{address}",
            },
            "strict_mode": True,
        },
        resolve_secrets=False,
    )
    return DBLiftClient.from_config(config, migrations_dir=folder, analysis_mode="full")


def preflight(folder, ids):
    os.environ["PGOPTIONS"] = "-c default_transaction_read_only=on"
    try:
        with client(folder) as db:
            info = db.info(recursive=False)
            if not info.success:
                return "unknown", []
            statuses = {row.status for row in info.migrations}
            if "FAILED" in statuses:
                return "failed", []
            if statuses - {"SUCCESS", "SUPERSEDED", "OUTDATED", "PENDING"}:
                return "unknown", []
            plan = db.migrate(dry_run=True, recursive=False)
    finally:
        os.environ.pop("PGOPTIONS", None)

    pending = [row.script for row in plan.migrations]
    if not plan.success or any(row.status != "PENDING" for row in plan.migrations):
        return "unknown", []
    expected = {row.script for row in info.migrations if row.status == "PENDING"}
    if set(pending) != expected:
        return "unknown", []
    applied = {row.script for row in info.migrations if row.status == "SUCCESS"}
    if applied | expected != ids or any(row.script not in ids for row in info.migrations):
        return "unknown", []
    if not pending and not info.history_table_exists:
        return "unknown", []
    return ("pending" if pending else "clean"), pending


def state_of(req):
    folder = Path(kit.path_in(req, "migrations"))
    if not folder.is_dir() or folder.is_symlink():
        raise kit.Fail("Expected a private migrations directory.")
    refusals = []
    migrations = catalog(kit.listing(folder), refusals)
    ids = {m["id"] for m in migrations}
    state, pending = ("unknown", []) if refusals else preflight(folder, ids)
    return folder, migrations, state, pending


@isolated
def status(req, work):
    _, _, state, pending = state_of(req)
    return dict(status=state, pending=pending, reason=f"DBLift strict preflight: {state}.")


@isolated
def up(req, work):
    folder, migrations, state, pending = state_of(req)
    approved = set(kit.approved(req))
    if state not in ("clean", "pending"):
        return dict(result="refused", reason=f"DBLift preflight: {state}. Nothing ran.")
    if set(pending) - approved:
        extra = next(name for name in pending if name not in approved)
        return dict(
            result="refused",
            reason=f"{extra} is pending and has no approval. Nothing ran.",
        )
    expected = {m["id"] for m in migrations} if kit.first_apply(req) else set(pending)
    if approved != expected:
        return dict(
            result="refused",
            reason="Approval does not match DBLift history. Nothing ran.",
        )

    if pending:
        # Strict validation needs the full catalog. Version filters do not cover repeatables.
        excluded = [m["version"] for m in migrations if m["version"] and m["id"] not in approved]
        with client(folder) as db:
            result = db.migrate(recursive=False, exclude_versions=",".join(excluded) or None)
        ran = [row.script for row in result.migrations if row.status == "SUCCESS"]
        if not result.success or ran != pending:
            raise kit.Fail("Execution failed or the plan changed. Verify database history.")
    return dict(result="ok", ran=pending, report=[f"Applied {len(pending)} migration(s)."])


if __name__ == "__main__":
    sys.dont_write_bytecode = True
    for key in list(os.environ):
        if key.startswith(("DBLIFT_", "PG", "POSTGRES_", "PYTHON")):
            del os.environ[key]
    if version("dblift") != "5.3.0":
        sys.exit("DBLift 5.3.0 required.")
    # Only kit writes to the protocol. Keep both descriptors muted through atexit.
    with os.fdopen(os.dup(1), "w") as out, os.fdopen(os.dup(2), "w") as err:
        with open(os.devnull, "w") as sink:
            os.dup2(sink.fileno(), 1)
            os.dup2(sink.fileno(), 2)
        with redirect_stdout(out), redirect_stderr(err):
            sys.exit(kit.main(sys.modules[__name__]))
