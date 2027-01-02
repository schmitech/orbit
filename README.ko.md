<div align="center">
  <a href="https://orbit.schmitech.ca/?utm_source=github&utm_medium=readme&utm_campaign=try_orbit&utm_content=logo">
    <img src="https://github.com/user-attachments/assets/565d48af-1dc5-49cb-a1d4-77f4e696662c" alt="ORBIT" width="160" />
  </a>

  # ORBIT

  <p><a href="README.md" lang="en">English</a> · <a href="README.zh-CN.md" lang="zh-CN">简体中文</a> · <a href="README.es.md" lang="es">Español</a> · <a href="README.fr.md" lang="fr">Français</a> · <a href="README.ja.md" lang="ja">日本語</a> · <a href="README.de.md" lang="de">Deutsch</a> · <a href="README.pt-BR.md" lang="pt-BR">Português (Brasil)</a> · <strong>한국어</strong></p>

  **Open Retrieval-Based Inference Toolkit**

  **OpenAI 호환 엔드포인트 하나로 데이터베이스, 문서, API에 걸쳐 질문하세요.**
  ORBIT은 검색 증강 생성(RAG), AI 에이전트, 자연어 데이터 조회를 지원하는 자체 호스팅형 AI 게이트웨이입니다. 로컬 모델과 클라우드 모델을 모두 사용할 수 있습니다.

  <p>
    <a href="#빠른-시작">빠른 시작</a>
    &nbsp;·&nbsp;
    <a href="#활용-사례">활용 사례</a>
    &nbsp;·&nbsp;
    <a href="#데모-더-보기">데모 더 보기</a>
    &nbsp;·&nbsp;
    <a href="docs/">영문 문서</a>
  </p>
</div>

<p align="center">
  <a href="https://github.com/schmitech/orbit/stargazers"><img src="https://img.shields.io/github/stars/schmitech/orbit?style=social" alt="GitHub 스타 수" /></a>
  <a href="https://github.com/schmitech/orbit/releases/latest"><img src="https://img.shields.io/github/v/release/schmitech/orbit?label=release" alt="최신 릴리스" /></a>
  <a href="https://opensource.org/licenses/Apache-2.0"><img src="https://img.shields.io/badge/license-Apache--2.0-blue" alt="Apache 2.0 라이선스" /></a>
  <a href="https://deepwiki.com/schmitech/orbit"><img src="https://img.shields.io/badge/Ask-DeepWiki-0077B5" alt="DeepWiki에 ORBIT 코드 질문하기" /></a>
</p>

<br/>

<p align="center">
  <strong>ORBIT 관리 콘솔</strong>
  <br />
  <img width="700" alt="ORBIT 관리 화면의 리소스 모니터링, API 키, 사용자, 감사 로그 및 MCP 도구" src="https://github.com/user-attachments/assets/9d56a174-fbf1-4caa-887b-691c4f1b07a7" />
  <br />
  <sub>처음부터 운영 환경에서 사용할 수 있습니다. 추가 비용 없이 한 화면에서 리소스를 모니터링하고 API 키, 사용자, 감사 로그, MCP 도구를 관리하세요.</sub>
  <br />
</p>

<p align="center">
  ⭐ ORBIT이 마음에 드시나요? <strong><a href="https://github.com/schmitech/orbit">GitHub에서 ORBIT에 스타를 남겨 주세요</a></strong>.<br />
  스타를 남기면 다른 개발자가 ORBIT을 발견하는 데 도움이 되고 프로젝트를 관리하는 개발자들에게도 힘이 됩니다.
</p>

## 데모 더 보기

<details>
<summary><strong>데이터 및 문서 질의응답, 다중 모델, MCP, 의사 결정 데모 보기</strong></summary>

<br/>

<p align="center">
  <strong>데이터에 질문하기</strong>
  <br />
  <img width="700" alt="연결된 소스의 데이터를 분석하고 질문에 답하는 ORBIT" src="https://github.com/user-attachments/assets/1f6f7cdd-992f-4ba0-93f0-030cfc9fff65" />
  <br />
  <sub>일상적인 표현으로 질문하면서 연결된 데이터를 탐색하고 추세와 의미 있는 패턴을 찾아보세요.</sub>
  <br />
</p>

<br/>

<p align="center">
  <strong>문서와 이미지에 관해 질문하기</strong>
  <br />
  <img width="700" alt="업로드한 문서와 이미지에 관한 질문에 답하는 ORBIT 멀티모달 에이전트" src="https://github.com/user-attachments/assets/8526017b-756c-420d-b880-8ebe1a5dd33e" />
  <br />
  <sub>파일을 업로드하고 자연어로 질문해 문서와 이미지에서 답을 찾으세요.</sub>
  <br />
</p>

<br/>

<p align="center">
  <strong>여러 모델의 답변을 동시에 비교하기</strong>
  <br />
  <img width="700" alt="여러 모델과 데이터 소스를 동시에 조회하고 결과를 종합해 산출물을 만드는 ORBIT" src="https://github.com/user-attachments/assets/54c79988-e8ae-4990-824e-208d365d6bab" />
  <br />
  <sub>여러 모델과 대화하면서 다양한 소스에서 데이터를 동시에 가져옵니다. 결과를 대조하고 종합해 의미를 파악하고 산출물을 만듭니다. <a href="docs/tutorial/customer-360-cross-adapter.md">Customer 360에서 여러 어댑터를 연동하는 예제</a>를 통해 여러 모델과 스킬을 함께 사용하는 방법을 확인하세요.</sub>
  <br />
</p>

<br/>

<p align="center">
  <strong>에이전트에 MCP 도구 연결하기</strong>
  <br />
  <img width="700" alt="MCP 도구 호출" src="https://github.com/user-attachments/assets/2e3ea9a0-d0fa-4592-a8fd-7a210fccfdc5" />
  <br />
  <sub>MCP 서버를 한곳에서 설정한 후 ORBIT 클라이언트에서 MCP 도구를 호출하세요.</sub>
  <br />
</p>

<br/>

<p align="center">
  <strong>AI를 활용한 실시간 의사 결정</strong>
  <br />
  <img width="700" alt="드라이빙 게임 Decision Car Simulation에서 차선을 선택하는 ORBIT" src="https://github.com/user-attachments/assets/cc4d9839-263b-4632-b0a2-770b90121e57" />
  <br />
  <sub>상황에 맞는 판단을 확률이 포함된 구조화된 데이터로 빠르게 받아 요청 라우팅, 지원 티켓 분류, 콘텐츠 검토에 활용할 수 있습니다.</sub>
  <br />
</p>

</details>

## 빠른 시작

<!-- **[Try the ORBIT Sandbox →](https://orbit.schmitech.ca/)** The quickest way to see what ORBIT can do: explore interactive demos in your browser, with no installation or account required. -->

Docker를 실행한 상태에서 다음 명령으로 기본 제공 로컬 모델과 함께 ORBIT을 시작하세요. API 키는 필요하지 않습니다.

```bash
docker pull schmitech/orbit-ollama:latest
docker run -d --name orbit \
  -p 127.0.0.1:5173:5173 -p 127.0.0.1:3000:3000 \
  -v orbit-data:/orbit/data \
  -v orbit-models:/orbit/models \
  schmitech/orbit-ollama:latest
```

처음 시작할 때 모델 다운로드에 몇 분이 걸릴 수 있습니다. `docker logs -f orbit`으로 진행 상황을 확인하세요.

[OrbitChat](http://localhost:5173)을 열어 대화하거나 문서를 업로드하세요. OpenAI 공식 SDK(`pip install openai`)로 ORBIT을 호출할 수도 있습니다.

```python
from openai import OpenAI

client = OpenAI(
    base_url="http://localhost:3000/v1",
    api_key="default-key",
    # 세션은 생성에 사용한 API 키에 연결됩니다. 키를 바꾸면 새 ID를 사용하세요.
    default_headers={"X-Session-ID": "simple-chat-demo"},
)

response = client.chat.completions.create(
    model="simple-chat",
    messages=[{"role": "user", "content": "한 문장으로 인사해 주세요."}],
)
print(response.choices[0].message.content)
```

다음으로 [자체 데이터를 연결해 보세요](docs/tutorial/connecting-your-own-data.md).

### 다른 실행 방법

<details>
<summary><strong>Docker에서 llama.cpp, OpenAI, Gemini, OpenRouter 또는 Cohere 사용하기</strong></summary>

빌드된 각 이미지에는 ORBIT 서버와 OrbitChat 웹 UI가 포함되어 있습니다. PDF, Word, Excel, 이미지, Markdown 파일에 관해 질문할 수 있습니다. 아래에서 **하나만** 선택하세요.

| 종류 | 이미지 | 요구 사항 |
| :--- | :--- | :--- |
| **Ollama** | `schmitech/orbit-ollama:latest` | Ollama가 포함되어 있어 API 키 없이 로컬에서 추론합니다. |
| **llama.cpp (CPU)** | `schmitech/orbit-llamacpp:latest` | llama.cpp가 포함되어 있어 API 키 없이 로컬에서 추론합니다. |
| **llama.cpp (NVIDIA GPU)** | `orbit-llamacpp-cuda`(아직 미배포) | [직접 빌드하세요](docker/FLAVOR_IMAGES_PLAYBOOK.md#the-cuda-image). NVIDIA GPU와 NVIDIA Container Toolkit이 필요합니다. |
| **OpenAI** | `schmitech/orbit-openai:latest` | 셸에서 `OPENAI_API_KEY` 환경 변수를 내보내세요. |
| **Gemini** | `schmitech/orbit-gemini:latest` | 셸에서 `GOOGLE_API_KEY` 환경 변수를 내보내세요. |
| **OpenRouter** | `schmitech/orbit-openrouter:latest` | 셸에서 `OPENROUTER_API_KEY` 환경 변수를 내보내세요. 무료 모델도 있습니다. |
| **Cohere** | `schmitech/orbit-cohere:latest` | 셸에서 `COHERE_API_KEY` 환경 변수를 내보내세요. |

이미지를 받을 때마다 최신 보안 수정 사항이 포함되도록 `:latest` 태그만 배포합니다.

클라우드 버전은 셸 환경 변수에서 API 키를 읽습니다. `export` 줄의 예시 값을 실제 키로 바꾸고 `-e` 뒤에는 변수 **이름**을 그대로 두세요. `-e sk-...`처럼 키를 직접 입력하면 `requires OPENAI_API_KEY to be set` 메시지와 함께 컨테이너가 종료됩니다. 이 경우 `docker rm -f orbit`을 실행한 후 다시 시도하세요.

**llama.cpp (CPU)**

```bash
docker pull schmitech/orbit-llamacpp:latest
docker run -d --name orbit \
  -p 127.0.0.1:5173:5173 -p 127.0.0.1:3000:3000 \
  -v orbit-data:/orbit/data \
  -v orbit-models:/orbit/models \
  schmitech/orbit-llamacpp:latest
```

처음 시작할 때 대화와 이미지 처리용 Gemma 4 E2B, 문서 검색용 `nomic-embed-text` 등 약 4.2GB의 모델을 다운로드합니다. 다른 GGUF 모델을 사용하려면 `-e LLAMACPP_MODEL_URL=<.gguf 파일 URL>`을 추가하고 `-e LLAMACPP_MMPROJ_URL=<URL>`로 비전 파일을 지정하세요. 비전 파일이 없다면 `-e LLAMACPP_MMPROJ_URL=`로 설정하세요.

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

이미 다른 버전을 시작했다면 먼저 `docker rm -f orbit`으로 컨테이너를 삭제하세요. 데이터는 `orbit-data` 볼륨에 유지됩니다.

시작이 완료되면 [OrbitChat](http://localhost:5173)을 열어 대화하거나 문서를 업로드하세요. API 주소는 [http://localhost:3000](http://localhost:3000)입니다. 문서 채팅 어댑터에는 기본 제공 API 키 `multimodal`을 사용하세요.

[관리 콘솔](http://localhost:3000/admin)에 로그인하려면 `docker logs orbit | grep -A3 "one-time admin password"`를 실행해 컨테이너 로그에서 자동 생성된 사용자 이름과 비밀번호를 확인하세요.

`docker logs -f orbit`으로 시작 과정을 확인하세요. 데이터는 `orbit-data`에 저장됩니다. Ollama와 llama.cpp 버전은 다운로드한 모델도 `orbit-models`에 보관합니다.

자세한 내용은 [Docker 가이드](docker/README.md#flavor-images-recommended-pull-and-run)를 참고하세요.

</details>

<details>
<summary><strong>Docker로 배포한 관리 콘솔에 로그인하기</strong></summary>

[관리 콘솔](http://localhost:3000/admin)에 로그인하려면 컨테이너 로그에서 관리자 비밀번호를 확인하세요. 이 비밀번호는 배포 시 한 번만 생성되며 이미지에는 포함되지 않습니다.

```bash
docker logs orbit | grep -A3 "one-time admin password"
```

다음과 같은 메시지를 찾으세요.

```text
Generated a one-time admin password for this deployment (not stored anywhere else):
  username: admin
  password: <generated password>
```

비밀번호를 따로 보관하세요. 컨테이너를 삭제하면 로그도 삭제되지만 관리자 계정은 `orbit-data` 볼륨에 남습니다.

</details>

<details>
<summary><strong>Docker 없이 로컬에서 실행하기</strong></summary>

**사전 준비**. Python 3.12 이상과 다운로드용 인터넷 연결이 필요합니다. [Ollama](https://ollama.com/)를 설치하고 실행하세요. 필요하면 별도 터미널에서 `ollama serve`를 실행하세요. Windows에서는 [설치 가이드](install/windows.md)를 따르세요.

```bash
curl -LO https://github.com/schmitech/orbit/releases/download/v2.5.6/orbit-2.5.6.tar.gz
tar -xzf orbit-2.5.6.tar.gz && cd orbit-2.5.6
./install/setup.sh --profile default

ollama pull gemma4:e2b
# 파일 어댑터와 멀티모달 어댑터에 필요한 모델
ollama pull nomic-embed-text

./bin/orbit.sh start
./bin/orbit.sh status
```

[관리 콘솔](http://localhost:3000/admin)을 열고 사용자 이름 `admin`과 비밀번호 `ChangeMe!2026`으로 로그인하세요.

### 첫 메시지 보내기

릴리스에 기본으로 포함된 `default-key`는 `simple-chat` 어댑터에 연결되어 있어 바로 테스트할 수 있습니다.

```bash
curl -X POST http://localhost:3000/v1/chat \
  -H 'Content-Type: application/json' \
  -H 'X-API-Key: default-key' \
  -H 'X-Session-ID: readme-smoke-test' \
  -d '{
    "messages": [
      {"role": "user", "content": "한 문장으로 인사해 주세요."}
    ],
    "stream": false
  }'
```

OpenAI SDK(`pip install openai`)를 사용해도 됩니다.

```python
from openai import OpenAI

client = OpenAI(
    base_url="http://localhost:3000/v1",
    api_key="default-key",
    # 세션은 생성에 사용한 API 키에 연결됩니다. 키를 바꾸면 새 ID를 사용하세요.
    default_headers={"X-Session-ID": "simple-chat-demo"},
)

response = client.chat.completions.create(
    model="simple-chat",  # ORBIT 어댑터 이름입니다. 어댑터마다 기본 AI 모델을 변경할 수 있습니다.
    messages=[{"role": "user", "content": "한 문장으로 인사해 주세요."}],
)
print(response.choices[0].message.content)
```

[첫 대화 튜토리얼](docs/tutorial/first-chat.md)을 따라 API 키를 만드세요. 컨테이너를 사용하려면 [Docker 빠른 시작](docker/README.md#flavor-images-recommended-pull-and-run)을 참고하세요.

</details>

<details>
<summary><strong>모델과 데이터 소스 설정하기</strong></summary>

기본 설정은 Ollama의 `gemma4-e2b-cpu` 프리셋을 사용하며, 이 프리셋은 `gemma4:e2b` 모델을 가리킵니다.

- **서버 설정**은 [`config/config.yaml`](config/config.yaml)에서 변경합니다.
- [`config/inference.yaml`](config/inference.yaml)에서 **모델 제공업체**를 활성화하고 `.env`에 인증 정보를 설정한 뒤 시스템 전체 또는 어댑터별로 제공업체를 선택합니다.
- **Ollama 프리셋**은 [`config/ollama.yaml`](config/ollama.yaml)에서 설정합니다.
- **데이터와 도구**를 연결하려면 [`config/adapters.yaml`](config/adapters.yaml)과 [`config/adapters/`](config/adapters/)에서 어댑터를 설정하세요. [어댑터 가이드](docs/adapters/adapters.md)나 [의도 템플릿](examples/intent-templates/)부터 살펴보세요.

설치 확인, 파일 검색 설정, API 키 관리 방법은 [시작하기 전에](docs/tutorial/before-you-start.md)를 참고하세요.

</details>

<details>
<summary><strong>터미널이나 브라우저에서 채팅하기</strong></summary>

터미널에서 [orbit-cli](clients/orbit-cli/)를 사용하세요(Node.js 20 이상).

```bash
npm install -g @schmitech/orbit-cli@latest
orbit-chat --url http://localhost:3000 --key default-key
```

브라우저에서 [OrbitChat](clients/orbitchat/)을 실행할 수도 있습니다.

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

[http://localhost:5173](http://localhost:5173)에서 OrbitChat이 열립니다. 다른 옵션은 [설정 예시](clients/orbitchat/orbitchat.yaml.example)를 참고하세요.

</details>

## ORBIT을 선택하는 이유

ORBIT은 AI 게이트웨이, 검색 엔진, 에이전트 실행 환경을 Apache 2.0 라이선스의 단일 프로젝트로 제공합니다. 모든 기능을 무료로 사용할 수 있습니다.

| 기능 | 설명 |
| :--- | :--- |
| **데이터 연결** | YAML로 설정한 어댑터를 통해 파일, SQL 및 NoSQL 데이터베이스, 벡터 저장소, API를 조회하세요. 하이브리드 검색과 재순위 지정을 지원하며 SQL 및 HTTP 어댑터에서는 후속 질문도 가능합니다. |
| **모델 선택** | OpenAI 호환 API 하나로 로컬 및 클라우드 모델을 사용하고 장애 시 다른 제공업체로 전환할 수 있습니다. [자동 모델 선택](docs/adapters/auto-model-selection.md)을 통해 간단한 요청은 더 저렴하거나 빠른 모델에, 복잡한 요청은 더 강력한 모델에 보낼 수 있습니다. |
| **작업을 수행하는 에이전트** | [MCP 도구](docs/tutorial/mcp-tool-calling.md)를 연결하세요. [OAuth 로그인이 필요한 서버](docs/adapters/mcp-agent.md)도 지원합니다. 요청을 전문 스킬에 전달하고 A2A 또는 비동기 메시지로 에이전트 간 작업을 조율할 수 있습니다. |
| **멀티모달 상호작용** | 문서와 이미지를 처리하고 음성 앱을 개발하며 이미지, 오디오, 동영상을 생성할 수 있습니다. |
| **맞춤형 채팅 앱** | [TypeScript/JavaScript 클라이언트](clients/node-api/)로 응답 스트리밍, 파일 업로드, 대화 기록, 자동 완성, 피드백을 지원하는 앱을 만들 수 있습니다. |
| **실시간 의사 결정** | 구조화된 선택지, 예·아니요 답변, 점수를 확률과 함께 받아 요청 라우팅, 티켓 분류, 콘텐츠 검토에 활용하세요. |
| **자체 인프라** | 온프레미스나 프라이빗 클라우드에 직접 배포하세요. 로컬 모델을 사용하면 외부와 물리적으로 분리된 망에서도 운영할 수 있습니다. |
| **비용 관리** | 전체 시스템 또는 모델, 사용자, API 키별로 일간·주간·월간 예산을 설정하고 지출이 기준을 초과하면 [서명된 웹훅 알림](docs/token-usage-and-cost-tracking.md#cost-alerts)을 받을 수 있습니다. |
| **보안 및 운영** | 통합 인증(SSO), 역할 기반 접근 제어, 개인 식별 정보(PII) 탐지, 콘텐츠 검토, 할당량, 감사 로그, 비용 추정 기능과 일상적인 운영을 위한 관리 화면을 제공합니다. |

ORBIT은 사용자, API 키, 프롬프트, 대화 기록, 감사 로그 등 내부 데이터를 **SQLite**(기본값), **PostgreSQL**, **MongoDB** 중 하나에 저장합니다. [`config/config.yaml`](config/config.yaml)의 `internal_services.backend.type`에서 저장소를 선택하세요. 스키마는 [SQLite](docs/sqlite-schema.md) 및 [PostgreSQL](docs/postgres-schema.md) 문서를 참고하세요.

[ORBIT 대상 사용자 안내](docs/ORBIT_AUDIENCE_MATRIX.md)에서 조직 유형별 요구 사항, 관련 기능, 시범 프로젝트 아이디어를 확인하세요.

## 새로운 소식

**2026년 12월**

- [예산 및 비용 알림](docs/token-usage-and-cost-tracking.md#cost-alerts). 전체 시스템 또는 제공업체, 모델, 어댑터, 사용자, API 키별로 일간·주간·월간 예산을 설정할 수 있습니다. 지출이 기준을 넘으면 서명된 웹훅으로 알림을 받습니다.
- [사용자별 비용](docs/token-usage-and-cost-tracking.md). 관리 콘솔의 Costs 탭에서 사용자별로 필터링해 사용 모델, 일별 비용, 총액을 확인할 수 있습니다.
- [요청별 추론 강도 설정](docs/adapters/adapter-configuration.md#client-selectable-thinking-effort)을 활성화하면 클라이언트가 관리자가 허용한 범위 안에서 모델의 추론 강도를 선택할 수 있습니다.
- 역할, 세션, 2단계 인증, API 키, 어댑터 관련 보안 문제를 수정했습니다.
- ORBIT의 MCP 서버와 클라이언트 모두 MCP 2026-07-28을 지원하며 이전 버전과도 호환됩니다.

**2026년 11월**

- 새로운 [문서 분할 방식](docs/roadmap/chunking/chunking-strategies.md)을 추가했습니다. 계층형 분할은 검색된 각 구절에 주변 문맥을 더하며 문장 우선 분할은 긴 글에 적합합니다.
- [Laya 의사 결정 모델](docs/adapters/decision-models.md)은 외부 서비스 없이 ORBIT 안에서 실행됩니다.

모든 릴리스의 변경 사항은 [변경 이력](CHANGELOG.md)에서 확인하세요.

## 활용 사례

다음과 같은 경우에 ORBIT을 활용할 수 있습니다.

- 하나의 엔드포인트에서 자연어로 SQL 및 NoSQL 데이터베이스, 문서, API를 조회하려는 경우
- 자체 인프라에서 운영하거나 격리된 망에서 로컬 모델을 사용하려는 경우
- 유료 요금제 없이 SSO, 역할 기반 접근 제어, 감사 로그를 사용하려는 경우

전체 기능은 [기능 비교표](docs/ORBIT_CAPABILITY_MATRIX.md)를 참고하세요. 이미 Open WebUI를 사용 중이라면 [ORBIT에 연결해 보세요](docs/openwebui/openwebui-integration.md).

## 더 알아보기

| 목표 | 관련 자료(영문) |
| :--- | :--- |
| **ORBIT 배우기** | [튜토리얼](docs/tutorial.md) · [첫 대화](docs/tutorial/first-chat.md) · [HTTP API](docs/tutorial/http-apis.md) |
| **비공개 데이터 연결** | [파일](docs/adapters/file-adapter-guide.md) · [벡터 저장소](docs/vector-stores/vector_store_integration_guide.md) · [SQL](docs/sql-retriever-architecture.md) · [의도 템플릿](examples/intent-templates/) · [어댑터 시스템 개요](docs/adapters/adapters.md) |
| **에이전트 개발** | [MCP 도구](docs/tutorial/mcp-tool-calling.md) · [자동 스킬 라우팅](docs/tutorial/auto-skill-routing.md) · [A2A](docs/a2a-protocol.md) · [어댑터 만들기](docs/adapters/adapter-creation.md) |
| **실시간 의사 결정** | [의사 결정 모델](docs/adapters/decision-models.md) · [자동 모델 선택](docs/adapters/auto-model-selection.md) · [Triage Rush 데모](examples/triage-rush-game/) · [Sentiment Pulse](examples/sentiment-pulse/) |
| **운영 환경 배포** | [인증](docs/authentication.md) · [비용 추적](docs/token-usage-and-cost-tracking.md) · [요청 속도 제한](docs/rate-limiting-architecture.md) · [내결함성](docs/fault-tolerance/fault-tolerance-architecture.md) |
| **클라이언트 사용** | [OrbitChat](clients/orbitchat/) · [실시간 음성](clients/realtime-voice/) · [Node.js SDK](clients/node-api/) · [Python API 예제](examples/openai-compatible-api/chat_completions.py) |

ORBIT의 작동 원리를 알아보려면 [DeepWiki](https://deepwiki.com/schmitech/orbit)에 “채팅 요청이 API에서 검색 어댑터까지 어떻게 전달되나요?”라고 질문해 보세요. 코드에 대해 추가 질문도 할 수 있습니다. 설치 방법과 아키텍처 가이드는 [문서 색인](docs/README.md)에서 확인하세요.

## 기여하기

새 검색 모듈과 제공업체 연동, 배포 가이드, 테스트, 버그 수정, 문서 개선 등 다양한 기여를 환영합니다. [CONTRIBUTING.md](CONTRIBUTING.md)를 읽고 [이슈를 등록](https://github.com/schmitech/orbit/issues)하거나 [토론을 시작](https://github.com/schmitech/orbit/discussions)하세요.

[Remsy Schmilinsky](https://www.linkedin.com/in/remsy/)가 이 프로젝트를 관리합니다.

## 라이선스

ORBIT은 [Apache License 2.0](LICENSE)에 따라 배포됩니다.
