"""secrets.json at rest (B13)."""

import json
import os
import stat

import pytest

from meshbridge.secrets import SecretStore, SecretStoreError, empty

GOOD = {"webhooks": {"ops": {"url": "https://hooks.slack.com/services/T/B/x",
                             "format": "slack"}},
        "mqtt_password": "pw"}


def test_save_is_0600_in_a_0700_dir_and_reads_back(tmp_path):
    os.chmod(tmp_path, 0o755)
    store = SecretStore(tmp_path)
    store.save(GOOD)
    assert stat.S_IMODE(os.stat(tmp_path / "secrets.json").st_mode) == 0o600
    assert stat.S_IMODE(os.stat(tmp_path).st_mode) == 0o700
    assert store.load() == GOOD and store.problem is None
    assert [n for n in os.listdir(tmp_path) if n.endswith(".tmp")] == []


def test_missing_file_is_empty_without_a_problem(tmp_path):
    store = SecretStore(tmp_path)
    assert store.load() == empty() and store.problem is None


def test_save_replaces_a_symlink_and_never_writes_through_it(tmp_path):
    target = tmp_path / "victim.txt"
    target.write_text("untouched")
    (tmp_path / "secrets.json").symlink_to(target)
    store = SecretStore(tmp_path)
    assert store.load() == empty() and "symlink" in store.problem
    store.save(GOOD)
    assert target.read_text() == "untouched"
    assert not (tmp_path / "secrets.json").is_symlink()
    assert store.load() == GOOD


@pytest.mark.parametrize("content, problem", [
    ("{not json", "not valid"),
    (json.dumps({"webhooks": {}}), "not valid"),
    (json.dumps({"webhooks": {"a/b": {"url": "u", "format": "slack"}},
                 "mqtt_password": None}), "not valid"),
    (json.dumps({"webhooks": {"a": {"url": "u", "format": "teams"}},
                 "mqtt_password": None}), "not valid"),
    (json.dumps({"webhooks": {}, "mqtt_password": "a\nb"}), "not valid"),
    ("x" * (64 * 1024 + 1), "too large"),
])
def test_invalid_files_are_refused(tmp_path, content, problem):
    path = tmp_path / "secrets.json"
    path.write_text(content)
    os.chmod(path, 0o600)
    store = SecretStore(tmp_path)
    assert store.load() == empty()
    assert problem in store.problem


def test_a_directory_in_its_place_is_refused(tmp_path):
    (tmp_path / "secrets.json").mkdir()
    store = SecretStore(tmp_path)
    assert store.load() == empty() and store.problem


def test_save_refuses_a_bad_shape(tmp_path):
    with pytest.raises(SecretStoreError):
        SecretStore(tmp_path).save({"webhooks": {}, "mqtt_password": "", "extra": 1})
    assert not (tmp_path / "secrets.json").exists()


def test_repr_has_no_secrets(tmp_path):
    store = SecretStore(tmp_path)
    store.save(GOOD)
    assert "hooks.slack.com" not in repr(store)
