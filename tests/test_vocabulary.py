import sys
import os

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pytest
from unittest.mock import patch, MagicMock
from app.vocabulary import apply_vocabulary
from db.models import Vocabulary

@pytest.fixture(autouse=True)
def _fresh_vocab_cache():
    import app.vocabulary as voc
    voc.invalidate_cache()
    yield
    voc.invalidate_cache()


@pytest.fixture
def mock_session():
    # El uso (times_applied) se registra en un thread via _bump_usage: se
    # parchea para verificar QUE entradas se aplicaron sin tocar la DB.
    with patch("app.vocabulary._get_session") as mock_get_session,             patch("app.vocabulary._bump_usage"):
        session = MagicMock()
        mock_get_session.return_value = session
        yield session

def test_apply_vocabulary_no_entries(mock_session):
    # Setup mock query to return empty list
    mock_session.query.return_value.filter.return_value.order_by.return_value.all.return_value = []

    text = "hello world"
    result = apply_vocabulary(text)

    assert result == "hello world"

def test_apply_vocabulary_basic_replacement(mock_session):
    # Setup mock entry
    entry = MagicMock(spec=Vocabulary)
    entry.wrong_text = "teh"
    entry.correct_text = "the"
    entry.entry_type = "replace"
    entry.times_applied = 0

    mock_session.query.return_value.filter.return_value.order_by.return_value.all.return_value = [entry]

    text = "this is teh test"
    result = apply_vocabulary(text)

    assert result == "this is the test"
    import app.vocabulary as voc
    voc._bump_usage.assert_called_once_with([entry.id])

def test_apply_vocabulary_word_boundaries(mock_session):
    # Setup mock entry for "lama" -> "Ollama"
    entry = MagicMock(spec=Vocabulary)
    entry.wrong_text = "lama"
    entry.correct_text = "Ollama"
    entry.entry_type = "replace"
    entry.times_applied = 0

    mock_session.query.return_value.filter.return_value.order_by.return_value.all.return_value = [entry]

    # "lama" should be replaced, but "llama" should not be replaced
    text = "A lama and a llama"
    result = apply_vocabulary(text)

    assert result == "A Ollama and a llama"
    import app.vocabulary as voc
    voc._bump_usage.assert_called_once_with([entry.id])

def test_apply_vocabulary_case_insensitive(mock_session):
    entry = MagicMock(spec=Vocabulary)
    entry.wrong_text = "gema"
    entry.correct_text = "Gemma"
    entry.entry_type = "replace"
    entry.times_applied = 0

    mock_session.query.return_value.filter.return_value.order_by.return_value.all.return_value = [entry]

    text = "Using gema and GEMA"
    result = apply_vocabulary(text)

    assert result == "Using Gemma and Gemma"
    import app.vocabulary as voc
    voc._bump_usage.assert_called_once_with([entry.id])

def test_apply_vocabulary_suppress(mock_session):
    entry = MagicMock(spec=Vocabulary)
    entry.wrong_text = "gracias"
    entry.correct_text = ""
    entry.entry_type = "suppress"
    entry.times_applied = 0

    mock_session.query.return_value.filter.return_value.order_by.return_value.all.return_value = [entry]

    # Should strip "gracias" and clean up punctuation/whitespace
    text = "Todo listo. Gracias."
    result = apply_vocabulary(text)

    assert result == "Todo listo."
    import app.vocabulary as voc
    voc._bump_usage.assert_called_once_with([entry.id])
