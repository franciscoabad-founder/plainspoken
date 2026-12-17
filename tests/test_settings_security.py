from pydantic import ValidationError
import pytest
from web.api import SettingsUpdate

def test_settings_update_forbids_extra_fields():
    """Verify that SettingsUpdate raises a ValidationError if extra fields like db_path are provided."""
    payload = {
        "watch_folder": "C:\\MyFolder",
        "db_path": "hacked.db",  # This is the malicious/extra field
    }

    with pytest.raises(ValidationError) as excinfo:
        SettingsUpdate.model_validate(payload)

    # Assert that the error specifically complains about the extra field
    assert "db_path" in str(excinfo.value)
    assert "Extra inputs are not permitted" in str(excinfo.value)

def test_settings_update_allows_valid_fields():
    """Verify that valid updates are processed correctly without exceptions."""
    payload = {
        "watch_folder": "C:\\MyFolder",
        "whisper_model": "tiny"
    }

    model = SettingsUpdate.model_validate(payload)
    assert model.watch_folder == "C:\\MyFolder"
    assert model.whisper_model == "tiny"
