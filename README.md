# DBLift PostgreSQL adapter for Pullgate

[![Conformance](https://github.com/dblift/pullgate-adapter/actions/workflows/conformance.yml/badge.svg?branch=main)](https://github.com/dblift/pullgate-adapter/actions/workflows/conformance.yml)
[![License](https://img.shields.io/badge/license-Apache--2.0-blue)](LICENSE)

Run [DBLift](https://github.com/dblift/dblift) migrations through [Pullgate](https://github.com/code6x/pullgate)'s approval and backup workflow. The adapter uses the public Python API of DBLift 5.3.0 and implements the [Pullgate 0.13.0 migration adapter contract](https://github.com/code6x/pullgate/blob/v0.13.0/contrib/recipes/migrate/README.md#the-adapter-contract).

## What reviewers see

Before anyone approves a migration, DBLift checks the SQL offline. For example, a migration named `V2__orders_index.sql` contains the following statement.

```sql
CREATE INDEX orders_customer_idx ON orders (customer_id);
```

The approval summary includes the PostgreSQL warnings and the statement count.

```text
WARN: V2__orders_index.sql statement 1: warning pg-index-not-concurrent
WARN: V2__orders_index.sql statement 1: warning pg-missing-lock-timeout
+ V2__orders_index.sql: CREATE INDEX 1
```

A reviewer can ask whether building the index should block writes and how long it should wait for locks. Python migrations are marked as code and never imported during inspection.

## Install on a Pullgate host

Use Python 3.11 or newer with virtual environment support. Download the [v0.1.6 release](https://github.com/dblift/pullgate-adapter/releases/tag/v0.1.6) in a clean directory and verify the executable before installing it.

```sh
set -eu
release=https://github.com/dblift/pullgate-adapter/releases/download/v0.1.6
curl -fsSLO "$release/pullgate-dblift"
curl -fsSLO "$release/SHA256SUMS"
sha256sum -c SHA256SUMS

sudo python3 -m venv /opt/dblift
sudo /opt/dblift/bin/python -m pip install 'dblift[analysis,postgresql]==5.3.0'
sudo install -D -m 0755 pullgate-dblift /usr/local/lib/pullgate-adapters/pullgate-dblift
```

The executable runs directly under `/opt/dblift/bin/python -I`. Keep the adapter and virtual environment owned by root and accessible to the Pullgate check user.

In the [migrate recipe settings](https://github.com/code6x/pullgate/blob/v0.13.0/contrib/recipes/migrate/README.md#the-settings), replace the corresponding top-level keys with the following values. Remove the default `tool_path` from `[adapter_settings]`. This adapter takes no settings.

```toml
adapter = "/usr/local/lib/pullgate-adapters/pullgate-dblift"
adapter_sha256 = "899daa7b9247a059bf9c29aebad918cdcefcc1c47d1f5bcd0207f5190a411c06"
migrations_dir = "migrations"
database_url_file = "/etc/pullgate/example.database-url"
backup = "postgres"
```

Set `database_url_file` to a root-owned file (mode `0600`) containing a URL such as `postgres://USER:PASSWORD@HOST:5432/DB`. DBLift 5.3.0 requires a password in this URL. Percent-encode special characters in the credentials. Pullgate passes it through `PULLGATE_DB_URL` only for `up` and `status`. The backup uses Pullgate’s PostgreSQL backup adapter and requires `pg_dump`.

## Migration behavior

- **Inspect.** Use a flat directory with versioned files such as `V2__items.sql` and `V10__seed.py`, and repeatables such as `R__view.sql`. A matching undo file contributes to the fingerprint only. Callbacks and unmatched undo files are refused.
- **Apply.** Pullgate approves the IDs and takes the backup. DBLift checks the full plan in strict mode. If an older pending migration is outside the approval, the adapter refuses before applying anything. Only the first apply may include IDs already applied. Pullgate requires `allow_repeatable_changes = true` to approve a changed repeatable.
- **Check status.** The adapter compares read-only history with a strict dry run. An uncertain state fails the health check. After an interrupted apply, check DBLift history before resuming.

**Use one migration writer per database.** The public DBLift 5.3.0 API cannot filter individual repeatables under the migration lock. If a second writer changes repeatable history between the dry run and execution, the adapter may detect the mismatch only after execution.

## Build and test

From a checkout of this repository, run the following as a regular user on Linux with PostgreSQL server and client tools on `PATH`. The build bundles [the adapter source](src/__main__.py), Pullgate's pinned `kit.py` and `sqlwarn.py`, and their license into a single Python zipapp.

```sh
set -eu
work=$(mktemp -d)
git clone --depth 1 --branch v0.13.0 https://github.com/code6x/pullgate.git "$work/pullgate"
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt

# Reproduce the release executable.
python3 build.py "$work/pullgate"
sha256sum pullgate-dblift

# Build for the local interpreter and run the official suite.
python3 build.py "$work/pullgate" --python "$PWD/.venv/bin/python"
curl -fsSL https://github.com/code6x/pullgate/releases/download/v0.13.0/pullgate_0.13.0_recipe_migrate.tar.gz -o "$work/recipe.tar.gz"
echo "5c4ba8c3ba784b6388c46bc810fb796e8f0d9ef8f736878cd6cdae0338d1d78c  $work/recipe.tar.gz" | sha256sum -c -
mkdir "$work/recipe"
tar -xzf "$work/recipe.tar.gz" -C "$work/recipe"
.venv/bin/python -I tests/run.py "$work/recipe/conformance/suite.py"
```

Changing the interpreter path changes the executable hash. If you deploy a custom build, use its SHA-256 in the recipe settings.

The tests start a temporary socket-only PostgreSQL cluster. The [test fixture](tests/profile-db) selects a database for each database case and forwards the original request to the executable. The upstream suite runs unchanged. The [profile](tests/profile.json) skips only the optional single-file up/down case because DBLift uses separate undo files. Additional tests exercise the adapter directly and through the recipe, including backup and restore. The full Pullgate service and approval channel are outside this test run.

## License

[Apache License 2.0](LICENSE). The executable includes unmodified helpers from [Pullgate v0.13.0](https://github.com/code6x/pullgate/tree/v0.13.0/contrib/recipes) under the [same license](https://github.com/code6x/pullgate/blob/v0.13.0/LICENSE).
