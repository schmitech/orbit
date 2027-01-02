<div align="center">
  <a href="https://orbit.schmitech.ca/?utm_source=github&utm_medium=readme&utm_campaign=try_orbit&utm_content=logo">
    <img src="https://github.com/user-attachments/assets/565d48af-1dc5-49cb-a1d4-77f4e696662c" alt="ORBIT" width="160" />
  </a>

  # ORBIT

  <p><a href="README.md" lang="en">English</a> · <a href="README.zh-CN.md" lang="zh-CN">简体中文</a> · <a href="README.es.md" lang="es">Español</a> · <a href="README.fr.md" lang="fr">Français</a> · <strong>日本語</strong> · <a href="README.de.md" lang="de">Deutsch</a> · <a href="README.pt-BR.md" lang="pt-BR">Português (Brasil)</a> · <a href="README.ko.md" lang="ko">한국어</a></p>

  **Open Retrieval-Based Inference Toolkit**

  **OpenAI 互換の単一のエンドポイントから、データベース、ドキュメント、API を横断して質問できます。**
  ORBIT は、検索拡張生成（RAG）、AI エージェント、自然言語によるデータ検索に対応したセルフホスト型 AI ゲートウェイです。ローカルでもクラウドでもモデルを利用できます。

  <p>
    <a href="#クイックスタート">クイックスタート</a>
    &nbsp;·&nbsp;
    <a href="#活用シーン">活用シーン</a>
    &nbsp;·&nbsp;
    <a href="#その他のデモ">その他のデモ</a>
    &nbsp;·&nbsp;
    <a href="docs/">ドキュメント（英語）</a>
  </p>
</div>

<p align="center">
  <a href="https://github.com/schmitech/orbit/stargazers"><img src="https://img.shields.io/github/stars/schmitech/orbit?style=social" alt="GitHub のスター数" /></a>
  <a href="https://github.com/schmitech/orbit/releases/latest"><img src="https://img.shields.io/github/v/release/schmitech/orbit?label=release" alt="最新リリース" /></a>
  <a href="https://opensource.org/licenses/Apache-2.0"><img src="https://img.shields.io/badge/license-Apache--2.0-blue" alt="Apache 2.0 ライセンス" /></a>
  <a href="https://deepwiki.com/schmitech/orbit"><img src="https://img.shields.io/badge/Ask-DeepWiki-0077B5" alt="ORBIT のソースコードについて DeepWiki に質問" /></a>
</p>

<br/>

<p align="center">
  <strong>ORBIT 管理画面</strong>
  <br />
  <img width="700" alt="ORBIT の管理画面でリソースの使用状況、API キー、ユーザー、監査ログ、MCP ツールを確認" src="https://github.com/user-attachments/assets/9d56a174-fbf1-4caa-887b-691c4f1b07a7" />
  <br />
  <sub>導入直後から本番環境で使えます。リソースの監視、API キー、ユーザー、監査ログ、MCP ツールの管理を一つの画面に集約。すべて無料で利用できます。</sub>
  <br />
</p>

<p align="center">
  ⭐ ORBIT が気に入ったら、<strong><a href="https://github.com/schmitech/orbit">GitHub でスターを付けてください</a></strong>。<br />
  スターが増えると、ほかの開発者が ORBIT を見つけやすくなり、メンテナーの励みにもなります。
</p>

## その他のデモ

<details>
<summary><strong>データやドキュメントへの質問、複数モデルの併用、MCP、意思決定のデモを見る</strong></summary>

<br/>

<p align="center">
  <strong>データについて質問する</strong>
  <br />
  <img width="700" alt="ORBIT が接続先のデータを分析し、質問に回答する様子" src="https://github.com/user-attachments/assets/1f6f7cdd-992f-4ba0-93f0-030cfc9fff65" />
  <br />
  <sub>普段の言葉で質問して、接続したデータを調べ、傾向や新たな発見を探ります。</sub>
  <br />
</p>

<br/>

<p align="center">
  <strong>ドキュメントや画像について質問する</strong>
  <br />
  <img width="700" alt="アップロードしたドキュメントや画像に関する質問に ORBIT のマルチモーダルエージェントが回答" src="https://github.com/user-attachments/assets/8526017b-756c-420d-b880-8ebe1a5dd33e" />
  <br />
  <sub>ファイルをアップロードして自然言語で質問すると、ドキュメントや画像から答えを見つけられます。</sub>
  <br />
</p>

<br/>

<p align="center">
  <strong>複数のモデルに同時に質問して回答を照らし合わせる</strong>
  <br />
  <img width="700" alt="ORBIT が複数のモデルとデータソースに同時に問い合わせ、結果を関連付けて成果物を生成" src="https://github.com/user-attachments/assets/54c79988-e8ae-4990-824e-208d365d6bab" />
  <br />
  <sub>複数のモデルとの対話と並行して、複数のデータソースから情報を取得します。結果を組み合わせて知見を引き出し、成果物を生成します。このデモでは、複数のモデルとスキルを使い、<a href="docs/tutorial/customer-360-cross-adapter.md">Customer 360 で複数のアダプターを連携させる方法</a>を紹介します。</sub>
  <br />
</p>

<br/>

<p align="center">
  <strong>エージェントを MCP ツールに接続する</strong>
  <br />
  <img width="700" alt="MCP ツールの呼び出し" src="https://github.com/user-attachments/assets/2e3ea9a0-d0fa-4592-a8fd-7a210fccfdc5" />
  <br />
  <sub>MCP サーバーを一元管理し、ORBIT クライアントから MCP ツールを呼び出せます。</sub>
  <br />
</p>

<br/>

<p align="center">
  <strong>AI によるリアルタイムの意思決定</strong>
  <br />
  <img width="700" alt="ドライビングゲーム Decision Car Simulation で ORBIT が走行車線を選択する様子" src="https://github.com/user-attachments/assets/cc4d9839-263b-4632-b0a2-770b90121e57" />
  <br />
  <sub>状況に応じた判断を確率付きの構造化データとしてすばやく取得し、リクエストの振り分け、チケットの優先順位付け、コンテンツのモデレーションに活用できます。</sub>
  <br />
</p>

</details>

## クイックスタート

<!-- **[Try the ORBIT Sandbox →](https://orbit.schmitech.ca/)** The quickest way to see what ORBIT can do: explore interactive demos in your browser, with no installation or account required. -->

Docker を起動してから、次のコマンドで付属のローカルモデルを使って ORBIT を起動します。API キーは不要です。

```bash
docker pull schmitech/orbit-ollama:latest
docker run -d --name orbit \
  -p 127.0.0.1:5173:5173 -p 127.0.0.1:3000:3000 \
  -v orbit-data:/orbit/data \
  -v orbit-models:/orbit/models \
  schmitech/orbit-ollama:latest
```

初回起動時はモデルのダウンロードに数分かかります。進捗は `docker logs -f orbit` で確認できます。

[OrbitChat](http://localhost:5173) を開くと、チャットやドキュメントのアップロードができます。OpenAI SDK（`pip install openai`）を使って ORBIT を呼び出すこともできます。

```python
from openai import OpenAI

client = OpenAI(
    base_url="http://localhost:3000/v1",
    api_key="default-key",
    # セッションは作成時の API キーに紐づきます。キーを変更した場合は新しい ID を使ってください。
    default_headers={"X-Session-ID": "simple-chat-demo"},
)

response = client.chat.completions.create(
    model="simple-chat",
    messages=[{"role": "user", "content": "一文で挨拶してください。"}],
)
print(response.choices[0].message.content)
```

次に、[自分のデータを接続](docs/tutorial/connecting-your-own-data.md)してみましょう。

### その他の起動方法

<details>
<summary><strong>Docker で llama.cpp、OpenAI、Gemini、OpenRouter、Cohere を使う</strong></summary>

各ビルド済みイメージには ORBIT サーバーと Web UI の OrbitChat が含まれ、PDF、Word、Excel、画像、Markdown ファイルについて質問できます。次の中から **1 つ**選んでください。

| 種類 | イメージ | 必要なもの |
| :--- | :--- | :--- |
| **Ollama** | `schmitech/orbit-ollama:latest` | Ollama を同梱。ローカル推論に API キーは不要です。 |
| **llama.cpp (CPU)** | `schmitech/orbit-llamacpp:latest` | llama.cpp を同梱。ローカル推論に API キーは不要です。 |
| **llama.cpp (NVIDIA GPU)** | `orbit-llamacpp-cuda`（未公開） | [自分でビルド](docker/FLAVOR_IMAGES_PLAYBOOK.md#the-cuda-image)してください。NVIDIA GPU と NVIDIA Container Toolkit が必要です。 |
| **OpenAI** | `schmitech/orbit-openai:latest` | シェルで環境変数 `OPENAI_API_KEY` をエクスポートします。 |
| **Gemini** | `schmitech/orbit-gemini:latest` | シェルで環境変数 `GOOGLE_API_KEY` をエクスポートします。 |
| **OpenRouter** | `schmitech/orbit-openrouter:latest` | シェルで環境変数 `OPENROUTER_API_KEY` をエクスポートします。無料モデルもあります。 |
| **Cohere** | `schmitech/orbit-cohere:latest` | シェルで環境変数 `COHERE_API_KEY` をエクスポートします。 |

ダウンロードのたびに最新のセキュリティ修正が適用されるよう、公開するタグは `:latest` のみです。

クラウド版はシェルの環境変数から API キーを読み取ります。`export` 行の値を自分のキーに置き換え、`-e` の後には変数の**名前**を指定してください。`-e sk-...` のようにキーを直接指定すると、`requires OPENAI_API_KEY to be set` と表示されてコンテナが終了します。その場合は `docker rm -f orbit` を実行してから再試行してください。

**llama.cpp (CPU)**

```bash
docker pull schmitech/orbit-llamacpp:latest
docker run -d --name orbit \
  -p 127.0.0.1:5173:5173 -p 127.0.0.1:3000:3000 \
  -v orbit-data:/orbit/data \
  -v orbit-models:/orbit/models \
  schmitech/orbit-llamacpp:latest
```

初回起動時に合計約 4.2 GB のモデルをダウンロードします。チャットと画像処理には Gemma 4 E2B、ドキュメント検索には `nomic-embed-text` を使います。別の GGUF モデルを使うには、`-e LLAMACPP_MODEL_URL=<.gguf ファイルの URL>` を追加し、画像処理用ファイルを `-e LLAMACPP_MMPROJ_URL=<URL>` で指定します。ファイルがない場合は `-e LLAMACPP_MMPROJ_URL=` と指定してください。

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

別の種類のコンテナをすでに起動している場合は、先に `docker rm -f orbit` で削除してください。データは `orbit-data` ボリュームに残ります。

起動が完了したら [OrbitChat](http://localhost:5173) を開き、チャットを始めるかドキュメントをアップロードします。API は [http://localhost:3000](http://localhost:3000) で利用できます。ドキュメントチャット用アダプターには付属の API キー `multimodal` を使います。

[管理画面](http://localhost:3000/admin)にログインするには、`docker logs orbit | grep -A3 "one-time admin password"` を実行して、自動生成されたユーザー名とパスワードをコンテナのログで確認してください。

起動状況は `docker logs -f orbit` で確認できます。データは `orbit-data` に保存されます。Ollama 版と llama.cpp 版では、ダウンロードしたモデルも `orbit-models` に保存されます。

詳しくは [Docker ガイド](docker/README.md#flavor-images-recommended-pull-and-run)をご覧ください。

</details>

<details>
<summary><strong>Docker 版の管理画面にログインする</strong></summary>

[管理画面](http://localhost:3000/admin)へのログインには、デプロイ時に一度だけ生成される管理者パスワードを使います。イメージには含まれていないため、コンテナのログから取得してください。

```bash
docker logs orbit | grep -A3 "one-time admin password"
```

次のような出力を探してください。

```text
Generated a one-time admin password for this deployment (not stored anywhere else):
  username: admin
  password: <generated password>
```

パスワードは保存しておいてください。コンテナを削除するとログは消えますが、管理者アカウントは `orbit-data` ボリュームに残ります。

</details>

<details>
<summary><strong>Docker を使わずにローカルで実行する</strong></summary>

**前提条件**　Python 3.12 以上とダウンロード用のインターネット接続が必要です。[Ollama](https://ollama.com/) をインストールして起動しておきます。必要に応じて別のターミナルで `ollama serve` を実行してください。Windows の場合は[インストールガイド](install/windows.md)をご覧ください。

```bash
curl -LO https://github.com/schmitech/orbit/releases/download/v2.5.6/orbit-2.5.6.tar.gz
tar -xzf orbit-2.5.6.tar.gz && cd orbit-2.5.6
./install/setup.sh --profile default

ollama pull gemma4:e2b
# ファイル用およびマルチモーダル用のアダプターに必要なモデル
ollama pull nomic-embed-text

./bin/orbit.sh start
./bin/orbit.sh status
```

[管理画面](http://localhost:3000/admin)を開き、ユーザー名 `admin` とパスワード `ChangeMe!2026` でログインします。

### 最初のメッセージを送信する

動作確認には、リリースに同梱されている `simple-chat` アダプター用の API キー `default-key` を使えます。

```bash
curl -X POST http://localhost:3000/v1/chat \
  -H 'Content-Type: application/json' \
  -H 'X-API-Key: default-key' \
  -H 'X-Session-ID: readme-smoke-test' \
  -d '{
    "messages": [
      {"role": "user", "content": "一文で挨拶してください。"}
    ],
    "stream": false
  }'
```

OpenAI SDK（`pip install openai`）も利用できます。

```python
from openai import OpenAI

client = OpenAI(
    base_url="http://localhost:3000/v1",
    api_key="default-key",
    # セッションは作成時の API キーに紐づきます。キーを変更した場合は新しい ID を使ってください。
    default_headers={"X-Session-ID": "simple-chat-demo"},
)

response = client.chat.completions.create(
    model="simple-chat",  # ORBIT のアダプター名。既定の AI モデルはアダプターごとに変更できます。
    messages=[{"role": "user", "content": "一文で挨拶してください。"}],
)
print(response.choices[0].message.content)
```

API キーの作成手順は[初めてのチャット](docs/tutorial/first-chat.md)をご覧ください。コンテナを使う場合は [Docker クイックスタート](docker/README.md#flavor-images-recommended-pull-and-run)に進んでください。

</details>

<details>
<summary><strong>モデルとデータソースを設定する</strong></summary>

既定では Ollama の `gemma4-e2b-cpu` プリセットを使います。対応するモデルは `gemma4:e2b` です。

- **サーバー設定**は [`config/config.yaml`](config/config.yaml) で変更します。
- **プロバイダー**を [`config/inference.yaml`](config/inference.yaml) で有効にし、`.env` に認証情報を設定します。システム全体またはアダプターごとにプロバイダーを選択できます。
- **Ollama のプリセット**は [`config/ollama.yaml`](config/ollama.yaml) で設定します。
- **データやツール**に接続するアダプターは [`config/adapters.yaml`](config/adapters.yaml) と [`config/adapters/`](config/adapters/) で設定します。まずは[アダプターガイド](docs/adapters/adapters.md)や[インテントテンプレート](examples/intent-templates/)をご覧ください。

インストールの確認、ファイル検索の設定、API キーの管理については[事前準備](docs/tutorial/before-you-start.md)をご覧ください。

</details>

<details>
<summary><strong>ターミナルやブラウザーでチャットする</strong></summary>

ターミナルでは [orbit-cli](clients/orbit-cli/) を使います（Node.js 20 以上が必要です）。

```bash
npm install -g @schmitech/orbit-cli@latest
orbit-chat --url http://localhost:3000 --key default-key
```

ブラウザーを使う場合は、次のコマンドで [OrbitChat](clients/orbitchat/) を起動します。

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

[http://localhost:5173](http://localhost:5173) で OrbitChat が開きます。その他のオプションは[設定例](clients/orbitchat/orbitchat.yaml.example)をご覧ください。

</details>

## ORBIT を選ぶ理由

AI ゲートウェイ、検索エンジン、エージェントの実行環境を Apache 2.0 ライセンスの下で一つのプロジェクトにまとめました。すべての機能を無料で利用できます。

| 機能 | できること |
| :--- | :--- |
| **データ連携** | YAML で設定したアダプターを通じてファイル、SQL・NoSQL データベース、ベクトルストア、API を検索できます。ハイブリッド検索と再ランキングに対応し、SQL と HTTP のアダプターでは前の回答を踏まえた追加質問もできます。 |
| **モデルの選択** | OpenAI 互換の共通 API からローカルやクラウドのモデルを利用でき、障害時には別のプロバイダーに切り替えられます。[モデルの自動選択](docs/adapters/auto-model-selection.md)を使うと、簡単なリクエストは安価または高速なモデルに、難しいものは高性能なモデルに振り分けられます。 |
| **タスクを実行するエージェント** | [MCP ツール](docs/tutorial/mcp-tool-calling.md)を接続できます。[OAuth ログインが必要なサーバー](docs/adapters/mcp-agent.md)にも対応しています。リクエストを専門スキルに振り分け、A2A や非同期メッセージでエージェント同士を連携させられます。 |
| **マルチモーダル対応** | ドキュメントや画像の処理、音声アプリの開発、画像・音声・動画の生成ができます。 |
| **独自のチャットアプリ** | [TypeScript/JavaScript クライアント](clients/node-api/)を使って、ストリーミング、ファイルのアップロード、会話履歴、入力補完、フィードバックに対応したアプリを開発できます。 |
| **リアルタイムの意思決定** | 構造化された選択肢、はい・いいえの回答、スコアを確率付きで取得し、リクエストの振り分け、トリアージ、モデレーションに活用できます。 |
| **自社環境での運用** | オンプレミスやプライベートクラウドで運用できます。ローカルモデルを使えば、外部から物理的に隔離された環境にも導入できます。 |
| **コスト管理** | 全体またはモデル、ユーザー、API キーごとに日次・週次・月次の予算を設定できます。費用がしきい値を超えると[署名付き Webhook 通知](docs/token-usage-and-cost-tracking.md#cost-alerts)を受け取れます。 |
| **セキュリティと運用** | シングルサインオン（SSO）、ロールベースのアクセス制御、個人識別情報（PII）の検出、モデレーション、利用上限、監査ログ、コスト見積もりに対応し、日常の運用に使える管理画面を備えています。 |

ORBIT の内部データ（ユーザー、API キー、プロンプト、チャット履歴、監査ログ）の保存先には **SQLite**（既定）、**PostgreSQL**、**MongoDB** のいずれかを選べます。[`config/config.yaml`](config/config.yaml) の `internal_services.backend.type` で指定します。スキーマについては [SQLite](docs/sqlite-schema.md) と [PostgreSQL](docs/postgres-schema.md) のドキュメントをご覧ください。

組織の種類やニーズ、対応する機能、試験導入のアイデアについては、[ORBIT の対象ユーザー](docs/ORBIT_AUDIENCE_MATRIX.md)をご覧ください。

## 新着情報

**2026 年 12 月**

- [予算とコスト通知](docs/token-usage-and-cost-tracking.md#cost-alerts)。全体またはプロバイダー、モデル、アダプター、ユーザー、API キーごとに日次・週次・月次の予算を設定できます。費用がしきい値を超えると署名付き Webhook で通知します。
- [ユーザー別のコスト](docs/token-usage-and-cost-tracking.md)。管理画面の Costs タブでユーザーを絞り込むと、利用モデル、日別の費用、合計額を確認できます。
- [リクエストごとの推論量の指定](docs/adapters/adapter-configuration.md#client-selectable-thinking-effort)を有効にすると、管理者が許可した範囲でクライアントがモデルの推論レベルを選択できます。
- ロール、セッション、二要素認証、API キー、アダプターに関するセキュリティ上の問題を修正しました。
- ORBIT の MCP サーバーとクライアントが MCP 2026-07-28 に対応しました。旧バージョンとの互換性も維持しています。

**2026 年 11 月**

- [ドキュメントの分割方法](docs/roadmap/chunking/chunking-strategies.md)を追加しました。階層型は検索結果に前後の文脈を加えます。文の区切りを優先する方式は長文に適しています。
- [Laya 意思決定モデル](docs/adapters/decision-models.md)は外部サービスを使わずに ORBIT 内で動作します。

各リリースの詳細は[変更履歴](CHANGELOG.md)をご覧ください。

## 活用シーン

ORBIT は次のような場合に適しています。

- 単一のエンドポイントから、SQL・NoSQL データベース、ドキュメント、API を自然言語で横断的に検索したい
- 自社のインフラで運用したい、または隔離環境でローカルモデルを利用したい
- SSO、ロールベースのアクセス制御、監査ログを無料で使いたい

全機能は[機能一覧](docs/ORBIT_CAPABILITY_MATRIX.md)で確認できます。Open WebUI をお使いの方は、[ORBIT との接続方法](docs/openwebui/openwebui-integration.md)をご覧ください。

## 関連資料

| 目的 | 参考資料（英語） |
| :--- | :--- |
| **ORBIT を学ぶ** | [チュートリアル](docs/tutorial.md) · [初めてのチャット](docs/tutorial/first-chat.md) · [HTTP API](docs/tutorial/http-apis.md) |
| **非公開データを接続する** | [ファイル](docs/adapters/file-adapter-guide.md) · [ベクトルストア](docs/vector-stores/vector_store_integration_guide.md) · [SQL](docs/sql-retriever-architecture.md) · [インテントテンプレート](examples/intent-templates/) · [アダプターの概要](docs/adapters/adapters.md) |
| **エージェントを構築する** | [MCP ツール](docs/tutorial/mcp-tool-calling.md) · [スキルの自動選択](docs/tutorial/auto-skill-routing.md) · [A2A](docs/a2a-protocol.md) · [アダプターの作成](docs/adapters/adapter-creation.md) |
| **リアルタイムで意思決定する** | [意思決定モデル](docs/adapters/decision-models.md) · [モデルの自動選択](docs/adapters/auto-model-selection.md) · [Triage Rush デモ](examples/triage-rush-game/) · [Sentiment Pulse](examples/sentiment-pulse/) |
| **本番環境で運用する** | [認証](docs/authentication.md) · [コスト追跡](docs/token-usage-and-cost-tracking.md) · [レート制限](docs/rate-limiting-architecture.md) · [耐障害性](docs/fault-tolerance/fault-tolerance-architecture.md) |
| **クライアントを使う** | [OrbitChat](clients/orbitchat/) · [リアルタイム音声](clients/realtime-voice/) · [Node.js SDK](clients/node-api/) · [Python API の使用例](examples/openai-compatible-api/chat_completions.py) |

ORBIT の仕組みを知るには、[DeepWiki](https://deepwiki.com/schmitech/orbit) に「チャットのリクエストは API から検索アダプターまでどのように届きますか？」と尋ねてみてください。コードについて続けて質問できます。セットアップ手順やアーキテクチャの解説は[ドキュメント一覧](docs/README.md)をご覧ください。

## 開発への参加

新しい検索モジュールやプロバイダー連携の追加、デプロイガイドの執筆、テスト、バグ修正、ドキュメントの改善など、さまざまな貢献を歓迎します。[CONTRIBUTING.md](CONTRIBUTING.md) を読んでから、[Issue を作成](https://github.com/schmitech/orbit/issues)するか[ディスカッションを開始](https://github.com/schmitech/orbit/discussions)してください。

メンテナーは [Remsy Schmilinsky](https://www.linkedin.com/in/remsy/) です。

## ライセンス

ORBIT は [Apache License 2.0](LICENSE) の下で公開されています。
