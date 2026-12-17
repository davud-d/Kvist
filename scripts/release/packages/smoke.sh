#!/usr/bin/env bash
# Exercise the actual global npm shim and extracted system packages on the x64 runner.
set -euo pipefail
packages=$(realpath "$1")
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
cd "$work"
export KVIST_CONFIG_DIR="$work/config"
(cd "$packages" && sha256sum -c SHA256SUMS)
dpkg-deb -x "$packages"/*amd64.deb deb
mkdir rpm arch
(cd rpm && rpm2cpio "$packages"/*.x86_64.rpm | cpio -id)
bsdtar -xf "$packages"/*x86_64.pkg.tar.zst -C arch
npm install --global --prefix "$work/npm" --offline --ignore-scripts --no-audit --no-fund "$packages"/*linux-x64-*.tgz
for binary in deb/usr/bin/kvist rpm/usr/bin/kvist arch/usr/bin/kvist npm/bin/kvist; do
    "$binary" --version
    "$binary" --workspace "$work" --session-op status | python3 -c 'import json, sys; assert json.load(sys.stdin)["ok"]'
done
# Resolve the pinned optional package through the registry entry point, offline.
npm install --prefix "$work" --offline --ignore-scripts --no-audit --no-fund \
    "$packages"/davud-d-kvist-[0-9]*.tgz "$packages"/*linux-x64-*.tgz
node node_modules/@davud-d/kvist/cli.cjs --version
# Exercise the local npm shim with a system prefix and no registry access.
npm_config_prefix=/usr npm_config_cache="$work/cache" npx --offline --yes @davud-d/kvist --version
