#!/usr/bin/env bash
# Builds and runs the Rattle tests of /btw. x86-64 Linux with AVX2 only, as Rattle itself.
#
# Anthropic publishes no built compiler, so an unofficial build is used. Rattle's bootstrap is reproducible: people
# who built the same commit from source got the same file (github.com/anthropics/rattle/issues/13), and only that
# file is accepted here. It runs without the network and sees only this build's folder.
set -euo pipefail

COMPILER_SHA256=f33002fbf311d44a0c1d4df229dbcbed5bdb06e401a992fb12f615fdc35747e0
RELEASE=https://github.com/mikamika06/rattleup/releases/download/rattle-3237c1496/rattle-x86_64-linux.tar.zst
home=${RATTLE_HOME:-$HOME/.local/share/rattle}
here=$(cd "$(dirname "$0")" && pwd)
# The dependencies are kvist-session's own, so its build folder serves both.
target=$(cd "$here/.." && pwd)/target
build=$target/rattle-tests
crates=core,os,access,heap,global,alloc,std

if [ ! -x "$home/bin/rattle" ]; then
  echo "No Rattle compiler in $home. To get one (0.9 GB, 3 GB unpacked):" >&2
  echo "  mkdir -p '$home' && curl -L '$RELEASE' | tar --zstd -x -C '$home' --strip-components=1 --exclude='*/checked.tar.gz'" >&2
  exit 2
fi
echo "$COMPILER_SHA256  $home/bin/rattle" | sha256sum --check --quiet

mkdir -p "$build"
cp "$here/src/main.rt" "$build/"

rattle() {
  local step=$1
  shift
  bwrap --ro-bind /usr /usr --symlink usr/lib /lib --symlink usr/lib64 /lib64 --symlink usr/bin /bin \
    --proc /proc --dev /dev --tmpfs /tmp --ro-bind "$home" /rattle --bind "$build" /build --chdir /build \
    --unshare-all --die-with-parent \
    /rattle/bin/rattle "$step" --library-crates "$crates" --crate-name btw_tests "$@"
}

library=/rattle/toolchain/root/bazel-out/k8-fastbuild/bin/library
interfaces=() exports=() objects=()
for crate in core access alloc os std; do
  interfaces+=(--interface "$library/$crate/$crate.rti" --codegen-interface "$library/$crate/$crate.rtc")
done
for crate in ${crates//,/ }; do
  exports+=("$library/$crate/$crate.rtg")
  objects+=("$library/$crate/$crate.rto")
done

rattle bodies --output tests.rtb --export-output tests.rtg "${interfaces[@]}" main.rt
rattle object --output tests.rto tests.rtb "${exports[@]}"
rattle imports --output imports.o "${objects[@]}" tests.rto
(cd "$here/image" && cargo rustc --quiet --release --target-dir "$target" -- -Lnative="$build")
cp "$target/release/btw-image" "$build/image"
# The regular expressions and the TLS library want more stack than C code usually does.
rattle link --unproved --foreign-stack 4194304 --output tests --image image "${objects[@]}" tests.rto
chmod +x "$build/tests"
# No config of the person who runs them: a key or an address must come from the tests alone.
env -i PATH=/usr/bin HOME="$build" KVIST_CONFIG_DIR="$build/config" "$build/tests"
