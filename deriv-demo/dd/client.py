import asyncio, itertools, json, logging, os, urllib.request
import websockets
from .guard import DEMO_ACCOUNT_ID

API = "https://api.derivws.com/trading/v1/options"
log = logging.getLogger("deriv")


class APIError(Exception):
    def __init__(self, err):
        self.err = err or {}
        super().__init__(f"{self.err.get('code')}: {self.err.get('message')}")


class DerivClient:
    """One OTP websocket to the DEMO account; req_id-multiplexed; reconnect = fresh OTP."""

    def __init__(self, secrets_dir):
        with open(os.path.join(secrets_dir, "token")) as f:
            self._token = f.read().strip()
        with open(os.path.join(secrets_dir, "app_id")) as f:
            self._app_id = f.read().strip()
        self.ws = None
        self.ws_url = None
        self.connected = False
        self.pending = {}
        self.ids = itertools.count(1)
        self.lock = asyncio.Lock()

    def _rest(self, method, path):
        h = {"Authorization": "Bearer " + self._token, "Deriv-App-ID": self._app_id,
             "Content-Type": "application/json"}
        r = urllib.request.Request(API + path, method=method, headers=h,
                                   data=b"" if method == "POST" else None)
        with urllib.request.urlopen(r, timeout=20) as f:
            return json.load(f)

    async def rest(self, method, path):
        return await asyncio.to_thread(self._rest, method, path)

    async def account_type(self, account_id=DEMO_ACCOUNT_ID):
        d = await self.rest("GET", "/accounts")
        for a in d.get("data", []):
            if a.get("account_id") == account_id:
                return a.get("account_type")
        return None

    async def connect(self):
        async with self.lock:
            if self.connected:
                return
            d = await self.rest("POST", f"/accounts/{DEMO_ACCOUNT_ID}/otp")
            url = d["data"]["url"]
            self.ws = await websockets.connect(url, ping_interval=30, ping_timeout=30,
                                               max_size=2 ** 23, open_timeout=20)
            self.ws_url = url.split("?")[0]   # never keep the otp
            self.connected = True
            asyncio.create_task(self._reader(self.ws))
            log.info("connected %s", self.ws_url)

    async def _reader(self, ws):
        try:
            async for raw in ws:
                m = json.loads(raw)
                fut = self.pending.pop(m.get("req_id"), None)
                if fut and not fut.done():
                    fut.set_result(m)
        except Exception as e:
            log.warning("ws reader ended: %s", e)
        finally:
            if ws is self.ws:
                self.connected = False
            for k in list(self.pending):
                f = self.pending.pop(k)
                if not f.done():
                    f.set_exception(ConnectionError("websocket closed"))

    async def call(self, msg, timeout=20, retry=True):
        for attempt in (0, 1):
            try:
                await self.connect()
                rid = next(self.ids)
                fut = asyncio.get_running_loop().create_future()
                self.pending[rid] = fut
                await self.ws.send(json.dumps({**msg, "req_id": rid}))
                m = await asyncio.wait_for(fut, timeout)
                if "error" in m:
                    raise APIError(m["error"])
                return m
            except (ConnectionError, asyncio.TimeoutError, websockets.ConnectionClosed, OSError) as e:
                self.pending.pop(locals().get("rid"), None)
                log.warning("call %s failed (%s)", list(msg)[0], e)
                self.connected = False
                try:
                    await self.ws.close()
                except Exception:
                    pass
                if not retry or attempt:
                    raise
                await asyncio.sleep(3)

    async def close(self):
        if self.ws:
            await self.ws.close()
