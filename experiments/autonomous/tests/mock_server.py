import http.server
import json
import socketserver
import threading


class MockOpenAIServer:
    """Deterministic OpenAI Chat Completions server (streaming + non-streaming)."""

    def __init__(self) -> None:
        self.scenario = None
        self.requests: list[dict] = []
        self._step = 0
        self.tokens = 0
        self._lock = threading.Lock()
        self._httpd = _ReusableTCPServer(("127.0.0.1", 0), self._make_handler())
        self.port = self._httpd.server_address[1]
        self._thread = threading.Thread(target=self._httpd.serve_forever, daemon=True)

    def start(self) -> str:
        self._thread.start()
        return f"http://127.0.0.1:{self.port}/v1"

    def close(self) -> None:
        self._httpd.shutdown()
        self._httpd.server_close()

    def set_scenario(self, fn) -> None:
        with self._lock:
            self.scenario = fn
            self.requests = []
            self._step = 0
            self.tokens = 0

    def _make_handler(self):
        parent = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                length = int(self.headers.get("Content-Length", "0"))
                body = json.loads(self.rfile.read(length).decode("utf-8"))
                with parent._lock:
                    parent._step += 1
                    step = parent._step
                    parent.requests.append(body)
                    fn = parent.scenario
                decision = fn(step, body)
                if decision["kind"] == "invalid_request":
                    self.send_response(400)
                    self.send_header("Content-Type", "application/json")
                    self.end_headers()
                    self.wfile.write(b'{"error":{"message":"synthetic stage failure","code":"INVALID_REQUEST"}}')
                    return
                stream = bool(body.get("stream"))
                usage = {"prompt_tokens": 120 + step * 10, "completion_tokens": 25, "total_tokens": 145 + step * 10}
                parent.tokens += usage["total_tokens"]
                model = body.get("model", "pem-mock")
                cid = f"chatcmpl-pem-{step}"

                if not stream:
                    if decision["kind"] == "tool_calls":
                        msg = {
                            "role": "assistant",
                            "content": None,
                            "tool_calls": [
                                {
                                    "id": tc["id"],
                                    "type": "function",
                                    "function": {
                                        "name": tc["name"],
                                        "arguments": json.dumps(tc["arguments"], ensure_ascii=False),
                                    },
                                }
                                for tc in decision["calls"]
                            ],
                        }
                        finish = "tool_calls"
                    else:
                        msg = {"role": "assistant", "content": decision["text"]}
                        finish = "stop"
                    payload = json.dumps(
                        {
                            "id": cid,
                            "object": "chat.completion",
                            "created": 1700000000,
                            "model": model,
                            "choices": [{"index": 0, "message": msg, "finish_reason": finish}],
                            "usage": usage,
                        },
                        ensure_ascii=False,
                    ).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(payload)))
                    self.end_headers()
                    self.wfile.write(payload)
                    return

                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream; charset=utf-8")
                self.send_header("Cache-Control", "no-cache")
                self.end_headers()

                def send_chunk(obj: dict) -> None:
                    data = f"data: {json.dumps(obj, ensure_ascii=False)}\n\n".encode("utf-8")
                    self.wfile.write(data)
                    self.wfile.flush()

                base = {"id": cid, "object": "chat.completion.chunk", "created": 1700000000, "model": model}
                if decision["kind"] == "tool_calls":
                    tc_deltas = [
                        {
                            "index": idx,
                            "id": tc["id"],
                            "type": "function",
                            "function": {
                                "name": tc["name"],
                                "arguments": json.dumps(tc["arguments"], ensure_ascii=False),
                            },
                        }
                        for idx, tc in enumerate(decision["calls"])
                    ]
                    send_chunk({**base, "choices": [{"index": 0, "delta": {"role": "assistant", "tool_calls": tc_deltas}, "finish_reason": None}]})
                    send_chunk({**base, "choices": [{"index": 0, "delta": {}, "finish_reason": "tool_calls"}]})
                else:
                    send_chunk({**base, "choices": [{"index": 0, "delta": {"role": "assistant", "content": decision["text"]}, "finish_reason": None}]})
                    send_chunk({**base, "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]})

                send_chunk({**base, "choices": [], "usage": usage})
                self.wfile.write(b"data: [DONE]\n\n")
                self.wfile.flush()

        return Handler


class _ReusableTCPServer(socketserver.TCPServer):
    allow_reuse_address = True
