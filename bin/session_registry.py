"""The sessions cl runs, kept on disk so a restart can reopen the Claude ones it cut short.

Every running cl holds an exclusive lock on its record and deletes the record when the
session ends on purpose. The kernel drops the lock however cl dies, so a record nobody
holds belongs to a session that was interrupted, unless the session runs again since:
resumed by another cl, or by a claude started without cl, as web-terminal does on the devbox.
"""
from __future__ import annotations

import fcntl
import json
import os
import shlex
import shutil
import signal
import threading
import time
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from enum import Enum
from pathlib import Path
from subprocess import SubprocessError, run
from typing import IO, Final, Protocol, Union
from uuid import UUID, uuid4

import scriptlog

LAUNCHER: Final = "cl"
FOLLOW_INTERVAL: Final = timedelta(seconds=2)
CLOCK_SKEW: Final = timedelta(seconds=30)
TMUX_TIMEOUT_SECONDS: Final = 5
PS_TIMEOUT_SECONDS: Final = 5
DOCKER_TIMEOUT_SECONDS: Final = 5
TMUX_EXIT_GRACE: Final = timedelta(seconds=1)
TMUX_POLL_INTERVAL: Final = timedelta(milliseconds=100)
FALLBACK_TMUX_SESSION: Final = "main"
STATE_DIR: Final = Path.home() / ".local" / "state" / LAUNCHER
REGISTRY_DIR: Final = STATE_DIR / "sessions"
SIGNAL_EXIT_BASE: Final = 128
PS_START_FORMAT: Final = "%a %b %d %H:%M:%S %Y"
AGY_LOCK_SCRIPT: Final = (
    "pid=$(ps -A -o pid= -o comm= 2>/dev/null"
    " | awk '{ name = $2; sub(/.*\\//, \"\", name); if (name == \"agy\") { print $1; exit } }');"
    ' [ -n "$pid" ] || exit 0;'
    ' ls -l "/proc/$pid/fd" 2>/dev/null'
    " | sed -n 's|.* -> .*/presence/\\([0-9a-f-]\\{36\\}\\)\\.lock$|\\1|p' | head -n 1"
)


@dataclass(frozen=True)
class Mount:
    """A host folder and where the container sees it, so paths a container prints can be opened on the host."""

    host: Path
    container: str


class Agent(Enum):
    CLAUDE = "claude"
    OPENCODE = "opencode"
    AGY = "agy"


@dataclass(frozen=True)
class Container:
    """The docker container a run lives in, and the docker binary that reaches it from a shell without Homebrew's PATH."""

    name: str
    docker: Path

    def to_dict(self) -> dict[str, str]:
        return {"name": self.name, "docker": str(self.docker)}

    @classmethod
    def from_dict(cls, data: dict[str, str] | None) -> Container | None:
        return cls(data["name"], Path(data["docker"])) if data else None


@dataclass(frozen=True)
class Picker:
    """What cl's resume picker lists while it waits for a pick, so web-terminal can offer the same conversations."""

    folder: Path
    all_projects: bool
    search: str

    def to_dict(self) -> dict[str, str | bool]:
        return {"folder": str(self.folder), "allProjects": self.all_projects, "search": self.search}

    @classmethod
    def from_dict(cls, data: dict | None) -> Picker | None:
        return cls(Path(data["folder"]), data["allProjects"], data["search"]) if data else None


@dataclass(frozen=True)
class SessionRecord:
    """One cl run. tmux_pane, pid, agent, container, mounts, claude_sessions and picker let web-terminal find what a pane runs."""

    session_id: UUID | None
    cwd: Path
    cl_args: tuple[str, ...]
    tmux_session: str | None
    started_at: datetime
    tmux_pane: str | None = None
    pid: int | None = None
    mounts: tuple[Mount, ...] = ()
    claude_sessions: Path | None = None
    agent: Agent = Agent.CLAUDE
    container: Container | None = None
    picker: Picker | None = None

    def to_json(self) -> str:
        return json.dumps({
            "sessionId": str(self.session_id) if self.session_id else None,
            "cwd": str(self.cwd),
            "clArgs": list(self.cl_args),
            "tmuxSession": self.tmux_session,
            "startedAt": self.started_at.isoformat(),
            "tmuxPane": self.tmux_pane,
            "pid": self.pid,
            "mounts": [{"host": str(mount.host), "container": mount.container} for mount in self.mounts],
            "claudeSessions": str(self.claude_sessions) if self.claude_sessions else None,
            "agent": self.agent.value,
            "container": self.container.to_dict() if self.container else None,
            "picker": self.picker.to_dict() if self.picker else None,
        })

    @classmethod
    def from_json(cls, text: str) -> SessionRecord:
        data = json.loads(text)
        claude_sessions = data.get("claudeSessions")
        return cls(
            session_id=UUID(data["sessionId"]) if data["sessionId"] else None,
            cwd=Path(data["cwd"]),
            cl_args=tuple(data["clArgs"]),
            tmux_session=data["tmuxSession"],
            started_at=datetime.fromisoformat(data["startedAt"]),
            tmux_pane=data.get("tmuxPane"),
            pid=data.get("pid"),
            mounts=tuple(Mount(Path(mount["host"]), mount["container"]) for mount in data.get("mounts", ())),
            claude_sessions=Path(claude_sessions) if claude_sessions else None,
            agent=Agent(data.get("agent", Agent.CLAUDE.value)),
            container=Container.from_dict(data.get("container")),
            picker=Picker.from_dict(data.get("picker")),
        )

    def resume_command(self) -> str:
        return shlex.join([LAUNCHER, "-r", str(self.session_id), *self.cl_args])


def signal_of(returncode: int) -> int | None:
    """The signal that ended a child: Popen reports it negative, docker as 128 + n."""
    if returncode < 0:
        return -returncode
    signum = returncode - SIGNAL_EXIT_BASE
    return signum if signum > 0 and signum in signal.valid_signals() else None


def ended_by_user(signum: int | None, in_tmux: bool) -> bool:
    """A pod kill or a reboot arrives as SIGKILL and never reaches cl.

    In tmux a hangup means its window was closed (ctrl+q), unless the server went down and
    hung up every pane at once: a crash, or a stray `tmux kill-server`. Outside tmux it is
    just as likely a dropped connection, and reopening a session costs less than losing it.
    """
    if signum is None or signum == signal.SIGINT:
        return True
    return signum == signal.SIGHUP and in_tmux and _tmux_outlives_hangup()


def _tmux_outlives_hangup() -> bool:
    """A dying server hangs up its panes before it exits, so give it a moment to go."""
    deadline = time.monotonic() + TMUX_EXIT_GRACE.total_seconds()
    while _tmux_server_running():
        if time.monotonic() >= deadline:
            return True
        time.sleep(TMUX_POLL_INTERVAL.total_seconds())
    return False


def _tmux_server_running() -> bool:
    try:
        _tmux("list-sessions")
    except (OSError, SubprocessError):
        return False
    return True


def current_tmux_pane() -> str | None:
    pane = os.environ.get("TMUX_PANE")
    return pane if os.environ.get("TMUX") and pane else None


def current_tmux_session() -> str | None:
    pane = current_tmux_pane()
    if pane is None:
        return None
    try:
        return _tmux("display-message", "-p", "-t", pane, "#{session_name}") or None
    except (OSError, SubprocessError):
        return None


def remove_run_files(record: SessionRecord) -> None:
    """The folder that held this run's Claude pid file, once the record that names it goes."""
    if record.claude_sessions is not None:
        shutil.rmtree(record.claude_sessions, ignore_errors=True)


def note_conversation(log: Path | None, session_id: UUID, cwd: Path) -> None:
    """Append which folder a conversation ran in, which its transcript does not say for a container's /workspace."""
    if log is None:
        return
    try:
        log.parent.mkdir(parents=True, exist_ok=True)
        with log.open("a") as handle:
            handle.write(f"{session_id}\t{cwd}\n")
    except OSError as error:
        scriptlog.warn(f"Could not note the folder of {session_id}: {error}")


@dataclass(frozen=True)
class _ProcessState:
    session_id: UUID
    started_at: datetime
    pid_domain: str


def _read_process_state(path: Path) -> _ProcessState | None:
    try:
        data = json.loads(path.read_text())
        return _ProcessState(
            session_id=UUID(data["sessionId"]),
            started_at=datetime.fromtimestamp(data["startedAt"] / 1000, timezone.utc),
            pid_domain=str(data.get("pidDomain", "")),
        )
    except (OSError, ValueError, KeyError, TypeError):
        return None


class ClaudeProcess:
    """Claude Code keeps <pid>.json per running process, naming the session it shows now.

    That name changes on /clear or /resume. Each docker container numbers its processes
    from 1, so containers sharing ~/.claude can write the same file: the pid domain tells
    this process apart from another that took the file over. A directory of its own
    (alone) holds this process's file only, whatever its pid and first session.
    """

    def __init__(
        self, directory: Path, since: datetime, pid: int | None, session_id: UUID | None, alone: bool = False,
    ) -> None:
        self._directory = directory
        self._since = since - CLOCK_SKEW
        self._file = directory / f"{pid}.json" if pid else None
        self._first_session_id = session_id
        self._alone = alone
        self._pid_domain: str | None = None

    def session_id(self) -> UUID | None:
        if self._file is None:
            self._file = self._find_by_session()
        state = _read_process_state(self._file) if self._file else None
        return state.session_id if state and self._is_ours(state) else None

    def _is_ours(self, state: _ProcessState) -> bool:
        if state.started_at < self._since:
            return False
        if self._pid_domain is None:
            self._pid_domain = state.pid_domain
        return state.pid_domain == self._pid_domain

    def _find_by_session(self) -> Path | None:
        if self._alone:
            return next(iter(sorted(self._directory.glob("*.json"))), None)
        if self._first_session_id is None:
            return None
        for path in self._directory.glob("*.json"):
            state = _read_process_state(path)
            if state and state.session_id == self._first_session_id and state.started_at >= self._since:
                return path
        return None


class _SessionFinder(Protocol):
    def session_id(self) -> UUID | None: ...


class AgyProcess:
    """Finds the conversation UUID that agy holds open in a container via its presence lock."""

    def __init__(self, container: Container) -> None:
        self._container = container

    def session_id(self) -> UUID | None:
        try:
            result = run(
                [str(self._container.docker), "exec", self._container.name, "sh", "-c", AGY_LOCK_SCRIPT],
                check=False, capture_output=True, text=True, timeout=DOCKER_TIMEOUT_SECONDS,
            )
        except (OSError, SubprocessError):
            return None
        if result.returncode != 0:
            return None
        try:
            return UUID(result.stdout.strip())
        except ValueError:
            return None


def _write(handle: IO[str], record: SessionRecord) -> None:
    handle.seek(0)
    handle.truncate()
    handle.write(record.to_json())
    handle.flush()
    os.fsync(handle.fileno())


class TrackedSession:
    def __init__(
        self, handle: IO[str], path: Path, record: SessionRecord, processes: Path, conversations: Path | None = None,
    ) -> None:
        self._handle = handle
        self._path = path
        self._record = record
        self._processes = processes
        self._conversations = conversations
        self._lock = threading.RLock()
        self._finished = threading.Event()

    @classmethod
    def start(
        cls, directory: Path, record: SessionRecord, processes: Path, conversations: Path | None = None,
    ) -> TrackedSession:
        """Lock before the record shows up under its name, so restore never claims a live one."""
        directory.mkdir(parents=True, exist_ok=True)
        path = directory / f"{uuid4()}.json"
        staging = path.with_suffix(".tmp")
        handle = staging.open("x")
        fcntl.flock(handle, fcntl.LOCK_EX)
        _write(handle, record)
        os.replace(staging, path)
        if record.session_id is not None:
            note_conversation(conversations, record.session_id, record.cwd)
        return cls(handle, path, record, processes, conversations)

    def __enter__(self) -> TrackedSession:
        return self

    def __exit__(self, *_exc: object) -> None:
        self.finish(None)

    def follow(self, pid: int | None) -> None:
        finder: _SessionFinder
        if self._record.agent == Agent.AGY:
            if self._record.container is None:
                return
            finder = AgyProcess(self._record.container)
        elif self._record.agent == Agent.CLAUDE:
            own = self._record.claude_sessions
            finder = ClaudeProcess(
                own or self._processes, self._record.started_at, pid, self._record.session_id, alone=own is not None,
            )
        else:
            return
        threading.Thread(target=self._follow, args=(finder,), daemon=True).start()

    def finish(self, signum: int | None) -> None:
        with self._lock:
            if self._finished.is_set():
                return
            self._finished.set()
            if ended_by_user(signum, self._record.tmux_session is not None):
                self._path.unlink(missing_ok=True)
                remove_run_files(self._record)
            self._handle.close()

    def _follow(self, process: _SessionFinder) -> None:
        while not self._finished.wait(FOLLOW_INTERVAL.total_seconds()):
            session_id = process.session_id()
            if session_id is not None:
                self._update(session_id)

    def _update(self, session_id: UUID) -> None:
        with self._lock:
            if self._finished.is_set() or session_id == self._record.session_id:
                return
            self._record = replace(self._record, session_id=session_id)
            _write(self._handle, self._record)
            note_conversation(self._conversations, session_id, self._record.cwd)


class Untracked:
    def __enter__(self) -> Untracked:
        return self

    def __exit__(self, *_exc: object) -> None:
        pass

    def follow(self, pid: int | None) -> None:
        pass

    def finish(self, signum: int | None) -> None:
        pass


UNTRACKED: Final = Untracked()
Session = Union[TrackedSession, Untracked]


def held(path: Path) -> bool:
    """Whether a running cl still holds this record."""
    try:
        handle = path.open("r")
    except OSError:
        return False
    with handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            return True
        fcntl.flock(handle, fcntl.LOCK_UN)
    return False


def running(directory: Path) -> list[tuple[Path, SessionRecord]]:
    """The records of the sessions a live cl runs right now."""
    found = []
    for path in sorted(directory.glob("*.json")):
        if not held(path):
            continue
        try:
            found.append((path, SessionRecord.from_json(path.read_text())))
        except (OSError, ValueError, KeyError, TypeError):
            continue
    return found


@dataclass
class _Claim:
    path: Path
    handle: IO[str]

    @classmethod
    def take(cls, path: Path) -> _Claim | None:
        try:
            handle = path.open("r+")
        except OSError:
            return None
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            handle.close()
            return None
        return cls(path, handle)

    def record(self) -> SessionRecord | None:
        self.handle.seek(0)
        try:
            return SessionRecord.from_json(self.handle.read())
        except (ValueError, KeyError, TypeError):
            return None

    def release(self, discard: bool) -> None:
        if discard:
            self.path.unlink(missing_ok=True)
        self.handle.close()


def _process_start(pid: int) -> datetime | None:
    try:
        result = run(
            ["ps", "-o", "lstart=", "-p", str(pid)],
            check=True, capture_output=True, text=True, timeout=PS_TIMEOUT_SECONDS, env={**os.environ, "LC_ALL": "C"},
        )
        return datetime.strptime(result.stdout.strip(), PS_START_FORMAT).astimezone()
    except (OSError, SubprocessError, ValueError):
        return None


@dataclass(frozen=True)
class _RunningSessions:
    """The sessions that run now, each with the start of its newest cl, and the pid files of the claude processes."""

    started: dict[UUID, datetime]
    process_files: tuple[tuple[int, _ProcessState], ...]

    @classmethod
    def read(cls, directory: Path, processes: Path) -> _RunningSessions:
        started: dict[UUID, datetime] = {}
        for _, record in running(directory):
            if record.session_id is not None:
                started[record.session_id] = max(record.started_at, started.get(record.session_id, record.started_at))
        states = ((path.stem, _read_process_state(path)) for path in processes.glob("*.json"))
        return cls(started, tuple((int(pid), state) for pid, state in states if pid.isdecimal() and state))

    def resumed(self, record: SessionRecord) -> bool:
        """Another cl that counts holds a record for a moment too, so only a newer record than this one tells of a resume."""
        if record.session_id is None:
            return False
        started = self.started.get(record.session_id)
        return (started is not None and started > record.started_at) or self._has_process(record.session_id)

    def _has_process(self, session_id: UUID) -> bool:
        """A restart leaves pid files behind and hands their pids out again, so the process must have started when the file says."""
        for pid, state in self.process_files:
            if state.session_id != session_id:
                continue
            start = _process_start(pid)
            if start is not None and abs(start - state.started_at) <= CLOCK_SKEW:
                return True
        return False


@dataclass(frozen=True)
class Registry:
    directory: Path
    claude_processes: Path
    transcripts: Path
    conversations: Path | None = None

    def track(self, record: SessionRecord | None) -> Session:
        if record is None:
            return UNTRACKED
        try:
            return TrackedSession.start(self.directory, record, self.claude_processes, self.conversations)
        except OSError as error:
            scriptlog.warn(f"This session will not be restorable: {error}")
            return UNTRACKED

    def count_interrupted(self) -> int:
        """How many sessions restore would reopen, leaving the record of each in place."""
        count = 0
        for claim in self._claims():
            record = claim.record()
            count += record is not None and self._resumable(record)
            claim.release(discard=False)
        return count

    def restore(self) -> int:
        """Reopen each interrupted session in a tmux window of the session it ran in."""
        claims = self._claims()
        if not claims:
            scriptlog.info("No interrupted sessions to restore")
            return 0
        fallback = current_tmux_session() or FALLBACK_TMUX_SESSION
        reopened = [self._reopen(claim, fallback) for claim in claims]
        return 0 if all(reopened) else 1

    def _reopen(self, claim: _Claim, fallback: str) -> bool:
        record = claim.record()
        if record is None or not self._resumable(record):
            claim.release(discard=True)
            if record is not None:
                remove_run_files(record)
            return True
        target = record.tmux_session or fallback
        try:
            open_window(target, record.cwd, record.resume_command())
        except (OSError, SubprocessError) as error:
            scriptlog.error(f"Could not reopen {record.session_id}: {error}")
            claim.release(discard=False)
            return False
        claim.release(discard=True)
        remove_run_files(record)
        scriptlog.success(f"Reopened {record.session_id} in tmux session {target}")
        return True

    def _claims(self) -> list[_Claim]:
        """The records nobody holds, without those of sessions that run again, which it drops."""
        running_now = _RunningSessions.read(self.directory, self.claude_processes)
        claims = []
        for claim in filter(None, map(_Claim.take, sorted(self.directory.glob("*.json")))):
            record = claim.record()
            if record is not None and running_now.resumed(record):
                claim.release(discard=True)
                remove_run_files(record)
            else:
                claims.append(claim)
        return claims

    def _resumable(self, record: SessionRecord) -> bool:
        """A session killed before its first prompt left no transcript to resume."""
        return (
            record.agent == Agent.CLAUDE
            and record.session_id is not None
            and (self.transcripts / f"{record.session_id}.jsonl").is_file()
        )


def _tmux(*args: str) -> str:
    result = run(["tmux", *args], check=True, capture_output=True, text=True, timeout=TMUX_TIMEOUT_SECONDS)
    return result.stdout.strip()


def _has_tmux_session(name: str) -> bool:
    try:
        _tmux("has-session", "-t", f"={name}")
    except (OSError, SubprocessError):
        return False
    return True


def open_window(tmux_session: str, cwd: Path, command: str) -> None:
    """Type the command into a fresh shell, so the window outlives the session as a normal one does."""
    directory = str(cwd if cwd.is_dir() else Path.home())
    if _has_tmux_session(tmux_session):
        placement = ["new-window", "-d", "-t", f"={tmux_session}:"]
    else:
        placement = ["new-session", "-d", "-s", tmux_session]
    pane = _tmux(*placement, "-c", directory, "-P", "-F", "#{pane_id}")
    _tmux("send-keys", "-t", pane, "-l", command)
    _tmux("send-keys", "-t", pane, "Enter")

