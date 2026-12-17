# Export manifest (private source -> Plainspoken)

Plainspoken is exported from a private upstream repository. Every resync follows this list.
Files are taken from the upstream **committed** tree (`git archive HEAD`), never from the working tree.

## Synced (overwritten from upstream, then renamed Flow -> Plainspoken)

- `app/`, `web/`, `tests/`, `prompts/`, `db/` (code only: `db/__init__.py`, `db/models.py`)
- `config.py`, `run.py`, `download_models.py`, `install_autostart.py`
- `transcribe_audio.py`, `transcribe_video.py`
- `run_silent.bat`, `flow_debug.bat`, `icon.ico`
- `requirements.txt`, `requirements-dev.txt`, `.gitattributes`

After copying: whole-word rename `Flow`/`Fulcra` -> `Plainspoken` (never "Wispr Flow"),
and remove absolute personal paths (for example the Python path in `run_silent.bat`).

## Curated public (kept as-is here, never overwritten by the sync)

- `README.md`, `README.es.md`, `site/` (copied by hand from the upstream launch kit)
- `LICENSE`, `CONTRIBUTING.md`, `SECURITY.md`, `DESIGN.md`, `AGENTS.md`, `CLAUDE.md`, `CHANGELOG.md`
- `.github/`, `.gitignore`, `settings.example.json`, `EXPORT_MANIFEST.md`
- `install.ps1`, `uninstall.ps1` (one-command installer; public only)
- `create_shortcut.ps1`, `enable_startup.ps1`, `setup_autostart.ps1` (portable `$PSScriptRoot` paths;
  the upstream versions hardcode an install folder)

## Excluded (never exported)

- `docs/` (internal plans, launch and SaaS notes), `.claude/`, `.agents/`, `.superpowers/`, `.gstack/`
- `settings.json*`, `skills-lock.json`, `HANDOFF.md`, `TODO.md`, `QA_PENDIENTE.md`, `PERFORMANCE.md`,
  internal audit notes, `test_flow_tray.ps1`, `reprocess_meetings.py`
- `db/*.db`, `db/backups/`, `db/dictations_brain_state.json`, `recordings/`, `logs/`, `models/`
- `*.log*`, `*.bak`, `_autostart_backup/`, `_backup_tarea_*.xml`, `__pycache__/`
- Upstream-only tests for unpublished features (`tests/test_brain_sync_dictados.py`)
- Any API key, token or personal data
