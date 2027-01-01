<div align="center">
  <a href="https://orbit.schmitech.ca/?utm_source=github&utm_medium=readme&utm_campaign=try_orbit&utm_content=logo">
    <img src="https://github.com/user-attachments/assets/565d48af-1dc5-49cb-a1d4-77f4e696662c" alt="ORBIT" width="160" />
  </a>

  # ORBIT

  <p><a href="README.md" lang="en">English</a> · <a href="README.zh-CN.md" lang="zh-CN">简体中文</a> · <a href="README.es.md" lang="es">Español</a> · <a href="README.fr.md" lang="fr">Français</a> · <a href="README.ja.md" lang="ja">日本語</a> · <a href="README.de.md" lang="de">Deutsch</a> · <strong>Português (Brasil)</strong> · <a href="README.ko.md" lang="ko">한국어</a></p>

  **Open Retrieval-Based Inference Toolkit**

  **Consulte bancos de dados, documentos e APIs em linguagem natural por um único endpoint compatível com a OpenAI.**
  O ORBIT é um gateway de IA auto-hospedado para geração aumentada por recuperação (RAG), agentes e consultas em linguagem natural. Funciona com modelos locais ou hospedados na nuvem.

  <p>
    <a href="#início-rápido">Início rápido</a>
    &nbsp;·&nbsp;
    <a href="#quando-usar-o-orbit">Quando usar o ORBIT</a>
    &nbsp;·&nbsp;
    <a href="#mais-demonstrações">Mais demonstrações</a>
    &nbsp;·&nbsp;
    <a href="docs/">Documentação em inglês</a>
  </p>
</div>

<p align="center">
  <a href="https://github.com/schmitech/orbit/stargazers"><img src="https://img.shields.io/github/stars/schmitech/orbit?style=social" alt="Estrelas no GitHub" /></a>
  <a href="https://github.com/schmitech/orbit/releases/latest"><img src="https://img.shields.io/github/v/release/schmitech/orbit?label=release" alt="Versão mais recente" /></a>
  <a href="https://opensource.org/licenses/Apache-2.0"><img src="https://img.shields.io/badge/license-Apache--2.0-blue" alt="Licença Apache 2.0" /></a>
  <a href="https://deepwiki.com/schmitech/orbit"><img src="https://img.shields.io/badge/Ask-DeepWiki-0077B5" alt="Pergunte ao DeepWiki sobre o código do ORBIT" /></a>
</p>

<br/>

<p align="center">
  <strong>Painel de administração do ORBIT</strong>
  <br />
  <img width="700" alt="Painel do ORBIT com monitoramento de recursos, chaves de API, usuários, logs de auditoria e ferramentas MCP" src="https://github.com/user-attachments/assets/9d56a174-fbf1-4caa-887b-691c4f1b07a7" />
  <br />
  <sub>Pronto para produção desde o primeiro dia. Monitore recursos e gerencie chaves de API, usuários, logs de auditoria e ferramentas MCP em um só painel, sem plano pago.</sub>
  <br />
</p>

<p align="center">
  ⭐ Gostou do ORBIT? <strong><a href="https://github.com/schmitech/orbit">Dê uma estrela no GitHub</a></strong>.<br />
  Sua estrela ajuda outros desenvolvedores a descobrir o ORBIT e mostra à equipe que mantém o projeto que você valoriza o trabalho dela.
</p>

## Mais demonstrações

<details>
<summary><strong>Veja como consultar dados e documentos, combinar modelos, usar MCP e tomar decisões</strong></summary>

<br/>

<p align="center">
  <strong>Converse com seus dados</strong>
  <br />
  <img width="700" alt="O ORBIT responde a perguntas e analisa dados das fontes conectadas" src="https://github.com/user-attachments/assets/1f6f7cdd-992f-4ba0-93f0-030cfc9fff65" />
  <br />
  <sub>Faça perguntas em linguagem natural para explorar os dados conectados, identificar tendências e tirar conclusões.</sub>
  <br />
</p>

<br/>

<p align="center">
  <strong>Faça perguntas sobre documentos e imagens</strong>
  <br />
  <img width="700" alt="Agente multimodal do ORBIT responde a perguntas sobre documentos e imagens enviados" src="https://github.com/user-attachments/assets/8526017b-756c-420d-b880-8ebe1a5dd33e" />
  <br />
  <sub>Envie arquivos e faça perguntas em linguagem natural para encontrar respostas nos documentos e nas imagens.</sub>
  <br />
</p>

<br/>

<p align="center">
  <strong>Compare respostas de vários modelos ao mesmo tempo</strong>
  <br />
  <img width="700" alt="O ORBIT consulta vários modelos e fontes de dados em paralelo, cruza resultados e gera conteúdo" src="https://github.com/user-attachments/assets/54c79988-e8ae-4990-824e-208d365d6bab" />
  <br />
  <sub>Converse com vários modelos e consulte várias fontes em paralelo. Cruze e combine os resultados para tirar conclusões e gerar conteúdo. A demonstração do <a href="docs/tutorial/customer-360-cross-adapter.md">Customer 360 com vários adaptadores</a> mostra como combinar modelos e habilidades.</sub>
  <br />
</p>

<br/>

<p align="center">
  <strong>Conecte seus agentes a ferramentas MCP</strong>
  <br />
  <img width="700" alt="Chamada de ferramentas MCP" src="https://github.com/user-attachments/assets/2e3ea9a0-d0fa-4592-a8fd-7a210fccfdc5" />
  <br />
  <sub>Configure os servidores MCP em um só lugar e chame as ferramentas pelo cliente do ORBIT.</sub>
  <br />
</p>

<br/>

<p align="center">
  <strong>Decisões em tempo real com IA</strong>
  <br />
  <img width="700" alt="O ORBIT escolhe a faixa de trânsito no jogo de corrida Decision Car Simulation" src="https://github.com/user-attachments/assets/cc4d9839-263b-4632-b0a2-770b90121e57" />
  <br />
  <sub>Use o contexto para obter rapidamente decisões estruturadas com probabilidades e direcionar solicitações, fazer a triagem de chamados ou moderar conteúdo.</sub>
  <br />
</p>

</details>

## Início rápido

<!-- **[Try the ORBIT Sandbox →](https://orbit.schmitech.ca/)** The quickest way to see what ORBIT can do: explore interactive demos in your browser, with no installation or account required. -->

Com o Docker em execução, inicie o ORBIT com o modelo local incluído. Você não precisa de chave de API.

```bash
docker pull schmitech/orbit-ollama:latest
docker run -d --name orbit \
  -p 127.0.0.1:5173:5173 -p 127.0.0.1:3000:3000 \
  -v orbit-data:/orbit/data \
  -v orbit-models:/orbit/models \
  schmitech/orbit-ollama:latest
```

Na primeira execução, o download dos modelos pode levar alguns minutos. Acompanhe o progresso com `docker logs -f orbit`.

Abra o [OrbitChat](http://localhost:5173) para conversar ou enviar um documento. Você também pode chamar o ORBIT com o SDK oficial da OpenAI (`pip install openai`).

```python
from openai import OpenAI

client = OpenAI(
    base_url="http://localhost:3000/v1",
    api_key="default-key",
    # A sessão pertence à chave de API que a criou. Ao trocar de chave, use outro ID.
    default_headers={"X-Session-ID": "simple-chat-demo"},
)

response = client.chat.completions.create(
    model="simple-chat",
    messages=[{"role": "user", "content": "Diga olá em uma frase."}],
)
print(response.choices[0].message.content)
```

Em seguida, [conecte seus próprios dados](docs/tutorial/connecting-your-own-data.md).

### Outras formas de executar o ORBIT

<details>
<summary><strong>Use llama.cpp, OpenAI, Gemini, OpenRouter ou Cohere com Docker</strong></summary>

Cada imagem pronta inclui o servidor ORBIT, a interface web OrbitChat e o chat para consultar arquivos PDF, Word, Excel, imagens e Markdown. Escolha **uma** variante.

| Variante | Imagem | Requisitos |
| :--- | :--- | :--- |
| **Ollama** | `schmitech/orbit-ollama:latest` | Inferência local com Ollama incluído, sem chave de API. |
| **llama.cpp (CPU)** | `schmitech/orbit-llamacpp:latest` | Inferência local com llama.cpp incluído, sem chave de API. |
| **llama.cpp (NVIDIA GPU)** | `orbit-llamacpp-cuda`, ainda não publicada | [Compile a imagem](docker/FLAVOR_IMAGES_PLAYBOOK.md#the-cuda-image). Você precisa de uma GPU NVIDIA e do NVIDIA Container Toolkit. |
| **OpenAI** | `schmitech/orbit-openai:latest` | Exporte `OPENAI_API_KEY` no terminal. |
| **Gemini** | `schmitech/orbit-gemini:latest` | Exporte `GOOGLE_API_KEY` no terminal. |
| **OpenRouter** | `schmitech/orbit-openrouter:latest` | Exporte `OPENROUTER_API_KEY` no terminal. Há modelos gratuitos. |
| **Cohere** | `schmitech/orbit-cohere:latest` | Exporte `COHERE_API_KEY` no terminal. |

Publicamos apenas a tag `:latest` para que cada download inclua as correções de segurança mais recentes.

As variantes em nuvem leem a chave de API do ambiente do terminal. Substitua o valor de exemplo na linha `export` pela sua chave e mantenha o **nome** da variável depois de `-e`. Se você usar `-e sk-...`, o contêiner será encerrado com a mensagem `requires OPENAI_API_KEY to be set`. Nesse caso, execute `docker rm -f orbit` antes de tentar novamente.

**llama.cpp (CPU)**

```bash
docker pull schmitech/orbit-llamacpp:latest
docker run -d --name orbit \
  -p 127.0.0.1:5173:5173 -p 127.0.0.1:3000:3000 \
  -v orbit-data:/orbit/data \
  -v orbit-models:/orbit/models \
  schmitech/orbit-llamacpp:latest
```

Na primeira execução, o ORBIT baixa cerca de 4,2 GB de modelos. O Gemma 4 E2B processa conversas e imagens, e o `nomic-embed-text` faz buscas em documentos. Para usar outro modelo GGUF, adicione `-e LLAMACPP_MODEL_URL=<URL do arquivo .gguf>` e indique o arquivo de visão com `-e LLAMACPP_MMPROJ_URL=<URL>`. Se o modelo não tiver esse arquivo, use `-e LLAMACPP_MMPROJ_URL=`.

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

Se já iniciou outra variante, remova primeiro o contêiner com `docker rm -f orbit`. Seus dados permanecem no volume `orbit-data`.

Depois da inicialização, abra o [OrbitChat](http://localhost:5173) para conversar ou enviar um documento. A API está disponível em [http://localhost:3000](http://localhost:3000). Use a chave de API `multimodal` incluída para o adaptador de chat com documentos.

Para acessar o [painel de administração](http://localhost:3000/admin), localize o nome de usuário e a senha gerados no log do contêiner com `docker logs orbit | grep -A3 "one-time admin password"`.

Acompanhe a inicialização com `docker logs -f orbit`. Os dados ficam em `orbit-data`. As variantes Ollama e llama.cpp também salvam os modelos baixados em `orbit-models`.

Saiba mais no [guia do Docker](docker/README.md#flavor-images-recommended-pull-and-run).

</details>

<details>
<summary><strong>Acessar o painel de administração da instalação com Docker</strong></summary>

Para entrar no [painel de administração](http://localhost:3000/admin), obtenha a senha de administrador no log do contêiner. Ela é gerada uma única vez por implantação e não faz parte da imagem.

```bash
docker logs orbit | grep -A3 "one-time admin password"
```

Procure uma mensagem como esta.

```text
Generated a one-time admin password for this deployment (not stored anywhere else):
  username: admin
  password: <generated password>
```

Guarde a senha. Ao remover o contêiner, você perde o log, mas a conta de administrador permanece no volume `orbit-data`.

</details>

<details>
<summary><strong>Executar localmente sem Docker</strong></summary>

**Pré-requisitos**. Você precisa do Python 3.12 ou superior, de uma conexão com a internet para os downloads e do [Ollama](https://ollama.com/) instalado e em execução. Se necessário, execute `ollama serve` em outro terminal. No Windows, siga o [guia de instalação](install/windows.md).

```bash
curl -LO https://github.com/schmitech/orbit/releases/download/v2.5.5/orbit-2.5.5.tar.gz
tar -xzf orbit-2.5.5.tar.gz && cd orbit-2.5.5
./install/setup.sh --profile default

ollama pull gemma4:e2b
# Necessário para adaptadores de arquivos e multimodais
ollama pull nomic-embed-text

./bin/orbit.sh start
./bin/orbit.sh status
```

Abra o [painel de administração](http://localhost:3000/admin) e entre com o usuário `admin` e a senha `ChangeMe!2026`.

### Envie sua primeira mensagem

Para um teste rápido, use a chave `default-key` que já vem associada ao adaptador `simple-chat`.

```bash
curl -X POST http://localhost:3000/v1/chat \
  -H 'Content-Type: application/json' \
  -H 'X-API-Key: default-key' \
  -H 'X-Session-ID: readme-smoke-test' \
  -d '{
    "messages": [
      {"role": "user", "content": "Diga olá em uma frase."}
    ],
    "stream": false
  }'
```

Você também pode usar o SDK da OpenAI (`pip install openai`).

```python
from openai import OpenAI

client = OpenAI(
    base_url="http://localhost:3000/v1",
    api_key="default-key",
    # A sessão pertence à chave de API que a criou. Ao trocar de chave, use outro ID.
    default_headers={"X-Session-ID": "simple-chat-demo"},
)

response = client.chat.completions.create(
    model="simple-chat",  # nome do adaptador do ORBIT. Cada adaptador pode substituir o modelo de IA padrão.
    messages=[{"role": "user", "content": "Diga olá em uma frase."}],
)
print(response.choices[0].message.content)
```

Siga o tutorial [Sua primeira conversa](docs/tutorial/first-chat.md) para criar uma chave de API. Para usar contêineres, consulte o [início rápido com Docker](docker/README.md#flavor-images-recommended-pull-and-run).

</details>

<details>
<summary><strong>Configurar modelos e fontes de dados</strong></summary>

A configuração padrão usa o Ollama com o perfil `gemma4-e2b-cpu`, que corresponde ao modelo `gemma4:e2b`.

- Ajuste as **configurações do servidor** em [`config/config.yaml`](config/config.yaml).
- Ative um **provedor** em [`config/inference.yaml`](config/inference.yaml), defina a credencial em `.env` e selecione o provedor para todo o sistema ou por adaptador.
- Configure os **perfis do Ollama** em [`config/ollama.yaml`](config/ollama.yaml).
- Para conectar **dados e ferramentas**, configure os adaptadores em [`config/adapters.yaml`](config/adapters.yaml) e [`config/adapters/`](config/adapters/). Comece pelo [guia de adaptadores](docs/adapters/adapters.md) ou pelos [modelos de intenção](examples/intent-templates/).

Consulte [Antes de começar](docs/tutorial/before-you-start.md) para verificar a instalação, configurar a busca em arquivos e gerenciar chaves de API.

</details>

<details>
<summary><strong>Conversar pelo terminal ou navegador</strong></summary>

Use o [orbit-cli](clients/orbit-cli/) no terminal com Node.js 20 ou superior.

```bash
npm install -g @schmitech/orbit-cli@latest
orbit-chat --url http://localhost:3000 --key default-key
```

Ou abra o [OrbitChat](clients/orbitchat/) no navegador.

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

O OrbitChat abre em [http://localhost:5173](http://localhost:5173). Veja outras opções no [exemplo de configuração](clients/orbitchat/orbitchat.yaml.example).

</details>

## Por que usar o ORBIT

O ORBIT reúne um gateway de IA, um mecanismo de recuperação de informações e um ambiente de execução de agentes em um único projeto sob a licença Apache 2.0. Todos os recursos estão disponíveis gratuitamente.

| Recurso | O que você pode fazer |
| :--- | :--- |
| **Dados conectados** | Consulte arquivos, bancos SQL e NoSQL, bancos vetoriais e APIs com adaptadores configurados em YAML. Use busca híbrida e reclassificação de resultados. Os adaptadores SQL e HTTP também aceitam perguntas de acompanhamento. |
| **Escolha de modelos** | Use modelos locais ou em nuvem por uma API compatível com a OpenAI, com provedores de reserva em caso de falha. A [seleção automática de modelos](docs/adapters/auto-model-selection.md) pode enviar solicitações simples a modelos mais rápidos ou baratos e as complexas a modelos mais capazes. |
| **Agentes que executam tarefas** | Conecte [ferramentas MCP](docs/tutorial/mcp-tool-calling.md), inclusive de [servidores que exigem login via OAuth](docs/adapters/mcp-agent.md). Direcione solicitações a habilidades especializadas e coordene agentes via A2A ou mensagens assíncronas. |
| **Interação multimodal** | Processe documentos e imagens, crie aplicativos de voz e gere imagens, áudio e vídeo. |
| **Chat personalizado** | Crie aplicativos com o [cliente TypeScript/JavaScript](clients/node-api/), com respostas em streaming, envio de arquivos, histórico de conversas, preenchimento automático e feedback. |
| **Decisões em tempo real** | Obtenha opções estruturadas, respostas de sim ou não e pontuações com probabilidades para encaminhar solicitações, fazer triagem e moderar conteúdo. |
| **Infraestrutura própria** | Hospede o ORBIT em servidores próprios ou em nuvem privada. Com modelos locais, também é possível operar em redes fisicamente isoladas. |
| **Controle de gastos** | Defina orçamentos diários, semanais ou mensais para todo o sistema ou por modelo, usuário ou chave de API. Receba um [alerta por webhook assinado](docs/token-usage-and-cost-tracking.md#cost-alerts) quando o gasto ultrapassar o limite. |
| **Segurança e operação** | Conte com login único (SSO), controle de acesso por função, detecção de dados pessoais, moderação, cotas, logs de auditoria, estimativas de custos e um painel para a gestão diária. |

O ORBIT armazena seus dados internos (usuários, chaves de API, prompts, histórico de conversas e logs de auditoria) em **SQLite** (padrão), **PostgreSQL** ou **MongoDB**. Escolha o banco com `internal_services.backend.type` em [`config/config.yaml`](config/config.yaml). Consulte os esquemas do [SQLite](docs/sqlite-schema.md) e do [PostgreSQL](docs/postgres-schema.md).

Veja [para quem é o ORBIT](docs/ORBIT_AUDIENCE_MATRIX.md) e conheça as necessidades de cada tipo de organização, os recursos relevantes e as ideias para projetos-piloto.

## Novidades

**Dezembro de 2026**

- [Orçamentos e alertas de gastos](docs/token-usage-and-cost-tracking.md#cost-alerts). Defina orçamentos diários, semanais ou mensais para todo o sistema ou por provedor, modelo, adaptador, usuário ou chave de API. Receba um webhook assinado quando os gastos ultrapassarem o limite.
- [Custos por usuário](docs/token-usage-and-cost-tracking.md). Na aba Costs do painel de administração, filtre por usuário para ver os modelos usados, os gastos diários e o total.
- Ative o [ajuste do esforço de raciocínio por solicitação](docs/adapters/adapter-configuration.md#client-selectable-thinking-effort) para que os clientes escolham entre os níveis permitidos pelo administrador.
- Correções de segurança para funções de acesso, sessões, autenticação de dois fatores, chaves de API e adaptadores.
- O servidor e o cliente MCP do ORBIT agora aceitam MCP 2026-07-28 e mantêm a compatibilidade com versões anteriores.

**Novembro de 2026**

- Novas [estratégias de divisão de documentos](docs/roadmap/chunking/chunking-strategies.md). A divisão hierárquica inclui o contexto de cada trecho encontrado. A divisão que prioriza frases é indicada para textos longos.
- Os [modelos de decisão Laya](docs/adapters/decision-models.md) rodam no próprio ORBIT sem serviços externos.

Consulte o [histórico de alterações](CHANGELOG.md) de todas as versões.

## Quando usar o ORBIT

O ORBIT é uma boa opção para quem precisa de uma ou mais destas funcionalidades.

- Consultar bancos SQL e NoSQL, documentos e APIs em linguagem natural por um único endpoint
- Usar infraestrutura própria, inclusive em redes isoladas com modelos locais
- Usar SSO, controle de acesso por função e logs de auditoria sem plano pago

Consulte a [matriz de recursos](docs/ORBIT_CAPABILITY_MATRIX.md) para ver a lista completa. Já usa o Open WebUI? [Conecte-o ao ORBIT](docs/openwebui/openwebui-integration.md).

## Mais recursos

| Quero… | Recursos em inglês |
| :--- | :--- |
| **Aprender a usar o ORBIT** | [Tutorial](docs/tutorial.md) · [Primeira conversa](docs/tutorial/first-chat.md) · [APIs HTTP](docs/tutorial/http-apis.md) |
| **Conectar dados privados** | [Arquivos](docs/adapters/file-adapter-guide.md) · [Bancos vetoriais](docs/vector-stores/vector_store_integration_guide.md) · [SQL](docs/sql-retriever-architecture.md) · [Modelos de intenção](examples/intent-templates/) · [Visão geral dos adaptadores](docs/adapters/adapters.md) |
| **Criar agentes** | [Ferramentas MCP](docs/tutorial/mcp-tool-calling.md) · [Roteamento automático de habilidades](docs/tutorial/auto-skill-routing.md) · [A2A](docs/a2a-protocol.md) · [Criação de adaptadores](docs/adapters/adapter-creation.md) |
| **Tomar decisões em tempo real** | [Modelos de decisão](docs/adapters/decision-models.md) · [Seleção automática de modelos](docs/adapters/auto-model-selection.md) · [Demonstração do Triage Rush](examples/triage-rush-game/) · [Sentiment Pulse](examples/sentiment-pulse/) |
| **Executar em produção** | [Autenticação](docs/authentication.md) · [Acompanhamento de custos](docs/token-usage-and-cost-tracking.md) · [Limitação de requisições](docs/rate-limiting-architecture.md) · [Tolerância a falhas](docs/fault-tolerance/fault-tolerance-architecture.md) |
| **Usar um cliente** | [OrbitChat](clients/orbitchat/) · [Voz em tempo real](clients/realtime-voice/) · [SDK para Node.js](clients/node-api/) · [Exemplo de API em Python](examples/openai-compatible-api/chat_completions.py) |

Para entender como o ORBIT funciona, pergunte ao [DeepWiki](https://deepwiki.com/schmitech/orbit) “Como uma solicitação de chat vai da API até um adaptador de recuperação de informações?”. Continue a conversa com perguntas sobre o código. Consulte o [índice da documentação](docs/README.md) para ver instruções de instalação e guias de arquitetura.

## Como contribuir

São bem-vindos novos mecanismos de recuperação de informações, integrações com provedores, guias de implantação, testes, correções e documentação. Leia [CONTRIBUTING.md](CONTRIBUTING.md) e depois [abra uma issue](https://github.com/schmitech/orbit/issues) ou [inicie uma discussão](https://github.com/schmitech/orbit/discussions).

[Remsy Schmilinsky](https://www.linkedin.com/in/remsy/) mantém o projeto.

## Licença

O ORBIT é distribuído sob a [licença Apache 2.0](LICENSE).
