#!/usr/bin/env python3
"""
Standalone tests for pre-merge-verdict.py.

Run directly: python3 bin/tests/test-pre-merge-verdict.py

Hermetic: every run points PRE_MERGE_FINDINGS_LOG at a temp file, so the real
~/.claude/pre-merge-findings.tsv is never touched.

Covers every row of the verdict mapping (#295): escalation hit, UNVERIFIABLE
AC, runtime FAIL (HUMAN); /code-review finding with HIGH shadow severity,
/review HIGH/CRITICAL finding, failing test, NOT MET AC (BLOCKING); only
MEDIUM/LOW findings of either review (#374), nothing (APPROVE); a
review that meets both HUMAN and BLOCKING; approved escalations; the
measurement log rows; and the delta review (#506): a temp git repo with a
base and a head commit, findings outside `git diff <base>..<head>` dropped
before the verdict, and a delta git cannot compute failing closed.

When adding a case, check it actually constrains the script: break the rule
in pre-merge-verdict.py, confirm THIS test goes red, then revert.
"""

import importlib.util
import json
import os
import stat
import subprocess
import sys
import tempfile
from pathlib import Path

SCRIPT_PATH = Path(__file__).resolve().parent.parent / "pre-merge-verdict.py"

passed = 0
failed = 0


def check(name, condition):
    global passed, failed
    if condition:
        print(f"PASS: {name}")
        passed += 1
    else:
        print(f"FAIL: {name}")
        failed += 1


tmp = tempfile.TemporaryDirectory()
TMP = Path(tmp.name)
LOG = TMP / "logs" / "pre-merge-findings.tsv"
HEADER = "date\trepo\tpr_or_branch\tlocation\tshadow_severity\tverdict"


def run(payload, *args, log=LOG, raw=None, cwd=None):
    """Run the helper with payload on stdin; returns (CompletedProcess, parsed stdout)."""
    env = dict(os.environ, PRE_MERGE_FINDINGS_LOG=str(log), HOME=str(TMP / "home"))
    text = raw if raw is not None else json.dumps(payload)
    r = subprocess.run([sys.executable, str(SCRIPT_PATH), *args], env=env, input=text,
                       capture_output=True, text=True, cwd=cwd)
    try:
        out = json.loads(r.stdout)
    except ValueError:
        out = {}
    return r, out


def base(**sections):
    payload = {"repo": "owner/repo", "pr": 42}
    payload.update(sections)
    return payload


def verdict(payload):
    r, out = run(payload)
    return out.get("verdict") if r.returncode == 0 else f"exit {r.returncode}: {r.stderr.strip()}"


def finding(path="bin/x.sh", line=7, shadow="HIGH", summary="off by one"):
    return {"file": path, "line": line, "summary": summary,
            "failure_scenario": "loop skips the last item", "shadow_severity": shadow}


ESC_HIT = {"category": "interface", "file": "bin/old.sh", "reason": "deleted"}
SCOPE_HIT = {"category": "scope", "file": "-", "reason": "adds a --post flag the issue rules out"}

# --- the mapping, row by row -------------------------------------------------

print("--- HUMAN rows ---")
check("escalation hit (category 1-4) -> HUMAN",
      verdict(base(escalation={"hits": [ESC_HIT], "linked_issues": [{"number": 1, "labels": []}]}))
      == "HUMAN")
check("category 5 (scope) hit -> HUMAN",
      verdict(base(escalation={"hits": [SCOPE_HIT], "linked_issues": []})) == "HUMAN")
check("UNVERIFIABLE AC -> HUMAN",
      verdict(base(acceptance=[{"criterion": "works on prod", "status": "UNVERIFIABLE"},
                               {"criterion": "has tests", "status": "VERIFIED"}])) == "HUMAN")
check("runtime FAIL -> HUMAN",
      verdict(base(runtime=[{"check": "containers", "status": "FAIL", "detail": "db exited"}]))
      == "HUMAN")

print("--- BLOCKING rows ---")
check("/code-review finding with HIGH shadow severity -> BLOCKING",
      verdict(base(correctness_findings=[finding(shadow="HIGH")])) == "BLOCKING")
check("/code-review MEDIUM finding next to a HIGH one -> still BLOCKING",
      verdict(base(correctness_findings=[finding(shadow="MEDIUM"),
                                         finding(line=8, shadow="HIGH")])) == "BLOCKING")
check("/review HIGH finding -> BLOCKING",
      verdict(base(review_findings=[{"severity": "HIGH", "finding": "uncaught error",
                                     "location": "a.py:3"}])) == "BLOCKING")
check("/review CRITICAL finding -> BLOCKING",
      verdict(base(review_findings=[{"severity": "CRITICAL", "finding": "secret",
                                     "location": "b.py:1"}])) == "BLOCKING")
check("failing test -> BLOCKING",
      verdict(base(tests={"passed": 9, "failed": 1, "skipped": 0})) == "BLOCKING")
check("NOT MET AC -> BLOCKING",
      verdict(base(acceptance=[{"criterion": "logs rows", "status": "NOT MET"}])) == "BLOCKING")

print("--- APPROVE rows ---")
r, out = run(base(review_findings=[{"severity": "MEDIUM", "finding": "magic number", "location": "c.py:9"},
                                   {"severity": "LOW", "finding": "todo", "location": "c.py:10"},
                                   {"severity": "INFO", "finding": "note", "location": "-"}],
                  runtime=[{"check": "smoke", "status": "WARN"}, {"check": "alembic", "status": "SKIP"}],
                  tests={"passed": 3, "failed": 0, "skipped": 2},
                  acceptance=[{"criterion": "x", "status": "VERIFIED"}]))
check("only MEDIUM/LOW findings, WARN/SKIP runtime, green tests -> APPROVE",
      out.get("verdict") == "APPROVE")
check("MEDIUM/LOW findings are still listed under APPROVE",
      any("magic number" in f for f in out.get("listed_findings", []))
      and any("todo" in f for f in out.get("listed_findings", [])))
r, out = run(base(correctness_findings=[finding(shadow="MEDIUM", summary="edge case"),
                                        finding(line=8, shadow="LOW", summary="cosmetic")],
                  review_findings=[{"severity": "MEDIUM", "finding": "magic number", "location": "c.py:9"}],
                  tests={"passed": 3, "failed": 0, "skipped": 0},
                  acceptance=[{"criterion": "x", "status": "VERIFIED"}]))
check("only MEDIUM/LOW /code-review findings -> APPROVE (#374)", out.get("verdict") == "APPROVE")
check("MEDIUM/LOW /code-review findings are listed with location and shadow severity",
      any("bin/x.sh:7" in f and "edge case" in f and "shadow MEDIUM" in f
          for f in out.get("listed_findings", []))
      and any("bin/x.sh:8" in f and "cosmetic" in f and "shadow LOW" in f
              for f in out.get("listed_findings", [])))
check("MEDIUM/LOW /code-review findings are not blocking reasons", out.get("blocking_reasons") == [])
check("nothing at all -> APPROVE", verdict(base()) == "APPROVE")
check("review_event: APPROVE -> APPROVE, BLOCKING -> REQUEST_CHANGES",
      run(base())[1].get("review_event") == "APPROVE"
      and run(base(tests={"passed": 0, "failed": 1}))[1].get("review_event") == "REQUEST_CHANGES")
check("empty sections -> APPROVE",
      verdict(base(escalation={"hits": [], "linked_issues": []}, acceptance=[], runtime=[],
                   tests={"passed": 0, "failed": 0, "skipped": 0}, review_findings=[],
                   correctness_findings=[])) == "APPROVE")

print("--- HUMAN beats BLOCKING ---")
r, out = run(base(escalation={"hits": [ESC_HIT], "linked_issues": [{"number": 1, "labels": []}]},
                  correctness_findings=[finding()],
                  tests={"passed": 1, "failed": 2, "skipped": 0},
                  review_findings=[{"severity": "MEDIUM", "finding": "dup code", "location": "d.py:1"}]))
check("HUMAN and BLOCKING conditions together -> HUMAN", out.get("verdict") == "HUMAN")
check("HUMAN over BLOCKING -> review event COMMENT, not REQUEST_CHANGES",
      out.get("review_event") == "COMMENT")
check("the BLOCKING reasons stay listed under HUMAN",
      any("bin/x.sh:7" in b for b in out.get("blocking_reasons", []))
      and any("2 failed" in b for b in out.get("blocking_reasons", [])))
check("the HUMAN reason names the escalation",
      any("interface" in h and "bin/old.sh" in h for h in out.get("human_reasons", [])))
check("MEDIUM findings listed under HUMAN too",
      any("dup code" in f for f in out.get("listed_findings", [])))

print("--- escalation approvals ---")
r, out = run(base(escalation={"hits": [ESC_HIT],
                              "linked_issues": [{"number": 1, "labels": ["approved:interface", "bug"]},
                                                {"number": 2, "labels": ["approved:interface"]}]}))
check("hit approved on every linked issue -> not HUMAN", out.get("verdict") == "APPROVE")
check("an approved hit is reported as approved",
      any("bin/old.sh" in a for a in out.get("approved_escalations", [])))
check("hit approved on only one of two linked issues -> HUMAN",
      verdict(base(escalation={"hits": [ESC_HIT],
                               "linked_issues": [{"number": 1, "labels": ["approved:interface"]},
                                                 {"number": 2, "labels": []}]})) == "HUMAN")
check("approval for another category does not count",
      verdict(base(escalation={"hits": [ESC_HIT],
                               "linked_issues": [{"number": 1, "labels": ["approved:global"]}]}))
      == "HUMAN")
check("no linked issue: nothing can approve -> HUMAN",
      verdict(base(escalation={"hits": [ESC_HIT], "linked_issues": []})) == "HUMAN")
check("scope (category 5) is never approvable by label",
      verdict(base(escalation={"hits": [SCOPE_HIT],
                               "linked_issues": [{"number": 1, "labels": ["approved:scope"]}]}))
      == "HUMAN")

print("--- follow-up findings (#379) ---")
r, out = run(base(correctness_findings=[dict(finding(shadow="HIGH", summary="redirect gap"),
                                             followup="lib/live-checkout.sh:redirect-gap")],
                  review_findings=[{"severity": "CRITICAL", "finding": "old hint edge case",
                                    "location": "e.py:2", "followup": "PRRT_abc"}],
                  tests={"passed": 1, "failed": 0, "skipped": 0}))
check("a HIGH/CRITICAL finding marked followup does not block -> APPROVE",
      r.returncode == 0 and out.get("verdict") == "APPROVE" and out.get("blocking_reasons") == [])
check("follow-up findings are in followup_findings with their key, not in listed_findings",
      len(out.get("followup_findings", [])) == 2
      and any("redirect gap" in f and "lib/live-checkout.sh:redirect-gap" in f
              for f in out.get("followup_findings", []))
      and any("old hint edge case" in f and "PRRT_abc" in f for f in out.get("followup_findings", []))
      and out.get("listed_findings") == [])
r, out = run(base(correctness_findings=[dict(finding(shadow="HIGH", summary="out of scope"),
                                             followup="k1"),
                                        finding(line=9, shadow="HIGH", summary="in scope")]))
check("a follow-up next to an in-scope HIGH finding: still BLOCKING on the in-scope one only",
      out.get("verdict") == "BLOCKING" and len(out.get("blocking_reasons", [])) == 1
      and "in scope" in out["blocking_reasons"][0])
check("no follow-up -> followup_findings is an empty list", run(base())[1].get("followup_findings") == [])
r, out = run(base(correctness_findings=[dict(finding(shadow="HIGH"), followup="k1"),
                                        dict(finding(line=8, shadow="MEDIUM"), followup="k2"),
                                        finding(line=9, shadow="LOW")]))
check("follow-ups of any severity count as routed, not as downgraded",
      out.get("correctness", {}).get("followups") == 2
      and out.get("correctness", {}).get("downgraded") == 1)
check("the report line names the follow-ups",
      out.get("correctness", {}).get("line")
      == "1 of 3 correctness findings downgraded (MEDIUM/LOW: listed, not blocking), "
         "2 routed to follow-ups (not blocking)")
for bad in ("", "  ", 3, True):
    r, out = run(base(correctness_findings=[dict(finding(), followup=bad)]))
    check(f"followup {bad!r}: exit 2, no verdict", r.returncode == 2 and out == {})

print("--- shadow severity count ---")
r, out = run(base(correctness_findings=[finding(shadow="HIGH"), finding(line=8, shadow="MEDIUM"),
                                        finding(line=9, shadow="LOW")]))
check("downgrade count: MEDIUM and LOW are downgraded",
      out.get("correctness", {}).get("downgraded") == 2 and out.get("correctness", {}).get("total") == 3)
check("report line wording",
      out.get("correctness", {}).get("line")
      == "2 of 3 correctness findings downgraded (MEDIUM/LOW: listed, not blocking)")
check("no follow-ups: followups 0", out.get("correctness", {}).get("followups") == 0)
check("one HIGH among MEDIUM/LOW findings -> BLOCKING", out.get("verdict") == "BLOCKING")
check("only the HIGH correctness finding is a blocking reason",
      len(out.get("blocking_reasons", [])) == 1
      and "shadow HIGH" in out.get("blocking_reasons", [""])[0])
check("the MEDIUM and LOW correctness findings are listed",
      sum("shadow MEDIUM" in f or "shadow LOW" in f for f in out.get("listed_findings", [])) == 2)

print("--- measurement log ---")
if LOG.exists():
    LOG.unlink()
r, out = run(base(pr=295, correctness_findings=[finding(path="bin/a.py", line=12, shadow="MEDIUM"),
                                                finding(path="bin/b\tc.py", line=None, shadow="HIGH")]))
rows = LOG.read_text().splitlines() if LOG.exists() else []
check("new log: header first", rows[:1] == [HEADER])
check("one row per /code-review finding", len(rows) == 3)
first = rows[1].split("\t") if len(rows) > 1 else []
check("row fields: repo, PR, file:line, shadow severity, verdict",
      first[1:] == ["owner/repo", "295", "bin/a.py:12", "MEDIUM", "BLOCKING"])
check("row date is a UTC timestamp", len(first) > 0 and first[0].endswith("Z") and "T" in first[0])
second = rows[2].split("\t") if len(rows) > 2 else []
check("a tab in a field cannot add a column; no line gives just the file",
      len(second) == 6 and second[3] == "bin/b c.py")
check("helper output reports the rows written",
      out.get("log", {}).get("rows") == 2 and out.get("log", {}).get("written") is True)

r, out = run(base(branch="issue-295-x", pr=None, correctness_findings=[finding()],
                  escalation={"hits": [SCOPE_HIT], "linked_issues": []}))
rows = LOG.read_text().splitlines()
check("existing log: no second header", rows.count(HEADER) == 1 and len(rows) == 4)
check("without a PR the branch takes its place, verdict of the run logged",
      rows[3].split("\t")[2] == "issue-295-x" and rows[3].split("\t")[5] == "HUMAN")

before = LOG.read_text()
run(base(review_findings=[{"severity": "HIGH", "finding": "h", "location": "a:1"}]))
check("/review findings are not logged", LOG.read_text() == before)

os.chmod(LOG, 0o600)
run(base(correctness_findings=[finding()]))
check("appending keeps the log's file mode", stat.S_IMODE(LOG.stat().st_mode) == 0o600)

blocked = TMP / "not-a-dir"
blocked.write_text("x")
r, out = run(base(correctness_findings=[finding()]), log=blocked / "log.tsv")
check("unwritable log: verdict still printed, exit 0", r.returncode == 0 and out.get("verdict") == "BLOCKING")
check("unwritable log: warning on stderr, written false",
      "warning" in r.stderr and out.get("log", {}).get("written") is False)

r, out = run(base(), "--input", str(TMP / "none.json"))
check("--input of a missing file: exit 2", r.returncode == 2)
payload_file = TMP / "gates.json"
payload_file.write_text(json.dumps(base(tests={"passed": 0, "failed": 1})))
r, out = run(None, "--input", str(payload_file), raw="")
check("--input reads the file instead of stdin", out.get("verdict") == "BLOCKING")

print("--- invalid input fails closed ---")
for name, payload in [
    ("not JSON", None),
    ("top level not an object", []),
    ("unknown top-level key (typo)", base(acceptence=[])),
    ("unknown AC status", base(acceptance=[{"criterion": "x", "status": "UNVERIFIED"}])),
    ("unknown runtime status", base(runtime=[{"check": "x", "status": "BROKEN"}])),
    ("unknown review severity", base(review_findings=[{"severity": "SEVERE", "finding": "x"}])),
    ("correctness finding without shadow severity",
     base(correctness_findings=[{"file": "a", "line": 1, "summary": "s"}])),
    ("correctness finding with an invalid shadow severity",
     base(correctness_findings=[finding(shadow="CRITICAL")])),
    ("correctness finding without file", base(correctness_findings=[{"shadow_severity": "LOW"}])),
    ("negative failed count", base(tests={"passed": 1, "failed": -1})),
    ("escalation hit without category", base(escalation={"hits": [{"file": "x"}]})),
    ("neither pr nor branch", {"repo": "o/r"}),
]:
    r, out = run(payload, raw="{not json" if payload is None else None)
    check(f"{name}: exit 2, no verdict", r.returncode == 2 and "verdict" not in out)

print("--- delta review (#506) ---")
REPO = TMP / "delta-repo"
REPO.mkdir()


def git(*args):
    """git in the delta repo, without the user's hooks, signing or identity."""
    return subprocess.run(["git", "-c", "core.hooksPath=/dev/null", "-c", "commit.gpgsign=false",
                           "-c", "user.name=t", "-c", "user.email=t@example.com", *args],
                          cwd=REPO, capture_output=True, text=True, check=True).stdout.strip()


def commit(files, message):
    for name, text in files.items():
        (REPO / name).parent.mkdir(parents=True, exist_ok=True)
        (REPO / name).write_text(text)
    git("add", "-A")
    git("commit", "-q", "-m", message)
    return git("rev-parse", "HEAD")


git("init", "-q")
lines = [f"l{n}" for n in range(1, 11)]
BASE = commit({"bin/x.sh": "\n".join(lines) + "\n", "gone.py": "a\nb\nc\n"}, "base")
changed = lines[:2] + ["L3 changed"] + lines[3:] + ["l11 added", "l12 added"]
del changed[6]                                   # l7 removed: no new line there
HEAD = commit({"bin/x.sh": "\n".join(changed) + "\n", "a b.py": "one\ntwo\n",
               "gone.py": "a\nc\n"}, "head")
# Delta lines: bin/x.sh 3, 10, 11 (l11, l12 after the removal of l7) and 6, 7 (around
# that removal); "a b.py" 1, 2; gone.py 1, 2 (around its pure removal, @@ -2 +1,0 @@).
DELTA = {"base": BASE, "head": HEAD}


def delta_run(**sections):
    return run(base(delta=DELTA, **sections), cwd=REPO)


r, out = delta_run(correctness_findings=[finding(line=5, shadow="HIGH", summary="old code")])
check("delta: a HIGH outside the delta does not block -> APPROVE",
      r.returncode == 0 and out.get("verdict") == "APPROVE" and out.get("blocking_reasons") == [])
check("delta: a dropped finding is not listed either", out.get("listed_findings") == [])
check("delta: the output reports base, head and the dropped count",
      out.get("delta", {}).get("base") == BASE and out.get("delta", {}).get("head") == HEAD
      and out.get("delta", {}).get("dropped") == 1)
check("delta: the report line names the count and the range",
      out.get("delta", {}).get("line")
      == f"1 findings outside {BASE}..{HEAD} dropped (delta review)")
r, out = delta_run(correctness_findings=[finding(line=3, shadow="HIGH", summary="changed line")])
check("delta: a HIGH on a changed line blocks -> BLOCKING",
      out.get("verdict") == "BLOCKING" and out.get("delta", {}).get("dropped") == 0)
r, out = delta_run(correctness_findings=[finding(line=11, shadow="HIGH", summary="added line")])
check("delta: a HIGH on an added line (shifted by a removal above) blocks",
      out.get("verdict") == "BLOCKING")
for at in (1, 2):
    r, out = delta_run(correctness_findings=[finding(path="gone.py", line=at, shadow="HIGH")])
    check(f"delta (#515): a pure removal keeps a finding at line {at}, next to the deletion point",
          out.get("verdict") == "BLOCKING")
r, out = delta_run(correctness_findings=[finding(line=8, shadow="HIGH")])
check("delta (#515): a removal inside a file adds only the lines around it",
      out.get("verdict") == "APPROVE")
r, out = delta_run(correctness_findings=[finding(line=7, shadow="HIGH")])
check("delta (#515): the line after a removal inside a file is in the delta",
      out.get("verdict") == "BLOCKING")
r, out = delta_run(review_findings=[
    {"severity": "HIGH", "finding": "in a spaced path", "location": "a b.py:2"},
    {"severity": "CRITICAL", "finding": "outside", "location": "bin/x.sh:1"},
    {"severity": "HIGH", "finding": "no line", "location": "-"},
    {"severity": "HIGH", "finding": "file only", "location": "bin/x.sh"},
    {"severity": "LOW", "finding": "kept low", "location": "bin/x.sh:10"}])
blocking = out.get("blocking_reasons", [])
check("delta: a /review finding counts by its file:line location (a path with a space too)",
      out.get("verdict") == "BLOCKING" and any("in a spaced path" in t for t in blocking))
check("delta (#515 D1): a /review finding without a line is kept when its path is in the delta, "
      "or when it names no path ('-')",
      any("file only" in t for t in blocking) and any("no line" in t for t in blocking)
      and len(blocking) == 3)
check("delta: a /review finding on an unchanged line is dropped",
      out.get("delta", {}).get("dropped") == 1
      and [f for f in out.get("listed_findings", []) if "kept low" in f] != []
      and not any("outside" in t for t in blocking + out.get("listed_findings", [])))
r, out = delta_run(review_findings=[
    {"severity": "CRITICAL", "finding": "changed path", "location": "bin/x.sh"},
    {"severity": "CRITICAL", "finding": "unchanged path", "location": "untouched.py"},
    {"severity": "CRITICAL", "finding": "no path", "location": "-"},
    {"severity": "CRITICAL", "finding": "empty location", "location": ""}])
blocking = out.get("blocking_reasons", [])
check("delta (#515): a lineless CRITICAL on a changed path blocks",
      out.get("verdict") == "BLOCKING" and any("changed path" in t for t in blocking))
check("delta (#515): a lineless finding at an unchanged path is dropped, one without a path kept",
      out.get("delta", {}).get("dropped") == 1 and not any("unchanged path" in t for t in blocking)
      and any("no path" in t for t in blocking) and any("empty location" in t for t in blocking))
r, out = delta_run(correctness_findings=[finding(line=None, shadow="HIGH")])
check("delta (#515): a /code-review finding without a line on a changed file is kept",
      out.get("verdict") == "BLOCKING" and out.get("delta", {}).get("dropped") == 0)
r, out = delta_run(correctness_findings=[finding(path="untouched.py", line=None, shadow="HIGH")])
check("delta: a /code-review finding without a line on an unchanged file is dropped",
      out.get("verdict") == "APPROVE" and out.get("delta", {}).get("dropped") == 1)
r, out = delta_run(correctness_findings=[finding(line=3, shadow="MEDIUM"),
                                         finding(line=4, shadow="MEDIUM")])
check("delta: the correctness count covers only the kept findings",
      out.get("correctness", {}).get("total") == 1)
if LOG.exists():
    LOG.unlink()
delta_run(correctness_findings=[finding(line=3, shadow="MEDIUM"), finding(line=4, shadow="HIGH")])
rows = LOG.read_text().splitlines() if LOG.exists() else []
check("delta: only the kept findings are logged", len(rows) == 2 and "bin/x.sh:3" in rows[1])
r, out = run(base(correctness_findings=[finding(line=5, shadow="HIGH")]), cwd=REPO)
check("no delta: nothing dropped and no 'delta' key",
      out.get("verdict") == "BLOCKING" and "delta" not in out)

# The user's diff config must not move the paths (#515): with diff.noprefix a
# file under b/ would lose its own directory, with mnemonicPrefix every path.
spec = importlib.util.spec_from_file_location("pre_merge_verdict", SCRIPT_PATH)
V = importlib.util.module_from_spec(spec)
spec.loader.exec_module(V)
check("delta (#515): a pure deletion hunk @@ -10,2 +9,0 @@ gives lines 9 and 10",
      V.patch_lines("@@ -10,2 +9,0 @@\n-a\n-b", deletion_points=True) == {9, 10})
check("delta (#515): a deletion at the top of a file (+0,0) gives line 1 only",
      V.patch_lines("@@ -1,2 +0,0 @@\n-a\n-b", deletion_points=True) == {1})
check("without deletion_points (inline comment positions) a pure deletion gives no line",
      V.patch_lines("@@ -10,2 +9,0 @@\n-a\n-b") == set())
NOPREFIX_BASE = commit({"b/y.py": "one\ntwo\n"}, "b dir base")
NOPREFIX_HEAD = commit({"b/y.py": "one\nTWO\n"}, "b dir head")
for key, value in (("diff.noprefix", "true"), ("diff.mnemonicPrefix", "true")):
    git("config", key, value)
    r, out = run(base(delta={"base": NOPREFIX_BASE, "head": NOPREFIX_HEAD},
                      correctness_findings=[finding(path="b/y.py", line=2, shadow="HIGH")]), cwd=REPO)
    check(f"delta (#515): with {key}=true a finding in b/y.py on a changed line is kept",
          out.get("verdict") == "BLOCKING" and out.get("delta", {}).get("dropped") == 0)
    git("config", "--unset", key)

for name, delta in [("a ref instead of a sha", {"base": "main", "head": HEAD}),
                    ("no head", {"base": BASE}),
                    ("an extra key", {"base": BASE, "head": HEAD, "tail": BASE}),
                    ("not an object", [BASE, HEAD]),
                    ("a sha git does not know", {"base": "0" * 40, "head": HEAD})]:
    r, out = run(base(delta=delta, correctness_findings=[finding()]), cwd=REPO)
    check(f"delta with {name}: exit 2, no verdict", r.returncode == 2 and "verdict" not in out)
r, out = run(base(delta=DELTA), cwd=TMP)
check("delta outside a git repository: exit 2, the error names the delta",
      r.returncode == 2 and "delta" in r.stderr)

print("--- CLI ---")
r = subprocess.run([sys.executable, str(SCRIPT_PATH), "--help"], capture_output=True, text=True)
check("--help exits 0", r.returncode == 0)
check("--help names the exit codes and the log override",
      "Exit codes" in r.stdout and "PRE_MERGE_FINDINGS_LOG" in r.stdout)
check("--help documents the delta key and the dropped count",
      '"delta"' in r.stdout and "git diff <base>..<head>" in r.stdout and '"dropped"' in r.stdout)

tmp.cleanup()

print(f"\nResults: {passed} passed, {failed} failed")
sys.exit(1 if failed else 0)
