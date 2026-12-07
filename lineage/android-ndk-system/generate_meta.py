#!/usr/bin/env python3
"""Assemble an Arch system-toolchain Android NDK tree from AOSP platform/ndk."""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

LLVM_SYMLINK_TOOLS = [
    ("ld", "/usr/bin/ld.lld"),
    ("ld.lld", "/usr/bin/ld.lld"),
    ("lld", "/usr/bin/lld"),
    ("llvm-ar", "/usr/bin/llvm-ar"),
    ("llvm-as", "/usr/bin/llvm-as"),
    ("llvm-cov", "/usr/bin/llvm-cov"),
    ("llvm-cxxfilt", "/usr/bin/llvm-cxxfilt"),
    ("llvm-dwarfdump", "/usr/bin/llvm-dwarfdump"),
    ("llvm-link", "/usr/bin/llvm-link"),
    ("llvm-nm", "/usr/bin/llvm-nm"),
    ("llvm-objcopy", "/usr/bin/llvm-objcopy"),
    ("llvm-objdump", "/usr/bin/llvm-objdump"),
    ("llvm-ranlib", "/usr/bin/llvm-ranlib"),
    ("llvm-readelf", "/usr/bin/llvm-readelf"),
    ("llvm-readobj", "/usr/bin/llvm-readobj"),
    ("llvm-size", "/usr/bin/llvm-size"),
    ("llvm-strings", "/usr/bin/llvm-strings"),
    ("llvm-strip", "/usr/bin/llvm-strip"),
    ("llvm-symbolizer", "/usr/bin/llvm-symbolizer"),
    ("clang-tidy", "/usr/bin/clang-tidy"),
]

TARGET_WRAPPER_SPECS = [
    ("aarch64-linux-android", "aarch64-linux-android"),
    ("armv7a-linux-androideabi", "arm-linux-androideabi"),
]


def make_format_value(value: Any) -> str:
    if isinstance(value, list):
        return " ".join(str(v) for v in value)
    return str(value)


def var_dict_to_make(var_dict: dict[str, Any]) -> str:
    return "\n".join(f"{name} := {make_format_value(value)}" for name, value in var_dict.items()) + "\n"


def cmake_format_value(value: Any) -> str:
    if isinstance(value, list):
        return ";".join(str(v) for v in value)
    return str(value)


def var_dict_to_cmake(var_dict: dict[str, Any]) -> str:
    return "\n".join(f'set({name} "{cmake_format_value(value)}")' for name, value in var_dict.items()) + "\n"


def abis_meta_transform(metadata: dict[str, Any]) -> dict[str, Any]:
    default_abis: list[str] = []
    deprecated_abis: list[str] = []
    lp32_abis: list[str] = []
    lp64_abis: list[str] = []
    abi_infos: dict[str, Any] = {}
    for abi, abi_data in metadata.items():
        bitness = abi_data["bitness"]
        if bitness == 32:
            lp32_abis.append(abi)
        elif bitness == 64:
            lp64_abis.append(abi)
        else:
            raise ValueError(f"Unsupported bitness {bitness} for {abi}")
        if abi_data["default"]:
            default_abis.append(abi)
        if abi_data["deprecated"]:
            deprecated_abis.append(abi)
        proc = abi_data["proc"]
        arch = abi_data["arch"]
        abi_infos[f"NDK_ABI_{abi}_PROC"] = proc
        abi_infos[f"NDK_ABI_{abi}_ARCH"] = arch
        abi_infos[f"NDK_ABI_{abi}_TRIPLE"] = abi_data["triple"]
        abi_infos[f"NDK_ABI_{abi}_LLVM_TRIPLE"] = abi_data["llvm_triple"]
        abi_infos[f"NDK_ABI_{abi}_MIN_OS_VERSION"] = int(abi_data["min_os_version"])
        abi_infos[f"NDK_PROC_{proc}_ABI"] = abi
        abi_infos[f"NDK_ARCH_{arch}_ABI"] = abi

    meta_vars: dict[str, Any] = {
        "NDK_DEFAULT_ABIS": sorted(default_abis),
        "NDK_DEPRECATED_ABIS": sorted(deprecated_abis),
        "NDK_KNOWN_DEVICE_ABI32S": sorted(lp32_abis),
        "NDK_KNOWN_DEVICE_ABI64S": sorted(lp64_abis),
        "NDK_KNOWN_DEVICE_ABIS": sorted(lp32_abis + lp64_abis),
    }
    meta_vars.update(abi_infos)
    return meta_vars


def platforms_meta_transform(metadata: dict[str, Any]) -> dict[str, Any]:
    meta_vars: dict[str, Any] = {
        "NDK_MIN_PLATFORM_LEVEL": metadata["min"],
        "NDK_MAX_PLATFORM_LEVEL": metadata["max"],
    }
    for src, dst in metadata["aliases"].items():
        meta_vars[f"NDK_PLATFORM_ALIAS_{src}"] = f"android-{dst}"
    return meta_vars


def system_libs_meta_transform(metadata: dict[str, Any]) -> dict[str, Any]:
    return {"NDK_SYSTEM_LIBS": sorted(metadata.keys())}


def scan_system_libs(sysroot: Path) -> dict[str, str]:
    lib_root = sysroot / "usr" / "lib"
    candidates = [lib_root / "aarch64-linux-android", lib_root / "arm-linux-androideabi"]
    scan_dir = next((p for p in candidates if p.is_dir()), None)
    if scan_dir is None:
        raise FileNotFoundError(f"No Android target lib directory found in {lib_root}")

    system_libs: dict[str, str] = {}
    api_dirs = sorted(
        (p for p in scan_dir.iterdir() if p.is_dir() and p.name.isdigit()),
        key=lambda p: int(p.name),
    )
    for api_dir in api_dirs:
        for entry in sorted(api_dir.iterdir()):
            if not entry.name.endswith(".so") or entry.name == "libc++.so":
                continue
            if entry.name not in system_libs:
                system_libs[entry.name] = api_dir.name
    return dict(sorted(system_libs.items()))


def detect_clang_version(clang_bin: Path) -> str:
    proc = subprocess.run(
        [str(clang_bin), "--version"],
        check=True,
        capture_output=True,
        text=True,
    )
    m = re.search(r"clang version ([0-9.]+)", proc.stdout)
    if not m:
        raise RuntimeError(f"Could not parse clang version from:\n{proc.stdout}")
    return m.group(1)


def parse_ndk_config(ndk_src: Path) -> dict[str, Any]:
    cfg_text = (ndk_src / "ndk" / "config.py").read_text(encoding="utf-8")
    major = int(re.search(r"^major\s*=\s*(\d+)", cfg_text, re.M).group(1))
    hotfix = int(re.search(r"^hotfix\s*=\s*(\d+)", cfg_text, re.M).group(1))
    beta = int(re.search(r"^beta\s*=\s*(\d+)", cfg_text, re.M).group(1))
    canary = re.search(r"^canary\s*=\s*(True|False)", cfg_text, re.M).group(1) == "True"
    hotfix_str = chr(ord("a") + hotfix) if hotfix else ""
    release = f"r{major}{hotfix_str}"
    return {
        "major": major,
        "hotfix": hotfix,
        "beta": beta,
        "canary": canary,
        "release": release,
    }


def write_executable(path: Path, content: str) -> None:
    path.write_text(content, encoding="utf-8")
    path.chmod(0o755)


def assemble_ndk(
    ndk_src: Path,
    sysroot: Path,
    install_dir: Path,
    runtime_sysroot: str,
    runtime_ndk_root: str,
    clang_bin: Path = Path("/usr/bin/clang"),
) -> None:
    if install_dir.exists():
        shutil.rmtree(install_dir)
    install_dir.mkdir(parents=True)

    shutil.copytree(ndk_src / "build", install_dir / "build", symlinks=True)
    shutil.copytree(ndk_src / "meta", install_dir / "meta", symlinks=True)
    if (ndk_src / "NOTICE").is_file():
        shutil.copy2(ndk_src / "NOTICE", install_dir / "NOTICE")

    write_executable(
        install_dir / "ndk-build",
        '#!/bin/sh\nDIR=$(cd "$(dirname "$0")" && pwd)\nexec "$DIR/build/ndk-build" "$@"\n',
    )

    cfg = parse_ndk_config(ndk_src)
    (install_dir / "source.properties").write_text(
        "Pkg.Desc = Android NDK (system toolchain + LineageOS Bionic)\n"
        f"Pkg.Revision = {cfg['major']}.{cfg['hotfix']}.0\n"
        f"Pkg.BaseRevision = {cfg['major']}.{cfg['hotfix']}.0\n"
        f"Pkg.ReleaseName = {cfg['release']}\n",
        encoding="utf-8",
    )

    # Enrich meta/abis.json with min_os_version and generate meta/system_libs.json.
    abis_path = install_dir / "meta" / "abis.json"
    abis = json.loads(abis_path.read_text(encoding="utf-8"))
    for abi_name, abi_data in abis.items():
        abi_data["min_os_version"] = 35 if abi_name == "riscv64" else 21
    abis_path.write_text(json.dumps(abis, indent=2) + "\n", encoding="utf-8")

    platforms_path = install_dir / "meta" / "platforms.json"
    platforms = json.loads(platforms_path.read_text(encoding="utf-8"))

    system_libs = scan_system_libs(sysroot)
    (install_dir / "meta" / "system_libs.json").write_text(
        json.dumps(system_libs, indent=2) + "\n",
        encoding="utf-8",
    )

    # Generate build/core/*.mk and build/cmake/*.cmake metadata.
    for name, data, transform in (
        ("abis", abis, abis_meta_transform),
        ("platforms", platforms, platforms_meta_transform),
        ("system_libs", system_libs, system_libs_meta_transform),
    ):
        vars_dict = transform(data)
        (install_dir / "build" / "core" / f"{name}.mk").write_text(
            var_dict_to_make(vars_dict),
            encoding="utf-8",
        )
        (install_dir / "build" / "cmake" / f"{name}.cmake").write_text(
            var_dict_to_cmake(vars_dict),
            encoding="utf-8",
        )

    (install_dir / "build" / "core" / "version.mk").write_text(
        f"NDK_MAJOR := {cfg['major']}\n"
        f"NDK_MINOR := {cfg['hotfix']}\n"
        f"NDK_BETA := {cfg['beta']}\n"
        f"NDK_CANARY := {str(cfg['canary']).lower()}\n",
        encoding="utf-8",
    )

    clang_version = detect_clang_version(clang_bin)
    (install_dir / "build" / "cmake" / "compiler_id.cmake").write_text(
        "# Generated for system Clang\n"
        f"set(CMAKE_ASM_COMPILER_VERSION {clang_version})\n"
        f"set(CMAKE_C_COMPILER_VERSION {clang_version})\n"
        f"set(CMAKE_CXX_COMPILER_VERSION {clang_version})\n",
        encoding="utf-8",
    )

    # Upstream Clang 23 defaults to --pack-dyn-relocs=android on API >= 23, emitting
    # SHT_ANDROID_RELA (0x60000002) which breaks NDK-r29-era ELF post-processors like
    # Magisk's elf-cleaner. Keep standard SHT_RELA to match NDK r29 behavior.
    default_cmds = install_dir / "build" / "core" / "default-build-commands.mk"
    default_cmds.write_text(
        default_cmds.read_text(encoding="utf-8")
        + "\n# Keep standard SHT_RELA dynamic relocations (matches NDK r29 / older linkers).\n"
        + "GLOBAL_LDFLAGS += -Wl,--pack-dyn-relocs=none\n",
        encoding="utf-8",
    )

    # Assemble toolchains/llvm/prebuilt/linux-x86_64/
    llvm_root = install_dir / "toolchains" / "llvm" / "prebuilt" / "linux-x86_64"
    llvm_bin = llvm_root / "bin"
    llvm_bin.mkdir(parents=True)
    (llvm_root / "sysroot").symlink_to(runtime_sysroot)

    for tool in ("clang", "clang++"):
        write_executable(
            llvm_bin / tool,
            f'#!/bin/sh\nexec /usr/bin/{tool} --sysroot="{runtime_sysroot}" "$@"\n',
        )

    for link_name, target in LLVM_SYMLINK_TOOLS:
        if Path(target).exists():
            (llvm_bin / link_name).symlink_to(target)

    # Target-prefixed wrappers for every API level present in sysroot.
    for clang_triple, lib_triple in TARGET_WRAPPER_SPECS:
        triple_lib_dir = sysroot / "usr" / "lib" / lib_triple
        if not triple_lib_dir.is_dir():
            continue
        apis = sorted(
            (p.name for p in triple_lib_dir.iterdir() if p.is_dir() and p.name.isdigit()),
            key=int,
        )
        for api in apis:
            for suffix, real_bin in (("-clang", "/usr/bin/clang"), ("-clang++", "/usr/bin/clang++")):
                write_executable(
                    llvm_bin / f"{clang_triple}{api}{suffix}",
                    "#!/bin/sh\n"
                    f'exec {real_bin} --target={clang_triple}{api} '
                    f'--sysroot="{runtime_sysroot}" "$@"\n',
                )
        for suffix, real_bin in (("-clang", "/usr/bin/clang"), ("-clang++", "/usr/bin/clang++")):
            write_executable(
                llvm_bin / f"{clang_triple}{suffix}",
                "#!/bin/sh\n"
                f'exec {real_bin} --target={clang_triple}21 '
                f'--sysroot="{runtime_sysroot}" "$@"\n',
            )

    # Assemble toolchains/rust/bin/ using Arch's system rust/cargo with RUSTC_BOOTSTRAP=1.
    rust_bin = install_dir / "toolchains" / "rust" / "bin"
    rust_bin.mkdir(parents=True)
    runtime_llvm_bin = f"{runtime_ndk_root}/toolchains/llvm/prebuilt/linux-x86_64/bin"
    write_executable(
        rust_bin / "cargo",
        "#!/bin/sh\n"
        'export RUSTC_BOOTSTRAP="${RUSTC_BOOTSTRAP:-1}"\n'
        f'LLVM_BIN="{runtime_llvm_bin}"\n'
        'export CARGO_TARGET_AARCH64_LINUX_ANDROID_LINKER="${CARGO_TARGET_AARCH64_LINUX_ANDROID_LINKER:-$LLVM_BIN/aarch64-linux-android23-clang}"\n'
        'export CARGO_TARGET_ARMV7_LINUX_ANDROIDEABI_LINKER="${CARGO_TARGET_ARMV7_LINUX_ANDROIDEABI_LINKER:-$LLVM_BIN/armv7a-linux-androideabi23-clang}"\n'
        'export CC_aarch64_linux_android="${CC_aarch64_linux_android:-$LLVM_BIN/aarch64-linux-android23-clang}"\n'
        'export CXX_aarch64_linux_android="${CXX_aarch64_linux_android:-$LLVM_BIN/aarch64-linux-android23-clang++}"\n'
        'export AR_aarch64_linux_android="${AR_aarch64_linux_android:-/usr/bin/llvm-ar}"\n'
        'export CC_armv7_linux_androideabi="${CC_armv7_linux_androideabi:-$LLVM_BIN/armv7a-linux-androideabi23-clang}"\n'
        'export CXX_armv7_linux_androideabi="${CXX_armv7_linux_androideabi:-$LLVM_BIN/armv7a-linux-androideabi23-clang++}"\n'
        'export AR_armv7_linux_androideabi="${AR_armv7_linux_androideabi:-/usr/bin/llvm-ar}"\n'
        'exec /usr/bin/cargo "$@"\n',
    )
    write_executable(
        rust_bin / "rustc",
        '#!/bin/sh\nexport RUSTC_BOOTSTRAP="${RUSTC_BOOTSTRAP:-1}"\nexec /usr/bin/rustc "$@"\n',
    )
    for rust_tool in ("rustfmt", "clippy-driver", "cargo-clippy", "cargo-fmt", "rust-analyzer"):
        src = Path("/usr/bin") / rust_tool
        if src.exists():
            (rust_bin / rust_tool).symlink_to(src)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ndk-src", type=Path, required=True, help="AOSP platform/ndk checkout")
    parser.add_argument("--sysroot", type=Path, required=True, help="Bionic sysroot to inspect")
    parser.add_argument("--output", type=Path, required=True, help="Destination directory")
    parser.add_argument(
        "--runtime-sysroot",
        default="/usr/share/android-bionic-sysroot",
        help="Runtime sysroot path embedded in wrappers and symlinks",
    )
    parser.add_argument(
        "--runtime-ndk-root",
        default="/opt/android-ndk-system",
        help="Runtime NDK install root embedded in cargo wrapper",
    )
    args = parser.parse_args()

    assemble_ndk(
        ndk_src=args.ndk_src,
        sysroot=args.sysroot,
        install_dir=args.output,
        runtime_sysroot=args.runtime_sysroot,
        runtime_ndk_root=args.runtime_ndk_root,
    )
    print(f"Assembled system NDK at {args.output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
