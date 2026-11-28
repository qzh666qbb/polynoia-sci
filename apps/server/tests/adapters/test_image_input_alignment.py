"""Image-input alignment tests (spec 09 §9.6⑦ / §9.7⑥).

ACP capability negotiation + codex direct-transport image staging/argv.
"""

from __future__ import annotations

import base64
from types import SimpleNamespace

from polynoia.adapters import acp as acp_runtime
from polynoia.adapters.codex import CodexSession


def test_media_capability_unadvertised_sends() -> None:
    # No promptCapabilities → legacy behavior (send), avoids regression.
    assert acp_runtime._media_capability({}, "image") is True
    assert acp_runtime._media_capability({"loadSession": True}, "image") is True


def test_media_capability_explicit_true_sends() -> None:
    caps = {"promptCapabilities": {"image": True, "audio": False}}
    assert acp_runtime._media_capability(caps, "image") is True
    assert acp_runtime._media_capability(caps, "audio") is False


def test_media_capability_explicit_false_degrades() -> None:
    caps = {"promptCapabilities": {"image": False}}
    assert acp_runtime._media_capability(caps, "image") is False
    # Advertised but image omitted → SDK default False → degrade.
    assert acp_runtime._media_capability({"promptCapabilities": {}}, "image") is False


def _session(tmp_path) -> CodexSession:
    return CodexSession(
        sandbox=SimpleNamespace(root=tmp_path),
        codex_home=tmp_path,
        model=None,
        system_prompt=None,
        extra_env={},
        agent_id="codex",
    )


def test_codex_build_argv_injects_image_flags(tmp_path) -> None:
    adapter = _session(tmp_path)
    argv = adapter._build_argv("hello", ["/tmp/a.png", "/tmp/b.jpg"])
    assert argv[-1] == "hello"
    assert "--image" in argv
    i = argv.index("--image")
    assert argv[i + 1] == "/tmp/a.png"
    assert argv.index("/tmp/b.jpg") > i
    # No images → no --image flag.
    assert "--image" not in adapter._build_argv("hello")


def test_codex_stage_image_paths(tmp_path) -> None:
    adapter = _session(tmp_path)
    png = base64.b64encode(b"\x89PNG\r\n\x1a\nfake").decode()
    atts = [
        {"media_type": "image/png", "data": png, "name": "chart.png"},
        {"media_type": "text/plain", "data": "ignored", "name": "note.txt"},
        {"media_type": "image/png", "data": "!!!not-base64!!!", "name": "bad.png"},
    ]
    paths = adapter._stage_image_paths(atts, "turn1")
    assert len(paths) == 1  # text ignored, corrupt base64 skipped
    staged = tmp_path / ".polynoia" / "turn-images" / "turn1-0.png"
    assert staged.is_file()
    assert staged.read_bytes() == b"\x89PNG\r\n\x1a\nfake"
    assert paths[0] == str(staged)
    assert adapter._stage_image_paths(None, "turn2") == []