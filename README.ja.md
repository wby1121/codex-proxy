# codex-proxy

[CCSwitch](https://github.com)（または任意の [Codex CLI](https://github.com/openai/codex) フォーク）でOpenAI互換のLLMプロバイダを利用可能にする、単一ファイルのプロトコルプロキシです。**DeepSeek でテスト済み。** 標準的な `/v1/chat/completions` エンドポイントを提供する他のプロバイダ（Groq、Ollama、vLLM、LM Studio など）でも動作するはずですが、未検証です。

## 課題

CCSwitch が `wire_api = "responses"` を設定すると、Codex は **OpenAI Responses API** 形式でリクエストを送信します。しかし、ほとんどのLLMプロバイダは古い **Chat Completions API** 形式のみに対応しています。この2つの形式は、フィールド名（`input` vs `messages`）、コンテンツブロックタイプ（`input_text` vs `text`）、ストリーミングイベント名、ロール名、ツール構造において互換性がありません。CCSwitch を Chat Completions エンドポイントに直接向けると、404 や不可解な 400 エラーが発生します。

codex-proxy が中間に座り、リクエストとストリーミングレスポンスの双方向変換を行います。あなたは何も気にする必要はありません。

## クイックスタート

### 1. インストール

```bash
git clone https://github.com/wby1121/codex-proxy.git
cd codex-proxy
pip install -r requirements.txt
```

### 2. APIキーを設定

```bash
# Windows (PowerShell)
$env:PROXY_API_KEY="sk-your-key-here"

# Mac / Linux
export PROXY_API_KEY=sk-your-key-here
```

### 3. プロキシを起動

```bash
python server.py
```

次のように表示されます：

```
======================================================
  codex-proxy  —  CCSwitch / Codex protocol bridge
======================================================
  Listen:     http://127.0.0.1:9190
  Upstream:   https://api.deepseek.com
  API key:    ***configured***
======================================================
```

### 4. CCSwitch を設定

Codex の `config.toml`（または CCSwitch UI）で：

```toml
[model_providers.custom]
name = "custom"
wire_api = "responses"
requires_openai_auth = true
base_url = "http://127.0.0.1:9190"
```

モデル名はプロバイダが受け付けるものを設定してください（例: `deepseek-v4-pro`、`deepseek-chat`、`llama-3-70b`、`gpt-4o`）。

### 5. メッセージを送信

以上です。ターミナルには次のように表示されます：

```
[proxy] POST /responses
[proxy]   model=deepseek-v4-pro  stream=true  format=responses
[proxy] deepseek-v4-pro -> deepseek-v4-pro  msgs=12  tools=14  stream=True
[proxy] Tokens: 13907 in + 253 out = 14160 total
```

## 対応プロバイダ

プロトコルレベルでは、OpenAI互換の `/v1/chat/completions` エンドポイントを提供するすべてのプロバイダで動作します。**現在、CCSwitchとの組み合わせでエンドツーエンドのテストが完了しているのは DeepSeek のみです。** その他のプロバイダも動作するはずですが、プロバイダ固有の微調整が必要になる場合があります。

| プロバイダ | `PROXY_BASE_URL` | モデル例 |
|---|---|---|
| **DeepSeek**（デフォルト） | `https://api.deepseek.com` | `deepseek-v4-pro`、`deepseek-chat`、`deepseek-reasoner` |
| **Groq** | `https://api.groq.com/openai` | `llama-3.3-70b-versatile`、`mixtral-8x7b-32768` |
| **OpenAI** | `https://api.openai.com` | `gpt-4o`、`gpt-4.1` |
| **Ollama**（ローカル） | `http://localhost:11434` | `llama3`、`codellama`、`qwen2.5-coder` |
| **vLLM**（ローカル） | `http://localhost:8000` | デプロイしたモデル |
| **LM Studio**（ローカル） | `http://localhost:1234` | ロード済みモデル |

プロバイダを切り替えるには：

```bash
# DeepSeek の代わりに Groq を使用
export PROXY_BASE_URL=https://api.groq.com/openai
export PROXY_API_KEY=gsk_your_groq_key
python server.py
```

## 設定

すべて環境変数で設定します：

| 変数 | デフォルト | 説明 |
|---|---|---|
| `PROXY_API_KEY` | *(必須)* | プロバイダのAPIキー |
| `PROXY_BASE_URL` | `https://api.deepseek.com` | プロバイダのAPIベースURL |
| `PROXY_HOST` | `127.0.0.1` | リッスンアドレス |
| `PROXY_PORT` | `9190` | リッスンポート |
| `PROXY_VERBOSE` | `1` | `0` に設定するとリクエストボディのログを抑制 |

後方互換性: `DEEPSEEK_API_KEY` および `DEEPSEEK_BASE` はフォールバックとして引き続き認識されます。

## 変換内容

### リクエスト（Responses API → Chat Completions）

| Responses API | Chat Completions |
|---|---|
| `input`（文字列または配列） | `messages` 配列 |
| `instructions` | `messages[0]`（`role: "system"`） |
| `"developer"` ロール | `"system"` ロール |
| `input_text` コンテンツタイプ | `text` コンテンツタイプ |
| `input_image` コンテンツタイプ | `image_url` コンテンツタイプ |
| フラットツール: `{type, name, parameters}` | ネストツール: `{type: "function", function: {name, parameters}}` |
| `web_search` / `code_interpreter` / 空名のツール | フィルタリング除外 |

### ストリーミングレスポンス（Chat Completions SSE → Responses API SSE）

| Chat Completions イベント | Responses API イベント |
|---|---|
| 最初のチャンク | `response.created` + `response.in_progress` |
| `delta.content` | `response.output_text.delta` |
| `delta.tool_calls` | `response.output_item.added` + `.delta` |
| `finish_reason: "stop"` | `response.content_part.done` + `response.output_item.done` + `response.completed` |

プロキシは **Anthropic Messages API 形式**（CCSwitch を使用せず `POST /v1/messages` を送信する Claude Code フォーク向け）にも対応しています。形式は自動検出されます。

## 動作の仕組み

```
Codex CLI                    codex-proxy                     LLM プロバイダ
   |                             |                              |
   |  POST /responses            |                              |
   |  {input, instructions,      |                              |
   |   tools, stream: true}      |                              |
   |---------------------------->|                              |
   |                             |                              |
   |                             |  POST /v1/chat/completions   |
   |                             |  {messages, tools,           |
   |                             |   stream: true}              |
   |                             |----------------------------->|
   |                             |                              |
   |                             |     SSE: data: {choices...}  |
   |                             |<-----------------------------|
   |                             |                              |
   |  SSE: response.created      |                              |
   |  SSE: response.output_text. |                              |
   |        delta "こんにちは"   |                              |
   |  SSE: response.completed    |                              |
   |<----------------------------|                              |
```

## トークンコスト

セッションの最初のリクエストは大きくなる可能性があります（1万〜1.5万入力トークン）。Codex が長いシステムプロンプトと約14個のツール定義を送信するためです。同じセッション内の後続リクエストは、ツールと命令がプロバイダによってキャッシュされるため小さくなります。

コスト削減のヒント：
- より安価なモデルを使用する（`deepseek-v4-flash` は `deepseek-v4-pro` より入力トークンが約3〜5倍安価）
- 会話を集中させる——ターンが少ないほどコンテキストが小さく、コストも低減

## トラブルシューティング

### "PROXY_API_KEY not set"
プロキシを起動する前に環境変数を設定してください：
```bash
export PROXY_API_KEY=sk-your-key
python server.py
```

### "Upstream returned 400: Invalid model name"
モデル名がプロバイダの期待するものと一致しません。プロバイダのドキュメントで正しいモデルIDを確認してください（通常はすべて小文字）。プロキシはモデル名を自動的に小文字化しますが、タイプミスは修正できません。

### "Upstream returned 400: unknown variant `developer`"
古いバージョンのプロキシを使用している可能性があります。最新版に更新してください——`developer` → `system` のロールマッピングは組み込み済みです。

### "Reconnecting... 5/5" のリトライループ
通常、プロキシが 502 を返し、Codex がそれを一時的なエラーと見なしてリトライしていることが原因です。現在のバージョンでは永続的なエラーに対して 422 を返します（リトライなし）。それでもリトライループが発生する場合は、プロキシ端末で実際のエラーを確認してください。

### プロキシ端末に何も表示されない
Codex がプロキシに到達していません。以下を確認してください：
1. プロキシが起動していますか？ `curl http://127.0.0.1:9190/health`
2. CCSwitch の `base_url` が `http://127.0.0.1:9190` に設定されていますか？
3. CCSwitch の設定を上書きする `ANTHROPIC_BASE_URL` 環境変数が存在しませんか？削除してください。

## ライセンス

MIT

---

*[English](README.md) | [简体中文](README.zh-CN.md) | 日本語*
