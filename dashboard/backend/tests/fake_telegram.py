"""A fake Telegram Bot API on 127.0.0.1 for the alerts tests: records every call, answers getUpdates from a queue
and can fail sendMessage the way Telegram does. No test ever reaches api.telegram.org."""
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

TOKEN = "123456:TEST-ONLY-fake-token"


class FakeTelegram:
    def __init__(self):
        self.calls: list[tuple[str, str, dict]] = []
        self.updates: list[dict] = []
        self.fail_send: tuple[int, str] | None = None
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format, *args):  # noqa: A002  (the base class's parameter name)
                pass

            def do_POST(self):
                _, bot, method = self.path.split("/", 2)
                n = int(self.headers.get("content-length") or 0)
                payload = json.loads(self.rfile.read(n) or b"{}")
                fake.calls.append((bot[3:], method, payload))
                status, body = fake.answer(method, payload)
                raw = json.dumps(body).encode()
                self.send_response(status)
                self.send_header("content-type", "application/json")
                self.send_header("content-length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{self.server.server_address[1]}"

    def answer(self, method: str, payload: dict) -> tuple[int, dict]:
        if method == "sendMessage":
            if self.fail_send:
                code, desc = self.fail_send
                return code, {"ok": False, "error_code": code, "description": desc}
            return 200, {"ok": True, "result": {"message_id": len(self.calls), "chat": {"id": payload["chat_id"]}}}
        if method == "getUpdates":
            offset = payload.get("offset")
            out = [u for u in self.updates if offset is None or u["update_id"] >= offset]
            return 200, {"ok": True, "result": out}
        return 404, {"ok": False, "error_code": 404, "description": "Not Found"}

    def sent(self) -> list[dict]:
        return [p for _, m, p in self.calls if m == "sendMessage"]

    def push(self, update_id: int, chat_id: int, text: str, chat_type: str = "private") -> None:
        self.updates.append({"update_id": update_id, "message": {
            "message_id": update_id, "date": 0, "text": text, "chat": {"id": chat_id, "type": chat_type}}})

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *exc):
        self.server.shutdown()
        self.server.server_close()
