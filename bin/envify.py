#!/usr/bin/env python3
"""envify.py - resolve keyguard secrets or invoke Mac bridge endpoints.

Called by the envify bash wrapper. Outputs export statements for eval,
or plain output for flags like --list, --set, --rm, --bridge-list, --bridge.
"""
from __future__ import annotations

import argparse
import base64
import functools
import getpass
import json
import os
import re
import shlex
import shutil
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from http import HTTPStatus
from pathlib import Path
from typing import NoReturn, TextIO

_SERVER_PORT: int = int(os.environ.get("PARAM_SERVER_PORT", "7777"))
_CACHE_TIMEOUT: int = int(os.environ.get("ENVIFY_CACHE_TIMEOUT", "300"))
_STORE_TIMEOUT: int = 120
_GLOBAL_ENV_FILE: Path = Path.home() / "dotfiles" / ".env"
# keyguard-server's own wait for Touch ID (its SUBPROCESS_TIMEOUT).
_TOUCH_ID_WAIT: int = 60
# A secret read races Touch ID against a phone approval asked from 15 s on, for up to 345 s in all
# (keyguard phone.py). envify outwaits it, so the server's answer always arrives before envify gives up.
_SERVER_READ_DEADLINE: int = 345
_SERVER_REPLY_MARGIN: int = 15
_SECRET_TIMEOUT: int = _SERVER_READ_DEADLINE + _SERVER_REPLY_MARGIN
_LONGEST_BRIDGE_RUN: int = 600
_BRIDGE_TIMEOUT: int = _TOUCH_ID_WAIT + _LONGEST_BRIDGE_RUN
_PROMPT_BUSY_POLL: float = 1.0
_CANDIDATE_HOSTS: tuple[str, ...] = ("localhost", "host.docker.internal")
_GUI_DOMAIN: str = "Aqua"
_VARIABLE_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_CALLER_HELPER: Path = Path(__file__).resolve().parent / "claude-caller"
_CALLER_TIMEOUT: int = 2
_SESSION_HEADER: str = "X-Keyguard-Session"
_TITLE_HEADER: str = "X-Keyguard-Title"
_PANE_HEADER: str = "X-Keyguard-Pane"
_PANE_ENV: str = "TMUX_PANE"
_OWNER_SIGN_PATH: str = "_owner/sign"


# ---------------------------------------------------------------------------
# Global env file
# ---------------------------------------------------------------------------


def _load_global_env() -> None:
    if not _GLOBAL_ENV_FILE.exists():
        return
    with _GLOBAL_ENV_FILE.open() as fh:
        for raw in fh:
            line = raw.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, _, value = line.partition("=")
            os.environ.setdefault(key.strip(), value.strip())


# ---------------------------------------------------------------------------
# Network helpers
# ---------------------------------------------------------------------------


def _find_reachable_host() -> str | None:
    for host in _CANDIDATE_HOSTS:
        try:
            req = urllib.request.Request(f"http://{host}:{_SERVER_PORT}/")
            urllib.request.urlopen(req, timeout=2)
        except urllib.error.HTTPError:
            return host  # Any HTTP response means the server is up
        except (urllib.error.URLError, OSError, TimeoutError):
            pass
    return None


def _require_host() -> str:
    host = _find_reachable_host()
    if host is None:
        candidates = ", ".join(f"{h}:{_SERVER_PORT}" for h in _CANDIDATE_HOSTS)
        _die(f"param server unreachable on {candidates}")
    return host


@functools.lru_cache(maxsize=None)
def _caller() -> dict[str, str]:
    try:
        result = subprocess.run([str(_CALLER_HELPER)], capture_output=True, text=True, timeout=_CALLER_TIMEOUT)
        caller = json.loads(result.stdout)
    except (OSError, subprocess.SubprocessError, ValueError):
        return {}
    if not isinstance(caller, dict):
        return {}
    return {key: value for key, value in caller.items() if isinstance(value, str) and value}


def _caller_headers() -> dict[str, str]:
    caller = _caller()
    headers = {_SESSION_HEADER: caller["session"]} if "session" in caller else {}
    if "title" in caller:
        headers[_TITLE_HEADER] = urllib.parse.quote(caller["title"], safe="")
    pane = os.environ.get(_PANE_ENV)
    if pane:
        headers[_PANE_HEADER] = pane
    return headers


def _server_get(host: str, path: str, *, timeout: int | None = None) -> str:
    qs = f"?timeout={timeout}" if timeout else ""
    req = urllib.request.Request(
        f"http://{host}:{_SERVER_PORT}/{path}{qs}",
        headers={"X-Keyguard-Source": socket.gethostname(), **_caller_headers()},
    )
    try:
        with urllib.request.urlopen(req, timeout=_SECRET_TIMEOUT) as resp:
            return resp.read().decode()
    except urllib.error.HTTPError as e:
        _die(f"server returned {e.code}: {e.read().decode().strip()}")
    except urllib.error.URLError as e:
        _die(f"server unreachable: {e.reason}")
    except (TimeoutError, socket.timeout):
        _die(f"server did not answer within {_SECRET_TIMEOUT} s")


# ---------------------------------------------------------------------------
# Utility
# ---------------------------------------------------------------------------


def _die(msg: str) -> NoReturn:
    print(f"Error: {msg}", file=sys.stderr)
    sys.exit(1)


def _keyguard_available() -> bool:
    return shutil.which("keyguard") is not None


def _outside_gui_session() -> bool:
    launchctl = shutil.which("launchctl")
    if launchctl is None:
        return False
    result = subprocess.run([launchctl, "managername"], capture_output=True, text=True, check=False)
    return result.returncode == 0 and result.stdout.strip() != _GUI_DOMAIN


def _keyguard_reaches_keychain() -> bool:
    return _keyguard_available() and not _outside_gui_session()


def _parse_kv_output(output: str, keys: tuple[str, ...]) -> dict[str, str]:
    if len(keys) == 1:
        return {keys[0]: output.strip()}
    result: dict[str, str] = {}
    for line in output.splitlines():
        if "=" in line:
            k, _, v = line.partition("=")
            result[k.strip()] = v.strip()
    return result


def _decode_value(value: str) -> str:
    if not value.startswith("base64:"):
        return value
    try:
        return base64.b64decode(value[7:]).decode()
    except Exception:
        return value


# ---------------------------------------------------------------------------
# Secret resolution
# ---------------------------------------------------------------------------


def _resolve_via_keyguard(*keys: str) -> dict[str, str]:
    result = subprocess.run(["keyguard", "get", *keys], capture_output=True, text=True)
    if result.returncode != 0:
        _die(f"keyguard failed: {result.stderr.strip()}")
    return _parse_kv_output(result.stdout, keys)


def _resolve_via_server(*keys: str) -> dict[str, str]:
    host = _require_host()
    path = ",".join(keys) if len(keys) > 1 else keys[0]
    output = _server_get(host, path, timeout=_CACHE_TIMEOUT)
    return _parse_kv_output(output, tuple(keys))


def _resolve_missing(keys: tuple[str, ...]) -> dict[str, str]:
    missing = [k for k in keys if not os.environ.get(k)]
    if not missing:
        return {}
    resolved = (
        _resolve_via_keyguard(*missing)
        if _keyguard_reaches_keychain()
        else _resolve_via_server(*missing)
    )
    return {key: _decode_value(value) for key, value in resolved.items()}


def resolve_params(keys: list[str]) -> None:
    for key, value in _resolve_missing(tuple(keys)).items():
        print(f"export {key}={shlex.quote(value)}")


def load_env(keys: tuple[str, ...]) -> None:
    _load_global_env()
    os.environ.update(_resolve_missing(keys))


class EnvifyError(RuntimeError):
    pass


# `source envify` in a bash child reaches the devbox shim; load_env bypasses it.
def load_env_via_shell(keys: tuple[str, ...]) -> None:
    os.environ.update(values_via_shell(keys, dict(os.environ)))


def values_via_shell(keys: tuple[str, ...], environ: dict[str, str]) -> dict[str, str]:
    names = " ".join(keys)
    echoes = " && ".join(f'echo "{key}=${{{key}}}"' for key in keys)
    result = subprocess.run(["bash", "-c", f"source envify {names} && {echoes}"], capture_output=True, text=True,
                            env=environ)
    if result.returncode != 0:
        raise EnvifyError(result.stderr)
    values = (line.partition("=") for line in result.stdout.splitlines())
    return {key: value for key, _, value in values if key in keys}


def owner_signature(text: str, target: str, box: str, title: str) -> str:
    """A token of the message signed as the owner on the approve page (keyguard README, Owner signatures)."""
    host = _find_reachable_host()
    if host is None:
        raise EnvifyError(f"param server unreachable on {', '.join(f'{h}:{_SERVER_PORT}' for h in _CANDIDATE_HOSTS)}")
    body = {"text": text, "target": target, "box": box, **({"title": title} if title else {})}
    request = urllib.request.Request(
        f"http://{host}:{_SERVER_PORT}/{_OWNER_SIGN_PATH}", data=json.dumps(body).encode(), method="POST",
        headers={"Content-Type": "application/json", "X-Keyguard-Source": socket.gethostname(), **_caller_headers()},
    )
    try:
        with urllib.request.urlopen(request, timeout=_SECRET_TIMEOUT) as resp:
            return resp.read().decode().strip()
    except urllib.error.HTTPError as e:
        raise EnvifyError(f"keyguard answered {e.code}: {e.read().decode().strip()}") from e
    except (TimeoutError, socket.timeout):
        raise EnvifyError(f"keyguard did not answer within {_SECRET_TIMEOUT} s") from None
    except urllib.error.URLError as e:
        raise EnvifyError(f"keyguard unreachable: {e.reason}") from e
    except OSError as e:
        raise EnvifyError(f"keyguard unreachable: {e}") from e


def store_param(key: str, value: str) -> None:
    host = _require_host()
    req = urllib.request.Request(
        f"http://{host}:{_SERVER_PORT}/{key}", data=value.encode(), method="POST", headers=_caller_headers(),
    )
    try:
        with urllib.request.urlopen(req, timeout=_STORE_TIMEOUT):
            pass
    except urllib.error.HTTPError as e:
        _die(f"server refused to store {key}: {e.code} {e.read().decode().strip()}")
    except urllib.error.URLError as e:
        _die(f"server unreachable: {e.reason}")
    except (TimeoutError, socket.timeout):
        _die(f"server did not answer within {_STORE_TIMEOUT} s")


def read_value(key: str, stream: TextIO) -> str:
    raw = getpass.getpass(f"Value for {key}: ") if stream.isatty() else stream.read()
    return raw[:-1] if raw.endswith("\n") else raw


def set_param(key: str, stream: TextIO = sys.stdin) -> None:
    if not _VARIABLE_NAME.fullmatch(key):
        _die(f"not a valid variable name: {key!r}")
    value = read_value(key, stream)
    if not value:
        _die(f"no value to store for {key}")
    store_param(key, value)
    print(f"Stored {key}", file=sys.stderr)


def rm_param(key: str) -> None:
    if not _VARIABLE_NAME.fullmatch(key):
        _die(f"not a valid variable name: {key!r}")
    if not _keyguard_available():
        _die("envify --rm needs keyguard, so run it on the Mac; the bridge cannot delete")
    result = subprocess.run(["keyguard", "rm", key])
    if result.returncode != 0:
        sys.exit(result.returncode)


# ---------------------------------------------------------------------------
# Listing
# ---------------------------------------------------------------------------


def list_params() -> None:
    if _keyguard_reaches_keychain():
        result = subprocess.run(["keyguard", "list"])
        sys.exit(result.returncode)
    host = _require_host()
    print(_server_get(host, "_keys", timeout=_CACHE_TIMEOUT), end="")


# ---------------------------------------------------------------------------
# Bridge
# ---------------------------------------------------------------------------


def _bridge_call(host: str, path: str, *, method: str = "GET", data: bytes | None = None) -> str:
    request = urllib.request.Request(
        f"http://{host}:{_SERVER_PORT}/_bridge/{path}", data=data, method=method, headers=_caller_headers(),
    )
    deadline = time.monotonic() + _TOUCH_ID_WAIT
    while True:
        try:
            with urllib.request.urlopen(request, timeout=_BRIDGE_TIMEOUT) as resp:
                return resp.read().decode()
        except urllib.error.HTTPError as e:
            _die_unless_prompt_busy(e, deadline)
        except urllib.error.URLError as e:
            _die(f"bridge unreachable: {e.reason}")
        except (TimeoutError, socket.timeout):
            _die(f"bridge did not answer within {_BRIDGE_TIMEOUT} s")
        time.sleep(_PROMPT_BUSY_POLL)


def _die_unless_prompt_busy(error: urllib.error.HTTPError, deadline: float) -> None:
    if error.code != HTTPStatus.TOO_MANY_REQUESTS or time.monotonic() >= deadline:
        _die(f"bridge returned {error.code}: {error.read().decode().strip()}")


def list_bridge_endpoints(*, include_private: bool = False) -> None:
    host = _require_host()
    print(_bridge_call(host, "list?all=1" if include_private else "list"), end="")


def call_bridge_endpoint(name: str, body: bytes | None = None) -> None:
    host = _require_host()
    print(_bridge_call(host, name, method="POST", data=body), end="")


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="envify",
        description="Resolve keyguard secrets or invoke Mac bridge endpoints.",
        epilog='Load secrets into the shell with: source envify VAR1 VAR2',
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    group = parser.add_mutually_exclusive_group()
    group.add_argument(
        "--list", action="store_true", dest="list_keys",
        help="list all available secret names",
    )
    group.add_argument(
        "--set", metavar="VAR", dest="set_key",
        help="store a secret; the value is read from stdin, or prompted for without echo",
    )
    group.add_argument(
        "--rm", metavar="VAR", dest="rm_key",
        help="remove a secret (runs keyguard rm, so on the Mac)",
    )
    group.add_argument(
        "--bridge-list", action="store_true", dest="bridge_list",
        help="list public Mac bridge endpoints (JSON; no Touch ID)",
    )
    group.add_argument(
        "--bridge", metavar="ENDPOINT",
        help="call a Mac bridge endpoint via POST (a private one asks Touch ID, naming its command)",
    )
    parser.add_argument(
        "--all", action="store_true", dest="all_endpoints",
        help="with --bridge-list: include private endpoints (asks Touch ID)",
    )
    parser.add_argument(
        "--stdin", action="store_true", dest="bridge_stdin",
        help="with --bridge: send stdin as the request body (endpoints with stdin: true)",
    )
    parser.add_argument(
        "vars", nargs="*", metavar="VAR",
        help="secret names to resolve (outputs export statements)",
    )
    return parser


def main(argv: list[str] | None = None) -> None:
    _load_global_env()
    parser = _build_parser()
    args = parser.parse_args(argv)
    if args.bridge_stdin and not args.bridge:
        parser.error("--stdin requires --bridge")

    if args.list_keys:
        list_params()
    elif args.set_key:
        set_param(args.set_key)
    elif args.rm_key:
        rm_param(args.rm_key)
    elif args.bridge_list:
        list_bridge_endpoints(include_private=args.all_endpoints)
    elif args.bridge:
        call_bridge_endpoint(args.bridge, sys.stdin.buffer.read() if args.bridge_stdin else None)
    elif args.vars:
        resolve_params(args.vars)


if __name__ == "__main__":
    main()
