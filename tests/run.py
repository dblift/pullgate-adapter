"""Run the upstream suite and DBLift integration checks in a socket-only PostgreSQL cluster."""

import argparse
import os
from pathlib import Path
import subprocess
import sys
import tempfile

root = Path(__file__).resolve().parents[1]
parser = argparse.ArgumentParser()
parser.add_argument("suite", type=Path)
suite = parser.parse_args().suite.resolve()
python = sys.executable
subprocess.run([python, "-I", root / "tests/public_api.py"], check=True)
with tempfile.TemporaryDirectory(
    prefix="pullgate-pg-", dir=Path("/tmp").resolve()
) as cluster_dir:
    cluster = Path(cluster_dir)
    test_env = dict(os.environ, LAB_CLUSTER=cluster_dir)
    test_env["PATH"] = str(Path(python).parent) + os.pathsep + os.environ["PATH"]
    (cluster / "pullgate-test-cluster").touch()
    subprocess.run(
        [
            "initdb",
            "-D",
            cluster / "data",
            "-A",
            "trust",
            "-U",
            "postgres",
            "--no-locale",
            "-E",
            "UTF8",
        ],
        check=True,
        stdout=subprocess.DEVNULL,
    )
    subprocess.run(
        [
            "pg_ctl",
            "-D",
            cluster / "data",
            "-l",
            cluster / "server.log",
            "-o",
            f"-k {cluster_dir} -c listen_addresses='' -c unix_socket_permissions=0700",
            "-w",
            "start",
        ],
        check=True,
    )
    try:
        print(
            subprocess.check_output(["pg_ctl", "--version"], text=True).strip(),
            flush=True,
        )
        subprocess.run(
            [
                python,
                "-I",
                suite,
                "--adapter",
                root / "tests/profile-db",
                "--profile",
                root / "tests/profile.json",
            ],
            env=test_env,
            check=True,
        )
        subprocess.run([python, "-I", root / "tests/live.py"], env=test_env, check=True)
        subprocess.run(
            [python, "-I", root / "tests/recipe.py", suite.parents[1] / "migrate.py"],
            env=test_env,
            check=True,
        )
    finally:
        subprocess.run(
            ["pg_ctl", "-D", cluster / "data", "-m", "fast", "-w", "stop"], check=True
        )
