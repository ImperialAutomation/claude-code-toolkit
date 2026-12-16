#!/usr/bin/env python3
"""
PreToolUse hook for Claude Code — auto-approves safe Bash commands.

Permission matching only checks the first token of a command. Compound
shapes (cd-prefixed, ;-chains, && chains with a harmless segment, command
substitution, env-var prefixes, a model-typed `rtk` prefix) defeat that matching and fall through to a
permission prompt even when every actual command in them is already
allowlisted. This hook tokenizes the full command with shlex and approves
it only when every segment is provably safe.

Fails open to the normal prompt, never to approval: any parse error or
unrecognized segment exits 0 without a decision.
"""

import json
import os
import re
import shlex
import sys
from collections import namedtuple

PROJECTS_ROOT = os.path.expanduser("~/Projects")
CLAUDE_HOME = os.path.expanduser("~/.claude")
CLAUDE_BIN = os.path.join(CLAUDE_HOME, "bin")

# Commands already unconditionally allowed standalone in settings.json,
# plus echo/sleep/test/true for harmless chain glue. Never `source`, `.` or
# xdg-open: each runs code chosen by its argument (a shell file, a .desktop
# file's Exec= line), and none was ever used as a command (#133).
ALLOWLIST = {
    "gh", "git", "npm", "npx", "docker",
    "cat", "grep", "find", "head", "tail", "ls",
    "wc", "sort", "echo", "printf", "mkdir", "cp",
    "mv", "chmod", "tee", "python", "ruff", "uv",
    "mypy", "pytest", "alembic",
    "markitdown", "sleep", "test", "true",
}

# Bare "&" can never actually reach this set as its own token since & was
# removed from _tokenize's punctuation_chars (see that docstring) — kept
# here so a background operator glued to punctuation_chars again in the
# future still splits correctly without needing to touch this set too.

# Bare venv-tool names a project's own .venv/bin/<name> may invoke — matched
# against the LAST path component so both "backend/.venv/bin/mypy" (relative,
# post-cd-strip) and an absolute "/home/.../backend/.venv/bin/mypy" resolve
# the same way. Deliberately the same set already trusted as bare ALLOWLIST
# tokens (python/ruff/uv/mypy/pytest/alembic) — a .venv/bin/ prefix does not
# change what the tool itself can do, only how it's invoked (CLAUDE.md's
# documented "absolute venv paths don't match Bash(*/python *)" gap).
_VENV_BIN_TOOLS = {"python", "ruff", "uv", "mypy", "pytest", "alembic"}


def _is_venv_bin_token(token):
    """True if `token` ends in .venv/bin/<trusted-tool>, any path prefix."""
    normalized = token.replace(os.sep, "/")
    parts = normalized.split("/")
    if len(parts) < 3:
        return False
    tool, bin_dir, venv_dir = parts[-1], parts[-2], parts[-3]
    return venv_dir == ".venv" and bin_dir == "bin" and tool in _VENV_BIN_TOOLS


SEGMENT_SEPARATORS = {"&&", "||", ";", "|", "&", "\n"}

ENV_ASSIGNMENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")

# Environment variables that make an allowlisted command load or run arbitrary
# code: `PAGER="sh -c id" git log` is the env-var spelling of the
# `git -c core.pager=...` attack _DANGEROUS_GIT_CONFIG_KEYS refuses, and
# `LD_PRELOAD=/tmp/x.so ls` turns any approved binary into a loader. Their
# assignment is never stripped, so the segment keeps an unapprovable first
# token and falls through to the prompt.
#
# A denylist, not an allowlist: over ~21k real transcript Bash calls, the
# env prefixes agents set are nearly all project-specific (ACME_*, POSTGRES_*,
# TOKEN), so an allowlist would prompt on almost all legitimate use. Whole
# families are matched by prefix because single names keep lagging behind
# (GIT_DIR and GIT_CONFIG_GLOBAL point git at an attacker's config, whose
# core.fsmonitor then runs on `git status`). Matching ignores case: npm reads
# its config case-insensitively, and for the rest a lowercase lookalike costs
# at most a prompt.
#
# The DOCKER_* names do not load code into the local process, but they send an
# approved `docker` command to another daemon or credential store, which
# _is_safe_docker_invocation (a flag check) cannot see.
_DANGEROUS_ENV_NAMES = frozenset({
    "PATH", "PAGER", "MANPAGER", "LESSOPEN", "LESSCLOSE", "EDITOR", "VISUAL",
    "BROWSER", "GH_BROWSER", "GH_PAGER", "GH_EDITOR", "SSH_ASKPASS",
    "SHELL", "BASH_ENV", "ENV", "PROMPT_COMMAND", "IFS",
    "GCONV_PATH", "PYTHONPATH", "PYTHONSTARTUP", "PYTHONHOME", "NODE_OPTIONS",
    "NODE_PATH", "PERL5OPT", "PERL5LIB", "RUBYOPT",
    "DOCKER_HOST", "DOCKER_CONTEXT", "DOCKER_CONFIG",
})
_DANGEROUS_ENV_PREFIXES = ("LD_", "DYLD_", "GIT_", "NPM_CONFIG_")


def is_dangerous_env_assignment(token):
    """True if `token` is a VAR=value assignment of a code-loading variable."""
    if not ENV_ASSIGNMENT_RE.match(token):
        return False
    name = token.split("=", 1)[0].upper()
    return name in _DANGEROUS_ENV_NAMES or name.startswith(_DANGEROUS_ENV_PREFIXES)


def _tokenize(command):
    """Tokenize `command` with &&, ||, ;, |, and newline as standalone
    punctuation tokens.

    Raises ValueError on unparseable input (unbalanced quotes, etc.) — the
    caller must treat that as "fall through to the prompt", never approval.

    Newline is deliberately pulled OUT of shlex's default whitespace set and
    into punctuation_chars: bash treats a bare newline as a statement
    separator exactly like ";", but shlex's default whitespace_split mode
    silently swallows it, which let an unrelated, unvalidated command ride
    along after a newline and still get the whole compound command
    approved. A newline still stays glued inside a quoted token (shlex's
    quote handling takes priority over punctuation splitting), so
    `echo "line1\nline2"` is unaffected — only a *bare* newline splits.

    A bare `&` is deliberately EXCLUDED from punctuation_chars (unlike &&,
    which stays split via the two-char punctuation run). Fd-redirects like
    `2>&1` / `1>&2` are extremely common in agent-generated commands and
    contain a glued `&` with no surrounding whitespace; shlex only splits
    punctuation_chars at token boundaries, so keeping `&` out of that set
    leaves `2>&1` as a single token while `&&` (whitespace-delimited on
    both sides in practice) still tokenizes as its own two-char punctuation
    run. The cost: a real background operator (`cmd &`) no longer acts as
    a segment separator — it rides along as a trailing word in the same
    segment instead of splitting into a new one. That is safe here: only
    the segment's first token is ever checked against the allowlist, so an
    inert trailing `&` token changes no safety decision, and any command
    genuinely appended after it would need its own `&&`/`;`/`|` to run as
    a separate statement, which still splits correctly.
    """
    lexer = shlex.shlex(command, posix=True, punctuation_chars="|;\n")
    lexer.whitespace = " \t"
    lexer.whitespace_split = True
    return list(lexer)


def split_segments(command):
    """Split `command` into token-list segments on &&, ||, ;, |, &, newline.

    Returns a list of token lists (one per segment). Raises ValueError on
    unparseable input — see _tokenize.
    """
    tokens = _tokenize(command)

    segments = []
    current = []
    for token in tokens:
        if token in SEGMENT_SEPARATORS:
            segments.append(current)
            current = []
        else:
            current.append(token)
    segments.append(current)

    return [s for s in segments if s]


def has_command_substitution(segment_tokens):
    """True if any token in a segment contains $( or a backtick.

    Checks token substrings rather than requiring an exact "$(" or "$"
    token, since where "(" falls glued to "$(cat" vs split into separate
    "$"/"(" tokens depends on which characters are in punctuation_chars —
    substring matching is robust to either tokenization. Catches both
    `$(...)` and legacy backtick substitution.
    """
    for token in segment_tokens:
        if "`" in token or "$(" in token or token == "$":
            return True
    return False


def has_heredoc(segment_tokens):
    """True if a segment uses << or <<< — shlex doesn't reject these (it
    tokenizes the body as plain words), but a heredoc body can smuggle
    arbitrary content into any command, so it is never auto-approved."""
    return "<<" in segment_tokens or "<<<" in segment_tokens


def has_process_substitution(segment_tokens):
    """True if a segment uses process substitution: >(...) or <(...).

    This spawns a subshell running an arbitrary command wired to a pipe —
    a full command-execution vector riding on an allowlisted first token
    like `echo` or `cat`. shlex glues "<(" / ">(" to the following word
    (e.g. "<(echo"), so this checks substrings, not standalone tokens.
    """
    for token in segment_tokens:
        if "<(" in token or ">(" in token:
            return True
    return False


def strip_env_prefix(segment_tokens):
    """Drop leading VAR=value tokens (e.g. `FOO=bar git status` -> `git status`).

    Stops at a dangerous assignment (is_dangerous_env_assignment): that token
    then stays the segment's first token, which no allowlist names, so the
    segment is not approved. This also keeps an assignment-only segment like
    `PATH=/tmp/evil:$PATH;` from reducing to empty, i.e. to "safe".
    """
    i = 0
    while (
        i < len(segment_tokens)
        and ENV_ASSIGNMENT_RE.match(segment_tokens[i])
        and not is_dangerous_env_assignment(segment_tokens[i])
    ):
        i += 1
    return segment_tokens[i:]


def _strip_trailing_redirect_to_devnull(tokens):
    """Drop a single trailing `2>/dev/null`-style redirect glued to `cd`.

    `cd X 2>/dev/null; real-command ...` puts the redirect on the cd
    itself, not on a following command — but shlex tokenizes it as a
    plain word following the path, so after dropping `cd <dir>` the
    segment would otherwise end with a lone `N>/dev/null` token that
    looks like (and is treated as) the segment's first/only token. Only
    strips a redirect to /dev/null specifically (the overwhelmingly
    common "silence errors" idiom on a cd) — a redirect to a real file
    is left in place, which keeps the segment unrecognized/unsafe rather
    than silently approving an unreviewed file write.
    """
    if tokens and re.fullmatch(r"\d*>/dev/null", tokens[-1]):
        return tokens[:-1]
    return tokens


def _is_inside_projects_root(path):
    """True if `path` resolves to ~/Projects or something under it.

    Normalizes with abspath (not just expanduser) so a traversal like
    "~/Projects/x/../../etc" is resolved to its real target before the
    prefix check, instead of matching on the raw string. A RELATIVE path
    resolves against this hook's own working directory, which is not the
    one the command will run in — so it can never be proven inside the
    root and is rejected outright.
    """
    if not os.path.isabs(os.path.expanduser(path)):
        return False

    target = os.path.abspath(os.path.expanduser(path))
    return target == PROJECTS_ROOT or target.startswith(PROJECTS_ROOT + os.sep)


def strip_cd_prefix(segment_tokens):
    """Drop a leading `cd <dir>` when <dir> resolves inside ~/Projects.

    A cd into anywhere else (e.g. /etc, ~, a symlinked escape) is left
    in place, which means the segment's first token stays "cd" — "cd" is
    not in ALLOWLIST, so the segment (and the whole command) will not be
    approved. This is deliberate: only cd's the user's own project tree
    are considered safe to see through.
    """
    if len(segment_tokens) < 2 or segment_tokens[0] != "cd":
        return segment_tokens

    if _is_inside_projects_root(segment_tokens[1]):
        return _strip_trailing_redirect_to_devnull(segment_tokens[2:])
    return segment_tokens


# --- env -C <dir> / env -u NAME <cmd> -------------------------------------------
# The sanctioned replacement for `cd <dir> && <cmd>` where the command genuinely
# needs its working directory (a script reading ./.env, npx resolving config
# from cwd). It is one command, so permission matching works on it normally.
#
# It cannot just be allowlisted as `Bash(env -C *)`: that would allow every
# command behind an env prefix. Approval therefore requires BOTH halves — the
# directory inside ~/Projects, AND the command after it approved on its own
# merits by the very same rules. Every guard the hook applies elsewhere (git -c,
# find -exec, command substitution) still applies, because the remainder is run
# back through the normal segment check rather than trusted.
#
# `env -u NAME` (unset a variable) is seen through the same way: removing a
# variable cannot load code, so it is no riskier than the VAR=value the hook
# already strips. Every other env option (-i, -S/--split-string, -0, --, ...)
# is not, and leaves `env` in place.
#
# `env VAR=val... <cmd>` without -C or -u rides the same function: it is the
# bare `VAR=val... <cmd>` form with an extra word in front.
#
# Two quirks of env's own parsing matter. Option parsing stops at the first
# assignment, so in `env FOO=1 -u X cmd` env tries to exec `-u`; an unset after
# an assignment is refused rather than judged as something that never runs
# (`env FOO=1 -C <dir> cmd` stays accepted, as it always was). And env treats
# EVERY leading argument containing "=" as an assignment, not just a valid
# VAR=value: in `env FOO=1 ~/.claude/bin/x=y curl evil` it exports
# `~/.claude/bin/x=y` and runs curl. A command word containing "=" is
# therefore refused.

ENV_COMMAND = "env"
ENV_CHDIR_OPTION = ("-C", "--chdir")
ENV_UNSET_OPTION = ("-u", "--unset")
ENV_VAR_NAME_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


def _env_option_value(args, index, option):
    """If args[index] is `option` (a (short, long) pair) in any of its
    spellings — `-X v`, `-Xv`, `--long v`, `--long=v` — return (value,
    tokens consumed); otherwise None. A missing value comes back as ""."""
    short, long = option
    arg = args[index]
    if arg in option:
        return (args[index + 1], 2) if index + 1 < len(args) else ("", 1)
    if arg.startswith(long + "="):
        return arg[len(long) + 1:], 1
    if arg.startswith(short) and not arg.startswith("--"):
        return arg[len(short):], 1
    return None


def _parse_env_arguments(args):
    """Walk the arguments of an `env` invocation up to its command.

    Returns the index of the command in `args`, or None when an argument is
    not one the hook trusts: an unknown option, a dangerous assignment, an
    unset without a valid name or after an assignment, a -C directory outside
    ~/Projects, or a command word containing "=".
    """
    index = 0
    seen_assignment = False
    while index < len(args):
        arg = args[index]
        if ENV_ASSIGNMENT_RE.match(arg):
            if is_dangerous_env_assignment(arg):
                return None
            seen_assignment = True
            index += 1
            continue

        unset = _env_option_value(args, index, ENV_UNSET_OPTION)
        chdir = _env_option_value(args, index, ENV_CHDIR_OPTION)
        if unset is not None:
            name, consumed = unset
            if seen_assignment or not ENV_VAR_NAME_RE.fullmatch(name):
                return None
        elif chdir is not None:
            directory, consumed = chdir
            if not directory or not _is_inside_projects_root(directory):
                return None
        elif arg.startswith("-") or "=" in arg:
            return None
        else:
            break

        index += consumed

    return index


def strip_env_invocation(segment_tokens):
    """Drop a leading `env` whose arguments are only safe VAR=value
    assignments, `-u NAME` unsets and `-C <dir>` (inside ~/Projects),
    returning the command that follows. A nested `env -C <dir> env -u NAME
    <cmd>` is stripped down to <cmd>.

    Returns the tokens unchanged otherwise: when env has no such arguments,
    when no command follows (`env FOO=bar` would otherwise reduce to empty,
    i.e. to "safe"), or when _parse_env_arguments refuses an argument. The
    segment's first token then stays "env", which is not on ALLOWLIST, so the
    segment is not approved.
    """
    if not segment_tokens or segment_tokens[0] != ENV_COMMAND:
        return segment_tokens

    index = _parse_env_arguments(segment_tokens[1:])
    if not index:
        return segment_tokens

    remainder = segment_tokens[1 + index:]
    if not remainder:
        return segment_tokens

    return strip_env_invocation(remainder)


# --- settings Bash(...) rules ---------------------------------------------------
# The user's own permission rules, as Claude Code reads them from the settings
# files. The hook consults them only for the inner command of a command-running
# wrapper (below): a bare command a settings rule allows runs prompt-free, and
# the hook's deny would otherwise override that rule behind a wrapper.

SETTINGS_FILENAMES = ("settings.json", "settings.local.json")
# Claude Code reads the user settings from here instead of ~/.claude when set.
CONFIG_DIR_ENV = "CLAUDE_CONFIG_DIR"
PROJECT_SETTINGS_DIR = ".claude"
BASH_RULE_PREFIX = "Bash("
BASH_RULE_SUFFIX = ")"
WILDCARD = "*"

BashRules = namedtuple("BashRules", ("allow", "deny", "ask"))
NO_BASH_RULES = BashRules((), (), ())


def _read_json_object(path):
    """The JSON object at `path`, or None when it is missing, unreadable or
    not an object. A broken settings file only loses that scope's rules."""
    try:
        with open(path) as f:
            data = json.load(f)
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def load_bash_rules(project_dir, claude_home=CLAUDE_HOME):
    """Union the `permissions.allow/deny/ask` lists of the user settings
    (settings.json and settings.local.json in `claude_home`) and the project
    settings in `<project_dir>/.claude/`. Scopes that do not exist, and entries
    that are not strings, are skipped."""
    paths = [os.path.join(claude_home, name) for name in SETTINGS_FILENAMES]
    if project_dir:
        paths += [
            os.path.join(project_dir, PROJECT_SETTINGS_DIR, name)
            for name in SETTINGS_FILENAMES
        ]

    collected = {field: [] for field in BashRules._fields}
    for path in paths:
        data = _read_json_object(path)
        permissions = data.get("permissions") if data else None
        if not isinstance(permissions, dict):
            continue
        for field, rules in collected.items():
            entries = permissions.get(field)
            if isinstance(entries, list):
                rules.extend(entry for entry in entries if isinstance(entry, str))

    return BashRules(*(tuple(collected[field]) for field in BashRules._fields))


def _bash_pattern_body(rule):
    """The inner pattern of a Bash(...) rule, or None for any other rule."""
    if rule == "Bash":
        return WILDCARD
    if rule.startswith(BASH_RULE_PREFIX) and rule.endswith(BASH_RULE_SUFFIX):
        return rule[len(BASH_RULE_PREFIX):-len(BASH_RULE_SUFFIX)]
    return None


def matches_bash_rule(command, rule):
    """True if the full command string `command` is covered by `rule`.

    Grammar (docs.claude.com/en/permissions):
      Bash / Bash(*)      -> everything
      Bash(cmd:*)         -> same as Bash(cmd *)
      Bash(cmd *)         -> `cmd`, alone or followed by arguments
      Bash(cmd*)          -> literal prefix, no word boundary
      Bash(exact string)  -> exactly that command
    Only `*` is a wildcard; it may appear anywhere and matches any text,
    including `/`. A leading `~` in the pattern is expanded, as it is in a
    command's first word.
    """
    pattern = _bash_pattern_body(rule)
    if pattern is None:
        return False
    if pattern.endswith(":" + WILDCARD):
        pattern = pattern[:-2] + " " + WILDCARD

    pattern = os.path.expanduser(pattern)
    regex = ".*".join(re.escape(part) for part in pattern.split(WILDCARD))
    if pattern.endswith(" " + WILDCARD):
        # `cmd *` also matches `cmd` with no arguments.
        regex = regex[: -len(re.escape(" ") + ".*")] + "(?: .*)?"
    return re.fullmatch(regex, os.path.expanduser(command), re.DOTALL) is not None


def matches_any_bash_rule(command, rules):
    return any(matches_bash_rule(command, rule) for rule in rules)


def _settings_command(tokens):
    """The command string a settings rule is matched against."""
    return " ".join(tokens)


def is_blocked_by_settings(tokens, rules):
    """True if a deny or ask rule matches the command `tokens`, as written or
    with any of its prefixes stripped (strip_command_prefixes). Each extra
    form can only make a deny or ask rule match more, never less."""
    before_rtk, command = strip_command_prefixes(tokens)
    return any(
        matches_any_bash_rule(_settings_command(form), rules.deny)
        or matches_any_bash_rule(_settings_command(form), rules.ask)
        for form in (tokens, before_rtk, command)
    )


def is_allowed_by_settings(tokens, rules):
    """True if an allow rule, and no deny or ask rule, matches `tokens`.

    The allow rule may match the command as written, or the command after the
    prefixes the hook's own rules see through (strip_command_prefixes): a rule
    `Bash(python3 *)` allows `env -C <dir> python3 x` just as it allows the
    bare `python3 x`. An `rtk` prefix is seen through only where approval
    trusts it (is_trusted_rtk_wrap).

    Never for a command that names a command-running wrapper anywhere: those
    are judged by their own inner command, and `Bash(~/.claude/bin/*)` would
    otherwise approve whatever the nested wrapper runs.
    """
    if any(command_running_wrapper(token) for token in tokens):
        return False
    if is_blocked_by_settings(tokens, rules):
        return False
    if matches_any_bash_rule(_settings_command(tokens), rules.allow):
        return True

    before_rtk, command = strip_command_prefixes(tokens)
    return (
        bool(command)
        and is_trusted_rtk_wrap(before_rtk)
        and matches_any_bash_rule(_settings_command(command), rules.allow)
    )


# --- command-running wrappers ---------------------------------------------------
# Most ~/.claude/bin/ scripts do one fixed thing, but a few run whatever command
# they are handed. Unlike env -C they ARE matched by an allow rule on their own,
# Bash(~/.claude/bin/*), which is exactly the problem: that rule alone would
# approve `repeat-cmd.sh 1 <anything>`.
#
# The rule: a wrapper grants nothing the bare command does not have. The hook
# judges the inner command by the same rules as a bare segment, and main()
# answers "deny" with a hint when it fails: not merely "no decision", which
# would leave the allow rule to approve it anyway, and not "ask", which stalls
# every unattended session. The hint sends the agent to the bare command, where
# the normal permission flow decides. Because the check recurses, an inner
# wrapper is judged by ITS inner command in turn.
#
# Each parser receives the arguments after the script and returns the inner
# argv, or None when the shape is one the script itself rejects. A malformed
# shape returns None rather than a best guess: approving a guess would mean
# judging a command the wrapper never runs while the real argument vector goes
# unchecked.

# fullmatch, not match with ^...$: Python's $ also matches before a trailing
# newline, which the wrapper's bash =~ does not.
REPEAT_COUNT_RE = re.compile(r"[1-9][0-9]*")
REPEAT_WARMUP_RE = re.compile(r"0|[1-9][0-9]*")
REPEAT_PERCENTILES_FLAG = "--percentiles"
REPEAT_WARMUP_FLAG = "--warmup"


def _runnable(inner):
    """`inner` when it names a command to run, otherwise None. A command word
    that starts with a dash is an option the wrapper did not parse (misplaced,
    or unknown): the script would try to execute it and fail, so the call has
    no command the hook could judge or the agent could run bare."""
    if not inner or inner[0].startswith("-"):
        return None
    return inner


def _repeat_cmd_inner(args):
    """`repeat-cmd.sh [--percentiles] [--warmup <n>] <positive-integer> <cmd>
    [args...]`, the options in any order, parsed like the script's own loop:
    any other leading dash argument is an unknown option the script rejects."""
    index = 0
    while index < len(args) and args[index].startswith("-"):
        if args[index] == REPEAT_PERCENTILES_FLAG:
            index += 1
        elif (
            args[index] == REPEAT_WARMUP_FLAG
            and index + 1 < len(args)
            and REPEAT_WARMUP_RE.fullmatch(args[index + 1])
        ):
            index += 2
        else:
            return None
    if index >= len(args) or not REPEAT_COUNT_RE.fullmatch(args[index]):
        return None
    return _runnable(args[index + 1:])


CMD_SAVE_STDERR_MODES = frozenset({"separate", "merge"})
CMD_SAVE_OPTIONS = frozenset({"--stderr", "--strip-ansi", "--"})


def _cmd_save_outfile_index(args):
    """Index of the output file in `cmd-save.sh [--stderr separate|merge]
    [--strip-ansi] [--] <out> ...`, parsed exactly like the script's own option
    loop: the first argument that is not an option is the output file, and `--`
    ends the options so an output file may start with a dash. None when the
    options are malformed."""
    index = 0
    while index < len(args):
        arg = args[index]
        if arg == "--stderr":
            if index + 1 >= len(args) or args[index + 1] not in CMD_SAVE_STDERR_MODES:
                return None
            index += 2
        elif arg == "--strip-ansi":
            index += 1
        elif arg == "--":
            index += 1
            break
        elif arg.startswith("-"):
            return None
        else:
            break
    return index if index < len(args) else None


def _cmd_save_inner(args):
    """`cmd-save.sh [--stderr separate|merge] [--strip-ansi] [--] <out> <cmd>
    [args...]`."""
    index = _cmd_save_outfile_index(args)
    return None if index is None else _runnable(args[index + 1:])


def _cmd_save_diagnose(args):
    """Why a malformed cmd-save.sh call is malformed, when the cause is the
    common one: an option after the output file, which the script would run
    as the command."""
    index = _cmd_save_outfile_index(args)
    if index is not None and args[index + 1:index + 2] and args[index + 1] in CMD_SAVE_OPTIONS:
        return f"Its options go before <outfile>; `{args[index + 1]}` came after it."
    return None


VENV_RUN_REPO_FLAG = "--repo"


def _venv_run_inner(args):
    """`venv-run.sh [--repo <dir> | --repo=<dir>] <cmd> [args...]`.

    The script falls back to <cmd> from PATH when no venv provides it, so <cmd>
    is judged as a bare command: the venv tools pass because they are on
    ALLOWLIST, not because of a trust list of their own.
    """
    if args[:1] == [VENV_RUN_REPO_FLAG]:
        args = args[2:]
    elif args and args[0].startswith(VENV_RUN_REPO_FLAG + "="):
        args = args[1:]
    return _runnable(args)


APP_TOKEN_REPO_FLAG = "--repo"
APP_TOKEN_PRINT_FLAG = "--print"


def _gh_app_token_command(args):
    """The tokens after `--` in `gh-app-token.sh --repo <owner/repo> -- <cmd>
    [args...]`, `--repo` as one or two tokens, parsed like the script's own
    loop; None when the call does not have that shape."""
    index, has_repo = 0, False
    while index < len(args):
        arg = args[index]
        if arg == APP_TOKEN_REPO_FLAG and index + 1 < len(args):
            index, has_repo = index + 2, True
        elif arg.startswith(APP_TOKEN_REPO_FLAG + "="):
            index, has_repo = index + 1, True
        elif arg == "--":
            return args[index + 1:] if has_repo else None
        else:
            return None
    return None


def _reveals_gh_token(inner):
    """True when `inner` is a `gh auth` command: under GH_TOKEN, `gh auth token`
    and `gh auth status --show-token` print the app's token, which is what
    `--print` is denied for. No review call needs `gh auth`."""
    _, command = strip_command_prefixes(inner)
    return (
        len(command) >= 2
        and os.path.basename(command[0]) == "gh"
        and command[1] == "auth"
    )


def _gh_app_token_inner(args):
    """The command a `gh-app-token.sh --repo <owner/repo> -- <cmd> [args...]`
    call runs. `--print` runs no command, so it has no inner command either: it
    is denied as a shape, which keeps the token out of the agent's transcript.
    A `gh auth` command is denied the same way, since it prints the token."""
    inner = _runnable(_gh_app_token_command(args))
    if inner is None or _reveals_gh_token(inner):
        return None
    return inner


def _gh_app_token_diagnose(args):
    """Why a gh-app-token.sh call is not approvable, when it asks for the
    token itself: `--print`, or a `gh auth` command that prints it."""
    options = args[:args.index("--")] if "--" in args else args
    if APP_TOKEN_PRINT_FLAG in options:
        return (
            "`--print` would put the token in the transcript; it is for humans. "
            "Hand the token to a command with `-- <cmd>` instead."
        )
    inner = _runnable(_gh_app_token_command(args))
    if inner is not None and _reveals_gh_token(inner):
        return (
            "`gh auth` under the app would print or expose its token in the "
            "transcript; no review call needs it."
        )
    return None


# `diagnose(args)` explains a malformed call in one sentence when it can name
# the cause, otherwise returns None and the documented shape speaks for itself.
# `bare_equivalent` is False for a wrapper whose inner command, run bare, does
# something else: the deny hint must not send the agent there.
WrapperSpec = namedtuple(
    "WrapperSpec", ("parse", "usage", "diagnose", "bare_equivalent"), defaults=(None, True)
)

COMMAND_RUNNING_WRAPPERS = {
    "repeat-cmd.sh": WrapperSpec(
        _repeat_cmd_inner,
        "repeat-cmd.sh [--percentiles] [--warmup <n>] <count> <cmd> [args...]",
    ),
    "cmd-save.sh": WrapperSpec(
        _cmd_save_inner,
        "cmd-save.sh [--stderr separate|merge] [--strip-ansi] [--] <outfile> <cmd> [args...]",
        _cmd_save_diagnose,
    ),
    "venv-run.sh": WrapperSpec(
        _venv_run_inner, "venv-run.sh [--repo <dir>] <cmd> [args...]"
    ),
    # Run bare, the inner command acts as the user's own GitHub account.
    "gh-app-token.sh": WrapperSpec(
        _gh_app_token_inner,
        "gh-app-token.sh --repo <owner/repo> -- <cmd> [args...]",
        _gh_app_token_diagnose,
        bare_equivalent=False,
    ),
}


# The only argument vector under which a wrapper runs no command: each of them
# answers it with its header comment and exits 0.
WRAPPER_HELP_FLAGS = frozenset({"-h", "--help"})


def command_running_wrapper(token):
    """The script name if `token` invokes a ~/.claude/bin/ wrapper from
    COMMAND_RUNNING_WRAPPERS, any spelling; otherwise None."""
    if not _is_allowed_bin_token(token):
        return None
    name = os.path.basename(os.path.normpath(token))
    return name if name in COMMAND_RUNNING_WRAPPERS else None


# What main() needs to tell the agent about a wrapper it will not approve: the
# wrapper the hint is about, the command it runs (None when the call does not
# have the wrapper's documented shape, so it runs nothing), and for a malformed
# call the cause when the wrapper's diagnose can name it (otherwise None).
UnapprovableWrapper = namedtuple("UnapprovableWrapper", ("name", "inner", "detail"))


def _innermost_wrapper_call(tokens):
    """Follow the wrapper chain of a segment from the first wrapper it names:
    an UnapprovableWrapper for the last wrapper reached, where `inner` is the
    command it runs, or None when its arguments are malformed. A wrapper whose
    inner command (after the prefixes the hook sees through) is again a wrapper
    is followed into, the way is_segment_safe recurses."""
    index = next(i for i, token in enumerate(tokens) if command_running_wrapper(token))
    name, args = command_running_wrapper(tokens[index]), tokens[index + 1:]
    inner = COMMAND_RUNNING_WRAPPERS[name].parse(args)
    while inner is not None:
        _, command = strip_command_prefixes(inner)
        nested = command_running_wrapper(command[0]) if command else None
        if not nested:
            break
        name, args = nested, command[1:]
        inner = COMMAND_RUNNING_WRAPPERS[name].parse(args)
    diagnose = COMMAND_RUNNING_WRAPPERS[name].diagnose
    detail = diagnose(args) if inner is None and diagnose else None
    return UnapprovableWrapper(name, inner, detail)


def unapprovable_wrapper(command, rules=NO_BASH_RULES):
    """An UnapprovableWrapper for the first segment of `command` that mentions
    a command-running wrapper and that the hook will not approve under the
    settings `rules`, or None.

    Per segment, not per command: permission rules are matched per segment of a
    chain, so `git status && repeat-cmd.sh 1 curl x` would otherwise be approved
    by two rules that each match their own half.

    Any token, not just the first after the known prefixes: Claude Code strips
    wrappers like `timeout 5`, `time` and `nohup` before matching, so behind one
    of them the allow rule still matches the script. Recognising every flag of
    every such prefix is a losing game; a segment that names a wrapper and is
    not approvable is denied, whatever stands in front. Never raises: on
    unparseable input the caller falls through.
    """
    try:
        segments = split_segments(command)
    except ValueError:
        return None

    for tokens in segments:
        mentions_wrapper = any(command_running_wrapper(token) for token in tokens)
        if mentions_wrapper and not is_segment_safe(tokens, rules):
            return _innermost_wrapper_call(tokens)

    return None


def _shell_join(tokens):
    """Like shlex.join, but a leading `~/` stays unquoted so the command still
    expands it when the agent runs it as given."""
    def quote(token):
        if token.startswith("~/") and token[2:]:
            return "~/" + shlex.quote(token[2:])
        return shlex.quote(token)
    return " ".join(quote(token) for token in tokens)


def unapprovable_wrapper_reason(found):
    """The deny reason for an UnapprovableWrapper: run the inner command bare,
    or, when the call is malformed, the shape the wrapper documents."""
    if found.inner is None:
        reason = (
            f"Hook: this {found.name} call does not have the documented shape, "
            "so it runs nothing the hook can judge. The shape is "
            f"`~/.claude/bin/{COMMAND_RUNNING_WRAPPERS[found.name].usage}`."
        )
        return f"{reason} {found.detail}" if found.detail else reason
    if not COMMAND_RUNNING_WRAPPERS[found.name].bare_equivalent:
        return (
            f"Hook: {found.name} runs the command it is given, and is approved only "
            "when that command would be approved on its own. This one "
            f"(`{_shell_join(found.inner)}`) is not. Do not run it without the "
            "wrapper: that would act as the user's own GitHub account instead of "
            "the app. Ask the user how to proceed."
        )
    return (
        f"Hook: {found.name} runs the command it is given, and is approved only "
        "when that command would be approved on its own. This one is not "
        "approvable by the hook or your allow rules. Run it bare, without the "
        f"wrapper (`{_shell_join(found.inner)}`), so the normal permission flow "
        "(settings rules, auto mode, or a prompt) decides it."
    )


# --- model-typed rtk prefix -----------------------------------------------------
# The RTK hook rewrites commands itself (`grep ...` -> `rtk grep ...`), so the
# model never needs to type `rtk`. When it does anyway, the first word becomes
# `rtk`, which no allow rule names, and a command that is fine on its own
# prompts. `rtk <cmd>` and `rtk proxy <cmd>` both run <cmd> (filtered or raw),
# so the prefix is stripped and the remainder judged by the same rules as a
# bare segment — the prefix itself grants nothing.
#
# Stripping and trusting are separate. The deny rules strip ANY `rtk` prefix:
# seeing a sed read or cd chain behind it can only make the hook stricter.
# Approval trusts the prefix only for `rtk proxy` and for subcommands rtk
# documents as compacting the native tool of the same name. A colliding name
# can mean something else entirely — `rtk test curl x` RUNS `curl x`, while
# stripped it would read as the allowlisted builtin `test` — so every other
# subcommand, including names a later rtk release may add, falls through to
# the prompt.

RTK_PREFIX = "rtk"
RTK_PROXY_SUBCOMMAND = "proxy"
# ALLOWLIST names that `rtk --help` (0.45) lists as a proxy for the native tool.
RTK_NATIVE_PASSTHROUGH = frozenset({
    "git", "gh", "npm", "npx", "docker", "grep", "find", "ls", "wc",
    "ruff", "uv", "mypy", "pytest",
})


def strip_rtk_prefix(segment_tokens):
    """Drop a leading `rtk` or `rtk proxy`, returning the wrapped command.

    Says nothing about whether that command may be trusted; approval checks
    is_trusted_rtk_wrap separately.
    """
    if not segment_tokens or segment_tokens[0] != RTK_PREFIX:
        return segment_tokens

    rest = segment_tokens[1:]
    if rest[:1] == [RTK_PROXY_SUBCOMMAND]:
        rest = rest[1:]
    return rest


def is_trusted_rtk_wrap(segment_tokens):
    """True if `segment_tokens` is no rtk invocation at all, or one that runs
    the wrapped command as that command: `rtk proxy <cmd>`, or `rtk <tool>`
    for a tool in RTK_NATIVE_PASSTHROUGH."""
    if not segment_tokens or segment_tokens[0] != RTK_PREFIX:
        return True

    subcommand = segment_tokens[1] if len(segment_tokens) > 1 else None
    return subcommand == RTK_PROXY_SUBCOMMAND or subcommand in RTK_NATIVE_PASSTHROUGH


def strip_command_prefixes(segment_tokens):
    """Strip the prefixes the hook sees through, in the order it applies them:
    `cd <dir>` (inside ~/Projects), an `env` invocation, VAR=value assignments,
    then a model-typed `rtk` / `rtk proxy`.

    Returns (before_rtk, command): the segment with everything but the rtk
    prefix stripped, and the command that is left after that too. Approval
    needs both, since it trusts the rtk prefix only when is_trusted_rtk_wrap
    holds for `before_rtk`.
    """
    before_rtk = strip_env_prefix(
        strip_env_invocation(strip_cd_prefix(segment_tokens))
    )
    return before_rtk, strip_rtk_prefix(before_rtk)


def _is_allowed_bin_token(token):
    """True if `token` is a ~/.claude/bin/ script reference (any spelling).

    Normalizes with normpath (not just expanduser) so a traversal like
    "~/.claude/bin/../../../etc/passwd" is resolved to its real target
    before the prefix check, instead of matching on the raw string.
    """
    resolved = os.path.normpath(os.path.expanduser(token))
    return resolved == CLAUDE_BIN or resolved.startswith(CLAUDE_BIN + os.sep)


# git flags/subcommands that execute arbitrary commands or rewrite config
# persistently — a bare "git is allowlisted" check doesn't see these.
# core.sshCommand/fsmonitor/pager/editor and diff.external all run a
# shell command git itself invokes later (incl. on other allowlisted
# calls like `git status`); --upload-pack and the ext:: transport run a
# command immediately as part of `git clone`/`git fetch`.
_DANGEROUS_GIT_CONFIG_KEYS = (
    "core.sshcommand", "core.fsmonitor", "core.pager", "core.editor",
    "diff.external",
)


def _has_denied_git_config_flag(tokens):
    """True if a git invocation sets a config key that runs shell commands,
    via -c KEY=VAL, `git config KEY VAL`, or --upload-pack/ext:: transports."""
    joined = " ".join(tokens).lower()
    if "--upload-pack" in joined or "ext::" in joined:
        return True

    for i, token in enumerate(tokens):
        if token in ("-c", "--config"):
            value = tokens[i + 1] if i + 1 < len(tokens) else ""
            if any(value.lower().startswith(k) for k in _DANGEROUS_GIT_CONFIG_KEYS):
                return True
        if token == "config":
            rest = " ".join(tokens[i + 1:]).lower()
            if any(rest.startswith(k) for k in _DANGEROUS_GIT_CONFIG_KEYS):
                return True

    return False


def _is_safe_git_invocation(tokens):
    """git is allowlisted for its normal porcelain use, but is itself a
    command-execution framework via -c/config/--upload-pack/ext:: — deny
    those regardless of subcommand (git commit has its own carve-out
    caller-side; this covers every other git invocation)."""
    return not _has_denied_git_config_flag(tokens)


# docker flags that escape container isolation or grant host access.
_DANGEROUS_DOCKER_FLAGS = (
    "--privileged", "--pid=host", "--net=host", "--network=host",
    "--cap-add", "--device", "--entrypoint",
)


def _is_safe_docker_invocation(tokens):
    """docker is allowlisted for build/ps/logs/etc, but `docker run` can
    bind-mount the host root or drop container isolation entirely — deny
    known escape flags rather than trusting "docker" as just a binary name."""
    joined = " ".join(tokens).lower()
    if any(flag in joined for flag in _DANGEROUS_DOCKER_FLAGS):
        return False

    for i, token in enumerate(tokens):
        if token in ("-v", "--volume") and i + 1 < len(tokens):
            spec = tokens[i + 1]
            host_side = spec.split(":")[0]
            if os.path.abspath(os.path.expanduser(host_side)) == "/":
                return False

    return True


def _is_safe_find_invocation(tokens):
    """find is allowlisted as a read/search tool, but -exec/-execdir/-ok/
    -okdir run an arbitrary command per match — deny those regardless of
    what command they invoke."""
    danger_flags = {"-exec", "-execdir", "-ok", "-okdir", "-fprintf", "-delete"}
    return not any(token in danger_flags for token in tokens)


def is_sed_file_read(tokens):
    """True for `sed -n 'X,Yp' <file>` and friends — sed used as a plain file
    reader, which is Read with offset/limit written as a shell command.

    Deliberately narrow. A real stream edit (a substitution, reading from a
    pipe) is NOT matched: that is legitimate shell work and must keep falling
    through to a normal prompt rather than being denied. In-place editing is
    is_sed_in_place_edit's concern, checked before this one."""
    if not tokens or tokens[0] != "sed":
        return False
    if "-n" not in tokens and "--quiet" not in tokens and "--silent" not in tokens:
        return False

    operands = [t for t in tokens[1:] if not t.startswith("-")]
    # Need both a script and at least one file operand; `sed -n 1,5p` alone
    # reads stdin, so there is no file for Read to open instead.
    if len(operands) < 2:
        return False

    # The script is the first operand. Match a line-range print: N p, N,M p,
    # N,$ p — optionally with the whole thing wrapped in braces.
    script = operands[0].strip("{} ")
    return bool(re.fullmatch(r"\d+(,(\d+|\$))?\s*p", script))


# GNU sed: the short in-place flag, the long one, the short options that take
# an argument (glued to the flag or as the next token), and the two of those
# that supply the script, after which every operand is a file.
SED_IN_PLACE_SHORT = "i"
SED_IN_PLACE_LONG = "--in-place"
SED_SHORT_WITH_ARGUMENT = "efl"
SED_SCRIPT_OPTIONS = "ef"
SED_LONG_SCRIPT_OPTIONS = ("--expression", "--file")
SED_LONG_WITH_ARGUMENT = SED_LONG_SCRIPT_OPTIONS + ("--line-length",)


def is_sed_in_place_edit(tokens):
    """True for `sed -i ... <file>` in any GNU spelling (`-i`, `-i<SUFFIX>`,
    `--in-place[=<SUFFIX>]`, a short cluster such as `-ni`) with at least one
    file operand: sed used as a file editor, which is Edit as a shell command.

    Without a file operand sed reads stdin, so there is nothing for Edit to
    open and the segment is left alone. In a short cluster the letters after
    an argument-taking flag (`e`, `f`, `l`) are its argument, so `-ei` is a
    script `i`, not in-place editing."""
    if not tokens or tokens[0] != "sed":
        return False

    in_place = False
    script_given = False
    operands = []
    args = tokens[1:]
    index = 0
    while index < len(args):
        arg = args[index]
        index += 1
        if arg == "--":
            operands.extend(args[index:])
            break
        if arg.startswith("--"):
            name = arg.split("=", 1)[0]
            if name == SED_IN_PLACE_LONG:
                in_place = True
            elif name in SED_LONG_WITH_ARGUMENT:
                script_given = script_given or name in SED_LONG_SCRIPT_OPTIONS
                if "=" not in arg:
                    index += 1
            continue
        if arg.startswith("-") and len(arg) > 1:
            for position, letter in enumerate(arg[1:], start=1):
                if letter == SED_IN_PLACE_SHORT:
                    # The rest of the cluster is the backup suffix.
                    in_place = True
                    break
                if letter in SED_SHORT_WITH_ARGUMENT:
                    script_given = script_given or letter in SED_SCRIPT_OPTIONS
                    if position == len(arg) - 1:
                        index += 1
                    break
            continue
        operands.append(arg)

    files = operands if script_given else operands[1:]
    return in_place and bool(files)


# The one sed script that strips HTML tags: `s/<[^>]*>/<replacement>/<flags>`,
# `/` as delimiter, a replacement without `/`, and flags drawn from g (required),
# I/i (case) and p (print), so `w`, `e` and `m` never match.
SED_HTML_TAG_STRIP_SCRIPT = re.compile(r"s/<\[\^>\]\*>/[^/]*/(?=[gIip]*g)[gIip]+")
# Short options that change nothing but the regex dialect or auto-print.
SED_HTML_HARMLESS_SHORT = "Ern"
SED_HTML_HARMLESS_LONG = frozenset({"--regexp-extended", "--quiet", "--silent"})
SED_EXPRESSION_SHORT = "e"
SED_EXPRESSION_LONG = "--expression"


def is_sed_html_tag_strip(tokens):
    """True for `sed [-E|-r|-n] 's/<[^>]*>/<repl>/g' [file...]`: sed used to
    read an HTML page by stripping its tags, which markitdown does losslessly.

    Deliberately narrow, like the other sed rules: exactly one script, that
    script the tag substitution and nothing more, and no option outside the
    dialect and print flags. A second expression, a `w` command, `-f`, `-i`
    or any other substitution is a real stream edit and is left alone. Files
    are optional; without one sed reads a pipe, the shape seen in practice."""
    if not tokens or tokens[0] != "sed":
        return False

    scripts = []
    operands = []
    args = tokens[1:]
    index = 0
    while index < len(args):
        arg = args[index]
        index += 1
        if arg == "--":
            operands.extend(args[index:])
            break
        if arg.startswith("--"):
            name, has_value, value = arg.partition("=")
            if name in SED_HTML_HARMLESS_LONG and not has_value:
                continue
            if name != SED_EXPRESSION_LONG:
                return False
            if not has_value:
                if index >= len(args):
                    return False
                value = args[index]
                index += 1
            scripts.append(value)
            continue
        if arg.startswith("-") and len(arg) > 1:
            for position, letter in enumerate(arg[1:], start=1):
                if letter in SED_HTML_HARMLESS_SHORT:
                    continue
                if letter != SED_EXPRESSION_SHORT:
                    return False
                value = arg[position + 1:]
                if not value:
                    if index >= len(args):
                        return False
                    value = args[index]
                    index += 1
                scripts.append(value)
                break
            continue
        operands.append(arg)

    if not scripts:
        if not operands:
            return False
        scripts.append(operands.pop(0))

    return len(scripts) == 1 and bool(SED_HTML_TAG_STRIP_SCRIPT.fullmatch(scripts[0]))


# --- Python used as a file reader -------------------------------------------
# CLAUDE.md forbids python3 -c for file reading/writing/searching: Read, Grep
# and Edit do it natively, with line numbers and no permission prompt. Python
# for CALCULATION or data transformation stays explicitly allowed, so this
# matches the file-access call itself, never the interpreter invocation.

# An inline program: `python -c "..."` or a heredoc (`python - <<'PY'`). The
# heredoc form is why the check below runs on the RAW command string rather
# than on tokens: shlex tokenizes a heredoc body as loose words, and real
# multi-line Python (apostrophes in comments, nested quotes) often fails to
# tokenize at all — so a token-based test would miss the very shape that
# produced most of these calls.
_PYTHON_INLINE_RE = re.compile(
    r"(^|[;&|]|\s)(python3?|py)\s+(-[A-Za-z]*c\b|-\s*(?=<<))", re.MULTILINE
)

# The file-reading calls themselves. Each requires a literal path argument, so
# a program that merely mentions `open` in a string is not matched.
_PYTHON_READ_RE = re.compile(
    r"""(
        json\.load\s*\(\s*open\s*\(          # json.load(open(...))
      | \bopen\s*\(\s*['"][^'"]*['"]\s*\)    # open('path') — no mode: read
      | \bopen\s*\(\s*['"][^'"]*['"]\s*,\s*['"][rb]{1,2}['"]   # open('path','r')
      | \.read_text\s*\(                     # Path(...).read_text()
      | \.read_bytes\s*\(
      | \breadlines\s*\(\s*\)
    )""",
    re.VERBOSE,
)


def command_has_python_file_read(command):
    """True if `command` runs inline Python that opens a file for reading.

    Deliberately narrow, in the same spirit as is_sed_file_read: it fires only
    when BOTH an inline-program invocation (-c or a heredoc) and a literal
    file-reading call are present. Never raises — the caller falls through.

    NOT matched, and must keep falling through to a normal prompt:
      - `python3 -c` doing arithmetic or data transformation (no file access),
        which CLAUDE.md explicitly permits;
      - `python3 script.py` — running a real script, not an inline program;
      - writes (`open(p, 'w')`) and other genuine shell work that happens to
        name a path;
      - venv-run.sh / .venv/bin/python wrappers, which are the sanctioned way
        to reach a project interpreter.
    """
    if not isinstance(command, str):
        return False
    if not _PYTHON_INLINE_RE.search(command):
        return False
    return bool(_PYTHON_READ_RE.search(command))


# --- until+sleep wait loops ---------------------------------------------------
# `until <cond>; do sleep N; done` is a compound command, so permission matching
# fails on its second segment and it prompts on every call. wait-for-pattern.sh
# exists for exactly this shape and matches Bash(~/.claude/bin/*).
#
# The deny below covers ONLY the conditions that wrapper actually handles:
# waiting for a file to exist, or for a regex to appear in a file. A loop
# polling an HTTP status, a container state or a command's exit status has no
# wrapper to point at, so it is left alone — a hint naming the wrong tool sends
# the reader down a dead end, which is worse than the prompt it replaces.

# test/[ operators that ask "does this file exist / is it non-empty yet".
_FILE_TEST_OPERATORS = {"-f", "-e", "-s", "-r"}


def _is_file_existence_test(tokens):
    """True for `[ -f FILE ]`, `[[ -s FILE ]]`, `test -e FILE` and friends.

    Requires a literal path operand: `[ -f "$var" ]` still matches structurally,
    which is fine — the wrapper takes a path either way.
    """
    if not tokens:
        return False

    if tokens[0] in ("[", "[["):
        inner = tokens[1:-1] if tokens[-1] in ("]", "]]") else tokens[1:]
    elif tokens[0] == "test":
        inner = tokens[1:]
    else:
        return False

    return len(inner) == 2 and inner[0] in _FILE_TEST_OPERATORS


def _is_grep_on_file(tokens):
    """True for `grep [flags] PATTERN FILE` — grep used to wait for a regex to
    appear in a file.

    A grep reading stdin (no file operand) is NOT matched: there is no file for
    wait-for-pattern.sh to poll, so the wrapper cannot replace it.
    """
    if not tokens or tokens[0] != "grep":
        return False

    operands = [t for t in tokens[1:] if not t.startswith("-")]
    # Need both a pattern and at least one file operand.
    return len(operands) >= 2


def _is_wait_for_pattern_condition(condition_tokens):
    """True if an until-loop condition is one wait-for-pattern.sh can replace."""
    tokens = strip_env_prefix(condition_tokens)
    return _is_file_existence_test(tokens) or _is_grep_on_file(tokens)


def _loop_body_sleeps(segments, start):
    """True if the loop body starting at `segments[start]` calls sleep.

    The body is every segment from the one opening with `do` up to the `done`
    that closes the loop. `sleep` is what identifies the construct as a WAIT
    loop rather than a counter or a busy loop, so a body without it is not
    matched at all.
    """
    for index in range(start, len(segments)):
        tokens = segments[index]
        # The body's first segment carries `do` as its leading token
        # (`; do sleep 10` tokenizes as ["do", "sleep", "10"]).
        body = tokens[1:] if index == start and tokens[:1] == ["do"] else tokens
        if "done" in body or body[:1] == ["done"]:
            return False
        if "sleep" in body:
            return True
    return False


def command_has_until_sleep_wait_loop(command):
    """True if `command` contains `until <file-condition>; do ... sleep N ...; done`.

    Both halves must hold: the loop structure (an `until` whose body sleeps) AND
    a condition wait-for-pattern.sh can actually replace. Never raises — on
    unparseable input the caller falls through to the normal prompt.
    """
    try:
        segments = split_segments(command)
    except ValueError:
        return False

    for index, tokens in enumerate(segments):
        if tokens[:1] != ["until"]:
            continue
        if not _is_wait_for_pattern_condition(tokens[1:]):
            continue
        if _loop_body_sleeps(segments, index + 1):
            return True

    return False


# --- for-loops over gh issue searches -----------------------------------------
# A duplicate check written as `for q in ...; do gh issue list --search "$q"; done`
# starts with `for`, so permission matching never sees `gh` and every such check
# prompts. batch-issue-search.sh runs the same searches as one command (#345).
#
# Only a loop the wrapper can replace one-for-one is matched: the loop variable
# is the search query, and every other option is one batch-issue-search.sh
# takes with a fixed value. Other `for` loops (over repos, states, labels, or
# with output options the wrapper does not have) have no wrapper that replaces
# them, and a hint naming the wrong tool is worse than the prompt.

# Every `gh issue list` option the wrapper has an equivalent for, short form
# mapped to its long form.
_ISSUE_SEARCH_OPTIONS = {
    "--search": "--search",
    "-S": "--search",
    "--repo": "--repo",
    "-R": "--repo",
    "--state": "--state",
    "-s": "--state",
    "--limit": "--limit",
    "-L": "--limit",
    "--json": "--json",
}
_ISSUE_SEARCH_STATES = ("open", "closed", "all")
# The wrapper prints `#N STATE title`; a loop asking for other fields wants
# output the wrapper does not give.
_ISSUE_SEARCH_JSON_FIELDS = frozenset(("number", "state", "title"))


def _issue_search_option_values(tokens):
    """Map each option of `gh issue list <tokens>` to its value.

    Returns None when an option or positional argument is one the wrapper has
    no equivalent for, or when an option is given twice.
    """
    values = {}
    index = 0
    while index < len(tokens):
        token = tokens[index]
        if token.startswith("--") and "=" in token:
            flag, value = token.split("=", 1)
            index += 1
        elif index + 1 < len(tokens):
            flag, value = token, tokens[index + 1]
            index += 2
        else:
            return None
        flag = _ISSUE_SEARCH_OPTIONS.get(flag)
        if flag is None or flag in values:
            return None
        values[flag] = value
    return values


def _is_replaceable_issue_search(tokens, loop_var):
    """True for `gh issue list --search <query with $loop_var>` whose other
    options are fixed values batch-issue-search.sh accepts."""
    tokens = strip_rtk_prefix(strip_env_prefix(tokens))
    if tokens[:3] != ["gh", "issue", "list"]:
        return False
    values = _issue_search_option_values(tokens[3:])
    if values is None or "--search" not in values:
        return False
    # `$q` or `${q}`, but not `$query`: the name must end where the variable does.
    name = re.escape(loop_var)
    if not re.search(rf"\$(?:\{{{name}\}}|{name}(?![A-Za-z0-9_]))", values["--search"]):
        return False
    fixed = [values.get(flag, "") for flag in ("--repo", "--state", "--limit", "--json")]
    if any("$" in value for value in fixed):
        return False
    if "--state" in values and values["--state"] not in _ISSUE_SEARCH_STATES:
        return False
    limit = values.get("--limit", "1")
    if not limit.isdigit() or int(limit) == 0:
        return False
    if "--json" in values and not set(values["--json"].split(",")) <= (
        _ISSUE_SEARCH_JSON_FIELDS
    ):
        return False
    return True


def _is_header_echo(tokens):
    """True for a plain `echo ...` without redirection: the `== $q` header the
    wrapper prints itself."""
    return tokens[:1] == ["echo"] and not any(
        ">" in token or "<" in token for token in tokens
    )


def _loop_body_has_issue_search(segments, start, loop_var):
    """True if the loop body starting at `segments[start]` is nothing but
    replaceable gh issue searches (and `echo` headers) up to the `done` that
    closes it. Same body walk as _loop_body_sleeps.

    Any other segment (a pipe into jq or xargs, a second command) means the
    loop does more than the wrapper does, so it is not matched: a deny there
    would point at a wrapper that cannot replace it.
    """
    has_search = False
    for index in range(start, len(segments)):
        tokens = segments[index]
        body = tokens[1:] if index == start and tokens[:1] == ["do"] else tokens
        if not body:
            continue
        if body[:1] == ["done"]:
            return has_search
        if _is_replaceable_issue_search(body, loop_var):
            has_search = True
        elif not _is_header_echo(body):
            return False
    return False


def command_has_for_issue_search_loop(command):
    """True if `command` contains `for ...; do ... gh issue list --search ...; done`.

    Never raises: on unparseable input the caller falls through to the normal
    prompt.
    """
    try:
        segments = split_segments(command)
    except ValueError:
        return False

    for index, tokens in enumerate(segments):
        # `for <var> in <words>`; the C-style `for ((...))` has no loop word.
        if tokens[:1] != ["for"] or len(tokens) < 3 or tokens[2] != "in":
            continue
        if _loop_body_has_issue_search(segments, index + 1, tokens[1]):
            return True

    return False


# --- cd-prefixed chains -------------------------------------------------------
# `cd <dir> && <cmd>` is the single most common cause of permission prompts:
# matching only looks at the first word, so the rule that would allow <cmd>
# never applies and the whole command prompts. git -C, npm --prefix and
# env -C <dir> <cmd> all express the same intent as one command, which does
# match.
#
# The rule fires inside ~/Projects as well, even though strip_cd_prefix would
# see through such a chain and approve it. An approved cd chain is
# indistinguishable, from the agent's side, from one that merely has not
# prompted yet — so auto-approving it teaches exactly the shape that prompts
# everywhere else. Denying it uniformly is what makes the alternative stick.


def command_has_cd_prefix_chain(command):
    """True if `command` has a `cd` segment with another command after it.

    A BARE `cd <dir>` is deliberately not matched: it runs nothing after
    itself, so it defeats no permission match and there is no alternative to
    point the reader at. Never raises — on unparseable input the caller falls
    through to the normal prompt.
    """
    try:
        segments = split_segments(command)
    except ValueError:
        return False

    for index, tokens in enumerate(segments):
        # strip_env_invocation too: `env -C <dir> cd /tmp && ...` is the same
        # mistake wearing the approved prefix, and must not launder past it.
        # Likewise a model-typed `rtk cd ...`.
        if strip_rtk_prefix(strip_env_prefix(strip_env_invocation(tokens)))[:1] != ["cd"]:
            continue
        # Only a cd with a command after it defeats a permission match.
        if index + 1 < len(segments):
            return True

    return False


# --- gh text flags with command substitution ----------------------------------
# `gh issue comment N --body "... `code` ..."`: a backtick inside double quotes
# is real command substitution, so the shell runs the quoted text and the
# posted comment silently loses it. `--comment "$(cat f)"` (gh close has no
# --comment-file) defeats first-token matching and prompts. Both have a file
# route, so they are denied with that route as the hint.
#
# Only `gh issue` and `gh pr`: elsewhere the short flags mean something else
# (`gh api -t` is a Go template). The check is on the token content, so a
# substitution inside single quotes is denied too: it prompts anyway, and the
# file route works for it just the same.

GH_TEXT_BODY = "body"
GH_TEXT_TITLE = "title"
GH_TEXT_CLOSE_COMMENT = "close-comment"
# Not a flag: the gh command runs inside a wrapper whose inner command, run
# bare, acts as another identity (gh-app-token.sh), so the hint keeps it.
GH_TEXT_KEEP_WRAPPER = "keep-wrapper"

GH_TEXT_COMMAND_GROUPS = frozenset({"issue", "pr"})
# Subcommands whose --comment has no file form (no --comment-file, no
# --body-file): the route is a separate `gh ... comment --body-file` first.
GH_SPLIT_COMMENT_SUBCOMMANDS = frozenset({"close", "reopen"})
GH_BODY_FLAGS = frozenset({"--body", "-b"})
GH_COMMENT_FLAGS = frozenset({"--comment", "-c"})
# `gh pr merge -t` is --subject.
GH_TITLE_FLAGS = frozenset({"--title", "-t", "--subject"})
# Group-level flag of `gh issue|pr` that takes a value and may stand before
# the subcommand (`gh pr -R o/r close 1`).
GH_REPO_FLAGS = frozenset({"--repo", "-R"})
# Subcommands where a text flag's spelling means something else: a branch or
# base (`gh pr checkout -b`, `gh issue develop -b`), a boolean (`gh issue|pr
# view -c` is --comments, `gh issue develop -c` is --checkout, `gh pr status -c` is --conflict-status, `gh pr review
# -c/--comment` picks the review type) or a Go template (`-t` is --template on
# list, view, status and checks).
GH_NON_TEXT_FLAGS = {
    "checkout": frozenset({"-b"}),
    "develop": frozenset({"-b", "-c"}),
    "view": frozenset({"-c", "-t"}),
    "list": frozenset({"-t"}),
    "status": frozenset({"-c", "-t"}),
    "checks": frozenset({"-t"}),
    "review": frozenset({"-c", "--comment"}),
}
# ~/.claude/bin/gh-save.sh <outfile> <gh-args...> runs `gh <gh-args...>`.
GH_SAVE_WRAPPER = "gh-save.sh"
GH_SAVE_GH_ARGS_START = 2


def _gh_flag_values(args):
    """Yield (flag, value) for every `--flag value`, `-f value`,
    `--flag=value`, `-fvalue` and `-f=value` in `args`. A group of short
    flags (`-dt value`, booleans then a value flag) also yields its last flag
    with the next token. A flag without a following value yields nothing."""
    for index, token in enumerate(args):
        if token.startswith("--"):
            if "=" in token:
                flag, value = token.split("=", 1)
                yield flag, value
            elif index + 1 < len(args):
                yield token, args[index + 1]
        elif token.startswith("-") and len(token) > 2:
            value = token[2:]
            yield token[:2], value[1:] if value.startswith("=") else value
            if token[1:].isalpha() and index + 1 < len(args):
                yield "-" + token[-1], args[index + 1]
        elif token.startswith("-") and index + 1 < len(args):
            yield token, args[index + 1]


def _gh_subcommand(args):
    """The subcommand of `gh issue|pr <args>`: the first positional token,
    skipping group-level flags (and the value of --repo/-R); None when absent."""
    skip_value = False
    for token in args:
        if skip_value:
            skip_value = False
        elif token in GH_REPO_FLAGS:
            skip_value = True
        elif not token.startswith("-"):
            return token
    return None


def _unwrap_command(segment_tokens):
    """The command a segment runs, after the prefixes the hook sees through
    and through any command-running wrappers; None for a malformed wrapper.
    A gh-save.sh call is returned as the gh command it runs."""
    _, command = strip_command_prefixes(segment_tokens)
    if command and command_running_wrapper(command[0]):
        call = _innermost_wrapper_call(command)
        if call.inner is None:
            return None
        _, command = strip_command_prefixes(call.inner)
    if (
        command
        and _is_allowed_bin_token(command[0])
        and os.path.basename(os.path.normpath(command[0])) == GH_SAVE_WRAPPER
    ):
        return ["gh"] + command[GH_SAVE_GH_ARGS_START:]
    return command


def _gh_segment_substitution_kinds(command):
    if (
        len(command) < 3
        or os.path.basename(command[0]) != "gh"
        or command[1] not in GH_TEXT_COMMAND_GROUPS
    ):
        return set()

    subcommand = _gh_subcommand(command[2:])
    splits_comment = subcommand in GH_SPLIT_COMMENT_SUBCOMMANDS
    non_text_flags = GH_NON_TEXT_FLAGS.get(subcommand, frozenset())
    kinds = set()
    for flag, value in _gh_flag_values(command[2:]):
        # Not has_command_substitution: its bare-"$" clause is for segment
        # tokenization, and a flag value of a literal `$` runs nothing.
        if flag in non_text_flags or not ("$(" in value or "`" in value):
            continue
        if flag in GH_COMMENT_FLAGS and splits_comment:
            kinds.add(GH_TEXT_CLOSE_COMMENT)
        elif flag in GH_BODY_FLAGS or flag in GH_COMMENT_FLAGS:
            kinds.add(GH_TEXT_BODY)
        elif flag in GH_TITLE_FLAGS:
            kinds.add(GH_TEXT_TITLE)
    return kinds


def gh_text_substitution_kinds(command):
    """The GH_TEXT_* kinds of every `gh issue|pr` text flag (--body/-b,
    --comment/-c, --title/-t) in `command` whose value contains `$(` or a
    backtick; an empty set when there is none.

    Seen through the same prefixes as approval and into command-running
    wrappers (`gh-app-token.sh -- gh pr comment ...`). Never raises: on
    unparseable input it returns an empty set and the caller falls through.
    """
    try:
        segments = split_segments(command)
    except ValueError:
        return set()

    kinds = set()
    for tokens in segments:
        unwrapped = _unwrap_command(tokens)
        segment_kinds = _gh_segment_substitution_kinds(unwrapped) if unwrapped else set()
        if segment_kinds and _names_identity_wrapper(tokens):
            segment_kinds.add(GH_TEXT_KEEP_WRAPPER)
        kinds |= segment_kinds
    return kinds


def _names_identity_wrapper(tokens):
    """True when a segment runs its command through a wrapper whose inner
    command, run bare, acts as another identity (bare_equivalent False)."""
    return any(
        not COMMAND_RUNNING_WRAPPERS[name].bare_equivalent
        for name in map(command_running_wrapper, tokens)
        if name
    )


GH_TEXT_HINTS = {
    GH_TEXT_CLOSE_COMMENT: (
        "Closing or reopening with a comment: there is no --comment-file, so "
        "split it. Write the text with the Write tool to "
        "/tmp/<project>-<purpose>-<nr>.md, then `gh issue comment N "
        "--body-file <file>` followed by `gh issue close N` with the --reason "
        "you meant, or `gh issue reopen N` (for a PR: `gh pr comment N "
        "--body-file <file>`, then `gh pr close N` or `gh pr reopen N`)."
    ),
    GH_TEXT_BODY: (
        "Write the text with the Write tool to /tmp/<project>-<purpose>-<nr>.md "
        "and pass it with `--body-file <file>` instead of --body/-b/--comment."
    ),
    GH_TEXT_KEEP_WRAPPER: (
        "Keep the wrapper on every command above (`gh-app-token.sh --repo "
        "<owner/repo> -- gh ...`): run bare, gh acts as the user's own GitHub "
        "account instead of the app."
    ),
    GH_TEXT_TITLE: (
        "Write the title as literal text (`--title \"fix: x\"`), without `$(...)` "
        "or backticks."
    ),
}


def gh_text_substitution_reason(kinds):
    """The deny message for the GH_TEXT_* `kinds` found in a command."""
    hints = " ".join(
        GH_TEXT_HINTS[kind]
        for kind in (
            GH_TEXT_CLOSE_COMMENT, GH_TEXT_BODY, GH_TEXT_TITLE, GH_TEXT_KEEP_WRAPPER
        )
        if kind in kinds
    )
    return (
        "Hook: `$(...)` or a backtick in a gh --body/--comment/--title value is "
        "denied. Unquoted or inside double quotes it is command substitution: "
        "the shell runs it before gh sees the text (an unescaped backtick "
        "silently drops that part of the posted text), and it defeats "
        "permission matching. Single-quoted or escaped, the file route below "
        "works just the same and needs no quoting at all. " + hints
    )


def is_segment_safe(segment_tokens, rules=NO_BASH_RULES):
    """A segment is safe if, after stripping cd/env prefixes, its first
    token is on ALLOWLIST or a ~/.claude/bin/ script — with no command
    substitution anywhere in it (git commit is the sole carve-out, since
    git-commit.sh already handles quoting/heredoc bodies safely).

    A command-running wrapper is safe when its inner command is: safe by these
    same rules, or allowed by the settings `rules` (matched after the same
    prefix stripping, see is_allowed_by_settings). A settings deny or ask rule
    on the inner command, raw or stripped, blocks it either way.

    An `env` invocation (strip_env_invocation) is stripped BEFORE plain
    VAR=value assignments, so `env FOO=bar git status` is judged exactly like
    the bare `FOO=bar git status`. A model-typed `rtk` / `rtk proxy` prefix is
    stripped last, so `FOO=1 rtk grep ...` is judged as `grep ...`.
    """
    if not segment_tokens:
        return True

    env_stripped, stripped = strip_command_prefixes(segment_tokens)
    if not is_trusted_rtk_wrap(env_stripped):
        return False
    if not stripped:
        # A bare `rtk` / `rtk proxy` runs no wrapped command; never approve it.
        return not env_stripped

    first = stripped[0]
    is_git_commit = first == "git" and len(stripped) > 1 and stripped[1] == "commit"

    if has_heredoc(segment_tokens):
        return False

    if has_process_substitution(segment_tokens):
        return False

    if has_command_substitution(segment_tokens) and not is_git_commit:
        return False

    if is_git_commit:
        return not _has_denied_git_config_flag(stripped)

    wrapper = command_running_wrapper(first)
    if wrapper:
        # `<wrapper> --help` runs nothing but the script's own help text, and
        # global CLAUDE.md points at that text for a wrapper's details.
        if len(stripped) == 2 and stripped[1] in WRAPPER_HELP_FLAGS:
            return True
        inner = COMMAND_RUNNING_WRAPPERS[wrapper].parse(stripped[1:])
        if inner is None or is_blocked_by_settings(inner, rules):
            return False
        return is_segment_safe(inner, rules) or is_allowed_by_settings(inner, rules)

    if (
        first not in ALLOWLIST
        and not _is_allowed_bin_token(first)
        and not _is_venv_bin_token(first)
    ):
        return False

    if first == "git":
        return _is_safe_git_invocation(stripped)
    if first == "docker":
        return _is_safe_docker_invocation(stripped)
    if first == "find":
        return _is_safe_find_invocation(stripped)

    return True


def command_has_sed_file_read(command):
    """True if any segment of `command` uses sed as a file reader. False
    (never raises) on unparseable input — the caller falls through."""
    try:
        segments = split_segments(command)
    except ValueError:
        return False

    return any(
        is_sed_file_read(strip_rtk_prefix(strip_env_prefix(strip_cd_prefix(segment))))
        for segment in segments
    )


def command_has_sed_in_place_edit(command):
    """True if any segment of `command` edits a file in place through sed.
    False (never raises) on unparseable input — the caller falls through."""
    try:
        segments = split_segments(command)
    except ValueError:
        return False

    return any(
        is_sed_in_place_edit(strip_command_prefixes(segment)[1])
        for segment in segments
    )


def command_has_sed_html_tag_strip(command):
    """True if any segment of `command` strips HTML tags through sed. False
    (never raises) on unparseable input — the caller falls through."""
    try:
        segments = split_segments(command)
    except ValueError:
        return False

    return any(
        is_sed_html_tag_strip(strip_command_prefixes(segment)[1])
        for segment in segments
    )


def is_command_safe(command, rules=NO_BASH_RULES):
    """True if every segment of `command` is safe under the settings `rules`.
    False (never raises) on unparseable input — the caller falls through to
    the normal prompt."""
    try:
        segments = split_segments(command)
    except ValueError:
        return False

    return all(is_segment_safe(segment, rules) for segment in segments)


def main():
    raw = sys.stdin.read()
    try:
        payload = json.loads(raw)
    except (json.JSONDecodeError, TypeError):
        return 0

    command = payload.get("tool_input", {}).get("command", "")
    if not command:
        return 0

    # Deny wins over allow: a chain that is otherwise fully allowlisted is
    # still denied when one of its segments edits or reads a file through sed.
    # The edit check runs first: `sed -n -i '1,5p' f` matches the read shape
    # too, but it rewrites the file, so the Edit hint is the right one.
    if command_has_sed_in_place_edit(command):
        output = {
            "hookSpecificOutput": {
                "hookEventName": "PreToolUse",
                "permissionDecision": "deny",
                "permissionDecisionReason": (
                    "Hook: `sed -i` edits a file. Use Edit (exact string "
                    "replacement; allowlisted, no prompt). For a multi-line "
                    "rewrite, Read then Write."
                ),
            }
        }
        print(json.dumps(output))
        return 0

    if command_has_sed_file_read(command):
        output = {
            "hookSpecificOutput": {
                "hookEventName": "PreToolUse",
                "permissionDecision": "deny",
                "permissionDecisionReason": (
                    "Hook: `sed -n 'X,Yp' <file>` is a file read. Use the Read "
                    "tool with offset/limit instead — it is allowlisted, shows "
                    "line numbers, and needs no permission prompt."
                ),
            }
        }
        print(json.dumps(output))
        return 0

    if command_has_sed_html_tag_strip(command):
        output = {
            "hookSpecificOutput": {
                "hookEventName": "PreToolUse",
                "permissionDecision": "deny",
                "permissionDecisionReason": (
                    "Hook: `sed 's/<[^>]*>//g'` reads HTML by stripping tags, "
                    "which leaves entities, script and style bodies and split "
                    "words, and prompts every time. Convert the page once with "
                    "`markitdown <file> -o <scratch>/page.md`, then use Read or "
                    "Grep on the Markdown (no prompt, and it can be searched "
                    "again without refetching). Piped output (`curl ... | sed`) "
                    "goes to a file first. For a quick look, Read the HTML "
                    "file directly."
                ),
            }
        }
        print(json.dumps(output))
        return 0

    if command_has_python_file_read(command):
        output = {
            "hookSpecificOutput": {
                "hookEventName": "PreToolUse",
                "permissionDecision": "deny",
                "permissionDecisionReason": (
                    "Hook: inline Python that opens a file is a file read. Use "
                    "Read (with offset/limit), Grep to search, or Edit to "
                    "modify — they are allowlisted and need no permission "
                    "prompt. Python for calculation or data transformation "
                    "with no file access stays fine."
                ),
            }
        }
        print(json.dumps(output))
        return 0

    if command_has_for_issue_search_loop(command):
        output = {
            "hookSpecificOutput": {
                "hookEventName": "PreToolUse",
                "permissionDecision": "deny",
                "permissionDecisionReason": (
                    "Hook: a `for` loop over `gh issue list --search` starts "
                    "with `for`, so permission matching never sees `gh` and it "
                    "prompts every time. Use ~/.claude/bin/batch-issue-search.sh "
                    "[--repo <owner/repo>] [--state open|closed|all] [--limit N] "
                    "[--] <query> [query...] instead (a negation query such as "
                    "-label:wontfix is taken as it is; put `--` before a query "
                    "that starts with `--`): one call for all queries, "
                    "grouped per query, with a summary of the issues several "
                    "queries found (the likeliest duplicates). It defaults to "
                    "--state all and matches Bash(~/.claude/bin/*)."
                ),
            }
        }
        print(json.dumps(output))
        return 0

    if command_has_until_sleep_wait_loop(command):
        output = {
            "hookSpecificOutput": {
                "hookEventName": "PreToolUse",
                "permissionDecision": "deny",
                "permissionDecisionReason": (
                    "Hook: `until ...; do sleep N; done` waiting on a file is a "
                    "wait loop. Use ~/.claude/bin/wait-for-pattern.sh "
                    "[--newer-than <epoch>] <file> <extended-regex> "
                    "[timeout-seconds] [poll-seconds] instead: it matches "
                    "Bash(~/.claude/bin/*) and needs no permission prompt. The "
                    "file need not exist yet. For a file with a fixed name that "
                    "an earlier run may have written (a per-task progress "
                    "file), record SPAWNED_AT=$(date +%s) before starting the "
                    "process and pass --newer-than $SPAWNED_AT, or the "
                    "previous run's DONE answers for the new one. Loops waiting on "
                    "anything else (an HTTP status, a container state, a "
                    "command's exit status) are not affected by this rule."
                ),
            }
        }
        print(json.dumps(output))
        return 0

    # Before the cd-chain check: `cd x && gh ... --body "$(cat f)"` needs the
    # body-file route, and that hint fixes the cd as well once rewritten.
    gh_kinds = gh_text_substitution_kinds(command)
    if gh_kinds:
        output = {
            "hookSpecificOutput": {
                "hookEventName": "PreToolUse",
                "permissionDecision": "deny",
                "permissionDecisionReason": gh_text_substitution_reason(gh_kinds),
            }
        }
        print(json.dumps(output))
        return 0

    if command_has_cd_prefix_chain(command):
        output = {
            "hookSpecificOutput": {
                "hookEventName": "PreToolUse",
                "permissionDecision": "deny",
                "permissionDecisionReason": (
                    "Hook: `cd <dir> && <cmd>` defeats permission matching — "
                    "rules match the first word, which is `cd`, so the rule "
                    "that would allow <cmd> never applies and this prompts "
                    "every time. Use `git -C <dir> <args>` for git, "
                    "`npm --prefix <dir> <args>` for npm, or "
                    "`env -C <dir> <cmd>` for anything else that genuinely "
                    "needs its working directory. All three are a single "
                    "command, so they match normally. `env -C` is auto-approved "
                    "only when <dir> is inside ~/Projects AND <cmd> would be "
                    "approved on its own; anything else still prompts. "
                    "`bash -c \"cd x && ...\"` is no way around this."
                ),
            }
        }
        print(json.dumps(output))
        return 0

    # The project settings are those of the directory the command runs in.
    rules = load_bash_rules(
        payload.get("cwd") or os.getcwd(),
        claude_home=os.environ.get(CONFIG_DIR_ENV) or CLAUDE_HOME,
    )

    # Not silence: Bash(~/.claude/bin/*) would approve the wrapper without a
    # prompt, whatever command it was handed. Not "ask" either: a hook ask
    # overrides the allow rules and the auto-mode classifier, so it stalls
    # every session nobody is watching. A deny with a hint lets the agent run
    # the inner command bare, where the normal permission flow decides.
    wrapper = unapprovable_wrapper(command, rules)
    if wrapper:
        output = {
            "hookSpecificOutput": {
                "hookEventName": "PreToolUse",
                "permissionDecision": "deny",
                "permissionDecisionReason": unapprovable_wrapper_reason(wrapper),
            }
        }
        print(json.dumps(output))
        return 0

    if is_command_safe(command, rules):
        output = {
            "hookSpecificOutput": {
                "hookEventName": "PreToolUse",
                "permissionDecision": "allow",
                "permissionDecisionReason": "Hook: all command segments allowlisted",
            }
        }
        print(json.dumps(output))

    return 0


if __name__ == "__main__":
    sys.exit(main())
