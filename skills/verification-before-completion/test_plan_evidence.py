"""Exercise the plan reporter with local commits only. No agent credentials needed."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

import plan_evidence as pe


class Parsing(unittest.TestCase):
    def test_task_headings(self):
        text = "## Design\n### Task 1: Table\n- [x] Step 1\n### Task 2: Ship\n"
        self.assertEqual([i["line"] for i in pe.plan_items(text, "tasks")], [2, 4])

    def test_fences_and_comments(self):
        text = "<!--\n- [ ] hidden\n-->\n~~~~py\n- [ ] example\n~~~~\n\x60\x60\x60diff\n+ [x] fictitious\n\x60\x60\x60\n- [x] real"
        self.assertEqual(
            pe.plan_items(text, "boxes"), [{"line": 10, "requirement": "real"}]
        )

    def test_numbered_nested_and_uppercase(self):
        text = "1. [ ] one\n  + [X] two\n  * [x] three"
        self.assertEqual(len(pe.plan_items(text, "boxes")), 3)

    def test_invalid_fences(self):
        for text in ("- [x] hi\n~~~", "- [x] hi\n<!--", "no tasks", "- [ ] hi\n" * 501):
            with self.assertRaises(ValueError):
                pe.plan_items(text, "boxes")

    def test_table_escape(self):
        value = pe.escape("A | B\n[link](url) <img>")
        self.assertNotIn("<", value)
        self.assertNotIn("\n", value)
        self.assertIn("\\|", value)

    def test_duplicate_json(self):
        with self.assertRaises(ValueError):
            json.loads('{"head":"a","head":"b"}', object_pairs_hook=pe.unique_keys)

    def test_path_guards(self):
        for path in (
            "..",
            ".",
            "./ok",
            "foo/../doc",
            "C:/path",
            "//host",
            "x\nx",
            "a\\b",
            "/root",
            "a//b",
        ):
            self.assertFalse(pe.valid_path(path))

    def test_demo(self):
        result = pe.demo()
        self.assertEqual(result["mapped"], 2)
        self.assertEqual(result["items"][1]["gaps"], ["line-mismatch"])


class Commits(unittest.TestCase):
    plan = "### Task 1: Update message"

    @classmethod
    def setUpClass(cls):
        t = TemporaryDirectory()
        cls.addClassCleanup(t.cleanup)
        cls.root = Path(t.name)
        config = cls.root / "cfg"
        config.touch()
        env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=str(config))

        def git(*args):
            subprocess.run(
                [
                    "git",
                    "-c",
                    "user.name=Test",
                    "-c",
                    "user.email=test@example.invalid",
                    "-c",
                    "core.hooksPath=no-hooks",
                    "-c",
                    "core.autocrlf=false",
                    *args,
                ],
                check=True,
                capture_output=True,
                cwd=cls.root,
                env=env,
                timeout=20,
            )

        git("init", "-q")
        (cls.root / "data").mkdir()
        (cls.root / "data/item [2].txt").write_bytes(b"Title\nAlpha\nBeta\nLast")
        (cls.root / "old.txt").write_bytes(b"gone\n")
        (cls.root / "raw.bin").write_bytes(b"bin\0ary")
        git("add", ".")
        git("commit", "-qm", "before")
        (cls.root / "data/item [2].txt").write_bytes(
            b"New title\nAlpha\nNew row\nBeta\nLast"
        )
        (cls.root / "added.txt").write_bytes(b"a\nb\n")
        git("rm", "old.txt")
        git("add", ".")
        git("commit", "-qm", "after")
        cls.repo = pe.Repo(cls.root)
        cls.base = cls.repo.revision("HEAD~1")
        cls.head = cls.repo.revision("HEAD")
        (cls.root / "added.txt").write_bytes(b"uncommitted\nb\nnew line\n")

    def setUp(self):
        self.mapping = pe.template(self.repo, self.plan, "tasks", self.base, self.head)
        self.item = self.mapping["items"][0]
        self.item.update(state="mapped", verification="Read the actual output.")

    def loc(self, kind, line, path="data/item [2].txt"):
        self.item["locations"].append({"kind": kind, "line": line, "path": path})

    def result(self):
        return pe.check(self.repo, self.plan, self.mapping, self.base, self.head)

    def test_changed_and_existing(self):
        self.loc("changed", 1)
        self.loc("changed", 3)
        self.loc("existing", 4)
        self.loc("existing", 5)
        self.assertEqual(self.result()["mapped"], 1)

    def test_cannot_call_context_changed(self):
        self.loc("changed", 2)
        self.assertEqual(self.result()["mapped"], 0)

    def test_cannot_call_edit_existing(self):
        self.loc("existing", 1)
        self.assertEqual(self.result()["mapped"], 0)

    def test_deleted_lines_use_base(self):
        self.loc("removed", 1)
        self.loc("removed", 1, "old.txt")
        self.assertEqual(self.result()["mapped"], 1)

    def test_added_file(self):
        self.loc("changed", 2, "added.txt")
        self.assertEqual(self.result()["mapped"], 1)

    def test_no_matching_location(self):
        self.loc("changed", 1, "missing.txt")
        self.assertEqual(self.result()["mapped"], 0)

    def test_dirty_edit_ignored(self):
        self.loc("changed", 3, "added.txt")
        self.assertEqual(self.result()["mapped"], 0)

    def test_existing_no_diff(self):
        self.mapping["base"] = self.head
        self.loc("existing", 2)
        self.assertEqual(
            pe.check(self.repo, self.plan, self.mapping, self.head, self.head)[
                "mapped"
            ],
            1,
        )

    def test_incomplete_multi_location(self):
        self.loc("changed", 1)
        self.loc("existing", 200)
        self.assertEqual(self.result()["mapped"], 0)

    def test_blocked(self):
        self.item["state"] = "blocked"
        self.loc("changed", 1)
        self.assertEqual(self.result()["items"][0]["gaps"], ["blocked"])

    def test_missing_note(self):
        self.loc("changed", 1)
        self.item["verification"] = "  "
        self.assertEqual(self.result()["items"][0]["gaps"], ["no-verification-note"])

    def test_deleted_plan_entry(self):
        self.mapping["items"].clear()
        with self.assertRaises(ValueError):
            self.result()

    def test_modified_requirement(self):
        self.item["requirement"] = "invented"
        with self.assertRaises(ValueError):
            self.result()

    def test_changed_plan(self):
        self.plan += "\nAlso check validation."
        with self.assertRaises(ValueError):
            self.result()

    def test_different_head(self):
        self.mapping["head"] = self.base
        with self.assertRaises(ValueError):
            self.result()

    def test_boolean_line(self):
        self.loc("changed", True)
        with self.assertRaises(ValueError):
            self.result()

    def test_unsupported_binary(self):
        self.loc("existing", 1, "raw.bin")
        self.assertIn("unsupported-file", self.result()["items"][0]["gaps"])

    def test_cli(self):
        plan = self.root / "plan.md"
        plan.write_text(self.plan, encoding="utf8")
        target = self.root / "evidence.json"

        def invoke(action, *options):
            return subprocess.run(
                [
                    sys.executable,
                    "-B",
                    pe.__file__,
                    action,
                    str(plan),
                    "--base",
                    self.base,
                    *options,
                ],
                cwd=self.root,
                check=False,
                capture_output=True,
                timeout=20,
            )

        self.assertEqual(invoke("init", "--output", str(target)).returncode, 0)
        self.assertEqual(invoke("init", "--output", str(target)).returncode, 2)
        self.assertEqual(invoke("check", str(target)).returncode, 1)
        self.loc("existing", 2)
        target.write_text(json.dumps(self.mapping), encoding="utf8")
        self.assertEqual(invoke("check", str(target), "--mode", "boxes").returncode, 2)
        passed = invoke("check", str(target), "--json")
        self.assertEqual(passed.returncode, 0, passed.stderr)
        self.assertEqual(json.loads(passed.stdout)["mapped"], 1)


if __name__ == "__main__":
    unittest.main()
