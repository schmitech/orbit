<div align="center">
  <a href="https://orbit.schmitech.ca/?utm_source=github&utm_medium=readme&utm_campaign=try_orbit&utm_content=logo">
    <img src="https://github.com/user-attachments/assets/565d48af-1dc5-49cb-a1d4-77f4e696662c" alt="ORBIT" width="160" />
  </a>

  # ORBIT

  <p><strong>English</strong> · <a href="README.zh-CN.md" lang="zh-CN">简体中文</a> · <a href="README.es.md" lang="es">Español</a> · <a href="README.fr.md" lang="fr">Français</a> · <a href="README.ja.md" lang="ja">日本語</a> · <a href="README.de.md" lang="de">Deutsch</a> · <a href="README.pt-BR.md" lang="pt-BR">Português (Brasil)</a> · <a href="README.ko.md" lang="ko">한국어</a></p>

  **Open Retrieval-Based Inference Toolkit**

  **Ask questions across your databases, documents, and APIs through one OpenAI-compatible endpoint.**
  Self-hosted AI gateway for RAG, agents, and natural-language data access. Works with local or hosted models.

  <p>
    <a href="#quick-start">Quick start</a>
    &nbsp;·&nbsp;
    <a href="#where-orbit-fits">Where it fits</a>
    &nbsp;·&nbsp;
    <a href="#more-demos">Demos</a>
    &nbsp;·&nbsp;
    <a href="docs/">Documentation</a>
  </p>
</div>

<p align="center">
  <a href="https://github.com/schmitech/orbit/stargazers"><img src="https://img.shields.io/github/stars/schmitech/orbit?style=social" alt="GitHub stars" /></a>
  <a href="https://github.com/schmitech/orbit/releases/latest"><img src="https://img.shields.io/github/v/release/schmitech/orbit?label=release" alt="Latest release" /></a>
  <a href="https://opensource.org/licenses/Apache-2.0"><img src="https://img.shields.io/badge/license-Apache--2.0-blue" alt="Apache 2.0 license" /></a>
  <a href="https://deepwiki.com/schmitech/orbit"><img src="https://img.shields.io/badge/Ask-DeepWiki-0077B5" alt="Ask DeepWiki about the ORBIT codebase" /></a>
</p>

<br/>

<p align="center">
  <strong>ORBIT control plane</strong>
  <br />
  <img width="700" alt="ORBIT admin panel in action: resource monitoring, API keys, users, audit logs, and MCP tools" src="https://github.com/user-attachments/assets/9d56a174-fbf1-4caa-887b-691c4f1b07a7" />
  <br />
  <sub>Production-ready from day one: monitoring, API keys, users, audit logs, and MCP tools in one admin UI, with no paid tier.</sub>
  <br />
</p>

<p align="center">
  ⭐ Like what you see? <strong><a href="https://github.com/schmitech/orbit">Star ORBIT on GitHub</a></strong>.<br />
  Your star helps other developers discover ORBIT and lets the maintainers know you value their work.
</p>

## More demos

<details>
<summary><strong>Watch data chat, documents, multi-model, MCP, and decision demos</strong></summary>

<br/>

<p align="center">
  <strong>Chat with your data</strong>
  <br />
  <img width="700" alt="ORBIT answering questions and analyzing data from connected sources" src="https://github.com/user-attachments/assets/1f6f7cdd-992f-4ba0-93f0-030cfc9fff65" />
  <br />
  <sub>Ask questions in plain language to explore your connected data, spot trends, and uncover insights.</sub>
  <br />
</p>

<br/>

<p align="center">
  <strong>Chat with your documents and images</strong>
  <br />
  <img width="700" alt="ORBIT multimodal agent answering questions about uploaded documents and images" src="https://github.com/user-attachments/assets/8526017b-756c-420d-b880-8ebe1a5dd33e" />
  <br />
  <sub>Upload files and ask questions in plain language to find answers in your documents and images.</sub>
  <br />
</p>

<br/>

<p align="center">
  <strong>Triangulate answers: discuss with many models at once.</strong>
  <br />
  <img width="700" alt="ORBIT querying multiple models and data sources at once, correlating results, and generating artifacts" src="https://github.com/user-attachments/assets/54c79988-e8ae-4990-824e-208d365d6bab" />
  <br />
  <sub>Discuss with many models at once, pull data from multiple sources at once, then correlate, mix, extract insights, and generate artifacts. This is <a href="docs/tutorial/customer-360-cross-adapter.md">Customer 360 cross-adapter composition</a> in action, with multiple model selection and skills.</sub>
  <br />
</p>

<br/>

<p align="center">
  <strong>Connect your agents to MCP tools</strong>
  <br />
  <img width="700" alt="MCP Tool Calling" src="https://github.com/user-attachments/assets/2e3ea9a0-d0fa-4592-a8fd-7a210fccfdc5" />
  <br />
  <sub>Configure MCP servers in one place, then call MCP tools from your ORBIT client.</sub>
  <br />
</p>

<br/>

<p align="center">
  <strong>Real-time AI-powered decisions</strong>
  <br />
  <img width="700" alt="Decision Car Simulation showing ORBIT-powered lane choices in an arcade driving game" src="https://github.com/user-attachments/assets/cc4d9839-263b-4632-b0a2-770b90121e57" />
  <br />
  <sub>Turn context into fast, structured decisions with probabilities for routing requests, triaging tickets, and moderating content.</sub>
  <br />
</p>

</details>

## Quick start

<!-- **[Try the ORBIT Sandbox →](https://orbit.schmitech.ca/)** The quickest way to see what ORBIT can do: explore interactive demos in your browser, with no installation or account required. -->

With Docker running, start ORBIT with a bundled local model. No API key needed:

```bash
docker pull schmitech/orbit-ollama:latest
docker run -d --name orbit \
  -p 127.0.0.1:5173:5173 -p 127.0.0.1:3000:3000 \
  -v orbit-data:/orbit/data \
  -v orbit-models:/orbit/models \
  schmitech/orbit-ollama:latest
```

The first start downloads the models, so give it a few minutes. Follow progress with `docker logs -f orbit`.

Then open [OrbitChat](http://localhost:5173) to chat or upload a document, or call ORBIT with the standard OpenAI SDK (`pip install openai`):

```python
from openai import OpenAI

client = OpenAI(
    base_url="http://localhost:3000/v1",
    api_key="default-key",
    # A session belongs to the API key that created it; use a new ID if you change keys
    default_headers={"X-Session-ID": "simple-chat-demo"},
)

response = client.chat.completions.create(
    model="simple-chat",
    messages=[{"role": "user", "content": "Say hello in one sentence"}],
)
print(response.choices[0].message.content)
```

Next, [connect your own data](docs/tutorial/connecting-your-own-data.md).

### More ways to run it

<details>
<summary><strong>Use llama.cpp, OpenAI, Gemini, OpenRouter, or Cohere with Docker</strong></summary>

Each prebuilt image bundles the ORBIT server, OrbitChat web UI, and document chat for PDFs, Word, Excel, images, and Markdown. Choose **one** flavor:

| Flavor | Image | What you need |
| :--- | :--- | :--- |
| **Ollama** | `schmitech/orbit-ollama:latest` | Local inference; no API key. Ollama is bundled. |
| **llama.cpp (CPU)** | `schmitech/orbit-llamacpp:latest` | Local inference; no API key. llama.cpp is bundled. |
| **llama.cpp (NVIDIA GPU)** | `orbit-llamacpp-cuda`, not published yet | [Build it yourself](docker/FLAVOR_IMAGES_PLAYBOOK.md#the-cuda-image). Needs an NVIDIA GPU and the NVIDIA Container Toolkit. |
| **OpenAI** | `schmitech/orbit-openai:latest` | `OPENAI_API_KEY` exported in your shell. |
| **Gemini** | `schmitech/orbit-gemini:latest` | `GOOGLE_API_KEY` exported in your shell. |
| **OpenRouter** | `schmitech/orbit-openrouter:latest` | `OPENROUTER_API_KEY` exported in your shell. Free models. |
| **Cohere** | `schmitech/orbit-cohere:latest` | `COHERE_API_KEY` exported in your shell. |

Only `:latest` is published, so that every pull includes the newest security fixes.

Cloud flavors read the API key from your shell. Replace the placeholder in the `export` line with your key, and keep `-e` followed by the variable **name**: `-e sk-...` does not work, and the container exits with `requires OPENAI_API_KEY to be set`. If that happens, run `docker rm -f orbit` before trying again.

**llama.cpp (CPU)**

```bash
docker pull schmitech/orbit-llamacpp:latest
docker run -d --name orbit \
  -p 127.0.0.1:5173:5173 -p 127.0.0.1:3000:3000 \
  -v orbit-data:/orbit/data \
  -v orbit-models:/orbit/models \
  schmitech/orbit-llamacpp:latest
```

The first start downloads about 4.2 GB of models: Gemma 4 E2B for chat and images, and `nomic-embed-text` for document search. To chat with another GGUF model, add `-e LLAMACPP_MODEL_URL=<url of the .gguf file>`, plus `-e LLAMACPP_MMPROJ_URL=<url>` for its vision file, or `-e LLAMACPP_MMPROJ_URL=` if it has none.

**OpenAI**

```bash
export OPENAI_API_KEY="your-api-key"
docker pull schmitech/orbit-openai:latest
docker run -d --name orbit \
  -p 127.0.0.1:5173:5173 -p 127.0.0.1:3000:3000 \
  -e OPENAI_API_KEY \
  -v orbit-data:/orbit/data \
  schmitech/orbit-openai:latest
```

**Gemini**

```bash
export GOOGLE_API_KEY="your-api-key"
docker pull schmitech/orbit-gemini:latest
docker run -d --name orbit \
  -p 127.0.0.1:5173:5173 -p 127.0.0.1:3000:3000 \
  -e GOOGLE_API_KEY \
  -v orbit-data:/orbit/data \
  schmitech/orbit-gemini:latest
```

**OpenRouter**

```bash
export OPENROUTER_API_KEY="your-api-key"
docker pull schmitech/orbit-openrouter:latest
docker run -d --name orbit \
  -p 127.0.0.1:5173:5173 -p 127.0.0.1:3000:3000 \
  -e OPENROUTER_API_KEY \
  -v orbit-data:/orbit/data \
  schmitech/orbit-openrouter:latest
```

**Cohere**

```bash
export COHERE_API_KEY="your-api-key"
docker pull schmitech/orbit-cohere:latest
docker run -d --name orbit \
  -p 127.0.0.1:5173:5173 -p 127.0.0.1:3000:3000 \
  -e COHERE_API_KEY \
  -v orbit-data:/orbit/data \
  schmitech/orbit-cohere:latest
```

If you already started another flavor, remove it first with `docker rm -f orbit`; your data stays in the `orbit-data` volume.

Once startup completes, open [OrbitChat](http://localhost:5173) to chat or upload a document. The API is available at [http://localhost:3000](http://localhost:3000), with the bundled `multimodal` API key for the document-chat adapter.

To sign in to the [admin dashboard](http://localhost:3000/admin), find the generated username and password in the container log with `docker logs orbit | grep -A3 "one-time admin password"`.

View startup progress with `docker logs -f orbit`. Data persists in `orbit-data`; the Ollama and llama.cpp flavors also store downloaded models in `orbit-models`.

See the [Docker guide](docker/README.md#flavor-images-recommended-pull-and-run) for more details.

</details>

<details>
<summary><strong>Sign in to the Docker admin dashboard</strong></summary>

To sign in to the [admin dashboard](http://localhost:3000/admin), grab the one-time generated admin password from the container log (it's not baked into the image):

```bash
docker logs orbit | grep -A3 "one-time admin password"
```

Look for:

```text
Generated a one-time admin password for this deployment (not stored anywhere else):
  username: admin
  password: <generated password>
```

Save it: removing the container deletes its log, while the admin account stays in the `orbit-data` volume.

</details>

<details>
<summary><strong>Run it locally without Docker</strong></summary>

**Prerequisites:** Python 3.12+, an internet connection for downloads, and [Ollama](https://ollama.com/) installed and running. If needed, run `ollama serve` in a separate terminal. On Windows, follow the [installation guide](install/windows.md).

```bash
curl -LO https://github.com/schmitech/orbit/releases/download/v2.5.5/orbit-2.5.5.tar.gz
tar -xzf orbit-2.5.5.tar.gz && cd orbit-2.5.5
./install/setup.sh --profile default

ollama pull gemma4:e2b
# Required for file/multimodal adapters:
ollama pull nomic-embed-text

./bin/orbit.sh start
./bin/orbit.sh status
```

Open the [admin dashboard](http://localhost:3000/admin) and sign in with `admin` / `ChangeMe!2026`.

### Send your first message

For a quick smoke test, the release seed includes `default-key` mapped to the
`simple-chat` adapter:

```bash
curl -X POST http://localhost:3000/v1/chat \
  -H 'Content-Type: application/json' \
  -H 'X-API-Key: default-key' \
  -H 'X-Session-ID: readme-smoke-test' \
  -d '{
    "messages": [
      {"role": "user", "content": "Say hello in one sentence"}
    ],
    "stream": false
  }'
```

Or use the OpenAI SDK (`pip install openai`):

```python
from openai import OpenAI

client = OpenAI(
    base_url="http://localhost:3000/v1",
    api_key="default-key",
    # A session belongs to the API key that created it; use a new ID if you change keys
    default_headers={"X-Session-ID": "simple-chat-demo"},
)

response = client.chat.completions.create(
    model="simple-chat",  # the ORBIT adapter name; each adapter can override the default AI model
    messages=[{"role": "user", "content": "Say hello in one sentence"}],
)
print(response.choices[0].message.content)
```

Continue with [your first chat](docs/tutorial/first-chat.md) to create an API key, or use the [Docker quick start](docker/README.md#flavor-images-recommended-pull-and-run) for containers.

</details>

<details>
<summary><strong>Configure models and data sources</strong></summary>

The default setup uses Ollama with the `gemma4-e2b-cpu` preset, which resolves to `gemma4:e2b`.

- **Server settings:** [`config/config.yaml`](config/config.yaml).
- **Providers:** Enable a provider in [`config/inference.yaml`](config/inference.yaml), set its credential in `.env`, and select it globally or per adapter.
- **Ollama presets:** [`config/ollama.yaml`](config/ollama.yaml).
- **Data and tools:** Configure adapters in [`config/adapters.yaml`](config/adapters.yaml) and [`config/adapters/`](config/adapters/). Start with the [adapter guide](docs/adapters/adapters.md) or [intent templates](examples/intent-templates/).

See [Before you start](docs/tutorial/before-you-start.md) for installation checks, file retrieval setup, and API-key management.

</details>

<details>
<summary><strong>Chat from a terminal or browser</strong></summary>

Use [orbit-cli](clients/orbit-cli/) from a terminal (Node.js 20+):

```bash
npm install -g @schmitech/orbit-cli@latest
orbit-chat --url http://localhost:3000 --key default-key
```

Or launch [OrbitChat](clients/orbitchat/) in your browser:

```bash
npm install -g orbitchat@latest

cat > orbitchat.yaml <<'EOF'
agentMode:
  mode: "single"
  defaultAdapterId: "simple-chat"
adapters:
  - id: "simple-chat"
EOF

ORBIT_ADAPTER_KEYS='{"simple-chat":"default-key"}' orbitchat --config orbitchat.yaml --open
```

OrbitChat opens at [http://localhost:5173](http://localhost:5173). See the [example configuration](clients/orbitchat/orbitchat.yaml.example) for more options.

</details>

## Why ORBIT

An AI gateway, retrieval engine, and agent host in one Apache 2.0 project, with no gated features.

| | What you get |
| :--- | :--- |
| **Your data, connected** | Query files, SQL, NoSQL, vector stores, and APIs through YAML-configured adapters, with hybrid retrieval and reranking. SQL and HTTP adapters can also handle follow-up questions. |
| **Your choice of models** | Use local or hosted models through one OpenAI-compatible API, with provider fallbacks. [Auto model selection](docs/adapters/auto-model-selection.md) can send simple requests to a cheaper or faster model and harder ones to a more capable one. |
| **Agents that take action** | Connect [MCP tools](docs/tutorial/mcp-tool-calling.md), including [servers that need an OAuth login](docs/adapters/mcp-agent.md), route requests to specialized skills, and coordinate agents through A2A or async messaging. |
| **Beyond text chat** | Process documents and images, build voice experiences, and generate images, audio, and video. |
| **Your own chat experience** | Build custom chat apps with the [TypeScript/JavaScript client](clients/node-api/), with streaming, file uploads, conversation history, autocomplete, and feedback. |
| **Real-time decisions** | Get structured choices, yes/no answers, and scores with probabilities for routing, triage, and moderation. |
| **Your infrastructure** | Self-host on-premises or in a private cloud, including air-gapped deployments with local models. |
| **Spending under watch** | Set daily, weekly, or monthly budgets, overall or per model, user, or API key, and get a [signed webhook alert](docs/token-usage-and-cost-tracking.md#cost-alerts) when spending passes a threshold. |
| **Security and operations built in** | SSO, role-based access, PII detection, moderation, quotas, audit logs, and cost estimates, plus an admin UI for day-to-day management. |

ORBIT stores its own data (users, API keys, prompts, chat history, audit logs) in one of three backends: **SQLite** (default), **PostgreSQL**, or **MongoDB**. Pick one with `internal_services.backend.type` in [`config/config.yaml`](config/config.yaml). See the [SQLite](docs/sqlite-schema.md) and [PostgreSQL](docs/postgres-schema.md) schema docs.

See [who ORBIT is for](docs/ORBIT_AUDIENCE_MATRIX.md) for organization types, needs, relevant features, and pilot ideas.

## What's new

**December 2026**

- [Cost budgets and alerts](docs/token-usage-and-cost-tracking.md#cost-alerts): set daily, weekly, or monthly budgets, overall or per provider, model, adapter, user, or API key, and get a signed webhook when spending passes a threshold.
- [Costs for one user](docs/token-usage-and-cost-tracking.md): filter the admin Costs tab by user to see their models, days, and totals.
- Opt-in [thinking effort per request](docs/adapters/adapter-configuration.md#client-selectable-thinking-effort), so clients can choose how much a model reasons, within the levels an admin allows.
- Security fixes for roles, sessions, 2FA, API keys, and adapters.
- MCP 2026-07-28 support for both ORBIT's MCP server and client, still compatible with older versions.

**November 2026**

- New [document chunking strategies](docs/roadmap/chunking/chunking-strategies.md): hierarchical, which adds the surrounding text to each match, and sentence-first, for long prose.
- [Laya decision models](docs/adapters/decision-models.md), which run inside ORBIT with no external service.

See the [changelog](CHANGELOG.md) for every release.

## Where ORBIT fits

ORBIT is a good fit if you want to:

- Query SQL and NoSQL databases, documents, and APIs in plain language from one endpoint
- Run on your own infrastructure, including air-gapped with local models
- Get SSO, role-based access, and audit logs without a paid tier

See the [capability matrix](docs/ORBIT_CAPABILITY_MATRIX.md) for the full feature list. Already using Open WebUI? [Connect it to ORBIT](docs/openwebui/openwebui-integration.md).

## Explore more

| I want to… | Start here |
| :--- | :--- |
| **Learn ORBIT** | [Tutorial](docs/tutorial.md) · [First chat](docs/tutorial/first-chat.md) · [HTTP APIs](docs/tutorial/http-apis.md) |
| **Connect private data** | [Files](docs/adapters/file-adapter-guide.md) · [Vector stores](docs/vector-stores/vector_store_integration_guide.md) · [SQL](docs/sql-retriever-architecture.md) · [Intent templates](examples/intent-templates/) · [Adapter system overview](docs/adapters/adapters.md) |
| **Build agents** | [MCP tools](docs/tutorial/mcp-tool-calling.md) · [Automatic skill routing](docs/tutorial/auto-skill-routing.md) · [A2A](docs/a2a-protocol.md) · [Adapter creation](docs/adapters/adapter-creation.md) |
| **Make real-time decisions** | [Decision models](docs/adapters/decision-models.md) · [Automatic model selection](docs/adapters/auto-model-selection.md) · [Triage Rush demo](examples/triage-rush-game/) · [Sentiment Pulse](examples/sentiment-pulse/) |
| **Run in production** | [Authentication](docs/authentication.md) · [Cost tracking](docs/token-usage-and-cost-tracking.md) · [Rate limiting](docs/rate-limiting-architecture.md) · [Fault tolerance](docs/fault-tolerance/fault-tolerance-architecture.md) |
| **Use a client** | [OrbitChat](clients/orbitchat/) · [Realtime Voice](clients/realtime-voice/) · [Node.js SDK](clients/node-api/) · [Python API example](examples/openai-compatible-api/chat_completions.py) |

To understand how ORBIT works, start with [Ask DeepWiki](https://deepwiki.com/schmitech/orbit). Try “How does a chat request get from the API to a retrieval adapter?” and ask follow-up questions about the code. For setup instructions and architecture guides, browse the [documentation index](docs/README.md).

## Contributing

Contributions are welcome: new retrievers and provider integrations, deployment guides, tests, fixes, and documentation. Read [CONTRIBUTING.md](CONTRIBUTING.md), then [open an issue](https://github.com/schmitech/orbit/issues) or [start a discussion](https://github.com/schmitech/orbit/discussions).

Maintained by [Remsy Schmilinsky](https://www.linkedin.com/in/remsy/).

## License

ORBIT is licensed under the [Apache License 2.0](LICENSE).
