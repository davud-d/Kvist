#!/usr/bin/env bash
# Run on Linux with the six smoke-tested release assets.
set -euo pipefail
scripts=$(realpath "$(dirname "$0")")
version=${1:?usage: build.sh VERSION ASSETS OUTPUT}
assets=$(realpath "$2")
output=$(realpath -m "$3")
[[ $version =~ ^(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)$ ]] || exit 2
mkdir "$output"
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
cd "$work"
cp "$scripts/../../../LICENSE" .
checksum() { sha256sum "$1" | cut -d' ' -f1; }
sed -e "s/@VERSION@/$version/" -e "s/@LICENSE@/$(checksum LICENSE)/" \
    -e "s/@X64@/$(checksum "$assets/kvist-linux-x64")/" \
    -e "s/@ARM64@/$(checksum "$assets/kvist-linux-arm64")/" "$scripts/PKGBUILD.in" > PKGBUILD
makepkg --printsrcinfo > .SRCINFO
tar czf "$output/kvist-bin-aur.tar.gz" PKGBUILD .SRCINFO LICENSE

build_linux() (
    cpu=$1 arch=$2 deb=$3
    binary="$assets/kvist-linux-$cpu"
    mkdir "$arch"
    cd "$arch"
    cp ../LICENSE ../PKGBUILD .
    cp "$binary" "kvist-$version-$cpu"
    # Older makepkg versions reset CARCH when they source the system configuration.
    printf 'source /etc/makepkg.conf\nCARCH=%s\nPKGEXT=.pkg.tar.zst\n' "$arch" > makepkg.conf
    PKGDEST="$output" makepkg --config "$PWD/makepkg.conf" --nodeps --nosign
    bsdtar -xOf "$output/kvist-bin-$version-1-$arch.pkg.tar.zst" usr/bin/kvist | cmp - "$binary"

    mkdir -p deb/DEBIAN
    install -Dm755 "$binary" deb/usr/bin/kvist
    install -Dm644 LICENSE deb/usr/share/doc/kvist/copyright
    cat > deb/DEBIAN/control <<CONTROL
Package: kvist
Version: $version-1
Architecture: $deb
Maintainer: Kvist <davud-d@users.noreply.github.com>
Depends: libc6 (>= 2.35), zlib1g
Recommends: bubblewrap
Description: Kvist terminal coding agent
Homepage: https://github.com/davud-d/Kvist
CONTROL
    dpkg-deb -Zgzip -z1 --root-owner-group --build deb "$output/"
    dpkg-deb -x "$output/kvist_${version}-1_$deb.deb" unpacked
    cmp unpacked/usr/bin/kvist "$binary"

    cp "$binary" kvist
    rpmbuild -bb --target "$arch" --define "_tmppath $PWD" --define "_topdir $PWD/rpm" --define "_sourcedir $PWD" \
        --define "build_version $version" --define '_binary_payload w1.gzdio' "$scripts/kvist.spec"
    rpm="kvist-$version-1.$arch.rpm"
    mv "rpm/RPMS/$arch/$rpm" "$output/"
    rpm2cpio "$output/$rpm" | cpio -i --to-stdout ./usr/bin/kvist | cmp - "$binary"
)
build_linux x64 x86_64 amd64
build_linux arm64 aarch64 arm64
node "$scripts/npm.cjs" "$version" "$assets" "$output"
(cd "$output" && sha256sum ./* > SHA256SUMS)
