# Kvist

[Русская версия](README.ru.md) · [Documentation](docs/README.md) · [Changelog](CHANGELOG.md)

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

Kvist is a coding agent for your project folder that works with the model you choose. You describe a task in plain
words; it reads the code, edits files, runs commands and checks the result. It asks before risky steps, and every file
change can be undone.

![Kvist reporting on the olympiad scoreboard it has just built, in the Space terminal interface](docs/media/kvist-space.png)

## Try it

With Node.js installed, in your project folder:

```sh
npx --yes @davud-d/kvist
```

It asks for a provider and a key, then for a task. Installing for good, Windows, packages and building from source are in
[Getting started](docs/getting-started.md).

## What is different about it

- **Any model.** OpenAI, Anthropic, DeepSeek, OpenRouter, a ChatGPT Plus or Pro plan, about 40 more services, or your own
  server. Models without tool calling work too, so you can use inexpensive ones.
- **Undo.** The old text of a file is saved before it is changed. `/diff` shows the changes, `/revert` takes them back.
- **A sandbox.** On Linux commands run without network and without your home folder, and secret files are hidden from
  them. Leaving the sandbox needs your yes.
- **It respects other people's edits.** Before a commit Kvist checks whose changes it would take, so yours and those of a
  parallel session are not swept in.
- **It survives interruptions.** After a crash or a stop, `/resume` goes on from the last checkpoint.
- **No telemetry.** [What leaves your machine](docs/privacy.md) lists every address.

Since 1.0 the core and the terminal interfaces are stable. The editor extensions, the desktop, phone and web apps, Zed,
voice and Kvist Cloud are still experimental. The sandbox and the questions reduce the risk and do not remove it: read
the diff before you accept it.

## Where it runs

| Interface | How to open it |
| --- | --- |
| Terminal | `kvist`; `/tui` switches between several looks |
| VS Code, JetBrains | experimental: extensions from the installer |
| Desktop app, browser, Zed, voice | experimental: [Pixel](frontends/gui/tauri/README.md), [kvist-web](frontends/web-local/README.md), [Zed](frontends/zed/README.md), [voice](frontends/voice/README.md) |
| Phone | a window onto the agent on your computer: [Android](frontends/android/README.md), [iOS](frontends/ios/README.md) |
| A server | [over ssh](docs/remote.md): it keeps working when you disconnect |

| System | Support |
| --- | --- |
| Linux | full, with the sandbox |
| Windows | supported, without a sandbox: commands are not cut off from the network or your files |
| macOS | tested in CI on Apple Silicon, without a guarantee for every feature and without a sandbox |
| FreeBSD, OpenBSD, NetBSD | [experimental](docs/bsd.md) |

## Where to go next

- **Use it:** [getting started](docs/getting-started.md), [commands](docs/commands.md),
  [configuration](docs/configuration.md)
- **Extend it:** [a plugin in five minutes](docs/PLUGINS-BEGINNERS.md), [skills and MCP](docs/SKILLS.md),
  [your own interface](docs/UI_API.md)
- **Understand it:** [how Kvist works](docs/architecture.md)
- **Change it:** [contributing](CONTRIBUTING.md)
- **Report a hole:** [security policy](SECURITY.md), privately, not in an issue

Kvist is developed with Claude Code.

## License

Kvist is under the [MIT license](LICENSE). [Kvist Cloud](cloud/README.md), the hosted version in `cloud/`, is under
[AGPL-3.0-or-later](cloud/LICENSE).
