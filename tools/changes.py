"""Select added/modified .cube blobs from a push or pull request Git diff."""

import argparse
import json
import os
from pathlib import Path
import re
import subprocess

ROOT = Path(__file__).resolve().parents[1]
ZERO = "0" * 40


def git(repo, *args, data=None):
    return subprocess.check_output(
        ["git", "-C", str(repo), "--literal-pathspecs", *args], input=data
    )


def commit(repo, value):
    if not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{40}", value):
        raise ValueError("event must identify a full Git commit SHA")
    probe = subprocess.run(
        ["git", "-C", str(repo), "cat-file", "-e", f"{value}^{{commit}}"],
        capture_output=True,
    )
    if probe.returncode:
        # Full history can still omit the old tip of a force push.
        subprocess.run(
            ["git", "-C", str(repo), "fetch", "--no-tags", "origin", value],
            check=True,
            timeout=120,
        )
    git(repo, "cat-file", "-e", f"{value}^{{commit}}")
    return value


def files_between(repo, base, head):
    names = git(
        repo, "diff", "--name-only", "--no-renames", "--diff-filter=ACMT", "-z", base, head, "--"
    )
    return sorted({name.decode("utf-8") for name in names.split(b"\0") if name.endswith(b".cube")})


def select_changes(repo, event_name, event):
    if event_name == "pull_request":
        pr = event["pull_request"]
        head = commit(repo, pr["head"]["sha"])
        target = commit(repo, pr["base"]["sha"])
        base = git(repo, "merge-base", target, head).decode().strip()
    elif event_name == "push":
        after, before = event["after"], event["before"]
        if after == ZERO:
            return {"event": event_name, "base": before, "head": after, "files": []}
        head = commit(repo, after)
        if before != ZERO:
            base = commit(repo, before)
        else:
            # GitHub's new-branch commit list gives this push's actual boundary.
            pushed = event.get("commits")
            if not isinstance(pushed, list):
                raise ValueError("new-branch push is missing its commit list; refusing a full scan")
            if len(pushed) >= 2048 or event.get("size", len(pushed)) > len(pushed):
                raise ValueError("new-branch commit list may be truncated; cannot select safely")
            ids = {item["id"] for item in pushed}
            if not ids:
                base = head
            else:
                history = git(repo, "rev-list", "--reverse", "--topo-order", head).decode().split()
                oldest = next((sha for sha in history if sha in ids), None)
                if oldest is None or not ids.issubset(set(history)):
                    raise ValueError("pushed commits are not in the selected head's history")
                parents = git(repo, "rev-list", "--parents", "-n", "1", oldest).decode().split()
                base = (
                    parents[1]
                    if len(parents) > 1
                    else git(repo, "mktree", data=b"").decode().strip()
                )
    else:
        raise ValueError(f"unsupported event: {event_name}")
    return {
        "event": event_name,
        "base": base,
        "head": head,
        "files": files_between(repo, base, head),
    }


def read_blob(repo, head, name, maximum):
    entries = [
        entry for entry in git(repo, "ls-tree", "-z", head, "--", name).split(b"\0") if entry
    ]
    if len(entries) != 1:
        raise ValueError("changed path is not a single tracked file")
    metadata, actual_name = entries[0].split(b"\t", 1)
    mode, kind, identifier = metadata.decode().split()
    if actual_name != name.encode() or kind != "blob" or mode not in {"100644", "100755"}:
        raise ValueError("changed .cube must be a regular Git blob, not a symlink")
    size = int(git(repo, "cat-file", "-s", identifier))
    if not 22 <= size <= maximum:
        raise ValueError("package must be between 22 bytes and 4 MiB")
    return git(repo, "cat-file", "blob", identifier)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base")
    parser.add_argument("--head")
    parser.add_argument("--output", type=Path, default=ROOT / "work/changed-cubes.json")
    args = parser.parse_args()
    if args.base or args.head:
        if not (args.base and args.head):
            parser.error("--base and --head must be supplied together")
        base, head = commit(ROOT, args.base), commit(ROOT, args.head)
        selected = {
            "event": "local",
            "base": base,
            "head": head,
            "files": files_between(ROOT, base, head),
        }
    else:
        event_path = os.environ.get("GITHUB_EVENT_PATH")
        if not event_path:
            parser.error(
                "use a GitHub push/PR event or supply --base and --head; no full-scan mode"
            )
        selected = select_changes(
            ROOT, os.environ.get("GITHUB_EVENT_NAME"), json.loads(Path(event_path).read_text())
        )
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(selected, ensure_ascii=False, indent=2) + "\n")
    print(json.dumps(selected, ensure_ascii=False, indent=2))
    if output := os.environ.get("GITHUB_OUTPUT"):
        with open(output, "a") as stream:
            stream.write(f"count={len(selected['files'])}\n")


if __name__ == "__main__":
    main()
