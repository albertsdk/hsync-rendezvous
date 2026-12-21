"""A root-run ``identity rotate`` leaves the identity to its directory's owner."""

from __future__ import annotations

import os
from types import SimpleNamespace

import pytest

from hsync_rendezvous import privileges

pytestmark = pytest.mark.skipif(os.name != "posix", reason="POSIX ownership only")


@pytest.fixture
def chowns(monkeypatch):
    """Record ``os.chown`` calls instead of performing them."""
    recorded: list[tuple] = []
    monkeypatch.setattr(
        os, "chown", lambda path, uid, gid, **kw: recorded.append((os.fspath(path), uid, gid, kw))
    )
    return recorded


def _dir_owned_by(monkeypatch, directory, uid, gid):
    real_stat = os.stat

    def fake_stat(path, *args, **kwargs):
        result = real_stat(path, *args, **kwargs)
        if os.fspath(path) == str(directory):
            return SimpleNamespace(st_uid=uid, st_gid=gid, st_mode=result.st_mode)
        return result

    monkeypatch.setattr(os, "stat", fake_stat)


def test_a_non_root_run_changes_nothing(monkeypatch, tmp_path, chowns):
    monkeypatch.setattr(os, "geteuid", lambda: 1000)
    privileges.give_to_directory_owner(tmp_path / "identity.pem")
    assert chowns == []


def test_root_hands_the_file_to_the_directory_owner(monkeypatch, tmp_path, chowns):
    """A DynamicUser state dir: root writes, the service uid gets the file."""
    monkeypatch.setattr(os, "geteuid", lambda: 0)
    _dir_owned_by(monkeypatch, tmp_path, 61234, 61234)
    target = tmp_path / "identity.pem"
    privileges.give_to_directory_owner(target)
    assert chowns == [(str(target), 61234, 61234, {"follow_symlinks": False})]


def test_a_root_owned_directory_keeps_a_root_owned_file(monkeypatch, tmp_path, chowns):
    monkeypatch.setattr(os, "geteuid", lambda: 0)
    _dir_owned_by(monkeypatch, tmp_path, 0, 0)
    privileges.give_to_directory_owner(tmp_path / "identity.pem")
    assert chowns == []
