"""Regression pins for the P1-4 science skills (CogitoAgent).

The skills are host-agent operation manuals (fact packs, NOT compute runners).
Pin: they stay discoverable + native-safe, carry honest capability labels
(detect dependency / degrade / never fabricate), Apache-2.0 attribution, and the
domain-operation decomposition. Also pin the two extended skills absorbed the
PubMed strategy / docking-prep checklist.
"""

from __future__ import annotations

from polynoia import skills


def _body(name: str) -> str:
    loaded = skills.read_skill_instructions(name)
    assert loaded is not None, f"skill {name} not discoverable"
    return loaded["instructions"]


def test_new_science_skills_are_native_safe_builtins():
    listed = {s["name"]: s for s in skills.list_skills()}
    for name in ("chem-informatics", "bio-sequence"):
        assert name in listed, f"{name} missing from list_skills"
        assert listed[name]["builtin"] is True
        assert listed[name]["trusted"] is True  # builtins always trusted (P0-1)
        # native-safe: kebab name == folder, description within the 1024 contract.
        assert skills.native_skill_package_name(name) == name


def test_chem_informatics_honest_labels_and_attribution():
    body = _body("chem-informatics")
    assert "RDKit" in body
    assert "pip install rdkit" in body
    assert "不编造" in body  # never fabricate computed properties
    assert "Apache-2.0" in body  # CogitoAgent attribution
    # the 5-operation decomposition
    for op in ("molInfo", "molDraw", "molFingerprint", "molSubstruct", "molSimilarity"):
        assert op in body
    # honest capability: platform does not run the compute
    assert "不是计算运行时" in body or "不代跑" in body


def test_bio_sequence_honest_labels_and_attribution():
    body = _body("bio-sequence")
    assert "Biopython" in body
    assert "pip install biopython" in body
    assert "不编造" in body
    assert "Apache-2.0" in body
    for op in ("seqIO", "seqStats", "align", "motif", "phylo", "structure", "blast"):
        assert op in body
    # domain constraint + network honesty
    assert "密码子表" in body
    assert "线索" in body  # external BLAST hits are leads, not evidence


def test_literature_review_absorbed_pubmed_strategy():
    body = _body("literature-review")
    assert "PubMed" in body
    assert "[tiab]" in body and "MeSH" in body
    assert "Apache-2.0" in body
    # external hits stay leads-not-evidence, tied to verify_citations
    assert "verify_citations" in body


def test_experiment_design_absorbed_docking_prep():
    body = _body("experiment-design")
    assert "docking-prep" in body
    assert "RMSD" in body
    assert "Apache-2.0" in body
    # honest boundary: docking score is not binding-affinity truth
    assert "亲和力" in body
    # design-only, compute deferred to host / chem-informatics
    assert "chem-informatics" in body
    assert "只设计不执行" in body


def test_figure_caption_discipline_synced():
    # spec 09 §9.6⑩/§9.7: figure/table captions are model-generated leads, not
    # source text — both writing skills must tell the agent to re-check the
    # original image (asset_path) before citing, and never cite a failed caption.
    for name in ("academic-writing", "literature-review"):
        body = _body(name)
        assert "kind=figure/table" in body
        assert "模型生成解读" in body
        assert "回看原图" in body
        assert "asset_path" in body
        assert "[caption 失败]" in body and "[未生成解读]" in body