#!/bin/bash
# Chooses where the Maven dependencies that Leonardo developers maintain come
# from on a leorun, lmtrun or capxrun run: the released jars on
# Nexus/Reposilite, or a branch or worktree of each, built and installed first.
# Sourced by leorunlib.sh. The consumer sets LR_OWN_DEPS, the names below that
# it depends on. LR_DEPS answers without a dialog: "released", or
# "name=branch,name" (a name without a branch builds its main checkout).
# shellcheck disable=SC2034  # LD_MVN_ARGS is read by leorunlib.sh

# name|repository|module with the consumed artifact|version property|artifacts
readonly LD_CATALOG="commons|leonardo-commons|java-commons|leonardo-commons-java.version|ag.leonardo:leonardo-commons ag.leonardo:leonardo-commons-java
license-manager|license-manager|.|licensefacade.version|ag.leonardo.utilities:licensefacade
core|capitalisation-core|core-new|core-new.version|ag.leonardo.core:core ag.leonardo.core:core-new ag.leonardo.core:tafeln
updater|updater|ag.leonardo.update.client|ag.leonardo.update.client.version|ag.leonardo.update:ag.leonardo.update ag.leonardo.update:ag.leonardo.update.client ag.leonardo.update:ag.leonardo.update.service ag.leonardo.update:ag.leonardo.update.deployer
help|leonardo-help|help|leonardo-help.version|ag.leonardo.leonardo:leonardo-documentation ag.leonardo.leonardo:leonardo-help ag.leonardo.leonardo:help-utilities"
readonly LD_RELEASED="Released jars from Nexus/Reposilite"
readonly LD_FROM_BRANCHES="Some from a branch or worktree"
readonly LD_MAIN_CHECKOUT="main checkout"
readonly LD_HELP="DEPENDENCIES:
    Unless in fast mode, a dialog first asks whether the dependencies we
    maintain (commons, license-manager, ...) come released from
    Nexus/Reposilite or from a branch or worktree, built and installed first.
    LR_DEPS answers it: LR_DEPS=released or LR_DEPS='license-manager=LEO-2970,core'"

LD_MVN_ARGS=()

ld_field() {
    local name repo module property artifacts
    while IFS='|' read -r name repo module property artifacts; do
        if [ "$name" = "$1" ]; then
            case "$2" in
                repo) printf '%s\n' "$repo" ;;
                module) printf '%s\n' "$module" ;;
                property) printf '%s\n' "$property" ;;
                artifacts) printf '%s\n' "$artifacts" ;;
            esac
            return 0
        fi
    done <<< "$LD_CATALOG"
    return 1
}

ld_in_repo() {
    local LR_DIR="$1" LR_MARKER="pom.xml"
    shift
    "$@"
}

ld_repo_dir() {
    printf '%s\n' "$LEONARDO_PROJECTS/$(ld_field "$1" repo)"
}

# Drops the versions of NAME's artifacts that a local build installed, so
# Maven takes the released ones again.
ld_drop_local_builds() {
    local repository="${LD_LOCAL_REPO:-$HOME/.m2/repository}" coordinate group artifact marker
    for coordinate in $(ld_field "$1" artifacts); do
        group="${coordinate%%:*}"
        artifact="${coordinate#*:}"
        for marker in "$repository/${group//.//}/$artifact"/*/maven-metadata-local.xml; do
            [ -f "$marker" ] || continue
            echo "   Dropping local build ${marker%/*}"
            /bin/rm -rf "${marker%/*}"
        done
    done
}

# The version in a pom: its own, else the one of its parent.
ld_pom_version() {
    awk '
        /<parent>/ { in_parent = 1 }
        /<\/parent>/ { in_parent = 0; next }
        /<(dependencies|build|properties|profiles)>/ { exit }
        /<version>/ {
            gsub(/.*<version>|<\/version>.*/, "")
            if (in_parent) parent = $0; else { own = $0; exit }
        }
        END { print (own != "" ? own : parent) }' "$1"
}

ld_checkout_for() {
    local name="$1" branch="$2" repo
    repo=$(ld_repo_dir "$name")
    if [ ! -f "$repo/pom.xml" ]; then
        echo "Error: no $name checkout in $repo" >&2
        return 1
    fi
    if [ -z "$branch" ] || [ "$branch" = "$LD_MAIN_CHECKOUT" ]; then
        printf '%s\n' "$repo"
        return 0
    fi
    ld_in_repo "$repo" lr_resolve_checkout "$branch"
}

ld_build() {
    local name="$1" branch="$2" checkout version
    echo ""
    echo "Building $name from ${branch:-$LD_MAIN_CHECKOUT}"
    checkout=$(ld_checkout_for "$name" "$branch") || return 1
    echo "   $checkout ($(git -C "$checkout" rev-parse --abbrev-ref HEAD))"
    (
        cd "$checkout" || exit 1
        lr_resolve_settings_args "$checkout"
        mvn clean install -DskipTests ${LR_MVN_SETTINGS_ARGS[@]+"${LR_MVN_SETTINGS_ARGS[@]}"}
    ) || { echo "Error: the $name build failed" >&2; return 1; }
    version=$(ld_pom_version "$checkout/$(ld_field "$name" module)/pom.xml")
    if [ -z "$version" ]; then
        echo "Error: no version in the $name pom" >&2
        return 1
    fi
    LD_MVN_ARGS+=("-D$(ld_field "$name" property)=$version")
}

ld_worktree_branches() {
    git -C "$1" worktree list --porcelain | awk '
        /^worktree / { path = substr($0, 10) }
        /^branch / && path ~ /\/\.claude\/worktrees\// { sub("refs/heads/", "", $2); print $2 }'
}

ld_branch_label() {
    local where="local"
    if grep -qxF -- "$1" <<< "$2"; then
        where="worktree"
    fi
    if grep -qxF -- "$1" <<< "$3"; then
        printf '%s, on origin\n' "$where"
    else
        printf '%s, not on origin\n' "$where"
    fi
}

# Every branch with where it lives: in a worktree, local, on origin.
ld_branch_choices() {
    local repo="$1" worktrees locals remotes branch
    worktrees=$(ld_worktree_branches "$repo")
    locals=$(git -C "$repo" for-each-ref --format='%(refname:lstrip=2)' refs/heads)
    remotes=$(git -C "$repo" for-each-ref --format='%(refname:lstrip=3)' refs/remotes/origin | grep -vx HEAD)
    printf '%s\n' "$LD_MAIN_CHECKOUT"
    for branch in $locals; do
        printf '%-50s (%s)\n' "$branch" "$(ld_branch_label "$branch" "$worktrees" "$remotes")"
    done
    for branch in $remotes; do
        if ! grep -qxF -- "$branch" <<< "$locals"; then
            printf '%-50s (origin only)\n' "$branch"
        fi
    done
}

ld_origin_branches() {
    git -C "$1" for-each-ref --format='%(refname:lstrip=3)' refs/remotes/origin | grep -vx HEAD
}

# Prints name=branch lines for the dependencies picked in gum dialogs.
ld_ask() {
    local source picked name repo branch
    source=$(gum choose --header "Dependencies maintained by Leonardo developers" \
        "$LD_RELEASED" "$LD_FROM_BRANCHES") || return 1
    [ "$source" = "$LD_FROM_BRANCHES" ] || return 0
    picked=$(printf '%s\n' "${LR_OWN_DEPS[@]}" | fzf --multi --bind space:toggle+down \
        --layout=reverse --height=~12 --no-info --marker='✓' --pointer='>' \
        --header "Build which from a branch or worktree? (space selects, enter confirms)") || return 1
    for name in $picked; do
        repo=$(ld_repo_dir "$name")
        if ! gum spin --title "Fetching $name" -- git -C "$repo" fetch -q --prune origin; then
            echo "Warning: could not fetch $name, origin's branches may be out of date" >&2
        fi
        if [ "${LD_ORIGIN_ONLY:-false}" = true ]; then
            branch=$(ld_origin_branches "$repo" | gum filter --header "$name: which branch on origin? (the VM builds from origin)") || return 1
        else
            branch=$(ld_branch_choices "$repo" | gum filter --header "$name: which branch?") || return 1
        fi
        if [ "$branch" = "$LD_MAIN_CHECKOUT" ]; then
            printf '%s\n' "$name"
        else
            printf '%s=%s\n' "$name" "${branch%% *}"
        fi
    done
}

ld_choices() {
    if [ -n "${LR_DEPS:-}" ]; then
        [ "$LR_DEPS" = released ] || tr ',' '\n' <<< "$LR_DEPS"
        return 0
    fi
    ld_ask
}

ld_is_known() {
    local own
    for own in "${LR_OWN_DEPS[@]}"; do
        [ "$own" = "$1" ] && return 0
    done
    return 1
}

ld_can_ask() {
    [ -n "${LR_DEPS:-}" ] || { [ -t 0 ] && command -v gum >/dev/null && command -v fzf >/dev/null; }
}

ld_read_choices() {
    local choices entry
    choices=$(ld_choices) || { echo "Cancelled" >&2; return 130; }
    for entry in $choices; do
        if ! ld_is_known "${entry%%=*}"; then
            echo "Error: $LR_NAME does not depend on ${entry%%=*} (known: ${LR_OWN_DEPS[*]})" >&2
            return 1
        fi
    done
    printf '%s\n' "$choices"
}

# Prints the branch picked for NAME, empty for its main checkout; fails when
# NAME was not picked.
ld_pick_for() {
    local entry
    for entry in $2; do
        if [ "${entry%%=*}" = "$1" ]; then
            case "$entry" in
                *=*) printf '%s\n' "${entry#*=}" ;;
                *) echo ;;
            esac
            return 0
        fi
    done
    return 1
}

# Builds the picked dependencies in catalog order and drops the local builds
# of the others; sets LD_MVN_ARGS so the run uses the built versions.
ld_prepare_dependencies() {
    local choices name branch
    ld_can_ask || return 0
    choices=$(ld_read_choices) || exit $?
    for name in "${LR_OWN_DEPS[@]}"; do
        if branch=$(ld_pick_for "$name" "$choices"); then
            ld_build "$name" "$branch" || exit 1
        else
            ld_drop_local_builds "$name"
        fi
    done
}

# Prints the arguments that hand the picks to a .ps1 script on the Windows VM:
# -Install for its clones, -MavenProperties with the versions origin's branch
# declares, -DropLocal for the artifacts that come released.
ld_windows_args() {
    local choices name branch repo version install="" properties="" drop=""
    ld_can_ask || return 0
    choices=$(LD_ORIGIN_ONLY=true ld_read_choices) || exit $?
    for name in "${LR_OWN_DEPS[@]}"; do
        repo=$(ld_field "$name" repo)
        if ! branch=$(ld_pick_for "$name" "$choices"); then
            drop="$drop${drop:+,}$(ld_field "$name" artifacts | tr ' ' ',')"
        else
            if [ -z "$branch" ]; then
                branch=$(git -C "$(ld_repo_dir "$name")" symbolic-ref --short refs/remotes/origin/HEAD) || exit 1
                branch="${branch#origin/}"
            fi
            version=$(git -C "$(ld_repo_dir "$name")" show "origin/$branch:$(ld_field "$name" module)/pom.xml" \
                | ld_pom_version -) || exit 1
            if [ -z "$version" ]; then
                echo "Error: no version in the $name pom on origin/$branch" >&2
                exit 1
            fi
            install="$install${install:+,}${repo}[$branch]"
            properties="$properties${properties:+,}$(ld_field "$name" property)=$version"
        fi
    done
    [ -z "$install" ] || printf " -Install '%s'" "$install"
    [ -z "$properties" ] || printf " -MavenProperties '%s'" "$properties"
    [ -z "$drop" ] || printf " -DropLocal '%s'" "$drop"
}
