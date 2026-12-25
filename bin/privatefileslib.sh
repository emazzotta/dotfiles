#!/bin/bash
# The files that stay out of this public repo, shared by setup and private-files-sync.
# keyguard holds a copy of each under its name.
# Source as: source "$(dirname "${BASH_SOURCE[0]}")/privatefileslib.sh"

# One NAME|path line per file.
pf_list() {
    printf '%s|%s\n' \
        PRIVATE_SSH_CONFIG "$HOME/.ssh/config.d/50-private.conf" \
        PRIVATE_RESOLVER_LEONARDO "${PRIVATE_RESOLVER_DIR:-/etc/resolver}/leonardo.local" \
        PRIVATE_KRB5_CONF "$HOME/.krb5.conf" \
        PRIVATE_POWERSHELL "${DOTFILESPATH:-$HOME/dotfiles}/powershell/.config/powershell/modules/Private.ps1" \
        PRIVATE_DOTFILES_ENV "${DOTFILESPATH:-$HOME/dotfiles}/.env"
}

pf_restore_file() {
    local target=$1 content=$2 as=()
    [[ "$target" == /etc/* ]] && as=(sudo)
    [[ -s "$target" ]] && return 0
    ${as[@]+"${as[@]}"} rm -f "$target"
    ${as[@]+"${as[@]}"} mkdir -p "$(dirname "$target")"
    printf '%s\n' "$content" | ${as[@]+"${as[@]}"} tee "$target" >/dev/null
}

# Writes each file that is missing or empty from its keyguard copy.
pf_restore() {
    local entry name entries=() names=() missing=false
    while IFS= read -r entry; do
        entries+=("$entry")
        names+=("${entry%%|*}")
        [[ -s "${entry#*|}" ]] || missing=true
    done < <(pf_list)
    "$missing" || return 0
    # shellcheck source=/dev/null
    if ! source "$DOTFILESPATH/bin/envify" "${names[@]}"; then
        printf 'Warning: private host files not restored\n'
        return 0
    fi
    for entry in "${entries[@]}"; do
        name=${entry%%|*}
        pf_restore_file "${entry#*|}" "${!name}"
    done
}
