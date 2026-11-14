"""Venue template library API (spec 02 / 08) — upload, extract-freeze (T1),
reuse (T2), serve, archive, and disk→DB rebuild.

Authority model (01 §1.4 / 08 §8.2): the DB row is an INDEX; the authoritative
state lives on disk under ``files_dir/templates/<id>/``:

    templates/<id>/index.json        # mirror of the DB index fields (lossless rebuild)
    templates/<id>/v<n>/original/    # uploaded template files (LaTeX/docx/pdf/csl)
    templates/<id>/v<n>/profile.md   # human-readable frozen profile
    templates/<id>/v<n>/profile.json # structured profile (02 §2.4 eight blocks)

Upload follows the raw-body convention of ``/api/literature/upload`` (filename
in ?name=, bytes in body) — the verified existing pattern; zip template packs
are safe-extracted (path-traversal + zip-bomb guarded). The UI panel is a
deferrable experience layer (08 §8.9); the whole flow is usable from IM via the
search_templates / get_template / save_template tools + the extractor skill.

Honest boundary: confirm/archive flip status but cannot verify a human actually
approved (T1/T2 discipline lives in the preset SOP + remember(kind=decision),
same trust model as ask_user — 08 §8.4). Copyright: template files are stored
and used LOCALLY ONLY; no distribution / shared marketplace (02 §2.9).
"""

from __future__ import annotations

import asyncio
import io
import json
import os
import re
import shutil
import zipfile
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel

from polynoia.domain.entities import VenueTemplate, new_ulid
from polynoia.research.template_match import (
    index_template_embedding,
    match_templates,
    rebuild_template_embeddings,
)
from polynoia.settings import settings
from polynoia.storage import repo as storage_repo
from polynoia.storage.db import SessionLocal

router = APIRouter()

MAX_TEMPLATE_BYTES = 50 * 1024 * 1024
MAX_ZIP_ENTRIES = 2000
MAX_ZIP_FILE_BYTES = 50 * 1024 * 1024
MAX_EXTRACTED_BYTES = 200 * 1024 * 1024

_VALID_TYPES = {"latex", "docx", "pdf-guideline", "sample-paper", "csl"}
_bg_tasks: set[asyncio.Task] = set()


# ── disk layout helpers ──────────────────────────────────────────────


def _templates_root() -> Path:
    d = settings.files_dir / "templates"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _template_dir(template_id: str) -> Path:
    return _templates_root() / template_id


def _version_dir(template_id: str, version: int) -> Path:
    d = _template_dir(template_id) / f"v{version}"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _write_index(tpl: VenueTemplate) -> None:
    """Persist the DB index fields to disk so a deleted row can be rebuilt
    losslessly (file authority — 08 §8.2 / §8.10 item 5)."""
    d = _template_dir(tpl.id)
    d.mkdir(parents=True, exist_ok=True)
    index = {
        "id": tpl.id,
        "workspace_id": tpl.workspace_id,
        "venue_name": tpl.venue_name,
        "aliases": tpl.aliases,
        "publisher": tpl.publisher,
        "issn": tpl.issn,
        "template_type": tpl.template_type,
        "year_edition": tpl.year_edition,
        "profile_path": tpl.profile_path,
        "source_files": tpl.source_files,
        "version": tpl.version,
        "status": tpl.status,
    }
    (d / "index.json").write_text(
        json.dumps(index, ensure_ascii=False, indent=2), encoding="utf-8"
    )


def _safe_filename(name: str) -> str:
    base = os.path.basename((name or "").replace("\\", "/")).strip()
    if not base or base in {".", ".."}:
        return "template"
    return re.sub(r"[^\w.\-]", "_", base, flags=re.UNICODE)


def _infer_type(name: str, explicit: str | None) -> str:
    if explicit in _VALID_TYPES:
        return explicit
    low = (name or "").lower()
    # .zip is assumed to be a LaTeX template pack (override via template_type).
    if low.endswith((".tex", ".cls", ".sty", ".zip")):
        return "latex"
    if low.endswith(".docx"):
        return "docx"
    if low.endswith(".csl"):
        return "csl"
    return "pdf-guideline"


def _safe_extract_zip(data: bytes, dest: Path) -> list[str]:
    """Extract a template pack into ``dest`` guarding against zip-slip (path
    traversal) and zip bombs (entry count / declared + actual decompressed
    size). Returns paths relative to ``dest`` (posix)."""
    dest.mkdir(parents=True, exist_ok=True)
    dest_resolved = dest.resolve()
    out: list[str] = []
    total = 0
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        infos = [i for i in zf.infolist() if not i.is_dir()]
        if len(infos) > MAX_ZIP_ENTRIES:
            raise ValueError(f"zip 文件数过多 (>{MAX_ZIP_ENTRIES})")
        for info in infos:
            if info.file_size > MAX_ZIP_FILE_BYTES:
                raise ValueError("zip 内单文件过大")
            total += info.file_size
            if total > MAX_EXTRACTED_BYTES:
                raise ValueError("zip 解压总量过大 (疑似压缩炸弹)")
            target = (dest / info.filename).resolve()
            try:
                target.relative_to(dest_resolved)
            except ValueError as exc:
                raise ValueError("zip 含非法路径 (路径穿越)") from exc
            target.parent.mkdir(parents=True, exist_ok=True)
            written = 0
            with zf.open(info) as src, open(target, "wb") as dst:
                while chunk := src.read(65536):
                    written += len(chunk)
                    if written > MAX_ZIP_FILE_BYTES:
                        raise ValueError("zip 内单文件解压过大 (疑似压缩炸弹)")
                    dst.write(chunk)
            out.append(target.relative_to(dest_resolved).as_posix())
    return out


def _resolve_in(vdir: Path, relpath: str) -> Path:
    """Resolve a relative path inside the version dir; reject traversal."""
    target = (vdir / relpath).resolve()
    try:
        target.relative_to(vdir.resolve())
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="非法文件路径 (路径穿越)") from exc
    return target


def _media_type(p: Path) -> str:
    return {
        ".pdf": "application/pdf",
        ".md": "text/markdown; charset=utf-8",
        ".json": "application/json; charset=utf-8",
        ".tex": "application/x-tex; charset=utf-8",
        ".cls": "text/plain; charset=utf-8",
        ".sty": "text/plain; charset=utf-8",
        ".csl": "application/xml; charset=utf-8",
        ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        ".zip": "application/zip",
        ".txt": "text/plain; charset=utf-8",
    }.get(p.suffix.lower(), "application/octet-stream")


def _spawn_index(template_id: str) -> None:
    task = asyncio.create_task(index_template_embedding(template_id))
    _bg_tasks.add(task)
    task.add_done_callback(_bg_tasks.discard)


# ── list / search (static routes first) ──────────────────────────────


@router.get("/api/templates")
async def list_templates(
    workspace_id: str | None = None,
    status: str | None = None,
    q: str | None = None,
):
    async with SessionLocal() as db:
        items = await storage_repo.list_templates(db, workspace_id=workspace_id, status=status, query=q)
    return [it.model_dump(mode="json") for it in items]


@router.get("/api/templates/search")
async def search_templates(
    q: str = "",
    issn: str | None = None,
    workspace_id: str | None = None,
    year_edition: str | None = None,
    top_k: int = 5,
):
    """Match confirmed templates: ISSN → name/alias → semantic fallback.
    Empty results = honest miss (guide upload, never substitute a near venue)."""
    async with SessionLocal() as db:
        matches = await match_templates(
            db, q, issn=issn, workspace_id=workspace_id, year_edition=year_edition, top_k=top_k
        )
    return {"count": len(matches), "results": matches}


@router.post("/api/templates/rebuild")
async def rebuild_templates_from_disk():
    """Recreate DB index rows from disk (file authority). profile.json on disk
    wins over any stale DB profile_json. Embeddings may need /reindex after."""
    root = _templates_root()
    restored = 0
    async with SessionLocal() as db:
        for id_dir in sorted(root.iterdir()):
            if not id_dir.is_dir():
                continue
            index_file = id_dir / "index.json"
            if not index_file.is_file():
                continue
            try:
                index = json.loads(index_file.read_text(encoding="utf-8"))
            except Exception:
                continue
            tpl_id = index.get("id") or id_dir.name
            version = int(index.get("version") or 1)
            vdir = id_dir / f"v{version}"
            profile_json: dict = {}
            pj = vdir / "profile.json"
            if pj.is_file():
                try:
                    profile_json = json.loads(pj.read_text(encoding="utf-8"))
                except Exception:
                    profile_json = {}
            fields = {
                "venue_name": index.get("venue_name") or "未命名模版",
                "aliases": index.get("aliases") or [],
                "publisher": index.get("publisher"),
                "issn": index.get("issn"),
                "template_type": index.get("template_type") or "pdf-guideline",
                "year_edition": index.get("year_edition"),
                "profile_path": index.get("profile_path"),
                "source_files": index.get("source_files") or [],
                "version": version,
                "status": index.get("status") or "draft",
                "workspace_id": index.get("workspace_id"),
                "profile_json": profile_json,
            }
            existing = await storage_repo.get_template(db, tpl_id)
            if existing is None:
                await storage_repo.create_template(db, VenueTemplate(id=tpl_id, **fields))
            else:
                await storage_repo.update_template(db, tpl_id, fields)
            restored += 1
        await db.commit()
    return {"ok": True, "restored": restored}


@router.post("/api/templates/reindex")
async def reindex_templates():
    """Re-embed every confirmed template (embedding config change / repair)."""
    try:
        result = await rebuild_template_embeddings()
    except Exception as exc:
        raise HTTPException(status_code=422, detail=f"重建模版向量失败: {exc}") from exc
    return {"ok": True, **result}


# ── upload ───────────────────────────────────────────────────────────


@router.post("/api/templates/upload")
async def upload_template(
    request: Request,
    name: str = "template",
    workspace_id: str | None = None,
    venue_name: str | None = None,
    year_edition: str | None = None,
    template_type: str | None = None,
    issn: str | None = None,
):
    data = await request.body()
    if not data:
        raise HTTPException(status_code=400, detail="empty upload")
    if len(data) > MAX_TEMPLATE_BYTES:
        raise HTTPException(status_code=413, detail="模版文件过大 (上限 50MB)")

    tpl_id = new_ulid()
    vdir = _version_dir(tpl_id, 1)
    original = vdir / "original"
    try:
        if (name or "").lower().endswith(".zip"):
            rel = _safe_extract_zip(data, original)
            source_files = [f"original/{p}" for p in rel]
        else:
            original.mkdir(parents=True, exist_ok=True)
            safe = _safe_filename(name)
            (original / safe).write_bytes(data)
            source_files = [f"original/{safe}"]
    except ValueError as exc:
        shutil.rmtree(_template_dir(tpl_id), ignore_errors=True)
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except Exception as exc:
        shutil.rmtree(_template_dir(tpl_id), ignore_errors=True)
        raise HTTPException(status_code=422, detail=f"模版解包失败: {exc}") from exc

    fallback = re.sub(r"\.(zip|tex|cls|sty|docx|pdf|csl)$", "", name or "", flags=re.IGNORECASE).strip()
    tpl = VenueTemplate(
        id=tpl_id,
        workspace_id=workspace_id,
        venue_name=(venue_name or fallback or "未命名模版")[:512],
        issn=issn,
        template_type=_infer_type(name, template_type),
        year_edition=year_edition,
        source_files=source_files,
        profile_path=None,
        profile_json={},
        version=1,
        status="draft",
    )
    async with SessionLocal() as db:
        await storage_repo.create_template(db, tpl)
        await db.commit()
    _write_index(tpl)
    return tpl.model_dump(mode="json")


# ── detail / edit / confirm / archive / serve ────────────────────────


class TemplateCreate(BaseModel):
    workspace_id: str | None = None
    venue_name: str
    aliases: list[str] = []
    publisher: str | None = None
    issn: str | None = None
    template_type: str = "pdf-guideline"
    year_edition: str | None = None
    profile_json: dict = {}
    profile_md: str | None = None


@router.post("/api/templates")
async def create_template(body: TemplateCreate):
    """Create a draft template directly from a profile (no uploaded file) —
    e.g. the user pastes venue guidelines into IM. Upload-first is the normal
    path; this supports profile-only entries. Still draft → must run T1."""
    if not body.venue_name.strip():
        raise HTTPException(status_code=400, detail="venue_name is required")
    if body.template_type not in _VALID_TYPES:
        raise HTTPException(status_code=400, detail=f"template_type 必须是 {sorted(_VALID_TYPES)}")
    tpl_id = new_ulid()
    vdir = _version_dir(tpl_id, 1)
    if body.profile_json:
        (vdir / "profile.json").write_text(
            json.dumps(body.profile_json, ensure_ascii=False, indent=2), encoding="utf-8"
        )
    profile_path = None
    if body.profile_md is not None:
        (vdir / "profile.md").write_text(body.profile_md, encoding="utf-8")
        profile_path = "profile.md"
    tpl = VenueTemplate(
        id=tpl_id,
        workspace_id=body.workspace_id,
        venue_name=body.venue_name.strip()[:512],
        aliases=body.aliases,
        publisher=body.publisher,
        issn=body.issn,
        template_type=body.template_type,
        year_edition=body.year_edition,
        profile_json=body.profile_json,
        profile_path=profile_path,
        source_files=[],
        version=1,
        status="draft",
    )
    async with SessionLocal() as db:
        await storage_repo.create_template(db, tpl)
        await db.commit()
    _write_index(tpl)
    return tpl.model_dump(mode="json")


@router.get("/api/templates/{template_id}")
async def get_template(template_id: str):
    async with SessionLocal() as db:
        tpl = await storage_repo.get_template(db, template_id)
    if tpl is None:
        raise HTTPException(status_code=404, detail="template not found")
    vdir = _template_dir(tpl.id) / f"v{tpl.version}"
    versions = sorted(
        (int(d.name[1:]) for d in _template_dir(tpl.id).glob("v*") if d.name[1:].isdigit()),
    )
    out = tpl.model_dump(mode="json")
    out["dir"] = str(vdir)
    out["versions"] = versions
    return out


@router.patch("/api/templates/{template_id}")
async def update_template(template_id: str, body: dict):
    """Edit metadata/profile → NEW version directory, status back to draft
    (must re-run T1 — 08 §8.3). Original files are carried into the new version."""
    async with SessionLocal() as db:
        tpl = await storage_repo.get_template(db, template_id)
        if tpl is None:
            raise HTTPException(status_code=404, detail="template not found")

        new_version = tpl.version + 1
        old_vdir = _template_dir(tpl.id) / f"v{tpl.version}"
        new_vdir = _version_dir(tpl.id, new_version)
        if old_vdir.exists():
            shutil.copytree(old_vdir, new_vdir, dirs_exist_ok=True)

        fields: dict = {"version": new_version, "status": "draft"}
        for key in ("venue_name", "aliases", "publisher", "issn", "year_edition", "template_type"):
            if key in body:
                fields[key] = body[key]
        if "template_type" in fields and fields["template_type"] not in _VALID_TYPES:
            raise HTTPException(status_code=400, detail=f"template_type 必须是 {sorted(_VALID_TYPES)}")
        if "profile_json" in body:
            fields["profile_json"] = body["profile_json"]
            (new_vdir / "profile.json").write_text(
                json.dumps(body["profile_json"], ensure_ascii=False, indent=2), encoding="utf-8"
            )
        if "profile_md" in body:
            (new_vdir / "profile.md").write_text(str(body["profile_md"]), encoding="utf-8")
        if (new_vdir / "profile.md").is_file():
            fields["profile_path"] = "profile.md"

        updated = await storage_repo.update_template(db, template_id, fields)
        await storage_repo.set_template_embedding(db, template_id, None)
        await db.commit()
    _write_index(updated)
    return updated.model_dump(mode="json")


@router.post("/api/templates/{template_id}/confirm")
async def confirm_template(template_id: str, body: dict | None = None):
    """T1 freeze: draft → confirmed (02 §2.2). The optional note records the
    human decision; the authoritative T1 trace is remember(kind=decision) in
    the coordinator SOP (the tool layer cannot verify approval — 08 §8.4)."""
    async with SessionLocal() as db:
        tpl = await storage_repo.get_template(db, template_id)
        if tpl is None:
            raise HTTPException(status_code=404, detail="template not found")
        if tpl.status == "archived":
            raise HTTPException(status_code=400, detail="已归档模版不能直接冻结，请先恢复")
        note = (body or {}).get("note")
        updated = await storage_repo.update_template(db, template_id, {"status": "confirmed"})
        await db.commit()
    _write_index(updated)
    _spawn_index(template_id)
    out = updated.model_dump(mode="json")
    if note:
        out["decision_note"] = note
    return out


@router.post("/api/templates/{template_id}/archive")
async def archive_template(template_id: str):
    """Archive (no physical deletion — 08 §8.3)."""
    async with SessionLocal() as db:
        tpl = await storage_repo.get_template(db, template_id)
        if tpl is None:
            raise HTTPException(status_code=404, detail="template not found")
        updated = await storage_repo.update_template(db, template_id, {"status": "archived"})
        await db.commit()
    _write_index(updated)
    return updated.model_dump(mode="json")


@router.get("/api/templates/{template_id}/file")
async def serve_template_file(template_id: str, path: str = "profile.md"):
    async with SessionLocal() as db:
        tpl = await storage_repo.get_template(db, template_id)
    if tpl is None:
        raise HTTPException(status_code=404, detail="template not found")
    vdir = _template_dir(tpl.id) / f"v{tpl.version}"
    target = _resolve_in(vdir, path)
    if not target.is_file():
        raise HTTPException(status_code=404, detail="file not found")
    return Response(content=target.read_bytes(), media_type=_media_type(target))


@router.delete("/api/templates/{template_id}")
async def delete_template(template_id: str):
    async with SessionLocal() as db:
        deleted = await storage_repo.delete_template(db, template_id)
        await db.commit()
    if not deleted:
        raise HTTPException(status_code=404, detail="template not found")
    shutil.rmtree(_template_dir(template_id), ignore_errors=True)
    return {"ok": True}