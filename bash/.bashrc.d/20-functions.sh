#!/bin/bash
load() {
    [[ -f "$1" ]] && source "$1"
}

ep() {
    local rcd="$HOME/.bashrc.d"
    [ -d "$rcd" ] || rcd="$HOME/dotfiles/bash/.bashrc.d"

    case "${1:-}" in
        -h|--help)
            cat <<EOF
Usage: ep [<name>|-l|--list|-h|--help]

Browse or edit shell config chunks in $rcd.

  ep              Pick a file via fzf (falls back to \$EDITOR directory view)
  ep <name>       Jump to the definition of alias/export/function <name>
  ep -l, --list   List every definition grouped by file, via less
  ep -h, --help   Show this help
EOF
            return 0
            ;;
        -l|--list)
            {
                local f
                for f in "$rcd"/[0-9]*.sh; do
                    [ -r "$f" ] || continue
                    printf '\n\033[1;36m=== %s ===\033[0m\n' "$(basename "$f")"
                    grep -E '^(alias |export |function |[a-zA-Z_][a-zA-Z0-9_]*[[:space:]]*\(\))' "$f"
                done
            } | less -FRX
            return 0
            ;;
        "")
            if command -v fzf >/dev/null 2>&1; then
                local lines
                lines=$(awk '
                    FNR == 1 { fname = FILENAME; sub(".*/", "", fname) }
                    NF > 0 { printf "%-25s  %4d  %s\n", fname, FNR, $0 }
                ' "$rcd"/[0-9]*.sh 2>/dev/null)
                [ -z "$lines" ] && return 0
                local picked
                picked=$(printf '%s\n' "$lines" | fzf \
                    --tiebreak=begin,index \
                    --preview "awk -v n={2} 'NR>=n-8 && NR<=n+16 {printf \"%s%4d  %s\n\", (NR==n?\"> \":\"  \"), NR, \$0}' '$rcd/{1}'" \
                    --preview-window=right:60% \
                    --header 'edit which line? (matches name + content)' \
                    --height=70%)
                [ -z "$picked" ] && return 0
                local file line
                file=$(echo "$picked" | awk '{print $1}')
                line=$(echo "$picked" | awk '{print $2}')
                "$EDITOR" "+$line" "$rcd/$file"
            else
                "$EDITOR" "$rcd"
            fi
            source "$HOME/.bashrc"
            return 0
            ;;
        -*)
            printf 'unknown option: %s\n' "$1" >&2
            return 2
            ;;
        *)
            local name="$1"
            local esc
            esc=$(printf '%s' "$name" | sed 's/[][\.*^$+?(){}|/]/\\&/g')
            local hit
            hit=$(grep -HnE "^(alias ${esc}=|export ${esc}=|function[[:space:]]+${esc}([[:space:]]|\(|\$)|${esc}[[:space:]]*\(\))" \
                "$rcd"/[0-9]*.sh 2>/dev/null | head -1)
            if [ -z "$hit" ]; then
                printf 'no definition for: %s\n' "$name" >&2
                return 1
            fi
            local file line
            file="${hit%%:*}"
            line="${hit#*:}"
            line="${line%%:*}"
            "$EDITOR" "+$line" "$file"
            source "$HOME/.bashrc"
            return 0
            ;;
    esac
}

# function keyword: g() would not parse in a shell that still holds an alias g
function g {
    local target
    target=$(repo "$@") || return
    cd "$target" || return
}

# function keyword: kc() would not parse in a shell that still holds the old alias kc
function kc {
    case "${1:-}" in
        -h|--help) kubeconf "$@"; return ;;
    esac
    local config
    config=$(kubeconf "$@") || return
    export KUBECONFIG="$config"
    echo "Switched context to $1"
}

function leoprops {
    local version="${1:-26}"
    vi "$HOME/.leonardo/$version/LEONARDO_$version.props"
}

gco() {
    local checkout
    if [ $# -eq 1 ] && checkout=$(_gco_hop_target "$1"); then
        _gco_hop "$checkout"
    else
        _gco_checkout "$@"
    fi
}

_gco_hop_target() {
    local ref="$1" toplevel checkout
    toplevel=$(git rev-parse --show-toplevel 2>/dev/null) || return 1
    if [ "$ref" = - ]; then
        if [ "$toplevel" = "${_gco_hop_to:-}" ] && [ -d "$_gco_hop_from" ]; then
            printf '%s\n' "$_gco_hop_from"
            return
        fi
        ref=$(git rev-parse --abbrev-ref '@{-1}' 2>/dev/null) || return 1
        [ -n "$ref" ] || return 1
    fi
    checkout=$(git wt path "$ref" 2>/dev/null) && [ "$checkout" != "$toplevel" ] &&
        printf '%s\n' "$checkout"
}

_gco_hop() {
    local from="$PWD"
    cd "$1" || return
    _gco_hop_from=$from
    _gco_hop_to=$(git rev-parse --show-toplevel)
}

_gco_checkout() {
    local head
    head=$(git rev-parse --symbolic-full-name HEAD 2>/dev/null)
    git checkout "$@" || return
    if [ "$(git rev-parse --symbolic-full-name HEAD 2>/dev/null)" != "$head" ]; then
        unset _gco_hop_from _gco_hop_to
    fi
}

load "$CUSTOM_BIN_DIR/javalib.sh"

j() {
    if [ $# -eq 0 ]; then
        echo "Usage: j <version>"
        return 1
    fi

    jh_use "$@"
}

superocd() {
    echo "Starting superocd sequence..."

    if [ "$DOTFILES_OS" = "macos" ]; then
        _superocd_mac_start || return
    fi

    update && \
    gupallin "$HOME" && \
    zgen update <<< "n" &> /dev/null && \
    gck "$WDIR" || return

    if [ "$DOTFILES_OS" = "macos" ]; then
        _superocd_mac_finish
    fi
}

# Pull before ocd pushes: the push is rejected whenever the devbox pushed dotfiles first.
_superocd_mac_start() {
    sshkeyadd && \
    git -C "$DOTFILESPATH" pull --rebase --autostash --quiet && \
    { private-files-sync || true; } && \
    ocd && \
    tmux-agent install && \
    webterminalupdate && \
    devbox-drive --mount && \
    rmraycastclipboard && \
    rmmac && \
    rm_old_gitlab_builds
}

_superocd_mac_finish() {
    source envify MAC_SUDO_PW GOOGLE_DOCUMENTS_API_KEY NOTION_API_KEY PASSWORD_ZIPS GSHEET_BACKUP_SHEET_ID && \
    kill_unwanted_processes && \
    rm_launch_items && \
    { keepass_backup || echo "WARNING: the KeePass backup failed, the other backups go on" >&2; } && \
    gsheet_backup -e "$GSHEET_BACKUP_SHEET_ID" "$GDRIVEDIR/Dokumente/Docs/Automated_Backups" && \
    notion_backup "$GDRIVEDIR/Dokumente/Docs/Automated_Backups"
}

# Deploys only when the pull brought new commits, or always with --force.
webterminalupdate() {
    local repo="$PRIVATE_PROJECTS/web-terminal" force=false before
    case "${1:-}" in
        "") ;;
        --force) force=true ;;
        *) echo "Usage: webterminalupdate [--force]" >&2; return 2 ;;
    esac
    before=$(git -C "$repo" rev-parse HEAD) && \
    git -C "$repo" pull || return
    if [ "$force" = false ] && [ "$(git -C "$repo" rev-parse HEAD)" = "$before" ]; then
        echo "web-terminal unchanged at ${before:0:7}, nothing to deploy (--force redeploys)"
        return 0
    fi
    "$repo/deploy/macos/install.sh" update
}

_open_in_default_browser() {
    local url="$1"
    local plist="$HOME/Library/Preferences/com.apple.LaunchServices/com.apple.launchservices.secure.plist"
    local bundle_id=""
    if [ -r "$plist" ]; then
        bundle_id=$(python3 - "$plist" <<'PY' 2>/dev/null
import plistlib, sys
with open(sys.argv[1], "rb") as f:
    handlers = plistlib.load(f).get("LSHandlers", [])
for scheme in ("https", "http"):
    for h in handlers:
        if h.get("LSHandlerURLScheme") == scheme and h.get("LSHandlerRoleAll"):
            print(h["LSHandlerRoleAll"])
            sys.exit(0)
PY
        )
    fi
    if [ -n "$bundle_id" ]; then
        open -b "$bundle_id" "$url"
    else
        open "$url"
    fi
}
