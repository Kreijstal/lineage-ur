#!/usr/bin/env python3
"""Unit tests for bionic-sysroot export and android-ndk-system assembly."""

from __future__ import annotations

import importlib.util
import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent


def load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


bionic_export = load_module(
    "bionic_export", REPO_ROOT / "lineage" / "bionic-sysroot" / "export.py"
)
ndk_meta = load_module(
    "ndk_meta", REPO_ROOT / "lineage" / "android-ndk-system" / "generate_meta.py"
)


class AndroidNdkSystemTest(unittest.TestCase):
    def test_abis_and_platforms_transforms(self) -> None:
        abis = {
            "arm64-v8a": {
                "bitness": 64,
                "default": True,
                "deprecated": False,
                "proc": "aarch64",
                "arch": "arm64",
                "triple": "aarch64-linux-android",
                "llvm_triple": "aarch64-none-linux-android",
                "min_os_version": 21,
            },
            "riscv64": {
                "bitness": 64,
                "default": False,
                "deprecated": False,
                "proc": "riscv64",
                "arch": "riscv64",
                "triple": "riscv64-linux-android",
                "llvm_triple": "riscv64-none-linux-android",
                "min_os_version": 35,
            },
        }
        mk = ndk_meta.var_dict_to_make(ndk_meta.abis_meta_transform(abis))
        self.assertIn("NDK_DEFAULT_ABIS := arm64-v8a", mk)
        self.assertIn("NDK_ABI_riscv64_MIN_OS_VERSION := 35", mk)

        cmake = ndk_meta.var_dict_to_cmake(
            ndk_meta.platforms_meta_transform({"min": 21, "max": 35, "aliases": {"M": 23}})
        )
        self.assertIn('set(NDK_MIN_PLATFORM_LEVEL "21")', cmake)
        self.assertIn('set(NDK_PLATFORM_ALIAS_M "android-23")', cmake)

    def test_assemble_ndk_layout_and_wrappers(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ndk_src = root / "ndk-src"
            (ndk_src / "build" / "core").mkdir(parents=True)
            (ndk_src / "build" / "cmake").mkdir(parents=True)
            (ndk_src / "meta").mkdir(parents=True)
            (ndk_src / "ndk").mkdir(parents=True)

            (ndk_src / "NOTICE").write_text("Apache-2.0\n", encoding="utf-8")
            (ndk_src / "build" / "core" / "default-build-commands.mk").write_text(
                "GLOBAL_LDFLAGS :=\n", encoding="utf-8"
            )
            (ndk_src / "ndk" / "config.py").write_text(
                "major = 29\nhotfix = 0\nbeta = 0\ncanary = False\n", encoding="utf-8"
            )
            (ndk_src / "meta" / "abis.json").write_text(
                json.dumps(
                    {
                        "arm64-v8a": {
                            "bitness": 64,
                            "default": True,
                            "deprecated": False,
                            "proc": "aarch64",
                            "arch": "arm64",
                            "triple": "aarch64-linux-android",
                            "llvm_triple": "aarch64-none-linux-android",
                        }
                    }
                ),
                encoding="utf-8",
            )
            (ndk_src / "meta" / "platforms.json").write_text(
                json.dumps({"min": 21, "max": 35, "aliases": {"M": 23}}),
                encoding="utf-8",
            )

            sysroot = root / "sysroot"
            for api, libs in (("21", ["libc.so", "libm.so"]), ("23", ["libc.so", "liblog.so", "libc++.so"])):
                d = sysroot / "usr" / "lib" / "aarch64-linux-android" / api
                d.mkdir(parents=True)
                for lib in libs:
                    (d / lib).write_bytes(b"stub")

            out_dir = root / "ndk-out"
            ndk_meta.assemble_ndk(
                ndk_src=ndk_src,
                sysroot=sysroot,
                install_dir=out_dir,
                runtime_sysroot="/usr/share/android-bionic-sysroot",
                runtime_ndk_root="/opt/android-ndk-system",
            )

            sys_libs = json.loads((out_dir / "meta" / "system_libs.json").read_text(encoding="utf-8"))
            self.assertEqual(sys_libs, {"libc.so": "21", "liblog.so": "23", "libm.so": "21"})
            self.assertIn(
                "-Wl,--pack-dyn-relocs=none",
                (out_dir / "build" / "core" / "default-build-commands.mk").read_text(encoding="utf-8"),
            )
            self.assertTrue((out_dir / "toolchains" / "llvm" / "prebuilt" / "linux-x86_64" / "bin" / "aarch64-linux-android23-clang").is_file())
            cargo_wrapper = (out_dir / "toolchains" / "rust" / "bin" / "cargo").read_text(encoding="utf-8")
            self.assertIn("RUSTC_BOOTSTRAP", cargo_wrapper)
            self.assertIn("aarch64-linux-android23-clang", cargo_wrapper)

    @unittest.skipUnless(
        shutil.which("clang") and shutil.which("llvm-objcopy") and shutil.which("llvm-readelf") and shutil.which("llvm-ar"),
        "Requires clang, llvm-objcopy, llvm-readelf, llvm-ar",
    )
    def test_bionic_export_crt_stamping_and_compiler_check(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            soong_out = root / "soong-out"
            triple_dir = soong_out / "soong" / "ndk" / "sysroot" / "usr" / "lib" / "aarch64-linux-android"
            (triple_dir / "23").mkdir(parents=True)
            (triple_dir / "current").mkdir(parents=True)
            (soong_out / "soong" / "ndk" / "NOTICE").write_text("Bionic NOTICE\n", encoding="utf-8")

            src_s = root / "crt.S"
            src_s.write_text(
                '.section .note.android.ident,"a",%note\n'
                ".balign 4\n"
                ".long 8, 4, 1\n"
                '.ascii "Android\\0"\n'
                ".long 36\n",
                encoding="utf-8",
            )
            crt_o = triple_dir / "current" / "crtbegin_static.o"
            subprocess.run(
                ["clang", "-target", "aarch64-linux-android21", "-c", str(src_s), "-o", str(crt_o)],
                check=True,
            )
            shutil.copy2(crt_o, triple_dir / "23" / "crtbegin_dynamic.o")

            dummy_c = root / "dummy.c"
            dummy_c.write_text("int dummy(void) { return 0; }\n", encoding="utf-8")
            dummy_o = root / "dummy.o"
            subprocess.run(
                ["clang", "-target", "aarch64-linux-android21", "-c", str(dummy_c), "-o", str(dummy_o)],
                check=True,
            )
            subprocess.run(["llvm-ar", "rcs", str(triple_dir / "libc.a"), str(dummy_o)], check=True)

            exported = root / "exported"
            manifest = bionic_export.export_sysroot(
                soong_out=soong_out,
                output_dir=exported,
                expected_compiler_prefix="clang version ",
            )
            self.assertIn("usr/lib/aarch64-linux-android/23/crtbegin_static.o", manifest["copied_crtbegin_static"])

            note_out = subprocess.run(
                [
                    "llvm-readelf",
                    "-n",
                    str(exported / "sysroot" / "usr" / "lib" / "aarch64-linux-android" / "23" / "crtbegin_static.o"),
                ],
                check=True,
                capture_output=True,
                text=True,
            ).stdout
            self.assertIn("17 00 00 00", note_out)

            with self.assertRaises(RuntimeError):
                bionic_export.export_sysroot(
                    soong_out=soong_out,
                    output_dir=root / "exported-fail",
                    expected_compiler_prefix="nonexistent-compiler ",
                )


if __name__ == "__main__":
    unittest.main()
