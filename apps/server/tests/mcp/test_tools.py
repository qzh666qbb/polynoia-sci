"""Unit tests for Polynoia MCP tools."""

from __future__ import annotations

import asyncio
import subprocess
import sys
from pathlib import Path

import pytest

from polynoia.mcp import tools as tools_module
from polynoia.mcp.tools import TOOL_REGISTRY, ToolContext


@pytest.fixture
async def ctx(tmp_path: Path, monkeypatch):
    monkeypatch.setattr("polynoia.settings.settings.sandbox_root", tmp_path)
    c = ToolContext(conv_id="conv_test", agent_id="test-agent")
    await c.ensure_sandbox()
    yield c
    # cleanup
    await c.sandbox.cleanup()


@pytest.mark.asyncio
async def test_write_then_read(ctx):
    write_res = await TOOL_REGISTRY["write"].execute(
        ctx, {"path": "hello.txt", "content": "world\n"}
    )
    assert write_res["kind"] == "wrote"
    assert write_res["created"] is True
    assert write_res["commit_sha"]

    read_res = await TOOL_REGISTRY["read"].execute(ctx, {"path": "hello.txt"})
    assert read_res["kind"] == "file"
    assert "world" in read_res["content"]


@pytest.mark.asyncio
async def test_edit_targeted_replace(ctx):
    await TOOL_REGISTRY["write"].execute(ctx, {"path": "m.py", "content": "a = 1\nb = 2\nc = 3\n"})
    res = await TOOL_REGISTRY["edit"].execute(
        ctx, {"path": "m.py", "old_string": "b = 2", "new_string": "b = 22"}
    )
    assert res["kind"] == "edited"
    assert res["replacements"] == 1
    assert res["commit_sha"]
    read_res = await TOOL_REGISTRY["read"].execute(ctx, {"path": "m.py"})
    assert "b = 22" in read_res["content"]
    assert "a = 1" in read_res["content"]  # untouched lines preserved


@pytest.mark.asyncio
async def test_edit_not_found(ctx):
    await TOOL_REGISTRY["write"].execute(ctx, {"path": "m.py", "content": "x = 1\n"})
    res = await TOOL_REGISTRY["edit"].execute(
        ctx, {"path": "m.py", "old_string": "nope", "new_string": "y"}
    )
    assert res["kind"] == "error"


@pytest.mark.asyncio
async def test_edit_non_unique_requires_replace_all(ctx):
    await TOOL_REGISTRY["write"].execute(ctx, {"path": "m.py", "content": "v\nv\nv\n"})
    # Ambiguous match → fail loudly.
    res = await TOOL_REGISTRY["edit"].execute(
        ctx, {"path": "m.py", "old_string": "v", "new_string": "w"}
    )
    assert res["kind"] == "error"
    # replace_all → all occurrences replaced.
    res2 = await TOOL_REGISTRY["edit"].execute(
        ctx, {"path": "m.py", "old_string": "v", "new_string": "w", "replace_all": True}
    )
    assert res2["kind"] == "edited"
    assert res2["replacements"] == 3
    read_res = await TOOL_REGISTRY["read"].execute(ctx, {"path": "m.py"})
    assert "v" not in read_res["content"].replace("→", "")  # strip the line-num arrow


@pytest.mark.asyncio
async def test_edit_rejects_empty_and_identical(ctx):
    await TOOL_REGISTRY["write"].execute(ctx, {"path": "m.py", "content": "k = 1\n"})
    empty = await TOOL_REGISTRY["edit"].execute(
        ctx, {"path": "m.py", "old_string": "", "new_string": "z"}
    )
    assert empty["kind"] == "error"
    same = await TOOL_REGISTRY["edit"].execute(
        ctx, {"path": "m.py", "old_string": "k = 1", "new_string": "k = 1"}
    )
    assert same["kind"] == "error"


@pytest.mark.asyncio
async def test_edit_missing_file(ctx):
    res = await TOOL_REGISTRY["edit"].execute(
        ctx, {"path": "nope.py", "old_string": "a", "new_string": "b"}
    )
    assert res["kind"] == "error"


@pytest.mark.asyncio
async def test_bash(ctx):
    res = await TOOL_REGISTRY["bash"].execute(ctx, {"command": "echo hello"})
    assert res["kind"] == "completed"
    assert res["exit_code"] == 0
    assert "hello" in res["stdout"]


@pytest.mark.asyncio
async def test_internal_callback_capability_is_not_inherited_by_tool_children(
    ctx,
    monkeypatch,
) -> None:
    monkeypatch.setenv("POLYNOIA_INTERNAL_CALLBACK_TOKEN", "scoped-secret")
    monkeypatch.setenv("POLYNOIA_API_BASE", "http://127.0.0.1:7780")
    monkeypatch.setenv("POLYNOIA_CONV_ID", "private-conversation")
    command = subprocess.list2cmdline(
        [
            sys.executable,
            "-c",
            (
                "import os; print('|'.join("
                "os.environ.get(key, 'ABSENT') for key in "
                "['POLYNOIA_INTERNAL_CALLBACK_TOKEN','POLYNOIA_API_BASE',"
                "'POLYNOIA_CONV_ID']))"
            ),
        ]
    )
    result = await TOOL_REGISTRY["bash"].execute(ctx, {"command": command})
    assert result["exit_code"] == 0
    assert result["stdout"].strip() == "ABSENT|ABSENT|ABSENT"

    rc, stdout, _ = await ctx._run_in_sandbox(
        [
            sys.executable,
            "-c",
            (
                "import os; print('|'.join("
                "os.environ.get(key, 'ABSENT') for key in "
                "['POLYNOIA_INTERNAL_CALLBACK_TOKEN','POLYNOIA_API_BASE',"
                "'POLYNOIA_CONV_ID']))"
            ),
        ]
    )
    assert rc == 0
    assert stdout.strip() == "ABSENT|ABSENT|ABSENT"


@pytest.mark.asyncio
async def test_remember_forwards_immutable_supersede_compatibility(ctx, monkeypatch) -> None:
    captured: dict = {}

    async def callback(path, **kwargs):
        captured.update({"path": path, **kwargs})
        return {"kind": "remembered", "id": "new-memory"}

    monkeypatch.setattr(tools_module, "_callback_server", callback)
    result = await TOOL_REGISTRY["remember"].execute(
        ctx,
        {"content": "replacement", "supersedes_id": "01ABCDEFGHIJKLMNOPQRSTUVWX"},
    )

    assert result["id"] == "new-memory"
    assert captured["path"] == f"/api/internal/conversations/{ctx.conv_id}/memory"
    assert captured["json"] == {
        "kind": None,
        "content": "replacement",
        "supersedes_id": "01ABCDEFGHIJKLMNOPQRSTUVWX",
        "evidence": None,
    }


@pytest.mark.asyncio
async def test_remember_forwards_research_card_evidence(ctx, monkeypatch) -> None:
    captured: dict = {}

    async def callback(path, **kwargs):
        captured.update({"path": path, **kwargs})
        return {"kind": "remembered", "id": "finding-1"}

    monkeypatch.setattr(tools_module, "_callback_server", callback)
    result = await TOOL_REGISTRY["remember"].execute(
        ctx,
        {
            "kind": "finding",
            "content": "官方验证集下指标才可比",
            "confidence": "high",
            "evidence_paths": ["runs/R-001.md"],
            "boundaries": "仅限官方划分",
            "retrieval_hints": ["metric contract"],
        },
    )

    assert result["id"] == "finding-1"
    assert captured["json"]["kind"] == "finding"
    assert captured["json"]["evidence"] == {
        "confidence": "high",
        "evidence_paths": ["runs/R-001.md"],
        "boundaries": "仅限官方划分",
        "retrieval_hints": ["metric contract"],
    }

    schema = TOOL_REGISTRY["remember"].input_schema
    assert set(schema["properties"]["kind"]["enum"]) == {
        "decision",
        "artifact",
        "contract",
        "finding",
        "episode",
    }
    assert set(TOOL_REGISTRY["recall"].input_schema["properties"]["kind"]["enum"]) == {
        "decision",
        "artifact",
        "contract",
        "finding",
        "episode",
    }


@pytest.mark.asyncio
async def test_set_stage_forwards_validates_and_clears(ctx, monkeypatch) -> None:
    captured: dict = {}

    async def callback(path, **kwargs):
        captured.update({"path": path, **kwargs})
        return {"ok": True, "stage": kwargs["json"]["stage"]}

    monkeypatch.setattr(tools_module, "_callback_server", callback)
    result = await TOOL_REGISTRY["set_stage"].execute(ctx, {"stage": "experiment"})
    assert result == {"kind": "stage_set", "stage": "experiment"}
    assert captured["path"] == f"/api/conversations/{ctx.conv_id}/stage"
    assert captured["method"] == "PUT"
    assert captured["json"] == {"stage": "experiment"}

    cleared = await TOOL_REGISTRY["set_stage"].execute(ctx, {"stage": ""})
    assert cleared == {"kind": "stage_set", "stage": None}
    assert captured["json"] == {"stage": None}

    bad = await TOOL_REGISTRY["set_stage"].execute(ctx, {"stage": "hacking"})
    assert bad["kind"] == "error"
    non_string = await TOOL_REGISTRY["set_stage"].execute(ctx, {"stage": 5})
    assert non_string["kind"] == "error"


@pytest.mark.asyncio
async def test_search_benchmarks_seed_catalog_detail_and_validation(ctx, monkeypatch, tmp_path) -> None:
    monkeypatch.setattr("polynoia.settings.settings.polynoia_home", tmp_path / "home")
    res = await TOOL_REGISTRY["search_benchmarks"].execute(ctx, {})
    assert res["kind"] == "benchmark_matches"
    assert res["count"] == 3  # seed catalog: iris / wine / 20newsgroups, all CPU-runnable
    assert res["invalid_entries"] == 0
    assert res["excluded_risky"] == 0
    assert all(r["device_fit"] for r in res["results"])

    detail = await TOOL_REGISTRY["search_benchmarks"].execute(ctx, {"id": "tabular.iris"})
    assert detail["kind"] == "benchmark"
    assert detail["entry"]["name"] == "UCI 鸢尾花分类"  # default locale is zh

    missing = await TOOL_REGISTRY["search_benchmarks"].execute(ctx, {"id": "no.such"})
    assert missing["kind"] == "error"
    orphan_verify = await TOOL_REGISTRY["search_benchmarks"].execute(
        ctx, {"verify_path": "x.zip"}
    )
    assert orphan_verify["kind"] == "error"
    bad_diff = await TOOL_REGISTRY["search_benchmarks"].execute(ctx, {"difficulty": "trivial"})
    assert bad_diff["kind"] == "error"
    bad_hours = await TOOL_REGISTRY["search_benchmarks"].execute(ctx, {"max_hours": -1})
    assert bad_hours["kind"] == "error"
    # 12-minute budget: only iris's lower bound (10m) fits; wine (15m) and
    # 20newsgroups (30m) lower bounds exceed it and are excluded.
    tight = await TOOL_REGISTRY["search_benchmarks"].execute(ctx, {"max_hours": 0.2})
    assert [r["id"] for r in tight["results"]] == ["tabular.iris"]


@pytest.mark.asyncio
async def test_search_benchmarks_verifies_download_sha256(ctx, monkeypatch, tmp_path) -> None:
    import hashlib

    home = tmp_path / "home"
    monkeypatch.setattr("polynoia.settings.settings.polynoia_home", home)
    payload = "fake benchmark bundle\n"
    digest = hashlib.sha256(payload.encode()).hexdigest()
    catalog_dir = home / "bench_catalog"
    catalog_dir.mkdir(parents=True)
    (catalog_dir / "custom.bench.yaml").write_text(
        f"name: Custom\nid: custom.bench\ndownload:\n  url: https://example.com/b.zip\n  sha256: {digest}\n",
        encoding="utf-8",
    )
    await TOOL_REGISTRY["write"].execute(ctx, {"path": "b.zip", "content": payload})
    ok = await TOOL_REGISTRY["search_benchmarks"].execute(
        ctx, {"id": "custom.bench", "verify_path": "b.zip"}
    )
    assert ok["kind"] == "benchmark"
    assert ok["verification"]["verified"] is True

    await TOOL_REGISTRY["write"].execute(ctx, {"path": "b.zip", "content": "tampered\n"})
    bad = await TOOL_REGISTRY["search_benchmarks"].execute(
        ctx, {"id": "custom.bench", "verify_path": "b.zip"}
    )
    assert bad["verification"]["verified"] is False
    missing = await TOOL_REGISTRY["search_benchmarks"].execute(
        ctx, {"id": "custom.bench", "verify_path": "absent.zip"}
    )
    assert missing["kind"] == "error"
    # user-dir entries merge with the seed catalog
    listed = await TOOL_REGISTRY["search_benchmarks"].execute(ctx, {"query": "custom"})
    assert [r["id"] for r in listed["results"]] == ["custom.bench"]


@pytest.mark.asyncio
async def test_memory_producer_tools_enforce_resource_bounds(ctx, monkeypatch) -> None:
    async def should_not_call(*_args, **_kwargs):
        raise AssertionError("oversized producer must fail before HTTP callback")

    monkeypatch.setattr(tools_module, "_callback_server", should_not_call)
    remembered = await TOOL_REGISTRY["remember"].execute(
        ctx,
        {"content": "x" * 8_001},
    )
    dispatched = await TOOL_REGISTRY["dispatch"].execute(
        ctx,
        {
            "contract": "x" * 8_001,
            "tasks": [{"agent": "alice", "note": "work"}],
        },
    )
    reported = await TOOL_REGISTRY["report"].execute(
        ctx,
        {
            "status": "ok",
            "deliverables": "x" * 6_001,
            "contract_ok": True,
        },
    )
    assert remembered["kind"] == "error"
    assert dispatched["kind"] == "error"
    assert reported["kind"] == "error"


@pytest.mark.asyncio
async def test_bash_drains_large_single_line_and_spills_full_output(ctx):
    """A no-newline payload larger than StreamReader's line limit must neither
    deadlock the child nor lie about truncation.  The model gets bounded
    head/tail windows and an exact path to the complete bytes."""
    res = await asyncio.wait_for(
        TOOL_REGISTRY["bash"].execute(
            ctx,
            {
                "command": (
                    'python3 -c "import sys; '
                    "sys.stdout.buffer.write(b'HEAD_CANARY\\n' + "
                    "b'X' * 1200000 + b'\\nTAIL_CANARY\\n')\""
                ),
                "timeout": 10,
            },
        ),
        timeout=20,
    )
    assert res["kind"] == "completed"
    assert res["exit_code"] == 0
    assert res["stdout_truncated"] is True
    assert res["stdout_bytes"] > 1_200_000
    assert "HEAD_CANARY" in res["stdout_head"]
    assert "TAIL_CANARY" in res["stdout"]
    spill = ctx.sandbox.root / res["stdout_file"]
    assert spill.exists()
    raw = spill.read_bytes()
    assert raw.startswith(b"HEAD_CANARY\n")
    assert raw.endswith(b"\nTAIL_CANARY\n")


@pytest.mark.asyncio
async def test_bash_timeout(ctx):
    res = await TOOL_REGISTRY["bash"].execute(ctx, {"command": "sleep 5", "timeout": 0.5})
    assert res["kind"] == "timeout"
    assert res["timed_out"] is True


@pytest.mark.asyncio
async def test_grep(ctx):
    await TOOL_REGISTRY["write"].execute(
        ctx, {"path": "a.txt", "content": "needle\nhaystack\nneedle again\n"}
    )
    res = await TOOL_REGISTRY["grep"].execute(ctx, {"pattern": "needle"})
    assert res["kind"] == "results"
    assert len(res["matches"]) == 2


@pytest.mark.asyncio
async def test_grep_skips_sensitive_files(ctx):
    """grep is auto-approved read-only, so it must not leak secret/config files
    around sensitive-path approval — even when they match the pattern."""
    root = ctx.sandbox.root
    (root / "a.txt").write_text("needle public\n", encoding="utf-8")
    (root / ".env").write_text("SECRET_TOKEN=needle\n", encoding="utf-8")
    (root / "credentials.json").write_text('{"k":"needle"}\n', encoding="utf-8")
    (root / "sub").mkdir()
    (root / "sub" / "id_rsa").write_text("needle private key\n", encoding="utf-8")

    res = await TOOL_REGISTRY["grep"].execute(ctx, {"pattern": "needle"})
    assert res["kind"] == "results"
    # Only the public file is reported; no secret path appears in any match.
    assert all(m.startswith("a.txt:") for m in res["matches"])
    assert len(res["matches"]) == 1
    assert res["skipped_sensitive"] >= 3
    assert "read(path)" in res["note"]


@pytest.mark.asyncio
async def test_grep_sensitive_glob_still_skipped(ctx):
    root = ctx.sandbox.root
    (root / ".env").write_text("SECRET_TOKEN=needle\n", encoding="utf-8")
    res = await TOOL_REGISTRY["grep"].execute(
        ctx, {"pattern": "needle", "glob": ".env"}
    )
    assert res["matches"] == []
    assert res["skipped_sensitive"] >= 1


@pytest.mark.asyncio
async def test_grep_skips_symlink_escape(ctx, tmp_path):
    """A file symlink whose target leaves the sandbox must not be followed."""
    outside = tmp_path / "_outside_secret.txt"
    outside.write_text("needle outside\n", encoding="utf-8")
    link = ctx.sandbox.root / "link.txt"
    link.symlink_to(outside)
    (ctx.sandbox.root / "inside.txt").write_text("needle inside\n", encoding="utf-8")

    res = await TOOL_REGISTRY["grep"].execute(ctx, {"pattern": "needle"})
    assert all(m.startswith("inside.txt:") for m in res["matches"])
    assert len(res["matches"]) == 1


@pytest.mark.asyncio
async def test_glob(ctx):
    await TOOL_REGISTRY["write"].execute(ctx, {"path": "a.py", "content": "x"})
    await TOOL_REGISTRY["write"].execute(ctx, {"path": "sub/b.py", "content": "y"})
    res = await TOOL_REGISTRY["glob"].execute(ctx, {"pattern": "**/*.py"})
    assert res["kind"] == "results"
    assert "a.py" in res["paths"]
    assert "sub/b.py" in res["paths"]


@pytest.mark.asyncio
async def test_audit_log_records_tool_calls(ctx):
    """Every tool call appends to .polynoia/audit.jsonl."""
    import json as _json

    await TOOL_REGISTRY["write"].execute(
        ctx,
        {
            "path": "a.txt",
            "content": "hi",
        },
    )
    audit_path = ctx.sandbox.root / ".polynoia" / "audit.jsonl"
    assert audit_path.exists()
    entries = [_json.loads(line) for line in audit_path.read_text().splitlines() if line]
    assert any(e["event_type"] == "commit" for e in entries)
    for e in entries:
        assert e["agent_id"] == "test-agent"
        assert e["conv_id"] == ctx.conv_id
        assert "ts" in e


@pytest.mark.asyncio
async def test_path_escape_rejected(ctx):
    # Try to read /etc/passwd via path escape
    with pytest.raises(PermissionError):
        await TOOL_REGISTRY["read"].execute(ctx, {"path": "../../../../etc/passwd"})


@pytest.mark.asyncio
async def test_commit_carries_agent_identity(ctx):
    await TOOL_REGISTRY["write"].execute(
        ctx,
        {
            "path": "foo.txt",
            "content": "hello",
        },
    )
    commits = await ctx.sandbox.git_log()
    # Most recent commit should be by test-agent
    assert commits[0]["author"] == "test-agent <test-agent@polynoia.local>"
    assert "agent:test-agent" in commits[0]["subject"]


def test_dispatch_tool_schema_accepts_contract():
    """ADR-014: the dispatch tool exposes an optional batch-level `contract`
    so the orchestrator can lock a shared spec for all sub-tasks."""
    tool = TOOL_REGISTRY["dispatch"]
    schema = tool.input_schema
    props = schema["properties"]
    assert "contract" in props, "dispatch must expose a `contract` field"
    assert props["contract"]["type"] == "string"
    assert "do NOT call `remember`" in tool.description
    assert "do NOT also call remember(kind=contract)" in props["contract"]["description"]
    # `tasks` is required (the actual assignments); contract/title are extras.
    # (A tasks-less call yields the SDK's standard "'tasks' is a required
    #  property" validation error, which the model reliably recovers from — a
    #  custom execute-level error made it loop instead, so we keep it strict.)
    assert schema["required"] == ["tasks"]


def test_remember_tool_contract_is_not_for_dispatch_contracts():
    desc = TOOL_REGISTRY["remember"].description
    assert "ONLY when it is not part of a dispatch batch" in desc
    assert "dispatch.contract" in desc
    assert "records it automatically" in desc


def test_present_tool_description_teaches_link_handoff():
    desc = TOOL_REGISTRY["present"].description
    assert "URL hand-off rule" in desc
    assert "present(links=" in desc
    assert "http://127.0.0.1:7788/" in desc
    assert "http://127.0.0.1:8000/docs" in desc
    assert "http://127.0.0.1:8770/index.html" in desc
    assert "expose" not in TOOL_REGISTRY
    assert "expose" not in desc


# ── AI-disclosure sidecar at the present chokepoint (blueprint §9) ───────────


class _FakePresentResp:
    def __init__(self, payload: dict | None = None):
        self._payload = (
            payload if payload is not None else {"ok": True, "message_id": "present-test"}
        )

    def raise_for_status(self):
        pass

    def json(self):
        return self._payload


def _patch_present_http(monkeypatch, captured: dict, resp: dict | None = None):
    class _FakeClient:
        def __init__(self, *a, **k):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def post(self, url, json=None):
            captured["url"] = url
            captured["body"] = json
            return _FakePresentResp(resp)

    monkeypatch.setattr(tools_module.httpx, "AsyncClient", _FakeClient)
    monkeypatch.setenv("POLYNOIA_API_BASE", "http://test-server")


@pytest.mark.asyncio
async def test_present_writes_disclosure_sidecar_for_manuscript(ctx, monkeypatch):
    captured: dict = {}
    _patch_present_http(monkeypatch, captured)
    await TOOL_REGISTRY["write"].execute(ctx, {"path": "paper.docx", "content": "manuscript"})
    res = await TOOL_REGISTRY["present"].execute(ctx, {"paths": ["paper.docx"]})
    assert res["presented"] is True
    sidecar = ctx.sandbox.root / "AI-DISCLOSURE.md"
    assert sidecar.exists()
    assert "AI 生成披露" in sidecar.read_text(encoding="utf-8")
    # The presented file list is unchanged (sidecar rides the repo, not the panel).
    assert captured["body"]["paths"] == ["paper.docx"]


@pytest.mark.asyncio
async def test_present_opt_out_writes_no_sidecar(ctx, monkeypatch):
    captured: dict = {}
    _patch_present_http(monkeypatch, captured)
    await TOOL_REGISTRY["write"].execute(ctx, {"path": "paper.docx", "content": "manuscript"})
    await TOOL_REGISTRY["present"].execute(
        ctx, {"paths": ["paper.docx"], "ai_disclosure": False}
    )
    assert not (ctx.sandbox.root / "AI-DISCLOSURE.md").exists()
    assert captured["body"]["ai_disclosure"] is False


@pytest.mark.asyncio
async def test_present_html_writes_no_sidecar(ctx, monkeypatch):
    captured: dict = {}
    _patch_present_http(monkeypatch, captured)
    await TOOL_REGISTRY["write"].execute(ctx, {"path": "demo.html", "content": "<html></html>"})
    await TOOL_REGISTRY["present"].execute(ctx, {"paths": ["demo.html"]})
    assert not (ctx.sandbox.root / "AI-DISCLOSURE.md").exists()


@pytest.mark.asyncio
async def test_present_forwards_custom_disclosure_and_sidecar_reflects_approval(ctx, monkeypatch):
    captured: dict = {}
    _patch_present_http(monkeypatch, captured)
    await TOOL_REGISTRY["write"].execute(ctx, {"path": "paper.docx", "content": "manuscript"})
    override = {"human_review": {"status": "approved", "ref": "G14", "note": "终稿批准"}}
    await TOOL_REGISTRY["present"].execute(
        ctx, {"paths": ["paper.docx"], "ai_disclosure": override}
    )
    assert captured["body"]["ai_disclosure"] == override
    text = (ctx.sandbox.root / "AI-DISCLOSURE.md").read_text(encoding="utf-8")
    assert "G14" in text
    assert "已经人工评审与批准" in text


@pytest.mark.asyncio
async def test_present_blocked_by_release_gate_reports_failure(ctx, monkeypatch):
    """ReleaseGate answers HTTP 200 + ok:True + blocked:True, so raise_for_status
    does not catch it. The tool must report presented:False (not success) — the
    card never reached the user. Regression for the silent-delivery-failure bug."""
    captured: dict = {}
    _patch_present_http(
        monkeypatch,
        captured,
        resp={"ok": True, "blocked": True, "reason_codes": ["purpose_mismatch"]},
    )
    await TOOL_REGISTRY["write"].execute(ctx, {"path": "paper.docx", "content": "manuscript"})
    res = await TOOL_REGISTRY["present"].execute(ctx, {"paths": ["paper.docx"]})
    assert res["presented"] is False
    assert res["blocked"] is True
    assert res["reason_codes"] == ["purpose_mismatch"]


# ── Role-gated tool exposure (ADR-013 + location gate) ───────────


def test_unknown_role_is_a_configuration_error():
    """A typo'd / unknown tool_role must fail fast, not silently downgrade."""
    from polynoia.mcp.tools import tools_for_role

    with pytest.raises(ValueError, match="unknown tool_role"):
        tools_for_role("totally-bogus-role")


def test_runtime_roles_are_the_only_tool_roles():
    """Tool roles are structural runtime roles, not persona labels."""
    from polynoia.mcp.tools import tools_for_role

    for role in ("orchestrator", "group_member", "generalist"):
        assert tools_for_role(role), role
    for old_role in ("coder", "designer", "writer", "critic", "advisory"):
        with pytest.raises(ValueError, match="unknown tool_role"):
            tools_for_role(old_role)


def test_direct_builder_can_present_but_group_member_cannot():
    """Solo/direct builders can hand off their own deliverables; group members
    report files and the coordinator presents the validated main result."""
    from polynoia.mcp.tools import tools_for_role

    direct = set(tools_for_role("generalist").keys())
    group_member = set(tools_for_role("group_member").keys())
    orchestrator = set(tools_for_role("orchestrator").keys())

    assert "present" in direct
    assert "present" in orchestrator
    assert "present" not in group_member
    assert "report" in group_member
    assert "write" in group_member
    assert "bash" in group_member
    assert "dispatch" not in group_member


def test_is_concurrent_safe_surfaces_as_readonly_hint() -> None:
    """Each tool's is_concurrent_safe must surface as MCP annotations.readOnlyHint.
    The claude_agent_sdk runs read-only MCP tools CONCURRENTLY and serializes the
    rest, so this one flag gives claude isConcurrentSafe batching (keeps Pro login).
    Read-only/idempotent tools are safe; anything that mutates state is a barrier.
    """
    SAFE = {"read", "grep", "glob", "recall", "wait", "search_literature", "verify_citations", "search_papers", "get_budget", "search_templates", "get_template", "check_metrics", "check_data_quality", "infer_schema", "run_etl", "check_figure", "plan_sweep", "diff_runs", "sweep_surface", "diff_traces", "generate_repro_script", "check_units", "search_benchmarks"}
    for name, tool in TOOL_REGISTRY.items():
        hint = tool.spec().annotations.readOnlyHint
        assert hint == tool.is_concurrent_safe, f"{name}: spec hint != flag"
        assert hint is (name in SAFE), f"{name}: is_concurrent_safe={hint}, expected {name in SAFE}"
    # The mutating tools must NOT be marked safe (they'd run concurrently + clobber).
    for unsafe in ("write", "edit", "bash", "dispatch", "ask_user", "remember", "record_run"):
        assert TOOL_REGISTRY[unsafe].is_concurrent_safe is False


@pytest.mark.asyncio
async def test_large_result_spills_to_file(ctx) -> None:
    """An oversized SUCCESS result is written to a workspace file + replaced by a
    compact pointer; small results and errors are returned inline unchanged."""
    import json as _json

    from polynoia.mcp.server import _MAX_RESULT_BYTES, _maybe_spill_large_result

    big = {"kind": "file", "content": "x" * (_MAX_RESULT_BYTES + 2000)}
    out = _maybe_spill_large_result(big, ctx, "read")
    assert out["kind"] == "result_spilled"
    assert out["bytes"] > _MAX_RESULT_BYTES
    assert out["file"].startswith(".polynoia/tool-results/")
    assert 0 < len(out["preview"]) <= 1500
    assert "read(" in out["hint"]
    # the spilled file holds the FULL result, readable back
    spilled = ctx.sandbox.root / out["file"]
    assert spilled.exists()
    assert _json.loads(spilled.read_text())["content"] == big["content"]
    # small result → unchanged (same object)
    small = {"kind": "file", "content": "hi"}
    assert _maybe_spill_large_result(small, ctx, "read") is small
    # error / timeout → never spilled (must stay inline + visible)
    err = {"kind": "error", "error": "y" * (_MAX_RESULT_BYTES + 2000)}
    assert _maybe_spill_large_result(err, ctx, "read") is err


@pytest.mark.asyncio
async def test_search_literature_scopes_to_conv_workspace(monkeypatch) -> None:
    calls: list[dict] = []

    async def callback(path, **kwargs):
        calls.append({"path": path, **kwargs})
        if kwargs.get("method") == "GET":
            return {"id": "conv_test", "workspace_id": "ws1"}
        return {"results": [{"title": "Attention", "page": 2, "score": 0.6}]}

    monkeypatch.setattr(tools_module, "_callback_server", callback)
    ctx = ToolContext(conv_id="conv_test", agent_id="a")
    out = await TOOL_REGISTRY["search_literature"].execute(
        ctx, {"query": "self-attention", "top_k": 99}
    )
    assert out["kind"] == "literature_hits" and out["count"] == 1
    assert calls[0]["path"] == "/api/conversations/conv_test"
    assert calls[1]["path"] == "/api/research/search"
    assert calls[1]["json"] == {
        "query": "self-attention",
        "workspace_id": "ws1",
        "top_k": 20,
    }


@pytest.mark.asyncio
async def test_search_literature_all_projects_and_errors(monkeypatch) -> None:
    async def callback(path, **kwargs):
        if kwargs.get("method") == "GET":
            raise AssertionError("all_projects must skip the conv lookup")
        return {"kind": "error", "error": "index empty", "detail": "rebuild"}

    monkeypatch.setattr(tools_module, "_callback_server", callback)
    ctx = ToolContext(conv_id="conv_test", agent_id="a")
    out = await TOOL_REGISTRY["search_literature"].execute(
        ctx, {"query": "x", "all_projects": True}
    )
    assert out["kind"] == "error" and out["error"] == "index empty"

    async def never(*_a, **_k):
        raise AssertionError("empty query must fail before any callback")

    monkeypatch.setattr(tools_module, "_callback_server", never)
    out = await TOOL_REGISTRY["search_literature"].execute(ctx, {"query": "  "})
    assert out["kind"] == "error"


@pytest.mark.asyncio
async def test_search_papers_forwards_and_errors(ctx, monkeypatch) -> None:
    calls: list[dict] = []

    async def callback(path, **kwargs):
        calls.append({"path": path, **kwargs})
        return {"query": "graph rag", "results": [{"title": "P", "source": "arxiv"}], "sources": {}}

    monkeypatch.setattr(tools_module, "_callback_server", callback)
    out = await TOOL_REGISTRY["search_papers"].execute(
        ctx, {"query": "graph rag", "limit": 5, "sources": ["arxiv"]}
    )
    assert out["kind"] == "external_papers" and len(out["results"]) == 1
    assert calls[0]["path"] == "/api/research/search-external"
    assert calls[0]["json"] == {"query": "graph rag", "limit": 5, "sources": ["arxiv"]}

    # Empty query fails before any callback.
    async def never(*_a, **_k):
        raise AssertionError("empty query must fail before any callback")

    monkeypatch.setattr(tools_module, "_callback_server", never)
    out = await TOOL_REGISTRY["search_papers"].execute(ctx, {"query": "  "})
    assert out["kind"] == "error"

    # Server-side error envelope passes through.
    async def err_cb(path, **kwargs):
        return {"kind": "error", "error": "no sources"}

    monkeypatch.setattr(tools_module, "_callback_server", err_cb)
    out = await TOOL_REGISTRY["search_papers"].execute(ctx, {"query": "x"})
    assert out["kind"] == "error" and out["error"] == "no sources"


@pytest.mark.asyncio
async def test_set_budget_forwards_and_validates(ctx, monkeypatch) -> None:
    calls: list[dict] = []

    async def callback(path, **kwargs):
        calls.append({"path": path, **kwargs})
        return {"active": True, "caps": {"token_cap": 1000, "wall_clock_cap_s": 0, "run_cap": 5}}

    monkeypatch.setattr(tools_module, "_callback_server", callback)
    out = await TOOL_REGISTRY["set_budget"].execute(
        ctx, {"scope": "消融批次A", "token_cap": 1000, "run_cap": 5}
    )
    assert out["kind"] == "budget_set" and out["active"] is True
    assert calls[0]["path"] == "/api/conversations/conv_test/budget"
    assert calls[0]["method"] == "PUT"
    assert calls[0]["json"] == {
        "scope": "消融批次A", "token_cap": 1000, "wall_clock_cap_s": 0, "run_cap": 5,
    }

    # All-zero caps mean no ceiling → reject before any callback.
    async def never(*_a, **_k):
        raise AssertionError("all-zero caps must fail before any callback")

    monkeypatch.setattr(tools_module, "_callback_server", never)
    out = await TOOL_REGISTRY["set_budget"].execute(ctx, {"scope": "x"})
    assert out["kind"] == "error"

    # Negative caps clamp to 0; a single positive cap is enough to pass.
    monkeypatch.setattr(tools_module, "_callback_server", callback)
    out = await TOOL_REGISTRY["set_budget"].execute(
        ctx, {"token_cap": -5, "wall_clock_cap_s": 60}
    )
    assert out["kind"] == "budget_set"
    assert calls[-1]["json"]["token_cap"] == 0
    assert calls[-1]["json"]["wall_clock_cap_s"] == 60

    # Server-side error envelope passes through.
    async def err_cb(path, **kwargs):
        return {"kind": "error", "error": "boom"}

    monkeypatch.setattr(tools_module, "_callback_server", err_cb)
    out = await TOOL_REGISTRY["set_budget"].execute(ctx, {"run_cap": 3})
    assert out["kind"] == "error" and out["error"] == "boom"


@pytest.mark.asyncio
async def test_get_budget_reads_status(ctx, monkeypatch) -> None:
    calls: list[dict] = []

    async def callback(path, **kwargs):
        calls.append({"path": path, **kwargs})
        return {"active": True, "used": {"tokens": 100}, "ledger": [{"tokens": 100}]}

    monkeypatch.setattr(tools_module, "_callback_server", callback)
    out = await TOOL_REGISTRY["get_budget"].execute(ctx, {})
    assert out["kind"] == "budget" and out["active"] is True
    assert out["ledger"] == [{"tokens": 100}]
    assert calls[0]["path"] == "/api/conversations/conv_test/budget"
    assert calls[0]["method"] == "GET"

    # No budget set → active:false flows through unchanged.
    async def none_cb(path, **kwargs):
        return {"active": False}

    monkeypatch.setattr(tools_module, "_callback_server", none_cb)
    out = await TOOL_REGISTRY["get_budget"].execute(ctx, {})
    assert out["kind"] == "budget" and out["active"] is False


@pytest.mark.asyncio
async def test_search_templates_scopes_and_forwards(ctx, monkeypatch) -> None:
    calls: list[dict] = []

    async def callback(path, **kwargs):
        calls.append({"path": path, **kwargs})
        if path == "/api/conversations/conv_test":
            return {"id": "conv_test", "workspace_id": "ws1"}
        return {"count": 1, "results": [{"template_id": "t1", "venue_name": "ACL", "match_type": "alias"}]}

    monkeypatch.setattr(tools_module, "_callback_server", callback)
    out = await TOOL_REGISTRY["search_templates"].execute(
        ctx, {"query": "ACL", "issn": "1234-5678", "year_edition": "2026", "top_k": 99}
    )
    assert out["kind"] == "template_matches" and out["count"] == 1
    assert calls[0]["path"] == "/api/conversations/conv_test"
    assert calls[1]["path"] == "/api/templates/search"
    assert calls[1]["method"] == "GET"
    params = calls[1]["params"]
    assert params["q"] == "ACL"
    assert params["workspace_id"] == "ws1"
    assert params["issn"] == "1234-5678"
    assert params["year_edition"] == "2026"
    assert params["top_k"] == 20  # clamped

    # Empty query AND issn fails before any callback.
    async def never(*_a, **_k):
        raise AssertionError("empty query+issn must fail before any callback")

    monkeypatch.setattr(tools_module, "_callback_server", never)
    out = await TOOL_REGISTRY["search_templates"].execute(ctx, {"query": "  "})
    assert out["kind"] == "error"


@pytest.mark.asyncio
async def test_search_templates_honest_miss_and_error(ctx, monkeypatch) -> None:
    async def callback(path, **kwargs):
        if path == "/api/conversations/conv_test":
            return {"workspace_id": None}
        return {"count": 0, "results": []}

    monkeypatch.setattr(tools_module, "_callback_server", callback)
    out = await TOOL_REGISTRY["search_templates"].execute(ctx, {"query": "Unknown Venue"})
    assert out["kind"] == "template_matches" and out["count"] == 0

    async def err_cb(path, **kwargs):
        if path == "/api/conversations/conv_test":
            return {"workspace_id": None}
        return {"kind": "error", "error": "boom"}

    monkeypatch.setattr(tools_module, "_callback_server", err_cb)
    out = await TOOL_REGISTRY["search_templates"].execute(ctx, {"query": "ACL"})
    assert out["kind"] == "error" and out["error"] == "boom"


@pytest.mark.asyncio
async def test_get_template_forwards(ctx, monkeypatch) -> None:
    calls: list[dict] = []

    async def callback(path, **kwargs):
        calls.append({"path": path, **kwargs})
        return {"id": "t1", "venue_name": "ACL", "profile_json": {"limits": {"word_cap": 8000}}}

    monkeypatch.setattr(tools_module, "_callback_server", callback)
    out = await TOOL_REGISTRY["get_template"].execute(ctx, {"template_id": "t1"})
    assert out["kind"] == "template" and out["profile_json"]["limits"]["word_cap"] == 8000
    assert calls[0]["path"] == "/api/templates/t1"
    assert calls[0]["method"] == "GET"

    async def never(*_a, **_k):
        raise AssertionError("missing template_id must fail before any callback")

    monkeypatch.setattr(tools_module, "_callback_server", never)
    out = await TOOL_REGISTRY["get_template"].execute(ctx, {})
    assert out["kind"] == "error"


@pytest.mark.asyncio
async def test_save_template_revise_via_patch(ctx, monkeypatch) -> None:
    calls: list[dict] = []

    async def callback(path, **kwargs):
        calls.append({"path": path, **kwargs})
        return {"id": "t1", "status": "draft", "version": 2}

    monkeypatch.setattr(tools_module, "_callback_server", callback)
    out = await TOOL_REGISTRY["save_template"].execute(
        ctx,
        {"template_id": "t1", "profile_json": {"limits": {"word_cap": 7000}}, "profile_md": "# v2"},
    )
    assert out["kind"] == "template_saved" and out["version"] == 2
    assert calls[0]["path"] == "/api/templates/t1"
    assert calls[0]["method"] == "PATCH"
    assert calls[0]["json"]["profile_json"] == {"limits": {"word_cap": 7000}}
    assert calls[0]["json"]["profile_md"] == "# v2"


@pytest.mark.asyncio
async def test_save_template_create_via_post(ctx, monkeypatch) -> None:
    calls: list[dict] = []

    async def callback(path, **kwargs):
        calls.append({"path": path, **kwargs})
        return {"id": "new", "status": "draft", "version": 1}

    monkeypatch.setattr(tools_module, "_callback_server", callback)
    out = await TOOL_REGISTRY["save_template"].execute(
        ctx, {"venue_name": "NeurIPS", "template_type": "latex", "profile_json": {}}
    )
    assert out["kind"] == "template_saved"
    assert calls[0]["path"] == "/api/templates"
    assert calls[0]["method"] == "POST"
    assert calls[0]["json"]["venue_name"] == "NeurIPS"

    # Neither template_id nor venue_name → reject before any callback.
    async def never(*_a, **_k):
        raise AssertionError("missing id+venue_name must fail before any callback")

    monkeypatch.setattr(tools_module, "_callback_server", never)
    out = await TOOL_REGISTRY["save_template"].execute(ctx, {"profile_json": {}})
    assert out["kind"] == "error"


# ── vote / submit_ballot (CogitoAgent P0-2 review panel) ─────────────


@pytest.mark.asyncio
async def test_vote_tool_forwards_and_validates(ctx, monkeypatch) -> None:
    calls: list[dict] = []

    async def callback(path, **kwargs):
        calls.append({"path": path, **kwargs})
        return {"kind": "voting", "voters": kwargs["json"]["voters"]}

    monkeypatch.setattr(tools_module, "_callback_server", callback)
    out = await TOOL_REGISTRY["vote"].execute(
        ctx,
        {"question": "证据是否充分?", "voters": ["审稿人", "实验数据分析师"], "criteria": "看官方验证集"},
    )
    assert out["kind"] == "voting"
    assert calls[0]["path"] == "/api/conversations/conv_test/vote"
    assert calls[0]["json"]["question"] == "证据是否充分?"
    assert calls[0]["json"]["voters"] == ["审稿人", "实验数据分析师"]
    assert calls[0]["json"]["criteria"] == "看官方验证集"
    assert calls[0]["json"]["author_agent_id"] == "test-agent"

    # Invalid inputs fail BEFORE any callback (panel cap 2-5, question required).
    async def never(*_a, **_k):
        raise AssertionError("invalid vote must fail before any callback")

    monkeypatch.setattr(tools_module, "_callback_server", never)
    assert (await TOOL_REGISTRY["vote"].execute(ctx, {"question": "  ", "voters": ["a", "b"]}))["kind"] == "error"
    assert (await TOOL_REGISTRY["vote"].execute(ctx, {"question": "q", "voters": ["a"]}))["kind"] == "error"
    assert (await TOOL_REGISTRY["vote"].execute(ctx, {"question": "q", "voters": ["a", "b", "c", "d", "e", "f"]}))["kind"] == "error"
    assert (await TOOL_REGISTRY["vote"].execute(ctx, {"question": "q", "voters": "ab"}))["kind"] == "error"


@pytest.mark.asyncio
async def test_submit_ballot_tool_structured_validation(ctx, monkeypatch) -> None:
    calls: list[dict] = []

    async def callback(path, **kwargs):
        calls.append({"path": path, **kwargs})
        return {"kind": "ballot_recorded", "verdict": kwargs["json"]["verdict"]}

    monkeypatch.setattr(tools_module, "_callback_server", callback)
    out = await TOOL_REGISTRY["submit_ballot"].execute(
        ctx, {"verdict": "support", "reason": "官方验证集下可复现", "confidence": 0.9}
    )
    assert out["kind"] == "ballot_recorded"
    assert calls[0]["path"] == "/api/internal/conversations/conv_test/vote/ballot"
    assert calls[0]["json"] == {
        "verdict": "support",
        "reason": "官方验证集下可复现",
        "confidence": 0.9,
    }

    # Confidence is auxiliary: clamped, and a bad value never invalidates the ballot.
    calls.clear()
    await TOOL_REGISTRY["submit_ballot"].execute(
        ctx, {"verdict": "oppose", "reason": "baseline 未对齐", "confidence": 5}
    )
    assert calls[0]["json"]["confidence"] == 1.0
    calls.clear()
    await TOOL_REGISTRY["submit_ballot"].execute(
        ctx, {"verdict": "abstain", "reason": "证据不足", "confidence": "high"}
    )
    assert calls[0]["json"]["confidence"] is None

    # Invalid verdict / missing reason → rejected at the tool boundary, no callback.
    async def never(*_a, **_k):
        raise AssertionError("invalid ballot must fail before any callback")

    monkeypatch.setattr(tools_module, "_callback_server", never)
    assert (await TOOL_REGISTRY["submit_ballot"].execute(ctx, {"verdict": "maybe", "reason": "x"}))["kind"] == "error"
    assert (await TOOL_REGISTRY["submit_ballot"].execute(ctx, {"verdict": "support"}))["kind"] == "error"
    assert (await TOOL_REGISTRY["submit_ballot"].execute(ctx, {"verdict": "support", "reason": "  "}))["kind"] == "error"
