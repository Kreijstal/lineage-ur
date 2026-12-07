# Bionic NDK sysroot (`lineage-bionic-sysroot`)

Builds and packages an Android Bionic NDK sysroot (public headers, API 21–36
stub shared libraries, static `libc.a`/`libm.a`/`libdl.a`/`libz.a`/`libstdc++.a`,
and CRT objects) from the LineageOS 23.2 (`bp4a`) source tree using Arch Linux's
system `clang` (`LLVM_PREBUILTS_BASE` shim, zero Google compiler binaries).

## Build and install

```sh
# 1. Build (or reuse existing) Soong `m ndk` output using Arch clang 23
python3 lineage/bionic-sysroot/export.py \
  --source-root /path/to/lineage/source \
  --soong-out artifacts/bionic-soong-out \
  --output artifacts/bionic-sysroot-export \
  --build

# 2. Package and install via pacman
cd lineage/bionic-sysroot
BUILDDIR="$PWD/../../artifacts/arch-build" \
PKGDEST="$PWD/../../artifacts/arch-pkgs" \
makepkg -C -f
sudo pacman -U ../../artifacts/arch-pkgs/lineage-bionic-sysroot-*.pkg.tar.zst
```

## Details

- `export.py` copies `current/crtbegin_static.o` into each numeric API level
  directory (`21`–`36`) and stamps `.note.android.ident` via `llvm-objcopy` so
  each directory's `crtbegin_*.o` advertises its own API level instead of the
  platform SDK version (`36`).
- Every exported triple's `libc.a` and `crtbegin_static.o` is checked via
  `llvm-readelf -p .comment` against `--expected-compiler-prefix` (`clang version 23.`)
  to verify no prebuilt AOSP compiler artifacts leaked into the package.
- Installed to `/usr/share/android-bionic-sysroot/`.
