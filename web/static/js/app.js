// Plainspoken - Frontend JS

const API = '';
const INBOX_PAGE_SIZE = 50;
let currentSection = 'home';
let currentNoteId = null;
let saveTimer = null;
let recordingMeetingId = null;
let recTimerInterval = null;
let recStartTime = null;
let inboxOffset = 0;
let inboxTotal = 0;

// ─── Navigation ──────────────────────────────────────────────
function showSection(name) {
    currentSection = name;
    document.querySelectorAll('main > section').forEach(s => s.classList.add('hidden'));
    document.getElementById(`section-${name}`).classList.remove('hidden');
    // El estado activo lo pinta .ps-nav-item.is-active (tokens/components.css).
    document.querySelectorAll('.nav-btn').forEach(b => b.classList.remove('is-active'));
    const btn = document.getElementById(`nav-${name}`);
    if (btn) btn.classList.add('is-active');
    if (name === 'home') loadHome();
    else if (name === 'interviews') loadInterviews();
    else if (name === 'inbox') loadInbox();
    else if (name === 'meetings') loadMeetings();
    else if (name === 'notes') loadNotes();
    else if (name === 'vocab') loadVocab();
    else if (name === 'prompts') loadPrompts();
    else if (name === 'settings') loadSettings();
}

// ─── Home ────────────────────────────────────────────────────
async function loadHome() {
    let data;
    try {
        const res = await fetch(`${API}/api/home`);
        if (!res.ok) throw new Error(`status ${res.status}`);
        data = await res.json();
    } catch (e) {
        const list = document.getElementById('home-activity-list');
        document.getElementById('home-activity-empty').classList.add('hidden');
        list.innerHTML = '<p class="text-xs text-[var(--danger)] px-4 py-3">No se pudo cargar el Home.</p>';
        return;
    }

    document.getElementById('home-stat-words').textContent = data.stats.words_dictated_week.toLocaleString();
    document.getElementById('home-stat-minutes').textContent = data.stats.meeting_minutes_week.toLocaleString();
    document.getElementById('home-stat-streak').textContent = data.stats.day_streak;

    const list = document.getElementById('home-activity-list');
    const empty = document.getElementById('home-activity-empty');

    if (data.activity.length === 0) {
        list.innerHTML = '';
        empty.classList.remove('hidden');
        return;
    }
    empty.classList.add('hidden');

    list.innerHTML = data.activity.map(item => {
        const icon = item.type === 'meeting' ? 'fa-users' : 'fa-microphone';
        const onclick = item.type === 'meeting'
            ? `showSection('meetings'); openMeeting(${item.id})`
            : `showSection('inbox')`;
        const time = fmtDate(item.timestamp);
        return `
            <div onclick="${onclick}" class="flex items-center gap-3 px-4 py-3 cursor-pointer hover:bg-[var(--surface-sunken)] transition">
                <div class="w-8 h-8 flex items-center justify-center rounded-[var(--radius-sm)] bg-[var(--surface-sunken)] text-[var(--text-tertiary)] shrink-0">
                    <i class="fas ${icon} text-xs"></i>
                </div>
                <p class="flex-1 text-sm text-[var(--text-primary)] truncate">${esc(item.preview)}</p>
                <span class="text-xs shrink-0" style="font-family:var(--font-mono); color:var(--text-tertiary)">${time}</span>
            </div>
        `;
    }).join('');
}

// ─── Inbox ───────────────────────────────────────────────────
async function loadInbox(append = false) {
    fetch(`${API}/api/dictation/stats`).then(r => r.json()).then(s => {
        document.getElementById('stat-dictations').textContent = s.total_dictations;
        document.getElementById('stat-words').textContent = s.total_words.toLocaleString();
        document.getElementById('stat-minutes').textContent = s.total_minutes;
    }).catch(() => {});

    if (!append) inboxOffset = 0;

    const q = document.getElementById('inbox-search')?.value || '';
    const res = await fetch(`${API}/api/dictation/inbox?q=${encodeURIComponent(q)}&limit=${INBOX_PAGE_SIZE}&offset=${inboxOffset}`);
    const data = await res.json();
    const items = data.items;
    inboxTotal = data.total;

    const list = document.getElementById('inbox-list');
    const empty = document.getElementById('inbox-empty');
    const count = document.getElementById('inbox-count');

    if (!append && items.length === 0) {
        list.innerHTML = '';
        empty.classList.remove('hidden');
        count.classList.add('hidden');
        return;
    }

    empty.classList.add('hidden');
    count.textContent = inboxTotal;
    count.classList.remove('hidden');

    const html = items.map(d => {
        const pasteIcon = d.was_pasted
            ? `<span class="text-[var(--accent)] text-xs mt-0.5 flex-shrink-0" title="Pegado en: ${esc(d.app_target || '?')}"><i class="fas fa-paste"></i></span>`
            : `<span class="text-[var(--ink-4)] text-xs mt-0.5 flex-shrink-0" title="No pegado"><i class="fas fa-inbox"></i></span>`;
        const meta = [fmtDate(d.created_at)];
        if (d.word_count) meta.push(`${d.word_count} palabras`);
        if (d.duration_seconds) meta.push(`${d.duration_seconds.toFixed(1)}s`);
        if (d.app_target) meta.push(d.app_target.substring(0, 30));

        return `
        <div class="bg-[var(--surface-card)] rounded-[var(--radius-lg)] p-4 border border-[var(--border)] hover:border-[var(--border-strong)] transition ds-fade-in group" id="dictation-${d.id}">
            <div class="flex items-start justify-between gap-3">
                <div class="flex items-start gap-2.5 flex-1 min-w-0">
                    <div>${pasteIcon}</div>
                    <div class="flex-1 min-w-0">
                        <p class="text-sm text-[var(--text-secondary)] line-clamp-3 cursor-pointer hover:text-[var(--text-primary)] transition leading-relaxed"
                           onclick="startEditDictation(${d.id})"
                           id="dtext-${d.id}">${esc(d.text)}</p>
                        <textarea class="hidden ps-textarea resize-y mt-1"
                           id="dedit-${d.id}" rows="3"
                           onkeydown="if(event.key==='Enter'&&!event.shiftKey){event.preventDefault();saveEditDictation(${d.id})}"
                           onblur="saveEditDictation(${d.id})">${esc(d.text)}</textarea>
                        <p class="text-xs text-[var(--text-tertiary)] mt-1.5">${meta.join(' · ')}</p>
                    </div>
                </div>
                <div class="flex gap-1 opacity-0 group-hover:opacity-100 transition flex-shrink-0">
                    <button onclick="copyDictation(${d.id})" class="p-1.5 text-[var(--text-tertiary)] hover:text-[var(--text-secondary)] text-xs" title="Copiar">
                        <i class="fas fa-copy"></i>
                    </button>
                    <button onclick="dictationToNote(${d.id})" class="p-1.5 text-[var(--text-tertiary)] hover:text-[var(--accent)] text-xs" title="Enviar a notas">
                        <i class="fas fa-sticky-note"></i>
                    </button>
                    <button onclick="deleteDictation(${d.id})" class="p-1.5 text-[var(--text-tertiary)] hover:text-[var(--danger)] text-xs" title="Borrar">
                        <i class="fas fa-trash"></i>
                    </button>
                </div>
            </div>
        </div>`;
    }).join('');

    const oldBtn = document.getElementById('inbox-load-more');
    if (oldBtn) oldBtn.remove();

    if (append) {
        list.insertAdjacentHTML('beforeend', html);
    } else {
        list.innerHTML = html;
    }

    inboxOffset += items.length;

    if (inboxOffset < inboxTotal) {
        const remaining = inboxTotal - inboxOffset;
        list.insertAdjacentHTML('beforeend', `
            <button id="inbox-load-more" onclick="loadInbox(true)"
                class="w-full py-3 text-sm text-[var(--text-tertiary)] hover:text-[var(--text-secondary)] hover:bg-[var(--surface-card)] rounded-[var(--radius-lg)] transition mt-2 border border-transparent hover:border-[var(--border)]">
                Cargar mas (${remaining} restantes)
            </button>
        `);
    }
}

function copyDictation(id) {
    const el = document.getElementById(`dtext-${id}`);
    if (el) navigator.clipboard.writeText(el.textContent);
}

async function deleteDictation(id) {
    const preview = (document.getElementById(`dtext-${id}`)?.textContent || '').trim().slice(0, 80);
    const ok = await confirmDialog(
        preview ? `Borrar este dictado?\n\n"${preview}${preview.length >= 80 ? '...' : ''}"`
                : 'Borrar este dictado?');
    if (!ok) return;
    await fetch(`${API}/api/dictation/${id}`, { method: 'DELETE' });
    loadInbox();
}

async function dictationToNote(id) {
    await fetch(`${API}/api/dictation/${id}/to-note`, { method: 'POST' });
    loadInbox();
}

function copyText(text) {
    navigator.clipboard.writeText(text);
}

// ─── Meetings ────────────────────────────────────────────────
// Poll de la lista mientras haya alguna reunion procesandose. Sin esto el
// badge "Procesando..." y el titulo "Grabando..." quedaban congelados para
// siempre: el backend terminaba la minuta y la mandaba al brain, pero la
// pantalla seguia mostrando el estado viejo hasta que el usuario recargaba a
// mano, y parecia que la reunion se habia colgado.
let meetingsPollTimer = null;

function scheduleMeetingsPoll(items) {
    const pending = items.some(m => m.status === 'processing' || m.status === 'recording');
    clearTimeout(meetingsPollTimer);
    meetingsPollTimer = null;
    if (!pending) return;
    // Solo mientras la seccion este a la vista: no tiene sentido pegarle al
    // backend cada 5s si el usuario esta en otra pantalla.
    meetingsPollTimer = setTimeout(() => {
        if (currentSection === 'meetings') loadMeetings();
    }, 5000);
}

async function loadMeetings() {
    const res = await fetch(`${API}/api/meetings`);
    const items = await res.json();

    const list = document.getElementById('meetings-list');
    const empty = document.getElementById('meetings-empty');

    scheduleMeetingsPoll(items);

    if (items.length === 0) {
        list.innerHTML = '';
        empty.classList.remove('hidden');
        return;
    }
    empty.classList.add('hidden');

    list.innerHTML = items.map(m => {
        const brainBadge = m.has_summary
            ? (m.synced_to_brain
                ? '<span class="ps-badge ps-badge-accent"><i class="fas fa-brain"></i>En el Brain</span>'
                : '<span class="ps-badge ps-badge-neutral"><i class="fas fa-clock"></i>Pendiente</span>')
            : '';
        const showStopReason = m.stop_reason && (m.status === 'error' || m.stop_reason !== 'manual');
        return `
        <div class="ps-row ds-fade-in group -mx-3"
             onclick="openMeeting(${m.id})">
            <div class="flex-1 min-w-0">
                <div class="flex items-center gap-2 flex-wrap">
                    <span class="text-sm font-medium text-[var(--text-primary)]">${esc(m.title || 'Sin titulo')}</span>
                    ${m.status === 'processing' ? '<span class="ps-badge ps-badge-warning">Procesando...</span>' : ''}
                    ${m.status === 'recording' ? '<span class="ps-badge ps-badge-live ds-rec-pulse">Grabando</span>' : ''}
                    ${m.status === 'error' ? '<span class="ps-badge ps-badge-danger">Error</span>' : ''}
                    ${m.has_notes ? '<span class="ps-badge ps-badge-neutral" title="Tiene notas tuyas"><i class="fas fa-pen-to-square"></i>Notas</span>' : ''}
                    ${showStopReason ? stopReasonBadge(m.stop_reason) : ''}
                    ${brainBadge}
                </div>
                <div class="flex items-center gap-3 mt-0.5 text-xs text-[var(--text-tertiary)]">
                    <span>${fmtDate(m.created_at)}</span>
                    ${m.duration_seconds ? `<span>${fmtDuration(m.duration_seconds)}</span>` : ''}
                    <span>${m.source}</span>
                </div>
            </div>
            <div class="flex gap-1 opacity-0 group-hover:opacity-100 transition flex-shrink-0">
                <button data-title="${esc(m.title || '')}" onclick="event.stopPropagation(); deleteMeeting(${Number(m.id)}, this.dataset.title)"
                        class="p-1.5 text-[var(--text-tertiary)] hover:text-[var(--danger)] text-xs" title="Borrar reunion">
                    <i class="fas fa-trash"></i>
                </button>
            </div>
        </div>`;
    }).join('');
}

async function openMeeting(id) {
    const res = await fetch(`${API}/api/meetings/${id}`);
    const m = await res.json();

    const content = document.getElementById('meeting-detail-content');

    content.innerHTML = `
        <div class="sticky top-0 bg-[var(--surface-app)] pt-4 pb-4 z-10 mb-6 flex items-center border-b border-[var(--border)] -mt-10 mx-[-40px] px-[40px]">
            <button onclick="closeMeetingDetail()" class="text-[var(--text-tertiary)] hover:text-[var(--text-primary)] text-sm flex items-center gap-1.5 transition font-medium">
                <i class="fas fa-arrow-left text-xs"></i> Volver a Reuniones
            </button>
            <button onclick="openMeetingWindow(${m.id})" class="ml-auto text-[var(--text-tertiary)] hover:text-[var(--text-primary)] text-sm flex items-center gap-1.5 transition">
                <i class="fas fa-up-right-from-square text-xs"></i> Abrir en ventana
            </button>
        </div>

        <input type="text" value="${esc(m.title || '')}" id="meeting-title-input"
            class="bg-transparent text-[var(--text-primary)] text-2xl font-semibold focus:outline-none border-b-2 border-transparent focus:border-[var(--accent)] w-full mb-3 leading-tight mt-2"
            onchange="updateMeetingTitle(${m.id}, this.value)">
        <div class="flex items-center gap-3 mb-8 text-xs text-[var(--text-tertiary)] flex-wrap">
            <span>${fmtDate(m.created_at)}</span>
            ${m.duration_seconds ? `<span>${fmtDuration(m.duration_seconds)}</span>` : ''}
            <span>${m.source}</span>
            ${m.synced_to_brain
                ? '<span class="ps-badge ps-badge-accent"><i class="fas fa-brain"></i>En el Brain</span>'
                : (m.summary ? '<span class="ps-badge ps-badge-neutral"><i class="fas fa-clock"></i>Pendiente</span>' : '')}
            ${m.stop_reason ? stopReasonBadge(m.stop_reason) : ''}
        </div>

        ${m.focus ? `<div class="mb-6 p-3 bg-[var(--accent-soft)] border border-[var(--accent-soft-strong)] rounded-[var(--radius-md)] text-sm text-[var(--accent-ink)]">
            <span class="font-semibold text-[var(--accent-ink)] text-xs uppercase tracking-wider mr-2">Propósito:</span>${esc(m.focus)}
        </div>` : ''}

        <div class="mb-8">
            <div class="flex items-center justify-between mb-3">
                <h3 class="text-xs font-semibold text-[var(--text-tertiary)] uppercase tracking-wider">Mis notas</h3>
                <span id="notes-save-state" class="text-xs text-[var(--text-tertiary)]"></span>
            </div>
            <textarea id="meeting-notes" rows="5" placeholder="Notas tomadas durante la reunion. Se usan como esqueleto al generar la minuta."
                class="ps-textarea resize-y leading-relaxed"
                oninput="autoSaveMeetingNotes(${m.id})">${esc(m.live_notes || '')}</textarea>
        </div>

        ${m.summary ? `
            <div class="mb-8">
                <div class="flex items-center justify-between mb-4 gap-3 flex-wrap">
                    <h3 class="text-xs font-semibold text-[var(--text-tertiary)] uppercase tracking-wider">Minuta</h3>
                    <div class="flex items-center gap-2">
                        <select id="meeting-template" class="ps-select text-xs" style="width:auto"></select>
                        <button onclick="regenerateSummary(${m.id})" class="text-xs text-[var(--text-tertiary)] hover:text-[var(--accent)] transition" id="regen-btn">
                            <i class="fas fa-sync-alt mr-1"></i>Regenerar
                        </button>
                    </div>
                </div>
                <div class="markdown-body text-[var(--text-secondary)] leading-relaxed" id="meeting-summary">
                    ${renderMarkdown(m.summary)}
                </div>
            </div>
        ` : `
            <div class="mb-8 py-10 text-center border border-dashed border-[var(--border-strong)] rounded-[var(--radius-lg)]">
                <p class="text-sm text-[var(--text-tertiary)] mb-3">No hay minuta todavia</p>
                <div class="flex items-center justify-center gap-2">
                    <select id="meeting-template" class="ps-select text-xs" style="width:auto"></select>
                    <button onclick="regenerateSummary(${m.id})" class="ps-btn ps-btn-primary" id="regen-btn">
                        <i class="fas fa-magic mr-1"></i> Generar minuta
                    </button>
                </div>
            </div>
        `}

        ${m.can_retry_transcription ? `
            <div class="mb-6 p-4 rounded-[var(--radius-md)] border border-[var(--border-strong)] flex items-center gap-3 flex-wrap">
                <span class="text-sm text-[var(--text-secondary)] flex-1">La transcripcion completa fallo, pero el audio esta guardado.${m.live_transcript ? ' Abajo se muestra la transcripcion en vivo.' : ''}</span>
                <button onclick="retryTranscription(${m.id})" class="ps-btn ps-btn-primary" id="retry-btn">
                    <i class="fas fa-rotate-right mr-1"></i> Reintentar transcripcion
                </button>
            </div>
        ` : ''}

        ${(m.transcript || m.live_transcript) ? `
            <details class="group mt-4" ${m.transcript ? '' : 'open'}>
                <summary class="text-xs font-semibold text-[var(--text-tertiary)] uppercase tracking-wider cursor-pointer hover:text-[var(--text-secondary)] transition select-none flex items-center gap-1.5">
                    <i class="fas fa-chevron-right text-xs group-open:rotate-90 transition-transform inline-block"></i>
                    ${m.transcript ? 'Ver transcripcion' : 'Ver transcripcion en vivo'}
                    <button type="button" onclick="event.preventDefault(); event.stopPropagation(); copyMeetingTranscript()" class="ml-auto normal-case tracking-normal font-normal text-[var(--text-tertiary)] hover:text-[var(--accent)] transition" title="Copiar transcripcion">
                        <i class="fas fa-copy mr-1"></i>Copiar
                    </button>
                </summary>
                <div id="meeting-transcript-text" class="mt-3 text-sm text-[var(--text-tertiary)] whitespace-pre-wrap leading-relaxed bg-[var(--surface-sunken)] rounded-[var(--radius-lg)] p-5 border border-[var(--border)] max-h-72 overflow-y-auto">${esc(m.transcript || m.live_transcript)}</div>
            </details>
        ` : ''}
    `;

    loadTemplateOptions('meeting-template', m.template);

    document.getElementById('meetings-list-view').classList.add('hidden');
    document.getElementById('meeting-detail').classList.remove('hidden');
}

async function copyMeetingTranscript() {
    const el = document.getElementById('meeting-transcript-text');
    if (!el) return;
    try {
        await navigator.clipboard.writeText(el.textContent);
        showToast('Transcripcion copiada', 'ok');
    } catch (e) {
        // Fallback: algunos WebView2 bloquean navigator.clipboard sin foco.
        const ta = document.createElement('textarea');
        ta.value = el.textContent;
        document.body.appendChild(ta);
        ta.select();
        document.execCommand('copy');
        ta.remove();
        showToast('Transcripcion copiada', 'ok');
    }
}

async function retryTranscription(id) {
    const btn = document.getElementById('retry-btn');
    if (btn) { btn.disabled = true; btn.innerHTML = '<i class="fas fa-spinner fa-spin mr-1"></i> Transcribiendo...'; }
    const res = await fetch(`${API}/api/meetings/${id}/retry-transcription`, { method: 'POST' });
    if (!res.ok) {
        let detail = '';
        try { detail = (await res.json()).detail || ''; } catch (e) { /* sin body */ }
        showToast(`No se pudo reintentar: ${detail || res.status}`, 'error');
        if (btn) { btn.disabled = false; btn.innerHTML = '<i class="fas fa-rotate-right mr-1"></i> Reintentar transcripcion'; }
        return;
    }
    showToast('Reintentando la transcripcion. Puede tardar unos minutos.', 'ok');
    closeMeetingDetail();
    loadMeetings();
}

let meetingNotesTimer = null;

function autoSaveMeetingNotes(id) {
    const state = document.getElementById('notes-save-state');
    state.textContent = 'Escribiendo...';
    clearTimeout(meetingNotesTimer);
    meetingNotesTimer = setTimeout(async () => {
        const live_notes = document.getElementById('meeting-notes').value;
        try {
            const res = await fetch(`${API}/api/meetings/${id}/notes`, {
                method: 'PUT',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ live_notes }),
            });
            // fetch() no tira ante 404/500, resuelve igual: sin chequear res.ok
            // el usuario ve "Guardado" mientras el backend rechaza cada PUT.
            state.textContent = res.ok
                ? 'Guardado'
                : `SIN GUARDAR (error ${res.status})`;
        } catch (e) {
            state.textContent = 'Sin guardar';
        }
    }, 600);
}

function closeMeetingDetail() {
    document.getElementById('meeting-detail').classList.add('hidden');
    document.getElementById('meetings-list-view').classList.remove('hidden');
    loadMeetings();
}

async function updateMeetingTitle(id, title) {
    await fetch(`${API}/api/meetings/${id}`, {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ title }),
    });
}

async function regenerateSummary(id) {
    const btn = document.getElementById('regen-btn');
    btn.innerHTML = '<i class="fas fa-spinner fa-spin mr-1"></i>Generando...';
    btn.disabled = true;
    // Vaciar el debounce de notas antes de regenerar: la minuta las usa.
    clearTimeout(meetingNotesTimer);
    const notesEl = document.getElementById('meeting-notes');
    if (notesEl) {
        await fetch(`${API}/api/meetings/${id}/notes`, {
            method: 'PUT',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ live_notes: notesEl.value }),
        });
    }
    const tplEl = document.getElementById('meeting-template');
    const res = await fetch(`${API}/api/meetings/${id}/regenerate-summary`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ template: tplEl ? (tplEl.value || null) : null }),
    });
    if (!res.ok) {
        const err = await res.json().catch(() => ({}));
        showToast(err.detail || 'No se pudo generar la minuta.', 'error');
    }
    openMeeting(id);
}

async function deleteMeeting(id, title) {
    // Sin deshacer ni papelera: una reunion se lleva transcripcion, minuta y
    // las notas escritas a mano. El boton vive en hover justo al lado de la
    // fila clickeable, asi que un roce no puede borrar una hora de trabajo.
    const ok = await confirmDialog(
        `Borrar "${title || 'esta reunion'}"?\n\nSe pierden la transcripcion, la minuta y tus notas. No se puede deshacer.`);
    if (!ok) return;
    await fetch(`${API}/api/meetings/${id}`, { method: 'DELETE' });
    loadMeetings();
}

async function toggleRecording() {
    if (recordingMeetingId) {
        await fetch(`${API}/api/meetings/stop-recording/${recordingMeetingId}`, { method: 'POST' });
        recordingMeetingId = null;
        clearInterval(recTimerInterval);
        document.getElementById('recording-banner').classList.add('hidden');
        document.getElementById('rec-btn').innerHTML = '<i class="fas fa-circle mr-1 text-[var(--rec)] text-xs"></i> Nueva reunion';
        document.title = 'Plainspoken';
        setTimeout(loadMeetings, 2000);
    } else {
        openRecordingSetup();
    }
}

async function openRecordingSetup() {
    const modal = document.getElementById('recording-setup-modal');
    const errEl = document.getElementById('rec-setup-error');
    errEl.classList.add('hidden');
    modal.classList.remove('hidden');

    const res = await fetch(`${API}/api/meetings/recording-options`);
    const opts = await res.json();

    const micCb = document.getElementById('rec-use-mic');
    const sysCb = document.getElementById('rec-use-system');
    micCb.checked = opts.mic_available;
    micCb.disabled = !opts.mic_available;
    sysCb.checked = opts.loopback_available;
    sysCb.disabled = !opts.loopback_available;

    const micSel = document.getElementById('rec-mic-select');
    const sysSel = document.getElementById('rec-system-select');
    const mics = opts.mics || [];
    const speakers = opts.speakers || [];

    micSel.innerHTML = ['<option value="">Default del sistema</option>']
        .concat(mics.map(m => `<option value="${esc(m.name)}">${esc(m.name)}${m.is_default ? ' (default)' : ''}</option>`))
        .join('');
    micSel.value = (opts.last_mic_device && mics.some(m => m.name === opts.last_mic_device))
        ? opts.last_mic_device : '';
    micSel.disabled = !micCb.checked;

    sysSel.innerHTML = ['<option value="">Default del sistema</option>']
        .concat(speakers.map(s => `<option value="${esc(s.id)}">${esc(s.name)}${s.is_default ? ' (default)' : ''}</option>`))
        .join('');
    sysSel.value = (opts.last_system_device && speakers.some(s => s.id === opts.last_system_device))
        ? opts.last_system_device : '';
    sysSel.disabled = !sysCb.checked;

    document.getElementById('rec-mic-label').value = opts.default_mic_label || 'Yo';
    document.getElementById('rec-system-label').value = opts.default_system_label || 'them';
    document.getElementById('rec-max-hours').value = opts.default_max_duration_seconds
        ? (opts.default_max_duration_seconds / 3600)
        : '';

    await loadTemplateOptions('rec-template');
}

// Plantillas de minuta (prompts/minuta*.txt). Se cachean: son archivos en disco
// que no cambian dentro de una sesion salvo que el usuario los edite.
let _templateCache = null;

async function loadTemplateOptions(selectId, selected) {
    const sel = document.getElementById(selectId);
    if (!sel) return;
    if (!_templateCache) {
        try {
            const res = await fetch(`${API}/api/meetings/templates`);
            _templateCache = (await res.json()).templates || [];
        } catch (e) {
            _templateCache = [];
        }
    }
    sel.innerHTML = _templateCache
        .map(t => `<option value="${esc(t.name)}">${esc(t.label)}</option>`).join('');
    if (selected) sel.value = selected;
}

function closeRecordingSetup() {
    document.getElementById('recording-setup-modal').classList.add('hidden');
}

async function confirmStartRecording() {
    const useMic = document.getElementById('rec-use-mic').checked;
    const useSystem = document.getElementById('rec-use-system').checked;
    const errEl = document.getElementById('rec-setup-error');
    if (!useMic && !useSystem) {
        errEl.textContent = 'Activa al menos un canal.';
        errEl.classList.remove('hidden');
        return;
    }

    const hoursRaw = document.getElementById('rec-max-hours').value.trim();
    const maxDuration = hoursRaw ? Math.round(parseFloat(hoursRaw) * 3600) : null;

    const micDeviceName = document.getElementById('rec-mic-select').value || null;
    const systemDeviceId = document.getElementById('rec-system-select').value || null;

    const payload = {
        use_mic: useMic,
        use_system: useSystem,
        mic_label: document.getElementById('rec-mic-label').value.trim() || null,
        system_label: document.getElementById('rec-system-label').value.trim() || null,
        max_duration_seconds: maxDuration,
        mic_device_name: micDeviceName,
        system_device_id: systemDeviceId,
        focus: document.getElementById('rec-focus').value.trim() || null,
        template: document.getElementById('rec-template').value || null,
    };

    const res = await fetch(`${API}/api/meetings/start-recording`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload),
    });
    if (!res.ok) {
        const err = await res.json().catch(() => ({}));
        errEl.textContent = err.detail || 'No se pudo iniciar la grabacion.';
        errEl.classList.remove('hidden');
        return;
    }

    const data = await res.json();

    const labelParts = [];
    if (data.channels === 'both' || data.channels === 'mic') labelParts.push(data.mic_label);
    if (data.channels === 'both' || data.channels === 'system') labelParts.push(data.system_label);

    closeRecordingSetup();
    beginRecordingUI(data.meeting_id, 0, labelParts.join(' + '));

    if (document.getElementById('rec-open-window').checked) {
        openMeetingWindow(data.meeting_id);
    }
}

// Ventana aparte para tomar notas durante la reunion (estilo Granola).
// Dentro de la app de escritorio la abre el backend como ventana nativa de
// pywebview; desde un navegador (o el celular via Tailscale) no hay GUI que
// abrir, y ahi si cae a window.open.
async function openMeetingWindow(meetingId) {
    if (!meetingId) return;
    try {
        const res = await fetch(`${API}/api/meetings/${meetingId}/open-window`, { method: 'POST' });
        if (res.ok && (await res.json()).opened) return;
    } catch (e) { /* backend caido: intentar igual por el navegador */ }

    const w = window.open(
        `${API}/meeting-window?id=${meetingId}`,
        `flow-meeting-${meetingId}`,
        'width=880,height=820,menubar=no,toolbar=no,location=no,status=no',
    );
    if (w) w.focus();
    else showToast('El navegador bloqueo la ventana de notas. Permite popups para localhost:5000.', 'error');
}

// ─── Pausa de la reunion (break) ─────────────────────────────
let recPaused = false;
let recPausedElapsed = 0;

function applyPausedState(paused) {
    if (paused && !recPaused) {
        recPausedElapsed = Math.floor((Date.now() - recStartTime) / 1000);
    }
    recPaused = paused;
    const btn = document.getElementById('rec-pause-btn');
    const label = document.getElementById('rec-status-label');
    const dot = document.getElementById('rec-dot');
    if (btn) btn.innerHTML = paused
        ? '<i class="fas fa-play"></i> Reanudar'
        : '<i class="fas fa-pause"></i> Pausar';
    if (label) label.textContent = paused ? 'Reunion en pausa' : 'Grabando reunion...';
    if (dot) dot.classList.toggle('ds-rec-pulse', !paused);
    document.title = paused ? '⏸ En pausa - Plainspoken' : '⏺ Grabando - Plainspoken';
}

async function togglePauseRecording() {
    if (!recordingMeetingId) return;
    const action = recPaused ? 'resume' : 'pause';
    try {
        const res = await fetch(`${API}/api/meetings/${action}`, { method: 'POST' });
        if (!res.ok) throw new Error(res.status);
        const st = await res.json();
        if (typeof st.elapsed === 'number') recStartTime = Date.now() - st.elapsed * 1000;
        applyPausedState(!!st.paused);
    } catch (e) {
        showToast('No se pudo pausar/reanudar la grabacion', 'error');
    }
}

// Arma el banner + polling de una grabacion activa. Se usa al iniciar una
// grabacion y tambien al recargar la pagina con una grabacion en curso.
function beginRecordingUI(meetingId, elapsedSeconds, channelsLabel) {
    recordingMeetingId = meetingId;
    recStartTime = Date.now() - (elapsedSeconds || 0) * 1000;
    document.getElementById('rec-channels-label').textContent = channelsLabel || '';
    document.getElementById('recording-banner').classList.remove('hidden');
    document.getElementById('rec-btn').innerHTML = '<i class="fas fa-stop mr-1"></i> Detener';
    document.title = '⏺ Grabando - Plainspoken';
    let ticks = 0;
    applyPausedState(false);
    recTimerInterval = setInterval(async () => {
        const elapsed = recPaused ? recPausedElapsed : Math.floor((Date.now() - recStartTime) / 1000);
        document.getElementById('rec-timer').textContent = fmtTimer(elapsed);

        // Every 5s, verify against the backend that audio is really flowing.
        // The local timer alone can happily count up while the recorder is dead.
        ticks++;
        if (ticks % 5 !== 0) return;
        try {
            const st = await (await fetch(`${API}/api/meetings/recording-status`)).json();
            if (!st.is_recording) {
                clearInterval(recTimerInterval);
                recordingMeetingId = null;
                document.getElementById('recording-banner').classList.add('hidden');
                document.getElementById('rec-btn').innerHTML = '<i class="fas fa-circle mr-1 text-[var(--rec)] text-xs"></i> Nueva reunion';
                document.getElementById('rec-captured').textContent = '';
                document.title = 'Plainspoken';
                // Detenerla desde la ventana de notas tambien llega aca: eso
                // NO es un error. Solo se avisa en rojo si se corto sola.
                if (st.stop_reason === 'manual' || !st.stop_reason) {
                    showToast('Reunion terminada. Generando transcripcion y minuta...', 'ok');
                } else {
                    const why = { silence: 'por silencio prolongado', max_duration: 'por duracion maxima', audio_error: 'por un error de audio' }[st.stop_reason] || '';
                    const detail = st.last_error ? ` (${st.last_error})` : '';
                    showToast(`La grabacion se detuvo sola ${why}${detail}. Revisa la reunion en la lista.`, 'error');
                }
                loadMeetings();
                return;
            }
            applyPausedState(!!st.paused);
            if (typeof st.elapsed === 'number') {
                recStartTime = Date.now() - st.elapsed * 1000;
            }
            const cap = st.captured || {};
            const total = Math.max(cap.mic || 0, cap.system || 0);
            const el = document.getElementById('rec-captured');
            if (elapsed > 15 && total < 1) {
                el.textContent = 'SIN AUDIO - revisa los dispositivos';
                el.className = 'text-white bg-[var(--danger)] px-2 py-0.5 rounded text-xs font-bold';
            } else {
                el.textContent = `capturado ${fmtTimer(Math.floor(total))}`;
                el.className = 'text-[var(--rec)] text-xs';
            }

            const healthEl = document.getElementById('rec-channel-health');
            const channels = st.channels || {};
            const parts = [];
            for (const [key, label] of [['mic', 'mic'], ['system', 'sistema']]) {
                const ch = channels[key];
                if (!ch || !ch.enabled) continue;
                if (ch.alive) {
                    const tag = ch.reconnects > 0 ? ' (reconectado)' : '';
                    parts.push(`<span class="text-[var(--accent)]">${label} ✓${tag}</span>`);
                } else {
                    parts.push(`<span class="text-[var(--danger)] font-bold">${label} ✗ reconectando...</span>`);
                }
            }
            healthEl.innerHTML = parts.join(' ');
        } catch (e) { /* backend momentaneamente inaccesible, seguir */ }
    }, 1000);
}

async function uploadMeeting(input) {
    if (!input.files.length) return;
    const form = new FormData();
    form.append('file', input.files[0]);
    await fetch(`${API}/api/meetings/upload`, { method: 'POST', body: form });
    input.value = '';
    loadMeetings();
}

// ─── Notes ───────────────────────────────────────────────────
async function loadNotes() {
    const res = await fetch(`${API}/api/notes`);
    const items = await res.json();
    const list = document.getElementById('notes-list');

    list.innerHTML = items.map(n => `
        <button onclick="openNote(${n.id})" class="w-full text-left px-3 py-2 rounded-[var(--radius-md)] text-sm transition truncate
            ${currentNoteId === n.id ? 'bg-[var(--surface-sunken)] text-[var(--text-primary)] font-medium' : 'text-[var(--text-secondary)] hover:bg-[var(--surface-sunken)] hover:text-[var(--text-primary)]'}">
            ${esc(n.title || 'Sin titulo')}
        </button>
    `).join('');
}

async function openNote(id) {
    currentNoteId = id;
    const res = await fetch(`${API}/api/notes/${id}`);
    const n = await res.json();
    document.getElementById('note-title').value = n.title || '';
    document.getElementById('note-content').value = n.content || '';
    document.getElementById('note-editor').classList.remove('hidden');
    document.getElementById('notes-empty').classList.add('hidden');
    loadNotes();
}

async function createNote() {
    const res = await fetch(`${API}/api/notes`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ title: 'Nueva nota', content: '' }),
    });
    const data = await res.json();
    await loadNotes();
    openNote(data.id);
}

function autoSaveNote() {
    if (!currentNoteId) return;
    clearTimeout(saveTimer);
    saveTimer = setTimeout(async () => {
        const title = document.getElementById('note-title').value;
        const content = document.getElementById('note-content').value;
        await fetch(`${API}/api/notes/${currentNoteId}`, {
            method: 'PUT',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ title, content }),
        });
        loadNotes();
    }, 500);
}

// ─── Prompts ─────────────────────────────────────────────────
async function loadPrompts() {
    const res = await fetch(`${API}/api/prompts`);
    const prompts = await res.json();
    const pe = document.getElementById('prompts-editor-standalone');
    pe.innerHTML = Object.entries(prompts).map(([name, content]) => `
        <div>
            <label class="ps-stat-label mt-0 mb-1.5 block">${esc(name)}.txt</label>
            <textarea id="prompt-${esc(name)}" class="ps-textarea font-mono resize-y h-28 leading-relaxed text-xs">${esc(content)}</textarea>
        </div>
    `).join('');
}

async function savePrompts() {
    const promptEls = document.querySelectorAll('#prompts-editor-standalone [id^="prompt-"]');
    for (const el of promptEls) {
        const name = el.id.replace('prompt-', '');
        await fetch(`${API}/api/prompts/${name}`, {
            method: 'PUT',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ content: el.value }),
        });
    }
    alert('Prompts guardados');
}

// ─── Settings ────────────────────────────────────────────────
async function loadSystemHealth() {
    const el = document.getElementById('system-health-lines');
    try {
        const res = await fetch(`${API}/api/system/health`);
        const h = await res.json();

        const dot = (color) => `<span class="inline-block w-2 h-2 rounded-[var(--radius-pill)] flex-shrink-0 ${color}"></span>`;
        const lines = [];

        const w = h.whisper || {};
        let whisperColor = 'bg-[var(--warning)]';
        let whisperText = 'cargando';
        if (h.whisper_ready) {
            whisperColor = 'bg-[var(--accent)]';
            whisperText = 'listo';
        } else if (w.error) {
            whisperColor = 'bg-[var(--rec)]';
            whisperText = `error: ${esc(w.error)}`;
        } else if (!w.loading) {
            whisperColor = 'bg-[var(--warning)]';
            whisperText = 'descargado (se carga al dictar)';
        }
        lines.push(`<div class="flex items-center gap-2">${dot(whisperColor)} Whisper: ${whisperText}</div>`);

        const d = h.dictation || {};
        if (d.available === false) {
            lines.push(`<div class="flex items-center gap-2">${dot('bg-[var(--ink-4)]')} Dictado: no disponible en este proceso</div>`);
        } else {
            const dictParts = [];
            dictParts.push(d.listener_alive ? `hotkey ${esc(d.hotkey || '')} activo` : 'listener caido');
            if (d.recording) dictParts.push('grabando');
            // listener_alive es optimista (solo ve si el thread de pynput sigue
            // vivo, no si Windows le solto el hook). Si hay una verificacion
            // real reciente (del ultimo "Reiniciar dictado"), mostrarla aparte
            // en vez de dejar que el punto verde la tape.
            if (d.listener_verified === false) {
                dictParts.push(`<span class="text-[var(--danger)] font-medium">sin confirmar que responde</span>`);
            } else if (d.listener_verified === true && d.listener_verified_seconds_ago != null) {
                dictParts.push(`verificado hace ${fmtAgo(d.listener_verified_seconds_ago)}`);
            }
            const dotColor = d.listener_alive && d.listener_verified !== false ? 'bg-[var(--accent)]' : 'bg-[var(--rec)]';
            lines.push(`<div class="flex items-center gap-2">${dot(dotColor)} Dictado: ${dictParts.join(' - ')}</div>`);
        }

        const llm = h.llm || {};
        const llmProviderLabel = (h.llm_provider && h.llm_provider !== 'local') ? h.llm_provider : 'Ollama';
        let llmColor = 'bg-[var(--rec)]';
        let llmText = llm.error || 'no disponible';
        if (llm.reachable && llm.model_available) {
            llmColor = 'bg-[var(--accent)]';
            llmText = 'listo';
        } else if (llm.reachable && !llm.model_available) {
            llmColor = 'bg-[var(--warning)]';
            llmText = 'modelo no disponible';
        }
        lines.push(`<div class="flex items-center gap-2">${dot(llmColor)} LLM (${esc(llmProviderLabel)}, modelo ${esc(llm.model || '?')}): ${esc(llmText)}</div>`);

        const mic = h.mic || {};
        const loopback = h.loopback || {};
        const audioParts = [];
        audioParts.push(mic.available ? `mic OK` : `mic no disponible`);
        audioParts.push(loopback.available ? `loopback OK` : `loopback no disponible`);
        const audioColor = (mic.available && loopback.available) ? 'bg-[var(--accent)]' : (mic.available || loopback.available) ? 'bg-[var(--warning)]' : 'bg-[var(--rec)]';
        lines.push(`<div class="flex items-center gap-2">${dot(audioColor)} Audio: ${audioParts.join(' + ')}</div>`);

        el.innerHTML = lines.join('');
    } catch (e) {
        el.innerHTML = '<p class="text-xs text-[var(--danger)]">No se pudo obtener el estado del sistema.</p>';
    }
}

async function resetDictation() {
    const btn = document.getElementById('btn-reset-dictation');
    const msg = document.getElementById('reset-dictation-msg');
    btn.disabled = true;
    btn.textContent = 'Reiniciando...';
    msg.classList.add('hidden');
    try {
        const res = await fetch(`${API}/api/dictation/reset`, { method: 'POST' });
        const data = await res.json();
        const st = data.status || {};
        msg.classList.remove('hidden');
        if (data.ok) {
            const extra = st.was_recording ? ' (se corto una grabacion colgada)' : '';
            msg.className = 'mt-3 text-xs text-[var(--accent)]';
            msg.textContent = `Dictado reiniciado y verificado: hotkey ${st.hotkey || ''} responde de verdad${extra}. Whisper recargando en segundo plano.`;
        } else if (st.listener_error) {
            msg.className = 'mt-3 text-xs text-[var(--danger)]';
            msg.textContent = `No se pudo reiniciar el listener: ${st.listener_error}`;
        } else {
            // Se recreo el listener y su thread esta vivo, pero la tecla de
            // prueba (F24) no llego a on_press/on_release: Windows sigue sin
            // entregarle eventos. Reiniciar Plainspoken es la unica salida real aca.
            msg.className = 'mt-3 text-xs text-[var(--danger)]';
            msg.textContent = 'El listener se recreo pero no responde a las teclas (verificado con una '
                + 'pulsacion de prueba). Esto ya no se arregla sin reiniciar Plainspoken entero.';
        }
    } catch (e) {
        msg.classList.remove('hidden');
        msg.className = 'mt-3 text-xs text-[var(--danger)]';
        msg.textContent = `Error al reiniciar el dictado: ${e}`;
    } finally {
        btn.disabled = false;
        btn.textContent = 'Reiniciar dictado';
        loadSystemHealth();
    }
}

function updateProviderCardsVisibility() {
    const sttProvider = document.getElementById('set-stt-provider').value;
    const llmProvider = document.getElementById('set-llm-provider').value;
    const dictProvider = document.getElementById('set-dictation-llm-provider')?.value || '';
    const activeLlmProviders = new Set([llmProvider, dictProvider || llmProvider]);

    document.getElementById('card-whisper-local').classList.toggle('hidden', sttProvider !== 'local');
    document.getElementById('card-ollama-local').classList.toggle('hidden', !activeLlmProviders.has('local'));
    document.getElementById('provider-key-openrouter')?.classList.toggle('hidden', !activeLlmProviders.has('openrouter'));
    document.getElementById('provider-key-groq').classList.toggle('hidden', sttProvider !== 'groq' && !activeLlmProviders.has('groq'));
    document.getElementById('provider-key-anthropic').classList.toggle('hidden', !activeLlmProviders.has('anthropic'));
    document.getElementById('provider-key-openai').classList.toggle('hidden', !activeLlmProviders.has('openai'));
    const chatgptCard = document.getElementById('provider-chatgpt');
    if (chatgptCard) {
        const show = activeLlmProviders.has('chatgpt');
        chatgptCard.classList.toggle('hidden', !show);
        if (show) refreshChatgptStatus();
    }
}

// ─── ChatGPT (Sign in with ChatGPT) ──────────────────────────
let chatgptPollTimer = null;
let chatgptModelsLoaded = false;
let chatgptSavedModel = '';

function renderChatgptStatus(st) {
    const el = document.getElementById('chatgpt-status');
    const loginBtn = document.getElementById('chatgpt-login-btn');
    const logoutBtn = document.getElementById('chatgpt-logout-btn');
    if (!el) return;
    let text;
    let cls = 'text-sm mb-3';
    if (st.login_in_progress) {
        text = 'Esperando que completes la conexion en el navegador...';
    } else if (st.logged_in && st.usage_limited) {
        text = 'Limite de uso alcanzado. Revisa tu plan o el limite de esta app en la configuracion de ChatGPT (Administrar uso).';
        cls += ' text-[var(--danger)]';
    } else if (st.logged_in && st.plan_enabled) {
        text = 'Usando tu plan de ChatGPT' + (st.email ? ' - conectado como ' + st.email : '') + '.';
        cls += ' text-[var(--accent)]';
    } else if (st.logged_in) {
        text = 'Conectado, pero la cuenta no autorizo usar el plan de ChatGPT. Volve a conectar y acepta el permiso.';
        cls += ' text-[var(--danger)]';
    } else if (st.needs_login) {
        text = 'La sesion de ChatGPT expiro o se revoco. Volve a conectar.';
        cls += ' text-[var(--danger)]';
    } else {
        text = 'No conectado.';
    }
    if (st.login_error && !st.login_in_progress && !st.logged_in) {
        text += ' Ultimo intento: ' + st.login_error;
    }
    el.className = cls;
    el.textContent = text;
    if (loginBtn) {
        loginBtn.disabled = !!st.login_in_progress;
        loginBtn.textContent = st.login_in_progress ? 'Esperando...' : (st.logged_in ? 'Volver a conectar' : 'Continuar con ChatGPT');
    }
    if (logoutBtn) logoutBtn.classList.toggle('hidden', !st.logged_in);
    if (st.logged_in && st.plan_enabled && !chatgptModelsLoaded) loadChatgptModels();
}

async function refreshChatgptStatus() {
    try {
        const res = await fetch(`${API}/api/llm/chatgpt/status`);
        const st = await res.json();
        renderChatgptStatus(st);
        return st;
    } catch (e) {
        const el = document.getElementById('chatgpt-status');
        if (el) el.textContent = 'No se pudo leer el estado de ChatGPT: ' + e;
        return null;
    }
}

async function loadChatgptModels() {
    const sel = document.getElementById('set-chatgpt-model');
    if (!sel) return;
    try {
        const res = await fetch(`${API}/api/llm/chatgpt/models`);
        const data = await res.json();
        const models = data.models || [];
        sel.innerHTML = '<option value="">Automatico (el primero de tu plan)</option>';
        models.forEach(m => {
            const o = document.createElement('option');
            o.value = m.slug;
            o.textContent = m.display_name || m.slug;
            sel.appendChild(o);
        });
        if (chatgptSavedModel && !models.some(m => m.slug === chatgptSavedModel)) {
            const o = document.createElement('option');
            o.value = chatgptSavedModel;
            o.textContent = chatgptSavedModel;
            sel.appendChild(o);
        }
        sel.value = chatgptSavedModel || '';
        chatgptModelsLoaded = models.length > 0;
    } catch (e) {
        console.warn('No se pudieron cargar los modelos de ChatGPT', e);
    }
}

function stopChatgptPolling() {
    if (chatgptPollTimer) {
        clearInterval(chatgptPollTimer);
        chatgptPollTimer = null;
    }
}

async function chatgptLogin() {
    stopChatgptPolling();
    try {
        await fetch(`${API}/api/llm/chatgpt/login`, { method: 'POST' });
    } catch (e) {
        showToast('No se pudo iniciar la conexion con ChatGPT: ' + e);
        return;
    }
    const startedAt = Date.now();
    await refreshChatgptStatus();
    // Polling cada 2s hasta que el login en background termine (bien o mal)
    // o pasen 5 min, que es el mismo timeout del listener en el backend.
    chatgptPollTimer = setInterval(async () => {
        const st = await refreshChatgptStatus();
        const timedOut = Date.now() - startedAt > 5 * 60 * 1000;
        if ((st && !st.login_in_progress) || timedOut) {
            stopChatgptPolling();
            if (st && st.logged_in && st.plan_enabled) showToast('ChatGPT conectado', 'ok');
        }
    }, 2000);
}

async function chatgptLogout() {
    if (!(await confirmDialog('Desconectar ChatGPT de Plainspoken? Vas a tener que volver a conectar para usar tu plan.', { confirmLabel: 'Desconectar' }))) return;
    stopChatgptPolling();
    try {
        const res = await fetch(`${API}/api/llm/chatgpt/logout`, { method: 'POST' });
        const r = await res.json();
        if (!r.revoked) {
            showToast('Sesion borrada en esta PC. No se pudo confirmar la revocacion remota: podes desconectar la app desde la configuracion de ChatGPT.');
        }
    } catch (e) {
        showToast('Error al desconectar: ' + e);
    }
    chatgptModelsLoaded = false;
    refreshChatgptStatus();
}

async function loadSettings() {
    loadSystemHealth();
    const res = await fetch(`${API}/api/settings`);
    const s = await res.json();

    const wmSel = document.getElementById('set-whisper-model');
    wmSel.innerHTML = s.whisper_models.map(m =>
        `<option value="${m}" ${m === s.whisper_model ? 'selected' : ''}>${m}</option>`
    ).join('');

    document.getElementById('set-whisper-device').value = s.whisper_device;

    const omSel = document.getElementById('set-ollama-model');
    omSel.innerHTML = s.ollama_models.map(m =>
        `<option value="${m}" ${m === s.ollama_model ? 'selected' : ''}>${m}</option>`
    ).join('');

    document.getElementById('set-ollama-url').value = s.ollama_url;

    document.getElementById('set-stt-provider').value = s.stt_provider || 'local';
    document.getElementById('set-llm-provider').value = s.llm_provider || 'local';
    if (document.getElementById('set-dictation-llm-provider')) {
        document.getElementById('set-dictation-llm-provider').value = s.dictation_llm_provider || '';
    }
    // Las API keys nunca vuelven en plano del backend - el placeholder avisa
    // si ya hay una guardada, y el input queda vacio (dejarlo vacio en save
    // significa "no cambiar", ver saveSettings()).
    if (document.getElementById('set-openrouter-api-key')) {
        document.getElementById('set-openrouter-api-key').placeholder = s.openrouter_api_key_set ? '••••••••• (ya configurada)' : 'sk-or-v1-...';
    }
    document.getElementById('set-groq-api-key').placeholder = s.groq_api_key_set ? '••••••••• (ya configurada)' : 'gsk_...';
    document.getElementById('set-anthropic-api-key').placeholder = s.anthropic_api_key_set ? '••••••••• (ya configurada)' : 'sk-ant-...';
    document.getElementById('set-openai-api-key').placeholder = s.openai_api_key_set ? '••••••••• (ya configurada)' : 'sk-...';
    chatgptSavedModel = s.chatgpt_llm_model || '';
    chatgptModelsLoaded = false;
    const cgModelSel = document.getElementById('set-chatgpt-model');
    if (cgModelSel && chatgptSavedModel && ![...cgModelSel.options].some(o => o.value === chatgptSavedModel)) {
        const o = document.createElement('option');
        o.value = chatgptSavedModel;
        o.textContent = chatgptSavedModel;
        cgModelSel.appendChild(o);
    }
    if (cgModelSel) cgModelSel.value = chatgptSavedModel;
    const cgFallbackSel = document.getElementById('set-chatgpt-fallback');
    if (cgFallbackSel) cgFallbackSel.value = s.chatgpt_fallback_provider || 'none';
    updateProviderCardsVisibility();
    document.getElementById('set-hotkey').value = s.hotkey;
    document.getElementById('set-language').value = s.language;
    document.getElementById('set-cleanup').checked = !!s.cleanup_enabled;
    const cleanupBeforePasteEl = document.getElementById('set-cleanup-before-paste');
    if (cleanupBeforePasteEl) cleanupBeforePasteEl.checked = !!s.cleanup_before_paste;
    const voiceCmdEl = document.getElementById('set-voice-commands');
    if (voiceCmdEl) voiceCmdEl.checked = s.voice_commands_enabled !== false;
    const backupSel = document.getElementById('backup-mic');
    if (backupSel) {
        backupSel.innerHTML = '<option value="">Automatico (default de Windows u otro mic libre)</option>';
        (s.input_devices || []).forEach(name => {
            const o = document.createElement('option');
            o.value = name; o.textContent = name;
            if (name === s.dictation_backup_mic_name) o.selected = true;
            backupSel.appendChild(o);
        });
    }
    document.getElementById('set-hands-free-hotkey').value = s.hands_free_hotkey || 'ctrl+alt+space';
    document.getElementById('set-brain-note-hotkey').value = s.brain_note_hotkey || 'ctrl+alt+n';
    document.getElementById('set-private-hotkey').value = s.private_hotkey || 'ctrl+alt+p';
    document.getElementById('set-watch-folder').value = s.watch_folder || '';
    document.getElementById('watch-folder-resolved').textContent = `Actual: ${s.watch_folder_resolved}`;
    document.getElementById('set-recording-max-hours').value = s.recording_max_duration_seconds
        ? (s.recording_max_duration_seconds / 3600)
        : '';
}

async function saveSettings() {
    const settings = {
        whisper_model: document.getElementById('set-whisper-model').value,
        whisper_device: document.getElementById('set-whisper-device').value,
        ollama_model: document.getElementById('set-ollama-model').value,
        ollama_url: document.getElementById('set-ollama-url').value,
        stt_provider: document.getElementById('set-stt-provider').value,
        llm_provider: document.getElementById('set-llm-provider').value,
        dictation_llm_provider: document.getElementById('set-dictation-llm-provider')?.value ?? '',
        chatgpt_llm_model: document.getElementById('set-chatgpt-model')?.value ?? '',
        chatgpt_fallback_provider: document.getElementById('set-chatgpt-fallback')?.value ?? 'groq',
        hotkey: document.getElementById('set-hotkey').value,
        language: document.getElementById('set-language').value,
        cleanup_enabled: document.getElementById('set-cleanup').checked,
        cleanup_before_paste: document.getElementById('set-cleanup-before-paste')?.checked ?? false,
        voice_commands_enabled: document.getElementById('set-voice-commands')?.checked ?? true,
        dictation_backup_mic_name: document.getElementById('backup-mic')?.value ?? '',
        watch_folder: document.getElementById('set-watch-folder').value,
        hands_free_hotkey: document.getElementById('set-hands-free-hotkey').value,
        brain_note_hotkey: document.getElementById('set-brain-note-hotkey').value,
        private_hotkey: document.getElementById('set-private-hotkey').value,
        recording_max_duration_seconds: (() => {
            const raw = document.getElementById('set-recording-max-hours').value.trim();
            return raw ? Math.round(parseFloat(raw) * 3600) : 0;
        })(),
    };
    // Las API keys solo se mandan si el usuario escribio algo nuevo - un
    // input vacio significa "no cambiar" (la key ya guardada, si hay, se
    // queda tal cual). Ver el placeholder en loadSettings().
    const openrouterKey = document.getElementById('set-openrouter-api-key')?.value.trim();
    const groqKey = document.getElementById('set-groq-api-key').value.trim();
    const anthropicKey = document.getElementById('set-anthropic-api-key').value.trim();
    const openaiKey = document.getElementById('set-openai-api-key').value.trim();
    if (openrouterKey) settings.openrouter_api_key = openrouterKey;
    if (groqKey) settings.groq_api_key = groqKey;
    if (anthropicKey) settings.anthropic_api_key = anthropicKey;
    if (openaiKey) settings.openai_api_key = openaiKey;

    await fetch(`${API}/api/settings`, {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(settings),
    });
    alert('Settings guardados');
}

// ─── Toast ───────────────────────────────────────────────────
function showToast(msg, type = 'error') {
    const colors = type === 'ok'
        ? 'bg-[var(--accent)] text-white'
        : 'bg-[var(--danger)] text-white';
    const toast = document.createElement('div');
    toast.className = `fixed bottom-4 right-4 z-[60] ${colors} rounded-[var(--radius-md)] px-4 py-3 text-sm flex items-center gap-3 ds-fade-in max-w-sm`;
    toast.style.boxShadow = 'var(--shadow-modal)';
    toast.innerHTML = `<span class="flex-1">${esc(msg)}</span>`;
    if (type === 'error') {
        const closeBtn = document.createElement('button');
        closeBtn.innerHTML = '<i class="fas fa-times"></i>';
        closeBtn.className = 'text-white/80 hover:text-white flex-shrink-0';
        closeBtn.onclick = () => toast.remove();
        toast.appendChild(closeBtn);
    } else {
        setTimeout(() => toast.remove(), 4000);
    }
    document.body.appendChild(toast);
}

// ─── Stop reason ─────────────────────────────────────────────
const STOP_REASON_LABELS = {
    manual: 'detenida manualmente',
    silence: 'detenida por silencio',
    max_duration: 'tope de duracion',
    audio_error: 'error de audio',
    crash_recovered: 'recuperada tras cierre',
    crash: 'interrumpida',
};

function stopReasonBadge(reason) {
    if (!reason) return '';
    const label = STOP_REASON_LABELS[reason] || reason;
    return `<span class="ps-badge ps-badge-neutral">${esc(label)}</span>`;
}

// ─── Helpers ─────────────────────────────────────────────────
// esc(), renderMarkdown() y confirmDialog() viven en /static/js/format.js,
// compartidos con la ventana de notas de reunion.

function fmtDate(s) {
    if (!s) return '';
    const d = new Date(s + 'Z');
    return d.toLocaleDateString('es', { day: 'numeric', month: 'short', year: 'numeric', hour: '2-digit', minute: '2-digit' });
}

function fmtDuration(sec) {
    if (!sec) return '';
    const m = Math.floor(sec / 60);
    const s = Math.floor(sec % 60);
    if (m > 60) return `${Math.floor(m/60)}h ${m%60}m`;
    return `${m}m ${s}s`;
}

function fmtTimer(sec) {
    const m = String(Math.floor(sec / 60)).padStart(2, '0');
    const s = String(sec % 60).padStart(2, '0');
    return `${m}:${s}`;
}

function fmtAgo(sec) {
    if (sec < 60) return `${Math.round(sec)}s`;
    const m = Math.floor(sec / 60);
    if (m < 60) return `${m}m`;
    return `${Math.floor(m / 60)}h ${m % 60}m`;
}

// ─── Inline edit dictation ───────────────────────────────────
let _editingId = null;

function startEditDictation(id) {
    const p = document.getElementById(`dtext-${id}`);
    const ta = document.getElementById(`dedit-${id}`);
    if (!p || !ta) return;
    _editingId = id;
    p.classList.add('hidden');
    ta.classList.remove('hidden');
    ta.focus();
    ta.setSelectionRange(ta.value.length, ta.value.length);
}

async function saveEditDictation(id) {
    if (_editingId !== id) return;
    _editingId = null;
    const p = document.getElementById(`dtext-${id}`);
    const ta = document.getElementById(`dedit-${id}`);
    if (!p || !ta) return;
    const newText = ta.value.trim();
    if (!newText) return;
    ta.classList.add('hidden');
    p.classList.remove('hidden');
    p.textContent = newText;
    await fetch(`${API}/api/dictation/${id}`, {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ text: newText }),
    });
    loadInbox();
}

// ─── Vocabulary ──────────────────────────────────────────────
async function loadVocab() {
    const res = await fetch(`${API}/api/vocabulary`);
    const items = await res.json();
    const list = document.getElementById('vocab-list');
    const empty = document.getElementById('vocab-empty');

    if (items.length === 0) {
        list.innerHTML = '';
        empty.classList.remove('hidden');
        return;
    }
    empty.classList.add('hidden');

    list.innerHTML = items.map(v => `
        <div class="ps-row group ds-fade-in">
            <div class="flex-1 min-w-0 flex items-center gap-2">
                <code class="ps-badge ps-badge-danger" style="font-family:var(--font-mono)">${esc(v.wrong_text)}</code>
                <i class="fas fa-arrow-right text-[var(--ink-4)] text-xs"></i>
                <code class="ps-badge ps-badge-accent" style="font-family:var(--font-mono)">${esc(v.correct_text)}</code>
                ${v.protected ? '<i class="fas fa-lock text-[var(--warning)] text-xs" title="Protegida"></i>' : ''}
            </div>
            <div class="flex items-center gap-3 text-xs text-[var(--text-tertiary)] flex-shrink-0">
                <span title="Veces aplicada">${v.times_applied}x</span>
                <span>${v.source}</span>
            </div>
            <div class="flex gap-1 opacity-0 group-hover:opacity-100 transition flex-shrink-0">
                <button onclick="toggleProtectVocab(${v.id}, ${!v.protected})" class="p-1.5 text-[var(--text-tertiary)] hover:text-[var(--warning)] text-xs" title="${v.protected ? 'Desproteger' : 'Proteger'}">
                    <i class="fas fa-${v.protected ? 'unlock' : 'lock'}"></i>
                </button>
                <button onclick="deleteVocab(${v.id})" class="p-1.5 text-[var(--text-tertiary)] hover:text-[var(--danger)] text-xs" title="Borrar">
                    <i class="fas fa-trash"></i>
                </button>
            </div>
        </div>
    `).join('');
}

function showAddVocab() {
    document.getElementById('vocab-add-form').classList.remove('hidden');
    document.getElementById('vocab-wrong').focus();
}

function hideAddVocab() {
    document.getElementById('vocab-add-form').classList.add('hidden');
    document.getElementById('vocab-wrong').value = '';
    document.getElementById('vocab-correct').value = '';
}

async function saveVocab() {
    const wrong = document.getElementById('vocab-wrong').value.trim();
    const correct = document.getElementById('vocab-correct').value.trim();
    if (!wrong || !correct) return;
    await fetch(`${API}/api/vocabulary`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ wrong_text: wrong, correct_text: correct }),
    });
    hideAddVocab();
    loadVocab();
}

async function deleteVocab(id) {
    await fetch(`${API}/api/vocabulary/${id}`, { method: 'DELETE' });
    loadVocab();
}

async function toggleProtectVocab(id, protect) {
    await fetch(`${API}/api/vocabulary/${id}`, {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ protected: protect }),
    });
    loadVocab();
}

// ─── Init ────────────────────────────────────────────────────
showSection('home');

// Si la pagina se recargo con una grabacion en curso, restaurar el banner y
// el boton de stop (si no, la unica salida seria el silence timeout).
(async () => {
    try {
        const st = await (await fetch(`${API}/api/meetings/recording-status`)).json();
        if (st.is_recording && st.active_meeting_id) {
            beginRecordingUI(st.active_meeting_id, st.elapsed || 0, '');
        }
    } catch (e) { /* backend sin arrancar aun */ }
})();
