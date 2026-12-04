import json
import os
from pathlib import Path
import struct
import unittest
from unittest import mock
import warnings
import zipfile

from tools import cube_package, verify
from fixtures import PATH, TARGET, archive, arm_module, entries


class PackageTests(unittest.TestCase):
    def test_valid_prebuilt_package(self):
        metadata, module = cube_package.inspect_package(PATH, archive())
        self.assertEqual(metadata["target"], TARGET)
        self.assertEqual(metadata["id"], "demo")
        self.assertEqual(module, arm_module())

    def test_future_firmware_and_models_need_no_directory_configuration(self):
        for model, slug, firmware in [
            ("10 Pro", "10pro", "4.200.001"),
            ("11", "11", "1.0.999"),
            ("12 Pro", "12pro", "2.3.4"),
        ]:
            with self.subTest(model=model, firmware=firmware):
                name = f"Xiaomi Smart Band {model}/{firmware}/中文 插件.cube"
                target = f"band{slug}-{firmware}"
                metadata, _ = cube_package.inspect_package(name, archive(entries(target=target)))
                self.assertEqual(metadata["target"], target)

    def test_target_must_match_model_and_firmware_directory(self):
        for name in [PATH.replace("10 Pro", "11"), PATH.replace("3.101.043", "4.200.001")]:
            with self.subTest(path=name), self.assertRaisesRegex(ValueError, "target"):
                cube_package.inspect_package(name, archive())

    def test_invalid_layout_is_not_silently_ignored(self):
        for name in [
            "demo.cube",
            "plugins/demo.cube",
            "Xiaomi Smart Band 10 Pro/3.101.043/sub/demo.cube",
            "/" + PATH,
            PATH.replace("3.101.043", "unknown"),
            PATH.replace("demo.cube", "bad\nname.cube"),
        ]:
            with self.subTest(path=name), self.assertRaises(ValueError):
                cube_package.inspect_package(name, archive())

    def test_resources_include_empty_files_directories_and_unicode(self):
        resources = [
            ("resources/", b""),
            ("resources/empty/", b""),
            ("resources/message.txt", b""),
            ("resources/中文.txt", "内容".encode()),
        ]
        metadata, _ = cube_package.inspect_package(PATH, archive(entries(resources=resources)))
        self.assertEqual(metadata["id"], "demo")

    def test_json_manifest_is_optional(self):
        cube_package.inspect_package(PATH, archive(entries(include_json=False)))

    def test_json_and_binary_manifest_must_agree(self):
        items = entries()
        document = json.loads(items[3][1])
        for field, value in [
            ("id", "other"),
            ("target", "band11-1.0.0"),
            ("version_code", True),
            ("extra", 1),
        ]:
            with self.subTest(field=field):
                changed = {**document, field: value}
                with self.assertRaises(ValueError):
                    cube_package.inspect_package(
                        PATH, archive(items[:3] + [("manifest.json", json.dumps(changed).encode())])
                    )

    def test_duplicate_json_key_is_rejected(self):
        items = entries()
        raw = b'{"id":"demo",' + items[3][1][1:]
        with self.assertRaisesRegex(ValueError, "duplicate"):
            cube_package.inspect_package(PATH, archive(items[:3] + [("manifest.json", raw)]))

    def test_module_icon_and_resource_sha_tampering_is_rejected(self):
        for index, label in [(1, "icon"), (2, "module"), (5, "resources")]:
            with self.subTest(entry=label):
                items = entries(resources=[("resources/", b""), ("resources/a.txt", b"original")])
                name, payload = items[index]
                items[index] = (name, payload + b"tampered")
                with self.assertRaisesRegex(ValueError, "SHA-256"):
                    cube_package.inspect_package(PATH, archive(items))

    def test_binary_schema_and_abi_are_checked(self):
        for offset in [4, 6, 12]:
            with self.subTest(offset=offset):
                items = entries()
                raw = bytearray(items[0][1])
                raw[offset] = 2
                items[0] = ("manifest.cbm", bytes(raw))
                with self.assertRaisesRegex(ValueError, "schema, ABI"):
                    cube_package.inspect_package(PATH, archive(items))

    def test_unsupported_zip_features_are_rejected(self):
        with self.assertRaisesRegex(ValueError, "ZIP_STORED"):
            cube_package.inspect_package(PATH, archive(compression=zipfile.ZIP_DEFLATED))
        with self.assertRaises(ValueError):
            cube_package.inspect_package(PATH, archive() + b"trailing data")

    def test_crc_corruption_is_detected(self):
        payload = bytearray(archive())
        payload[30 + len("manifest.cbm") + 80] ^= 1
        with self.assertRaisesRegex(ValueError, "CRC"):
            cube_package.inspect_package(PATH, bytes(payload))

    def test_root_duplicates_and_missing_files_are_rejected(self):
        for items in [entries() + [entries()[0]], entries()[1:]]:
            with self.subTest(count=len(items)), warnings.catch_warnings():
                warnings.simplefilter("ignore", UserWarning)
                with self.assertRaises(ValueError):
                    cube_package.inspect_package(PATH, archive(items))

    def test_unsafe_duplicate_unsorted_and_conflicting_resources_are_rejected(self):
        for resources in [
            [("resources/../escape", b"x")],
            [("resources/has space", b"x")],
            [("resources//", b"")],
            [("resources/a", b"x"), ("resources/a", b"y")],
            [("resources/z", b"x"), ("resources/a", b"y")],
            [("resources/a", b"x"), ("resources/a/b", b"y")],
        ]:
            with self.subTest(resources=resources), warnings.catch_warnings():
                warnings.simplefilter("ignore", UserWarning)
                with self.assertRaises(ValueError):
                    cube_package.inspect_package(PATH, archive(entries(resources=resources)))

    def test_local_header_name_cannot_disagree_with_central_directory(self):
        payload = bytearray(archive())
        payload[30] = ord("X")
        with self.assertRaisesRegex(ValueError, "name mismatch"):
            cube_package.inspect_package(PATH, bytes(payload))

    def test_encrypted_and_symlink_entries_are_rejected(self):
        for field, value in [("flags", 1), ("kind", 0o120777 << 16)]:
            payload = bytearray(archive())
            central = payload.index(b"PK\x01\x02")
            if field == "flags":
                struct.pack_into("<H", payload, central + 8, value)
            else:
                struct.pack_into("<I", payload, central + 38, value)
            with self.subTest(field=field), self.assertRaises(ValueError):
                cube_package.inspect_package(PATH, bytes(payload))

    def test_oversized_and_truncated_packages_are_rejected(self):
        for data in [b"", b"PK", archive()[:-10], bytes(cube_package.MAX_PACKAGE + 1)]:
            with self.subTest(size=len(data)), self.assertRaises(ValueError):
                cube_package.inspect_package(PATH, data)

    def test_elf_checker_receives_module_as_data(self):
        def inspect(command, **kwargs):
            self.assertEqual(command[1], "verify-elf")
            self.assertEqual(Path(command[2]).read_bytes(), arm_module())
            return mock.Mock(returncode=0)

        with mock.patch.object(verify.subprocess, "run", side_effect=inspect) as command:
            verify.verify_elf(arm_module(), Path("/checker/cubectl"))
            command.assert_called_once()

    def test_elf_rejection_is_propagated(self):
        with mock.patch.object(
            verify.subprocess, "run", return_value=mock.Mock(returncode=1, stderr="ELF rejected")
        ):
            with self.assertRaisesRegex(ValueError, "ELF rejected"):
                verify.verify_elf(b"bad", Path("/checker/cubectl"))


@unittest.skipUnless(
    os.environ.get("CUBE_CONTROL"), "production ELF integration runs when cubectl is available"
)
class ProductionElfTests(unittest.TestCase):
    def test_actual_arm_elf_is_accepted(self):
        verify.verify_elf(arm_module(), Path(os.environ["CUBE_CONTROL"]))

    def test_non_arm_or_hard_float_elf_is_rejected(self):
        for offset in [18, 37]:
            module = bytearray(arm_module())
            module[offset] ^= 4
            with self.subTest(offset=offset), self.assertRaises(ValueError):
                verify.verify_elf(bytes(module), Path(os.environ["CUBE_CONTROL"]))
