#!/usr/bin/env python3
"""Prepare a clean main commit after GitHub rejects oversized files.

Run inside the affected repository with Python 3. No extra packages are needed.
This script keeps working files, creates a local backup branch, and combines
ALL unpushed commits on main into ONE replacement commit. Published history
is preserved. All files larger than 104,857,600 bytes in the current tracked
snapshot are excluded and their paths are added to .gitignore.

The script fetches origin/main, but DOES NOT PUSH. After success, push only main
using the command printed at the end. Do not push the backup branch.
"""

import datetime
import os
from pathlib import Path
import subprocess
import sys


LIMIT = 104_857_600
REPORTED_ARCHIVE = b"JHU/535.743/codes/VOCtrainval_11-May-2012.tar"
repo = None
backup = None
env = dict(os.environ, GIT_NO_REPLACE_OBJECTS="1")


def git(*args, data=None, show=False, check=True):
    result = subprocess.run(
        ["git", *args], cwd=repo, env=env, input=data,
        stdout=None if show else subprocess.PIPE,
        stderr=None if show else subprocess.PIPE,
    )
    if check and result.returncode:
        detail = "" if show else os.fsdecode(result.stderr).strip()
        raise RuntimeError("Git command failed: git " + " ".join(args) +
                           ("\n" + detail if detail else ""))
    return result


def output(*args, data=None):
    return git(*args, data=data).stdout


def large_history_objects(ref):
    ids = output("rev-list", "--objects", "--no-object-names", ref)
    rows = output("cat-file", "--batch-check=%(objectname) %(objecttype) %(objectsize)", data=ids)
    large = []
    for row in rows.splitlines():
        fields = row.split()
        if len(fields) != 3 or not fields[2].isdigit():
            raise RuntimeError("Cannot verify a Git object: " + os.fsdecode(row))
        oid, kind, size = fields
        if kind == b"blob" and int(size) > LIMIT:
            large.append((oid.decode("ascii"), int(size)))
    return large


def ignore_pattern(path):
    # Root-anchored, literal path. Escape wildcard characters and whitespace.
    if b"\n" in path or b"\r" in path:
        raise RuntimeError("A large filename contains a newline and needs a manual ignore rule: " + repr(path))
    escaped = bytearray(b"/")
    for char in path:
        if char in b"\\*?[] \t":
            escaped.append(92)
        escaped.append(char)
    return bytes(escaped)


def main():
    global repo, backup
    repo = Path(os.fsdecode(output("rev-parse", "--show-toplevel").rstrip(b"\n")))
    branch = output("symbolic-ref", "--quiet", "--short", "HEAD").strip()
    if branch != b"main":
        raise RuntimeError("This repair expects main to be checked out. No branch was changed.")
    if output("status", "--porcelain=v1", "-z", "--untracked-files=no", "--ignore-submodules=none"):
        raise RuntimeError("Tracked files have uncommitted changes. Preserve those changes first, then rerun. This script does not discard or stash them.")
    if output("rev-parse", "--is-shallow-repository").strip() != b"false":
        raise RuntimeError("This is a shallow repository. Fetch complete history before running the repair.")
    for state in ("MERGE_HEAD", "CHERRY_PICK_HEAD", "REVERT_HEAD", "rebase-merge", "rebase-apply", "sequencer"):
        state_path = Path(os.fsdecode(output("rev-parse", "--git-path", state).rstrip(b"\n")))
        if not state_path.is_absolute():
            state_path = repo / state_path
        if state_path.exists():
            raise RuntimeError("A Git operation is still in progress: " + state)

    print("Fetching the existing main branch from origin...", flush=True)
    git("fetch", "--no-tags", "origin", "refs/heads/main", show=True)
    base = output("rev-parse", "--verify", "FETCH_HEAD^{commit}").strip().decode("ascii")
    old_head = output("rev-parse", "HEAD").strip().decode("ascii")
    if git("merge-base", "--is-ancestor", base, old_head, check=False).returncode:
        raise RuntimeError("Local main and GitHub main have diverged. This repair stopped before changing your branch.")
    if base == old_head:
        raise RuntimeError("There are no unpushed commits on main to repair.")

    print("Checking the published history against your 100 MiB limit...", flush=True)
    existing = large_history_objects(base)
    if existing:
        for oid, size in existing[:20]:
            print("  Already published: {} ({} bytes)".format(oid, size), file=sys.stderr)
        raise RuntimeError("GitHub's existing main history already contains files over 100 MiB. Your earlier strict hook checks those too. This script stopped without rewriting published history; a separate history or policy decision is needed.")

    excluded = {REPORTED_ARCHIVE}
    records = output("ls-tree", "--full-tree", "-r", "-l", "-z", old_head)
    for entry in records.split(b"\0"):
        if not entry:
            continue
        header, path = entry.split(b"\t", 1)
        mode, kind, oid, size = header.split()
        if kind == b"blob":
            if not size.isdigit():
                raise RuntimeError("Cannot inspect file: " + repr(path))
            if int(size) > LIMIT:
                excluded.add(path)
                print("  Excluding {} ({} bytes)".format(repr(os.fsdecode(path)), int(size)), flush=True)
    if b".gitignore" in excluded:
        raise RuntimeError(".gitignore itself is over 100 MiB. It must be repaired separately.")

    ignore_file = repo / ".gitignore"
    if ignore_file.is_symlink() or (ignore_file.exists() and not ignore_file.is_file()):
        raise RuntimeError("The root .gitignore is not a regular file. No branch was changed.")
    previous_ignore = ignore_file.read_bytes() if ignore_file.exists() else b""
    additions = [ignore_pattern(path) for path in sorted(excluded)]
    # Append at the end even if a matching rule already exists earlier.
    # A later negation in the existing file could otherwise undo that rule.
    updated_ignore = previous_ignore
    if additions:
        if updated_ignore and not updated_ignore.endswith(b"\n"):
            updated_ignore += b"\n"
        updated_ignore += b"\n# Keep large local files out of Git.\n" + b"\n".join(additions) + b"\n"
    if len(updated_ignore) > LIMIT:
        raise RuntimeError("Adding ignore entries would make .gitignore exceed 100 MiB.")

    count = int(output("rev-list", "--count", base + ".." + old_head))
    stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    backup = "local-backup/before-large-file-repair-" + stamp
    git("branch", backup, old_head)
    print("Local backup branch: " + backup, flush=True)
    print("Combining {} unpushed commit(s) into one clean commit.".format(count), flush=True)

    # --soft changes the branch pointer only. It keeps the index and files.
    git("reset", "--soft", base)
    for path in sorted(excluded):
        git("--literal-pathspecs", "rm", "--cached", "--ignore-unmatch", "--", os.fsdecode(path), show=True)
    if additions:
        ignore_file.write_bytes(updated_ignore)
    git("add", "--", ".gitignore")
    for path in sorted(excluded):
        result = git("check-ignore", "--no-index", "--quiet", "--", os.fsdecode(path), check=False)
        if result.returncode:
            raise RuntimeError("An ignore rule in a subdirectory may re-include " + repr(os.fsdecode(path)) + ". Check that rule before continuing. Nothing was pushed.")

    staged_tree = output("write-tree").strip().decode("ascii")
    if large_history_objects(staged_tree):
        raise RuntimeError("The staged snapshot still contains oversized Git objects. Nothing was pushed.")
    base_tree = output("rev-parse", base + "^{tree}").strip().decode("ascii")
    if staged_tree != base_tree:
        git("commit", "-m", "Rebuild unpushed changes without files over 100 MiB", show=True)
        parents = output("rev-list", "--parents", "-n", "1", "HEAD").split()
        if len(parents) != 2 or parents[1].decode("ascii") != base:
            raise RuntimeError("The new commit did not have the expected parent. Nothing was pushed.")
    else:
        print("No source changes remain after excluding large files; main matches the published base.", flush=True)
    if large_history_objects("HEAD"):
        raise RuntimeError("Oversized files remain in the proposed history. Nothing was pushed.")

    print("\nREPAIR COMPLETE. Local working files were kept. Nothing has been pushed.")
    print("The original commits remain on the LOCAL backup branch shown above.")
    print("Push ONLY main with:")
    print("  git -c push.followTags=false push origin main:main")
    print("Do not push --all, --mirror, or the backup branch.")


if __name__ == "__main__":
    try:
        main()
    except (OSError, RuntimeError, ValueError) as exc:
        print("\nREPAIR STOPPED: " + str(exc), file=sys.stderr)
        if backup:
            print("Original committed work is saved on local branch: " + backup, file=sys.stderr)
            print("Check git status before continuing. Do not force-push or use reset --hard.", file=sys.stderr)
        sys.exit(1)
