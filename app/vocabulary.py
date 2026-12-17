"""
Plainspoken - Vocabulary post-processing service.
Applies user corrections to Whisper output as search-and-replace.
"""

import functools
import re
import threading
import time
from datetime import datetime, timezone

import config
from db.models import init_db, Vocabulary

_Session = None
_hotwords_cache = (0.0, "")

# Cache de las entradas confirmadas que usa apply_vocabulary (se consultaba la
# DB en CADA dictado). TTL 60 s e invalidacion explicita en cada escritura de
# este modulo (invalidate_cache()); quien escriba la tabla por otro lado (la web
# app) debe llamar invalidate_cache() o esperar el TTL.
_VOCAB_TTL = 60.0
_vocab_cache: tuple = (0.0, None)  # (monotonic ts, [(id, wrong, correct, entry_type)])
_vocab_cache_lock = threading.Lock()


def invalidate_cache() -> None:
    """Descarta el cache de entradas y el de hotwords (tras escribir la tabla)."""
    global _vocab_cache, _hotwords_cache
    with _vocab_cache_lock:
        _vocab_cache = (0.0, None)
    _hotwords_cache = (0.0, "")


def _confirmed_entries() -> list:
    """Entradas confirmadas como tuplas planas (id, wrong, correct, type),
    ordenadas por uso. Cacheadas _VOCAB_TTL segundos."""
    global _vocab_cache
    now = time.monotonic()
    with _vocab_cache_lock:
        ts, cached = _vocab_cache
        if cached is not None and now - ts < _VOCAB_TTL:
            return cached
    session = _get_session()
    try:
        rows = session.query(Vocabulary).filter(
            Vocabulary.confirmed.is_(True)
        ).order_by(
            Vocabulary.times_applied.desc()
        ).all()
        entries = [(e.id, e.wrong_text, e.correct_text, e.entry_type) for e in rows]
    finally:
        session.close()
    with _vocab_cache_lock:
        _vocab_cache = (now, entries)
    return entries


def _bump_usage(ids: list) -> None:
    """times_applied += 1 / last_used_at para las entradas aplicadas, en un
    thread aparte: el commit de SQLite no debe estar en el camino critico del
    dictado."""
    ids = [i for i in ids if i is not None]
    if not ids:
        return

    def _run():
        session = None
        try:
            session = _get_session()
            for e in session.query(Vocabulary).filter(Vocabulary.id.in_(ids)).all():
                e.times_applied = (e.times_applied or 0) + 1
                e.last_used_at = datetime.now(timezone.utc)
            session.commit()
        except Exception as e:
            print(f"[Vocab] No se pudo actualizar el uso (no fatal): {e}")
        finally:
            if session is not None:
                session.close()

    threading.Thread(target=_run, daemon=True, name="vocab-usage").start()


def _get_session():
    global _Session
    if _Session is None:
        _Session = init_db(str(config.DB_PATH))
    return _Session()


def clean_suppressed_text(text: str) -> str:
    """Clean up punctuation and whitespace left behind by a suppressed phrase."""
    text = re.sub(r'\s+([.,!?])', r'\1', text)
    text = re.sub(r'([.,!?])\1+', r'\1', text)
    text = re.sub(r'\s{2,}', ' ', text).strip()
    return text
@functools.lru_cache(maxsize=1024)
def _get_vocabulary_pattern(wrong_text: str) -> re.Pattern:
    """Get a compiled, cached regex pattern for a vocabulary word/phrase."""
    return re.compile(rf'\b{re.escape(wrong_text)}\b', re.IGNORECASE)


def apply_vocabulary(text: str) -> str:
    """Apply all vocabulary replacements to text. Case-insensitive, preserves
    capitalization of the correct_text as stored. Unconfirmed entries
    (single-occurrence deletions/corrections) are not applied yet."""
    entries = _confirmed_entries()
    if not entries:
        return text

    suppressed_any = False
    applied = []
    for entry_id, wrong, correct, entry_type in entries:
        pattern = _get_vocabulary_pattern(wrong)
        new_text = pattern.sub(correct, text)
        if new_text != text:
            applied.append(entry_id)
            text = new_text
            if entry_type == "suppress":
                suppressed_any = True

    if suppressed_any:
        # A suppressed phrase leaves a stray leading punctuation mark and
        # doubled whitespace behind (e.g. "Todo listo. ." after removing
        # a trailing "Gracias"). Clean it up without touching text that
        # never had anything suppressed.
        text = clean_suppressed_text(text)

    if applied:
        _bump_usage(applied)
    return text


def get_hotwords(max_terms: int = 50) -> str:
    """Return a comma-separated string of confirmed vocabulary corrections
    to use as faster-whisper `hotwords` (word boosting). Cached for 60s to
    avoid hitting SQLite on every dictation. Never raises."""
    global _hotwords_cache
    now = time.monotonic()
    cached_ts, cached_value = _hotwords_cache
    if now - cached_ts < 60:
        return cached_value

    session = None
    try:
        session = _get_session()
        entries = session.query(Vocabulary).filter(
            Vocabulary.confirmed.is_(True),
            Vocabulary.entry_type != "suppress",
        ).order_by(
            Vocabulary.times_applied.desc()
        ).all()

        seen_lower = set()
        terms = []
        for entry in entries:
            term = (entry.correct_text or "").strip()
            if not term:
                continue
            term_lower = term.lower()
            if term_lower in seen_lower:
                continue
            seen_lower.add(term_lower)
            terms.append(term)
            if len(terms) >= max_terms:
                break

        value = ", ".join(terms)
        _hotwords_cache = (now, value)
        return value
    except Exception:
        return ""
    finally:
        if session is not None:
            session.close()


def get_top_vocab(n: int = 20) -> list[str]:
    """Return top N vocabulary corrections as 'wrong -> correct' strings."""
    session = _get_session()
    try:
        entries = session.query(Vocabulary).order_by(
            Vocabulary.times_applied.desc()
        ).limit(n).all()
        return [f"{e.wrong_text} -> {e.correct_text}" for e in entries]
    finally:
        session.close()


# Words too common to ever auto-suppress from a single deletion, even as an
# unconfirmed candidate - stylistic trims of these are far more likely than
# hallucinations of them.
_SUPPRESS_STOPWORDS = {
    "el", "la", "los", "las", "un", "una", "unos", "unas", "y", "o", "de",
    "que", "en", "a", "es", "si", "no", "the", "a", "and", "or", "of", "to",
}

# Same closing-remark hallucinations whisper_service.py filters at the model
# layer - kept here too (duplicated, not imported) so vocabulary.py doesn't
# pull in faster_whisper/ctranslate2 just for a small constant set.
_KNOWN_HALLUCINATION_STEMS = {
    "gracias", "thank you", "thanks for watching", "suscribete",
    "subtitulos por la comunidad de amara.org", "venti",
}


def _is_suppress_candidate(phrase_clean: str) -> bool:
    """Should a deleted phrase be tracked as a hallucination-suppression
    candidate? Multi-word deletions or known hallucination stems only -
    guards against nuking a single common word the user just trimmed."""
    if not phrase_clean:
        return False
    if phrase_clean in _KNOWN_HALLUCINATION_STEMS:
        return True
    words = phrase_clean.split()
    if len(words) < 2:
        return False
    return not all(w in _SUPPRESS_STOPWORDS for w in words)


def learn_from_edit(original: str, edited: str, dictation_id: int | None = None):
    """Compare original vs edited text and create vocabulary entries for
    corrections (replace) and candidate hallucination suppressions (delete)."""
    import difflib
    from db.models import CorrectionLog

    session = _get_session()
    try:
        log = CorrectionLog(
            dictation_id=dictation_id,
            original_text=original,
            edited_text=edited,
        )
        session.add(log)

        orig_words = original.split()
        edit_words = edited.split()

        sm = difflib.SequenceMatcher(None, orig_words, edit_words, autojunk=False)
        opcodes = sm.get_opcodes()

        replace_candidates = []
        delete_candidates = []

        for tag, i1, i2, j1, j2 in opcodes:
            if tag == 'replace':
                orig_phrase = ' '.join(orig_words[i1:i2])
                edit_phrase = ' '.join(edit_words[j1:j2])

                orig_clean = re.sub(r'[^\w\s]', '', orig_phrase).strip().lower()
                edit_clean = re.sub(r'[^\w\s]', '', edit_phrase).strip()

                if not orig_clean or not edit_clean:
                    continue
                if orig_clean == edit_clean.lower():
                    continue
                if len(orig_clean) < 2:
                    continue

                replace_candidates.append((orig_clean, edit_phrase))

            elif tag == 'delete':
                orig_phrase = ' '.join(orig_words[i1:i2])
                orig_clean = re.sub(r'[^\w\s]', '', orig_phrase).strip().lower()

                if not _is_suppress_candidate(orig_clean):
                    continue

                delete_candidates.append(orig_clean)

        from sqlalchemy import func

        # Bulk fetch existing replace entries
        existing_replaces = {}
        repl_keys = [c[0] for c in replace_candidates]
        # Chunk queries to 500 max to avoid hitting sqlite host parameter limits on massive edits
        chunk_size = 500
        for i in range(0, len(repl_keys), chunk_size):
            chunk = repl_keys[i:i + chunk_size]
            if chunk:
                entries = session.query(Vocabulary).filter(
                    func.lower(Vocabulary.wrong_text).in_(chunk),
                    Vocabulary.entry_type == "replace"
                ).all()
                for entry in entries:
                    existing_replaces[entry.wrong_text.lower()] = entry

        # Bulk fetch existing suppress entries
        existing_deletes = {}
        del_keys = delete_candidates
        for i in range(0, len(del_keys), chunk_size):
            chunk = del_keys[i:i + chunk_size]
            if chunk:
                entries = session.query(Vocabulary).filter(
                    func.lower(Vocabulary.wrong_text).in_(chunk),
                    Vocabulary.entry_type == "suppress"
                ).all()
                for entry in entries:
                    existing_deletes[entry.wrong_text.lower()] = entry

        # Process replace candidates. Una sola edicion del Inbox NO crea un
        # reemplazo global automatico (caso real: un nombre propio corregido a otro quedo
        # permanente): la primera vez se guarda SIN confirmar (no se aplica) y
        # recien al verse la misma correccion por segunda vez (en otra edicion)
        # pasa a confirmada. Las entradas ya confirmadas (manuales, por voz,
        # previas) conservan el comportamiento de siempre.
        def _norm(x: str) -> str:
            return re.sub(r'[^\w\s]', '', x or '').strip().lower()

        seen_now = set()
        for orig_clean, edit_phrase in replace_candidates:
            if orig_clean in seen_now:
                continue  # la misma frase dos veces en UNA edicion cuenta una
            seen_now.add(orig_clean)
            existing = existing_replaces.get(orig_clean)
            if existing:
                if existing.protected:
                    continue
                if existing.confirmed:
                    existing.times_applied = (existing.times_applied or 0) + 1
                    existing.correct_text = edit_phrase
                elif _norm(existing.correct_text) == _norm(edit_phrase):
                    existing.times_applied = (existing.times_applied or 0) + 1
                    existing.correct_text = edit_phrase
                    existing.confirmed = True  # misma correccion vista 2 veces
                else:
                    existing.correct_text = edit_phrase  # otra correccion: reinicia
                    existing.times_applied = 1
                existing.last_used_at = datetime.now(timezone.utc)
            else:
                entry = Vocabulary(
                    wrong_text=orig_clean,
                    correct_text=edit_phrase,
                    source="auto",
                    entry_type="replace",
                    confirmed=False,
                    times_applied=1,
                )
                session.add(entry)
                existing_replaces[orig_clean] = entry

        # Process delete candidates
        for orig_clean in delete_candidates:
            existing = existing_deletes.get(orig_clean)
            if existing:
                if existing.protected:
                    continue
                existing.times_applied = (existing.times_applied or 0) + 1
                existing.last_used_at = datetime.now(timezone.utc)
                # Two independent deletions of the same phrase: confirm it.
                if existing.times_applied >= 2:
                    existing.confirmed = True
            else:
                entry = Vocabulary(
                    wrong_text=orig_clean,
                    correct_text="",
                    source="auto_suppress",
                    entry_type="suppress",
                    confirmed=False,
                    times_applied=1,
                )
                session.add(entry)
                existing_deletes[orig_clean] = entry

        session.commit()
        invalidate_cache()
    finally:
        session.close()


def seed_vocabulary():
    """Pre-populate vocabulary with known corrections. Idempotent."""
    seeds = [
        ("plainspoken", "Plainspoken"),
        ("whispering", "Whispering"),
        ("gema", "Gemma"),
        ("lama", "Ollama"), ("olama", "Ollama"),
        ("cuda", "CUDA"),
        ("GPU", "GPU"),
    ]

    session = _get_session()
    try:
        seed_wrongs = [s[0] for s in seeds]
        existing_entries = session.query(Vocabulary).filter(
            Vocabulary.wrong_text.in_(seed_wrongs)
        ).all()

        existing_set = {(e.wrong_text, e.correct_text) for e in existing_entries}

        for wrong, correct in seeds:
            if (wrong, correct) not in existing_set:
                entry = Vocabulary(
                    wrong_text=wrong,
                    correct_text=correct,
                    source="manual",
                    protected=True,
                    times_applied=0,
                )
                session.add(entry)
        session.commit()
        invalidate_cache()
    finally:
        session.close()


def add_vocabulary_pair(wrong_text: str, correct_text: str, source: str = "voice") -> tuple[bool, str]:
    """Add or update a vocabulary correction. Clears caches and returns (success, message)."""
    global _hotwords_cache
    wrong_clean = (wrong_text or "").strip()
    correct_clean = (correct_text or "").strip()
    if not wrong_clean or not correct_clean:
        return False, "Texto vacio"

    session = _get_session()
    try:
        from sqlalchemy import func
        existing = session.query(Vocabulary).filter(
            func.lower(Vocabulary.wrong_text) == wrong_clean.lower()
        ).first()

        if existing:
            if existing.protected:
                return False, f"'{wrong_clean}' es una entrada protegida"
            existing.correct_text = correct_clean
            existing.times_applied = (existing.times_applied or 0) + 1
            existing.last_used_at = datetime.now(timezone.utc)
            existing.confirmed = True
        else:
            entry = Vocabulary(
                wrong_text=wrong_clean,
                correct_text=correct_clean,
                source=source,
                entry_type="replace",
                confirmed=True,
                times_applied=1,
            )
            session.add(entry)

        session.commit()
        _get_vocabulary_pattern.cache_clear()
        invalidate_cache()
        return True, f"'{wrong_clean}' -> '{correct_clean}'"
    except Exception as e:
        session.rollback()
        return False, str(e)
    finally:
        session.close()

