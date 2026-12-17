import json
from pathlib import Path

import pytest

import config


@pytest.fixture
def mock_env(monkeypatch, tmp_path):
    # Setup mock files and directories
    settings_file = tmp_path / "settings.json"
    prompts_dir = tmp_path / "prompts"
    recordings_dir = tmp_path / "recordings"

    prompts_dir.mkdir()
    recordings_dir.mkdir()

    monkeypatch.setattr(config, "SETTINGS_FILE", settings_file)
    monkeypatch.setattr(config, "PROMPTS_DIR", prompts_dir)
    monkeypatch.setattr(config, "RECORDINGS_DIR", recordings_dir)

    # Reset cache to None before each test
    monkeypatch.setattr(config, "_cache", None)

    return {
        "settings_file": settings_file,
        "prompts_dir": prompts_dir,
        "recordings_dir": recordings_dir,
        "tmp_path": tmp_path
    }


def test_load_defaults(mock_env):
    """Test that _load returns defaults when settings file does not exist."""
    assert not mock_env["settings_file"].exists()
    loaded_config = config._load()
    assert loaded_config == config._DEFAULTS
    assert loaded_config is not config._DEFAULTS  # Should be a copy


def test_load_with_settings(mock_env):
    """Test that _load merges stored settings with defaults."""
    custom_settings = {"language": "en", "web_port": 8080}
    with open(mock_env["settings_file"], "w", encoding="utf-8") as f:
        json.dump(custom_settings, f)

    loaded_config = config._load()

    # Check that it merged custom settings
    assert loaded_config["language"] == "en"
    assert loaded_config["web_port"] == 8080

    # Check that default settings are still present
    assert loaded_config["whisper_model"] == config._DEFAULTS["whisper_model"]


def test_save(mock_env):
    """Test that _save correctly writes data to the settings file."""
    data_to_save = {"test_key": "test_value"}
    config._save(data_to_save)

    assert mock_env["settings_file"].exists()
    with open(mock_env["settings_file"], "r", encoding="utf-8") as f:
        saved_data = json.load(f)

    assert saved_data == data_to_save


def test_get(mock_env):
    """Test that get returns a value and uses defaults if needed."""
    assert config.get("language") == "es"  # default

    # Mock settings
    config.update({"language": "en"})
    assert config.get("language") == "en"


def test_get_all(mock_env):
    """Test that get_all returns a copy of all configurations."""
    all_config = config.get_all()
    assert all_config == config._DEFAULTS

    # Check it's a copy
    all_config["language"] = "fr"
    assert config.get("language") == "es"


def test_update(mock_env):
    """Test that update changes cache and saves to disk."""
    config.update({"whisper_model": "tiny"})

    assert config.get("whisper_model") == "tiny"

    # Check file was updated
    with open(mock_env["settings_file"], "r", encoding="utf-8") as f:
        saved_data = json.load(f)
    assert saved_data["whisper_model"] == "tiny"


def test_reload(mock_env):
    """Test that reload updates cache from disk."""
    config.get("language")  # initialize cache

    # Modify file directly
    with open(mock_env["settings_file"], "w", encoding="utf-8") as f:
        json.dump({"language": "fr"}, f)

    # Cache should still be old
    assert config.get("language") == "es"

    # After reload, should be new
    config.reload()
    assert config.get("language") == "fr"


def test_resolve_watch_folder_from_config(mock_env):
    """Test resolve_watch_folder uses configured folder if present."""
    config.update({"watch_folder": "/custom/folder"})
    assert config.resolve_watch_folder() == "/custom/folder"


def test_resolve_watch_folder_fallback(mock_env, monkeypatch):
    """Test resolve_watch_folder fallback logic."""
    # Ensure config has no watch_folder
    config.update({"watch_folder": ""})

    # Mock home path to something controlled
    home_dir = mock_env["tmp_path"] / "home"
    monkeypatch.setattr(Path, "home", lambda: home_dir)

    # Case 1: OneDrive/Recordings doesn't exist
    assert config.resolve_watch_folder() == str(mock_env["recordings_dir"])

    # Case 2: OneDrive/Recordings exists
    onedrive_dir = home_dir / "OneDrive" / "Recordings"
    onedrive_dir.mkdir(parents=True)
    assert config.resolve_watch_folder() == str(onedrive_dir)


def test_resolve_cleanup_prompt(mock_env):
    """Test resolve_cleanup_prompt matches title correctly."""
    # Default case
    assert config.resolve_cleanup_prompt("") == "cleanup"
    assert config.resolve_cleanup_prompt("Any Title") == "cleanup"

    # Set rules
    rules = [
        {"match": "gmail", "prompt": "cleanup_formal"},
        {"match": "slack", "prompt": "cleanup_casual"}
    ]
    config.update({"app_prompt_rules": rules})

    # Match cases
    assert config.resolve_cleanup_prompt("Inbox - Gmail") == "cleanup_formal"
    assert config.resolve_cleanup_prompt("Slack - general") == "cleanup_casual"

    # Case insensitive
    assert config.resolve_cleanup_prompt("GMAIL") == "cleanup_formal"


def test_get_prompt(mock_env):
    """Test get_prompt reads from correct directory."""
    # Non-existent prompt
    assert config.get_prompt("nonexistent") == ""

    # Existent prompt
    prompt_file = mock_env["prompts_dir"] / "test_prompt.txt"
    prompt_file.write_text("Hello World", encoding="utf-8")

    assert config.get_prompt("test_prompt") == "Hello World"


def test_new_dictation_reliability_defaults():
    """Test that new dictation reliability config keys have correct defaults.

    Compara contra config._DEFAULTS directamente, no contra config.get()
    (que mergea el settings.json REAL de la maquina): si la maquina de
    deploy tiene un override de dictation_audio_stall_seconds, config.get()
    devolveria ese valor y el test fallaria sin que sea un bug real.
    """
    assert config._DEFAULTS["dictation_backup_mic_name"] == ""
    assert config._DEFAULTS["dictation_audio_stall_seconds"] == 2.5
    assert config._DEFAULTS["dictation_auto_restart_enabled"] is True
