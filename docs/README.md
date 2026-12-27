# ORBIT Documentation

Welcome to the official documentation for ORBIT — an open-source AI gateway and retrieval engine that connects your AI models to your data sources.

New to the codebase? [Ask DeepWiki](https://deepwiki.com/schmitech/orbit) for a conversational walkthrough. Start with a question like “Where does ORBIT choose which model handles a request?”

<p align="center">
  <a href="https://github.com/schmitech/orbit">GitHub</a> •
  <a href="https://github.com/schmitech/orbit/issues">Report an Issue</a>
</p>

---

## 📚 Table of Contents

- [ORBIT Documentation](#orbit-documentation)
  - [📚 Table of Contents](#-table-of-contents)
  - [🚀 Getting Started](#-getting-started)
  - [🧠 Core Concepts](#-core-concepts)
    - [Architecture](#architecture)
    - [Adapters \& Retrievers](#adapters--retrievers)
  - [⚙️ Configuration](#️-configuration)
  - [🗄️ Data Sources \& Integrations](#️-data-sources--integrations)
    - [Databases](#databases)
    - [APIs \& External Services](#apis--external-services)
    - [Files \& Documents](#files--documents)
  - [🎤 Audio \& Multimodal](#-audio--multimodal)
  - [🔐 Security \& Authentication](#-security--authentication)
  - [🔧 Advanced Topics](#-advanced-topics)
    - [Local Model Servers](#local-model-servers)
    - [Performance \& Reliability](#performance--reliability)
    - [Protocols \& Extensions](#protocols--extensions)
  - [🛠️ Development](#️-development)
  - [🏢 Support \& Community](#-support--community)
  - [📄 License](#-license)

---

## 🚀 Getting Started

New to ORBIT? Start here.

| Guide | Description |
|-------|-------------|
| [Quick Start](../README.md#-start-in-minutes) | Get ORBIT running in minutes with Docker or manual installation |
| [Tutorial](tutorial.md) | Step-by-step guide to chat with your data |
| [Who ORBIT is for](ORBIT_AUDIENCE_MATRIX.md) | One-page audience matrix with organization types, needs, features, and pilot ideas |
| [Server Setup](server.md) | Detailed server configuration and deployment options |
| [Configuration Reference (`config.yaml`)](../install/default-config/config.yaml) | Complete, commented configuration reference |
| [ORBIT and Open WebUI](openwebui/openwebui-integration.md) | Connecting Open WebUI to ORBIT |

---

## 🧠 Core Concepts

Understand how ORBIT works.

### Architecture

| Guide | Description |
|-------|-------------|
| [Adapters Overview](adapters/adapters.md) | How adapters connect AI models to data sources |
| [Pipeline Architecture](pipeline-inference-architecture.md) | Request flow and processing pipeline |
| [Fault Tolerance](fault-tolerance/fault-tolerance-architecture.md) | Circuit breakers, retries, and high availability |

### Adapters & Retrievers

| Guide | Description |
|-------|-------------|
| [Creating Adapters](adapters/adapter-creation.md) | Generating new adapters from the admin panel or CLI, including the optional AI fill |
| [Adapter Configuration](adapters/adapter-configuration.md) | Setting up and configuring adapters |
| [Adapter Capabilities](adapters/capabilities/capability-reference.md) | Capability system for adapter behavior control |
| [QA Adapters](adapters/adapters.md) | Question-answering with SQL and vector stores |
| [Intent Adapters](intent-sql-rag-system.md) | Natural language to SQL/API query generation |
| [Composite Intent Retriever](adapters/composite-intent-retriever.md) | Route queries across multiple data sources |
| [Intent Agent Retriever](adapters/intent-agent-retriever.md) | Function calling and tool execution capabilities |
| [File Adapter](adapters/file-adapter-guide.md) | Document upload and processing |
| [Passthrough Adapter](adapters/multimodal-conversational-adapter.md) | Direct conversational AI without retrieval |
| [Skills](adapters/skills.md) | Cross-adapter capabilities (image generation and more) |
| [Decision Model Adapters](adapters/decision-models.md) | Fast, typed decisions with probabilities from Jev-style models (Ollama `nimble`/`tev1`, TypeSafe) |

---

## ⚙️ Configuration

Customize ORBIT for your environment.

| Guide | Description |
|-------|-------------|
| [Configuration Reference (`config.yaml`)](../install/default-config/config.yaml) | All configuration options explained inline |
| [Environment Variables (`env.example`)](../env.example) | Required and optional environment settings |
| [Inference Providers (`inference.yaml`)](../install/default-config/inference.yaml) | Configure OpenAI, Anthropic, Ollama, llama.cpp, and more |
| [Core AI Services & Data Sources (tutorial)](tutorial/core-services/overview.md) | How `inference.yaml`, `datasources.yaml`, and `embeddings.yaml` fit together, explained for newcomers |
| [System Prompts](server.md#system-prompts) | Customize AI behavior with system prompts |

---

## 🗄️ Data Sources & Integrations

Connect ORBIT to your data.

### Databases

| Guide | Description |
|-------|-------------|
| [SQL Databases](sql-retriever-architecture.md) | PostgreSQL, MySQL, SQLite, DuckDB, Oracle, SQL Server |
| [MongoDB](mongodb-installation-linux.md) | NoSQL document database setup |
| [Vector Stores](vector-stores/vector_store_integration_guide.md) | Chroma, Qdrant, Pinecone, Milvus integration |
| [Vector Retriever Architecture](vector-stores/vector-retriever-architecture.md) | Technical deep dive into vector retriever implementation |
| [Chroma Setup](vector-stores/chroma-setup.md) | Detailed Chroma vector database configuration |
| [Elasticsearch](intent-sql-rag-system.md) | Full-text search integration |

### APIs & External Services

| Guide | Description |
|-------|-------------|
| [REST APIs](intent-sql-rag-system.md) | Connect to any JSON REST API |
| [GraphQL](intent-sql-rag-system.md) | Query GraphQL endpoints with natural language |

### Files & Documents

| Guide | Description |
|-------|-------------|
| [File Processing](adapters/file-adapter-guide.md) | PDF, DOCX, CSV, images, audio support |
| [Document Chart Generation Playbook](adapters/playbook-document-chart-generation.md) | Manual prompts for validating PDF, Word, and PowerPoint charts |
| [AI/LLM Document OCR](ai-document-ocr.md) | LLM-based OCR for scanned PDFs and images (Mistral / vision providers) |
| [Chunking Architecture](chunking/chunking-architecture.md) | Document chunking and embedding strategies |
| [Chunking Safeguards](chunking/chunking_safeguards.md) | Safety considerations for document processing |

---

## 🎤 Audio & Multimodal

Audio processing and multimodal capabilities.

| Guide | Description |
|-------|-------------|
| [Audio Services](audio/audio-services-adapter-guide.md) | TTS, STT, transcription, and translation integration |
| [Audio Client Integration](audio/audio-client-integration-summary.md) | Client-side audio integration patterns |
| [Whisper Integration](audio/whisper/whisper-integration-guide.md) | OpenAI Whisper for speech recognition |
| [Whisper Setup](audio/whisper/whisper-setup-guide.md) | Configure Whisper for audio processing |
| [Whisper Quick Reference](audio/whisper/whisper-quick-reference.md) | Quick reference for Whisper usage |

---

## 🔐 Security & Authentication

Secure your ORBIT deployment.

| Guide | Description |
|-------|-------------|
| [Authentication](authentication.md) | User authentication and session management |
| [API Keys](api-keys.md) | Create and manage API keys |
| [Role-Based Access Control](authentication.md#rbac) | Configure user roles and permissions |
| [orbitchat Entra/Auth0 Setup](orbitchat-external-auth-setup.md) | Step-by-step Auth0/Entra dashboard configuration for orbitchat login and per-user API key restriction |
| [NIST Compliance & AI Security Guardrails](security/nist-sp800-53-and-ai-security.md) | NIST SP 800-53 Rev. 5 control mapping, NIST AI RMF 1.0 alignment, and OWASP LLM Top 10 mitigations |

---

## 🔧 Advanced Topics

For power users and contributors.

### Local Model Servers

| Guide | Description |
|-------|-------------|
| [llama.cpp Server](llama-cpp-server-guide.md) | Run GGUF models locally |
| [Ollama Integration (`ollama.yaml`)](../install/default-config/ollama.yaml) | Using Ollama for local inference |

### Performance & Reliability

| Guide | Description |
|-------|-------------|
| [Fault Tolerance Architecture](fault-tolerance/fault-tolerance-architecture.md) | System resilience overview |
| [Circuit Breaker Patterns](fault-tolerance/circuit-breaker-patterns.md) | Failure handling patterns |
| [Troubleshooting](fault-tolerance/fault-tolerance-troubleshooting.md) | Debug common issues |
| [Performance Tuning](server.md#performance-optimizations) | Optimize for production workloads |
| [Memory Management](fault-tolerance/memory_leak_prevention.md) | Prevent memory leaks |
| [Rate Limiting](rate-limiting-architecture.md) | Rate limiting and throttling architecture |
| [Datasource Pooling](datasource-pooling.md) | Connection pooling for data sources |
| [PostgreSQL Startup Lock Troubleshooting](postgres-startup-lock-troubleshooting.md) | Diagnose startup hangs/statement timeouts against a Postgres backend |
| [Token Usage & Cost Tracking](token-usage-and-cost-tracking.md) | Per-request token/cost auditing, adding a new provider, and maintaining `config/pricing.yaml` |
| [Cost Alerts Playbook](playbook-cost-alerts.md) | Manual steps to test cost budgets and webhook alerts |

### Protocols & Extensions

| Guide | Description |
|-------|-------------|
| [MCP Protocol](mcp_protocol.md) | Model Context Protocol integration |
| [A2A Protocol](a2a-protocol.md) | Agent-to-Agent protocol for peer AI agent orchestration |
| [Message Queue (Async)](message-queue-architecture.md) | Broker-native RabbitMQ surface for decoupled, batch-style processing |
| [Reranker Architecture](reranker-architecture.md) | Document reranking for improved accuracy |
| [Language Detection](language-detection-architecture.md) | Multilingual support |
| [Conversation Threading](conversation-threading-architecture.md) | Sub-conversations and cached dataset reuse |
| [Autocomplete](autocomplete-architecture.md) | Query suggestions from intent templates |
| [Conversation History](conversation_history.md) | Chat history management |
| [Request Context Propagation](request_context_propagation.md) | Context handling across the pipeline |

---

## 🛠️ Development

Contribute to ORBIT or extend its capabilities.

| Resource | Description |
|----------|-------------|
| [Contributing Guide](../CONTRIBUTING.md) | How to contribute to ORBIT |
| [Testing PRs Locally](testing-prs-locally.md) | Guide for testing pull requests |
| [Template Diagnostics](template-diagnostics.md) | Test intent templates without the full LLM pipeline |
| [SQLite Schema](sqlite-schema.md) | Database schema reference |
| [PostgreSQL Schema](postgres-schema.md) | Database schema reference |
| [Code of Conduct](../CODE_OF_CONDUCT.md) | Community guidelines |
| [Changelog](../CHANGELOG.md) | Release history and updates |

---

## 🏢 Support & Community

Need help getting started?
- **[Step-by-Step Tutorial](tutorial.md)** — Learn how to connect your data.
- **[GitHub Discussions](https://github.com/schmitech/orbit/discussions)** — Get help from the community.

---

## 📄 License

ORBIT is open source under the [Apache 2.0 License](../LICENSE).
