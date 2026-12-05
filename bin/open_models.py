from __future__ import annotations

import json
import re
import shutil
import sys
from dataclasses import dataclass
from pathlib import Path
from subprocess import PIPE, run
from typing import Callable, Final

import envify

OPENCODE_ROOT: Final = Path.home() / "Projects" / "private" / "opencode"
OPENCODE_CONFIG: Final = Path("opencode") / "config" / "opencode" / "opencode.json"
CONTAINER_OPENCODE_CONFIG: Final = Path.home() / ".config" / "opencode" / "opencode.json"
ENV_REF_PATTERN: Final[re.Pattern[str]] = re.compile(r"^\{env:([A-Za-z_][A-Za-z0-9_]*)\}$")
DOCKER_ENV_MARKER: Final = Path("/.dockerenv")


@dataclass(frozen=True)
class OpenModel:
    provider: str
    provider_name: str
    model_id: str
    display_name: str
    base_url: str
    api_key_env: str | None = None
    context_limit: int | None = None

    @property
    def spec(self) -> str:
        return f"{self.provider}/{self.model_id}"

    @property
    def openai_base_url(self) -> str:
        cleaned = self.base_url.rstrip("/")
        return cleaned if cleaned.endswith("/v1") else f"{cleaned}/v1"


def anthropic_base_url(base_url: str) -> str:
    cleaned = base_url.rstrip("/")
    return cleaned[:-3] if cleaned.endswith("/v1") else cleaned


def host_reachable_url(url: str, in_docker: bool | None = None) -> str:
    inside = DOCKER_ENV_MARKER.exists() if in_docker is None else in_docker
    return url if inside else url.replace("host.docker.internal", "localhost")


def extract_env_ref(api_key: object) -> str | None:
    if not isinstance(api_key, str):
        return None
    match = ENV_REF_PATTERN.fullmatch(api_key)
    return match.group(1) if match else None


def _context_limit(meta: object) -> int | None:
    if not isinstance(meta, dict):
        return None
    limit = meta.get("limit")
    if not isinstance(limit, dict):
        return None
    context = limit.get("context")
    return context if isinstance(context, int) and context > 0 else None


def _provider_models(provider_key: str, provider: object) -> list[OpenModel]:
    if not isinstance(provider, dict):
        return []
    options = provider.get("options")
    models = provider.get("models")
    if not isinstance(options, dict) or not isinstance(models, dict):
        return []
    base_url = options.get("baseURL")
    if not isinstance(base_url, str) or not base_url.strip():
        return []
    anthropic_url = anthropic_base_url(base_url)
    api_key_env = extract_env_ref(options.get("apiKey"))
    provider_name = provider.get("name") if isinstance(provider.get("name"), str) else provider_key
    result: list[OpenModel] = []
    for model_id, meta in models.items():
        if not isinstance(model_id, str):
            continue
        display_name = meta.get("name") if isinstance(meta, dict) and isinstance(meta.get("name"), str) else model_id
        result.append(OpenModel(
            provider=provider_key,
            provider_name=provider_name,
            model_id=model_id,
            display_name=display_name,
            base_url=anthropic_url,
            api_key_env=api_key_env,
            context_limit=_context_limit(meta),
        ))
    return result


def load_open_models(config_path: Path) -> list[OpenModel]:
    try:
        data = json.loads(config_path.read_text())
    except (OSError, ValueError):
        return []
    providers = data.get("provider")
    if not isinstance(providers, dict):
        return []
    models: list[OpenModel] = []
    for provider_key, provider in providers.items():
        models.extend(_provider_models(provider_key, provider))
    return models


def match_open_models(models: list[OpenModel], query: str) -> list[OpenModel]:
    needle = query.strip().lower()
    exact = [m for m in models if needle in (m.spec.lower(), m.model_id.lower())]
    if exact:
        return exact
    return [
        m for m in models
        if needle in f"{m.spec} {m.display_name} {m.provider_name}".lower()
    ]


def pick_open_model_fzf(
    models: list[OpenModel],
    query: str,
    run_fn: Callable = run,
    which_fn: Callable[[str], str | None] = shutil.which,
) -> OpenModel:
    if which_fn("fzf") is None:
        print("Error: fzf is required for interactive model selection; pass a model query", file=sys.stderr)
        sys.exit(1)
    by_spec = {m.spec: m for m in models}
    rows = "\n".join(f"{m.spec}\t{m.display_name} ({m.provider_name})" for m in models)
    cmd = ["fzf", "--prompt=Open model> ", "--height=40%", "--reverse", "--delimiter=\t", "--with-nth=1,2"]
    if query:
        cmd.extend(["--query", query])
    result = run_fn(cmd, input=rows, stdout=PIPE, text=True)
    if result.returncode != 0 or not result.stdout.strip():
        sys.exit(1)
    selected_spec = result.stdout.strip().split("\t", 1)[0]
    return by_spec[selected_spec]


def select_open_model(
    models: list[OpenModel],
    query: str,
    picker_fn: Callable[[list[OpenModel], str], OpenModel] = pick_open_model_fzf,
) -> OpenModel:
    if not models:
        print("Error: No open models found in opencode.json", file=sys.stderr)
        sys.exit(1)
    if not query:
        return picker_fn(models, "")
    matches = match_open_models(models, query)
    if len(matches) == 1:
        return matches[0]
    if not matches:
        available = ", ".join(m.spec for m in models)
        print(f"Error: No open model matched '{query}'. Available: {available}", file=sys.stderr)
        sys.exit(1)
    return picker_fn(matches, query)


def resolve_open_model_token(
    choice: OpenModel,
    source_env: dict[str, str],
    envify_mod=envify,
) -> tuple[str, dict[str, str]]:
    if choice.api_key_env is None:
        return choice.provider, source_env
    existing = source_env.get(choice.api_key_env)
    if existing:
        return existing, source_env
    try:
        loaded = envify_mod.values_via_shell((choice.api_key_env,), source_env)
    except envify_mod.EnvifyError as exc:
        print(f"Error: Could not load {choice.api_key_env} via envify: {exc}", file=sys.stderr)
        sys.exit(1)
    token = loaded.get(choice.api_key_env, "")
    if not token:
        print(f"Error: {choice.api_key_env} is empty or could not be loaded", file=sys.stderr)
        sys.exit(1)
    return token, {**source_env, **loaded}


def default_config_path(
    opencode_root: Path = OPENCODE_ROOT,
    container_config: Path = CONTAINER_OPENCODE_CONFIG,
) -> Path:
    repo_config = opencode_root / OPENCODE_CONFIG
    return repo_config if repo_config.is_file() else container_config
