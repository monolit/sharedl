#!/usr/bin/env python3
"""Cross-compile QuickJS-NG's qjs CLI for ShareDL's Android ABIs.

The resulting executable is named libqjs.so only for Android jniLibs packaging.
It is an executable ELF (not a shared library) and is run directly by yt-dlp.
"""
from __future__ import annotations

import argparse
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import urllib.request

QUICKJS_COMMIT = "d7215b0ad3fc2c562e8317fd9bca058fd4863804"
SOURCE_URL = (
    "https://github.com/quickjs-ng/quickjs/archive/"
    f"{QUICKJS_COMMIT}.tar.gz"
)
EXPECTED_MACHINE = {
    "arm64-v8a": 183,  # EM_AARCH64
    "x86_64": 62,      # EM_X86_64
}


def run(command: list[str]) -> None:
    print("+", " ".join(command), flush=True)
    subprocess.run(command, check=True)


def find_cmake(sdk_root: Path | None) -> str:
    found = shutil.which("cmake")
    candidates = []
    if sdk_root:
        cmake_root = sdk_root / "cmake"
        if cmake_root.is_dir():
            candidates = sorted(cmake_root.glob("*/bin/cmake"), reverse=True)
            candidates += sorted(cmake_root.glob("*/bin/cmake.exe"), reverse=True)
    for candidate in candidates:
        if candidate.is_file():
            return str(candidate)
    if found:
        return found
    raise RuntimeError("CMake not found. Install Android SDK component cmake;3.22.1.")


def find_ninja(sdk_root: Path | None) -> str | None:
    found = shutil.which("ninja")
    if found:
        return found
    if sdk_root:
        for pattern in ("cmake/*/bin/ninja", "cmake/*/bin/ninja.exe"):
            candidates = sorted((sdk_root / "cmake").glob(pattern), reverse=True)
            for candidate in candidates:
                if candidate.is_file():
                    return str(candidate)
    return None


def download_source(archive_path: Path) -> Path:
    archive_path.parent.mkdir(parents=True, exist_ok=True)
    if not archive_path.is_file() or archive_path.stat().st_size == 0:
        request = urllib.request.Request(
            SOURCE_URL,
            headers={"User-Agent": "ShareDL-QuickJS-NG-build/1.0"},
        )
        print(f"Downloading QuickJS-NG commit {QUICKJS_COMMIT}", flush=True)
        with urllib.request.urlopen(request, timeout=180) as response:
            archive_path.write_bytes(response.read())

    source_root = archive_path.parent / f"quickjs-ng-{QUICKJS_COMMIT}"
    cmake_file = source_root / "CMakeLists.txt"
    if cmake_file.is_file():
        return source_root

    source_root.mkdir(parents=True, exist_ok=True)
    with tarfile.open(archive_path, "r:gz") as archive:
        # Python 3.13's data filter rejects path traversal and unsafe links.
        archive.extractall(source_root, filter="data")

    matches = [
        path for path in source_root.iterdir()
        if path.is_dir() and (path / "CMakeLists.txt").is_file()
    ]
    if len(matches) != 1:
        raise RuntimeError(f"Unexpected QuickJS-NG source archive layout: {matches}")
    return matches[0]


def validate_elf(binary: Path, abi: str) -> None:
    data = binary.read_bytes()[:64]
    if len(data) < 20 or data[:4] != b"\x7fELF":
        raise RuntimeError(f"Not an ELF executable: {binary}")
    if data[4] != 2:
        raise RuntimeError(f"Expected a 64-bit ELF for {abi}: {binary}")
    endian = "little" if data[5] == 1 else "big"
    machine = int.from_bytes(data[18:20], endian)
    expected = EXPECTED_MACHINE.get(abi)
    if expected is None or machine != expected:
        raise RuntimeError(
            f"Wrong ELF machine for {abi}: got {machine}, expected {expected}"
        )


def build_one(
    cmake: str,
    ninja: str | None,
    ndk: Path,
    source: Path,
    work_dir: Path,
    output_dir: Path,
    abi: str,
    api: int,
    jobs: int,
) -> None:
    if abi not in EXPECTED_MACHINE:
        raise ValueError(f"Unsupported ABI: {abi}")

    build_dir = work_dir / f"build-{abi}"
    runtime_dir = build_dir / "runtime"
    runtime_dir.mkdir(parents=True, exist_ok=True)

    configure = [
        cmake, "-S", str(source), "-B", str(build_dir),
        f"-DCMAKE_TOOLCHAIN_FILE={ndk / 'build/cmake/android.toolchain.cmake'}",
        f"-DANDROID_ABI={abi}",
        f"-DANDROID_PLATFORM=android-{api}",
        "-DANDROID_STL=c++_static",
        "-DCMAKE_BUILD_TYPE=Release",
        f"-DCMAKE_RUNTIME_OUTPUT_DIRECTORY={runtime_dir}",
        "-DQJS_BUILD_LIBC=ON",
        "-DQJS_BUILD_EXAMPLES=OFF",
        "-DQJS_ENABLE_INSTALL=OFF",
        "-DQJS_BUILD_CLI_STATIC=OFF",
        "-DCMAKE_EXE_LINKER_FLAGS=-Wl,-z,max-page-size=16384",
    ]
    if ninja:
        configure.extend(["-G", "Ninja", f"-DCMAKE_MAKE_PROGRAM={ninja}"])

    run(configure)
    run([
        cmake, "--build", str(build_dir),
        "--target", "qjs_exe",
        "--parallel", str(jobs),
    ])

    executable = runtime_dir / ("qjs.exe" if os.name == "nt" else "qjs")
    if not executable.is_file():
        # Some multi-config generators add a configuration subdirectory.
        matches = list(build_dir.rglob("qjs")) + list(build_dir.rglob("qjs.exe"))
        matches = [item for item in matches if item.is_file()]
        if len(matches) != 1:
            raise RuntimeError(f"Could not locate built qjs executable: {matches}")
        executable = matches[0]

    destination_dir = output_dir / abi
    destination_dir.mkdir(parents=True, exist_ok=True)
    destination = destination_dir / "libqjs.so"
    shutil.copy2(executable, destination)
    destination.chmod(0o755)
    validate_elf(destination, abi)
    print(f"Ready: {destination} ({destination.stat().st_size:,} bytes)", flush=True)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("output_dir", type=Path)
    parser.add_argument("--ndk", required=True, type=Path)
    parser.add_argument("--abis", default="arm64-v8a")
    parser.add_argument("--api", type=int, default=29)
    parser.add_argument("--jobs", type=int, default=2)
    args = parser.parse_args()

    ndk = args.ndk.resolve()
    toolchain = ndk / "build/cmake/android.toolchain.cmake"
    if not toolchain.is_file():
        raise RuntimeError(f"Android NDK toolchain not found: {toolchain}")

    sdk_value = os.environ.get("ANDROID_SDK_ROOT") or os.environ.get("ANDROID_HOME")
    sdk_root = Path(sdk_value).expanduser() if sdk_value else None
    cmake = find_cmake(sdk_root)
    ninja = find_ninja(sdk_root)

    output_dir = args.output_dir.resolve()
    output_dir.mkdir(parents=True, exist_ok=True)
    work_dir = output_dir.parent / "quickjs-native-build"
    work_dir.mkdir(parents=True, exist_ok=True)
    source = download_source(work_dir / "quickjs-ng-source.tar.gz")

    for abi in [part.strip() for part in args.abis.split(",") if part.strip()]:
        build_one(
            cmake=cmake,
            ninja=ninja,
            ndk=ndk,
            source=source,
            work_dir=work_dir,
            output_dir=output_dir,
            abi=abi,
            api=args.api,
            jobs=max(1, args.jobs),
        )


if __name__ == "__main__":
    main()
