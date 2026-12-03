#!/usr/bin/env bash
# Install a 100 MiB limit for ordinary Git files in the current repository.
# Run from anywhere inside the repository:
#   bash /path/to/install_git_size_limit.sh
# Requires Git and Bash. On Windows, use Git Bash.
#
# Policy: allow files up to 104,857,600 bytes; reject larger Git blobs.
# Commits check the staged snapshot. Pushes check ALL reachable history,
# including files later deleted and large files already on the remote.
# The installer refuses to overwrite existing hooks or a custom hooksPath.
# Hooks are local to this clone and can be bypassed or disabled.
# Git LFS uploads and submodule repositories require separate enforcement.
set -euo pipefail

if ! repo_root=$(git rev-parse --show-toplevel 2>/dev/null); then
    printf 'Run this installer inside a non-bare Git repository.\n' >&2
    exit 1
fi
cd "$repo_root"

if custom_hooks=$(git config --get core.hooksPath); then
    printf 'Installation stopped: core.hooksPath is already set to %q.\n' "$custom_hooks" >&2
    printf 'Integrate the size check with your existing hook setup first.\n' >&2
    exit 1
fi

hooks_dir=$(git rev-parse --git-path hooks)
hook_names=(pre-commit pre-merge-commit pre-applypatch pre-push)
for hook_name in "${hook_names[@]}"; do
    if [[ -e "$hooks_dir/$hook_name" || -L "$hooks_dir/$hook_name" ]]; then
        printf 'Installation stopped: existing hook %q.\n' "$hooks_dir/$hook_name" >&2
        printf 'Integrate the size check with that hook first. Nothing was overwritten.\n' >&2
        exit 1
    fi
done

install_tmp=$(mktemp -d "${TMPDIR:-/tmp}/git-size-install.XXXXXX")
trap 'rm -rf -- "$install_tmp"' EXIT

cat > "$install_tmp/guard" <<'GIT_SIZE_GUARD'
#!/usr/bin/env bash
# Git size guard: 100 MiB means 104,857,600 bytes.
set -Eeuo pipefail
export LC_ALL=C
export GIT_NO_REPLACE_OBJECTS=1
LIMIT=104857600

trap 'printf "Size check failed. Git operation blocked.\n" >&2' ERR
guard_tmp=$(mktemp -d "${TMPDIR:-/tmp}/git-size-check.XXXXXX")
trap 'rm -rf -- "$guard_tmp"' EXIT
blocked=0

if [[ ${0##*/} == pre-push ]]; then
    # Read every proposed branch/tag update. Deleting a ref uploads no files.
    : > "$guard_tmp/refs"
    while read -r local_ref local_oid remote_ref remote_oid; do
        [[ $local_oid =~ ^0+$ ]] && continue
        printf '%s\n' "$local_oid" >> "$guard_tmp/refs"
    done
    [[ -s "$guard_tmp/refs" ]] || exit 0

    # A complete history is required for this deliberately strict policy.
    shallow=$(git rev-parse --is-shallow-repository)
    if [[ $shallow != false ]]; then
        printf 'Push blocked: complete history is needed for the size check.\n' >&2
        printf 'Fetch the missing history with git fetch --unshallow, then retry.\n' >&2
        exit 1
    fi

    # Scan all reachable objects, not just the latest versions of files.
    # Using only object IDs makes filenames with spaces/newlines harmless.
    git rev-list --objects --no-object-names --stdin < "$guard_tmp/refs" |
        git cat-file --batch-check='%(objectname) %(objecttype) %(objectsize)' > "$guard_tmp/sizes"

    while read -r oid kind size; do
        if [[ ! $size =~ ^[0-9]+$ ]]; then
            printf 'Push blocked: cannot inspect object %s.\n' "$oid" >&2
            exit 1
        fi
        if [[ $kind == blob ]] && (( size > LIMIT )); then
            printf 'Too large: Git object %s (%s bytes)\n' "$oid" "$size" >&2
            blocked=1
        fi
    done < "$guard_tmp/sizes"

    if (( blocked )); then
        printf '\nPush blocked: history contains files over 100 MiB (104,857,600 bytes).\n' >&2
        printf 'To locate a reported object, replace OBJECT_ID in:\n' >&2
        printf '  git log --all --find-object=OBJECT_ID --oneline --name-only\n' >&2
        printf 'Deleting a file in a later commit does not remove its earlier versions.\n' >&2
        exit 1
    fi
else
    # write-tree reflects the exact staged contents, including partial staging.
    # Reading the working-tree file sizes instead could check the wrong version.
    staged_tree=$(git write-tree)
    git ls-tree --full-tree -r -l -z "$staged_tree" > "$guard_tmp/staged"

    while IFS= read -r -d '' entry; do
        header=${entry%%$'\t'*}
        path=${entry#*$'\t'}
        read -r mode kind oid size <<< "$header"
        [[ $kind == blob ]] || continue
        if [[ ! $size =~ ^[0-9]+$ ]]; then
            printf 'Commit blocked: cannot inspect %q.\n' "$path" >&2
            exit 1
        fi
        if (( size > LIMIT )); then
            printf 'Too large: %q (%s bytes)\n' "$path" "$size" >&2
            blocked=1
        fi
    done < "$guard_tmp/staged"

    if (( blocked )); then
        printf '\nCommit blocked: staged files exceed 100 MiB (104,857,600 bytes).\n' >&2
        printf 'Remove the listed files from staging, or stage smaller versions.\n' >&2
        printf 'Add local-only files to .gitignore to avoid staging them again.\n' >&2
        exit 1
    fi
fi
exit 0
GIT_SIZE_GUARD

bash -n "$install_tmp/guard"
mkdir -p "$hooks_dir"
for hook_name in "${hook_names[@]}"; do
    cp "$install_tmp/guard" "$hooks_dir/$hook_name"
    chmod +x "$hooks_dir/$hook_name"
done

printf 'Installed: Git commit and push size checks for this repository.\n'
printf 'Limit: 100 MiB (104,857,600 bytes) per Git file. Exactly 100 MiB is allowed.\n'
printf 'Pushes check complete history, including older and deleted files.\n'
printf 'Run this installer in each repository/clone that needs the limit.\n'
