#!/usr/bin/env python3
"""Read the PR-opening call out of a Bash command, the way the shell runs it.

Used by hook-escalation-check.sh, which must know which tree to check and which
body to read before it lets a PR open. A whitespace split got that wrong: a
separator inside a quoted title cut the arguments short (a fail open), and one
glued to a value became part of it (#452).

Usage:
    pr_args.py <cwd>        (the Bash command on stdin)

Output and exit status:
    0  five lines:
         1  "wrapper" (git-push-pr-merge.sh) or "gh" (gh pr create)
         2  the directory the call runs in: <cwd>, moved by `cd <dir>`
            segments before it and by an `env -C <dir>` prefix on it
         3  --repo / -R (empty without one)
         4  --base / -B (empty without one)
         5  --body-file / -F (empty without one)
       A leading `~` in lines 3 and 5 is expanded; relative paths are left
       for the caller to resolve against line 2.
    2  the command holds a PR call that cannot be read: it does not
       tokenize, a `cd` or `env -C` before it cannot be followed (`cd -`, a
       `$` expansion, a missing directory), or a value spans lines. The reason
       is printed on stdout.
    3  no segment is a PR call (the name only appears in an argument or a
       quoted string); nothing printed
Any other status is a crash, which the caller must treat as unreadable.

Tokenizing follows the shell: quotes keep a value whole, `;`, `&`, `|` and a
newline separate commands even when glued to a word, and a redirect such as
`2>&1` is no separator; a backslash-newline continues the line. Heredoc bodies are dropped first: they are data, and an
apostrophe in one must not unbalance the quotes of the rest. The first PR call
wins; for each option the last value wins, as the scripts apply them.
"""

import importlib.util
import os
import re
import shlex
import sys
from pathlib import Path

# The cd / env -C resolution of the commit-trailer hook, so both hooks follow a
# directory change the same way.
_CT_PATH = Path(__file__).parent / "commit_target.py"
_spec = importlib.util.spec_from_file_location("commit_target", _CT_PATH)
_ct = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_ct)

EXIT_FOUND = 0
EXIT_UNREADABLE = 2
EXIT_NO_PR_CALL = 3

WRAPPER = "git-push-pr-merge.sh"
GH = "gh"
GH_PR_CREATE = ("pr", "create")
KIND_WRAPPER = "wrapper"
KIND_GH = "gh"

# Characters the tokenizer splits on even without whitespace around them.
PUNCTUATION = ";&|<>\n"
# A punctuation token made only of these separates commands (`;`, `&&`, `|&`).
SEPARATOR_CHARS = set(";&|\n")
# A punctuation token holding one of these is a redirect (`>`, `2>&1`, `&>`);
# the word after it is its target, not an argument.
REDIRECT_CHARS = set("<>")

# Options read from the call: name -> output field. Each takes a value, as
# `--opt value`, `--opt=value` or, for a short one, `-Xvalue`.
REPO, BASE, BODY_FILE = "repo", "base", "body_file"
READ_OPTIONS = {
    "--repo": REPO, "-R": REPO,
    "--base": BASE, "-B": BASE,
    "--body-file": BODY_FILE, "-F": BODY_FILE,
}
# Options of either script that take a value not read here. Their value is
# skipped, so a title such as `--repo` is never read as an option.
SKIP_VALUE_OPTIONS = {
    "--title", "-t", "--body", "-b", "--head", "-H", "--assignee", "-a",
    "--label", "-l", "--milestone", "-m", "--project", "-p", "--reviewer",
    "-r", "--template", "-T", "--ci-timeout", "--ci-poll-interval", "--ci-grace",
}

# `<<WORD`, `<<-WORD`, `<<'WORD'`, `<<"WORD"`; not the here-string `<<<`.
HEREDOC_RE = re.compile(r"(?<!<)<<(-?)\s*(['\"]?)([A-Za-z_][A-Za-z0-9_]*)\2")


class Unreadable(Exception):
    pass


def join_continuations(command):
    """Remove each backslash-newline outside single quotes, as the shell does, so
    a call continued over several lines stays one command."""
    out, in_single, in_double, i = [], False, False, 0
    while i < len(command):
        char = command[i]
        if char == "\\" and not in_single and command[i + 1:i + 2] == "\n":
            i += 2
            continue
        if char == "\\" and not in_single:
            out.append(command[i:i + 2])
            i += 2
            continue
        if char == "'" and not in_double:
            in_single = not in_single
        elif char == '"' and not in_single:
            in_double = not in_double
        out.append(char)
        i += 1
    return "".join(out)


def _single_quoted_positions(line):
    """Indexes of `line` inside single quotes (not inside double quotes)."""
    inside, in_single, in_double, i = set(), False, False, 0
    while i < len(line):
        char = line[i]
        if char == "\\" and not in_single:
            i += 2
            continue
        if char == "'" and not in_double:
            in_single = not in_single
        elif char == '"' and not in_single:
            in_double = not in_double
        elif in_single:
            inside.add(i)
        i += 1
    return inside


def strip_heredoc_bodies(command):
    """Drop the body lines of every heredoc; keep each opening line and the
    lines after the terminator. An unterminated heredoc runs to the end. A `<<`
    inside single quotes is text, not a heredoc."""
    out = []
    lines = command.split("\n")
    i = 0
    while i < len(lines):
        line = lines[i]
        out.append(line)
        i += 1
        quoted = _single_quoted_positions(line)
        for match in HEREDOC_RE.finditer(line):
            if match.start() in quoted:
                continue
            word = match.group(3)
            while i < len(lines) and lines[i].strip() != word:
                i += 1
            i += 1  # the terminator line
    return "\n".join(out)


def split_segments(command):
    """Token lists of the commands in `command`, redirects removed."""
    lexer = shlex.shlex(strip_heredoc_bodies(join_continuations(command)), posix=True, punctuation_chars=PUNCTUATION)
    lexer.whitespace = " \t"
    lexer.whitespace_split = True
    try:
        tokens = list(lexer)
    except ValueError as exc:
        raise Unreadable(f"the command does not tokenize ({exc})")

    segments, current, skip_target = [], [], False
    for token in tokens:
        if token and set(token) <= SEPARATOR_CHARS:
            segments.append(current)
            current, skip_target = [], False
        elif token and set(token) & REDIRECT_CHARS and set(token) <= set(PUNCTUATION):
            skip_target = True
        elif skip_target:
            skip_target = False
        else:
            current.append(token)
    segments.append(current)
    return [s for s in segments if s]


def pr_call_kind(tokens):
    """(kind, arguments) when `tokens` (prefixes stripped) is a PR call."""
    if not tokens:
        return None
    name = os.path.basename(tokens[0])
    if name == WRAPPER:
        return KIND_WRAPPER, tokens[1:]
    if name == GH and tuple(tokens[1:3]) == GH_PR_CREATE:
        return KIND_GH, tokens[3:]
    return None


def read_options(args):
    values = {REPO: "", BASE: "", BODY_FILE: ""}
    i = 0
    while i < len(args):
        arg = args[i]
        name, eq, value = arg.partition("=")
        if name in READ_OPTIONS and eq:
            values[READ_OPTIONS[name]] = value
        elif arg in READ_OPTIONS:
            values[READ_OPTIONS[arg]] = args[i + 1] if i + 1 < len(args) else ""
            i += 1
        elif arg in SKIP_VALUE_OPTIONS:
            i += 1
        elif len(arg) > 2 and arg[:2] in READ_OPTIONS and not arg.startswith("--"):
            values[READ_OPTIONS[arg[:2]]] = arg[2:]
        i += 1
    return values


def parse(command, cwd):
    """(kind, cwd, repo, base, body_file) of the first PR call, or None.
    Raises Unreadable with the reason."""
    cd_error = None
    for segment in split_segments(command):
        try:
            moved = _ct._cd_target(segment, cwd)
        except _ct.Unresolvable as exc:
            cd_error = exc
            continue
        if moved is not None:
            cwd = moved
            continue
        chdirs, tokens = _ct._strip_env_chdir(segment)
        _, tokens = _ct._hook.strip_command_prefixes(tokens)
        call = pr_call_kind(tokens)
        if call is None:
            continue
        if cd_error is not None:
            raise Unreadable(f"a cd before the PR call cannot be followed ({cd_error})")
        if chdirs:
            try:
                cwd = _ct._resolve_dir(chdirs, cwd)
            except _ct.Unresolvable as exc:
                raise Unreadable(f"env -C before the PR call cannot be followed ({exc})")
        kind, args = call
        values = read_options(args)
        fields = (kind, cwd, os.path.expanduser(values[REPO]), values[BASE],
                  os.path.expanduser(values[BODY_FILE]))
        if any("\n" in field for field in fields):
            raise Unreadable("a value of the PR call spans lines")
        return fields
    return None


def main():
    cwd = sys.argv[1] if len(sys.argv) > 1 else os.getcwd()
    try:
        result = parse(sys.stdin.read(), cwd)
    except Unreadable as exc:
        print(exc)
        return EXIT_UNREADABLE
    if result is None:
        return EXIT_NO_PR_CALL
    print("\n".join(result))
    return EXIT_FOUND


if __name__ == "__main__":
    sys.exit(main())
