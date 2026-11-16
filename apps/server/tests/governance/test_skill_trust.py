"""Skill source-trust policy regressions (CogitoAgent P0-1, pure functions)."""
from __future__ import annotations

import pytest

from polynoia.governance.skill_trust import (
    session_has_untrusted_skill,
    skill_untrusted,
    source_trusted,
)


@pytest.mark.parametrize("origin", ["builtin", "local"])
def test_builtin_and_local_are_trusted_without_whitelist(origin) -> None:
    assert source_trusted(origin, None, []) is True
    assert source_trusted(origin, "https://evil.example/x", []) is True


def test_git_untrusted_by_default() -> None:
    assert source_trusted("git", "https://github.com/foo/bar.git", []) is False


def test_git_whitelist_exact_and_prefix_boundary() -> None:
    wl = ["https://github.com/obra/superpowers"]
    assert source_trusted("git", "https://github.com/obra/superpowers.git", wl) is True
    assert source_trusted("git", "https://github.com/obra/superpowers", wl) is True
    # org-level prefix trusts repos under it …
    assert source_trusted("git", "https://github.com/obra/other", ["https://github.com/obra"]) is True
    # … but never a sibling that merely shares a string prefix.
    assert source_trusted("git", "https://github.com/obra-evil/x", ["https://github.com/obra"]) is False
    assert source_trusted("git", "https://github.com/foobar/x", wl) is False


def test_unknown_origin_is_fail_closed() -> None:
    assert source_trusted("unknown", "https://github.com/foo/bar", ["https://github.com/foo/bar"]) is False
    assert source_trusted("", None, []) is False


def test_skill_untrusted_resolution() -> None:
    prov = {
        "local-skill": {"origin": "local", "source": "/tmp/x"},
        "git-skill": {"origin": "git", "source": "https://github.com/a/b.git"},
        "trusted-git": {"origin": "git", "source": "https://github.com/obra/superpowers.git"},
    }
    kw = {"builtin_names": {"ppt-master"}, "provenance": prov, "whitelist": ["https://github.com/obra/superpowers"]}
    assert skill_untrusted("ppt-master", **kw) is False  # builtin always trusted
    assert skill_untrusted("local-skill", **kw) is False
    assert skill_untrusted("git-skill", **kw) is True
    assert skill_untrusted("trusted-git", **kw) is False
    # installed package with no provenance record → conservative untrusted
    assert skill_untrusted("legacy-no-record", **kw) is True


def test_session_attribution_is_conservative() -> None:
    prov = {"git-skill": {"origin": "git", "source": "https://github.com/a/b.git"}}
    kw = {"builtin_names": {"ppt-master"}, "provenance": prov, "whitelist": []}
    assert session_has_untrusted_skill(["ppt-master"], **kw) is False
    assert session_has_untrusted_skill(["ppt-master", "git-skill"], **kw) is True
    assert session_has_untrusted_skill([], **kw) is False
    assert session_has_untrusted_skill(["", None], **kw) is False  # type: ignore[list-item]