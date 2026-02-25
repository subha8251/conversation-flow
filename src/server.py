"""
Minimal HTTP framework wrapping stdlib http.server.

Fixes vs original:
  SEC-1  Request body size capped at MAX_BODY_BYTES (64 KB).
  SEC-2  Internal exception details NOT returned to clients; logged server-side.
  SEC-3  CORS origin validated against allowlist from ALLOWED_ORIGINS env var.
  SEC-4  Strict prefix matching prevents /api_evil matching /api.
  MISC   ThreadingHTTPServer for concurrent request handling.
  MISC   Structured logging.
"""

import json
import logging
import os
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from urllib.parse import urlparse, parse_qs
from typing import Callable, Tuple, Any, Optional

logger = logging.getLogger(__name__)

MAX_BODY_BYTES = 65_536  # 64 KB

_raw_origins = os.environ.get("ALLOWED_ORIGINS", "http://localhost:3000,http://localhost:8000")
ALLOWED_ORIGINS: set = {o.strip() for o in _raw_origins.split(",") if o.strip()}


class Request:
    def __init__(self, method, path, path_params, query_params, body, headers):
        self.method = method
        self.path = path
        self.path_params = path_params
        self.query_params = query_params
        self.body = body
        self.headers = headers


class Response:
    def __init__(self, status=200, body=None, headers=None):
        self.status = status
        self.body = body
        self.headers = headers or {}


def ok(data: Any, status: int = 200) -> Response:
    return Response(status, {"success": True, "data": data})


def error(message: str, status: int = 400, details: Any = None) -> Response:
    body = {"success": False, "error": message}
    if details is not None:
        body["details"] = details
    return Response(status, body)


Route = Tuple[str, str, Callable]


def _match_route(pattern: str, path: str) -> Optional[dict]:
    p_parts = pattern.split("/")
    r_parts = path.split("/")
    if len(p_parts) != len(r_parts):
        return None
    params = {}
    for pp, rp in zip(p_parts, r_parts):
        if pp.startswith(":"):
            params[pp[1:]] = rp
        elif pp != rp:
            return None
    return params


class Router:
    def __init__(self):
        self._routes: list = []

    def add(self, method: str, pattern: str, handler: Callable):
        self._routes.append((method.upper(), pattern, handler))

    def get(self, pattern: str):
        def decorator(fn):
            self.add("GET", pattern, fn)
            return fn
        return decorator

    def post(self, pattern: str):
        def decorator(fn):
            self.add("POST", pattern, fn)
            return fn
        return decorator

    def resolve(self, method: str, path: str) -> Tuple[Optional[Callable], dict]:
        for m, pattern, handler in self._routes:
            if m != method.upper():
                continue
            params = _match_route(pattern, path)
            if params is not None:
                return handler, params
        return None, {}


class App:
    def __init__(self):
        self.router = Router()
        self._routers: list = []

    def include_router(self, prefix: str, router: Router):
        self._routers.append((prefix, router))

    def _dispatch(self, method, path, body, query_params, headers) -> Response:
        for prefix, router in self._routers:
            if path == prefix or path.startswith(prefix + "/"):
                sub_path = path[len(prefix):] or "/"
                handler, params = router.resolve(method, sub_path)
                if handler:
                    req = Request(method, path, params, query_params, body, headers)
                    try:
                        return handler(req)
                    except Exception:
                        logger.exception("Unhandled error %s %s", method, path)
                        return error("Internal server error", 500)

        handler, params = self.router.resolve(method, path)
        if handler:
            req = Request(method, path, params, query_params, body, headers)
            try:
                return handler(req)
            except Exception:
                logger.exception("Unhandled error %s %s", method, path)
                return error("Internal server error", 500)

        return error("Not found", 404)

    def serve(self, port: int = 8000):
        app_ref = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, fmt, *args):
                logger.info("%s %s -> %s", self.command, self.path,
                            args[1] if len(args) > 1 else "")

            def _cors_headers(self):
                origin = self.headers.get("Origin", "")
                if origin in ALLOWED_ORIGINS:
                    return {"Access-Control-Allow-Origin": origin, "Vary": "Origin"}
                return {}

            def _handle(self):
                parsed = urlparse(self.path)
                path = parsed.path.rstrip("/") or "/"
                query_params = {
                    k: v[0] if len(v) == 1 else v
                    for k, v in parse_qs(parsed.query).items()
                }

                raw_length = self.headers.get("Content-Length")
                body = None
                if raw_length is not None:
                    try:
                        length = int(raw_length)
                    except ValueError:
                        self._send(error("Invalid Content-Length", 400))
                        return
                    if length < 0:
                        self._send(error("Invalid Content-Length", 400))
                        return
                    if length > MAX_BODY_BYTES:
                        self._send(error(
                            f"Request body too large (max {MAX_BODY_BYTES} bytes)", 413))
                        return
                    if length > 0:
                        raw = self.rfile.read(length)
                        try:
                            body = json.loads(raw)
                        except json.JSONDecodeError:
                            self._send(error("Invalid JSON body", 400))
                            return

                resp = app_ref._dispatch(
                    self.command, path, body, query_params, dict(self.headers))
                self._send(resp)

            def _send(self, resp: Response):
                self.send_response(resp.status)
                self.send_header("Content-Type", "application/json")
                for k, v in self._cors_headers().items():
                    self.send_header(k, v)
                for k, v in resp.headers.items():
                    self.send_header(k, v)
                self.end_headers()
                if resp.body is not None:
                    self.wfile.write(json.dumps(resp.body, default=str).encode())

            def do_GET(self):  self._handle()
            def do_POST(self): self._handle()
            def do_OPTIONS(self):
                self.send_response(204)
                for k, v in self._cors_headers().items():
                    self.send_header(k, v)
                self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
                self.send_header("Access-Control-Allow-Headers",
                                 "Content-Type, Authorization")
                self.end_headers()

        server = ThreadingHTTPServer(("0.0.0.0", port), Handler)
        logger.info("Server listening on port %d", port)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            logger.info("Shutting down.")
            server.server_close()


def create_app() -> App:
    from src.routes.modules   import router as modules_router
    from src.routes.questions import router as questions_router
    from src.routes.users     import router as users_router
    from src.routes.flow      import router as flow_router
    from src.routes.health    import router as health_router
    from src.routes.token     import router as token_router

    app = App()
    app.include_router("/api/modules",   modules_router)
    app.include_router("/api/questions", questions_router)
    app.include_router("/api/users",     users_router)
    app.include_router("/api/flow",      flow_router)
    app.include_router("/api/auth",      token_router)
    app.include_router("/api",           health_router)
    return app