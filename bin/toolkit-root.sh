#!/usr/bin/env bash
# toolkit-root.sh: print the root of the toolkit checkout this machine runs.
#
# The skills run in a project repo, so a bare `docs/...` path resolves against
# the project, not the toolkit. The toolkit root is the parent directory of
# `readlink -f ~/.claude/skills` (install.sh symlinks ~/.claude/skills into the
# checkout). `readlink` has no allow rule in the shipped settings, so calling
# it directly prompts and hangs an unattended session; this wrapper matches
# Bash(~/.claude/bin/*) and runs without a prompt.
#
# Usage:
#   toolkit-root.sh
#
#   Prints the toolkit root on stdout, e.g. /home/me/Projects/claude-code-toolkit.
#   The escalation list is then <root>/docs/escalation-list.md.
#
#   When ~/.claude/skills is a plain directory (not a symlink), it prints its
#   parent, ~/.claude, where no docs/ live: the caller's read of a file under
#   it fails and names the path.
#
# Exit codes:
#   0  root printed
#   1  ~/.claude/skills does not exist, is a dangling symlink or a symlink
#      loop; nothing on stdout, the reason on stderr
#   2  usage error

set -uo pipefail

readonly EXIT_UNRESOLVED=1
readonly EXIT_USAGE=2

SKILLS_LINK="$HOME/.claude/skills"

# Options are checked only as the sole argument, so the outcome does not depend
# on argument order: any other argument list is a usage error.
if [[ $# -eq 1 && ( "$1" == "-h" || "$1" == "--help" ) ]]; then
    awk 'NR == 1 { next } /^#/ { sub(/^# ?/, ""); print; next } { exit }' "$0"
    exit 0
fi

if [[ $# -ne 0 ]]; then
    echo "usage: $(basename "$0")" >&2
    exit "$EXIT_USAGE"
fi

if [[ -L "$SKILLS_LINK" && ! -e "$SKILLS_LINK" ]]; then
    # -e follows the link: false for a missing target and for a symlink loop.
    echo "toolkit root unknown: $SKILLS_LINK is a dangling symlink or a symlink loop, pointing to $(readlink "$SKILLS_LINK") (checkout moved? remove the link, then run install.sh)" >&2
    exit "$EXIT_UNRESOLVED"
fi

if [[ ! -e "$SKILLS_LINK" ]]; then
    echo "toolkit root unknown: $SKILLS_LINK does not exist (run install.sh)" >&2
    exit "$EXIT_UNRESOLVED"
fi

skills=$(readlink -f "$SKILLS_LINK") || {
    echo "toolkit root unknown: $SKILLS_LINK does not resolve" >&2
    exit "$EXIT_UNRESOLVED"
}
dirname "$skills"
