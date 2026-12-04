"""Small CBM1 fixtures; generated in memory, never installed or executed."""

import hashlib
import io
import json
import struct
import zipfile

PATH = "Xiaomi Smart Band 10 Pro/3.101.043/demo.cube"
TARGET = "band10pro-3.101.043"
AP_SHA256 = "519307675665e4866d722a8119a98589c397b614ac3294cb87bfc86de45756ec"


def arm_module():
    # ELF32 ARM ET_REL with Thumb code, init_array and a defined module_main.
    data = bytearray(108 + 5 * 40)
    data[:7] = b"\x7fELF\x01\x01\x01"
    struct.pack_into(
        "<HHIIIIIHHHHHH", data, 16, 1, 40, 1, 0, 0, 108, 0x05000200, 52, 0, 0, 40, 5, 0
    )
    data[52:54] = b"\x70\x47"
    struct.pack_into("<IIIBBH", data, 76, 1, 1, 2, 0x12, 0, 1)
    data[92:105] = b"\0module_main\0"
    for index, section in enumerate(
        [
            (0, 0, 0, 0, 0, 0, 0, 0, 0, 0),
            (0, 1, 6, 0, 52, 2, 0, 0, 2, 0),
            (0, 14, 3, 0, 56, 4, 0, 0, 4, 0),
            (0, 2, 0, 0, 60, 32, 4, 1, 4, 16),
            (0, 3, 0, 0, 92, 13, 0, 0, 1, 0),
        ]
    ):
        struct.pack_into("<10I", data, 108 + index * 40, *section)
    return bytes(data)


def entries(target=TARGET, resources=(), include_json=True, module=None):
    module = arm_module() if module is None else module
    icon = b"\x19\x10\0\0" + struct.pack("<HHI", 90, 90, 360) + bytes(90 * 90 * 4)
    manifest = {
        "schema": 1,
        "id": "demo",
        "name": "测试功能",
        "version": "1.0.0",
        "version_code": 1,
        "abi": 1,
        "target": target,
        "permissions": "full",
        "icon": "icon.bin",
        "module": "module.ko",
    }
    raw = bytearray(256)
    raw[:4] = b"CBM1"
    struct.pack_into("<HHII", raw, 4, 1, 1, 1, 1)
    raw[16:48] = bytes.fromhex(AP_SHA256)
    for start, key in ((48, "id"), (80, "name"), (144, "version"), (160, "target")):
        encoded = manifest[key].encode()
        raw[start : start + len(encoded)] = encoded
    raw[192:224] = hashlib.sha256(module).digest()
    raw[224:256] = hashlib.sha256(icon).digest()
    if resources:
        digest = hashlib.sha256()
        for name, payload in resources:
            encoded = name.encode()
            digest.update(
                struct.pack("<H", len(encoded))
                + encoded
                + struct.pack("<I", len(payload))
                + payload
            )
        raw.extend(digest.digest())
    result = [("manifest.cbm", bytes(raw)), ("icon.bin", icon), ("module.ko", module)]
    if include_json:
        result.append(("manifest.json", json.dumps(manifest, ensure_ascii=False).encode()))
    return result + list(resources)


def archive(items=None, compression=zipfile.ZIP_STORED):
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w", allowZip64=False) as bundle:
        for name, payload in entries() if items is None else items:
            info = zipfile.ZipInfo(name, date_time=(2025, 1, 1, 0, 0, 0))
            info.compress_type = compression
            info.create_system = 3
            info.external_attr = (0o40755 << 16 | 0x10) if name.endswith("/") else 0o100644 << 16
            bundle.writestr(info, payload)
    return stream.getvalue()
