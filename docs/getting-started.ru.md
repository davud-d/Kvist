# Первые шаги

[English version](getting-started.md) · [Вся документация](README.ru.md)

От нуля до готовой задачи, которую ты умеешь откатить.

## 1. Поставь

Чтобы попробовать без установки, при наличии Node.js запусти в папке проекта:

```sh
npx --yes @davud-d/kvist
```

Чтобы оставить насовсем, возьми скрипт из релиза. Python и права администратора не нужны:

```bash
# Linux; macOS тоже работает, но не все функции гарантированы
curl -fsSL https://github.com/davud-d/Kvist/releases/download/latest-plugin-build/install.sh | bash
```

```powershell
# Windows
irm https://github.com/davud-d/Kvist/releases/download/latest-plugin-build/install.ps1 | iex
```

Откроется экран, где ты отмечаешь нужное: команду `kvist`, расширение VS Code, плагин JetBrains. Пока не нажата кнопка
«Установить», ничего не записывается.

<details>
<summary>Другие способы: один файл, Android, пакеты, исходники</summary>

**Один файл** (около 180 МБ, только терминальный интерфейс). В Termux на aarch64-телефоне `install.sh` сам возьмёт
нужную сборку.

```bash
curl -fsSL https://github.com/davud-d/Kvist/releases/download/latest-binary-build/install.sh | bash
```

В Windows: `irm https://github.com/davud-d/Kvist/releases/download/latest-binary-build/install.ps1 | iex`

**Пакеты** для npm, APT, DNF, Pacman и AUR: [packages.ru.md](packages.ru.md).

**Без терминала** (CI): `KVIST_INSTALL_PLAIN=1 bash install.sh` ставит набор по умолчанию.
Из файлов на диске: `bash install.sh --from <папка>`.

**Из исходников**, нужен Python 3.11 или новее:

```bash
git clone https://github.com/davud-d/Kvist
cd Kvist
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python scripts/installer/install.py   # по желанию: кладёт `kvist` в PATH
```

В Windows: `py -m venv .venv`, `.venv\Scripts\python.exe` и `scripts\installer\install.py`. Установка из исходников сама не
обновляется: после `git pull` запусти установщик ещё раз. Подробности: [README установщика](../scripts/installer/README.ru.md).

</details>

В Linux поставь ещё Bubblewrap (`bwrap`) из своего дистрибутива. Без него команды идут без песочницы, и Kvist чаще
спрашивает.

## 2. Подключи модель

```bash
cd /path/to/project
kvist
```

При первом запуске Kvist спросит провайдера и ключ. Подойдёт любой провайдер из списка; можно войти по подписке ChatGPT
Plus или Pro либо указать адрес локального сервера. Выбор сохраняется в `~/.kvist/config.json`, потом его меняют
`/provider`, `/change-api` и `/models`.

У каждого провайдера две модели: быстрая для простого и умная для сложного.

## 3. Дай задачу

Пиши обычными словами:

> Найди, почему падают тесты в tests/test_parser.py, и исправь.

Kvist прочитает код, изменит файлы, запустит тесты и расскажет, что вышло. По дороге она может спросить:

- **о команде**, если та рискованна или выходит из песочницы: ты видишь её целиком и причину вопроса;
- **о перезаписи файла**: ты видишь diff. `/mode` переключает между вопросами и правками без вопросов;
- **о плане**, если рискованно само направление задачи.

Два нажатия `Esc` ставят на паузу, `Ctrl+C` останавливает. Остановленная задача остаётся в сессии, её продолжит `/resume` или новое
сообщение.

## 4. Посмотри и откати

`/diff` показывает, что изменилось за сессию. `/revert` отменяет последний запрос или всё сразу. Он возвращает файлы, а не
последствия команд: удалённую базу или отправленный коммит он не вернёт.

Читай diff, прежде чем соглашаться. Kvist в бете, а модели ошибаются.

## 5. Расскажи о проекте

При первом запуске Kvist создаёт в проекте `KVIST.md`. Напиши там, как собирать и проверять проект и что в нём важно: этот
файл читается на каждом шаге. Kvist ведёт в нём и свои заметки. Чтобы закрыть от неё файлы, перечисли их в
`KVIST-IGNORE.md`.

## Если что-то не так

`/doctor` проверит установку, провайдера и ключи. Не помогло —
[заведи issue](https://github.com/davud-d/Kvist/issues) и приложи его вывод.

Дальше: [команды](commands.ru.md), [настройки](configuration.ru.md), [как это устроено](architecture.ru.md).
