#!/usr/bin/env python3
"""Run plugin host tests, cross-compile ARM modules and validate Cube packages."""

import argparse
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile
import tomllib

ROOT = Path(__file__).resolve().parents[1]


def run(command, *, cwd=ROOT, timeout=180):
    command = list(map(str, command))
    print("+", shlex.join(command), flush=True)
    environment = os.environ.copy()
    environment.setdefault("ZIG_GLOBAL_CACHE_DIR", str(ROOT / "work" / "zig-cache"))
    environment.setdefault("ZIG_LOCAL_CACHE_DIR", str(ROOT / "work" / "zig-local-cache"))
    subprocess.run(command, cwd=cwd, env=environment, check=True, timeout=timeout)


class CubeSDK:
    def __init__(self, directory):
        self.root = Path(directory).resolve()
        expected = (ROOT / ".cube-revision").read_text().strip()
        actual = subprocess.check_output(
            ["git", "-C", str(self.root), "rev-parse", "HEAD"], text=True
        ).strip()
        if actual != expected:
            raise ValueError(f"Cube revision must be {expected}, found {actual}")
        self.package = self.load("package")
        self.elf = self.load("elf")
        self.prepared = False

    def load(self, name):
        spec = importlib.util.spec_from_file_location(
            f"cube_sdk_{name}", self.root / "tools" / f"{name}.py"
        )
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module

    def prepare(self):
        if self.prepared:
            return
        import ziglang

        channel = tomllib.loads((self.root / "rust-toolchain.toml").read_text())["toolchain"][
            "channel"
        ]
        rustc = ["rustc", f"+{channel}"]
        sysroot = Path(subprocess.check_output([*rustc, "--print", "sysroot"], text=True).strip())
        host = next(
            line.removeprefix("host: ")
            for line in subprocess.check_output([*rustc, "-vV"], text=True).splitlines()
            if line.startswith("host: ")
        )
        self.linker = sysroot / "lib" / "rustlib" / host / "bin" / "rust-lld"
        self.zig = Path(ziglang.__file__).parent / "zig"
        target = ROOT / "work" / "cube-target"
        run(
            [
                "cargo",
                f"+{channel}",
                "build",
                "--locked",
                "--manifest-path",
                self.root / "Cargo.toml",
                "-p",
                "cubectl",
                "--target-dir",
                target,
            ],
            timeout=600,
        )
        self.control = target / "debug" / "cubectl"
        self.assets = self.load("assets")
        self.prepared = True


def discover_plugins(directory):
    """Every directory below plugins/ is a package, including incomplete ones."""
    directory = Path(directory)
    if directory.is_symlink():
        raise ValueError("plugins must be a real directory")
    if not directory.exists():
        return []
    if not directory.is_dir():
        raise ValueError("plugins must be a real directory")
    result = []
    for child in sorted(directory.iterdir()):
        if child.is_symlink():
            raise ValueError(f"plugin symlinks are unsupported: {child}")
        if child.is_dir():
            result.append(child)
    return result


def validate_plugin(directory, sdk):
    directory = Path(directory)
    manifest_path = directory / "manifest.json"
    if manifest_path.is_symlink():
        raise ValueError(f"manifest must be a regular file: {manifest_path}")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    if not isinstance(manifest, dict):
        raise ValueError("manifest must be a JSON object")
    for key in ("schema", "abi", "version_code"):
        if type(manifest.get(key)) is not int:
            raise ValueError(f"manifest {key} must be an integer")
    for key in ("id", "name", "version", "target", "permissions", "icon", "module"):
        if not isinstance(manifest.get(key), str):
            raise ValueError(f"manifest {key} must be a string")
    # Use the platform's packager for format, target, ABI and resource rules.
    sdk.package.metadata(manifest, b"", b"")
    if directory.name != manifest["id"]:
        raise ValueError("plugin directory name must match manifest id")
    sources = sorted(directory.glob("*.c"))
    if not sources:
        raise ValueError(f"plugin has no C source files: {directory}")
    test_directory = directory / "tests"
    tests = sorted(test_directory.glob("*_host.c"))
    if not tests:
        raise ValueError(f"plugin requires tests/*_host.c: {directory}")
    for path in [*sources, test_directory, *tests, directory / "icon.bin"]:
        if path.is_symlink():
            raise ValueError(f"source, test and icon symlinks are unsupported: {path}")
    sdk.package.resource_entries(directory)
    return manifest, sources, tests


def test_host(directory, sources, tests, sdk, work):
    compiler = shlex.split(os.environ.get("CC", "cc"))
    for index, test in enumerate(tests):
        executable = work / f"host-{index}"
        run(
            [
                *compiler,
                "-std=c11",
                "-Wall",
                "-Wextra",
                "-Werror",
                "-DCUBE_HOST_TEST",
                "-I",
                sdk.root / "sdk" / "c",
                "-I",
                directory,
                *sources,
                test,
                "-o",
                executable,
            ]
        )
        # Tests supply mocks; never link the entry that calls firmware addresses.
        run([executable], cwd=directory, timeout=30)


def verify_plugin(directory, sdk, output):
    directory, output = Path(directory).resolve(), Path(output).resolve()
    manifest, sources, tests = validate_plugin(directory, sdk)
    output.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=f"{manifest['id']}-") as temporary:
        work = Path(temporary)
        test_host(directory, sources, tests, sdk, work)
        sdk.prepare()
        objects = []
        for index, source in enumerate([*sources, sdk.root / "sdk" / "c" / "entry_043.c"]):
            obj = work / f"{index}.o"
            run(
                [
                    sdk.zig,
                    "cc",
                    "-target",
                    "thumb-freestanding-eabi",
                    "-mcpu=cortex_m33",
                    "-mfloat-abi=soft",
                    "-ffreestanding",
                    "-fno-builtin",
                    "-fno-stack-protector",
                    "-fno-unwind-tables",
                    "-fno-asynchronous-unwind-tables",
                    "-ffunction-sections",
                    "-fdata-sections",
                    "-Os",
                    "-Wall",
                    "-Wextra",
                    "-Werror",
                    "-I",
                    sdk.root / "sdk" / "c",
                    "-c",
                    source,
                    "-o",
                    obj,
                ]
            )
            objects.append(obj)
        module = work / "module.ko"
        run(
            [
                sdk.linker,
                "-flavor",
                "gnu",
                "-r",
                "--gc-sections",
                "-u",
                "module_main",
                "-u",
                "cube_module_ctor",
                "-T",
                sdk.root / "tools" / "module.ld",
                "-o",
                module,
                *objects,
            ]
        )
        elf = sdk.elf.normalize(module)
        run([sdk.control, "verify-elf", module])
        icon_path = directory / "icon.bin"
        icon = icon_path.read_bytes() if icon_path.is_file() else sdk.assets.icon(90)
        artifact = work / f"{manifest['id']}.cube"
        sdk.package.build(directory / "manifest.json", module, icon, artifact)
        run([sdk.control, "inspect", artifact])
        destination = output / artifact.name
        # Publish only a fully verified package, replacing any previous run.
        destination.write_bytes(artifact.read_bytes())
    return {
        "id": manifest["id"],
        "version": manifest["version"],
        "host_tests": [test.name for test in tests],
        "package": destination.name,
        "sha256": hashlib.sha256(destination.read_bytes()).hexdigest(),
        "elf": elf,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--cube-dir", type=Path, default=Path(os.environ.get("CUBE_DIR", ROOT / "work" / "Cube"))
    )
    parser.add_argument("--plugins-dir", type=Path, default=ROOT / "plugins")
    parser.add_argument("--output", type=Path, default=ROOT / "dist")
    args = parser.parse_args(argv)
    args.output.mkdir(parents=True, exist_ok=True)
    report_path = args.output / "verification.json"
    report = {
        "cube_revision": (ROOT / ".cube-revision").read_text().strip(),
        "device_validation": "not performed",
        "status": "failed",
        "plugins": [],
    }
    try:
        sdk = CubeSDK(args.cube_dir)
        directories = discover_plugins(args.plugins_dir)
        for directory in directories:
            print(f"Verifying {directory.name}", flush=True)
            report["plugins"].append(verify_plugin(directory, sdk, args.output))
        report["status"] = "passed" if directories else "no plugins"
        print(f"Verified {len(directories)} plugin(s).", flush=True)
    except (OSError, ValueError, subprocess.SubprocessError, ImportError) as error:
        report["error"] = str(error)
        print(f"Plugin verification failed: {error}", file=sys.stderr)
        return 1
    finally:
        report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
