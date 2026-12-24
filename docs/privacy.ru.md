# Что уходит с твоей машины

[English version](privacy.md) · [Вся документация](README.ru.md)

Коротко: телеметрии нет. Код и запросы уходят только тому провайдеру модели, которого ты выберешь. Kvist
ещё сама проверяет обновления, цены и названия моделей, это можно выключить.

## Чего модель не видит

- `.env`, SSH-ключи, сертификаты и файлы с паролями (`id_rsa`, `*.pem`, `*.key`, `.npmrc`, `.aws/` и подобное):
  файловые действия их не читают и не меняют, в песочнице Linux они скрыты и от команд.
- Всё, что перечислено в `KVIST-IGNORE.md` в корне проекта ([как это работает](configuration.ru.md)).

Остальное, что Kvist прочитала для задачи, и вывод команд попадает в запрос к модели. Если проект нельзя показывать
выбранному провайдеру, возьми локальную модель или закрой файлы в `KVIST-IGNORE.md`.

Это защита от случайностей, а не гарантия: известные секреты вырезаются из логов по шаблонам, и редкий формат может
пройти. На Windows и в Linux без Bubblewrap команды не изолированы от сети и файлов, Kvist предупреждает об этом
при запуске.

## Что лежит на диске

| Где | Что |
| --- | --- |
| `<проект>/.kvist/` | сессии, журнал правок, логи, память о проекте |
| `~/.kvist/page.json`, `~/.kvist/pages/` | как ты любишь работать: во всех проектах и отдельным файлом для каждого из них. В каждом хранятся и последние 20 изменений вместе с убранными строками, чтобы `/memory undo` могла их вернуть |
| `~/.kvist/memory.db` | предпочтения, которые ты подтвердил |
| `~/.kvist/recall/` | указатель того, что писал ты и что отвечала Kvist, отдельный файл на каждый проект: по нему прошлый разговор всплывает сам. Делается на этом компьютере, без модели; удалённая сессия уходит из него при следующем сообщении |
| `~/.kvist/unheard.json` | одно-два сообщения, в которых Kvist не успела поискать такие слова, пока её не закрыли; прочитает и уберёт их следующий запуск с тем же провайдером, другому они не уйдут |
| `~/.kvist/config.json` | провайдер, ключи, настройки |
| `~/.kvist/plugins/` | скиллы, MCP-серверы и папки, где они хранят свои токены |

## Что она помнит о тебе

Только то, как ты хочешь, чтобы делалась работа, твоими же словами, и твой опыт, но только если от него
зависит, как тебе объяснять («Rust вижу впервые»). Ничего о твоей жизни, здоровье и привычках. Пока вы разговариваете,
небольшой запрос к тому же провайдеру, который тебе отвечает, ищет такие слова в сообщении, которое ты только что
напечатал. Файлы, в том числе приложенные, вывод команд и то, что писали другие агенты, она так не читает. Известные
ключи и пароли сначала закрываются, как и в остальных запросах. Каждая строка появляется на экране, `/memory page`
показывает их все, а `/memory undo` отменяет последнее изменение. Эти строки попадают в следующие запросы к
провайдеру, который выбран, и никогда не дают разрешений. `/memory pause` и `/memory processing off` выключают это
чтение.

`/memory meet` читает то, что ты писал другим агентам, в папках, которые ты отметишь. До отправки она называет
провайдера, число сообщений и примерный объём; строка сохраняется, только если ты с ней согласился.

## Как выключить фоновые запросы

`auto_update: false` в `~/.kvist/config.json` или `KVIST_AUTO_UPDATE=0` отключают проверку обновлений и загрузку
цен и названий моделей. Только названия отключает пункт «Model names online» в `/settings-api`
(`"api_settings": {"online_model_names": false}`): тогда Kvist показывает те, с которыми она вышла.

## Все адреса

Пути указаны относительно `kernel/`, чтобы это можно было проверить в коде.

| Что | Где | Адрес | Когда |
| --- | --- | --- | --- |
| Запросы к модели (твои промпты, куски файлов, вывод команд) | `llm/catalog.json`: `core_providers` (`default_base_url`), `freeflow` (`gemini_base_url`, `groq_base_url`); `llm/llm_clients.py`: `AnthropicCompatibleClient.__init__` (запасной адрес) | `openrouter.ai`, `api.anthropic.com`, `api.deepseek.com`, `generativelanguage.googleapis.com`, `api.groq.com` | Только выбранный провайдер |
| OpenAI | значение по умолчанию в SDK `openai` (`llm/llm_clients.py`: `resolve_openai_accessible_models`); нативная программа берёт его из `llm/catalog.json`: `core_providers.openai` | `api.openai.com/v1` | Только если OpenAI — выбранный провайдер |
| Остальные провайдеры | `llm/catalog.json`: `manual_providers`, `regional_base_urls` | полный список ниже | Только выбранный провайдер |
| Список моделей провайдера, проверка ключа OpenAI (нативная программа) | `session-rs/src/http.rs`, адреса из `llm/catalog.json` | `/models` того провайдера, о котором спросили | Только когда экран настроек или первого запуска показывает модели или сохраняет ключ OpenAI |
| Ваш собственный endpoint | `llm/custom_provider.py`: `normalize_base_url` | адрес, который ты указываешь | Только если он добавлен |
| Вход по подписке ChatGPT | `providers/chatgpt_endpoints.py`: `ISSUER`, `RESOURCE` | `auth.openai.com`, `api.openai.com/v1` | Только при входе по подписке ChatGPT |
| Проверка обновлений | `config/self_update.py`: `RELEASE_API` | `api.github.com` (простой GET списка релиза, в запросе ничего о тебе) | Вскоре после запуска, затем раз в 6 часов; `auto_update: false` или `KVIST_AUTO_UPDATE=0` отключают |
| Загрузка обновления | `config/self_update.py`: `DOWNLOAD_BASE` | `github.com/davud-d/Kvist/releases` | Когда эта проверка нашла новую сборку или по команде `/update`; отключается вместе с проверкой |
| Цены моделей | `llm/price_source.py`: `SOURCE_URL` | `raw.githubusercontent.com` (простой GET открытого файла цен LiteLLM, в запросе ничего о тебе); таблица хранится рядом с конфигурацией как `model-prices.json` | При запуске, когда сохранённая таблица старше суток; отключается вместе с проверкой обновлений |
| Названия моделей | `llm/model_name_source.py`: `SOURCE_URL` | `models.dev` (простой GET открытого каталога моделей, в запросе ничего о тебе, даже какими моделями ты пользуешься); названия хранятся рядом с конфигурацией как `model-names.json` | При запуске, в фоне, когда сохранённые названия старше суток; отключает «Model names online» в `/settings-api` или отключение проверки обновлений, файл тогда удаляется |
| Поиск в сети | `sandbox/executor.py`: `SafeExecutor._search_tavily`, `_search_brave`, `_search_exa`, `_search_gemini`, `_search_kvist_cloud` | `api.tavily.com`, `api.search.brave.com`, `api.exa.ai`, `generativelanguage.googleapis.com` (SearXNG: твой собственный адрес); на машине Kvist Cloud без твоего ключа — общий поиск облака (25 поисков в день и 190 в неделю на аккаунт) | Только выбранный вами движок, когда Kvist ищет в сети |
| Чтение веб-страниц | `sandbox/executor.py`: `SafeExecutor._authorize_fetch_host` | страницы, которые открывает агент | Когда агент открывает страницу. О домене, который не разрешён заранее, Kvist сначала спрашивает |
| Зависимости скиллов | `plugins/deps.py`: `PACKAGE_INDEX` | `pypi.org`, `files.pythonhosted.org` | При установке зависимостей скилла |
| Скилл Gmail | `plugins/service_connect.py`: `_google_token`, `google_login`, `_gmail` | `oauth2.googleapis.com`, `accounts.google.com`, `gmail.googleapis.com` | Только если подключён Gmail |
| Отзыв | `agent/feedback.py`: `ISSUES_URL`; `submit` (форма в браузере), `_create_with_gh` (`gh issue create`) | `github.com/davud-d/Kvist/issues` | Только после прочтения черновика и ответа на «Отправить отзыв?» |
| Подключения к сервисам, которые настраиваешь ты | `plugins/connections.py` | адрес `https://`, который ты указываешь | Только для скилла, которому выдано это подключение |
| Рисование картинок | `llm/catalog.json`: `image_models` | адрес выбранного провайдера (`anymodel`, `openai`, `xai`, `opencode-zen`, `opencode-go`) | Только если выбрана модель в `/image-model` |
| Дополнение кода в IDE | `llm/catalog.json`: `fim_endpoints` | `api.inceptionlabs.ai`, `api.deepseek.com` или адрес твоего провайдера | Только если в редакторе включено дополнение |

Остальные строки `http(s)://` в `kernel/` — ссылки в сообщениях, Kvist их не запрашивает.

Запросы к Anthropic и к твоему собственному endpoint с тем же протоколом несут два заголовка Kvist:
`x-kvist-agent` называет часть, которая спрашивает (`main`, `helper`, `title`, `classifier`, `btw` и другие), а
`x-kvist-session-id` — случайный id этого разговора. Ничего о тебе и о проекте в них нет.

## Адреса провайдеров

Запросы идут только выбранному провайдеру. Список взят из `llm/catalog.json`.

<details>
<summary>Провайдеры из реестра (43)</summary>

- OpenCode Go (`opencode-go`): `https://opencode.ai/inference/go/openai/v1`
- OpenCode Zen (`opencode-zen`): `https://opencode.ai/zen/v1`
- Qwen (DashScope) (`qwen`): `https://dashscope-intl.aliyuncs.com/compatible-mode/v1`
- Moonshot AI (Kimi) (`moonshot`): `https://api.moonshot.ai/v1`
- Kimi Code (`kimi`): `https://api.kimi.ai/coding/v1`
- Zhipu AI (BigModel) (`zhipu`): `https://open.bigmodel.cn/api/paas/v4`
- Z.ai (GLM) (`zai`): `https://api.z.ai/api/paas/v4`
- Xiaomi MiMo API (`xiaomi`): `https://api.xiaomimimo.com/v1`
- Xiaomi MiMo Token Plan (`xiaomi-tokenplan`): `https://token-plan-cn.xiaomimimo.com/v1`
- MiniMax (`minimax`): `https://api.minimax.io/v1`
- 01.AI (Yi) (`lingyiwanwu`): `https://api.lingyiwanwu.com/v1`
- StepFun (`stepfun`): `https://api.stepfun.com/v1`
- SiliconFlow (`siliconflow`): `https://api.siliconflow.com/v1`
- Baichuan AI (`baichuan`): `https://api.baichuan-ai.com/v1`
- Baidu Qianfan (ERNIE) (`qianfan`): `https://qianfan.baidubce.com/v2`
- Tencent Hunyuan (`hunyuan`): `https://api.hunyuan.cloud.tencent.com/v1`
- ModelScope (`modelscope`): `https://api-inference.modelscope.cn/v1`
- Mistral AI (`mistral`): `https://api.mistral.ai/v1`
- Groq (`groq`): `https://api.groq.com/openai/v1`
- Together AI (`together`): `https://api.together.xyz/v1`
- Fireworks AI (`fireworks`): `https://api.fireworks.ai/inference/v1`
- xAI (Grok) (`xai`): `https://api.x.ai/v1`
- Perplexity (`perplexity`): `https://api.perplexity.ai`
- Cerebras (`cerebras`): `https://api.cerebras.ai/v1`
- DeepInfra (`deepinfra`): `https://api.deepinfra.com/v1/openai`
- Novita AI (`novita`): `https://api.novita.ai/v3/openai`
- Vercel AI Gateway (`vercel`): `https://ai-gateway.vercel.sh/v1`
- Baseten (`baseten`): `https://inference.baseten.co/v1`
- AnyModel (`anymodel`): `https://anymodel.org/v1`
- Codex Relay (`codex-relay`): `https://codex-relay.codes/v1`
- SambaNova (`sambanova`): `https://api.sambanova.ai/v1`
- Nebius AI Studio (`nebius`): `https://api.studio.nebius.com/v1`
- Friendli AI (`friendli`): `https://api.friendli.ai/serverless/v1`
- Databricks Model Serving (`databricks`): адрес задаёшь ты
- Google AI Studio (Gemini) (`gemini`): `https://generativelanguage.googleapis.com/v1beta/openai/`
- Cohere (`cohere`): `https://api.cohere.com/compatibility/v1`
- AI21 Labs (Jamba) (`ai21`): `https://api.ai21.com/studio/v1`
- ByteDance Doubao (Volcengine Ark) (`doubao`): `https://ark.cn-beijing.volces.com/api/v3`
- GitHub Models (`github-models`): `https://models.github.ai/inference`
- iFlytek Spark (`iflytek-spark`): `https://spark-api-open.xf-yun.com/v1`
- Scaleway Generative APIs (`scaleway`): `https://api.scaleway.ai/v1`
- Inception (Mercury) (`inception`): `https://api.inceptionlabs.ai/v1`
- NVIDIA NIM (build.nvidia.com) (`nvidia`): `https://integrate.api.nvidia.com/v1`

Региональные адреса, которые Kvist пробует для того же провайдера:

- `qwen`: `https://dashscope-intl.aliyuncs.com/compatible-mode/v1`, `https://dashscope.aliyuncs.com/compatible-mode/v1`
- `moonshot`: `https://api.moonshot.ai/v1`, `https://api.moonshot.cn/v1`
- `kimi`: `https://api.kimi.ai/coding/v1`, `https://api.kimi.com/coding/v1`
- `minimax`: `https://api.minimax.io/v1`, `https://api.minimaxi.com/v1`
- `siliconflow`: `https://api.siliconflow.com/v1`, `https://api.siliconflow.cn/v1`
- `xiaomi-tokenplan`: `https://token-plan-cn.xiaomimimo.com/v1`, `https://token-plan-sgp.xiaomimimo.com/v1`, `https://token-plan-ams.xiaomimimo.com/v1`

</details>
