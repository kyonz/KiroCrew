"""Mint a harness's limited token by driving its own command in a terminal.

The owner of a hosted Crew has no Terminal on a team Crew, so Settings > Agent
Harness drives the harness's mint command for them
(``LimitedTokenSignIn.command``; ``claude setup-token`` for Claude Code). That
command is an interactive terminal program: it prints an authorization address,
waits for the code the page shows to be pasted back, then prints the token and
keeps it nowhere. :class:`SetupTokenFlow` runs it on a pseudo-terminal, reads the
address out of what it draws (:func:`find_authorize_url`), types the owner's
code into it, and reads the token back (:func:`find_token`) for the caller to
keep in the vault. A refusal the command prints is read back as its sentence
(:func:`find_failure`).

What the command draws never leaves this module except the address and that
sentence: the buffer holds the token once the code is accepted, so it is never
logged and is cleared when the flow closes. The command runs with a home of its
own (a temporary folder, removed at close), so nothing it writes lands in the
Crew's home, and with none of the variables that would sign it in another way.

POSIX only: a pseudo-terminal does not exist on Windows (:func:`supported`), where
the owner pastes a token they minted on their own machine instead.
"""

from __future__ import annotations

import asyncio
import os
import re
import shutil
import struct
import tempfile
import time
from typing import Callable, Optional

from kiro_crew import platform_compat
from kiro_crew.agent_sdk.host_auth import LimitedTokenSignIn, declaration_for

if platform_compat.IS_POSIX:
    import fcntl
    import pty
    import termios
else:  # pragma: no cover - Windows: supported() answers False
    fcntl = None  # type: ignore[assignment]
    pty = None  # type: ignore[assignment]
    termios = None  # type: ignore[assignment]

#: How long the command may take to draw its authorization address.
URL_TIMEOUT_SECS = 45.0
#: How long the command may take to exchange the code for a token.
TOKEN_TIMEOUT_SECS = 60.0
#: How long an unfinished flow is kept before it is closed.
FLOW_TTL_SECS = 15 * 60.0
#: Wide enough that neither the address nor the token is wrapped onto two lines.
_COLUMNS = 500
_ROWS = 50
_MAX_OUTPUT_BYTES = 512 * 1024
_MAX_CODE_CHARS = 2048
_MAX_URL_CHARS = 4096
_MAX_FAILURE_CHARS = 300

STATE_STARTING = "starting"
STATE_AWAITING_CODE = "awaiting_code"
STATE_FINISHING = "finishing"
STATE_DONE = "done"
STATE_FAILED = "failed"
STATE_CLOSED = "closed"

# A hyperlink the terminal program drew: ESC ] 8 ; params ; target BEL|ST.
_OSC8_RE = re.compile(rb"\x1b\]8;[^;\x07\x1b]*;([^\x07\x1b]+)(?:\x07|\x1b\\)")
_OSC_RE = re.compile(r"\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)")
# A cursor move along the line stands where the program skipped a cell: a space.
_CURSOR_ALONG_RE = re.compile(r"\x1b\[\d*[CG]")
_CSI_RE = re.compile(r"\x1b\[[0-9;?<>=]*[ -/]*[@-~]")
_ESC_RE = re.compile(r"\x1b(?:[()][0-9A-Za-z]|[78=>DEHMNOZc\\])")
_CONTROL_RE = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")
_URL_RE = re.compile(r"https://[^\s\x00-\x1f\x7f\"'<>]+")
_FAILURE_RE = re.compile(r"\b(?:error|failed|invalid)\b", re.IGNORECASE)


class FlowError(Exception):
    """A flow that cannot go on: ``code`` for the client, ``message`` for the person."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def supported() -> bool:
    """Whether this machine can drive a terminal program at all."""
    return bool(platform_compat.IS_POSIX and pty is not None)


def resolve_command(sign_in: LimitedTokenSignIn) -> Optional[list[str]]:
    """The mint command with its program resolved on the gateway's search path, or ``None``."""
    from kiro_crew.env import augmented_path

    found = shutil.which(sign_in.command[0], path=augmented_path(os.environ.get("PATH", "")))
    return [found, *sign_in.command[1:]] if found else None


def screen_text(data: bytes) -> str:
    """What a terminal shows for *data*, as plain text: escapes dropped, a skipped
    cell read as a space, carriage returns as line breaks."""
    text = data.decode("utf-8", errors="replace")
    text = _OSC_RE.sub("", text)
    text = _CURSOR_ALONG_RE.sub(" ", text)
    text = _CSI_RE.sub("", text)
    text = _ESC_RE.sub("", text)
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    return _CONTROL_RE.sub("", text)


def _plausible_url(url: str) -> bool:
    return url.startswith("https://") and len(url) <= _MAX_URL_CHARS and url.isprintable()


def find_authorize_url(data: bytes) -> str:
    """The authorization address the command drew, or ``""``: the target of its
    first https hyperlink, else the first https address in its text."""
    for link in _OSC8_RE.finditer(data):
        url = link.group(1).decode("utf-8", errors="replace")
        if _plausible_url(url):
            return url
    for found in _URL_RE.finditer(screen_text(data)):
        if _plausible_url(found.group(0)):
            return found.group(0)
    return ""


def find_token(data: bytes, token_prefix: str) -> str:
    """The token the command printed, or ``""``."""
    pattern = re.escape(token_prefix) + r"[A-Za-z0-9_\-]+"
    match = re.search(pattern, screen_text(data))
    return match.group(0) if match else ""


def find_failure(data: bytes) -> str:
    """The sentence a refusal printed (``OAuth error: ...``), or ``""``."""
    for line in screen_text(data).split("\n"):
        line = " ".join(line.split())
        if _FAILURE_RE.search(line):
            # Lead-in glyphs (a cross, a bullet) are decoration, not the sentence.
            start = next((i for i, c in enumerate(line) if c.isalnum()), 0)
            return line[start:][:_MAX_FAILURE_CHARS]
    return ""


def valid_code(code: str) -> bool:
    """A code as the page shows it: one printable line, nothing a terminal would act on."""
    return 0 < len(code) <= _MAX_CODE_CHARS and code.isprintable() and code.strip() == code


def _command_env(sign_in: LimitedTokenSignIn, backend: str, home: str) -> dict[str, str]:
    """The gateway's environment with every other way to sign the harness in, and
    every relocation of its home, removed; *home* as the home."""
    declaration = declaration_for(backend)
    dropped = {
        sign_in.env,
        *sign_in.outranked_by,
        *declaration.server_credential_env,
        *declaration.home_override_env_vars,
    }
    env = {k: v for k, v in os.environ.items() if k not in dropped}
    env.update(
        {
            "HOME": home,
            "TERM": "xterm-256color",
            "COLUMNS": str(_COLUMNS),
            "LINES": str(_ROWS),
        }
    )
    # No browser opens on the Crew's machine: the address goes to the owner's.
    no_browser = shutil.which("true")
    if no_browser:
        env["BROWSER"] = no_browser
    else:
        env.pop("BROWSER", None)
    return env


class SetupTokenFlow:
    """One run of a harness's mint command, from its address to its token."""

    def __init__(
        self,
        backend: str,
        sign_in: LimitedTokenSignIn,
        *,
        argv: Optional[list[str]] = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.backend = backend
        self.sign_in = sign_in
        self._argv = argv
        self._clock = clock
        self.started_at = clock()
        self.state = STATE_STARTING
        self.url = ""
        self.failure = ""
        self._output = bytearray()
        self._changed = asyncio.Event()
        self._eof = False
        self._fd = -1
        self._proc: Optional[asyncio.subprocess.Process] = None
        self._home = ""

    def expired(self) -> bool:
        return self._clock() - self.started_at > FLOW_TTL_SECS

    def view(self) -> dict[str, str]:
        """What the owner's card shows: never the output, never the token."""
        out = {"state": self.state}
        if self.state == STATE_AWAITING_CODE and self.url:
            out["url"] = self.url
        if self.state == STATE_FAILED and self.failure:
            out["error"] = self.failure
        return out

    # -- the terminal -------------------------------------------------------

    def _on_readable(self) -> None:
        try:
            chunk = os.read(self._fd, 65536)
        except OSError:
            chunk = b""
        if not chunk:
            self._eof = True
            self._stop_reading()
        elif len(self._output) < _MAX_OUTPUT_BYTES:
            self._output.extend(chunk[: _MAX_OUTPUT_BYTES - len(self._output)])
        self._changed.set()

    def _stop_reading(self) -> None:
        if self._fd >= 0:
            try:
                asyncio.get_running_loop().remove_reader(self._fd)
            except (RuntimeError, ValueError, OSError):
                pass

    async def _wait_until(self, done: Callable[[], bool], timeout: float) -> bool:
        """Wait for *done* to hold, rechecked each time output arrives, up to *timeout*."""
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout
        while not done():
            if self._eof:
                return done()
            remaining = deadline - loop.time()
            if remaining <= 0:
                return False
            self._changed.clear()
            try:
                await asyncio.wait_for(self._changed.wait(), timeout=remaining)
            except asyncio.TimeoutError:
                return done()
        return True

    async def _spawn(self) -> None:
        argv = self._argv if self._argv is not None else resolve_command(self.sign_in)
        if not argv:
            raise FlowError(
                "limited_login_command_missing",
                f"{self.sign_in.command[0]} isn't installed on this Crew.",
            )
        from kiro_crew.sandbox import RLIMIT_PROFILE_NONE, spawn_shim_argv

        self._home = await asyncio.to_thread(tempfile.mkdtemp, prefix="kc-limited-login-")
        env = await asyncio.to_thread(_command_env, self.sign_in, self.backend, self._home)
        main_fd, worker_fd = pty.openpty()
        self._fd = main_fd
        try:
            fcntl.ioctl(worker_fd, termios.TIOCSWINSZ, struct.pack("HHHH", _ROWS, _COLUMNS, 0, 0))
            os.set_blocking(main_fd, False)
            # The terminal becomes the command's controlling terminal through the
            # post-exec shim, never a preexec_fn (see dashboard.handlers.terminal).
            shim = spawn_shim_argv(RLIMIT_PROFILE_NONE, ctty_fd=0)
            self._proc = await asyncio.create_subprocess_exec(
                *shim,
                *argv,
                stdin=worker_fd,
                stdout=worker_fd,
                stderr=worker_fd,
                start_new_session=True,
                cwd=self._home,
                env=env,
            )
        finally:
            os.close(worker_fd)
        asyncio.get_running_loop().add_reader(main_fd, self._on_readable)

    # -- the steps ----------------------------------------------------------

    async def start(self, *, timeout: float = URL_TIMEOUT_SECS) -> str:
        """Run the command until it draws its authorization address, and return it."""
        if not supported():
            raise FlowError(
                "limited_login_unsupported", "This Crew's machine can't run the sign-in."
            )
        try:
            await self._spawn()
            if not await self._wait_until(
                lambda: bool(find_authorize_url(bytes(self._output))), timeout
            ):
                raise FlowError(
                    "limited_login_no_url", "The sign-in didn't show an address to open."
                )
        except FlowError as exc:
            await self._fail(exc.message)
            raise
        except (OSError, ValueError) as exc:
            await self._fail("The sign-in couldn't start.")
            raise FlowError("limited_login_start_failed", "The sign-in couldn't start.") from exc
        self.url = find_authorize_url(bytes(self._output))
        self.state = STATE_AWAITING_CODE
        return self.url

    async def submit_code(self, code: str, *, timeout: float = TOKEN_TIMEOUT_SECS) -> str:
        """Paste *code* into the command and return the token it prints.

        On a refusal the flow is failed with the command's own sentence and closed;
        the owner starts again for a new address, as the command itself asks.
        """
        if self.state != STATE_AWAITING_CODE or self._fd < 0:
            raise FlowError("limited_login_not_started", "Start the sign-in again.")
        if not valid_code(code):
            raise FlowError(
                "limited_login_invalid_code", "That doesn't look like the code the page showed."
            )
        self.state = STATE_FINISHING
        mark = len(self._output)
        try:
            # Pasted, then Enter on its own: the program takes a paste as text and
            # an Enter inside the same paste as part of it.
            os.write(self._fd, b"\x1b[200~" + code.encode("utf-8") + b"\x1b[201~")
            await asyncio.sleep(0.25)
            os.write(self._fd, b"\r")
        except OSError as exc:
            await self._fail("The sign-in stopped before the code reached it.")
            raise FlowError("limited_login_stopped", self.failure) from exc

        def settled() -> bool:
            after = bytes(self._output[mark:])
            return bool(find_token(after, self.sign_in.token_prefix) or find_failure(after))

        await self._wait_until(settled, timeout)
        after = bytes(self._output[mark:])
        token = find_token(after, self.sign_in.token_prefix)
        if token:
            self.state = STATE_DONE
            await self.close(final_state=STATE_DONE)
            return token
        failure = find_failure(after) or "The sign-in didn't finish. Start it again."
        await self._fail(failure)
        raise FlowError("limited_login_refused", failure)

    async def _fail(self, message: str) -> None:
        self.failure = message
        await self.close(final_state=STATE_FAILED)

    async def close(self, *, final_state: str = STATE_CLOSED) -> None:
        """Stop the command, close the terminal, forget its output and remove its home."""
        self._stop_reading()
        proc, self._proc = self._proc, None
        if proc is not None:
            await platform_compat.kill_and_reap(proc)
        if self._fd >= 0:
            try:
                os.close(self._fd)
            except OSError:
                pass
            self._fd = -1
        self._output = bytearray()
        home, self._home = self._home, ""
        if home:
            await asyncio.to_thread(shutil.rmtree, home, True)
        if self.state != STATE_DONE:
            self.state = final_state


__all__ = [
    "FLOW_TTL_SECS",
    "FlowError",
    "STATE_AWAITING_CODE",
    "STATE_CLOSED",
    "STATE_DONE",
    "STATE_FAILED",
    "STATE_FINISHING",
    "STATE_STARTING",
    "SetupTokenFlow",
    "find_authorize_url",
    "find_failure",
    "find_token",
    "resolve_command",
    "screen_text",
    "supported",
    "valid_code",
]
