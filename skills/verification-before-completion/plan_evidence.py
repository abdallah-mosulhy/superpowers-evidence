"""Match a Superpowers plan to two committed Git trees. No dependencies beyond Git."""

from __future__ import annotations

import argparse
import hashlib
import html
import json
import os
import re
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path

LIMIT = 2 * 1024 * 1024
TASK = re.compile(r"^ {0,3}#{1,6}\s+(Task\s+\d+\b.*)", re.IGNORECASE)
BOX = re.compile(r"^\s*(?:[-*+]|\d+[.)])\s+\[[ xX]\]\s+(.+)")
HUNK = re.compile(rb"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@", re.MULTILINE)
FORMAT = "plan-evidence/1"


def plan_items(source, mode):
    """Only real headings / checkboxes, skipping fenced code and HTML comments."""
    items = []
    fence = None
    comment = False
    for number, raw in enumerate(source.splitlines(), 1):
        line = raw.lstrip()
        if fence:
            if re.fullmatch(
                re.escape(fence[0]) + "{" + str(len(fence)) + ",}" + r"\s*", line
            ):
                fence = None
            continue
        if not comment:
            m = re.match(r"^(\x60{3,}|~{3,})", line)
            if m:
                fence = m[1]
                continue
        cleaned = ""
        rest = raw
        while rest:
            if comment:
                _, close, rest = rest.partition("-->")
                comment = not close
            else:
                part, opening, rest = rest.partition("<!--")
                cleaned += part
                comment = bool(opening)
        hit = (TASK if mode == "tasks" else BOX).match(cleaned)
        if hit and hit[1].strip():
            items.append({"line": number, "requirement": hit[1].strip()})
    if fence or comment:
        raise ValueError("Unclosed fence or HTML comment in plan")
    if not items or len(items) > 500:
        raise ValueError(
            "Expected 1 to 500 plan entries. Check --mode and Markdown syntax."
        )
    return items


def unique_keys(pairs):
    obj = {}
    for key, value in pairs:
        if key in obj:
            raise ValueError("Duplicate JSON key")
        obj[key] = value
    return obj


def read_text(path):
    with path.open("rb") as stream:
        content = stream.read(LIMIT + 1)
    if len(content) > LIMIT:
        raise ValueError("Plan and evidence files must be at most 2 MiB each")
    return content.decode("utf-8-sig").replace("\r\n", "\n")


class Repo:
    def __init__(self, root):
        self.root = Path(root).resolve()
        self.cache = {}
        if self.git("rev-parse", "--show-prefix").strip():
            raise ValueError("Point --repo to the repository root")

    def git(self, *args):
        result = subprocess.run(
            [
                "git",
                "--no-pager",
                "--literal-pathspecs",
                "--no-replace-objects",
                "--no-lazy-fetch",
                *args,
            ],
            cwd=self.root,
            capture_output=True,
            check=False,
            timeout=20,
            env={k: v for k, v in os.environ.items() if not k.startswith("GIT_")},
        )
        if result.returncode:
            raise ValueError(
                "Git read failed. Use a local repository with both commits available."
            )
        return result.stdout

    def revision(self, ref):
        if not isinstance(ref, str) or not ref.strip():
            raise ValueError("Missing Git revision")
        value = (
            self.git("rev-parse", "--verify", "--end-of-options", ref + "^{commit}")
            .strip()
            .decode("ascii")
        )
        if not re.fullmatch("[0-9a-f]{40}|[0-9a-f]{64}", value):
            raise ValueError("Invalid Git commit")
        return value

    def file_size(self, rev, path):
        entry = self.git("ls-tree", "-z", rev, "--", path)
        if not entry:
            return 0
        meta, _, name = entry[:-1].partition(b"\t")
        mode, kind, oid = meta.split()
        if (
            mode not in (b"100644", b"100755")
            or kind != b"blob"
            or name != path.encode("utf8")
        ):
            return None
        obj = oid.decode("ascii")
        if int(self.git("cat-file", "-s", obj)) > LIMIT:
            return None
        data = self.git("cat-file", "blob", obj)
        if b"\0" in data:
            return None
        return data.count(b"\n") + int(bool(data) and not data.endswith(b"\n"))

    def file_info(self, base, head, path):
        key = (base, head, path)
        if key in self.cache:
            return self.cache[key]
        if len(self.cache) >= 100:
            raise ValueError("At most 100 distinct evidence files")
        old, new = self.file_size(base, path), self.file_size(head, path)
        if old is None or new is None:
            result = None
        else:
            patch = self.git(
                "diff",
                "--no-ext-diff",
                "--no-textconv",
                "--no-color",
                "--no-renames",
                "--diff-algorithm=myers",
                "--unified=0",
                "--inter-hunk-context=0",
                "--no-relative",
                base,
                head,
                "--",
                path,
            )
            ranges = [
                tuple(int(n) if n is not None else 1 for n in m.groups())
                for m in HUNK.finditer(patch)
            ]
            if (patch and not ranges and b"Binary files " in patch) or sum(
                d - b for _, b, _, d in ranges
            ) != new - old:
                result = None
            else:
                result = FileInfo(old, new, ranges)
        self.cache[key] = result
        return result


@dataclass(frozen=True)
class FileInfo:
    old: int
    new: int
    hunks: list

    def matches(self, kind, line):
        if kind == "removed":
            return line <= self.old and any(
                a <= line < a + b for a, b, _, _ in self.hunks
            )
        changed = any(c <= line < c + d for _, _, c, d in self.hunks)
        return line <= self.new and changed == (kind == "changed")


def template(repo, plan, mode, base, head):
    if mode not in ("tasks", "boxes"):
        raise ValueError("Unknown plan mode")
    return {
        "format": FORMAT,
        "mode": mode,
        "plan_sha256": hashlib.sha256(plan.encode()).hexdigest(),
        "base": repo.revision(base),
        "head": repo.revision(head),
        "items": [
            {**item, "state": "missing", "locations": [], "verification": ""}
            for item in plan_items(plan, mode)
        ],
    }


def valid_path(value):
    return (
        isinstance(value, str)
        and 0 < len(value) <= 1024
        and not any(ord(ch) < 32 or ord(ch) == 127 or ch in "\\:" for ch in value)
        and not any(part in ("", ".", "..") for part in value.split("/"))
    )


def check(repo, plan, mapping, base, head):
    if not isinstance(mapping, dict):
        raise TypeError("Expected an evidence object")
    expected = template(repo, plan, mapping.get("mode"), base, head)
    if set(mapping) != set(expected):
        raise ValueError("Unknown or missing evidence fields")
    for field in ("format", "plan_sha256", "base", "head"):
        if mapping[field] != expected[field]:
            raise ValueError(
                f"Evidence mismatch ({field}). Review and regenerate the map."
            )
    items = mapping["items"]
    if not isinstance(items, list) or len(items) != len(expected["items"]):
        raise ValueError("One entry is required for each plan item")
    rows = []
    total = 0
    for ref, entry in zip(expected["items"], items):
        if (
            not isinstance(entry, dict)
            or set(entry) != set(ref)
            or type(entry["line"]) is not int
            or entry["line"] != ref["line"]
            or entry["requirement"] != ref["requirement"]
        ):
            raise ValueError(
                "An item was changed, removed, reordered or has unexpected fields"
            )
        state = entry["state"]
        locations = entry["locations"]
        note = entry["verification"]
        if (
            state not in ("mapped", "blocked", "missing")
            or not isinstance(note, str)
            or not isinstance(locations, list)
        ):
            raise ValueError(
                "Expected mapped, blocked or missing with locations and a verification note"
            )
        if len(note) > 4096:
            raise ValueError("Verification note exceeds 4096 characters")
        reasons = []
        checked = []
        if state != "mapped":
            reasons.append(state)
        if not note.strip():
            reasons.append("no-verification-note")
        if not locations and state == "mapped":
            reasons.append("no-location")
        for loc in locations:
            total += 1
            if total > 1000:
                raise ValueError("At most 1000 locations")
            if not isinstance(loc, dict) or set(loc) != {"kind", "path", "line"}:
                raise ValueError("A location requires kind, path and line")
            kind, path, line = loc["kind"], loc["path"], loc["line"]
            if (
                kind not in ("changed", "existing", "removed")
                or not valid_path(path)
                or type(line) is not int
                or line < 1
            ):
                raise ValueError(
                    "Invalid location. Use repository-relative paths and positive integer lines."
                )
            info = repo.file_info(expected["base"], expected["head"], path)
            ok = info is not None and info.matches(kind, line)
            if not ok:
                reasons.append("unsupported-file" if info is None else "line-mismatch")
            checked.append({**loc, "valid": ok})
        rows.append(
            {**entry, "locations": checked, "gaps": list(dict.fromkeys(reasons))}
        )
    return {
        **expected,
        "items": rows,
        "mapped": sum(not row["gaps"] for row in rows),
        "total": len(rows),
        "scope": "committed lines and presence of verification notes only",
    }


def escape(value):
    return re.sub(
        r"([\\|*_\x60\[\]~])", r"\\\1", html.escape(" ".join(value.split()))
    ).replace("@", "&#64;")


def markdown(result):
    lines = [
        "# Plan evidence",
        "",
        f"**{result['mapped']} of {result['total']} mapped** · {result['mode']}",
        "",
        f"Base {result['base']}  ",
        f"Head {result['head']}",
        "",
        "Locations are checked against Git. Verification notes are supplied by the reviewer.",
        "",
        "| Plan line | Requirement | Location checks | Verification note | Gaps |",
        "| ---: | --- | --- | --- | --- |",
    ]
    for row in result["items"]:
        refs = []
        for loc in row["locations"]:
            label = "ok" if loc["valid"] else "invalid"
            refs.append(f"{label} {loc['kind']} {escape(loc['path'])}:{loc['line']}")
        cols = [
            str(row["line"]),
            escape(row["requirement"]),
            "<br>".join(refs) or "—",
            escape(row["verification"]) or "—",
            ", ".join(row["gaps"]) or "—",
        ]
        lines.append("| " + " | ".join(cols) + " |")
    return "\n".join(lines)


def demo():
    """Use a disposable repository. Never run commands read from the plan."""
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder)
        config = root / "empty-config"
        config.touch()
        env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        env.update(
            GIT_CONFIG_NOSYSTEM="1",
            GIT_CONFIG_GLOBAL=str(config),
            GIT_TERMINAL_PROMPT="0",
        )

        def git(*args):
            subprocess.run(
                [
                    "git",
                    "-c",
                    "user.name=Fixture",
                    "-c",
                    "user.email=fixture@example.invalid",
                    "-c",
                    "core.hooksPath=empty-hooks",
                    *args,
                ],
                cwd=root,
                env=env,
                capture_output=True,
                check=True,
                timeout=20,
            )

        git("init", "-q")
        page = root / "settings.txt"
        for content in (
            "Settings\nProfile\nBilling\n",
            "Account settings\nProfile\nBilling\n",
        ):
            page.write_text(content, encoding="utf8")
            git("add", "settings.txt")
            git("commit", "-qm", "fixture")
        repo = Repo(root)
        plan = (
            "- [x] Rename heading\n- [x] Put Billing above Profile\n- [x] Keep Profile"
        )
        data = template(repo, plan, "boxes", "HEAD~1", "HEAD")
        for row, (kind, line, note) in zip(
            data["items"],
            [
                ("changed", 1, "Compared the title."),
                ("changed", 2, "Claimed the cards moved."),
                ("existing", 2, "Profile is still visible."),
            ],
        ):
            row.update(
                state="mapped",
                locations=[{"kind": kind, "path": "settings.txt", "line": line}],
                verification=note,
            )
        return check(repo, plan, data, "HEAD~1", "HEAD")


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    subs = p.add_subparsers(dest="action", required=True)
    subs.add_parser(
        "demo",
        help="Show a deliberately unsupported claim in a temporary Git repository",
    )
    for action in ("init", "check"):
        sub = subs.add_parser(action, allow_abbrev=False)
        sub.add_argument("plan", type=Path)
        sub.add_argument("--repo", type=Path, default=Path.cwd())
        sub.add_argument("--base", required=True, help="Expected base commit or ref")
        sub.add_argument("--head", default="HEAD")
        if action == "init":
            sub.add_argument("--mode", choices=("tasks", "boxes"), default="tasks")
            sub.add_argument(
                "--output", type=Path, help="Create a new UTF-8 evidence file"
            )
        else:
            sub.add_argument("evidence", type=Path)
            sub.add_argument(
                "--mode",
                choices=("tasks", "boxes"),
                help="Require this extraction mode",
            )
            sub.add_argument("--json", action="store_true")
    args = p.parse_args(argv)
    if args.action == "demo":
        print(markdown(demo()))
        return 0
    repo = Repo(args.repo)
    plan = read_text(args.plan)
    if args.action == "init":
        payload = json.dumps(
            template(repo, plan, args.mode, args.base, args.head),
            ensure_ascii=False,
            indent=2,
        )
        if args.output:
            with args.output.open("x", encoding="utf8", newline="\n") as out:
                out.write(payload + "\n")
        else:
            print(payload)
        return 0
    data = json.loads(read_text(args.evidence), object_pairs_hook=unique_keys)
    if args.mode and (not isinstance(data, dict) or args.mode != data.get("mode")):
        raise ValueError("Unexpected mapping mode")
    result = check(repo, plan, data, args.base, args.head)
    print(json.dumps(result, ensure_ascii=False) if args.json else markdown(result))
    return int(result["mapped"] != result["total"])


if __name__ == "__main__":
    try:
        sys.stdout.reconfigure(encoding="utf-8")
        raise SystemExit(main())
    except (
        TypeError,
        ValueError,
        OSError,
        subprocess.SubprocessError,
        RecursionError,
    ) as exc:
        print(f"Plan evidence error · {exc}", file=sys.stderr)
        raise SystemExit(2)
