"""Skill ZIP import-defense tests (ErgalicsStudio P0-4).

The central-directory prescan must reject path traversal, symlink escapes, zip
bombs (count / ratio / total), and oversized packages BEFORE any inflation, and
extraction must re-validate every resolved target stays inside the destination.
"""

from __future__ import annotations

import io
import stat
import zipfile

import pytest

from polynoia.governance import skill_package as sp


def _zip(entries: list[tuple[str, bytes]], *, symlinks: set[str] | None = None) -> bytes:
    buf = io.BytesIO()
    links = symlinks or set()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, content in entries:
            info = zipfile.ZipInfo(name)
            if name in links:
                info.external_attr = (stat.S_IFLNK | 0o777) << 16
            info.compress_type = zipfile.ZIP_DEFLATED
            zf.writestr(info, content)
    return buf.getvalue()


def _valid_zip() -> bytes:
    return _zip([("chem/SKILL.md", b"# Chem\n"), ("chem/scripts/run.py", b"print(1)\n")])


def test_valid_zip_no_issues() -> None:
    assert sp.scan_zip_central_directory(_valid_zip()) == []


def test_safe_extract_writes_files(tmp_path) -> None:
    dest = sp.safe_extract_zip(_valid_zip(), tmp_path / "pkg")
    assert (dest / "chem" / "SKILL.md").read_bytes() == b"# Chem\n"
    assert (dest / "chem" / "scripts" / "run.py").is_file()


@pytest.mark.parametrize(
    "name",
    ["../escape.md", "/etc/passwd", "a/../../b.md", "C:\\win.md", "a\\b.md"],
)
def test_path_traversal_rejected(name) -> None:
    issues = sp.scan_zip_central_directory(_zip([(name, b"x")]))
    assert any("unsafe path" in i for i in issues)


def test_symlink_entry_rejected() -> None:
    data = _zip([("link", b"/etc/passwd")], symlinks={"link"})
    issues = sp.scan_zip_central_directory(data)
    assert any("symlink" in i for i in issues)


def test_safe_extract_raises_on_traversal(tmp_path) -> None:
    with pytest.raises(ValueError, match="unsafe skill package"):
        sp.safe_extract_zip(_zip([("../evil.md", b"x")]), tmp_path / "pkg")
    assert not (tmp_path / "evil.md").exists()


def test_too_many_entries_rejected() -> None:
    data = _zip([(f"f{i}.md", b"x") for i in range(sp.MAX_FILES + 1)])
    assert any("too many entries" in i for i in sp.scan_zip_central_directory(data))


def test_zip_bomb_ratio_rejected() -> None:
    # 2 MB of zeros inflates from a tiny compressed stream → ratio >> MAX_RATIO.
    data = _zip([("bomb.txt", b"\0" * (2 * 1024 * 1024))])
    assert any("zip-bomb ratio" in i for i in sp.scan_zip_central_directory(data))


def test_uncompressed_total_rejected(monkeypatch) -> None:
    monkeypatch.setattr(sp, "MAX_UNCOMPRESSED_BYTES", 4)
    assert any("uncompressed total" in i for i in sp.scan_zip_central_directory(_valid_zip()))


def test_oversized_package_rejected(monkeypatch) -> None:
    monkeypatch.setattr(sp, "MAX_PACKAGE_BYTES", 8)
    assert any("package exceeds" in i for i in sp.scan_zip_central_directory(_valid_zip()))


def test_malformed_zip_reported_not_raised() -> None:
    assert sp.scan_zip_central_directory(b"not a zip at all") == ["not a readable ZIP archive"]


def test_safe_extract_raises_on_malformed(tmp_path) -> None:
    with pytest.raises(ValueError, match="unsafe skill package"):
        sp.safe_extract_zip(b"garbage", tmp_path / "pkg")


def test_empty_zip_is_safe(tmp_path) -> None:
    data = _zip([])
    assert sp.scan_zip_central_directory(data) == []
    dest = sp.safe_extract_zip(data, tmp_path / "empty")
    assert dest.is_dir()