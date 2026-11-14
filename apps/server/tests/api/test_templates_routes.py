"""API tests for the venue template library routes (spec 02 / 08).

Covers upload (single + zip safety), create-from-profile, versioning PATCH,
T1 confirm, archive, path-traversal-guarded file serving, matching/search,
and the disk→DB rebuild authority check (§8.10 item 5).
"""

from __future__ import annotations

import io
import json
import zipfile
from pathlib import Path

import pytest
from fastapi import HTTPException

from polynoia.api import templates_routes as tpl_api
from polynoia.settings import settings
from polynoia.storage.bootstrap import bootstrap_db
from polynoia.storage.db import Base, engine


@pytest.fixture
async def fresh_db(tmp_path, monkeypatch):
    monkeypatch.setattr(
        "polynoia.settings.settings.db_url",
        f"sqlite+aiosqlite:///{tmp_path / 'test.db'}",
    )
    monkeypatch.setattr(settings, "files_dir", tmp_path / "files")

    async def _noop_index(template_id: str) -> None:
        return None

    monkeypatch.setattr(tpl_api, "index_template_embedding", _noop_index)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
    await bootstrap_db()
    yield


class _FakeRequest:
    def __init__(self, data: bytes):
        self._data = data

    async def body(self) -> bytes:
        return self._data


def _zip_bytes(files: dict[str, str]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for name, content in files.items():
            zf.writestr(name, content)
    return buf.getvalue()


_TEX = "\\documentclass{article}\n\\usepackage{acl}\n\\section{Introduction}\n\\section{Conclusion}\n\\bibliographystyle{acl_natbib}\n"


@pytest.mark.asyncio
async def test_create_from_profile_and_get(fresh_db) -> None:
    created = await tpl_api.create_template(
        tpl_api.TemplateCreate(
            venue_name="ACL",
            aliases=["Annual Meeting of the ACL"],
            template_type="latex",
            year_edition="2026",
            profile_json={"limits": {"word_cap": 8000}},
            profile_md="# ACL profile\n",
        )
    )
    tid = created["id"]
    assert created["status"] == "draft"
    assert created["version"] == 1
    assert created["profile_path"] == "profile.md"

    got = await tpl_api.get_template(tid)
    assert got["venue_name"] == "ACL"
    assert got["profile_json"]["limits"]["word_cap"] == 8000
    assert got["versions"] == [1]
    assert Path(got["dir"]).is_dir()

    items = await tpl_api.list_templates()
    assert len(items) == 1


@pytest.mark.asyncio
async def test_create_requires_venue_name(fresh_db) -> None:
    with pytest.raises(HTTPException) as ei:
        await tpl_api.create_template(tpl_api.TemplateCreate(venue_name="  "))
    assert ei.value.status_code == 400
    with pytest.raises(HTTPException) as ei:
        await tpl_api.create_template(
            tpl_api.TemplateCreate(venue_name="X", template_type="bogus")
        )
    assert ei.value.status_code == 400


@pytest.mark.asyncio
async def test_upload_single_tex_and_serve(fresh_db) -> None:
    created = await tpl_api.upload_template(
        _FakeRequest(_TEX.encode()), name="acl.tex", venue_name="ACL", year_edition="2026"
    )
    tid = created["id"]
    assert created["status"] == "draft"
    assert created["template_type"] == "latex"
    assert created["source_files"] == ["original/acl.tex"]

    resp = await tpl_api.serve_template_file(tid, path="original/acl.tex")
    assert b"\\documentclass" in resp.body


@pytest.mark.asyncio
async def test_upload_zip_extracts_assets(fresh_db) -> None:
    data = _zip_bytes({"acl2026/acl.tex": _TEX, "acl2026/acl.cls": "% class\n"})
    created = await tpl_api.upload_template(
        _FakeRequest(data), name="acl2026.zip", venue_name="ACL"
    )
    assert created["template_type"] == "latex"
    assert "original/acl2026/acl.tex" in created["source_files"]
    assert "original/acl2026/acl.cls" in created["source_files"]
    resp = await tpl_api.serve_template_file(created["id"], path="original/acl2026/acl.cls")
    assert resp.body == b"% class\n"


@pytest.mark.asyncio
async def test_upload_zip_slip_rejected(fresh_db) -> None:
    data = _zip_bytes({"../evil.tex": "pwned"})
    with pytest.raises(HTTPException) as ei:
        await tpl_api.upload_template(_FakeRequest(data), name="evil.zip")
    assert ei.value.status_code == 422
    # no stray template dir left behind
    root = settings.files_dir / "templates"
    assert not root.exists() or not any(root.iterdir())


@pytest.mark.asyncio
async def test_upload_empty_rejected(fresh_db) -> None:
    with pytest.raises(HTTPException) as ei:
        await tpl_api.upload_template(_FakeRequest(b""), name="x.tex")
    assert ei.value.status_code == 400


@pytest.mark.asyncio
async def test_confirm_freezes_and_archive(fresh_db) -> None:
    created = await tpl_api.create_template(tpl_api.TemplateCreate(venue_name="NeurIPS"))
    tid = created["id"]
    confirmed = await tpl_api.confirm_template(tid, {"note": "T1 approved"})
    assert confirmed["status"] == "confirmed"
    assert confirmed["decision_note"] == "T1 approved"

    archived = await tpl_api.archive_template(tid)
    assert archived["status"] == "archived"
    # archive does NOT delete files
    assert tpl_api._template_dir(tid).exists()
    # archived cannot be confirmed directly
    with pytest.raises(HTTPException) as ei:
        await tpl_api.confirm_template(tid)
    assert ei.value.status_code == 400


@pytest.mark.asyncio
async def test_patch_bumps_version_and_resets_draft(fresh_db) -> None:
    created = await tpl_api.create_template(
        tpl_api.TemplateCreate(venue_name="ICML", profile_json={"limits": {"word_cap": 6000}})
    )
    tid = created["id"]
    await tpl_api.confirm_template(tid)
    patched = await tpl_api.update_template(
        tid, {"profile_json": {"limits": {"word_cap": 7000}}, "profile_md": "# v2\n"}
    )
    assert patched["version"] == 2
    assert patched["status"] == "draft"
    assert patched["profile_json"]["limits"]["word_cap"] == 7000
    got = await tpl_api.get_template(tid)
    assert got["versions"] == [1, 2]
    # original v1 profile still on disk
    assert (tpl_api._template_dir(tid) / "v1" / "profile.json").is_file()


@pytest.mark.asyncio
async def test_file_path_traversal_guard(fresh_db) -> None:
    created = await tpl_api.create_template(tpl_api.TemplateCreate(venue_name="X"))
    with pytest.raises(HTTPException) as ei:
        await tpl_api.serve_template_file(created["id"], path="../../etc/passwd")
    assert ei.value.status_code == 400


@pytest.mark.asyncio
async def test_search_name_alias_issn_and_year_warning(fresh_db) -> None:
    a = await tpl_api.create_template(
        tpl_api.TemplateCreate(
            venue_name="Annual Meeting of the ACL",
            aliases=["ACL"],
            issn="1234-5678",
            year_edition="2025",
        )
    )
    await tpl_api.confirm_template(a["id"])

    # alias hit
    res = await tpl_api.search_templates(q="ACL")
    assert res["count"] == 1
    assert res["results"][0]["match_type"] == "alias"
    # ISSN exact hit
    res = await tpl_api.search_templates(q="", issn="12345678")
    assert res["count"] == 1 and res["results"][0]["match_type"] == "issn"
    # year mismatch warning
    res = await tpl_api.search_templates(q="ACL", year_edition="2026")
    assert res["results"][0]["warning"]
    # honest miss — no silent substitution
    res = await tpl_api.search_templates(q="Some Unknown Venue")
    assert res["count"] == 0


@pytest.mark.asyncio
async def test_search_only_confirmed(fresh_db) -> None:
    d = await tpl_api.create_template(tpl_api.TemplateCreate(venue_name="DraftVenue"))
    res = await tpl_api.search_templates(q="DraftVenue")
    assert res["count"] == 0  # draft not matchable
    await tpl_api.confirm_template(d["id"])
    res = await tpl_api.search_templates(q="DraftVenue")
    assert res["count"] == 1


@pytest.mark.asyncio
async def test_rebuild_from_disk_authority(fresh_db) -> None:
    created = await tpl_api.create_template(
        tpl_api.TemplateCreate(
            venue_name="CVPR",
            aliases=["CVPR"],
            year_edition="2026",
            profile_json={"limits": {"page_cap": 8}},
            profile_md="# CVPR\n",
        )
    )
    tid = created["id"]
    await tpl_api.confirm_template(tid)

    # Simulate DB loss + a stale DB profile: delete the row, then rebuild.
    from polynoia.storage import repo as storage_repo
    from polynoia.storage.db import SessionLocal

    async with SessionLocal() as db:
        await storage_repo.delete_template(db, tid)
        await db.commit()
    async with SessionLocal() as db:
        assert await storage_repo.get_template(db, tid) is None

    result = await tpl_api.rebuild_templates_from_disk()
    assert result["restored"] >= 1
    got = await tpl_api.get_template(tid)
    assert got["venue_name"] == "CVPR"
    assert got["status"] == "confirmed"
    # profile.json on disk is authoritative
    assert got["profile_json"]["limits"]["page_cap"] == 8


@pytest.mark.asyncio
async def test_delete_removes_disk(fresh_db) -> None:
    created = await tpl_api.create_template(tpl_api.TemplateCreate(venue_name="Temp"))
    tid = created["id"]
    tdir = tpl_api._template_dir(tid)
    assert tdir.exists()
    assert await tpl_api.delete_template(tid) == {"ok": True}
    assert not tdir.exists()
    with pytest.raises(HTTPException) as ei:
        await tpl_api.get_template(tid)
    assert ei.value.status_code == 404