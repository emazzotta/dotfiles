#!/bin/bash
# Shared argument parsing, checkout and worktree resolution and Maven helpers
# for leorun, lmtrun and capxrun.
# Source as: source "${BASH_SOURCE[0]%/*}/leorunlib.sh"
# The consumer sets LR_NAME, LR_DIR (its main checkout), LR_MARKER (a file
# that only its checkouts hold), LR_JAVA and LR_OWN_DEPS (see leodepslib.sh),
# and defines show_help. Setting
# LR_ACCEPTS_INSTALL=true makes lr_parse_args accept -i/--install.
# shellcheck disable=SC2034  # the LR_ globals are read by the sourcing script

# shellcheck source=javalib.sh
source "${BASH_SOURCE[0]%/*}/javalib.sh"
# shellcheck source=leodepslib.sh
source "${BASH_SOURCE[0]%/*}/leodepslib.sh"

export LEONARDO_PROJECTS="$HOME/Projects/leo-productions"
readonly LR_WORKTREE_DIR=".claude/worktrees"
readonly LR_COMMONS_SETTINGS="commons/configs/maven_settings.xml"

LR_MODE="normal"
LR_TARGET=""
LR_INSTALL=""
LR_RUN_DIR=""
LR_MVN_SETTINGS_ARGS=()

lr_is_git_crypted() {
    local header
    header=$(head -c 10 "$1" | tr -d '\0')
    [[ "$header" == GITCRYPT* ]]
}

lr_resolve_settings_args() {
    local settings_path="$1/$LR_COMMONS_SETTINGS"
    if [ -f "$settings_path" ] && ! lr_is_git_crypted "$settings_path"; then
        LR_MVN_SETTINGS_ARGS=(-s "$LR_COMMONS_SETTINGS")
    else
        LR_MVN_SETTINGS_ARGS=()
    fi
}

lr_run_mvn() {
    mvn "$@" ${LR_MVN_SETTINGS_ARGS[@]+"${LR_MVN_SETTINGS_ARGS[@]}"} ${LD_MVN_ARGS[@]+"${LD_MVN_ARGS[@]}"}
}

lr_git() {
    git -C "$LR_DIR" "$@"
}

lr_is_checkout() {
    [ -f "$1/$LR_MARKER" ]
}

lr_enclosing_checkout() {
    local toplevel
    toplevel=$(git rev-parse --show-toplevel 2>/dev/null) || return 1
    lr_is_checkout "$toplevel" || return 1
    printf '%s\n' "$toplevel"
}

lr_worktree_named() {
    local path="$LR_DIR/$LR_WORKTREE_DIR/$1"
    lr_is_checkout "$path" || return 1
    printf '%s\n' "$path"
}

lr_has_branch() {
    lr_git show-ref --verify --quiet "refs/heads/$1" ||
        lr_git show-ref --verify --quiet "refs/remotes/origin/$1"
}

lr_fetch_branch() {
    lr_git fetch origin "$1" >&2 && lr_has_branch "$1"
}

lr_find_checkout() {
    if [ -z "$1" ]; then
        lr_enclosing_checkout || printf '%s\n' "$LR_DIR"
        return 0
    fi
    lr_git wt path "$1" 2>/dev/null || lr_worktree_named "$1"
}

lr_require_branch() {
    if ! lr_has_branch "$1" && ! lr_fetch_branch "$1"; then
        echo "Error: no branch or worktree named $1, here or on origin" >&2
        return 1
    fi
}

lr_resolve_checkout() {
    lr_find_checkout "$1" && return 0
    lr_require_branch "$1" && lr_git wt add "$1"
}

lr_print_branch() {
    local checkout
    if ! checkout=$(lr_find_checkout "$1"); then
        lr_require_branch "$1" && printf '%s\n' "$1"
        return
    fi
    if ! git -C "$checkout" symbolic-ref -q --short HEAD; then
        echo "Error: $checkout has no branch checked out" >&2
        return 1
    fi
}

lr_worktree_names() {
    local path
    for path in "$LR_DIR/$LR_WORKTREE_DIR"/*/; do
        path="${path%/}"
        if lr_is_checkout "$path"; then
            printf '%s\n' "${path##*/}"
        fi
    done
}

lr_complete_next_word() {
    while [ $# -gt 0 ]; do
        case "$1" in
            -i|--install) [ $# -gt 1 ] || return 0; shift ;;
            -*) ;;
            *) return 0 ;;
        esac
        shift
    done
    { lr_git wt --complete add; lr_worktree_names; } 2>/dev/null | sort -u
}

lr_reject_usage() {
    echo "$1" >&2
    show_help
    exit 1
}

# Sets LR_MODE, LR_TARGET and LR_INSTALL; exits for --help, --complete and
# --print-branch.
lr_parse_args() {
    while [ $# -gt 0 ]; do
        case "$1" in
            -h|--help)
                show_help
                exit 0
                ;;
            --complete)
                shift
                lr_complete_next_word "$@" || true
                exit 0
                ;;
            --print-branch)
                lr_print_branch "${2:-}"
                exit
                ;;
            --windows-deps-args)
                ld_windows_args
                exit
                ;;
            -f|--fast)
                LR_MODE="fast"
                shift
                ;;
            -q|--quick)
                LR_MODE="quick"
                shift
                ;;
            -i|--install)
                if [ "${LR_ACCEPTS_INSTALL:-false}" != true ]; then
                    lr_reject_usage "Unknown option: $1"
                fi
                LR_INSTALL="$2"
                shift 2
                ;;
            -*)
                lr_reject_usage "Unknown option: $1"
                ;;
            *)
                if [ -n "$LR_TARGET" ]; then
                    lr_reject_usage "Unexpected argument: $1 (already running $LR_TARGET)"
                fi
                LR_TARGET="$1"
                shift
                ;;
        esac
    done
}

# Resolves LR_TARGET to a checkout, enters it as LR_RUN_DIR, switches to
# LR_JAVA, picks the checkout's Maven settings and, unless the run reuses the
# last build or installs with -i, where our own dependencies come from.
lr_enter_checkout() {
    if ! lr_is_checkout "$LR_DIR"; then
        echo "Error: $LR_NAME project not found (missing $LR_MARKER in $LR_DIR)" >&2
        exit 1
    fi

    LR_RUN_DIR=$(lr_resolve_checkout "$LR_TARGET") || exit 1
    cd "$LR_RUN_DIR"
    echo "Running from: $LR_RUN_DIR ($(git rev-parse --abbrev-ref HEAD))"

    if ! jh_use "$LR_JAVA"; then
        echo "Error: $LR_NAME needs Java $LR_JAVA - install it with 'sdk install java'" >&2
        exit 1
    fi

    lr_resolve_settings_args "$LR_RUN_DIR"
    if [ "$LR_MODE" != fast ] && [ -z "$LR_INSTALL" ]; then
        ld_prepare_dependencies
    fi
}
