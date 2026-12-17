# PyInstaller appends the runtime to the ELF. Never strip it.
%global __os_install_post %{nil}
%global debug_package %{nil}
%global _build_id_links none
Name: kvist
Version: %{build_version}
Release: 1
Summary: Terminal coding agent
License: MIT
URL: https://github.com/davud-d/Kvist
Requires: glibc >= 2.35
Recommends: bubblewrap

%description
Kvist runs inside a project directory and asks for approval before risky changes.

%install
install -Dm755 "%{_sourcedir}/kvist" "%{buildroot}/usr/bin/kvist"
install -Dm644 "%{_sourcedir}/LICENSE" "%{buildroot}/usr/share/licenses/kvist/LICENSE"

%files
/usr/bin/kvist
%license /usr/share/licenses/kvist/LICENSE
