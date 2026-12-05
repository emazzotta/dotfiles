from __future__ import annotations

import json
import sys
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace

import pytest


@pytest.fixture
def ask_local(load_script):
    return load_script("ask-local")


def _write_config(root: Path, providers: dict) -> Path:
    config = root / "opencode.json"
    config.write_text(json.dumps({"provider": providers}))
    return config


SAMPLE_PROVIDERS = {
    "lm-studio": {
        "name": "LM Studio (local)",
        "options": {"baseURL": "http://host.docker.internal:1234/v1"},
        "models": {"gemma-4-26b": {"name": "Gemma 4 26B"}},
    },
    "unsloth": {
        "name": "Unsloth (local)",
        "options": {
            "baseURL": "http://host.docker.internal:8888/v1",
            "apiKey": "{env:UNSLOTH_MAC_API}",
        },
        "models": {"unsloth/Qwen4-35B": {"name": "Qwen4 35B"}},
    },
}


class TestAskLocal:
    def test_should_build_user_message_from_prompt_files_and_stdin(self, ask_local, tmp_path):
        sample = tmp_path / "note.txt"
        sample.write_text("hello file")

        result = ask_local.build_user_message("summarise this", [sample], "piped log")

        assert "summarise this" in result
        assert "### " in result and "hello file" in result
        assert "### stdin\n```\npiped log\n```" in result

    def test_should_complete_models_without_network_or_envify(self, ask_local, tmp_path, monkeypatch, capsys):
        config = _write_config(tmp_path, SAMPLE_PROVIDERS)
        monkeypatch.setattr(ask_local.open_models, "default_config_path", lambda: config)

        rc = ask_local.main(["--complete", "models"])

        assert rc == 0
        lines = capsys.readouterr().out.splitlines()
        assert lines == ["lm-studio/gemma-4-26b", "unsloth/unsloth/Qwen4-35B"]

    def test_should_list_models_with_display_names(self, ask_local, tmp_path, monkeypatch, capsys):
        config = _write_config(tmp_path, SAMPLE_PROVIDERS)
        monkeypatch.setattr(ask_local.open_models, "default_config_path", lambda: config)

        rc = ask_local.main(["--list"])

        assert rc == 0
        out = capsys.readouterr().out
        assert "unsloth/unsloth/Qwen4-35B\tQwen4 35B (Unsloth (local))" in out

    def test_should_post_chat_completion_and_print_reply(self, ask_local, tmp_path, monkeypatch, capsys):
        config = _write_config(tmp_path, SAMPLE_PROVIDERS)
        monkeypatch.setattr(ask_local.open_models, "default_config_path", lambda: config)
        monkeypatch.setattr(ask_local.open_models, "host_reachable_url", lambda url: url)
        monkeypatch.setattr(ask_local, "_read_stdin_if_piped", lambda: "")
        monkeypatch.setenv("UNSLOTH_MAC_API", "tok-123")
        captured = []

        class FakeResponse:
            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

            def read(self):
                return json.dumps({
                    "choices": [{"message": {"content": "all done"}}],
                }).encode("utf-8")

        def fake_urlopen(req, timeout=None):
            captured.append((req.full_url, dict(req.header_items()), json.loads(req.data.decode("utf-8")), timeout))
            return FakeResponse()

        monkeypatch.setattr(ask_local, "urlopen", fake_urlopen)

        rc = ask_local.main(["-m", "Qwen4", "-s", "be terse", "explain x"])

        assert rc == 0
        assert capsys.readouterr().out.strip() == "all done"
        url, headers, payload, _timeout = captured[0]
        assert url == "http://host.docker.internal:8888/v1/chat/completions"
        assert headers["Authorization"] == "Bearer tok-123"
        assert payload["model"] == "unsloth/Qwen4-35B"
        assert payload["messages"] == [
            {"role": "system", "content": "be terse"},
            {"role": "user", "content": "explain x"},
        ]

    def test_should_rewrite_host_docker_internal_to_localhost_outside_docker(self, ask_local):
        url = ask_local.open_models.host_reachable_url(
            "http://host.docker.internal:1234/v1", in_docker=False,
        )
        assert url == "http://localhost:1234/v1"

    def test_should_error_when_no_prompt_file_or_stdin_is_given(self, ask_local, tmp_path, monkeypatch):
        config = _write_config(tmp_path, SAMPLE_PROVIDERS)
        monkeypatch.setattr(ask_local.open_models, "default_config_path", lambda: config)
        monkeypatch.setattr(ask_local, "_read_stdin_if_piped", lambda: "")

        with pytest.raises(SystemExit, match="2"):
            ask_local.main(["-m", "Qwen4"])
