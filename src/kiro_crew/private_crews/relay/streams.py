"""The relay's half of one relayed stream: an HTTP exchange or a viewer WebSocket.

A stream joins a viewer's request (the viewer leg) with the frames a Crew sends
back for it on its host connection (the host leg). The host leg feeds what the
Crew sent through the ``on_*`` methods; the viewer leg reads it and sends the
viewer's side through the others. Neither side ever touches the other's socket.

Every byte waiting for a viewer is bounded twice: per stream, by the credit the
relay granted (``flow-credit`` agreed) or :data:`STREAM_BUFFER_MAX_BYTES`, and per
host connection by one :class:`Budget`. A Crew that sends past either gets an
``error`` for that stream and its viewer a 502, never an unbounded buffer.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import re
from collections import deque
from dataclasses import dataclass
from typing import Any, Awaitable, Callable, Optional, Union

from kiro_crew.relay_client.protocol import (
    BODY_CHUNK_RAW_BYTES,
    CONNECTION_BUFFER_MAX_BYTES,
    ERR_CREW_NOT_ANSWERING,
    ERR_CREW_UNREACHABLE,
    ERR_INVALID_MESSAGE,
    ERR_MESSAGE_TOO_LARGE,
    HEADER_NAME_MAX_CHARS,
    HEADER_VALUE_MAX_CHARS,
    MAX_CREDIT_BYTES,
    RELAY_RESERVED_CLOSE_CODES,
    REQUEST_BUFFER_MAX_BYTES,
    REQUEST_CREDIT_INITIAL_BYTES,
    SET_COOKIE_MAX_CHARS,
    SET_COOKIES_MAX,
    WS_CLOSE_REASON_BYTES,
    WS_MESSAGE_MAX_BYTES,
    split_ws_data,
    truncate_utf8,
)

SendFrame = Callable[[dict], Awaitable[None]]
StreamDone = Callable[[int], None]

#: Response bytes a Crew may send before it waits for credit (``initialCredit``).
RESPONSE_INITIAL_CREDIT = 128 * 1024
#: Bytes the viewer took that the relay gathers before it grants them back.
RESPONSE_CREDIT_GRANT_BYTES = 32 * 1024
#: Response bytes one stream holds for a slow viewer when no credit is agreed.
STREAM_BUFFER_MAX_BYTES = REQUEST_BUFFER_MAX_BYTES
#: How long a request body waits for the Crew's request-body credit.
WINDOW_FULL_SECONDS = 30.0
#: A viewer WebSocket's queue past which the Crew's side is paused (``ws-flow``),
#: and the level it must fall under before it is resumed.
WS_FLOW_PAUSE_BYTES = 1024 * 1024
WS_FLOW_RESUME_BYTES = 256 * 1024
#: The most one viewer WebSocket holds for its viewer, paused or not.
WS_QUEUE_MAX_BYTES = 16 * 1024 * 1024
#: The viewer-side close for a Crew close code in the relay's own block.
WS_CLOSE_INTERNAL_ERROR = 1011
#: The viewer-side close for a message over the size limit.
WS_CLOSE_TOO_BIG = 1009

_HEADER_NAME_RE = re.compile(r"\A[!#$%&'*+\-.^_`|~0-9A-Za-z]+\Z", re.ASCII)
_HEADER_VALUE_FORBIDDEN = frozenset("\r\n\x00")


class StreamFailed(Exception):
    """A stream that ended without a complete answer; ``code`` is what the viewer sees."""

    def __init__(self, code: str, message: str = "") -> None:
        super().__init__(message or code)
        self.code = code
        self.message = message

    @property
    def status(self) -> int:
        return 504 if self.code == ERR_CREW_NOT_ANSWERING else 502


class StreamProtocolError(Exception):
    """A Crew frame that breaks the contract for one stream; ``code`` goes back to it."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


class Budget:
    """Bytes every stream on one host connection holds together, for its viewers."""

    def __init__(self, ceiling: int = CONNECTION_BUFFER_MAX_BYTES) -> None:
        self.ceiling = ceiling
        self.held = 0

    def take(self, size: int) -> None:
        if self.held + size > self.ceiling:
            raise StreamProtocolError(
                ERR_MESSAGE_TOO_LARGE, "the relay holds too much for this Crew's viewers"
            )
        self.held += size

    def give(self, size: int) -> None:
        self.held = max(0, self.held - size)


def is_header_name(name: object) -> bool:
    return (
        isinstance(name, str)
        and 0 < len(name) <= HEADER_NAME_MAX_CHARS
        and _HEADER_NAME_RE.match(name) is not None
    )


def is_header_value(value: object) -> bool:
    return (
        isinstance(value, str)
        and len(value) <= HEADER_VALUE_MAX_CHARS
        and not any(ch in _HEADER_VALUE_FORBIDDEN for ch in value)
    )


@dataclass(frozen=True)
class ResponseHead:
    status: int
    headers: tuple[tuple[str, str], ...]
    set_cookies: tuple[str, ...]


def _decode(data: object, encoded: object, what: str) -> bytes:
    if not isinstance(data, str):
        raise StreamProtocolError(ERR_INVALID_MESSAGE, f"{what} must be a string")
    if encoded is True:
        try:
            return base64.b64decode(data, validate=True)
        except (binascii.Error, ValueError):
            raise StreamProtocolError(ERR_INVALID_MESSAGE, f"{what} is not base64") from None
    if encoded not in (None, False):
        raise StreamProtocolError(ERR_INVALID_MESSAGE, f"{what} base64 flag must be a boolean")
    return data.encode("utf-8")


def parse_response_head(frame: dict[str, Any]) -> tuple[ResponseHead, Optional[bytes]]:
    """The checked head of a ``response`` frame, and its inline body when it has one."""
    status = frame.get("status")
    if not isinstance(status, int) or isinstance(status, bool) or not 200 <= status <= 599:
        # A 1xx is never a final answer a viewer can be given.
        raise StreamProtocolError(ERR_INVALID_MESSAGE, "response.status is out of range")
    headers = frame.get("headers", {})
    if not isinstance(headers, dict):
        raise StreamProtocolError(ERR_INVALID_MESSAGE, "response.headers must be an object")
    pairs: list[tuple[str, str]] = []
    for name, value in headers.items():
        if not is_header_name(name) or not is_header_value(value):
            raise StreamProtocolError(ERR_INVALID_MESSAGE, "a response header is malformed")
        pairs.append((name.lower(), value))
    cookies = frame.get("setCookies", [])
    if (
        not isinstance(cookies, list)
        or len(cookies) > SET_COOKIES_MAX
        or not all(
            isinstance(c, str) and len(c) <= SET_COOKIE_MAX_CHARS and is_header_value(c)
            for c in cookies
        )
    ):
        raise StreamProtocolError(ERR_INVALID_MESSAGE, "response.setCookies is malformed")
    streaming = frame.get("streaming", False)
    if not isinstance(streaming, bool):
        raise StreamProtocolError(ERR_INVALID_MESSAGE, "response.streaming must be a boolean")
    body: Optional[bytes] = None
    if not streaming:
        body = _decode(frame.get("body", ""), frame.get("bodyBase64"), "response.body")
    return ResponseHead(status, tuple(pairs), tuple(cookies)), body


class HttpRelayStream:
    """One relayed HTTP exchange."""

    def __init__(
        self,
        sid: int,
        user: str,
        *,
        send: SendFrame,
        on_done: StreamDone,
        budget: Budget,
        response_credit: bool,
        request_credit: bool,
    ) -> None:
        self.id = sid
        self.user = user
        self._send = send
        self._on_done = on_done
        self._budget = budget
        self._head: asyncio.Future[ResponseHead] = asyncio.get_running_loop().create_future()
        self._chunks: deque[bytes] = deque()
        self._buffered = 0
        self._wake = asyncio.Event()
        self._streaming = False
        self._ended = False
        self._failure: Optional[StreamFailed] = None
        #: Set once the wire is done with this id: no frame goes out for it after.
        self._closed = False
        #: Response credit the Crew still holds, or ``None`` when none is agreed.
        self._response_credit: Optional[int] = RESPONSE_INITIAL_CREDIT if response_credit else None
        self._taken_not_granted = 0
        #: Request-body credit the Crew granted and the relay has not spent.
        self._request_credit: Optional[int] = (
            REQUEST_CREDIT_INITIAL_BYTES if request_credit else None
        )
        self._credit_wake = asyncio.Event()

    @property
    def initial_credit(self) -> Optional[int]:
        return RESPONSE_INITIAL_CREDIT if self._response_credit is not None else None

    @property
    def done(self) -> bool:
        return self._closed

    @property
    def head_ready(self) -> "asyncio.Future[ResponseHead]":
        """Done once the Crew's response head arrived or the stream failed; never awaited."""
        return self._head

    # -- the Crew's frames, from the host leg ---------------------------------------
    def on_response(self, frame: dict[str, Any]) -> None:
        if self._head.done():
            raise StreamProtocolError(ERR_INVALID_MESSAGE, "a second response head")
        head, body = parse_response_head(frame)
        self._streaming = body is None
        if body is not None:
            self._hold(body)
            self._ended = True
        self._head.set_result(head)
        self._wake.set()
        if self._ended:
            self._finish_wire()

    def on_chunk(self, frame: dict[str, Any]) -> None:
        if not self._head.done() or not self._streaming:
            raise StreamProtocolError(
                ERR_INVALID_MESSAGE, "response-chunk without a streaming head"
            )
        data = _decode(frame.get("data"), frame.get("base64"), "response-chunk.data")
        if len(data) > BODY_CHUNK_RAW_BYTES:
            raise StreamProtocolError(ERR_MESSAGE_TOO_LARGE, "response-chunk is over 40 KiB")
        if self._response_credit is not None:
            if len(data) > self._response_credit:
                raise StreamProtocolError(
                    ERR_INVALID_MESSAGE, "the response ran past the credit the relay granted"
                )
            self._response_credit -= len(data)
        elif self._buffered + len(data) > STREAM_BUFFER_MAX_BYTES:
            raise StreamProtocolError(
                ERR_MESSAGE_TOO_LARGE, "the viewer is reading slower than the Crew sends"
            )
        self._hold(data)
        self._wake.set()

    def on_end(self) -> None:
        if self._head.done() and self._streaming:
            self._ended = True
            self._wake.set()
            self._finish_wire()

    def on_flow_credit(self, credit: int) -> None:
        if self._request_credit is None:
            raise StreamProtocolError(ERR_INVALID_MESSAGE, "request-body credit is not agreed")
        if self._request_credit + credit > MAX_CREDIT_BYTES:
            raise StreamProtocolError(ERR_INVALID_MESSAGE, "request-body credit is over 16 MiB")
        self._request_credit += credit
        self._credit_wake.set()

    def fail(self, failure: StreamFailed) -> None:
        """End the stream for the viewer; the wire is done with it too."""
        if self._failure is None and not self._ended:
            self._failure = failure
            if not self._head.done():
                self._head.set_exception(failure)
                # Read here so an unawaited head never logs "exception never retrieved".
                self._head.exception()
        self._wake.set()
        self._credit_wake.set()
        self._finish_wire()

    def _hold(self, data: bytes) -> None:
        if not data:
            return
        self._budget.take(len(data))
        self._chunks.append(data)
        self._buffered += len(data)

    def _finish_wire(self) -> None:
        if not self._closed:
            self._closed = True
            self._on_done(self.id)

    # -- the viewer's side, from the viewer leg ---------------------------------------
    async def send_body(self, data: bytes) -> None:
        view = memoryview(data)
        while view:
            if self._failure is not None:
                raise self._failure
            size = min(len(view), BODY_CHUNK_RAW_BYTES)
            if self._request_credit is not None:
                await self._wait_for_request_credit()
                size = min(size, self._request_credit)
                self._request_credit -= size
            piece = base64.b64encode(view[:size]).decode("ascii")
            await self._send_frame(
                {"type": "request-chunk", "id": self.id, "data": piece, "base64": True}
            )
            view = view[size:]

    async def _wait_for_request_credit(self) -> None:
        assert self._request_credit is not None
        while self._request_credit <= 0:
            self._credit_wake.clear()
            if self._failure is not None:
                raise self._failure
            try:
                await asyncio.wait_for(self._credit_wake.wait(), WINDOW_FULL_SECONDS)
            except asyncio.TimeoutError:
                raise StreamFailed(
                    ERR_CREW_NOT_ANSWERING, "the Crew stopped reading the request body"
                ) from None
        if self._failure is not None:
            raise self._failure

    async def end_body(self) -> None:
        await self._send_frame({"type": "request-end", "id": self.id})

    async def response_head(self, timeout: float) -> ResponseHead:
        try:
            return await asyncio.wait_for(asyncio.shield(self._head), timeout)
        except asyncio.TimeoutError:
            failure = StreamFailed(ERR_CREW_NOT_ANSWERING, "the Crew sent no response in time")
            await self.cancel(failure)
            raise failure from None

    async def read(self) -> Optional[bytes]:
        """The next body piece, or ``None`` at the end; raises the stream's failure."""
        while True:
            if self._chunks:
                piece = self._chunks.popleft()
                self._buffered -= len(piece)
                self._budget.give(len(piece))
                return piece
            if self._failure is not None:
                raise self._failure
            if self._ended:
                return None
            self._wake.clear()
            await self._wake.wait()

    async def consumed(self, size: int) -> None:
        """The viewer took *size* bytes: grant them back once enough have gathered."""
        if self._response_credit is None or self._closed:
            return
        self._taken_not_granted += size
        if self._taken_not_granted >= RESPONSE_CREDIT_GRANT_BYTES:
            grant, self._taken_not_granted = self._taken_not_granted, 0
            self._response_credit += grant
            await self._send_frame({"type": "flow-credit", "id": self.id, "credit": grant})

    async def cancel(self, failure: Optional[StreamFailed] = None) -> None:
        """The viewer is gone or gave up: tell the Crew once, and release what is held."""
        was_open = not self._closed
        self.fail(failure or StreamFailed(ERR_CREW_UNREACHABLE, "the viewer went away"))
        self.release()
        if was_open:
            try:
                await self._send({"type": "request-cancel", "id": self.id})
            except ConnectionError:
                pass

    def release(self) -> None:
        self._budget.give(self._buffered)
        self._buffered = 0
        self._chunks.clear()

    async def _send_frame(self, frame: dict) -> None:
        if self._closed:
            raise self._failure or StreamFailed(ERR_CREW_UNREACHABLE)
        try:
            await self._send(frame)
        except ConnectionError:
            failure = StreamFailed(ERR_CREW_UNREACHABLE, "the Crew's host connection closed")
            self.fail(failure)
            raise failure from None


@dataclass(frozen=True)
class WsClose:
    """The end of a viewer WebSocket: the close the viewer is sent."""

    code: int
    reason: str = ""


WsEvent = Union[str, bytes, WsClose]


def viewer_close_code(code: object) -> int:
    """A Crew's ``ws-close`` code as the viewer sees it; the relay's block becomes 1011."""
    if not isinstance(code, int) or isinstance(code, bool):
        return 1000
    if code in RELAY_RESERVED_CLOSE_CODES:
        return WS_CLOSE_INTERNAL_ERROR
    if code == 1000 or 3000 <= code <= 4999:
        return code
    return WS_CLOSE_INTERNAL_ERROR


def wire_close_code(code: Optional[int]) -> Optional[int]:
    """A viewer's close code as a ``ws-close`` may carry it, or ``None`` to leave it out."""
    if code is None or not (code == 1000 or 3000 <= code <= 4999):
        return None
    return code


class WsRelayStream:
    """One relayed WebSocket between a viewer and the Crew's web server."""

    def __init__(
        self,
        sid: int,
        user: str,
        *,
        send: SendFrame,
        on_done: StreamDone,
        budget: Budget,
        ws_flow: bool,
    ) -> None:
        self.id = sid
        self.user = user
        self._send = send
        self._on_done = on_done
        self._budget = budget
        self._ws_flow = ws_flow
        self._events: deque[WsEvent] = deque()
        self._queued = 0
        self._wake = asyncio.Event()
        self._parts: list[str] = []
        self._parts_bytes = 0
        self._parts_binary = False
        self._paused = False
        self._closed = False

    @property
    def done(self) -> bool:
        return self._closed

    # -- the Crew's frames ------------------------------------------------------------
    async def on_ws_frame(self, frame: dict[str, Any]) -> None:
        data = frame.get("data")
        binary = frame.get("binary", False)
        partial = frame.get("partial")
        if not isinstance(data, str) or not isinstance(binary, bool) or partial not in (None, True):
            raise StreamProtocolError(ERR_INVALID_MESSAGE, "ws-frame is malformed")
        size = len(data.encode("utf-8"))
        if self._parts and binary != self._parts_binary:
            raise StreamProtocolError(ERR_INVALID_MESSAGE, "ws-frame pieces mix text and binary")
        if self._parts_bytes + size > WS_MESSAGE_MAX_BYTES * 4 // 3 + 4:
            raise StreamProtocolError(ERR_MESSAGE_TOO_LARGE, "WebSocket message is over 10 MiB")
        self._budget.take(size)
        self._parts.append(data)
        self._parts_bytes += size
        self._parts_binary = binary
        if partial:
            return
        joined, held = "".join(self._parts), self._parts_bytes
        self._parts, self._parts_bytes = [], 0
        self._budget.give(held)
        message: Union[str, bytes] = joined
        if binary:
            try:
                message = base64.b64decode(joined, validate=True)
            except (binascii.Error, ValueError):
                raise StreamProtocolError(
                    ERR_INVALID_MESSAGE, "ws-frame data is not base64"
                ) from None
        length = len(message) if isinstance(message, bytes) else len(joined.encode("utf-8"))
        if length > WS_MESSAGE_MAX_BYTES:
            raise StreamProtocolError(ERR_MESSAGE_TOO_LARGE, "WebSocket message is over 10 MiB")
        if self._queued + length > WS_QUEUE_MAX_BYTES:
            raise StreamProtocolError(
                ERR_MESSAGE_TOO_LARGE, "the viewer is reading slower than the Crew sends"
            )
        self._budget.take(length)
        self._queued += length
        self._events.append(message)
        self._wake.set()
        if self._ws_flow and not self._paused and self._queued > WS_FLOW_PAUSE_BYTES:
            self._paused = True
            await self._send_quietly({"type": "ws-flow", "id": self.id, "paused": True})

    def on_ws_close(self, frame: dict[str, Any]) -> None:
        reason = frame.get("reason", "")
        reason = truncate_utf8(reason, WS_CLOSE_REASON_BYTES) if isinstance(reason, str) else ""
        self.end(WsClose(viewer_close_code(frame.get("code")), reason))

    def end(self, close: WsClose) -> None:
        """The Crew's side is gone: the viewer gets *close* after what is queued."""
        if self._closed:
            return
        self._events.append(close)
        self._wake.set()
        self._finish_wire()

    def _finish_wire(self) -> None:
        if not self._closed:
            self._closed = True
            self._budget.give(self._parts_bytes)
            self._parts, self._parts_bytes = [], 0
            self._on_done(self.id)

    # -- the viewer's side -------------------------------------------------------------
    async def next(self) -> WsEvent:
        """The next message for the viewer, or the close that ends the stream."""
        while not self._events:
            self._wake.clear()
            await self._wake.wait()
        event = self._events.popleft()
        if not isinstance(event, WsClose):
            size = len(event) if isinstance(event, bytes) else len(event.encode("utf-8"))
            self._queued -= size
            self._budget.give(size)
            if self._paused and self._queued < WS_FLOW_RESUME_BYTES:
                self._paused = False
                await self._send_quietly({"type": "ws-flow", "id": self.id, "paused": False})
        return event

    async def send_message(self, message: Union[str, bytes]) -> None:
        if self._closed:
            return
        if isinstance(message, bytes):
            data, binary = base64.b64encode(message).decode("ascii"), True
        else:
            data, binary = message, False
        pieces = split_ws_data(data)
        for index, piece in enumerate(pieces):
            frame: dict[str, Any] = {"type": "ws-frame", "id": self.id, "data": piece}
            if binary:
                frame["binary"] = True
            if index < len(pieces) - 1:
                frame["partial"] = True
            try:
                await self._send(frame)
            except ConnectionError:
                self.end(WsClose(1012, "relay connection closed"))
                return

    async def close(self, code: Optional[int] = None, reason: str = "") -> None:
        """The viewer closed or went away: tell the Crew once, and release what is held."""
        was_open = not self._closed
        self._finish_wire()
        self.release()
        if was_open:
            frame: dict[str, Any] = {"type": "ws-close", "id": self.id}
            wire = wire_close_code(code)
            if wire is not None:
                frame["code"] = wire
            if reason:
                frame["reason"] = truncate_utf8(reason, WS_CLOSE_REASON_BYTES)
            await self._send_quietly(frame)

    async def revoke(self, close: WsClose) -> None:
        """The viewer's access ended: tell the Crew they left, and close the viewer now.

        What is still queued for the viewer is dropped, not delivered.
        """
        await self.close(close.code, close.reason)
        self._events.append(close)
        self._wake.set()

    def release(self) -> None:
        self._budget.give(self._queued)
        self._queued = 0
        self._events.clear()

    async def _send_quietly(self, frame: dict) -> None:
        try:
            await self._send(frame)
        except ConnectionError:
            pass
