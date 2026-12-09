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

# The main checkout, worktrees and local branches, then the branches only
# origin has, as origin/<branch>.
ld_branch_choices() {
    local repo="$1"
    printf '%s\n' "$LD_MAIN_CHECKOUT"
    {
        ld_in_repo "$repo" lr_worktree_names
        git -C "$repo" for-each-ref --format='%(refname:lstrip=2)' refs/heads
    } 2>/dev/null | sort -u
    git -C "$repo" for-each-ref --format='%(refname:lstrip=2)' refs/remotes/origin | grep -vx 'origin/HEAD' \
        | grep -vxF -f <(git -C "$repo" for-each-ref --format='origin/%(refname:lstrip=2)' refs/heads) || true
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
        branch=$(ld_branch_choices "$repo" | gum filter --header "$name: branch, worktree or origin/<branch>") || return 1
        printf '%s=%s\n' "$name" "${branch#origin/}"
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

# Builds the picked dependencies in catalog order and drops the local builds
# of the others; sets LD_MVN_ARGS so the run uses the built versions.
ld_prepare_dependencies() {
    local choices name entry built
    if [ -z "${LR_DEPS:-}" ] && { [ ! -t 0 ] || ! command -v gum >/dev/null || ! command -v fzf >/dev/null; }; then
        return 0
    fi
    choices=$(ld_choices) || { echo "Cancelled" >&2; exit 130; }
    for entry in $choices; do
        if ! ld_is_known "${entry%%=*}"; then
            echo "Error: $LR_NAME does not depend on ${entry%%=*} (known: ${LR_OWN_DEPS[*]})" >&2
            exit 1
        fi
    done
    for name in "${LR_OWN_DEPS[@]}"; do
        built=false
        for entry in $choices; do
            if [ "${entry%%=*}" = "$name" ]; then
                ld_build "$name" "$(sed -n 's/^[^=]*=//p' <<< "$entry")" || exit 1
                built=true
            fi
        done
        if [ "$built" = false ]; then
            ld_drop_local_builds "$name"
        fi
    done
}
