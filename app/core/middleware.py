"""Security headers and streaming request body size limit ASGI middleware (Day 32)."""

from __future__ import annotations

import json

from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.core.config import settings


class _PayloadTooLargeError(Exception):
    pass


class SecurityHeadersMiddleware:
    """Pure ASGI middleware adding security headers and enforcing MAX_REQUEST_BODY_BYTES (including chunked bodies)."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def _send_json_error(
        self,
        send: Send,
        status_code: int,
        error_code: str,
        message: str,
    ) -> None:
        body = json.dumps(
            {
                "transaction_id": None,
                "status": "FAILED_FINAL",
                "error_code": error_code,
                "message": message,
                "details": None,
            }
        ).encode("utf-8")
        headers = [
            (b"content-type", b"application/json"),
            (b"content-length", str(len(body)).encode("ascii")),
            (b"x-content-type-options", b"nosniff"),
            (b"x-frame-options", b"DENY"),
            (b"referrer-policy", b"no-referrer"),
        ]
        await send({"type": "http.response.start", "status": status_code, "headers": headers})
        await send({"type": "http.response.body", "body": body})

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        max_bytes = settings.MAX_REQUEST_BODY_BYTES
        raw_headers = dict(scope.get("headers") or [])
        cl_bytes = raw_headers.get(b"content-length")
        if cl_bytes is not None:
            try:
                cl_val = int(cl_bytes.decode("ascii").strip())
                if cl_val < 0:
                    raise ValueError("negative")
            except (ValueError, UnicodeDecodeError):
                await self._send_json_error(
                    send,
                    400,
                    "INVALID_CONTENT_LENGTH",
                    "Invalid Content-Length header.",
                )
                return
            if cl_val > max_bytes:
                await self._send_json_error(
                    send,
                    413,
                    "PAYLOAD_TOO_LARGE",
                    f"Request body exceeds maximum allowed size ({max_bytes} bytes).",
                )
                return

        bytes_received = 0
        response_started = False
        path = scope.get("path", "")

        async def limited_receive() -> Message:
            nonlocal bytes_received
            message = await receive()
            if message["type"] == "http.request":
                chunk = message.get("body", b"")
                bytes_received += len(chunk)
                if bytes_received > max_bytes:
                    raise _PayloadTooLargeError()
            return message

        async def send_with_headers(message: Message) -> None:
            nonlocal response_started
            if message["type"] == "http.response.start":
                response_started = True
                headers = list(message.get("headers") or [])
                existing_names = {k.lower() for k, _ in headers}
                if b"x-content-type-options" not in existing_names:
                    headers.append((b"x-content-type-options", b"nosniff"))
                if b"x-frame-options" not in existing_names:
                    headers.append((b"x-frame-options", b"DENY"))
                if b"referrer-policy" not in existing_names:
                    headers.append((b"referrer-policy", b"no-referrer"))
                if path.startswith("/api/") and b"cache-control" not in existing_names:
                    headers.append((b"cache-control", b"no-store"))
                message = {**message, "headers": headers}
            await send(message)

        try:
            await self.app(scope, limited_receive, send_with_headers)
        except _PayloadTooLargeError:
            if not response_started:
                await self._send_json_error(
                    send,
                    413,
                    "PAYLOAD_TOO_LARGE",
                    f"Request body exceeds maximum allowed size ({max_bytes} bytes).",
                )
