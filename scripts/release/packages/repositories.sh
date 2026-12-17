#!/usr/bin/env bash
# Build a fresh static tree. Keep the signing key outside the tree.
set -euo pipefail
scripts=$(realpath "$(dirname "$0")")
packages=$(realpath "$1")
assets=$(realpath "$2")
root=$(realpath -m "$3")
key=${4:?signing fingerprint required}
if [[ ! -f "$packages/SOURCE" ]]; then
    echo 'Missing SOURCE. Use cli-packages from main. Нужен архив cli-packages из main.' >&2
    exit 1
fi
read -r ref commit digest < "$packages/SOURCE"
if [[ $ref != refs/heads/main || ! $commit =~ ^[0-9a-f]{40}$ ]] ||
    [[ $digest != "$(sha256sum "$packages/SHA256SUMS" | cut -d' ' -f1)" ]] ||
    ! git -C "$scripts" merge-base --is-ancestor "$commit" refs/heads/main; then
    echo 'Expected verified main packages. Проверь пакеты и локальную ветку main.' >&2
    exit 1
fi
(
    cd "$packages"
    sha256sum -c SHA256SUMS
    for file in *.deb *.rpm *.pkg.tar.zst *.tgz kvist-bin-aur.tar.gz kvist-linux-*; do
        [[ -f $file ]]
        cut -c67- SHA256SUMS | sed 's|^\./||' | grep -Fx -- "$file" >/dev/null
    done
    for binary in kvist-linux-x64 kvist-linux-arm64; do
        cmp "$binary" "$assets/$binary"
    done
)
version=$(dpkg-deb -f "$packages"/*amd64.deb Version)
version=${version%-1}
[[ $version =~ ^[0-9]+\.[0-9]+\.[0-9]+$ && $key =~ ^[0-9A-F]{40}$ ]]
(cd "$assets" && sha256sum -c SHA256SUMS)

mkdir "$root"
cd "$root"
mkdir -p apt rpm "releases/$version"
gpg --armor --export "$key" > kvist.asc
gpg --export "$key" > kvist.gpg
sign() {
    gpg --batch -u "$key" --detach-sign "$1"
    gpgv --keyring "$root/kvist.gpg" "$1.sig" "$1"
}
cp "$packages"/*.deb apt/
(
    cd apt
    dpkg-scanpackages --multiversion . /dev/null > Packages
    gzip -n -c Packages > Packages.gz
    {
        printf 'Origin: Kvist\nLabel: Kvist\nArchitectures: amd64 arm64\nDate: %s\nSHA256:\n' "$(date -Ru)"
        for file in Packages Packages.gz; do
            printf ' %s %16s %s\n' "$(sha256sum "$file" | cut -d' ' -f1)" "$(stat -c %s "$file")" "$file"
        done
    } > Release
    gpg --batch -u "$key" --clearsign -o InRelease Release
    gpgv --keyring "$root/kvist.gpg" InRelease
)
cp "$packages"/*.rpm rpm/
rpmsign --define "_openpgp_sign_id $key" --define "_gpg_name $key" --addsign rpm/*.rpm
createrepo_c rpm
gpg --batch -u "$key" --armor --detach-sign rpm/repodata/repomd.xml
gpgv --keyring "$root/kvist.gpg" rpm/repodata/repomd.xml.asc rpm/repodata/repomd.xml
cat > kvist.repo <<'REPO'
[kvist]
name=Kvist
baseurl=https://kvist.site/packages/rpm/
enabled=1
gpgcheck=1
repo_gpgcheck=1
gpgkey=https://kvist.site/packages/kvist.asc
REPO

for arch in x86_64 aarch64; do
    (
        mkdir -p "arch/$arch"
        cd "arch/$arch"
        cp "$packages"/*-"$arch".pkg.tar.zst .
        for pkg in *.pkg.tar.zst; do sign "$pkg"; done
        repo-add kvist.db.tar.gz ./*.pkg.tar.zst
        sign kvist.db.tar.gz
        sign kvist.files.tar.gz
        ln -s kvist.db.tar.gz.sig kvist.db.sig
        ln -s kvist.files.tar.gz.sig kvist.files.sig
    )
done
(
    cd "releases/$version"
    cp "$packages"/kvist-linux-{x64,arm64} "$packages"/*.tgz .
    mkdir aur
    tar -xzf "$packages/kvist-bin-aur.tar.gz" -C aur
    # shellcheck disable=SC2016
    sed -i 's|^_base=.*|_base="https://kvist.site/packages/releases/$pkgver"|' aur/PKGBUILD
    (cd aur && makepkg --printsrcinfo > .SRCINFO)
    tar -czf kvist-bin-aur.tar.gz -C aur PKGBUILD .SRCINFO LICENSE
    sha256sum -- kvist-* *.tgz > SHA256SUMS
    sign SHA256SUMS
)
sed -e "s/@VERSION@/$version/g" -e "s/@FINGERPRINT@/$key/g" "$scripts/index.html" > index.html
