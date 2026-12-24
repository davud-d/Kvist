# What leaves your machine

[Русская версия](privacy.ru.md) · [All documentation](README.md)

In short: there is no telemetry. Your code and prompts go only to the model provider you choose. Kvist also checks
for updates, model prices and model names by itself, and you can turn that off.

## What the model does not see

- `.env`, SSH keys, certificates and credential files (`id_rsa`, `*.pem`, `*.key`, `.npmrc`, `.aws/` and the like):
  the file tools never read or change them, and in the Linux sandbox commands cannot see them either.
- Everything listed in `KVIST-IGNORE.md` in the project root ([how it works](configuration.md)).

Whatever else Kvist read for the task, and the output of commands, goes into the request to the model. If a project
must not be shown to your provider, use a local model or close the files in `KVIST-IGNORE.md`.

This protects against accidents and is not a guarantee: known secrets are cut out of logs by pattern, so an unusual
format can slip through. On Windows and on Linux without Bubblewrap commands are not isolated from the network or
from your files; Kvist says so at start.

## What is kept on disk

| Where | What |
| --- | --- |
| `<project>/.kvist/` | sessions, the change journal, logs, memory about the project |
| `~/.kvist/page.json`, `~/.kvist/pages/` | how you like to work: in every project, and a file for each project of its own. Each also keeps its last 20 changes, removed lines included, so that `/memory undo` can bring one back |
| `~/.kvist/memory.db` | preferences you confirmed |
| `~/.kvist/recall/` | an index of what you wrote and what Kvist answered, a file for each project, so that an earlier conversation comes back by itself. It is made on this computer without a model; a deleted session leaves it when the next message is written |
| `~/.kvist/unheard.json` | a message or two that Kvist had no time to read for such words before it closed; the next start with the same provider reads and removes them, no other provider gets them |
| `~/.kvist/config.json` | provider, keys, settings |
| `~/.kvist/plugins/` | skills, MCP servers and the folders where they keep their own tokens |

## What she remembers about you

Only how you want the work done, in your own words, and your experience as far as it changes how to explain things to
you ("new to Rust"). Nothing about your life, health or habits. While you talk, a small request to
the same provider that is answering you looks for such words in the message you just typed, never in files, attached
ones included, in command output or in what other agents wrote. Known keys and passwords are masked first, as in every
other request. Every line shows up on the screen, `/memory page` lists them all and `/memory undo` takes the last
change back. The lines go into later requests to the provider in use, and they never grant a permission.
`/memory pause` and `/memory processing off` stop the listening.

`/memory meet` reads what you typed to other coding agents, in the folders you tick. Before anything is sent it says
to which provider, how many messages and about how much text; a line is kept only when you agree to it.

## Turning the background requests off

`auto_update: false` in `~/.kvist/config.json` or `KVIST_AUTO_UPDATE=0` stops the update check and the download of model
prices and names. The names alone are turned off by "Model names online" in `/settings-api`
(`"api_settings": {"online_model_names": false}`): Kvist then shows the names it came with.

## Every address

Paths are relative to `kernel/`, so you can check this against the code.

| What | Where | Address | When |
| --- | --- | --- | --- |
| Model requests (your prompts, file excerpts, command output) | `llm/catalog.json`: `core_providers` (`default_base_url`), `freeflow` (`gemini_base_url`, `groq_base_url`); `llm/llm_clients.py`: `AnthropicCompatibleClient.__init__` (fallback) | `openrouter.ai`, `api.anthropic.com`, `api.deepseek.com`, `generativelanguage.googleapis.com`, `api.groq.com` | Only the provider you selected |
| OpenAI | the `openai` SDK default (`llm/llm_clients.py`: `resolve_openai_accessible_models`); the native program reads it from `llm/catalog.json`: `core_providers.openai` | `api.openai.com/v1` | Only if OpenAI is your provider |
| Other providers | `llm/catalog.json`: `manual_providers`, `regional_base_urls` | full list below | Only the provider you selected |
| A provider's model list, an OpenAI key check (native program) | `session-rs/src/http.rs`, addresses from `llm/catalog.json` | the `/models` of the provider asked about | Only when a settings or first-run screen lists models or saves an OpenAI key |
| Your own endpoint | `llm/custom_provider.py`: `normalize_base_url` | the address you typed | Only if you added one |
| ChatGPT plan sign-in | `providers/chatgpt_endpoints.py`: `ISSUER`, `RESOURCE` | `auth.openai.com`, `api.openai.com/v1` | Only if you sign in with a ChatGPT plan |
| Update check | `config/self_update.py`: `RELEASE_API` | `api.github.com` (a plain GET of the release list, nothing about you in the body) | Shortly after start, then every 6 hours; `auto_update: false` or `KVIST_AUTO_UPDATE=0` turns it off |
| Update download | `config/self_update.py`: `DOWNLOAD_BASE` | `github.com/davud-d/Kvist/releases` | When that check finds a new build, or when you type `/update`; off with the check |
| Model prices | `llm/price_source.py`: `SOURCE_URL` | `raw.githubusercontent.com` (a plain GET of LiteLLM's public price file, nothing about you in it); the table is kept beside your config as `model-prices.json` | At start, when the kept table is older than a day; off with the update check |
| Model names | `llm/model_name_source.py`: `SOURCE_URL` | `models.dev` (a plain GET of its public model catalog, nothing about you in it, not even which models you use); the names are kept beside your config as `model-names.json` | At start, in the background, when the kept names are older than a day; off with "Model names online" in `/settings-api` or with the update check, and the file is then removed |
| Web search | `sandbox/executor.py`: `SafeExecutor._search_tavily`, `_search_brave`, `_search_exa`, `_search_gemini`, `_search_kvist_cloud` | `api.tavily.com`, `api.search.brave.com`, `api.exa.ai`, `generativelanguage.googleapis.com` (SearXNG: your own address); on a Kvist Cloud machine with no key of your own, the cloud's shared search (25 searches a day, 190 a week per account) | Only the engine you chose, when the agent searches the web |
| Reading web pages | `sandbox/executor.py`: `SafeExecutor._authorize_fetch_host` | the pages the agent opens | When the agent opens a page. For a domain that is not allowed yet, Kvist asks first |
| Skill dependencies | `plugins/deps.py`: `PACKAGE_INDEX` | `pypi.org`, `files.pythonhosted.org` | When you install a skill's dependencies |
| Gmail skill | `plugins/service_connect.py`: `_google_token`, `google_login`, `_gmail` | `oauth2.googleapis.com`, `accounts.google.com`, `gmail.googleapis.com` | Only if you connect Gmail |
| Feedback | `agent/feedback.py`: `ISSUES_URL`; `submit` (browser form), `_create_with_gh` (`gh issue create`) | `github.com/davud-d/Kvist/issues` | Only after you read the draft and answer "Send this feedback?" |
| Service connections you configured | `plugins/connections.py` | the `https://` address you gave | Only for a skill you granted that connection |
| Drawing pictures | `llm/catalog.json`: `image_models` | the address of the chosen provider (`anymodel`, `openai`, `xai`, `opencode-zen`, `opencode-go`) | Only if you chose a model in `/image-model` |
| Code completion in the IDE | `llm/catalog.json`: `fim_endpoints` | `api.inceptionlabs.ai`, `api.deepseek.com`, or your provider's address | Only if completion is on in the editor |

The other `http(s)://` strings in `kernel/` are links printed in messages; Kvist never requests them.

Requests to Anthropic, and to your own endpoint that speaks its protocol, carry two headers of Kvist's:
`x-kvist-agent` names the part that asks (`main`, `helper`, `title`, `classifier`, `btw`, ...) and
`x-kvist-session-id` is a random id of that conversation. Nothing about you or the project is in them.

## Provider addresses

Requests go only to the provider you selected. The list comes from `llm/catalog.json`.

<details>
<summary>Providers in the registry (43)</summary>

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
- Databricks Model Serving (`databricks`): you give the address
- Google AI Studio (Gemini) (`gemini`): `https://generativelanguage.googleapis.com/v1beta/openai/`
- Cohere (`cohere`): `https://api.cohere.com/compatibility/v1`
- AI21 Labs (Jamba) (`ai21`): `https://api.ai21.com/studio/v1`
- ByteDance Doubao (Volcengine Ark) (`doubao`): `https://ark.cn-beijing.volces.com/api/v3`
- GitHub Models (`github-models`): `https://models.github.ai/inference`
- iFlytek Spark (`iflytek-spark`): `https://spark-api-open.xf-yun.com/v1`
- Scaleway Generative APIs (`scaleway`): `https://api.scaleway.ai/v1`
- Inception (Mercury) (`inception`): `https://api.inceptionlabs.ai/v1`
- NVIDIA NIM (build.nvidia.com) (`nvidia`): `https://integrate.api.nvidia.com/v1`

Regional addresses Kvist tries for the same provider:

- `qwen`: `https://dashscope-intl.aliyuncs.com/compatible-mode/v1`, `https://dashscope.aliyuncs.com/compatible-mode/v1`
- `moonshot`: `https://api.moonshot.ai/v1`, `https://api.moonshot.cn/v1`
- `kimi`: `https://api.kimi.ai/coding/v1`, `https://api.kimi.com/coding/v1`
- `minimax`: `https://api.minimax.io/v1`, `https://api.minimaxi.com/v1`
- `siliconflow`: `https://api.siliconflow.com/v1`, `https://api.siliconflow.cn/v1`
- `xiaomi-tokenplan`: `https://token-plan-cn.xiaomimimo.com/v1`, `https://token-plan-sgp.xiaomimimo.com/v1`, `https://token-plan-ams.xiaomimimo.com/v1`

</details>
