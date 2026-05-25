# codex-proxy

A single-file protocol proxy that lets [CCSwitch](https://github.com) (or any [Codex CLI](https://github.com/openai/codex) fork) use OpenAI-compatible LLM providers. **Tested with DeepSeek.** Should work with any provider that exposes a standard `/v1/chat/completions` endpoint — Groq, Ollama, vLLM, LM Studio — but your mileage may vary.

## The Problem

CCSwitch sets `wire_api = "responses"`, which makes Codex send requests in **OpenAI Responses API** format. But most LLM providers only accept the older **Chat Completions API** format. The two formats differ in field names (`input` vs `messages`), content block types (`input_text` vs `text`), streaming event names, role vocabulary, and tool structures. Directly pointing CCSwitch at a Chat Completions endpoint gives you a 404 or a stream of obscure 400 errors.

codex-proxy sits in the middle and translates everything in both directions — requests and streaming responses — so you don't have to think about it.

## Quick Start

### 1. Install

```bash
git clone https://github.com/wby1121/codex-proxy.git
cd codex-proxy
pip install -r requirements.txt
```

### 2. Set your API key

```bash
# Windows (PowerShell)
$env:PROXY_API_KEY="sk-your-key-here"

# Mac / Linux
export PROXY_API_KEY=sk-your-key-here
```

### 3. Start the proxy

```bash
python server.py
```

You should see:

```
======================================================
  codex-proxy  —  CCSwitch / Codex protocol bridge
======================================================
  Listen:     http://127.0.0.1:9190
  Upstream:   https://api.deepseek.com
  API key:    ***configured***
======================================================
```

### 4. Configure CCSwitch

In your Codex `config.toml` (or CCSwitch UI):

```toml
[model_providers.custom]
name = "custom"
wire_api = "responses"
requires_openai_auth = true
base_url = "http://127.0.0.1:9190"
```

Set your model to whatever your provider accepts (e.g. `deepseek-v4-pro`, `deepseek-chat`, `llama-3-70b`, `gpt-4o`).

### 5. Send a message

That's it. Your terminal should show:

```
[proxy] POST /responses
[proxy]   model=deepseek-v4-pro  stream=true  format=responses
[proxy] deepseek-v4-pro -> deepseek-v4-pro  msgs=12  tools=14  stream=True
[proxy] Tokens: 13907 in + 253 out = 14160 total
```

## Supported Providers

Protocol-wise, the proxy works with any provider that speaks OpenAI-compatible `/v1/chat/completions`. **Currently only DeepSeek has been tested end-to-end with CCSwitch.** The rest should work — the translation is standard — but minor provider-specific quirks (different SSE terminators, non-standard finish reasons, etc.) may need small patches.

| Provider | `PROXY_BASE_URL` | Model examples |
|---|---|---|
| **DeepSeek** (default) | `https://api.deepseek.com` | `deepseek-v4-pro`, `deepseek-chat`, `deepseek-reasoner` |
| **Groq** | `https://api.groq.com/openai` | `llama-3.3-70b-versatile`, `mixtral-8x7b-32768` |
| **OpenAI** | `https://api.openai.com` | `gpt-4o`, `gpt-4.1` |
| **Ollama** (local) | `http://localhost:11434` | `llama3`, `codellama`, `qwen2.5-coder` |
| **vLLM** (local) | `http://localhost:8000` | your deployed model |
| **LM Studio** (local) | `http://localhost:1234` | loaded model |

To switch providers, set `PROXY_BASE_URL`:

```bash
# Use Groq instead of DeepSeek
export PROXY_BASE_URL=https://api.groq.com/openai
export PROXY_API_KEY=gsk_your_groq_key
python server.py
```

## Configuration

All settings via environment variables:

| Variable | Default | Description |
|---|---|---|
| `PROXY_API_KEY` | *(required)* | Your provider's API key |
| `PROXY_BASE_URL` | `https://api.deepseek.com` | Provider's API base URL |
| `PROXY_HOST` | `127.0.0.1` | Listen address |
| `PROXY_PORT` | `9190` | Listen port |
| `PROXY_VERBOSE` | `1` | Set to `0` to suppress request body logging |

Backward compatibility: `DEEPSEEK_API_KEY` and `DEEPSEEK_BASE` are still recognized as fallbacks.

## What It Translates

### Requests (Responses API → Chat Completions)

| Responses API | Chat Completions |
|---|---|
| `input` (string or array) | `messages` array |
| `instructions` | `messages[0]` with `role: "system"` |
| `"developer"` role | `"system"` role |
| `input_text` content type | `text` content type |
| `input_image` content type | `image_url` content type |
| Flat tools: `{type, name, parameters}` | Nested tools: `{type: "function", function: {name, parameters}}` |
| `web_search` / `code_interpreter` / empty-name tools | Filtered out |

### Streaming Responses (Chat Completions SSE → Responses API SSE)

| Chat Completions event | Responses API event |
|---|---|
| First chunk | `response.created` + `response.in_progress` |
| `delta.content` | `response.output_text.delta` |
| `delta.tool_calls` | `response.output_item.added` + `.delta` |
| `finish_reason: "stop"` | `response.content_part.done` + `response.output_item.done` + `response.completed` |

The proxy also handles **Anthropic Messages API format** (for Claude Code forks that don't use CCSwitch and send `POST /v1/messages`). It detects the format automatically.

## How It Works

```
Codex CLI                    codex-proxy                   LLM Provider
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
   |        delta "Hello"        |                              |
   |  SSE: response.completed    |                              |
   |<----------------------------|                              |
```

## Token Costs

The first request in a session can be large (10k-15k input tokens) because Codex sends a long system prompt and ~14 tool definitions. Subsequent requests in the same conversation are smaller since the tools and instructions are cached by the provider.

To reduce costs:
- Use a cheaper model (`deepseek-v4-flash` is ~3-5x cheaper than `deepseek-v4-pro` for input tokens)
- Keep conversations focused — fewer turns = less context = cheaper

## Troubleshooting

### "PROXY_API_KEY not set"
Set the environment variable before starting the proxy:
```bash
export PROXY_API_KEY=sk-your-key
python server.py
```

### "Upstream returned 400: Invalid model name"
Your model name doesn't match what the provider expects. Check their docs for correct model IDs (often lowercase). The proxy lowercases model names automatically, but can't fix typos.

### "Upstream returned 400: unknown variant `developer`"
You're likely on an older version of this proxy. Update to the latest — the `developer` → `system` role mapping is built in.

### "Reconnecting... 5/5" loop in Codex
This usually means the proxy returned a 502, which Codex treats as a transient error and retries. The current version returns 422 for permanent errors (no retries). If you still see retry loops, check the proxy terminal for the actual error.

### Nothing appears in the proxy terminal
Codex isn't reaching the proxy. Check:
1. Is the proxy running? `curl http://127.0.0.1:9190/health`
2. Is CCSwitch `base_url` set to `http://127.0.0.1:9190`?
3. Do you have an `ANTHROPIC_BASE_URL` environment variable that overrides the CCSwitch setting? Remove it.

## License

MIT

---

*English | [简体中文](README.zh-CN.md) | [日本語](README.ja.md)*
