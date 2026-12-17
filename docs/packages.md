# Kvist CLI packages

With Node.js and npm, run `npx --yes @davud-d/kvist` in your project directory.
Repeat it for each launch. No global installation, sudo or PATH changes are needed.

## System packages

[Signed APT, DNF and Pacman repositories are available on kvist.site](https://kvist.site/packages/).
Check the key fingerprint before importing it.

`6068 0A10 CA9C 2342 2DA5  3D65 3816 84D2 9043 0D4B`

After adding the repository, use `sudo apt install kvist`, `sudo dnf install kvist`
or `sudo pacman -Syu kvist-bin`. The page also links the PKGBUILD archive for makepkg.

## Install from local files

Look for a `packages-…` tag in [Releases](https://github.com/davud-d/Kvist/releases)
or use the `cli-packages` artifact of a successful Release Binary run on `main`.
Only `main` supplies stable packages and updates. For experimental builds
explicitly select the separate `experimental` branch.

Download **one** package and its release's `SHA256SUMS` into an empty directory.
On Linux run `sha256sum --ignore-missing -c SHA256SUMS` and check that the file
you chose says OK. Linux needs glibc 2.35 or newer. Install Bubblewrap for shell isolation.

| Manager | x64 / ARM64 filename marker | Command in the download directory |
| --- | --- | --- |
| APT | amd64 / arm64 | `sudo apt install ./kvist_*.deb` |
| DNF | x86_64 / aarch64 | `sudo dnf install ./kvist-*.rpm` |
| Zypper | x86_64 / aarch64 | `sudo zypper install ./kvist-*.rpm` |
| Pacman | x86_64 / aarch64 | `sudo pacman -U ./kvist-bin-*.pkg.tar.zst` |
| npm | linux-x64 / linux-arm64 | `npm install -g ./davud-d-kvist-linux-*.tgz` |

For npm on macOS choose `darwin-x64` or `darwin-arm64`, on Windows `win32-x64`,
on Termux `android-arm64`. Pass the exact local path to `npm install -g`.
The small platform-independent archive needs the platform packages on npm.
The platform archives include the executable and need Node.js for the launcher.

Run `kvist --version` and start `kvist` in your project. Check `type -a kvist`
on Linux if an older installation takes precedence. For updates install a newer
file the same way. These unsigned local packages do not add repositories.
Remove with `sudo apt remove kvist`, `sudo dnf remove kvist`, `sudo pacman -R kvist-bin`
or `npm uninstall -g @davud-d/kvist-linux-x64` (adjust the platform).

## For maintainers

Release Binary builds packages numbered `0.<run number>.<attempt>` independently
of the application version printed by Kvist. To create permanent download URLs,
run it manually on main with `package_release` enabled. Keep these tags and assets
unchanged. The workflow does not publish to registries.

- **AUR** — extract `kvist-bin-aur.tar.gz` from the versioned release, review
  `PKGBUILD`, `.SRCINFO` and `LICENSE`, and test with `makepkg -si` as a regular
  user on Arch. Submit those three files to AUR under `kvist-bin`. Once listed,
  users can run `yay -S kvist-bin`.
- **npm** — verify ownership of the `@davud-d` scope. Publish each of the six
  platform archives with `npm publish ./filename.tgz --access public`, then
  the small `davud-d-kvist-<version>.tgz` last. After publication users can run
  `npm install -g @davud-d/kvist` with optional dependencies enabled.

To reproduce on Linux, use the tools in the workflow's packages job. Place the
six binaries under their release names in `assets/`, then run from the checkout
with a new output directory as a regular x64 user.

```sh
bash scripts/release/packages/build.sh 0.0.1 assets packages
bash scripts/release/packages/smoke.sh packages
```

To prepare kvist.site, use the complete trusted `cli-packages` artifact from
`main` as both inputs (including SOURCE and SHA256SUMS). Update your local
`main` first. The source check prevents accidental mixing of builds and
does not authenticate the artifact. Set GNUPGHOME to the signing key directory. Install
dpkg-scanpackages, rpmsign, createrepo_c, repo-add and GnuPG. Both input
directories need SHA256SUMS. Preserve earlier releases directories on deployment
so existing PKGBUILD links keep working.

```sh
bash scripts/release/packages/repositories.sh packages packages public-packages 60680A10CA9C23422DA53D65381684D290430D4B
```
