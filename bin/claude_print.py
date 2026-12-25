"""Ask Claude one question from a script, without tools, settings or a kept session."""
from __future__ import annotations

import shutil
import tempfile
from pathlib import Path
from subprocess import SubprocessError, run
from typing import Final

MODEL: Final = "sonnet"


def claude() -> str:
    """The SSH session has the system PATH only, where the installer's link is not."""
    return shutil.which("claude") or str(Path.home() / ".local" / "bin" / "claude")


def ask_claude(prompt: str, stdin: str, timeout_seconds: int) -> str | None:
    """Claude's reply to the prompt and the text on its stdin, or None where it gives none in time."""
    command = [
        claude(), "-p", prompt, "--model", MODEL, "--tools", "",
        "--setting-sources", "", "--strict-mcp-config", "--disable-slash-commands",
        "--no-session-persistence", "--output-format", "text",
    ]
    # An empty working directory keeps a repository's CLAUDE.md out of the model's context.
    with tempfile.TemporaryDirectory() as scratch:
        try:
            result = run(command, input=stdin, cwd=scratch, capture_output=True, text=True,
                         timeout=timeout_seconds, check=False)
        except (SubprocessError, OSError):
            return None
    return result.stdout if result.returncode == 0 else None
