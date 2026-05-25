"""
codex-proxy — Protocol proxy for CCSwitch / Codex CLI
========================================================

Translates OpenAI Responses API requests (used by Codex with wire_api="responses")
into standard Chat Completions API calls. Also handles Anthropic Messages API format
for other Claude Code forks.

One file, two dependencies. Run it, point CCSwitch at it, done.

Usage:
    export PROXY_API_KEY=sk-xxx              # required
    export PROXY_BASE_URL=https://api.deepseek.com  # optional, default: DeepSeek
    python server.py

CCSwitch config:
    base_url = "http://127.0.0.1:9190"
    wire_api = "responses"
"""

import json
import os
import uuid
import sys
import traceback
from flask import Flask, request, Response, stream_with_context
import requests

# ---------------------------------------------------------------------------
# Configuration (all via environment variables)
# ---------------------------------------------------------------------------

LISTEN_HOST = os.environ.get("PROXY_HOST", "127.0.0.1")
LISTEN_PORT = int(os.environ.get("PROXY_PORT", "9190"))

# API target: where requests are forwarded to
PROXY_API_KEY = os.environ.get("PROXY_API_KEY") or os.environ.get("DEEPSEEK_API_KEY") or ""
PROXY_BASE_URL = os.environ.get("PROXY_BASE_URL") or os.environ.get("DEEPSEEK_BASE") or "https://api.deepseek.com"

# Verbose logging (set to "0" or "false" to suppress request bodies in logs)
VERBOSE = os.environ.get("PROXY_VERBOSE", "1").lower() not in ("0", "false", "no")

app = Flask(__name__)


# ===================================================================
#  Format: Responses API  ->  Chat Completions
# ===================================================================
#  Codex with wire_api="responses" sends OpenAI Responses API format.
#  Most LLM providers (DeepSeek, Groq, Ollama, vLLM, ...) only
#  accept Chat Completions format.  This function bridges the gap.

def responses_to_chat(body):
    """
    Convert an OpenAI Responses API request body into a Chat Completions body.

    Key differences handled:
      - "input" / "instructions"  ->  "messages" (with system role)
      - "developer" role          ->  "system" (DeepSeek rejects "developer")
      - "input_text" / "input_image" content types  ->  "text" / "image_url"
      - Tools: flat Responses format  ->  nested Chat Completions format
      - Empty-name tools (web_search etc.) are filtered out
    """

    oai = {
        "model": _lower(body.get("model", "")),
        "stream": body.get("stream", False),
        "messages": [],
    }

    # ---- system prompt ----
    instructions = body.get("instructions", "")
    if instructions:
        oai["messages"].append({"role": "system", "content": str(instructions)})

    # ---- conversation messages ----
    for item in _iter_input(body.get("input")):
        oai["messages"].append(item)

    # Fallback: ensure at least one user message exists
    if not oai["messages"]:
        oai["messages"].append({"role": "user", "content": "Hello"})

    # ---- tools ----
    tools = body.get("tools", [])
    cleaned = _convert_tools(tools)
    if cleaned:
        oai["tools"] = cleaned
    if body.get("tool_choice"):
        oai["tool_choice"] = body["tool_choice"]

    # ---- misc params ----
    _copy_if_set(body, oai, "max_tokens")
    _copy_if_set(body, oai, "max_output_tokens", "max_tokens")
    _copy_if_set(body, oai, "temperature")
    _copy_if_set(body, oai, "top_p")
    if body.get("stop_sequences"):
        oai["stop"] = body["stop_sequences"]

    return oai


# ===================================================================
#  Format: Anthropic Messages  ->  Chat Completions
# ===================================================================
#  For generic Claude Code forks that still use Anthropic wire format.

def anthropic_to_chat(body):
    oai = {
        "model": body.get("model", "").lower(),
        "stream": body.get("stream", False),
        "messages": _convert_anthropic_messages(body.get("messages", []), body.get("system")),
    }
    tools = _convert_anthropic_tools(body.get("tools", []))
    if tools:
        oai["tools"] = tools
        tc = body.get("tool_choice")
        if tc:
            oai["tool_choice"] = _convert_anthropic_tool_choice(tc)
    _copy_if_set(body, oai, "max_tokens")
    _copy_if_set(body, oai, "temperature")
    _copy_if_set(body, oai, "top_p")
    if body.get("stop_sequences"):
        oai["stop"] = body["stop_sequences"]
    return oai


# ===================================================================
#  Helpers
# ===================================================================

def _lower(s):
    return s.lower() if isinstance(s, str) else s


def _copy_if_set(src, dst, src_key, dst_key=None):
    if dst_key is None:
        dst_key = src_key
    val = src.get(src_key)
    if val is not None:
        dst[dst_key] = val


ROLE_MAP = {"developer": "system"}

CONTENT_TYPE_MAP = {
    "input_text": "text",
    "input_image": "image_url",
    "output_text": "text",
}


def _iter_input(inp):
    """Yield message dicts from Responses API 'input' field."""
    if isinstance(inp, str):
        yield {"role": "user", "content": inp}
    elif isinstance(inp, list):
        for item in inp:
            if isinstance(item, dict) and "role" in item:
                msg = dict(item)
                msg["role"] = ROLE_MAP.get(msg.get("role", "user"), msg.get("role", "user"))
                msg["content"] = _normalize_content(msg.get("content", ""))
                yield msg
            elif isinstance(item, dict):
                yield {"role": "user", "content": json.dumps(item)}
            else:
                yield {"role": "user", "content": str(item)}


def _normalize_content(content):
    """Remap Responses API content block types to Chat Completions types."""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        result = []
        for block in content:
            if isinstance(block, dict):
                b = dict(block)
                old = b.get("type", "")
                if old in CONTENT_TYPE_MAP:
                    b["type"] = CONTENT_TYPE_MAP[old]
                    if old == "input_image" and "image_url" not in b:
                        b["image_url"] = {"url": b.get("url", "")}
                result.append(b)
            else:
                result.append(block)
        return result
    return content


def _convert_tools(tools):
    """Convert Responses API tools to Chat Completions tool format. Filter invalids."""
    out = []
    for tool in tools:
        if tool.get("type", "") != "function":
            continue
        fn = tool.get("function", tool)
        name = (fn.get("name") or "").strip()
        if not name:
            continue
        out.append({
            "type": "function",
            "function": {
                "name": name,
                "description": fn.get("description", ""),
                "parameters": fn.get("parameters", {"type": "object", "properties": {}}),
            },
        })
    return out or None


def _convert_anthropic_messages(messages, system_prompt=None):
    oai_msgs = []
    if system_prompt:
        text = system_prompt
        if isinstance(system_prompt, list):
            text = "\n".join(b.get("text", "") for b in system_prompt if b.get("type") == "text")
        if text.strip():
            oai_msgs.append({"role": "system", "content": text})
    for msg in messages:
        role = msg.get("role", "user")
        oai_role = "assistant" if role == "assistant" else "user"
        content = msg.get("content", "")
        if isinstance(content, list):
            oai_msgs.extend(_flatten_anthropic_content(content, oai_role))
        else:
            oai_msgs.append({"role": oai_role, "content": str(content)})
    return oai_msgs


def _flatten_anthropic_content(blocks, role):
    texts, tools = [], []
    for b in blocks:
        t = b.get("type", "")
        if t == "text":
            texts.append(b.get("text", ""))
        elif t == "tool_use":
            tools.append({
                "id": b.get("id", str(uuid.uuid4())),
                "type": "function",
                "function": {"name": b.get("name", ""), "arguments": json.dumps(b.get("input", {}))},
            })
        elif t == "tool_result":
            texts.append(json.dumps({
                "tool_use_id": b.get("tool_use_id", ""),
                "content": b.get("content", ""),
                "is_error": b.get("is_error", False),
            }))
        elif t == "image":
            src = b.get("source", {})
            if src.get("type") == "base64":
                texts.append(f"data:{src.get('media_type','image/png')};base64,{src.get('data','')}")
    result = []
    if tools:
        result.append({"role": role, "content": "\n".join(texts) if texts else None, "tool_calls": tools})
    else:
        result.append({"role": role, "content": "\n".join(texts) if texts else ""})
    return result


def _convert_anthropic_tools(tools):
    if not tools:
        return None
    return [{
        "type": "function",
        "function": {
            "name": t.get("name", ""),
            "description": t.get("description", ""),
            "parameters": t.get("input_schema", {"type": "object", "properties": {}}),
        },
    } for t in tools]


def _convert_anthropic_tool_choice(tc):
    if isinstance(tc, dict) and tc.get("type") == "tool":
        return {"type": "function", "function": {"name": tc.get("name", "")}}
    if tc in ("any", "auto"):
        return "auto"
    return tc


# ===================================================================
#  Streaming converters
# ===================================================================

def chat_stream_to_responses_sse(resp, model):
    """Chat Completions SSE  ->  OpenAI Responses API SSE."""
    rid = _uid("resp")
    iid = _uid("item")
    text_buf = ""
    finish_reason = None
    prompt_tokens = 0
    completion_tokens = 0
    started = False
    tool_calls = {}

    for line in resp.iter_lines(decode_unicode=True):
        if not line or not line.startswith("data:"):
            continue
        data_str = line[5:].strip()
        if data_str == "[DONE]":
            break
        try:
            chunk = json.loads(data_str)
        except json.JSONDecodeError:
            continue

        choices = chunk.get("choices", [])
        if not choices:
            continue
        choice = choices[0]
        delta = choice.get("delta", {})

        if not started:
            started = True
            yield _sse("response.created", {"type": "response.created", "response": _resp_stub(rid, model, "in_progress")})
            yield _sse("response.in_progress", {"type": "response.in_progress", "response": _resp_stub(rid, model, "in_progress")})
            yield _sse("response.output_item.added", {"type": "response.output_item.added", "item": {"id": iid, "type": "message", "role": "assistant", "content": []}, "output_index": 0})
            yield _sse("response.content_part.added", {"type": "response.content_part.added", "part": {"type": "output_text", "text": ""}, "item_id": iid, "output_index": 0, "content_index": 0})

        text = delta.get("content", "")
        if text:
            text_buf += text
            yield _sse("response.output_text.delta", {"type": "response.output_text.delta", "delta": text, "item_id": iid, "output_index": 0, "content_index": 0})

        if delta.get("tool_calls"):
            for tc in delta["tool_calls"]:
                idx = tc.get("index", 0)
                if idx not in tool_calls:
                    fiid = _uid("item")
                    tool_calls[idx] = {"id": tc.get("id", ""), "name": "", "arguments": "", "item_id": fiid}
                    yield _sse("response.output_item.added", {"type": "response.output_item.added", "item": {"id": fiid, "type": "function_call", "name": "", "arguments": ""}, "output_index": idx + 1})
                tci = tool_calls[idx]
                if tc.get("id"):
                    tci["id"] = tc["id"]
                fn = tc.get("function", {})
                if fn.get("name"):
                    tci["name"] = fn["name"]
                    yield _sse("response.output_item.delta", {"type": "response.output_item.delta", "delta": {"name": fn["name"]}, "item_id": tci["item_id"], "output_index": idx + 1})
                if fn.get("arguments"):
                    tci["arguments"] += fn["arguments"]
                    yield _sse("response.output_item.delta", {"type": "response.output_item.delta", "delta": {"arguments": fn["arguments"]}, "item_id": tci["item_id"], "output_index": idx + 1})

        usage = chunk.get("usage")
        if usage:
            prompt_tokens = usage.get("prompt_tokens", prompt_tokens)
            completion_tokens = usage.get("completion_tokens", completion_tokens)

        fr = choice.get("finish_reason")
        if fr:
            finish_reason = fr

    # Finalize text output
    yield _sse("response.content_part.done", {"type": "response.content_part.done", "part": {"type": "output_text", "text": text_buf}, "item_id": iid, "output_index": 0, "content_index": 0})
    yield _sse("response.output_item.done", {"type": "response.output_item.done", "item": {"id": iid, "type": "message", "role": "assistant", "content": [{"type": "output_text", "text": text_buf}]}, "output_index": 0})

    for idx, tc in tool_calls.items():
        args = {}
        try:
            args = json.loads(tc["arguments"])
        except Exception:
            pass
        yield _sse("response.output_item.done", {"type": "response.output_item.done", "item": {"id": tc["item_id"], "type": "function_call", "call_id": tc["id"], "name": tc["name"], "arguments": args}, "output_index": idx + 1})

    status = "completed" if finish_reason not in ("length", "content_filter") else "incomplete"
    yield _sse("response.completed", {"type": "response.completed", "response": {"id": rid, "object": "response", "status": status, "model": model, "output": [], "usage": {"input_tokens": prompt_tokens, "output_tokens": completion_tokens, "total_tokens": prompt_tokens + completion_tokens}}})
    _log_usage(prompt_tokens, completion_tokens)


def chat_stream_to_anthropic_sse(resp, model):
    """Chat Completions SSE  ->  Anthropic Messages SSE."""
    mid = _uid("msg")
    cid = _uid("cnt")
    finish_reason = None
    prompt_tokens = 0
    completion_tokens = 0
    started = False
    tool_calls_buf = {}

    for line in resp.iter_lines(decode_unicode=True):
        if not line or not line.startswith("data:"):
            continue
        data_str = line[5:].strip()
        if data_str == "[DONE]":
            break
        try:
            chunk = json.loads(data_str)
        except json.JSONDecodeError:
            continue
        choices = chunk.get("choices", [])
        if not choices:
            continue
        choice = choices[0]
        delta = choice.get("delta", {})

        if not started:
            started = True
            yield _sse("message_start", {"type": "message_start", "message": {"id": mid, "type": "message", "role": "assistant", "model": model, "content": [], "stop_reason": None, "stop_sequence": None, "usage": {"input_tokens": 0, "output_tokens": 0}}})
            yield _sse("content_block_start", {"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": ""}})

        if delta.get("tool_calls"):
            for tc in delta["tool_calls"]:
                idx = tc.get("index", 0)
                if idx not in tool_calls_buf:
                    tool_calls_buf[idx] = {"id": "", "name": "", "arguments": ""}
                if tc.get("id"):
                    tool_calls_buf[idx]["id"] = tc["id"]
                fn = tc.get("function", {})
                if fn.get("name"):
                    tool_calls_buf[idx]["name"] = fn["name"]
                if fn.get("arguments"):
                    tool_calls_buf[idx]["arguments"] += fn["arguments"]
            continue

        text = delta.get("content", "")
        if text:
            yield _sse("content_block_delta", {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": text}})

        usage = chunk.get("usage")
        if usage:
            prompt_tokens = usage.get("prompt_tokens", prompt_tokens)
            completion_tokens = usage.get("completion_tokens", completion_tokens)

        fr = choice.get("finish_reason")
        if fr:
            finish_reason = fr

    if tool_calls_buf:
        yield _sse("content_block_stop", {"type": "content_block_stop", "index": 0})
        for idx, tc in tool_calls_buf.items():
            yield _sse("content_block_start", {"type": "content_block_start", "index": idx + 1, "content_block": {"type": "tool_use", "id": tc["id"], "name": tc["name"], "input": {}}})
            yield _sse("content_block_delta", {"type": "content_block_delta", "index": idx + 1, "delta": {"type": "input_json_delta", "partial_json": tc["arguments"]}})
            yield _sse("content_block_stop", {"type": "content_block_stop", "index": idx + 1})
    else:
        yield _sse("content_block_stop", {"type": "content_block_stop", "index": 0})

    fr_map = {"stop": "end_turn", "length": "max_tokens", "tool_calls": "tool_use"}
    yield _sse("message_delta", {"type": "message_delta", "delta": {"stop_reason": fr_map.get(finish_reason, finish_reason or "end_turn"), "stop_sequence": None}, "usage": {"input_tokens": prompt_tokens, "output_tokens": completion_tokens, "cache_creation_input_tokens": 0, "cache_read_input_tokens": 0}})
    yield _sse("message_stop", {"type": "message_stop"})
    _log_usage(prompt_tokens, completion_tokens)


# ===================================================================
#  Utilities
# ===================================================================

def _uid(prefix):
    return f"{prefix}_{uuid.uuid4().hex[:24]}"


def _sse(event, data):
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


def _resp_stub(rid, model, status):
    return {"id": rid, "object": "response", "status": status, "model": model, "output": []}


def _log_usage(prompt, completion):
    print(f"[proxy] Tokens: {prompt} in + {completion} out = {prompt + completion} total")


# ===================================================================
#  Flask app
# ===================================================================

@app.before_request
def log_request():
    print(f"[proxy] {request.method} {request.path}")
    if VERBOSE and request.data and len(request.data) < 2000:
        try:
            body = request.get_json(silent=True)
            if body:
                model = body.get("model", "?")
                stream = body.get("stream", "?")
                fmt = "responses" if "input" in body else ("messages" if "messages" in body else "?")
                print(f"[proxy]   model={model}  stream={stream}  format={fmt}")
        except Exception:
            pass


def _handle():
    if not PROXY_API_KEY:
        return Response(json.dumps({"error": "PROXY_API_KEY not set"}), status=500, content_type="application/json")

    try:
        body = request.get_json(force=True)
    except Exception as e:
        return Response(json.dumps({"error": f"Invalid JSON: {e}"}), status=400, content_type="application/json")

    # ---- detect request format ----
    if "input" in body and "messages" not in body:
        oai_body = responses_to_chat(body)
        stream_converter = chat_stream_to_responses_sse
        original_model = oai_body["model"]
        is_stream = oai_body.get("stream", False)
    elif "messages" in body:
        oai_body = anthropic_to_chat(body)
        stream_converter = chat_stream_to_anthropic_sse
        original_model = oai_body["model"]
        is_stream = oai_body.get("stream", False)
    else:
        return Response(json.dumps({"error": "Unsupported request format. Expected 'input' or 'messages' field."}), status=400, content_type="application/json")

    print(f"[proxy] {original_model} -> {oai_body['model']}  msgs={len(oai_body.get('messages', []))}  tools={len(oai_body.get('tools') or [])}  stream={is_stream}")

    headers = {
        "Authorization": f"Bearer {PROXY_API_KEY}",
        "Content-Type": "application/json",
        "Accept": "text/event-stream" if is_stream else "application/json",
    }

    url = f"{PROXY_BASE_URL.rstrip('/')}/v1/chat/completions"

    try:
        if is_stream:
            resp = requests.post(url, json=oai_body, headers=headers, stream=True, timeout=300)
            if resp.status_code != 200:
                err = resp.text[:500]
                print(f"[proxy] Upstream error {resp.status_code}: {err}")
                return Response(json.dumps({"type": "error", "error": {"type": "api_error", "message": f"Upstream returned {resp.status_code}: {err}"}}), status=422 if resp.status_code == 400 else 502, content_type="application/json")

            def generate():
                try:
                    yield from stream_converter(resp, original_model)
                except Exception as e:
                    print(f"[proxy] Stream error: {e}")
                    traceback.print_exc()

            return Response(stream_with_context(generate()), content_type="text/event-stream", headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

        else:
            resp = requests.post(url, json=oai_body, headers=headers, timeout=300)
            if resp.status_code != 200:
                err = resp.text[:500]
                print(f"[proxy] Upstream error {resp.status_code}: {err}")
                return Response(json.dumps({"type": "error", "error": {"type": "api_error", "message": f"Upstream returned {resp.status_code}: {err}"}}), status=422 if resp.status_code == 400 else 502, content_type="application/json")

            data = resp.json()
            return Response(json.dumps(_build_nonstream_response(data, original_model), ensure_ascii=False), content_type="application/json")

    except requests.exceptions.Timeout:
        return Response(json.dumps({"error": "Upstream request timed out"}), status=504, content_type="application/json")
    except requests.exceptions.ConnectionError as e:
        return Response(json.dumps({"error": f"Connection error: {e}"}), status=502, content_type="application/json")


def _build_nonstream_response(oai_resp, model):
    """Build a simple non-streaming response (Anthropic-style for Messages API)."""
    choice = oai_resp.get("choices", [{}])[0]
    msg = choice.get("message", {})
    text = msg.get("content", "")
    usage = oai_resp.get("usage", {})
    return {
        "id": _uid("msg"),
        "type": "message",
        "role": "assistant",
        "model": model,
        "content": [{"type": "text", "text": text}],
        "stop_reason": "end_turn" if choice.get("finish_reason") in (None, "stop") else choice.get("finish_reason"),
        "stop_sequence": None,
        "usage": {
            "input_tokens": usage.get("prompt_tokens", 0),
            "output_tokens": usage.get("completion_tokens", 0),
        },
    }


# ---- Routes ----

@app.route("/responses", methods=["POST"])
@app.route("/v1/responses", methods=["POST"])
@app.route("/v1/messages", methods=["POST"])
@app.route("/v1/messages/<path:_>", methods=["POST"])
@app.route("/anthropic/responses", methods=["POST"])
def proxy():
    return _handle()


@app.route("/health")
def health():
    return {"status": "ok", "provider": PROXY_BASE_URL, "configured": bool(PROXY_API_KEY)}


@app.route("/")
def index():
    return "<h2>codex-proxy</h2><p>Running. Endpoint: <code>POST /responses</code></p>"


# ===================================================================
#  Entry point
# ===================================================================

if __name__ == "__main__":
    print("=" * 54)
    print("  codex-proxy  —  CCSwitch / Codex protocol bridge")
    print("=" * 54)
    print(f"  Listen:     http://{LISTEN_HOST}:{LISTEN_PORT}")
    print(f"  Upstream:   {PROXY_BASE_URL}")
    print(f"  API key:    {'***configured***' if PROXY_API_KEY else '*** MISSING ***'}")
    print("=" * 54)
    print()
    if not PROXY_API_KEY:
        print("  Set PROXY_API_KEY environment variable to your provider's API key.")
        print('    Windows:  $env:PROXY_API_KEY="sk-..."')
        print("    Mac/Linux: export PROXY_API_KEY=sk-...")
        print()
    print("  CCSwitch config:")
    print("    base_url = \"http://127.0.0.1:9190\"")
    print('    wire_api = "responses"')
    print()

    app.run(host=LISTEN_HOST, port=LISTEN_PORT, debug=False)
