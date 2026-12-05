import contextlib
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest import mock

from fixtures import PATH, archive
from tools import changes, verify


class ChangesTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.repo = Path(temporary.name)
        changes.git(self.repo, "init", "-q", "--initial-branch=main")
        changes.git(self.repo, "config", "user.name", "CI Test")
        changes.git(self.repo, "config", "user.email", "ci@example.invalid")
        self.old = "Xiaomi Smart Band 9/1.2.3/unchanged.cube"
        self.write(self.old, b"old invalid package must never be retested")
        self.write("README.md", b"base")
        self.base = self.save()

    def write(self, name, payload):
        path = self.repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(payload)

    def save(self):
        changes.git(self.repo, "add", "-A")
        changes.git(self.repo, "commit", "-qm", "fixture")
        return changes.git(self.repo, "rev-parse", "HEAD").decode().strip()

    def push(self, before, after, **extra):
        return changes.select_changes(
            self.repo, "push", {"before": before, "after": after, **extra}
        )

    def test_multi_commit_push_checks_every_added_or_modified_cube(self):
        self.write(PATH, archive())
        first = self.save()
        other = PATH.replace("demo.cube", "中文 插件.cube")
        self.write(other, archive())
        head = self.save()
        self.assertEqual(self.push(self.base, head)["files"], sorted([PATH, other]))
        self.assertEqual(self.push(first, head)["files"], [other])

    def test_docs_only_push_does_not_trigger_full_scan(self):
        self.write("README.md", b"updated")
        head = self.save()
        self.assertEqual(self.push(self.base, head)["files"], [])

    def test_new_branch_uses_all_pushed_commits_and_excludes_inherited_packages(self):
        self.write(PATH, archive())
        first = self.save()
        other = PATH.replace("demo.cube", "second.cube")
        self.write(other, archive())
        head = self.save()
        selected = self.push(changes.ZERO, head, commits=[{"id": first}, {"id": head}])
        self.assertEqual(selected["base"], self.base)
        self.assertEqual(selected["files"], sorted([PATH, other]))

    def test_first_repository_push_uses_empty_tree(self):
        selected = self.push(changes.ZERO, self.base, commits=[{"id": self.base}])
        self.assertEqual(selected["files"], [self.old])

    def test_new_ref_without_new_commits_has_no_packages(self):
        self.assertEqual(self.push(changes.ZERO, self.base, commits=[])["files"], [])

    def test_incomplete_new_branch_metadata_fails_instead_of_full_scanning(self):
        for extra in [{}, {"commits": [], "size": 3000}]:
            with self.subTest(extra=extra), self.assertRaises(ValueError):
                self.push(changes.ZERO, self.base, **extra)

    def test_deleted_branch_is_skipped(self):
        self.assertEqual(self.push(self.base, changes.ZERO)["files"], [])

    def test_deleted_files_are_skipped_and_rename_destination_is_checked(self):
        destination = self.old.replace("unchanged.cube", "renamed.cube")
        (self.repo / self.old).rename(self.repo / destination)
        head = self.save()
        self.assertEqual(self.push(self.base, head)["files"], [destination])
        (self.repo / destination).unlink()
        deleted = self.save()
        self.assertEqual(self.push(head, deleted)["files"], [])

    def test_type_changes_to_symlinks_are_selected_then_rejected(self):
        (self.repo / self.old).unlink()
        (self.repo / self.old).symlink_to("/etc/passwd")
        head = self.save()
        self.assertEqual(self.push(self.base, head)["files"], [self.old])
        with self.assertRaisesRegex(ValueError, "symlink"):
            changes.read_blob(self.repo, head, self.old, 4 * 1024 * 1024)

    def test_force_push_compares_the_old_and_new_tips(self):
        self.write(PATH, archive())
        old_tip = self.save()
        changes.git(self.repo, "reset", "--hard", self.base)
        other = PATH.replace("demo.cube", "replacement.cube")
        self.write(other, archive())
        new_tip = self.save()
        self.assertEqual(self.push(old_tip, new_tip)["files"], [other])

    def test_pr_uses_merge_base_and_checks_the_entire_pr_change(self):
        changes.git(self.repo, "switch", "-qc", "feature")
        self.write(PATH, archive())
        self.save()
        other = PATH.replace("demo.cube", "second.cube")
        self.write(other, archive())
        head = self.save()
        changes.git(self.repo, "switch", "-q", "main")
        self.write(self.old, b"only the target branch changed this package")
        target = self.save()
        event = {"pull_request": {"head": {"sha": head}, "base": {"sha": target}}}
        selected = changes.select_changes(self.repo, "pull_request", event)
        self.assertEqual(selected["base"], self.base)
        self.assertEqual(selected["files"], sorted([PATH, other]))

    def test_spaces_unicode_and_newlines_are_not_split_by_git_diff(self):
        names = [
            PATH.replace("demo.cube", name)
            for name in ["中文 插件.cube", "line\nbreak.cube", "[glob]*.cube"]
        ]
        for name in names:
            self.write(name, archive())
        head = self.save()
        self.assertEqual(self.push(self.base, head)["files"], sorted(names))
        for name in names:
            self.assertEqual(changes.read_blob(self.repo, head, name, 4 * 1024 * 1024), archive())

    def test_committed_blob_is_checked_even_if_worktree_was_changed(self):
        original = archive()
        self.write(PATH, original)
        head = self.save()
        self.write(PATH, b"uncommitted garbage")
        self.assertEqual(changes.read_blob(self.repo, head, PATH, 4 * 1024 * 1024), original)

    def test_invalid_sha_is_rejected_before_git_fetch(self):
        with mock.patch.object(changes.subprocess, "run") as command:
            with self.assertRaises(ValueError):
                changes.commit(self.repo, "--invalid-option")
            command.assert_not_called()

    def test_no_changed_packages_needs_no_elf_checker(self):
        result = self.run_verifier(self.push(self.base, self.base))
        self.assertEqual(result[0], 0)
        self.assertEqual(result[1]["status"], "no changed cubes")
        self.assertEqual(result[1]["results"], [])

    def run_verifier(self, selected, *, github_summary=False):
        manifest = self.repo / "changes.json"
        manifest.write_text(json.dumps(selected))
        output = self.repo / "report"
        with (
            mock.patch.object(verify, "ROOT", self.repo),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            arguments = [
                "--changes",
                str(manifest),
                "--output",
                str(output),
                "--control",
                "/unused",
            ]
            if github_summary:
                arguments.append("--github-summary")
            status = verify.main(arguments)
        return status, json.loads((output / "verification.json").read_text())

    def test_test_runs_do_not_pollute_the_real_job_summary(self):
        summary = self.repo / "real-job-summary.md"
        summary.write_text("Existing job summary\n")
        with mock.patch.dict(os.environ, {"GITHUB_STEP_SUMMARY": str(summary)}):
            self.run_verifier(self.push(self.base, self.base))
            self.write(PATH, archive())
            head = self.save()
            with mock.patch.object(verify, "verify_elf"):
                self.run_verifier(self.push(self.base, head))
        self.assertEqual(summary.read_text(), "Existing job summary\n")

    def test_explicit_summary_contains_only_this_verification_run(self):
        summary = self.repo / "job-summary.md"
        self.write(PATH, archive())
        head = self.save()
        with (
            mock.patch.dict(os.environ, {"GITHUB_STEP_SUMMARY": str(summary)}),
            mock.patch.object(verify, "verify_elf"),
        ):
            status, _ = self.run_verifier(self.push(self.base, head), github_summary=True)
        self.assertEqual(status, 0)
        text = summary.read_text()
        self.assertEqual(text.count("## Changed Cube packages"), 1)
        self.assertIn("checked **1**", text)
        self.assertIn(PATH, text)
        self.assertNotIn("broken.cube", text)
        self.assertNotIn(self.old, text)

    def test_failed_real_validation_still_publishes_one_summary(self):
        summary = self.repo / "job-summary.md"
        self.write(PATH, b"invalid real upload" * 3)
        head = self.save()
        with mock.patch.dict(os.environ, {"GITHUB_STEP_SUMMARY": str(summary)}):
            status, _ = self.run_verifier(self.push(self.base, head), github_summary=True)
        self.assertEqual(status, 1)
        text = summary.read_text()
        self.assertEqual(text.count("## Changed Cube packages"), 1)
        self.assertIn("Result: **failed**", text)
        self.assertIn(PATH, text)

    def test_checks_all_changed_packages_and_collects_each_failure(self):
        self.write(PATH, archive())
        broken = PATH.replace("demo.cube", "broken.cube")
        self.write(broken, b"invalid package" * 3)
        head = self.save()
        with mock.patch.object(verify, "verify_elf") as elf:
            status, report = self.run_verifier(self.push(self.base, head))
            elf.assert_called_once()
        self.assertEqual(status, 1)
        self.assertEqual(report["status"], "failed")
        self.assertEqual(len(report["results"]), 2)
        self.assertEqual(
            {item["path"]: item["status"] for item in report["results"]},
            {broken: "failed", PATH: "passed"},
        )
        self.assertNotIn(self.old, [item["path"] for item in report["results"]])

    def test_new_firmware_path_is_selected_automatically(self):
        future = PATH.replace("3.101.043", "9.999.001")
        self.write(future, archive())
        head = self.save()
        self.assertEqual(self.push(self.base, head)["files"], [future])
