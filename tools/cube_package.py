"""Validate CBM1 integrity and directory binding, without running plugin code."""

import hashlib
import json
from pathlib import PurePosixPath
import re
import struct
import zlib

MAX_PACKAGE = 4 * 1024 * 1024
ROOT_FILES = {"manifest.cbm", "manifest.json", "icon.bin", "module.ko"}


def require(condition, message):
    if not condition:
        raise ValueError(message)


def u16(data, offset):
    return struct.unpack_from("<H", data, offset)[0]


def u32(data, offset):
    return struct.unpack_from("<I", data, offset)[0]


def directory_target(name):
    parts = PurePosixPath(name).parts
    require(len(parts) == 3 and not name.startswith("/"), "expected <model>/<firmware>/<file>.cube")
    model, firmware, filename = parts
    match = re.fullmatch(r"Xiaomi Smart Band ([1-9][0-9]*(?: [A-Za-z0-9]+)*)", model)
    require(match is not None, "invalid Xiaomi Smart Band model directory")
    require(re.fullmatch(r"[0-9]+(?:\.[0-9]+)+", firmware), "invalid firmware directory")
    require(filename.endswith(".cube") and len(filename) > 5, "invalid .cube filename")
    require(
        not any(ord(c) < 32 or ord(c) == 127 or c in "\\:" for c in filename), "unsafe filename"
    )
    target = "band" + match[1].replace(" ", "").lower() + "-" + firmware
    require(len(target.encode()) < 32, "target exceeds CBM1 field size")
    return target


def archive_entries(data):
    """Enforce Cube's STORED ZIP profile, including local/central agreement."""
    require(22 <= len(data) <= MAX_PACKAGE, "package size exceeds CBM1 limits")
    end = data[-22:]
    require(end[:4] == b"PK\x05\x06", "missing ZIP end record or ZIP comment")
    require(
        u16(end, 4) == u16(end, 6) == u16(end, 20) == 0, "multi-disk/comment ZIP is unsupported"
    )
    count, central = u16(end, 10), u32(end, 16)
    require(count == u16(end, 8) and count >= 3, "invalid ZIP entry count")
    require(central + u32(end, 12) == len(data) - 22, "invalid ZIP directory bounds")
    cursor, local, roots, resources = central, 0, {}, []
    previous, previous_dir = None, False
    for _ in range(count):
        require(cursor + 46 <= len(data) - 22, "truncated ZIP central header")
        header = data[cursor : cursor + 46]
        length, flags, size = u16(header, 28), u16(header, 8), u32(header, 24)
        require(header[:4] == b"PK\x01\x02" and flags & ~0x800 == 0, "unsupported ZIP flags")
        require(u16(header, 10) == 0, "Cube entries must use ZIP_STORED")
        require(
            u16(header, 30) == u16(header, 32) == u16(header, 34) == 0,
            "ZIP extras/comments/disks are unsupported",
        )
        require(
            0 < length <= 128 and cursor + 46 + length <= len(data) - 22, "invalid ZIP name length"
        )
        raw_name = data[cursor + 46 : cursor + 46 + length]
        name = raw_name.decode("utf-8")
        is_directory = name.endswith("/")
        if name in ROOT_FILES:
            require(name not in roots, "duplicate root entry")
            require(not resources and size > 0, "root files must precede resources and be nonempty")
        else:
            components = name.removesuffix("/").split("/")
            require(
                name.startswith("resources/")
                and len(components) <= 9
                and all(part not in {"", ".", ".."} for part in components)
                and not any(
                    c.isspace() or ord(c) < 32 or 127 <= ord(c) < 160 or c in "\\:" for c in name
                ),
                "unsafe resource path",
            )
            canonical = tuple(part.encode() for part in components)
            if previous is not None:
                require(canonical > previous, "duplicate or unsorted resource")
                require(
                    previous_dir or canonical[: len(previous)] != previous,
                    "resource file/directory conflict",
                )
            previous, previous_dir = canonical, is_directory
            require(not is_directory or size == 0, "resource directory contains data")
        attributes = u32(header, 38)
        kind = (attributes >> 16) & 0xF000
        require(
            kind in {0, 0x4000 if is_directory else 0x8000},
            "symlinks/special entries are unsupported",
        )
        require(not (attributes & 0x10) or is_directory, "invalid directory attributes")
        require(u32(header, 42) == local and u32(header, 20) == size, "invalid local ZIP layout")
        require(local + 30 + length <= central, "truncated local ZIP header")
        entry = data[local : local + 30]
        require(entry[:4] == b"PK\x03\x04", "invalid local ZIP signature")
        require(
            u16(entry, 6) == flags
            and u16(entry, 8) == 0
            and u16(entry, 26) == length
            and u16(entry, 28) == 0,
            "local/central ZIP header mismatch",
        )
        require(
            u32(entry, 14) == u32(header, 16) and u32(entry, 18) == u32(entry, 22) == size,
            "local/central ZIP size or CRC mismatch",
        )
        require(
            data[local + 30 : local + 30 + length] == raw_name, "local/central ZIP name mismatch"
        )
        start = local + 30 + length
        require(start + size <= central, "ZIP payload exceeds bounds")
        payload = data[start : start + size]
        require(zlib.crc32(payload) == u32(header, 16), "ZIP CRC mismatch")
        if name in ROOT_FILES:
            roots[name] = payload
        else:
            resources.append((name, payload))
        local, cursor = start + size, cursor + 46 + length
    require(local == central and cursor == len(data) - 22, "ZIP has gaps or trailing entries")
    require(
        {"manifest.cbm", "icon.bin", "module.ko"} <= roots.keys(), "missing required root entry"
    )
    return roots, resources


def text_field(raw):
    value, separator, _ = raw.partition(b"\0")
    require(separator and value, "empty or unterminated manifest field")
    return value.decode("utf-8")


def unique_json(pairs):
    result = {}
    for key, value in pairs:
        require(key not in result, "duplicate manifest.json key")
        result[key] = value
    return result


def inspect_package(name, data):
    target = directory_target(name)
    roots, resources = archive_entries(data)
    raw, icon, module = roots["manifest.cbm"], roots["icon.bin"], roots["module.ko"]
    require(len(raw) in {256, 288} and raw[:4] == b"CBM1", "unsupported binary manifest")
    require(
        u16(raw, 4) == u16(raw, 6) == 1 and u32(raw, 12) == 1 and u32(raw, 8) > 0,
        "unsupported schema, ABI, permissions or version code",
    )
    identifier, display_name, version, declared_target = (
        text_field(raw[start:end]) for start, end in ((48, 80), (80, 144), (144, 160), (160, 192))
    )
    require(
        re.fullmatch(r"[a-z][a-z0-9_-]{0,30}", identifier)
        and identifier not in {"modules", "plugin", "archive"},
        "invalid plugin id",
    )
    require(not any(ord(c) < 32 or ord(c) == 127 for c in display_name), "invalid display name")
    require(
        re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+(?:-[A-Za-z0-9.-]+)?", version),
        "invalid plugin version",
    )
    require(
        declared_target == target,
        f"package target {declared_target!r} does not match directory target {target!r}",
    )
    require(any(raw[16:48]), "missing declared firmware AP SHA-256")
    require(hashlib.sha256(module).digest() == raw[192:224], "module SHA-256 mismatch")
    require(hashlib.sha256(icon).digest() == raw[224:256], "icon SHA-256 mismatch")
    digest = hashlib.sha256()
    for resource_name, payload in resources:
        encoded = resource_name.encode()
        digest.update(
            struct.pack("<H", len(encoded)) + encoded + struct.pack("<I", len(payload)) + payload
        )
    expected_resources = digest.digest() if resources else bytes(32)
    require(
        (raw[256:288] if len(raw) == 288 else bytes(32)) == expected_resources,
        "resources SHA-256 mismatch",
    )
    require(
        len(icon) == 12 + 90 * 90 * 4
        and icon[:12] == b"\x19\x10\0\0" + struct.pack("<HHI", 90, 90, 360),
        "invalid Cube icon",
    )
    for y in range(90):
        for x in range(90):
            require(
                (2 * x - 89) ** 2 + (2 * y - 89) ** 2 <= 90**2
                or icon[12 + (y * 90 + x) * 4 + 3] == 0,
                "icon pixels outside its circle must be transparent",
            )
    manifest = {
        "schema": 1,
        "id": identifier,
        "name": display_name,
        "version": version,
        "version_code": u32(raw, 8),
        "abi": 1,
        "target": target,
        "permissions": "full",
        "icon": "icon.bin",
        "module": "module.ko",
    }
    if "manifest.json" in roots:
        require(len(roots["manifest.json"]) <= 4096, "manifest.json exceeds 4096 bytes")
        document = json.loads(roots["manifest.json"].decode("utf-8"), object_pairs_hook=unique_json)
        require(
            isinstance(document, dict) and document == manifest, "JSON and binary manifests differ"
        )
        require(
            all(type(document[key]) is int for key in ("schema", "abi", "version_code")),
            "manifest integer fields cannot be booleans",
        )
    return {
        **manifest,
        "declared_ap_sha256": raw[16:48].hex(),
        "sha256": hashlib.sha256(data).hexdigest(),
    }, module
