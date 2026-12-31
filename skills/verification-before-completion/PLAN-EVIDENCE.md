# Plan evidence for Superpowers

A dependency-free companion to [verification-before-completion](https://github.com/obra/superpowers/blob/main/skills/verification-before-completion/SKILL.md). Developed for [this independent fork](https://github.com/abdallah-mosulhy/superpowers-evidence) by Abdallah Mosulhy. Inspired by [the plan-to-diff reporting problem](https://github.com/obra/superpowers/issues/2451). No upstream endorsement is implied.

[Arabic guide](PLAN-EVIDENCE.ar.md) · [Source](plan_evidence.py) · [Tests](test_plan_evidence.py)

## Start with the failure

Run `python plan_evidence.py demo` from this directory with Python 3.10+ and Git 2.45+. The demo creates two commits in a temporary repository and removes that fixture afterward. Only the title changes. The simulated checklist claims both a new title and a new ordering.

| Requirement | Cited evidence | Result |
| --- | --- | --- |
| Rename heading | changed settings.txt line 1 | Mapped |
| Put Billing above Profile | changed settings.txt line 2 | Line mismatch |
| Keep Profile | existing settings.txt line 2 | Mapped |

The demo exits zero when the example runs. Use **check** for the actual gate.

## Use in your project

Keep the downloaded script anywhere, then run it from the root of the repository being reviewed. The examples below assume the script is in that directory. Set the base to the parent of the work being reviewed or an agreed merge base. The following example covers one commit.

```sh
python plan_evidence.py init plan.md --base HEAD~1 --output evidence.json
```

Use `--repo /path/to/repo` to specify another repository root. Input paths remain relative to the current directory. The output path must be new, which prevents accidentally replacing reviewed evidence.

**Choose the right scope.** The default `--mode tasks` reads numbered headings such as `### Task 1: Update settings` from a Superpowers implementation plan. Use `--mode boxes` for individual Markdown checklist items. Both checked and unchecked items count. Fenced examples and HTML comments are skipped. Inspect the generated list before proceeding. This is a narrow line-based extractor. It does not infer requirements from prose, quoted Markdown, tables or nested document syntax.

The generated map stores both full commit IDs, the mode, a digest of the UTF-8 plan with normalized CRLF and the plan entries in order. It starts every item as `missing`.

### Supply evidence

Keep the original `line` and `requirement` fields. Edit only the state, locations and verification note of each entry. Here is an example of one completed mapping.

```json
{
  "line": 7,
  "requirement": "Task 1: Update settings",
  "state": "mapped",
  "locations": [
    {"kind": "changed", "path": "ui/settings.ts", "line": 42},
    {"kind": "existing", "path": "api/limits.ts", "line": 17},
    {"kind": "removed", "path": "ui/old.ts", "line": 12}
  ],
  "verification": "Checked both server validation layers. The focused limit test passed at 100 and rejected 101."
}
```

Use real results for the revision under review. The example note is illustrative. A note is a human or agent statement. The tool checks that it exists and never runs its contents.

| Location | Which line to cite |
| --- | --- |
| `changed` | An added line in the head tree, including a replacement |
| `existing` | A head line outside every added hunk, even when other code moved around it |
| `removed` | A deleted line in the base tree |

If the work is absent, choose `missing`. If a required check could not run, choose `blocked` and explain why in `verification`. Both keep the gap visible. For a verification-only step, cite the lines examined and include the actual observation. A step without a source location remains unmapped.

### Check and report

```sh
python plan_evidence.py check plan.md evidence.json --base HEAD~1 --mode tasks
python plan_evidence.py check plan.md evidence.json --base HEAD~1 --mode tasks --json
```

By default the head is `HEAD`. Supply `--head` to review another commit. Pin both refs and the extraction mode in CI. Review the Markdown table or consume the JSON fields `mapped`, `total` and `items[].gaps`. For each task, every cited location must match. A stale commit pair, a changed plan or an edited list requires fresh review.

| Exit | Meaning of check |
| ---: | --- |
| 0 | All extracted entries have supported locations and nonempty reviewer notes |
| 1 | One or more gaps, mismatched lines or unsupported files |
| 2 | Input error, mismatched revision or plan, unsupported arguments or Git read failure |

### Suggested agent request

> Before finishing the plan, use plan_evidence.py to map every task to the actual committed changes. Cite existing behavior explicitly. Run the agreed checks and record what you observed. Mark missing implementation or unavailable checks. Show me any gaps first, then the verified behavior.

This fork keeps the original plugin behavior unchanged. Run the checker explicitly at the end of an implementation plan. It can also be used alongside the original [executing-plans skill](https://github.com/obra/superpowers/blob/main/skills/executing-plans/SKILL.md).

## Boundaries

- Only committed regular text files are inspected. Staged, unstaged and untracked work is outside the comparison. A clean map cannot establish that your current worktree is the same as the chosen head.
- Paths use forward slashes relative to the repository root. Use positive one-based line numbers. Renames are treated as deletion and addition. NUL-containing files, symlinks, submodules and blobs over 2 MiB are unsupported.
- Limits include 500 plan entries, 1,000 locations, 100 distinct paths, 4,096 characters per note and 2 MiB each for the plan and map.
- Use a trusted local repository with both commits present. Git external diff and text conversion are disabled. The CLI does not contact a model or submit anything. The report contains the plan labels, paths and your notes. Review it before sharing.
- A real changed line can still be irrelevant. The checker cannot infer correctness, detect a misleading note or replace behavioral tests. Keep verification results and human review tied to the same commit.

## Reproduce the tests

From this folder run `python -m unittest -v test_plan_evidence.py`. Tests use temporary repositories. The suite includes a stale map, an unchanged requirement, a deleted file, literal path characters, a dirty worktree and a deliberately false location. On the upstream release commit [522986d](https://github.com/obra/superpowers/commit/522986dabe61efd8bee711a6ffe30df679cf6195), compared to its first parent, the checker accepted `RELEASE-NOTES.md` line 3 as changed and rejected line 1. These checks evaluate the program. They do not measure agent behavior.

Original [Superpowers](https://github.com/obra/superpowers) © 2025 Jesse Vincent. Fork additions © 2026 Abdallah Mosulhy. Both are available under the [MIT license](https://github.com/abdallah-mosulhy/superpowers-evidence/blob/main/LICENSE).
