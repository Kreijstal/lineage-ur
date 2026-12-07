#!/usr/bin/env python3
"""Export and verify a Soong-built Bionic NDK sysroot for packaging."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import struct
import subprocess
import tempfile
from pathlib import Path

REQUIRED_TOOLS = [
    "clang",
    "clang++",
    "clang-tidy",
    "ld.lld",
    "lld",
    "llvm-ar",
    "llvm-as",
    "llvm-cov",
    "llvm-cxxfilt",
    "llvm-dwarfdump",
    "llvm-ifs",
    "llvm-link",
    "llvm-nm",
    "llvm-objcopy",
    "llvm-objdump",
    "llvm-profdata",
    "llvm-ranlib",
    "llvm-readelf",
    "llvm-readobj",
    "llvm-size",
    "llvm-strings",
    "llvm-strip",
    "llvm-symbolizer",
]


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def read_comment_strings(obj_path: Path) -> list[str]:
    proc = subprocess.run(
        ["llvm-readelf", "-p", ".comment", str(obj_path)],
        check=True,
        capture_output=True,
        text=True,
    )
    comments = []
    for line in proc.stdout.splitlines():
        m = re.search(r"\[\s*[0-9a-fA-F]+\]\s+(.*)", line)
        if m:
            comments.append(m.group(1).strip())
    return comments


def read_archive_first_comment(archive_path: Path) -> list[str]:
    members = subprocess.run(
        ["llvm-ar", "t", str(archive_path)],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.splitlines()
    if not members:
        raise RuntimeError(f"Empty archive: {archive_path}")
    with tempfile.TemporaryDirectory() as tmp:
        obj_path = Path(tmp) / Path(members[0]).name
        data = subprocess.run(
            ["llvm-ar", "p", str(archive_path), members[0]],
            check=True,
            capture_output=True,
        ).stdout
        obj_path.write_bytes(data)
        return read_comment_strings(obj_path)


def create_arch_clang_shim(
    source_root: Path,
    shim_base_rel: str,
    clang_version_dir: str = "clang-r563880c",
    llvm_major: str | None = None,
) -> Path:
    if llvm_major is None:
        out = subprocess.run(
            ["/usr/bin/clang", "--version"],
            check=True,
            capture_output=True,
            text=True,
        ).stdout
        m = re.search(r"clang version (\d+)\.", out)
        if not m:
            raise RuntimeError(f"Unable to parse clang version from:\n{out}")
        llvm_major = m.group(1)

    shim_dir = source_root / shim_base_rel / "linux-x86" / clang_version_dir
    bin_dir = shim_dir / "bin"
    lib_cxx_dir = shim_dir / "lib" / "x86_64-unknown-linux-gnu"
    lib_clang_dir = shim_dir / "lib" / "clang"
    if shim_dir.exists():
        shutil.rmtree(shim_dir)
    bin_dir.mkdir(parents=True)
    lib_cxx_dir.mkdir(parents=True)
    lib_clang_dir.mkdir(parents=True)

    for tool in REQUIRED_TOOLS:
        src = Path("/usr/bin") / tool
        if not src.exists():
            continue
        dst = bin_dir / tool
        if tool in ("clang", "clang++"):
            dst.write_text(
                "#!/bin/sh\n"
                'for a in "$@"; do\n'
                '  case "$a" in\n'
                f'    -c|-fsyntax-only) exec /usr/bin/{tool} "$@" -Wno-error ;;\n'
                "  esac\n"
                "done\n"
                f'exec /usr/bin/{tool} "$@"\n',
                encoding="utf-8",
            )
            dst.chmod(0o755)
        else:
            dst.symlink_to(src)

    libcxx = Path("/usr/lib/libc++.so")
    if not libcxx.exists():
        raise FileNotFoundError("Missing /usr/lib/libc++.so (install Arch package 'libc++')")
    (lib_cxx_dir / "libc++.so").symlink_to(libcxx)

    res_dir = Path(f"/usr/lib/clang/{llvm_major}")
    if not res_dir.is_dir():
        raise FileNotFoundError(f"Missing clang resource directory: {res_dir}")
    (lib_clang_dir / llvm_major).symlink_to(res_dir)
    return shim_dir


def build_sysroot_with_arch_clang(
    source_root: Path,
    soong_out: Path,
    lunch_target: str,
) -> None:
    soong_out.mkdir(parents=True, exist_ok=True)
    shim_rel = "arch-clang-shim"
    out_link_name = "out-arch-ndk"
    out_link = source_root / out_link_name
    shim_base = source_root / shim_rel

    create_arch_clang_shim(source_root, shim_rel)
    if out_link.is_symlink() or out_link.exists():
        out_link.unlink()
    out_link.symlink_to(soong_out.resolve())

    try:
        cmd = (
            f"export OUT_DIR={out_link_name} LLVM_PREBUILTS_BASE={shim_rel} DISABLE_LTO=true && "
            f"source build/envsetup.sh && lunch {lunch_target} && m ndk"
        )
        subprocess.run(
            ["bash", "-lc", cmd],
            cwd=source_root,
            check=True,
        )
    finally:
        if out_link.is_symlink():
            out_link.unlink()
        if shim_base.exists():
            shutil.rmtree(shim_base)


def stamp_crt_api_note(crt_obj: Path, api_level: int) -> None:
    """Update .note.android.ident in a CRT object to advertise its directory's API level."""
    # Elf32/64_Nhdr: namesz=8 ("Android\0"), descsz=4 (uint32 api), type=1 (NT_ANDROID_TYPE_IDENT)
    note = struct.pack("<III8sI", 8, 4, 1, b"Android\x00", api_level)
    with tempfile.NamedTemporaryFile(delete=False) as tmp:
        tmp.write(note)
        tmp_path = Path(tmp.name)
    try:
        subprocess.run(
            [
                "llvm-objcopy",
                f"--update-section=.note.android.ident={tmp_path}",
                str(crt_obj),
            ],
            check=True,
            capture_output=True,
        )
    finally:
        tmp_path.unlink(missing_ok=True)


def populate_crtbegin_static(sysroot: Path) -> list[str]:
    copied: list[str] = []
    lib_root = sysroot / "usr" / "lib"
    for triple_dir in sorted(lib_root.iterdir()):
        if not triple_dir.is_dir():
            continue
        current_crt = triple_dir / "current" / "crtbegin_static.o"
        for api_dir in sorted(triple_dir.iterdir()):
            if not api_dir.is_dir() or not api_dir.name.isdigit():
                continue
            api_level = int(api_dir.name)
            if current_crt.is_file():
                target_crt = api_dir / "crtbegin_static.o"
                if not target_crt.exists():
                    shutil.copy2(current_crt, target_crt)
                    copied.append(str(target_crt.relative_to(sysroot)))
            for crt_name in ("crtbegin_dynamic.o", "crtbegin_so.o", "crtbegin_static.o"):
                crt_path = api_dir / crt_name
                if crt_path.is_file():
                    stamp_crt_api_note(crt_path, api_level)
    return copied


def git_rev(path: Path) -> str | None:
    if not (path / ".git").exists():
        return None
    proc = subprocess.run(
        ["git", "-C", str(path), "rev-parse", "HEAD"],
        capture_output=True,
        text=True,
    )
    return proc.stdout.strip() if proc.returncode == 0 else None


def export_sysroot(
    soong_out: Path,
    output_dir: Path,
    source_root: Path | None = None,
    expected_compiler_prefix: str = "clang version ",
) -> dict:
    ndk_dir = soong_out / "soong" / "ndk"
    src_sysroot = ndk_dir / "sysroot"
    src_notice = ndk_dir / "NOTICE"
    if not src_sysroot.is_dir():
        raise FileNotFoundError(f"Missing Soong NDK sysroot: {src_sysroot}")

    if output_dir.exists():
        shutil.rmtree(output_dir)
    output_dir.mkdir(parents=True)

    dst_sysroot = output_dir / "sysroot"
    shutil.copytree(src_sysroot, dst_sysroot, symlinks=True)
    if src_notice.is_file():
        shutil.copy2(src_notice, output_dir / "NOTICE")

    copied_crts = populate_crtbegin_static(dst_sysroot)

    triples: dict[str, dict] = {}
    lib_root = dst_sysroot / "usr" / "lib"
    for triple_dir in sorted(lib_root.iterdir()):
        if not triple_dir.is_dir():
            continue
        api_levels = sorted(
            [p.name for p in triple_dir.iterdir() if p.is_dir() and p.name.isdigit()],
            key=int,
        )
        libc_a = triple_dir / "libc.a"
        crt_static = triple_dir / "current" / "crtbegin_static.o"
        libc_comments = read_archive_first_comment(libc_a) if libc_a.is_file() else []
        crt_comments = read_comment_strings(crt_static) if crt_static.is_file() else []

        for label, comments in (("libc.a", libc_comments), ("crtbegin_static.o", crt_comments)):
            if comments and not any(c.startswith(expected_compiler_prefix) for c in comments):
                raise RuntimeError(
                    f"{triple_dir.name}/{label} .comment {comments!r} does not match "
                    f"expected compiler prefix {expected_compiler_prefix!r}"
                )

        triples[triple_dir.name] = {
            "api_levels": api_levels,
            "static_libs": sorted(p.name for p in triple_dir.glob("*.a")),
            "libc_a_comment": libc_comments,
            "crtbegin_static_comment": crt_comments,
        }

    file_hashes: dict[str, str] = {}
    for file_path in sorted(dst_sysroot.rglob("*")):
        if file_path.is_file() and not file_path.is_symlink():
            rel = file_path.relative_to(dst_sysroot).as_posix()
            file_hashes[rel] = sha256_file(file_path)

    revisions: dict[str, str] = {}
    if source_root is not None:
        for sub in ("bionic", "build/soong", "build/make"):
            rev = git_rev(source_root / sub)
            if rev:
                revisions[sub] = rev

    manifest = {
        "schema_version": 1,
        "component": "lineage-bionic-sysroot",
        "triples": triples,
        "copied_crtbegin_static": copied_crts,
        "lineage_revisions": revisions,
        "file_count": len(file_hashes),
        "files_sha256": file_hashes,
    }
    (output_dir / "manifest.json").write_text(
        json.dumps(manifest, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    return manifest


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--soong-out", type=Path, required=True, help="Soong OUT_DIR path")
    parser.add_argument("--output", type=Path, required=True, help="Export destination directory")
    parser.add_argument("--source-root", type=Path, default=None, help="LineageOS source root")
    parser.add_argument(
        "--build",
        action="store_true",
        help="Run Soong 'm ndk' with the Arch clang shim before exporting",
    )
    parser.add_argument(
        "--lunch",
        default="lineage_cf_phone_arm64-bp4a-userdebug",
        help="LineageOS lunch target used with --build",
    )
    parser.add_argument(
        "--expected-compiler-prefix",
        default="clang version ",
        help="Required prefix in ELF .comment for compiled bionic objects",
    )
    args = parser.parse_args()

    if args.build:
        if args.source_root is None:
            parser.error("--build requires --source-root")
        build_sysroot_with_arch_clang(args.source_root, args.soong_out, args.lunch)

    manifest = export_sysroot(
        soong_out=args.soong_out,
        output_dir=args.output,
        source_root=args.source_root,
        expected_compiler_prefix=args.expected_compiler_prefix,
    )
    print(
        f"Exported {manifest['file_count']} files across "
        f"{', '.join(manifest['triples'].keys())} to {args.output}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
