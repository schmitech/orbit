<div align="center">
  <a href="https://orbit.schmitech.ca/?utm_source=github&utm_medium=readme&utm_campaign=try_orbit&utm_content=logo">
    <img src="https://github.com/user-attachments/assets/565d48af-1dc5-49cb-a1d4-77f4e696662c" alt="ORBIT" width="160" />
  </a>

  # ORBIT

  <p><a href="README.md" lang="en">English</a> · <strong>简体中文</strong> · <a href="README.es.md" lang="es">Español</a> · <a href="README.fr.md" lang="fr">Français</a> · <a href="README.ja.md" lang="ja">日本語</a> · <a href="README.de.md" lang="de">Deutsch</a> · <a href="README.pt-BR.md" lang="pt-BR">Português (Brasil)</a> · <a href="README.ko.md" lang="ko">한국어</a></p>

  **Open Retrieval-Based Inference Toolkit**

  **通过一个兼容 OpenAI 的 API 端点，用自然语言查询数据库、文档和 API。**
  ORBIT 是一个可自托管的开源 AI 网关，支持检索增强生成（RAG）、智能体和自然语言数据查询，可搭配本地或云端大模型使用。

  <p>
    <a href="#快速开始">快速开始</a>
    &nbsp;·&nbsp;
    <a href="#适用场景">适用场景</a>
    &nbsp;·&nbsp;
    <a href="#更多演示">更多演示</a>
    &nbsp;·&nbsp;
    <a href="docs/">英文文档</a>
  </p>
</div>

<p align="center">
  <a href="https://github.com/schmitech/orbit/stargazers"><img src="https://img.shields.io/github/stars/schmitech/orbit?style=social" alt="GitHub 星标数" /></a>
  <a href="https://github.com/schmitech/orbit/releases/latest"><img src="https://img.shields.io/github/v/release/schmitech/orbit?label=release" alt="最新版本" /></a>
  <a href="https://opensource.org/licenses/Apache-2.0"><img src="https://img.shields.io/badge/license-Apache--2.0-blue" alt="Apache 2.0 许可证" /></a>
  <a href="https://deepwiki.com/schmitech/orbit"><img src="https://img.shields.io/badge/Ask-DeepWiki-0077B5" alt="向 DeepWiki 咨询 ORBIT 源码" /></a>
</p>

<br/>

<p align="center">
  <strong>ORBIT 管理控制台</strong>
  <br />
  <img width="700" alt="ORBIT 管理界面中的资源监控、API 密钥、用户、审计日志和 MCP 工具" src="https://github.com/user-attachments/assets/9d56a174-fbf1-4caa-887b-691c4f1b07a7" />
  <br />
  <sub>一个界面即可管理资源监控、API 密钥、用户、审计日志和 MCP 工具。所有功能均免费开放，可直接用于生产环境。</sub>
  <br />
</p>

<p align="center">
  ⭐ 如果 ORBIT 对你有帮助，欢迎<strong><a href="https://github.com/schmitech/orbit">在 GitHub 上给 ORBIT 点个 Star</a></strong>。<br />
  你的支持能让更多开发者发现 ORBIT，也能让维护者知道他们的工作对你有价值。
</p>

## 更多演示

<details>
<summary><strong>观看数据问答、文档问答、多模型协作、MCP 工具调用和决策演示</strong></summary>

<br/>

<p align="center">
  <strong>与数据对话</strong>
  <br />
  <img width="700" alt="ORBIT 根据已连接的数据源回答问题并分析数据" src="https://github.com/user-attachments/assets/1f6f7cdd-992f-4ba0-93f0-030cfc9fff65" />
  <br />
  <sub>用自然语言提问，探索已接入的数据，发现趋势和有价值的信息。</sub>
  <br />
</p>

<br/>

<p align="center">
  <strong>针对文档和图片提问</strong>
  <br />
  <img width="700" alt="ORBIT 多模态智能体解答有关上传文档和图片的问题" src="https://github.com/user-attachments/assets/8526017b-756c-420d-b880-8ebe1a5dd33e" />
  <br />
  <sub>上传文件后，用日常语言提问，就能从文档和图片中找到答案。</sub>
  <br />
</p>

<br/>

<p align="center">
  <strong>同时向多个模型提问，交叉验证答案</strong>
  <br />
  <img width="700" alt="ORBIT 同时查询多个模型和数据源，关联结果并生成内容" src="https://github.com/user-attachments/assets/54c79988-e8ae-4990-824e-208d365d6bab" />
  <br />
  <sub>同时与多个模型对话，从多个来源获取数据，再关联和整合结果，提炼要点并生成内容。此演示结合多模型选择和技能，展示了如何<a href="docs/tutorial/customer-360-cross-adapter.md">跨适配器整合客户信息，构建客户全景视图（Customer 360）</a>。</sub>
  <br />
</p>

<br/>

<p align="center">
  <strong>让智能体调用 MCP 工具</strong>
  <br />
  <img width="700" alt="通过 ORBIT 调用 MCP 工具" src="https://github.com/user-attachments/assets/2e3ea9a0-d0fa-4592-a8fd-7a210fccfdc5" />
  <br />
  <sub>集中配置 MCP 服务器，即可在 ORBIT 客户端中调用相应工具。</sub>
  <br />
</p>

<br/>

<p align="center">
  <strong>用 AI 实时决策</strong>
  <br />
  <img width="700" alt="在 Decision Car 驾驶模拟游戏中，ORBIT 实时选择车道" src="https://github.com/user-attachments/assets/cc4d9839-263b-4632-b0a2-770b90121e57" />
  <br />
  <sub>根据上下文快速生成带有概率的结构化决策，用于请求路由、工单分流和内容审核。</sub>
  <br />
</p>

</details>

## 快速开始

<!-- **[Try the ORBIT Sandbox →](https://orbit.schmitech.ca/)** The quickest way to see what ORBIT can do: explore interactive demos in your browser, with no installation or account required. -->

启动 Docker 后，运行以下命令即可使用 ORBIT 随附的本地模型，无需 API 密钥。

```bash
docker pull schmitech/orbit-ollama:latest
docker run -d --name orbit \
  -p 127.0.0.1:5173:5173 -p 127.0.0.1:3000:3000 \
  -v orbit-data:/orbit/data \
  -v orbit-models:/orbit/models \
  schmitech/orbit-ollama:latest
```

首次启动时会下载模型，可能需要几分钟。运行 `docker logs -f orbit` 查看进度。

打开 [OrbitChat](http://localhost:5173) 开始对话或上传文档。也可以安装 OpenAI 官方 SDK（`pip install openai`），然后调用 ORBIT。

```python
from openai import OpenAI

client = OpenAI(
    base_url="http://localhost:3000/v1",
    api_key="default-key",
    # 会话归创建它的 API 密钥所有，更换密钥后请使用新的会话 ID
    default_headers={"X-Session-ID": "simple-chat-demo"},
)

response = client.chat.completions.create(
    model="simple-chat",
    messages=[{"role": "user", "content": "请用一句话打个招呼。"}],
)
print(response.choices[0].message.content)
```

接下来，试试[接入自己的数据](docs/tutorial/connecting-your-own-data.md)。

### 其他运行方式

<details>
<summary><strong>通过 Docker 使用 llama.cpp、OpenAI、Gemini、OpenRouter 或 Cohere</strong></summary>

每个预构建镜像都包含 ORBIT 服务器和 OrbitChat 网页界面，支持对 PDF、Word、Excel、图片和 Markdown 文件进行问答。请选择**一种**镜像。

| 版本 | 镜像 | 使用条件 |
| :--- | :--- | :--- |
| **Ollama** | `schmitech/orbit-ollama:latest` | 内置 Ollama，本地推理无需 API 密钥。 |
| **llama.cpp (CPU)** | `schmitech/orbit-llamacpp:latest` | 内置 llama.cpp，本地推理无需 API 密钥。 |
| **llama.cpp (NVIDIA GPU)** | `orbit-llamacpp-cuda`（尚未发布） | 请[自行构建](docker/FLAVOR_IMAGES_PLAYBOOK.md#the-cuda-image)。需要 NVIDIA GPU 和 NVIDIA Container Toolkit。 |
| **OpenAI** | `schmitech/orbit-openai:latest` | 在终端中导出环境变量 `OPENAI_API_KEY`。 |
| **Gemini** | `schmitech/orbit-gemini:latest` | 在终端中导出环境变量 `GOOGLE_API_KEY`。 |
| **OpenRouter** | `schmitech/orbit-openrouter:latest` | 在终端中导出环境变量 `OPENROUTER_API_KEY`。提供免费模型。 |
| **Cohere** | `schmitech/orbit-cohere:latest` | 在终端中导出环境变量 `COHERE_API_KEY`。 |

仅发布 `:latest` 标签，确保每次拉取镜像都能获得最新的安全修复。

云端模型镜像从终端环境变量读取 API 密钥。将 `export` 行中的占位符替换为你的密钥，保留 `-e` 后面的变量**名称**。如果直接写成 `-e sk-...`，容器会退出并提示 `requires OPENAI_API_KEY to be set`。遇到这种情况，请先运行 `docker rm -f orbit` 再重试。

**llama.cpp (CPU)**

```bash
docker pull schmitech/orbit-llamacpp:latest
docker run -d --name orbit \
  -p 127.0.0.1:5173:5173 -p 127.0.0.1:3000:3000 \
  -v orbit-data:/orbit/data \
  -v orbit-models:/orbit/models \
  schmitech/orbit-llamacpp:latest
```

首次启动会下载约 4.2 GB 的模型，包括用于对话和图片处理的 Gemma 4 E2B，以及用于文档检索的 `nomic-embed-text`。如需换用其他 GGUF 对话模型，请添加 `-e LLAMACPP_MODEL_URL=<.gguf 文件的 URL>`，并用 `-e LLAMACPP_MMPROJ_URL=<URL>` 指定视觉投影文件。如果模型没有该文件，请设置 `-e LLAMACPP_MMPROJ_URL=`。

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

如果已经启动了其他版本，请先运行 `docker rm -f orbit` 删除旧容器。数据会保留在 `orbit-data` 卷中。

启动完成后，打开 [OrbitChat](http://localhost:5173) 即可对话或上传文档。API 地址为 [http://localhost:3000](http://localhost:3000)，文档问答适配器的预置 API 密钥为 `multimodal`。

要登录[管理控制台](http://localhost:3000/admin)，请运行 `docker logs orbit | grep -A3 "one-time admin password"`，在容器日志中查找自动生成的用户名和密码。

运行 `docker logs -f orbit` 查看启动进度。数据保存在 `orbit-data` 卷中，Ollama 和 llama.cpp 版本还会将下载的模型保存在 `orbit-models` 卷中。

详见 [Docker 指南](docker/README.md#flavor-images-recommended-pull-and-run)。

</details>

<details>
<summary><strong>登录 Docker 部署的管理控制台</strong></summary>

要登录[管理控制台](http://localhost:3000/admin)，请从容器日志中获取部署时生成的管理员密码。镜像中没有预设密码。

```bash
docker logs orbit | grep -A3 "one-time admin password"
```

找到类似下面的日志。

```text
Generated a one-time admin password for this deployment (not stored anywhere else):
  username: admin
  password: <generated password>
```

请妥善保存密码。删除容器时日志也会被删除，但管理员账户会保留在 `orbit-data` 卷中。

</details>

<details>
<summary><strong>在本地运行（无需 Docker）</strong></summary>

**准备工作**：安装 Python 3.12 或更高版本，确保可以联网下载文件，并安装和启动 [Ollama](https://ollama.com/)。如有需要，在另一个终端中运行 `ollama serve`。Windows 用户请参阅[安装指南](install/windows.md)。

```bash
curl -LO https://github.com/schmitech/orbit/releases/download/v2.5.6/orbit-2.5.6.tar.gz
tar -xzf orbit-2.5.6.tar.gz && cd orbit-2.5.6
./install/setup.sh --profile default

ollama pull gemma4:e2b
# 文件和多模态适配器需要以下模型
ollama pull nomic-embed-text

./bin/orbit.sh start
./bin/orbit.sh status
```

打开[管理控制台](http://localhost:3000/admin)，使用用户名 `admin` 和密码 `ChangeMe!2026` 登录。

### 发送第一条消息

发行版预置了与 `simple-chat` 适配器绑定的 API 密钥 `default-key`，可用于快速测试。

```bash
curl -X POST http://localhost:3000/v1/chat \
  -H 'Content-Type: application/json' \
  -H 'X-API-Key: default-key' \
  -H 'X-Session-ID: readme-smoke-test' \
  -d '{
    "messages": [
      {"role": "user", "content": "请用一句话打个招呼。"}
    ],
    "stream": false
  }'
```

也可以使用 OpenAI SDK（`pip install openai`）。

```python
from openai import OpenAI

client = OpenAI(
    base_url="http://localhost:3000/v1",
    api_key="default-key",
    # 会话归创建它的 API 密钥所有，更换密钥后请使用新的会话 ID
    default_headers={"X-Session-ID": "simple-chat-demo"},
)

response = client.chat.completions.create(
    model="simple-chat",  # ORBIT 适配器名称，每个适配器都可以覆盖默认 AI 模型
    messages=[{"role": "user", "content": "请用一句话打个招呼。"}],
)
print(response.choices[0].message.content)
```

按照[首次对话教程](docs/tutorial/first-chat.md)创建 API 密钥。如需使用容器，请参阅 [Docker 快速入门](docker/README.md#flavor-images-recommended-pull-and-run)。

</details>

<details>
<summary><strong>配置模型和数据源</strong></summary>

默认配置使用 Ollama 的 `gemma4-e2b-cpu` 预设，对应的模型为 `gemma4:e2b`。

- **服务器设置**：见 [`config/config.yaml`](config/config.yaml)。
- **模型提供商**：在 [`config/inference.yaml`](config/inference.yaml) 中启用提供商，在 `.env` 中设置凭据，然后在全局或单个适配器中选择该提供商。
- **Ollama 预设**：见 [`config/ollama.yaml`](config/ollama.yaml)。
- **数据和工具**：在 [`config/adapters.yaml`](config/adapters.yaml) 和 [`config/adapters/`](config/adapters/) 中配置适配器。可以先阅读[适配器指南](docs/adapters/adapters.md)或查看[意图模板](examples/intent-templates/)。

有关安装检查、文件检索配置和 API 密钥管理，请参阅[开始之前](docs/tutorial/before-you-start.md)。

</details>

<details>
<summary><strong>在终端或浏览器中对话</strong></summary>

在终端中使用 [orbit-cli](clients/orbit-cli/)（需要 Node.js 20 或更高版本）。

```bash
npm install -g @schmitech/orbit-cli@latest
orbit-chat --url http://localhost:3000 --key default-key
```

也可以在浏览器中启动 [OrbitChat](clients/orbitchat/)。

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

OrbitChat 会在 [http://localhost:5173](http://localhost:5173) 打开。更多选项请参阅[示例配置](clients/orbitchat/orbitchat.yaml.example)。

</details>
## 为什么选择 ORBIT

ORBIT 将 AI 网关、检索引擎和智能体运行环境集成在一个项目中，采用 Apache 2.0 许可证，所有功能均免费开放。

| 功能 | 说明 |
| :--- | :--- |
| **接入数据源** | 通过 YAML 配置适配器，即可查询文件、SQL 和 NoSQL 数据库、向量数据库及 API。支持混合检索和重排序，SQL 和 HTTP 适配器还支持多轮追问。 |
| **灵活选择模型** | 通过统一的 OpenAI 兼容 API 调用本地或云端模型，支持在提供商发生故障时切换到备用提供商。[自动模型选择](docs/adapters/auto-model-selection.md)可将简单请求分配给成本更低或速度更快的模型，将复杂请求交给能力更强的模型。 |
| **让智能体执行任务** | 接入 [MCP 工具](docs/tutorial/mcp-tool-calling.md)，包括[需要 OAuth 登录的服务器](docs/adapters/mcp-agent.md)，将请求分配给专用技能，并通过 A2A 或异步消息协调多个智能体。 |
| **多模态交互** | 处理文档和图片，开发语音应用，生成图片、音频和视频。 |
| **定制聊天应用** | 使用 [TypeScript/JavaScript 客户端](clients/node-api/)构建聊天应用，支持流式响应、文件上传、对话历史、自动补全和用户反馈。 |
| **实时决策** | 获取带有概率的结构化选项、是非判断和评分，用于请求路由、工单分流和内容审核。 |
| **自主部署** | 在本地环境或私有云中自托管，也可以使用本地模型在物理隔离的网络中部署。 |
| **控制开支** | 为整个系统或特定模型、用户、API 密钥设置每日、每周或每月预算。开支超过阈值时，系统会发送[带签名的 Webhook 告警](docs/token-usage-and-cost-tracking.md#cost-alerts)。 |
| **安全与运维** | 内置单点登录（SSO）、基于角色的访问控制、个人身份信息（PII）检测、内容审核、配额、审计日志和费用估算，提供日常管理界面。 |

ORBIT 可将用户、API 密钥、提示词、聊天记录和审计日志等内部数据存储在 **SQLite**（默认）、**PostgreSQL** 或 **MongoDB** 中。在 [`config/config.yaml`](config/config.yaml) 中通过 `internal_services.backend.type` 选择存储后端。数据库结构详见 [SQLite](docs/sqlite-schema.md) 和 [PostgreSQL](docs/postgres-schema.md) 文档。

参阅 [ORBIT 适合哪些用户](docs/ORBIT_AUDIENCE_MATRIX.md)，了解各类组织的需求、对应功能和试点方案。

## 最新动态

**2026 年 12 月**

- [费用预算与告警](docs/token-usage-and-cost-tracking.md#cost-alerts)：可为整个系统或特定提供商、模型、适配器、用户、API 密钥设置每日、每周或每月预算。开支超过阈值时会发送带签名的 Webhook 通知。
- [查看单个用户的费用](docs/token-usage-and-cost-tracking.md)：在管理控制台的 Costs 选项卡中按用户筛选，查看所用模型、每日费用和总额。
- 可选启用[按请求设置推理强度](docs/adapters/adapter-configuration.md#client-selectable-thinking-effort)，让客户端在管理员允许的范围内选择模型的推理强度。
- 修复了角色、会话、双因素认证（2FA）、API 密钥和适配器方面的安全问题。
- ORBIT 的 MCP 服务器和客户端均支持 MCP 2026-07-28，并继续兼容旧版本。

**2026 年 11 月**

- 新增两种[文档分块策略](docs/roadmap/chunking/chunking-strategies.md)。分层分块会为每个匹配片段补充上下文，句子优先分块适合长篇文章。
- [Laya 决策模型](docs/adapters/decision-models.md)可在 ORBIT 内部运行，无需外部服务。

所有版本的更新内容见[更新日志](CHANGELOG.md)。

## 适用场景

如果你有以下需求，可以考虑使用 ORBIT。

- 通过同一个端点，用自然语言查询 SQL 和 NoSQL 数据库、文档及 API
- 在自己的基础设施上部署，或在隔离网络中使用本地模型
- 免费使用单点登录、基于角色的访问控制和审计日志

完整功能列表见[功能矩阵](docs/ORBIT_CAPABILITY_MATRIX.md)。已经在使用 Open WebUI？可以[将它连接到 ORBIT](docs/openwebui/openwebui-integration.md)。

## 更多资源

| 目标 | 推荐阅读（英文） |
| :--- | :--- |
| **学习 ORBIT** | [教程](docs/tutorial.md) · [首次对话](docs/tutorial/first-chat.md) · [HTTP API](docs/tutorial/http-apis.md) |
| **接入私有数据** | [文件](docs/adapters/file-adapter-guide.md) · [向量数据库](docs/vector-stores/vector_store_integration_guide.md) · [SQL](docs/sql-retriever-architecture.md) · [意图模板](examples/intent-templates/) · [适配器系统概览](docs/adapters/adapters.md) |
| **构建智能体** | [MCP 工具](docs/tutorial/mcp-tool-calling.md) · [自动技能路由](docs/tutorial/auto-skill-routing.md) · [A2A](docs/a2a-protocol.md) · [创建适配器](docs/adapters/adapter-creation.md) |
| **实时决策** | [决策模型](docs/adapters/decision-models.md) · [自动模型选择](docs/adapters/auto-model-selection.md) · [Triage Rush 演示](examples/triage-rush-game/) · [Sentiment Pulse](examples/sentiment-pulse/) |
| **部署到生产环境** | [身份验证](docs/authentication.md) · [费用跟踪](docs/token-usage-and-cost-tracking.md) · [速率限制](docs/rate-limiting-architecture.md) · [容错机制](docs/fault-tolerance/fault-tolerance-architecture.md) |
| **使用客户端** | [OrbitChat](clients/orbitchat/) · [实时语音](clients/realtime-voice/) · [Node.js SDK](clients/node-api/) · [Python API 示例](examples/openai-compatible-api/chat_completions.py) |

想了解 ORBIT 的工作原理，可以向 [DeepWiki](https://deepwiki.com/schmitech/orbit) 提问，例如“聊天请求是如何从 API 传递到检索适配器的？”，然后继续追问代码细节。安装说明和架构指南见[文档索引](docs/README.md)。

## 参与贡献

欢迎添加检索器、集成新的模型提供商、编写部署指南、补充测试、修复问题或完善文档。请先阅读 [CONTRIBUTING.md](CONTRIBUTING.md)，然后[提交 Issue](https://github.com/schmitech/orbit/issues) 或[发起讨论](https://github.com/schmitech/orbit/discussions)。

项目由 [Remsy Schmilinsky](https://www.linkedin.com/in/remsy/) 维护。

## 许可证

ORBIT 采用 [Apache License 2.0](LICENSE) 许可证。
