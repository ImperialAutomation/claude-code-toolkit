#!/usr/bin/env bash
# git-env.sh — clear the git environment that redirects repository discovery.
#
# Source this, then call git_env_isolate before the git call it guards:
#
#     # shellcheck source=bin/lib/git-env.sh
#     . "$(dirname "${BASH_SOURCE[0]}")/lib/git-env.sh"
#     git_env_load || exit 2   # once, in the parent shell
#     top=$(git_env_isolate && git -C "$dir" rev-parse --show-toplevel)
#
# WHY THIS EXISTS
#
# A script that decides something from `git -C <dir> ...` (which repository a
# tree belongs to, which worktrees it has) gets the answer for <dir> only when
# nothing in the environment overrides discovery. An exported GIT_DIR,
# GIT_COMMON_DIR, GIT_WORK_TREE and the like make git describe another
# repository instead, silently (#338). A prompt-free script that admits a tree
# on such an answer can then be steered into an unrelated one.
#
# The set comes from git itself: `git rev-parse --local-env-vars` lists every
# repository-local variable of the installed git, so a variable a later git
# adds is covered without an edit here. That list leaves out the two discovery
# controls below, which are added by name.

# Variables that change how git discovers a repository but are not in the
# --local-env-vars list.
GIT_ENV_DISCOVERY_VARS=(GIT_CEILING_DIRECTORIES GIT_DISCOVERY_ACROSS_FILESYSTEM)

# The names git_env_isolate clears, filled once by git_env_load.
GIT_ENV_NAMES=()

# Fill GIT_ENV_NAMES with every repository-local git variable and the discovery
# controls, unsetting nothing. Asks git only on the first call: call it in the
# parent shell before the subshells, so git_env_isolate in each of them reuses
# the list instead of forking git again. Fails when git cannot list them.
git_env_load() {
    [[ ${#GIT_ENV_NAMES[@]} -gt 0 ]] && return 0
    local vars
    vars=$(git rev-parse --local-env-vars 2>/dev/null) && [[ -n "$vars" ]] || return 1
    # One name per line; read as lines so the caller's IFS does not matter.
    mapfile -t GIT_ENV_NAMES <<<"$vars"
    GIT_ENV_NAMES+=("${GIT_ENV_DISCOVERY_VARS[@]}")
}

# The names of git_env_load that carry the caller's git configuration
# (GIT_CONFIG_COUNT also covers the GIT_CONFIG_KEY_<n>/GIT_CONFIG_VALUE_<n> it
# points at, which git does not list). They change settings, not which
# repository git describes. Named one by one: any other name git lists, also a
# later one that happens to start with GIT_CONFIG, is cleared.
GIT_ENV_CONFIG_VARS=(GIT_CONFIG GIT_CONFIG_PARAMETERS GIT_CONFIG_COUNT)

# Unset every name of git_env_load in the calling shell; with --keep-config,
# every name except the configuration ones above. Fails, changing nothing, when
# git cannot list them or on an unknown argument. Fails too when one of them is
# readonly: the other names are still unset, the readonly one stays.
# Call it in a subshell (`( git_env_isolate && git ... )`,
# `$(git_env_isolate && git ...)`) to clear only that git call's environment.
git_env_isolate() { # [--keep-config]
    local keep_config=false
    case "${1:-}" in
        "") ;;
        --keep-config) keep_config=true ;;
        *) echo "git_env_isolate: unknown argument: $1" >&2; return 1 ;;
    esac
    git_env_load || return 1
    local names=("${GIT_ENV_NAMES[@]}") name keep kept
    if $keep_config; then
        names=()
        # Compared name by name, so the caller's IFS does not matter.
        for name in "${GIT_ENV_NAMES[@]}"; do
            kept=false
            for keep in "${GIT_ENV_CONFIG_VARS[@]}"; do
                [[ "$name" == "$keep" ]] && kept=true && break
            done
            $kept || names+=("$name")
        done
    fi
    # -v: a shell function of the same name is not a variable to clear.
    unset -v "${names[@]}" 2>/dev/null
}
