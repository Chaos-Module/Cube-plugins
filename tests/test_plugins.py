import contextlib
import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest import mock
import zipfile

from tools import verify

FIXTURE = Path(__file__).parent / "fixtures" / "smoke"
SDK = None


def setUpModule():
    global SDK
    SDK = verify.CubeSDK(os.environ.get("CUBE_DIR", verify.ROOT / "work" / "Cube"))


class PluginTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.plugin = self.root / "plugins" / "smoke"
        shutil.copytree(FIXTURE, self.plugin)
        self.manifest = self.plugin / "manifest.json"
        self.output = self.root / "dist"

    def change_manifest(self, **changes):
        manifest = json.loads(self.manifest.read_text())
        manifest.update(changes)
        self.manifest.write_text(json.dumps(manifest, ensure_ascii=False))

    def run_cli(self, directory=None):
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            status = verify.main(
                [
                    "--cube-dir",
                    str(SDK.root),
                    "--plugins-dir",
                    str(directory or self.plugin.parent),
                    "--output",
                    str(self.output),
                ]
            )
        return status, json.loads((self.output / "verification.json").read_text())

    def test_discovery_includes_incomplete_plugins(self):
        incomplete = self.plugin.parent / "unfinished"
        incomplete.mkdir()
        self.assertEqual(verify.discover_plugins(self.plugin.parent), [self.plugin, incomplete])
        with self.assertRaises(FileNotFoundError):
            verify.validate_plugin(incomplete, SDK)

    def test_empty_repository_is_reported_explicitly(self):
        status, report = self.run_cli(self.root / "no-plugins-yet")
        self.assertEqual(status, 0)
        self.assertEqual(report["status"], "no plugins")
        self.assertEqual(report["plugins"], [])

    def test_valid_plugin_and_multiple_sources(self):
        extra = self.plugin / "helper.c"
        extra.write_text("int helper(void) { return 0; }\n")
        manifest, sources, tests = verify.validate_plugin(self.plugin, SDK)
        self.assertEqual(manifest["id"], "smoke")
        self.assertEqual(sources, [extra, self.plugin / "main.c"])
        self.assertEqual(tests, [self.plugin / "tests" / "smoke_host.c"])

    def test_invalid_metadata_is_rejected(self):
        original = self.manifest.read_text()
        cases = [
            {"id": "../escape"},
            {"id": "archive"},
            {"id": "UPPERCASE"},
            {"id": "a" * 32},
            {"id": "different-id"},
            {"name": ""},
            {"name": "测" * 22},
            {"name": "control\ncharacter"},
            {"version": "invalid"},
            {"version": "100000.100000.100000"},
            {"version_code": 0},
            {"version_code": 0x100000000},
            {"version_code": True},
            {"schema": True},
            {"abi": True},
            {"schema": 2},
            {"abi": 2},
            {"target": "another-firmware"},
            {"permissions": "limited"},
            {"module": "../module.ko"},
            {"icon": "other.bin"},
            {"extra": "not a schema field"},
            {"name": None},
        ]
        for changes in cases:
            with self.subTest(changes=changes):
                self.manifest.write_text(original)
                self.change_manifest(**changes)
                with self.assertRaises(ValueError):
                    verify.validate_plugin(self.plugin, SDK)

    def test_invalid_json_fails_the_command_and_writes_report(self):
        self.manifest.write_text("{")
        status, report = self.run_cli()
        self.assertEqual(status, 1)
        self.assertEqual(report["status"], "failed")
        self.assertIn("error", report)
        self.assertFalse(list(self.output.glob("*.cube")))

    def test_non_object_manifest_is_rejected(self):
        self.manifest.write_text("[]")
        with self.assertRaisesRegex(ValueError, "JSON object"):
            verify.validate_plugin(self.plugin, SDK)

    def test_missing_required_field_is_rejected(self):
        manifest = json.loads(self.manifest.read_text())
        del manifest["name"]
        self.manifest.write_text(json.dumps(manifest))
        with self.assertRaises(ValueError):
            verify.validate_plugin(self.plugin, SDK)

    def test_missing_sources_are_rejected(self):
        (self.plugin / "main.c").unlink()
        with self.assertRaisesRegex(ValueError, "no C source"):
            verify.validate_plugin(self.plugin, SDK)

    def test_missing_business_tests_are_rejected(self):
        shutil.rmtree(self.plugin / "tests")
        with self.assertRaisesRegex(ValueError, "requires tests"):
            verify.validate_plugin(self.plugin, SDK)

    def test_unsafe_resource_path_is_rejected(self):
        (self.plugin / "resources" / "has space.txt").write_text("invalid")
        with self.assertRaisesRegex(ValueError, "resource path"):
            verify.validate_plugin(self.plugin, SDK)

    def test_resource_symlinks_are_rejected(self):
        (self.plugin / "resources" / "link").symlink_to(self.manifest)
        with self.assertRaisesRegex(ValueError, "symlinks"):
            verify.validate_plugin(self.plugin, SDK)

    def test_source_and_test_symlinks_are_rejected(self):
        for relative in ("main.c", "tests/smoke_host.c", "manifest.json", "icon.bin"):
            with self.subTest(path=relative):
                path = self.plugin / relative
                data = path.read_bytes() if path.exists() else None
                path.unlink(missing_ok=True)
                path.symlink_to(self.root / "outside")
                with self.assertRaisesRegex(ValueError, "symlink|regular file"):
                    verify.validate_plugin(self.plugin, SDK)
                path.unlink()
                if data is not None:
                    path.write_bytes(data)

    def test_plugin_symlinks_are_rejected(self):
        (self.plugin.parent / "link").symlink_to(self.plugin)
        with self.assertRaisesRegex(ValueError, "symlinks"):
            verify.discover_plugins(self.plugin.parent)

    def test_root_symlinks_are_rejected_even_if_dangling(self):
        link = self.root / "linked-plugins"
        link.symlink_to(self.root / "missing")
        with self.assertRaisesRegex(ValueError, "real directory"):
            verify.discover_plugins(link)

    def test_sdk_revision_is_enforced(self):
        with mock.patch.object(verify.subprocess, "check_output", return_value="0" * 40):
            with self.assertRaisesRegex(ValueError, "Cube revision must be"):
                verify.CubeSDK(SDK.root)

    def test_failing_host_test_stops_before_cross_compilation(self):
        test = self.plugin / "tests" / "failure_host.c"
        test.write_text("int main(void) { return 7; }\n")
        with mock.patch.object(SDK, "prepare") as prepare:
            with self.assertRaises(subprocess.CalledProcessError) as failure:
                verify.verify_plugin(self.plugin, SDK, self.output)
            self.assertEqual(failure.exception.returncode, 7)
            prepare.assert_not_called()
        self.assertFalse(list(self.output.glob("*.cube")))

    def test_failure_returns_nonzero_and_records_partial_progress(self):
        (self.plugin.parent / "unfinished").mkdir()

        # Avoid repeating ARM compilation; this test checks command/report handling.
        def checked(directory, sdk, output):
            verify.validate_plugin(directory, sdk)
            return {"id": directory.name}

        with mock.patch.object(verify, "verify_plugin", side_effect=checked):
            status, report = self.run_cli()
        self.assertEqual(status, 1)
        self.assertEqual(report["status"], "failed")
        self.assertEqual(report["plugins"], [{"id": "smoke"}])

    def test_arm_compilation_failure_does_not_publish_a_package(self):
        source = self.plugin / "main.c"
        source.write_text(
            source.read_text() + "\n#ifdef __arm__\n#error ARM build failed\n#endif\n"
        )
        with self.assertRaises(subprocess.CalledProcessError):
            verify.verify_plugin(self.plugin, SDK, self.output)
        self.assertFalse(list(self.output.glob("*.cube")))

    def test_arm_build_package_and_desktop_import(self):
        resources = self.plugin / "resources"
        (resources / "empty-directory").mkdir()
        (resources / "empty-file").touch()
        report = verify.verify_plugin(self.plugin, SDK, self.output)
        artifact = self.output / report["package"]
        self.assertEqual(report["host_tests"], ["smoke_host.c"])
        self.assertEqual(report["sha256"], hashlib.sha256(artifact.read_bytes()).hexdigest())
        with zipfile.ZipFile(artifact) as archive:
            self.assertEqual(
                archive.read("resources/message.txt"), (resources / "message.txt").read_bytes()
            )
            self.assertEqual(archive.read("resources/empty-directory/"), b"")
            self.assertEqual(archive.read("resources/empty-file"), b"")
            self.assertEqual(len(archive.read("manifest.cbm")), 288)
            module = archive.read("module.ko")
            icon = archive.read("icon.bin")
        data = self.root / "data"
        verify.run([SDK.control, "import", artifact, data])
        self.assertEqual((data / "modules/smoke/module.ko").read_bytes(), module)
        self.assertEqual(
            (data / "smoke/resources/message.txt").read_bytes(),
            (resources / "message.txt").read_bytes(),
        )
        self.assertTrue((data / "smoke/resources/empty-directory").is_dir())
        self.assertTrue((data / "smoke/settings").is_dir())
        # Packaging is deterministic for the same verified inputs.
        module_path = self.root / "module.ko"
        module_path.write_bytes(module)
        second = self.root / "second.cube"
        SDK.package.build(self.manifest, module_path, icon, second)
        self.assertEqual(second.read_bytes(), artifact.read_bytes())
        # Recompute ZIP CRCs after mutation: cube-core must still catch SHA tampering.
        corrupted = self.root / "corrupted.cube"
        with zipfile.ZipFile(artifact) as source, zipfile.ZipFile(corrupted, "w") as target:
            for info in source.infolist():
                payload = source.read(info.filename)
                if info.filename == "resources/message.txt":
                    payload = b"tampered resource"
                target.writestr(info, payload)
        rejected = subprocess.run(
            [str(SDK.control), "inspect", str(corrupted)], capture_output=True, text=True
        )
        self.assertNotEqual(rejected.returncode, 0)
        self.assertIn("package rejected", rejected.stderr)


if __name__ == "__main__":
    unittest.main()
