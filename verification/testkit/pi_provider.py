"""Run scripted product tests through Pi's real Responses client and SDK session."""
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from threading import Thread
from unittest.mock import patch

import httpx

from engine.agent.turn import TurnStreamAssembler
from verification.testkit.pi_chat_smoke import events


@contextmanager
def pi_provider(script):
    errors = []
    requests = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            try:
                assert self.path == "/v1/responses"
                body = self.rfile.read(int(self.headers["Content-Length"]))
                payload = json.loads(body)
                requests.append(payload)
                if hasattr(script, "respond"):
                    response = script.respond(httpx.Request("POST", self.path, content=body))
                    data = response.read()
                else:
                    current = script(None) if callable(script) else script
                    stream = current.stream(messages=payload["input"], tools=payload["tools"])
                    result = TurnStreamAssembler().consume(stream)
                    calls = result.tool_calls
                    chunks = events(
                        len(requests), calls[0].name if calls else None, calls[0].arguments if calls else {},
                        False, [(c.name, c.arguments) for c in calls[1:]],
                        text=result.display_text, ids=[c.id for c in calls],
                    )
                    data = "".join(f"data: {json.dumps(item)}\n\n" for item in chunks).encode()
                self.send_response(response.status_code if hasattr(script, "respond") else 200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
            except Exception as exc:
                errors.append(exc)
                self.send_error(400)

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = Thread(target=server.serve_forever, args=(0.05,), daemon=True)
        thread.start()
        config = dict(local=False, url=f"http://127.0.0.1:{server.server_port}/v1", key="fixture",
                      addresses=["127.0.0.1"], model="scripted", api="openai-responses", context=128000, tokens=8192)
        try:
            with patch("engine.pi_host.bridge.provider", return_value=config):
                yield requests
        finally:
            server.shutdown()
            thread.join()
            if errors:
                raise errors[0]
