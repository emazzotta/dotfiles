#!/bin/bash
# Shared by tgf, tgm, tgv and tgup.
# Source as: source "$(dirname "${BASH_SOURCE[0]}")/telegramlib.sh"

TELEGRAM_API="https://api.telegram.org"

telegram_usage_guard() {
    local usage
    usage="usage: $(basename "$0") $1"
    case "${2:-}" in
        -h|--help) echo "$usage"; exit 0 ;;
        "") echo "$usage" >&2; exit 1 ;;
    esac
}

# Takes each named setting from the environment, the dotfiles .env or envify.
telegram_load() {
    if [[ -f "${DOTFILESPATH:-}/.env" ]]; then
        # shellcheck source=/dev/null
        source "${DOTFILESPATH}/.env"
    fi
    local name missing=()
    for name in "$@"; do
        [[ -n "${!name:-}" ]] || missing+=("$name")
    done
    if [[ ${#missing[@]} -gt 0 ]]; then
        # shellcheck source=/dev/null
        source envify "${missing[@]}"
    fi
    for name in "$@"; do
        [[ -n "${!name:-}" ]] || return 1
    done
}

# Sets TELEGRAM_URL from an optional bot key. Further names load in the same prompt.
# shellcheck disable=SC2034
telegram_url() {
    local key="${1:-}"
    shift
    local needed=("$@")
    [[ -n "$key" ]] || needed+=(TELEGRAM_FILE_BOT_KEY)
    if [[ ${#needed[@]} -gt 0 ]] && ! telegram_load "${needed[@]}"; then
        echo "No Telegram bot key or chat: pass them or store ${needed[*]}" >&2
        return 1
    fi
    TELEGRAM_URL="${TELEGRAM_API}/bot${key:-$TELEGRAM_FILE_BOT_KEY}"
}

# Sets TELEGRAM_CHAT and TELEGRAM_URL for the sourcing script, from an optional chat and bot key.
# shellcheck disable=SC2034
telegram_target() {
    if [[ -n "${1:-}" ]]; then
        telegram_url "${2:-}" || return 1
    else
        telegram_url "${2:-}" TELEGRAM_DEFAULT_CHAT || return 1
    fi
    TELEGRAM_CHAT="${1:-$TELEGRAM_DEFAULT_CHAT}"
}
