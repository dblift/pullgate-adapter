"""Drive the published recipe and restore its PostgreSQL backup in the lab."""

import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

root = Path(__file__).resolve().parents[1]
cluster = Path(os.environ["LAB_CLUSTER"])
assert (cluster / "pullgate-test-cluster").is_file()
work = cluster / "recipe-check"
folder = work / "tree/migrations"
folder.mkdir(parents=True)
subprocess.run(
    ["createdb", "-h", cluster, "-U", "postgres", "recipe_check"], check=True
)
(work / "url").write_text(f"postgres://postgres:lab-only@/recipe_check?host={cluster}")
(work / "settings").write_text("{}")
adapter = root / "pullgate-dblift"
recipe = Path(sys.argv[1]).resolve()


def run(command, *args, rc=0):
    process = subprocess.run(
        [sys.executable, "-I", recipe, command, *args],
        cwd=work,
        text=True,
        capture_output=True,
    )
    assert "lab-only" not in process.stdout + process.stderr
    assert process.returncode == rc, (command, process.returncode, process.stderr)
    return process.stdout


def view_count(database):
    return subprocess.check_output(
        [
            "psql",
            "-XAt",
            "-v",
            "ON_ERROR_STOP=1",
            "-h",
            cluster,
            "-U",
            "postgres",
            "-d",
            database,
            "-c",
            "SELECT n FROM item_count",
        ],
        text=True,
    ).strip()


run(
    "prepare",
    "--adapter",
    adapter,
    "--sha256",
    hashlib.sha256(adapter.read_bytes()).hexdigest(),
    "--settings-json",
    "settings",
    "--out",
    "plan",
)
backup_dir = work / "backups"
(work / "backup-settings").write_text(
    json.dumps(
        {
            "backup_dir": str(backup_dir),
            "min_free_mib": 1,
            "pg_dump": shutil.which("pg_dump"),
        }
    )
)
run(
    "prepare",
    "--kind",
    "backup",
    "--adapter",
    "postgres",
    "--settings-json",
    "backup-settings",
    "--out",
    "backup-plan",
)
backup = ["--backup-plan", "backup-plan", "--instance", "adapter-test"]
tree = ["--plan", "plan", "--tree", str(folder.parent), "--dir", "migrations"]
db = ["--plan", "plan", "--migrations", str(folder), "--url-file", "url"]
create_items, count_items = "V1__items.sql", "R__count.sql"
(folder / create_items).write_text("CREATE TABLE items(id int);")
(folder / count_items).write_text(
    "CREATE OR REPLACE VIEW item_count AS SELECT count(*) AS n FROM items;"
)
ids = run("approved", *tree)
assert json.loads(ids) == [create_items, count_items]
(work / "ids").write_text(json.dumps([count_items]))
run("up", *db, "--approved", "ids", rc=4)
(work / "ids").write_text(ids)
run("up", *db, "--approved", "ids", "--first-apply")
run("status", *db)
old = work / "old"
shutil.copytree(folder.parent, old)
(folder / count_items).write_text(
    "CREATE OR REPLACE VIEW item_count AS SELECT 1 + count(*) AS n FROM items;"
)
tree += ["--old", str(old)]
run("approved", *tree, rc=1)
tree += ["--allow-repeatable-changes"]
assert json.loads(run("approved", *tree)) == [count_items]
summary = run("summary", *tree, *backup)
assert "WARN: the repeatable migration" in summary and "backup: postgres" in summary
assert view_count("recipe_check") == "0"
run(
    "backup",
    *backup,
    "--url-file",
    "url",
    "--sha",
    "a" * 40,
    "--state",
    str(work),
    "--location-file",
    "backup-location",
)
archive = Path((work / "backup-location").read_text().strip())
receipt = json.loads((work / "receipts.jsonl").read_text())
assert archive.parent == backup_dir and receipt["location"] == str(archive)
(work / "ids").write_text(json.dumps([count_items]))
run("up", *db, "--approved", "ids")
run("status", *db)
assert view_count("recipe_check") == "1"
subprocess.run(["createdb", "-h", cluster, "-U", "postgres", "restored"], check=True)
subprocess.run(
    [
        "pg_restore",
        "--exit-on-error",
        "-h",
        cluster,
        "-U",
        "postgres",
        "-d",
        "restored",
        archive,
    ],
    check=True,
)
assert view_count("restored") == "0"
print(
    "ok published recipe creates, verifies and restores the pre-apply backup",
    flush=True,
)
(folder / "V2__change.sql").write_text("DROP TABLE items;")
summary = run("summary", *tree, *backup)
assert "DROP TABLE 1" in summary and "WARN:" in summary and "drop" in summary.lower()
assert "DROP TABLE items;" not in summary
assert any(
    "statement 1:" in line and "drop" in line.lower() for line in summary.splitlines()
)
print(
    "ok published recipe prepare, summary with DBLift finding, approved IDs, refused exit 4, apply and health",
    flush=True,
)
