"""Configuration tests for the opt-in task-event archive host settings."""
import pytest

from core.config import load_config


def test_task_event_archive_defaults_to_disabled(tmp_path, monkeypatch):
    monkeypatch.delenv("YUKI_TASK_EVENT_ARCHIVE_ENABLED", raising=False)
    monkeypatch.delenv("YUKI_TASK_EVENT_ARCHIVE_RETENTION_DAYS", raising=False)
    monkeypatch.delenv("YUKI_TASK_EVENT_ARCHIVE_BATCH_SIZE", raising=False)
    monkeypatch.delenv("YUKI_TASK_EVENT_ARCHIVE_POLL_INTERVAL_SECONDS", raising=False)
    config_path = tmp_path / "config.yaml"
    config_path.write_text("{}\n", encoding="utf-8")

    config = load_config(config_path)

    assert config["task_event_archive_enabled"] is False
    assert config["task_event_archive_retention_days"] == 365
    assert config["task_event_archive_batch_size"] == 50
    assert config["task_event_archive_poll_interval_seconds"] == 2.0


def test_task_event_archive_settings_accept_bounded_environment_overrides(tmp_path, monkeypatch):
    monkeypatch.setenv("YUKI_TASK_EVENT_ARCHIVE_ENABLED", "true")
    monkeypatch.setenv("YUKI_TASK_EVENT_ARCHIVE_RETENTION_DAYS", "730")
    monkeypatch.setenv("YUKI_TASK_EVENT_ARCHIVE_BATCH_SIZE", "125")
    monkeypatch.setenv("YUKI_TASK_EVENT_ARCHIVE_POLL_INTERVAL_SECONDS", "4.5")
    config_path = tmp_path / "config.yaml"
    config_path.write_text("{}\n", encoding="utf-8")

    config = load_config(config_path)

    assert config["task_event_archive_enabled"] is True
    assert config["task_event_archive_retention_days"] == 730
    assert config["task_event_archive_batch_size"] == 125
    assert config["task_event_archive_poll_interval_seconds"] == 4.5


@pytest.mark.parametrize(
    ("env_name", "value", "message"),
    [
        ("YUKI_TASK_EVENT_ARCHIVE_RETENTION_DAYS", "0", "retention_days"),
        ("YUKI_TASK_EVENT_ARCHIVE_RETENTION_DAYS", "36501", "retention_days"),
        ("YUKI_TASK_EVENT_ARCHIVE_BATCH_SIZE", "0", "batch_size"),
        ("YUKI_TASK_EVENT_ARCHIVE_BATCH_SIZE", "501", "batch_size"),
        ("YUKI_TASK_EVENT_ARCHIVE_POLL_INTERVAL_SECONDS", "0.01", "poll_interval"),
        ("YUKI_TASK_EVENT_ARCHIVE_POLL_INTERVAL_SECONDS", "3601", "poll_interval"),
    ],
)
def test_task_event_archive_settings_reject_out_of_range_values(
    tmp_path, monkeypatch, env_name, value, message,
):
    monkeypatch.setenv(env_name, value)
    config_path = tmp_path / "config.yaml"
    config_path.write_text("{}\n", encoding="utf-8")

    with pytest.raises(RuntimeError, match=message):
        load_config(config_path)

@pytest.mark.parametrize(
    "yaml_value",
    ["task_event_archive_retention_days: true", "task_event_archive_retention_days: 1.5",
     "task_event_archive_batch_size: false", "task_event_archive_batch_size: 2.5"],
)
def test_task_event_archive_integer_settings_reject_boolean_and_fractional_yaml(
    tmp_path, monkeypatch, yaml_value,
):
    monkeypatch.delenv("YUKI_TASK_EVENT_ARCHIVE_RETENTION_DAYS", raising=False)
    monkeypatch.delenv("YUKI_TASK_EVENT_ARCHIVE_BATCH_SIZE", raising=False)
    config_path = tmp_path / "config.yaml"
    config_path.write_text(yaml_value + "\\n", encoding="utf-8")

    with pytest.raises(RuntimeError, match="must be an integer"):
        load_config(config_path)
