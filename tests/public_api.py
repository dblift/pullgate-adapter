"""Check the DBLift 5.3.0 public imports and inspect the built adapter offline."""

import ast
import json
from pathlib import Path
import subprocess
import runpy
import zipfile
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

root = Path(__file__).resolve().parents[1]


class Contract(unittest.TestCase):
    def test_single_source(self):
        src = root / "src" / "__main__.py"
        self.assertEqual(list(src.parent.glob("*.py")), [src])
        with zipfile.ZipFile(root / "pullgate-dblift") as app:
            self.assertEqual(
                set(app.namelist()),
                {"__main__.py", "kit.py", "sqlwarn.py", "PULLGATE-LICENSE"},
            )
            self.assertEqual(app.read("__main__.py"), src.read_bytes())
        for token in ("--worker", "os.exec", "subprocess", "python_path"):
            self.assertNotIn(token, src.read_text())

    def test_no_interpreter_setting(self):
        request = {
            "contract": "pullgate-migrate-adapter/1",
            "op": "describe",
            "settings": {},
        }
        adapter = root / "pullgate-dblift"
        meta = json.loads(
            subprocess.check_output([adapter], input=json.dumps(request).encode())
        )
        self.assertEqual(meta["settings"], {})
        request["settings"]["python_path"] = "/usr/bin/python3"
        result = subprocess.run(
            [adapter], input=json.dumps(request).encode(), capture_output=True
        )
        self.assertNotEqual(result.returncode, 0)

    def test_public_dblift_only(self):
        public = {
            "dblift.api": {"DBLiftClient"},
            "dblift.config": {"DbliftConfig"},
            "dblift.core.logger": {"NullLog"},
            "dblift.core.migration": {"Migration", "MigrationType"},
            "dblift.extensions.lint": {"lint_script"},
        }
        for path in [
            *root.glob("src/*.py"),
            *root.glob("tests/*.py"),
            root / "tests/profile-db",
        ]:
            if not path.exists() or path.name == "public_api.py":
                continue
            for node in ast.walk(ast.parse(path.read_text())):
                if isinstance(node, ast.Import):
                    self.assertFalse(
                        any(n.name.split(".")[0] == "dblift" for n in node.names)
                    )
                if isinstance(node, ast.ImportFrom) and (node.module or "").startswith(
                    "dblift"
                ):
                    self.assertLessEqual(
                        {n.name for n in node.names},
                        public.get(node.module, set()),
                        (path.name, node.module),
                    )
                if isinstance(node, ast.Attribute):
                    self.assertNotIn(
                        node.attr, {"executor", "state_manager", "plan_migrate"}
                    )

    def test_inconsistent_repeatable_history(self):
        runtime = runpy.run_path(str(root / "pullgate-dblift"))
        name = "R__view.sql"
        with patch.object(
            runtime["DBLiftClient"], "from_config"
        ) as factory, patch.dict(
            "os.environ", PULLGATE_DB_URL="postgres://test:fixture@localhost/test"
        ):
            db = factory.return_value.__enter__.return_value
            db.migrate.return_value = SimpleNamespace(success=True, migrations=[])
            for status in ("NEEDS REPAIR", "PENDING"):
                with self.subTest(status=status):
                    db.info.return_value = SimpleNamespace(
                        success=True,
                        history_table_exists=True,
                        migrations=[
                            SimpleNamespace(script=name, status=s)
                            for s in ("SUCCESS", status)
                        ],
                    )
                    self.assertEqual(runtime["preflight"](root, {name})[0], "unknown")

    def inspect(self, files):
        with tempfile.TemporaryDirectory() as tree:
            folder = Path(tree) / "migrations"
            folder.mkdir()
            for name, content in files.items():
                (folder / name).write_text(content)
            req = dict(
                contract="pullgate-migrate-adapter/1",
                op="inspect",
                tree=tree,
                old_tree="",
                dir="migrations",
                allow_out_of_order=False,
                settings={},
            )
            return json.loads(
                subprocess.check_output(
                    [root / "pullgate-dblift"], input=json.dumps(req).encode()
                )
            )

    def test_forward_kind_and_warnings(self):
        doc = self.inspect(
            {
                "V1__seed.sql": "SELECT 1;",
                "U1__seed.py": "raise Exception()",
                "V2__task.py": "raise Exception()",
            }
        )
        self.assertFalse(doc["refusals"])
        self.assertEqual([m["kind"] for m in doc["migrations"]], ["sql", "code"])
        self.assertFalse(
            any(line.startswith("WARN:") and ".py" in line for line in doc["question"])
        )

    def test_versions_and_unicode(self):
        names = ["V2__été.sql", "V2_1__seed.sql", "V10__last.py", "R__view.sql"]
        doc = self.inspect(dict.fromkeys(names, ""))
        self.assertFalse(doc["refusals"])
        self.assertEqual([m["id"] for m in doc["migrations"]], names)
        self.assertTrue(self.inspect({"V1__x.sql": "", "V1_0__y.sql": ""})["refusals"])


if __name__ == "__main__":
    unittest.main()
