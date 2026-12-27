import os
import pytest

from core.proactive_preferences import ProactiveNotificationPreferences


def test_preferences_default_to_disabled_and_persist_per_owner(tmp_path):
    store = ProactiveNotificationPreferences(tmp_path / "preferences.sqlite3")
    assert store.get(owner_id="owner-a") == {
        "notifications_enabled": False, "updated_at": None,
    }
    assert store.set(owner_id="owner-a", notifications_enabled=True)["notifications_enabled"] is True
    reopened = ProactiveNotificationPreferences(tmp_path / "preferences.sqlite3")
    assert reopened.get(owner_id="owner-a")["notifications_enabled"] is True
    assert reopened.get(owner_id="owner-b")["notifications_enabled"] is False


@pytest.mark.parametrize("value", [1, 0, "true", None])
def test_preferences_reject_non_boolean_values(tmp_path, value):
    store = ProactiveNotificationPreferences(tmp_path / "preferences.sqlite3")
    with pytest.raises(ValueError):
        store.set(owner_id="owner-a", notifications_enabled=value)


@pytest.mark.parametrize("owner", ["", "  ", "\x00owner", "owner\nname", None, 7])
def test_preferences_reject_invalid_owner(tmp_path, owner):
    store = ProactiveNotificationPreferences(tmp_path / "preferences.sqlite3")
    with pytest.raises(ValueError):
        store.get(owner_id=owner)


@pytest.mark.skipif(os.name != "posix", reason="POSIX permission contract")
def test_preferences_database_is_owner_only(tmp_path):
    path = tmp_path / "preferences.sqlite3"
    ProactiveNotificationPreferences(path)
    assert path.stat().st_mode & 0o777 == 0o600


@pytest.mark.skipif(os.name != "posix", reason="POSIX symlink contract")
def test_preferences_reject_symlink_database(tmp_path):
    target = tmp_path / "target.sqlite3"
    target.touch()
    link = tmp_path / "preferences.sqlite3"
    link.symlink_to(target)
    with pytest.raises(ValueError):
        ProactiveNotificationPreferences(link)
