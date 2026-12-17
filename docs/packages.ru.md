# Пакеты Kvist CLI

Если есть Node.js и npm, запускай `npx --yes @davud-d/kvist` из папки проекта.
Глобальная установка, sudo и настройка PATH не нужны.

## Системные пакеты

[На kvist.site доступны подписанные репозитории APT, DNF и Pacman](https://kvist.site/packages/).
Проверь отпечаток ключа перед его добавлением в систему.

`6068 0A10 CA9C 2342 2DA5  3D65 3816 84D2 9043 0D4B`

После подключения репозитория используй `sudo apt install kvist`, `sudo dnf install kvist`
или `sudo pacman -Syu kvist-bin`. Для сборки через makepkg на странице есть архив PKGBUILD.

## Установка из файлов

В [релизах](https://github.com/davud-d/Kvist/releases) ищи тег `packages-…`
или скачай артефакт `cli-packages` из успешного запуска Release Binary на `main`.
Обычные пакеты и обновления собираются только из `main`. Для экспериментальной
сборки явно выбери отдельную ветку `experimental`.

Скачай **один** пакет и `SHA256SUMS` из того же релиза в пустую папку.
В Linux выполни `sha256sum --ignore-missing -c SHA256SUMS` и проверь, что
напротив выбранного файла стоит OK. Для Linux нужна glibc 2.35 или новее.
Для изоляции команд оболочки установи Bubblewrap.

| Менеджер | Метка в имени файла для x64 / ARM64 | Команда в папке загрузки |
| --- | --- | --- |
| APT | amd64 / arm64 | `sudo apt install ./kvist_*.deb` |
| DNF | x86_64 / aarch64 | `sudo dnf install ./kvist-*.rpm` |
| Zypper | x86_64 / aarch64 | `sudo zypper install ./kvist-*.rpm` |
| Pacman | x86_64 / aarch64 | `sudo pacman -U ./kvist-bin-*.pkg.tar.zst` |
| npm | linux-x64 / linux-arm64 | `npm install -g ./davud-d-kvist-linux-*.tgz` |

Для npm на macOS выбери `darwin-x64` или `darwin-arm64`, на Windows — `win32-x64`,
в Termux — `android-arm64`. Передай точный путь к файлу в `npm install -g`.
Маленький общий архив требует публикации платформенных пакетов в npm.
Архивы для конкретных платформ содержат исполняемый файл. Для запуска через npm нужен Node.js.

Проверь `kvist --version` и запусти `kvist` в проекте. Если в Linux запускается
старая копия, проверь `type -a kvist`. Для обновления установи новый файл тем же
способом. Локальные пакеты без подписи, репозитории они не добавляют.
Для удаления используй `sudo apt remove kvist`, `sudo dnf remove kvist`,
`sudo pacman -R kvist-bin` или `npm uninstall -g @davud-d/kvist-linux-x64`
с учётом своей платформы.

## Для сопровождающих

Release Binary нумерует пакеты по схеме `0.<номер запуска>.<попытка>`.
Сам Kvist выводит версию приложения. Чтобы получить постоянные ссылки, запусти
Release Binary вручную на main с флажком `package_release`. Сохраняй эти теги
и файлы без изменений. Сборка ничего не публикует в реестрах.

- **AUR** — распакуй `kvist-bin-aur.tar.gz` из версионного релиза, проверь
  `PKGBUILD`, `.SRCINFO` и `LICENSE`. Протестируй через `makepkg -si` от обычного
  пользователя Arch. Размести эти три файла в AUR под именем `kvist-bin`.
  После публикации станет доступна команда `yay -S kvist-bin`.
- **npm** — проверь права на пространство имён `@davud-d`. Опубликуй каждый
  из шести платформенных архивов через `npm publish ./filename.tgz --access public`,
  последним — маленький `davud-d-kvist-<версия>.tgz`. После публикации можно
  выполнить `npm install -g @davud-d/kvist` с включёнными необязательными зависимостями.

Для локальной сборки в Linux понадобятся инструменты из задания packages в Release Binary.
Положи шесть бинарников под релизными именами в `assets/`. В корне проекта
от обычного пользователя на x64 выполни команды с новой выходной папкой.

```sh
bash scripts/release/packages/build.sh 0.0.1 assets packages
bash scripts/release/packages/smoke.sh packages
```

Для выпуска на kvist.site обнови локальную ветку `main`. Для обоих входных
каталогов используй один доверенный архив `cli-packages` из `main` целиком,
включая SOURCE и SHA256SUMS. Проверка защищает от случайного смешения сборок,
но не подтверждает подлинность архива. Укажи каталог ключа в GNUPGHOME. Понадобятся
dpkg-scanpackages, rpmsign, createrepo_c, repo-add и GnuPG. Оба входных
каталога должны содержать SHA256SUMS. Сохраняй старые каталоги releases
при обновлении сайта, чтобы ссылки в PKGBUILD оставались рабочими.

```sh
bash scripts/release/packages/repositories.sh packages packages public-packages 60680A10CA9C23422DA53D65381684D290430D4B
```
