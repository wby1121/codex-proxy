# codex-proxy

一个单文件协议代理，让 [CCSwitch](https://github.com)（或任意 [Codex CLI](https://github.com/openai/codex) fork）可以使用 OpenAI 兼容的 LLM 供应商。**已在 DeepSeek 上完整测试通过。**理论上支持所有提供标准 `/v1/chat/completions` 端点的供应商（Groq、Ollama、vLLM、LM Studio 等），但未经逐一验证。

## 问题

CCSwitch 设置 `wire_api = "responses"` 后，Codex 发出的请求是 **OpenAI Responses API** 格式。但大多数 LLM 供应商只接受旧的 **Chat Completions API** 格式。两种格式在字段名（`input` vs `messages`）、内容块类型（`input_text` vs `text`）、流式事件名、角色名称、工具结构上都不兼容。直接把 CCSwitch 指向 Chat Completions 端点会得到 404 或一连串晦涩的 400 错误。

codex-proxy 坐在中间，双向翻译请求和流式响应——你不用管这些。

## 快速开始

### 1. 安装

```bash
git clone https://github.com/wby1121/codex-proxy.git
cd codex-proxy
pip install -r requirements.txt
```

### 2. 设置 API 密钥

```bash
# Windows (PowerShell)
$env:PROXY_API_KEY="sk-你的密钥"

# Mac / Linux
export PROXY_API_KEY=sk-你的密钥
```

### 3. 启动代理

```bash
python server.py
```

你应该看到：

```
======================================================
  codex-proxy  —  CCSwitch / Codex protocol bridge
======================================================
  Listen:     http://127.0.0.1:9190
  Upstream:   https://api.deepseek.com
  API key:    ***configured***
======================================================
```

### 4. 配置 CCSwitch

在 Codex 的 `config.toml`（或 CCSwitch 界面）中：

```toml
[model_providers.custom]
name = "custom"
wire_api = "responses"
requires_openai_auth = true
base_url = "http://127.0.0.1:9190"
```

模型名填供应商支持的即可（例如 `deepseek-v4-pro`、`deepseek-chat`、`qwen2.5-coder`）。

### 5. 发送消息

搞定了。终端会显示：

```
[proxy] POST /responses
[proxy]   model=deepseek-v4-pro  stream=true  format=responses
[proxy] deepseek-v4-pro -> deepseek-v4-pro  msgs=12  tools=14  stream=True
[proxy] Tokens: 13907 in + 253 out = 14160 total
```

## 支持的供应商

协议层面适用于所有 OpenAI 兼容 `/v1/chat/completions` 端点的供应商。**目前已完整测试的只有 DeepSeek。**其余供应商（Groq、Ollama、vLLM、LM Studio 等）理论上可用，但个别供应商的返回格式差异可能需要微调。

| 供应商 | `PROXY_BASE_URL` | 模型示例 |
|---|---|---|
| **DeepSeek**（默认） | `https://api.deepseek.com` | `deepseek-v4-pro`、`deepseek-chat`、`deepseek-reasoner` |
| **Groq** | `https://api.groq.com/openai` | `llama-3.3-70b-versatile`、`mixtral-8x7b-32768` |
| **OpenAI** | `https://api.openai.com` | `gpt-4o`、`gpt-4.1` |
| **Ollama**（本地） | `http://localhost:11434` | `llama3`、`codellama`、`qwen2.5-coder` |
| **vLLM**（本地） | `http://localhost:8000` | 你的部署模型 |
| **LM Studio**（本地） | `http://localhost:1234` | 已加载的模型 |

切换供应商：

```bash
# 换成 Groq
export PROXY_BASE_URL=https://api.groq.com/openai
export PROXY_API_KEY=gsk_你的groq密钥
python server.py
```

## 配置

全部通过环境变量设置：

| 变量 | 默认值 | 说明 |
|---|---|---|
| `PROXY_API_KEY` | *(必填)* | 供应商的 API 密钥 |
| `PROXY_BASE_URL` | `https://api.deepseek.com` | 供应商的 API 基础 URL |
| `PROXY_HOST` | `127.0.0.1` | 监听地址 |
| `PROXY_PORT` | `9190` | 监听端口 |
| `PROXY_VERBOSE` | `1` | 设为 `0` 关闭请求体日志 |

向后兼容：`DEEPSEEK_API_KEY` 和 `DEEPSEEK_BASE` 仍然有效作为回退。

## 翻译细节

### 请求（Responses API → Chat Completions）

| Responses API | Chat Completions |
|---|---|
| `input`（字符串或数组） | `messages` 数组 |
| `instructions` | `messages[0]`，`role: "system"` |
| `"developer"` 角色 | `"system"` 角色 |
| `input_text` 内容类型 | `text` 内容类型 |
| `input_image` 内容类型 | `image_url` 内容类型 |
| 扁平工具：`{type, name, parameters}` | 嵌套工具：`{type: "function", function: {name, parameters}}` |
| `web_search` / `code_interpreter` / 空名称工具 | 被过滤掉 |

### 流式响应（Chat Completions SSE → Responses API SSE）

| Chat Completions 事件 | Responses API 事件 |
|---|---|
| 第一个数据块 | `response.created` + `response.in_progress` |
| `delta.content` | `response.output_text.delta` |
| `delta.tool_calls` | `response.output_item.added` + `.delta` |
| `finish_reason: "stop"` | `response.content_part.done` + `response.output_item.done` + `response.completed` |

代理同时支持 **Anthropic Messages API 格式**（用于不使用 CCSwitch 的 Claude Code fork，发送 `POST /v1/messages`）。格式自动检测。

## 工作原理

```
Codex CLI                    codex-proxy                    LLM 供应商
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
   |        delta "你好"         |                              |
   |  SSE: response.completed    |                              |
   |<----------------------------|                              |
```

## Token 成本

会话中的首次请求可能很大（1 万到 1.5 万输入 token），因为 Codex 发送了一个很长的系统提示词和大约 14 个工具定义。同一次会话中的后续请求较小，因为工具和指令会被供应商缓存。

省钱建议：
- 使用更便宜的模型（`deepseek-v4-flash` 的输入价格约为 `deepseek-v4-pro` 的 1/3 到 1/5）
- 保持对话聚焦——轮次越少，上下文越小，越便宜

## 故障排查

### "PROXY_API_KEY not set"
启动代理前先设置环境变量：
```bash
export PROXY_API_KEY=sk-你的密钥
python server.py
```

### "Upstream returned 400: Invalid model name"
模型名与供应商支持的不符。查看供应商文档获取正确的模型 ID（通常是全小写）。代理会自动将模型名转为小写，但不能修正拼写错误。

### "Upstream returned 400: unknown variant `developer`"
你可能在用旧版本的代理。更新到最新版——`developer` → `system` 的角色映射已内置。

### "Reconnecting... 5/5" 重连循环
通常是因为代理返回了 502，Codex 将其视为临时错误并重试。当前版本对永久错误返回 422（不重试）。如果仍然看到重连循环，检查代理终端的实际错误信息。

### 代理终端没有任何日志
Codex 没有连接到代理。检查：
1. 代理在运行吗？`curl http://127.0.0.1:9190/health`
2. CCSwitch 的 `base_url` 是否设为 `http://127.0.0.1:9190`？
3. 是否有 `ANTHROPIC_BASE_URL` 环境变量覆盖了 CCSwitch 的设置？删除它。

## 许可证

MIT

---

*[English](README.md) | 简体中文 | [日本語](README.ja.md)*
