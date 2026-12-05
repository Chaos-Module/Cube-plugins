#!/usr/bin/env python3
"""Validate only the prebuilt .cube packages selected by a GitHub push/PR diff."""

import argparse
import html
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

if __package__ in {None, ""}:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from tools import changes, cube_package

ROOT = Path(__file__).resolve().parents[1]


def verify_elf(module, control):
    with tempfile.TemporaryDirectory(prefix="cube-verify-") as temporary:
        path = Path(temporary) / "module.ko"
        path.write_bytes(module)
        result = subprocess.run(
            [str(control), "verify-elf", str(path)], capture_output=True, text=True, timeout=30
        )
        if result.returncode:
            raise ValueError(result.stderr.strip() or "Cube ELF verifier failed")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--changes", type=Path, default=ROOT / "work/changed-cubes.json")
    parser.add_argument(
        "--control",
        type=Path,
        default=Path(os.environ.get("CUBE_CONTROL") or ROOT / "work/cube-target/debug/cubectl"),
    )
    parser.add_argument("--output", type=Path, default=ROOT / "dist")
    parser.add_argument(
        "--github-summary",
        action="store_true",
        help="publish this verification run to GITHUB_STEP_SUMMARY (CI validation step only)",
    )
    args = parser.parse_args(argv)
    selected = json.loads(args.changes.read_text())
    report = {
        **selected,
        "status": "passed",
        "results": [],
        "device_validation": "not performed",
        "firmware_ap_identity": "self-declared; not verified against a firmware image",
    }
    for name in selected["files"]:
        item = {"path": name, "status": "failed"}
        try:
            data = changes.read_blob(ROOT, selected["head"], name, cube_package.MAX_PACKAGE)
            metadata, module = cube_package.inspect_package(name, data)
            verify_elf(module, args.control)
            item.update(metadata)
            item["status"] = "passed"
        except (OSError, ValueError, subprocess.SubprocessError) as error:
            item["error"] = str(error)
            report["status"] = "failed"
        report["results"].append(item)
        print(json.dumps(item, ensure_ascii=False), flush=True)
    if not selected["files"]:
        report["status"] = "no changed cubes"
        print("No added or modified .cube files in this change; no repository-wide scan.")
    args.output.mkdir(parents=True, exist_ok=True)
    (args.output / "verification.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n"
    )
    rows = [
        "## Changed Cube packages",
        "",
        f"Result: **{report['status']}**; checked **{len(report['results'])}** package(s).",
        "",
        "| File | Result |",
        "| --- | --- |",
    ]
    for item in report["results"]:
        escaped = (
            html.escape(item["path"])
            .replace("|", "&#124;")
            .replace("\n", "\\n")
            .replace("\r", "\\r")
        )
        rows.append(f"| {escaped} | {item['status']} |")
    summary = "\n".join(rows) + "\n"
    (args.output / "verification.md").write_text(summary)
    if args.github_summary and (path := os.environ.get("GITHUB_STEP_SUMMARY")):
        with open(path, "a") as stream:
            stream.write(summary)
    return 1 if report["status"] == "failed" else 0


if __name__ == "__main__":
    sys.exit(main())
