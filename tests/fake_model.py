"""A scripted model server for protocol tests. It does no engineering.

It speaks Anthropic Messages (server-sent events) and OpenAI Chat Completions,
and is strict where the real APIs are: it refuses edited history, unanswered
tool calls, unknown content fields, sampling parameters and forced tools. Tests
import `serve(policy)`; CI runs it as a script behind `kit check`, where
`kit_policy` plays the kit's own smoke tasks.
"""

from __future__ import annotations

import hashlib
import json
import re
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Callable

FIELDS = {
    "text": {"type", "text", "citations"},
    "thinking": {"type", "thinking", "signature"},
    "tool_use": {"type", "id", "name", "input", "caller"},
    "tool_result": {"type", "tool_use_id", "content", "is_error"},
    "image": {"type", "source"},
}


class Bad(Exception):
    pass


def strip(value: Any) -> Any:
    """Drops cache marks, which are not part of the conversation."""
    if isinstance(value, dict):
        return {k: strip(v) for k, v in value.items() if k != "cache_control"}
    return [strip(v) for v in value] if isinstance(value, list) else value


def sign(body: dict[str, Any], messages: list[Any]) -> str:
    seed = json.dumps([strip(body.get("system")), strip(body.get("tools")), strip(messages)], sort_keys=True)
    return hashlib.sha256(seed.encode()).hexdigest()


def check_claude(body: dict[str, Any]) -> None:
    for key in ("temperature", "top_p", "top_k"):
        if key in body:
            raise Bad(f"{key} is not supported")
    if body.get("thinking", {}).get("type") != "adaptive":
        raise Bad("thinking must be adaptive")
    if body.get("tool_choice", {}).get("type") not in ("auto", "none"):
        raise Bad("forced tool_choice is not supported")
    if json.dumps(body).count('"cache_control"') > 4:
        raise Bad("at most 4 cache_control blocks")
    messages = body["messages"]
    if messages[0]["role"] != "user" or messages[-1]["role"] != "user":
        raise Bad("the conversation must start and end with a user message")
    open_calls: set[str] = set()
    for i, m in enumerate(messages):
        blocks = m["content"]
        for b in blocks:
            extra = set(b) - FIELDS.get(b["type"], set()) - {"cache_control"}
            if extra:
                raise Bad(f"messages.{i}: extra inputs are not permitted: {sorted(extra)}")
            if b["type"] == "text" and not b["text"].strip():
                raise Bad(f"messages.{i}: text content blocks must be non-empty")
            if b["type"] == "thinking" and b["signature"] != sign(body, messages[:i]):
                raise Bad(f"messages.{i}: thinking block does not match the conversation that produced it")
        answered = {b["tool_use_id"] for b in blocks if b["type"] == "tool_result"}
        if open_calls != answered:
            raise Bad(f"messages.{i}: tool_use ids without a tool_result: {open_calls ^ answered}")
        kinds = [b["type"] for b in blocks]
        if "tool_result" in kinds and "text" in kinds and kinds.index("text") < kinds.index("tool_result"):
            raise Bad("tool_result blocks must come first")
        open_calls = {b["id"] for b in blocks if b["type"] == "tool_use"}


def view(body: dict[str, Any]) -> dict[str, Any]:
    """Reduces a request of either API to what a policy needs."""
    tools = [t.get("name") or t["function"]["name"] for t in body.get("tools") or []]
    system, first, results, notes, turns = "", "", [], [], 0
    if isinstance(body.get("system"), list):
        system = body["system"][0]["text"]

    def texts(content: Any) -> str:
        if isinstance(content, str):
            return content
        return "\n".join(b.get("text", "") for b in content or [] if b.get("type") == "text")

    for m in body["messages"]:
        content = m.get("content")
        if m["role"] == "system":
            system = texts(content)
        elif m["role"] == "assistant":
            turns += 1
        elif m["role"] == "tool":
            results.append(texts(content))
        else:
            if isinstance(content, list):
                results += [texts(b["content"]) for b in content if b.get("type") == "tool_result"]
            note = texts(content)
            first = first or note
            notes.append(note)
    choice = body.get("tool_choice")
    return {
        "system": system, "first": first, "results": results, "last": notes[-1] if notes else "", "turns": turns,
        "tools": tools, "may_call": (choice.get("type") if isinstance(choice, dict) else choice) != "none",
        "raw": body,
    }


def say(text: str = "", *calls: tuple[str, dict[str, Any]], stop: str = "") -> dict[str, Any]:
    return {"text": text, "calls": calls, "stop": stop}


def kit_policy(v: dict[str, Any]) -> dict[str, Any]:
    """Plays the kit's smoke, MCP and cancel tasks through the harness's tools."""
    if "finish" not in v["tools"]:
        return say("OK")
    if "hello.txt" in v["first"]:
        name, content = "hello.txt", "HELLO\n"
    elif "mcp.txt" in v["first"]:
        name = "mcp.txt"
        if not v["results"]:
            return say("", ("app_call", {"tool": "apps.secret_word", "arguments": {}}))
        content = v["results"][0].strip()
    else:  # the long memo that the kit cancels
        return say("", ("bash", {"command": f"echo step {v['turns']}; sleep 5"}))
    if v["turns"] <= (name == "mcp.txt"):
        return say("", ("write_file", {"path": name, "content": content}))
    return say("", ("finish", {"summary": "done", "deliverables": [f"/app/{name}"]}))


def serve(policy: Callable[[dict[str, Any]], dict[str, Any]], port: int = 0, host: str = "127.0.0.1") -> Any:
    """Starts the server in a thread; `.requests` records every body it got."""

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *args: Any) -> None:
            pass

        def _send(self, code: int, kind: str, data: bytes) -> None:
            self.send_response(code)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def _json(self, code: int, obj: Any) -> None:
            self._send(code, "application/json", json.dumps(obj).encode())

        def do_GET(self) -> None:
            self._json(200, {"data": []})

        def do_POST(self) -> None:
            body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)))
            server.requests.append(body)
            claude = self.path.split("?")[0].endswith("/messages")
            try:
                if claude:
                    check_claude(body)
                reply = policy(view(body))
            except Bad as exc:
                server.refused.append(str(exc))
                error = {"type": "invalid_request_error", "message": str(exc)}
                return self._json(400, {"type": "error", "error": error})
            if isinstance(reply.get("status"), int):
                error = {"type": "api_error", "message": reply["text"]}
                return self._json(reply["status"], {"type": "error", "error": error})
            (self._claude if claude else self._openai)(body, reply)

        def _claude(self, body: dict[str, Any], reply: dict[str, Any]) -> None:
            n = len(server.requests)
            stop = reply["stop"] or ("tool_use" if reply["calls"] else "end_turn")
            size = len(json.dumps(body["messages"])) // 4
            usage = {
                "input_tokens": 10, "cache_read_input_tokens": size, "cache_creation_input_tokens": 0,
                "output_tokens": 5,
            }
            events: list[dict[str, Any]] = [{
                "type": "message_start",
                "message": {
                    "id": f"msg_{n}", "type": "message", "role": "assistant", "model": body["model"], "content": [],
                    "stop_reason": None, "stop_sequence": None, "usage": usage,
                },
            }]

            def block(start: dict[str, Any], *deltas: dict[str, Any]) -> None:
                i = sum(e["type"] == "content_block_start" for e in events)
                events.append({"type": "content_block_start", "index": i, "content_block": start})
                events.extend({"type": "content_block_delta", "index": i, "delta": d} for d in deltas)
                events.append({"type": "content_block_stop", "index": i})

            signature = sign(body, body["messages"])
            block({"type": "thinking", "thinking": "", "signature": ""}, {"type": "signature_delta", "signature": signature})
            if reply["text"]:
                block({"type": "text", "text": ""}, {"type": "text_delta", "text": reply["text"]})
            for k, (name, args) in enumerate(reply["calls"]):
                block(
                    {"type": "tool_use", "id": f"toolu_{n}_{k}", "name": name, "input": {}},
                    {"type": "input_json_delta", "partial_json": json.dumps(args)},
                )
            events.append({
                "type": "message_delta", "delta": {"stop_reason": stop, "stop_sequence": None},
                "usage": {"output_tokens": 50},
            })
            events.append({"type": "message_stop"})
            if reply.get("drop"):  # a stream that breaks half-way
                events = events[:3]
            if "raw" in reply:  # these events, after so many of the real ones
                keep, extra = reply["raw"]
                events = events[:keep] + extra
            data = "".join(f"event: {e['type']}\ndata: {json.dumps(e)}\n\n" for e in events)
            self._send(200, "text/event-stream", data.encode())

        def _openai(self, body: dict[str, Any], reply: dict[str, Any]) -> None:
            n = len(server.requests)
            message: dict[str, Any] = {"role": "assistant", "content": reply["text"] or None}
            if reply["calls"]:
                message["tool_calls"] = [
                    {
                        "id": f"call_{n}_{k}", "type": "function",
                        "function": {"name": name, "arguments": json.dumps(args)},
                        "extra_content": {"google": {"thought_signature": f"sig{n}"}},
                    }
                    for k, (name, args) in enumerate(reply["calls"])
                ]
            self._json(200, {
                "id": f"c{n}", "object": "chat.completion", "created": 0, "model": body["model"],
                "choices": [{
                    "index": 0, "message": message,
                    "finish_reason": reply["stop"] or ("tool_calls" if reply["calls"] else "stop"),
                }],
                "usage": {
                    "prompt_tokens": 100, "completion_tokens": 20, "total_tokens": 120,
                    "prompt_tokens_details": {"cached_tokens": 60},
                },
            })

    server = ThreadingHTTPServer((host, port), Handler)
    server.daemon_threads = True
    server.requests, server.refused = [], []  # type: ignore[attr-defined]
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


if __name__ == "__main__":
    print("scripted model: protocol tests only", flush=True)
    serve(kit_policy, int(sys.argv[1]) if len(sys.argv) > 1 else 4000, "0.0.0.0")
    threading.Event().wait()
