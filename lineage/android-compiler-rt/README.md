# Android compiler-rt & libunwind (`android-compiler-rt-lineage`)

Builds LLVM `compiler-rt` builtins (`libclang_rt.builtins-{aarch64,arm}-android.a`)
and static `libunwind.a` (plus empty `libatomic.a` stubs matching upstream NDK)
from the upstream `llvm-project` source tarball using Arch Linux's system
`clang` against `lineage-bionic-sysroot`.

Installs directly into Arch Clang's standard resource directory
(`/usr/lib/clang/<major>/lib/linux/`), matching Arch's `wasi-compiler-rt`
convention so `clang --target=aarch64-linux-android<api> --sysroot=/usr/share/android-bionic-sysroot`
resolves builtins and unwind automatically.

## Build and install

```sh
cd lineage/android-compiler-rt
BUILDDIR="$PWD/../../artifacts/arch-build" \
PKGDEST="$PWD/../../artifacts/arch-pkgs" \
SRCDEST="$PWD/../../artifacts/llvm-src" \
makepkg -C -f
sudo pacman -U ../../artifacts/arch-pkgs/android-compiler-rt-lineage-*.pkg.tar.zst
```
