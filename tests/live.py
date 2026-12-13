"""Exercise the installed adapter directly against disposable PostgreSQL."""

from importlib.metadata import version
import json
import os
from pathlib import Path
import subprocess

root = Path(__file__).resolve().parents[1]
cluster = Path(os.environ["LAB_CLUSTER"])
assert (cluster / "pullgate-test-cluster").is_file()
folder = cluster / "migrations"
folder.mkdir()
url = f"postgresql://postgres:lab-only@/postgres?host={cluster}"
env = dict(os.environ, PULLGATE_DB_URL=url)


def call(op, expected_rc=0, **fields):
    request = {
        "contract": "pullgate-migrate-adapter/1",
        "op": op,
        "settings": {},
    }
    if op == "inspect":
        request.update(
            tree=str(cluster), old_tree="", dir="migrations", allow_out_of_order=False
        )
    else:
        request.update(migrations=str(folder))
    process = subprocess.run(
        [root / "pullgate-dblift"],
        input=json.dumps(dict(request, **fields)),
        env=env,
        text=True,
        capture_output=True,
    )
    assert "lab-only" not in process.stdout + process.stderr
    assert "migration fixture output" not in process.stdout + process.stderr
    assert (
        "exit fixture output" not in process.stdout + process.stderr
    ), "exit hook reached protocol"
    assert (process.returncode == 0) == (expected_rc == 0), (
        op,
        process.returncode,
        process.stderr,
    )
    return json.loads(process.stdout) if process.stdout else None


def sql(statement):
    return subprocess.check_output(
        [
            "psql",
            "-XAt",
            "-h",
            cluster,
            "-U",
            "postgres",
            "-d",
            "postgres",
            "-v",
            "ON_ERROR_STOP=1",
            "-c",
            statement,
        ],
        text=True,
    ).strip()


def applied(*ids, first=False):
    response = call("up", approved=list(ids), first_apply=first)
    assert response["result"] == "ok", response
    return response["ran"]


def refused(*ids, first=False):
    assert call("up", approved=list(ids), first_apply=first)["result"] == "refused"


def write(name, text):
    (folder / name).write_text(text)


create_items, insert_item, create_view = (
    "V2__items.sql",
    "V10__python.py",
    "R__view.sql",
)
write(create_items, "CREATE TABLE items (id integer);")
write("U2__items.sql", "DROP TABLE items;")
write(
    insert_item,
    "import atexit, os, sys\n"
    "def migrate(context):\n"
    '    print("migration fixture output", flush=True)\n'
    '    print("migration fixture output", file=sys.stderr, flush=True)\n'
    '    print("migration fixture output")\n'
    '    atexit.register(print, "exit fixture output")\n'
    '    atexit.register(os.write, 2, b"exit fixture output")\n'
    '    os.write(1, b"migration fixture output")\n'
    '    os.write(2, b"migration fixture output")\n'
    '    context.execute("INSERT INTO items VALUES (7)")\n',
)
write(create_view, "CREATE OR REPLACE VIEW item_view AS SELECT id FROM items;")
response = call("inspect")
assert [migration["id"] for migration in response["migrations"]] == [
    create_items,
    insert_item,
    create_view,
] and not response["refusals"]
assert not any("DROP" in line for line in response["question"])
assert response["migrations"][1]["kind"] == "code"
assert any(insert_item in line for line in response["question"])
print(
    "ok offline ordering, Python classification, forward-only SQL summary", flush=True
)

assert call("status")["pending"] == [create_items, insert_item, create_view]
refused(insert_item, create_view)
refused(insert_item, create_view, first=True)
assert sql("SELECT count(*) FROM pg_tables WHERE schemaname='public'") == "0"
print(
    "ok behind and incomplete first approval leave application and history tables absent",
    flush=True,
)
assert applied(create_items, insert_item, create_view, first=True) == [
    create_items,
    insert_item,
    create_view,
]
assert not (folder / "__pycache__").exists()
assert sql("SELECT * FROM item_view") == "7" and call("status")["status"] == "clean"
refused(create_items, insert_item, create_view)
assert applied(create_items, insert_item, create_view, first=True) == []
print(
    "ok versioned SQL, approved Python and repeatable SQL run once; first-apply retry is idle",
    flush=True,
)

write(
    create_view, "CREATE OR REPLACE VIEW item_view AS SELECT id + 1 AS id FROM items;"
)
assert call("status")["pending"] == [create_view]
refused()
assert sql("SELECT * FROM item_view") == "7"
assert applied(create_view) == [create_view] and sql("SELECT * FROM item_view") == "8"
assert call("status")["status"] == "clean"
print(
    "ok changed repeatable waits for its own approval and reconciles superseded history",
    flush=True,
)
write(create_items, "CREATE TABLE items (id bigint);")
assert call("status")["status"] != "clean"
refused()
write(create_items, "CREATE TABLE items (id integer);")
write("V1__older.sql", "CREATE TABLE too_old(id int);")
refused("V1__older.sql")
assert not sql("SELECT to_regclass('public.too_old')")
(folder / "V1__older.sql").unlink()
print("ok checksum drift and strict out-of-order rejection", flush=True)

write("afterMigrate__callback.sql", "SELECT 1;")
assert call("inspect")["refusals"]
refused()
(folder / "afterMigrate__callback.sql").unlink()
write("notes.sql", "SELECT 1;")
assert call("inspect")["refusals"] == ["Unsupported migration or callback: notes.sql"]
refused()
(folder / "notes.sql").unlink()
marker = cluster / "import-marker"
name = "V11__future.py"
write(
    name,
    f"from pathlib import Path\nPath({str(marker)!r}).touch()\ndef migrate(context):\n    pass\n",
)
assert call("inspect")["migrations"] and call("status")["status"] == "pending"
assert not marker.exists()
(folder / name).unlink()
print(
    "ok callbacks refused; inspecting and checking status never import fixture code",
    flush=True,
)

# DBLift strict mode requires the already applied repeatable to remain visible.
next_script = "V11__new_items.sql"
write(next_script, "CREATE TABLE new_items(id int);")
assert call("status")["pending"] == [next_script]
refused(next_script, create_view)
assert not sql("SELECT to_regclass('public.new_items')")
assert applied(next_script) == [next_script]
assert sql("SELECT * FROM item_view") == "8"
assert call("status")["status"] == "clean"
print(
    "ok new version alongside an unchanged repeatable, duplicate approval refused",
    flush=True,
)

write("V12__before_loss.sql", "CREATE TABLE before_loss(id int);")
write("V13__disconnect.sql", "SELECT pg_terminate_backend(pg_backend_pid());")
call("up", expected_rc=1, approved=["V12__before_loss.sql", "V13__disconnect.sql"])
assert sql("SELECT to_regclass('public.before_loss')") == "before_loss"
assert call("status")["status"] != "clean"
print(
    "ok actual backend disconnect after first commit returns indeterminate apply; history remains inspectable",
    flush=True,
)
print("DBLift", version("dblift"), flush=True)
