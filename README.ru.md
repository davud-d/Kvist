# Kvist

[English version](README.md) · [Документация](docs/README.ru.md) · [Список изменений](CHANGELOG.ru.md)

<p align="center">
  <a href="https://github.com/davud-d/Kvist"><img alt="GitHub repository" src="https://img.shields.io/badge/GitHub-Kvist-181717?style=for-the-badge&logo=github"></a>
  <a href="https://github.com/davud-d/Kvist/stargazers"><img alt="GitHub stars" src="https://img.shields.io/github/stars/davud-d/Kvist?style=for-the-badge&logo=github&color=yellow"></a>
  <a href="https://github.com/davud-d/Kvist/issues"><img alt="GitHub issues" src="https://img.shields.io/github/issues/davud-d/Kvist?style=for-the-badge&logo=github"></a>
  <a href="LICENSE"><img alt="MIT License" src="https://img.shields.io/github/license/davud-d/Kvist?style=for-the-badge&color=blue"></a>
</p>

<p align="center">
  <img alt="Python 3.11+" src="https://img.shields.io/badge/Python-3.11%2B-3776AB?style=flat-square&logo=python&logoColor=white">
  <img alt="Linux" src="https://img.shields.io/badge/Linux-supported-FCC624?style=flat-square&logo=linux&logoColor=black">
  <img alt="Windows" src="https://img.shields.io/badge/Windows-supported-0078D4?style=flat-square&logo=windows11&logoColor=white">
  <img alt="VS Code 1.106+" src="https://img.shields.io/badge/VS_Code-1.106%2B-007ACC?style=flat-square&logo=visualstudiocode&logoColor=white">
  <img alt="JetBrains 2025.3" src="https://img.shields.io/badge/JetBrains-2025.3-000000?style=flat-square&logo=jetbrains&logoColor=white">
</p>

Kvist — кодинг-помощница: она работает в папке твоего проекта с той моделью, которую выберешь ты. Ты описываешь
задачу обычными словами, она читает код, правит файлы, запускает команды и проверяет результат. Перед рискованными шагами
спрашивает, а любую правку файла можно отменить.

![Kvist рассказывает, какую таблицу олимпиады только что сделала, в терминальном интерфейсе Space](docs/media/kvist-space.png)

## Попробовать

Если есть Node.js, запусти в папке проекта:

```sh
npx --yes @davud-d/kvist
```

Kvist спросит провайдера и ключ, а потом задачу. Постоянная установка, Windows, пакеты и сборка из исходников описаны в
[первых шагах](docs/getting-started.ru.md).

## Чем отличается

- **Любая модель.** OpenAI, Anthropic, DeepSeek, OpenRouter, подписка ChatGPT Plus или Pro, ещё около 40 сервисов или твой
  сервер. Модели без tool calling тоже работают, так что подойдут и недорогие.
- **Откат.** Старый текст файла сохраняется до правки. `/diff` показывает изменения, `/revert` их отменяет.
- **Песочница.** В Linux команды идут без сети и без доступа к домашней папке, секретные файлы от них скрыты. Для выхода из
  песочницы нужно твоё согласие.
- **Чужие правки не пострадают.** Перед коммитом Kvist проверяет, чьи изменения в него попадут, и не прихватывает твои или
  параллельной сессии.
- **Прерывания не страшны.** После сбоя или остановки `/resume` продолжает с последней контрольной точки.
- **Нет телеметрии.** [Что уходит с твоей машины](docs/privacy.ru.md) перечисляет все адреса.

С версии 1.0 ядро и терминальные интерфейсы стабильны. Расширения редакторов, приложения для десктопа, телефона и веба,
Zed, голос и Kvist Cloud пока экспериментальные. Песочница и вопросы уменьшают риск, но не убирают его: читай diff,
прежде чем соглашаться.

## Где работает

| Интерфейс | Как открыть |
| --- | --- |
| Терминал | `kvist`; `/tui` переключает между несколькими видами |
| VS Code, JetBrains | экспериментально: расширения из установщика |
| Десктоп, браузер, Zed, голос | экспериментально: [Pixel](frontends/gui/tauri/README.ru.md), [kvist-web](frontends/web-local/README.ru.md), [Zed](frontends/zed/README.ru.md), [голос](frontends/voice/README.ru.md) |
| Телефон | окно в агента на твоём компьютере: [Android](frontends/android/README.ru.md), [iOS](frontends/ios/README.ru.md) |
| Сервер | [по ssh](docs/remote.ru.md): работа идёт и после отключения |

| Система | Поддержка |
| --- | --- |
| Linux | полная, с песочницей |
| Windows | поддерживается, без песочницы: команды не отрезаны от сети и твоих файлов |
| macOS | проверяется в CI на Apple Silicon, не все функции гарантированы, без песочницы |
| FreeBSD, OpenBSD, NetBSD | [экспериментально](docs/bsd.ru.md) |

## Куда дальше

- **Пользоваться:** [первые шаги](docs/getting-started.ru.md), [команды](docs/commands.ru.md),
  [настройки](docs/configuration.ru.md)
- **Расширять:** [плагин за пять минут](docs/PLUGINS-BEGINNERS.ru.md), [скиллы и MCP](docs/SKILLS.ru.md),
  [свой интерфейс](docs/UI_API.ru.md)
- **Разобраться:** [как устроена Kvist](docs/architecture.ru.md)
- **Менять:** [как участвовать](CONTRIBUTING.ru.md)
- **Сообщить о дыре:** [политика безопасности](SECURITY.ru.md), лично, а не через issue

Kvist разрабатывается с помощью Claude Code.

## Лицензия

Kvist распространяется под [MIT](LICENSE). [Kvist Cloud](cloud/README.ru.md), облачная версия из папки `cloud/`, — под
[AGPL-3.0-or-later](cloud/LICENSE).
