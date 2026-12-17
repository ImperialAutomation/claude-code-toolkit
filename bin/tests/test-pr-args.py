#!/usr/bin/env python3
"""Tests for bin/lib/pr_args.py, which reads the PR call out of a Bash command
for hook-escalation-check.sh (#452).

Run: python3 bin/tests/test-pr-args.py

The hook's own test drives the end-to-end cases (deny/allow per gap); these
cover the parser's reading rules one by one, including through main(), so the
exit codes the hook branches on are pinned too.
"""

import importlib.util
import io
import os
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

REPO_DIR = Path(__file__).resolve().parent.parent.parent
_spec = importlib.util.spec_from_file_location("pr_args", REPO_DIR / "bin" / "lib" / "pr_args.py")
pr_args = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(pr_args)

WRAP = "~/.claude/bin/git-push-pr-merge.sh"


class ParseTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.cwd = os.path.realpath(self._tmp.name)
        self.wt = os.path.join(self.cwd, "wt")
        os.mkdir(self.wt)

    def tearDown(self):
        self._tmp.cleanup()

    def parse(self, command):
        return pr_args.parse(command, self.cwd)

    def test_quoted_separators_stay_in_the_value(self):
        for title in ('"a & b"', "'a ; b'", '"a | b"', '"a && b"', '"a\nb"'):
            with self.subTest(title=title):
                got = self.parse(f"{WRAP} --repo /wt --title {title} --body-file pr.md")
                self.assertEqual(got[2:], ("/wt", "", "pr.md"))

    def test_glued_separator_ends_the_value(self):
        self.assertEqual(self.parse(f"{WRAP} --body-file pr.md;echo done")[4], "pr.md")
        self.assertEqual(self.parse(f"{WRAP} --repo /wt&&echo x")[2], "/wt")
        self.assertEqual(self.parse(f"{WRAP} --repo /wt|cat")[2], "/wt")

    def test_arguments_of_a_later_command_are_not_read(self):
        got = self.parse(f"{WRAP} --base main; gh pr list --repo other")
        self.assertEqual(got[2:4], ("", "main"))

    def test_redirect_is_no_separator(self):
        got = self.parse(f"{WRAP} 2>&1 --repo /wt > out.log --body-file pr.md")
        self.assertEqual(got[2:], ("/wt", "", "pr.md"))

    def test_option_spellings(self):
        got = self.parse("gh pr create -Rowner/name -B=main --body-file=pr.md")
        self.assertEqual(got[0], "gh")
        self.assertEqual(got[2:], ("owner/name", "main", "pr.md"))

    def test_last_value_wins(self):
        self.assertEqual(self.parse(f"{WRAP} --base a --base b")[3], "b")

    def test_value_of_another_option_is_not_read(self):
        self.assertEqual(self.parse(f"{WRAP} --title --repo --base main")[2:4], ("", "main"))

    def test_tilde_expands_in_repo_and_body_file(self):
        got = self.parse(f"{WRAP} --repo ~/wt --body-file ~/pr.md")
        self.assertEqual(got[2], os.path.expanduser("~/wt"))
        self.assertEqual(got[4], os.path.expanduser("~/pr.md"))

    def test_cd_and_env_move_the_cwd(self):
        self.assertEqual(self.parse(f"cd {self.wt} && {WRAP}")[1], self.wt)
        self.assertEqual(self.parse(f"env -C wt {WRAP}")[1], self.wt)
        self.assertEqual(self.parse(f"cd wt; gh pr create")[1], self.wt)
        self.assertEqual(self.parse(WRAP)[1], self.cwd)

    def test_prefixes_are_seen_through(self):
        for prefix in ("FOO=1 ", "rtk ", "rtk proxy "):
            with self.subTest(prefix=prefix):
                self.assertEqual(self.parse(f"{prefix}gh pr create --base main")[0], "gh")

    def test_heredoc_body_is_dropped(self):
        command = 'gh pr create --body "$(cat <<\'EOF\'\nIt\'s a "fix".\nEOF\n)" --base main'
        self.assertEqual(self.parse(command)[3], "main")
        command = f"{WRAP} --body-file - --base main <<EOF\nit's\nEOF\necho after"
        self.assertEqual(self.parse(command)[3:], ("main", "-"))

    def test_quoted_heredoc_marker_is_text(self):
        command = f"echo '<<X'\n{WRAP} --base main"
        self.assertEqual(self.parse(command)[3], "main")

    def test_backslash_newline_continues_the_call(self):
        command = f"{WRAP} --repo /wt \\\n  --base main \\\n  --body-file pr.md"
        self.assertEqual(self.parse(command)[2:], ("/wt", "main", "pr.md"))

    def test_apostrophe_in_double_quotes_keeps_continuation(self):
        command = f"{WRAP} --title \"it's\" \\\n  --base main"
        self.assertEqual(self.parse(command)[3], "main")

    def test_no_pr_call(self):
        for command in (
            "grep x bin/git-push-pr-merge.sh",
            'echo "x; gh pr create"',
            "gh pr list",
            "git status",
        ):
            with self.subTest(command=command):
                self.assertIsNone(self.parse(command))

    def test_unreadable(self):
        for command in (
            f'{WRAP} --title "unbalanced',
            f"cd - && {WRAP}",
            f"cd $HOME && {WRAP}",
            f"cd {self.cwd}/nowhere && {WRAP}",
            f"env -C nowhere {WRAP}",
        ):
            with self.subTest(command=command):
                with self.assertRaises(pr_args.Unreadable):
                    self.parse(command)

    def test_unfollowable_cd_after_the_call_does_not_matter(self):
        self.assertEqual(self.parse(f"{WRAP} --base main; cd -")[3], "main")


class MainTest(unittest.TestCase):
    def run_main(self, command):
        out = io.StringIO()
        with mock.patch("sys.stdin", io.StringIO(command)), \
                mock.patch("sys.argv", ["pr_args.py", "/"]), redirect_stdout(out):
            rc = pr_args.main()
        return rc, out.getvalue()

    def test_found_prints_five_lines(self):
        rc, out = self.run_main(f"{WRAP} --repo /wt --body-file pr.md")
        self.assertEqual(rc, pr_args.EXIT_FOUND)
        self.assertEqual(out.split("\n")[:5], ["wrapper", "/", "/wt", "", "pr.md"])

    def test_no_pr_call_prints_nothing(self):
        self.assertEqual(self.run_main("git status"), (pr_args.EXIT_NO_PR_CALL, ""))

    def test_unreadable_prints_the_reason(self):
        rc, out = self.run_main(f'{WRAP} --title "x')
        self.assertEqual(rc, pr_args.EXIT_UNREADABLE)
        self.assertIn("does not tokenize", out)


if __name__ == "__main__":
    unittest.main()
