# Cool Retro Term mouse hover

Space already requests xterm any-event mouse tracking (`DECSET 1003`). Cool Retro
Term 2.0.0-beta2 forwards presses and drags, but its QML mouse area doesn't
listen for hover, and QMLTermWidget drops movement with no buttons held. Space
cannot recover pointer coordinates from the terminal when it gets no report.

Apply both patches to the emulator's sources, not to Space. The first enables
hover in Cool Retro Term's mouse area while an application has mouse reporting
on, using the same CRT distortion correction as clicks. The second lets the
terminal widget report that movement in mode 1003. Mode 1002 still reports
only drags and button events; mode 1000 still reports only button events.

From a Cool Retro Term `2.0.0-beta2` checkout (with the [upstream build dependencies](https://github.com/Swordfish90/cool-retro-term/tree/2.0.0-beta2#build-instructions-linux)):

```sh
patches=/absolute/path/to/Kvist/frontends/tui/space/compat
git submodule update --init qmltermwidget KDSingleApplication
git apply "$patches/cool-retro-term-hover.patch"
git -C qmltermwidget apply "$patches/qmltermwidget-hover.patch"
qmake6
make -j4
```

This builds a local copy without replacing system packages. Once you've saved
what's open and closed the running Cool Retro Term windows, launch the local
copy from its source directory:

```sh
QML_IMPORT_PATH="$PWD/qmltermwidget" ./cool-retro-term -e kvist --frontend space
```

Open the input menu with a right click and move across its enabled entries
without pressing a button. The grey highlight should follow the pointer; a
left click should still choose the item at the click position. With the stock
emulator, the highlight only updates on events it reports (e.g. clicks).
