"""Unit tests for the PDF ingestion heuristics (title / authors / abstract)."""

from __future__ import annotations

import pymupdf

from polynoia.research.pdf_ingest import extract_pdf


def _pdf(text: str) -> bytes:
    doc = pymupdf.open()
    page = doc.new_page()
    # china-s: built-in CJK font — the default Helvetica turns CJK into "?".
    page.insert_textbox(pymupdf.Rect(50, 50, 545, 780), text, fontsize=11, fontname="china-s")
    data = doc.tobytes()
    doc.close()
    return data


def test_authors_guessed_from_line_below_title():
    out = extract_pdf(
        _pdf(
            "Attention Is All You Need\n\n"
            "Ashish Vaswani, Noam Shazeer, Niki Parmar\n\n"
            "Advances in Neural Information Processing Systems 30 (NeurIPS 2017)\n"
            "DOI: 10.48550/arXiv.1706.03762\n\n"
            "Abstract\n"
            "We propose a new simple network architecture, the Transformer, "
            "based solely on attention mechanisms, dispensing with recurrence "
            "and convolutions entirely.\n\n"
            "1 Introduction\n"
        )
    )
    assert out["title"] == "Attention Is All You Need"
    assert out["authors"] == ["Ashish Vaswani", "Noam Shazeer", "Niki Parmar"]
    assert out["year"] == 2017
    assert out["doi"] == "10.48550/arXiv.1706.03762"
    assert out["abstract"] and out["abstract"].startswith("We propose")


def test_chinese_authors_guessed():
    out = extract_pdf(
        _pdf(
            "基于深度学习的图像识别方法研究\n\n"
            "张三, 李四, 王五\n\n"
            "计算机学报 2023\n\n"
            "摘要\n"
            "本文提出了一种基于深度学习的图像识别方法，通过卷积神经网络提取特征，"  # noqa: RUF001
            "在多个公开数据集上取得了较好的效果。\n\n"
            "1 引言\n"
        )
    )
    assert out["authors"] == ["张三", "李四", "王五"]


def test_no_author_line_returns_empty_not_garbage():
    out = extract_pdf(
        _pdf(
            "A Study of Something Very Interesting\n\n"
            "Abstract\n"
            "This paper studies something very interesting in great detail, "
            "covering many aspects of the problem and proposing solutions.\n\n"
            "1 Introduction\n"
        )
    )
    assert out["authors"] == []


def test_metadata_author_wins_over_heuristic():
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_textbox(
        pymupdf.Rect(50, 50, 545, 780),
        "Some Paper Title Here\n\nJane Doe, John Smith\n",
        fontsize=11,
    )
    doc.set_metadata({"author": "Real Author; Other Person"})
    data = doc.tobytes()
    doc.close()
    out = extract_pdf(data)
    assert out["authors"] == ["Real Author", "Other Person"]
