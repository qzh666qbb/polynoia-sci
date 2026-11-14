"""Unit tests for literature text chunking."""

from __future__ import annotations

from polynoia.research.chunking import CHUNK_OVERLAP, CHUNK_SIZE, chunk_text


def test_empty_text() -> None:
    assert chunk_text("") == []
    assert chunk_text("   \n\n  ") == []


def test_short_text_single_chunk() -> None:
    chunks = chunk_text("一小段摘要。")
    assert len(chunks) == 1
    assert chunks[0]["content"] == "一小段摘要。"
    assert chunks[0]["page"] is None
    assert chunks[0]["chunk_index"] == 0


def test_page_markers_track_source_page() -> None:
    text = (
        "<!-- page: 1 -->\n" + "第一段内容, 足够长以通过最小长度过滤。" * 4 + "\n\n"
        "<!-- page: 2 -->\n" + "第二页的正文内容, 同样足够长以通过过滤。" * 4
    )
    chunks = chunk_text(text)
    assert len(chunks) == 2
    assert chunks[0]["page"] == 1
    assert chunks[1]["page"] == 2
    assert [c["chunk_index"] for c in chunks] == [0, 1]
    assert "<!-- page:" not in chunks[0]["content"]


def test_long_paragraph_is_split() -> None:
    para = "这是一个很长的句子, 用于测试超长段落的切分逻辑。" * 80
    chunks = chunk_text(para)
    assert len(chunks) > 1
    for c in chunks:
        assert len(c["content"]) <= CHUNK_SIZE + CHUNK_OVERLAP + 2


def test_paragraphs_packed_with_overlap() -> None:
    paras = [f"段落编号{i}, " + "内容填充。" * 60 for i in range(6)]
    chunks = chunk_text("\n\n".join(paras))
    assert len(chunks) > 1
    joined = "".join(c["content"] for c in chunks)
    for i in range(6):
        assert f"段落编号{i}" in joined
