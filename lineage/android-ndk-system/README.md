# System-toolchain Android NDK (`android-ndk-system`)

Packages a zero-binary-blob Android NDK layout at `/opt/android-ndk-system`
(with `/opt/android-sdk/ndk/magisk -> /opt/android-ndk-system`) assembled from:

- AOSP `platform/ndk` build scripts and metadata (`ndk-r29-release`, commit `3bf85000c46cf214d551b7b810f71959cb647df8`)
- Arch Linux `clang`, `lld`, `llvm`, `make`, `python`, `rust`, `rust-src` (all sharing `libLLVM.so.23.1` for cross-language LTO)
- `lineage-bionic-sysroot` (`/usr/share/android-bionic-sysroot`)
- `android-compiler-rt-lineage` (`/usr/lib/clang/23/lib/linux/`)

`toolchains/rust/bin/{cargo,rustc}` wrap Arch's packaged `rust` with
`RUSTC_BOOTSTRAP=1` so Rust projects using `-Z build-std` and `-C linker-plugin-lto`
(such as Magisk) compile without `rustup` or Google/ONDK binary tarballs.

## Build and install

```sh
cd lineage/android-ndk-system
BUILDDIR="$PWD/../../artifacts/arch-build" \
PKGDEST="$PWD/../../artifacts/arch-pkgs" \
SRCDEST="$PWD/../../artifacts/arch-src" \
makepkg -C -f
sudo pacman -U ../../artifacts/arch-pkgs/android-ndk-system-*.pkg.tar.zst
```

## Example: building Magisk native binaries

```sh
MAGISK_SDK=/opt/android-sdk MAGISK_ANY_NDK=1 ./build.py -r native
```
