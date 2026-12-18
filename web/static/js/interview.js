// Entrevistas con IA: conversacion -> notas + mapa de procesos. Usa esc(), showToast() y API de app.js/format.js.
let ivCurrent = null;   // {meta, turns, folder, result?, notes_markdown?}
let ivBusy = false;

async function ivFetch(path, opts) {
    const res = await fetch(`${API}/api/interviews${path}`, opts);
    let body = null;
    try { body = await res.json(); } catch (e) { /* sin cuerpo */ }
    if (!res.ok) throw new Error((body && body.detail) || `Error ${res.status}`);
    return body;
}

async function loadInterviews() {
    document.getElementById('iv-room').classList.add('hidden');
    document.getElementById('iv-list').classList.remove('hidden');
    try {
        const info = await ivFetch('/info');
        document.getElementById('iv-privacy').textContent = info.leaves_this_pc
            ? `Las repreguntas y las notas las genera tu proveedor de IA (${info.llm_provider}): tus respuestas salen de esta PC hacia él, salvo las que marques como sensibles. Cámbialo a "local" en Settings para que no salga nada.`
            : 'Todo corre en tu PC con el modelo local. Nada sale de aquí salvo lo que tú envíes a tu base de conocimiento.';
        const items = await ivFetch('');
        const list = document.getElementById('iv-list');
        list.innerHTML = items.length ? items.map(m => `
            <div class="ps-card flex items-center justify-between cursor-pointer" onclick="openInterview('${esc(m.id)}')">
                <div>
                    <div class="text-sm font-medium text-[var(--text-primary)]">${esc(m.title)}</div>
                    <div class="text-xs text-[var(--text-tertiary)]">${m.status === 'done' ? 'Terminada' : 'En curso'}${m.synced_to_brain ? ' · enviada a tu base' : ''}</div>
                </div>
                <button onclick="event.stopPropagation(); deleteInterview('${esc(m.id)}')" class="ps-btn ps-btn-secondary" title="Borrar"><i class="fas fa-trash"></i></button>
            </div>`).join('') : '<p class="text-sm text-[var(--text-tertiary)]">Aún no hay entrevistas. Pulsa «Nueva entrevista».</p>';
    } catch (e) { showToast(e.message); }
}

async function startInterview() {
    try {
        const data = await ivFetch('', {method: 'POST', headers: {'Content-Type': 'application/json'},
            body: JSON.stringify({language: document.getElementById('iv-lang').value})});
        ivShow(data);
    } catch (e) { showToast(e.message); }
}

async function openInterview(id) {
    try { ivShow(await ivFetch(`/${id}`)); } catch (e) { showToast(e.message); }
}

async function deleteInterview(id) {
    if (!(await confirmDialog('¿Borrar esta entrevista, sus notas y su mapa? No se puede deshacer.'))) return;
    try { await ivFetch(`/${id}`, {method: 'DELETE'}); loadInterviews(); } catch (e) { showToast(e.message); }
}

function closeInterview() { loadInterviews(); }

function ivShow(data) {
    ivCurrent = data;
    document.getElementById('iv-list').classList.add('hidden');
    document.getElementById('iv-room').classList.remove('hidden');
    document.getElementById('iv-title').textContent = data.meta.title;
    const chat = document.getElementById('iv-chat');
    chat.innerHTML = data.turns.map(t => `
        <div class="${t.speaker === 'agent' ? '' : 'ml-10'}">
            <div class="text-xs text-[var(--text-tertiary)] mb-1">${t.speaker === 'agent' ? 'Entrevistador' : 'Tú'}</div>
            <div class="ps-card text-sm text-[var(--text-primary)]" style="white-space:pre-wrap">${t.sensitive ? '<i>(marcado como sensible)</i>' : esc(t.text)}</div>
        </div>`).join('');
    const open = data.meta.status === 'open';
    document.getElementById('iv-composer').classList.toggle('hidden', !open);
    document.getElementById('iv-send').disabled = false;
    if (open) document.getElementById('iv-text').focus();
    ivRenderResult(data);
    chat.lastElementChild?.scrollIntoView({block: 'nearest'});
}

async function sendAnswer() {
    if (ivBusy || !ivCurrent) return;
    const box = document.getElementById('iv-text');
    const text = box.value.trim();
    if (!text) return;
    ivBusy = true;
    const btn = document.getElementById('iv-send');
    btn.disabled = true; btn.textContent = 'Pensando...';
    try {
        const data = await ivFetch(`/${ivCurrent.meta.id}/answer`, {method: 'POST', headers: {'Content-Type': 'application/json'},
            body: JSON.stringify({text, sensitive: document.getElementById('iv-sensitive').checked})});
        box.value = ''; document.getElementById('iv-sensitive').checked = false;
        ivShow(data);
    } catch (e) { showToast(e.message); }
    ivBusy = false; btn.disabled = false; btn.textContent = 'Enviar';
}

async function finishInterview() {
    if (ivBusy || !ivCurrent) return;
    ivBusy = true;
    const btn = document.getElementById('iv-finish');
    btn.disabled = true; btn.textContent = 'Generando (hasta 1 min)...';
    try {
        ivShow(await ivFetch(`/${ivCurrent.meta.id}/finish`, {method: 'POST'}));
    } catch (e) { showToast(e.message); }
    ivBusy = false; btn.disabled = false; btn.textContent = 'Terminar y generar';
}

function ivProcessList(p) {
    const byId = Object.fromEntries(p.nodes.map(n => [n.id, n]));
    return p.nodes.map(n => {
        const outs = p.edges.filter(e => e.from === n.id).map(e =>
            `${e.condition ? esc(e.condition) + ' → ' : '→ '}${esc((byId[e.to] || {}).label || e.to)}${e.kind !== 'normal' ? ` (${e.kind})` : ''}`);
        return `<li><b>${esc(n.label)}</b> <span class="text-[var(--text-tertiary)]">[${esc(n.kind)}, ${esc(n.lane)}]</span>${outs.length ? '<br><span class="text-xs">' + outs.join(' · ') + '</span>' : ''}</li>`;
    }).join('');
}

function ivRenderResult(data) {
    const box = document.getElementById('iv-result');
    if (!data.result) { box.classList.add('hidden'); return; }
    const n = data.result.notes;
    const li = a => (a || []).map(x => `<li>${esc(x)}</li>`).join('') || '<li class="text-[var(--text-tertiary)]">(nada)</li>';
    box.classList.remove('hidden');
    box.innerHTML = `
        <div class="ps-card mb-4"><h3 class="ps-stat-label mt-0 mb-2">Notas</h3>
            <p class="text-sm mb-3">${esc(n.summary)}</p>
            <div class="grid grid-cols-2 gap-4 text-sm">
                <div><b>Tareas</b><ul class="list-disc ml-5">${li(n.tasks)}</ul></div>
                <div><b>Herramientas</b><ul class="list-disc ml-5">${li(n.tools)}</ul></div>
                <div><b>Dolores</b><ul class="list-disc ml-5">${li(n.pain_points)}</ul></div>
                <div><b>Qué se podría automatizar</b><ul class="list-disc ml-5">${li(n.automation_ideas)}</ul></div>
            </div></div>
        ${data.result.processes.map(p => `
            <div class="ps-card mb-4"><h3 class="ps-stat-label mt-0 mb-2">Mapa: ${esc(p.title)}</h3>
                <p class="text-sm mb-2">${esc(p.summary)}</p>
                <ol class="list-decimal ml-5 text-sm space-y-1">${ivProcessList(p)}</ol>
                ${p.assumptions.length ? '<p class="text-xs mt-3"><b>Por confirmar:</b></p><ul class="list-disc ml-5 text-xs">' + li(p.assumptions) + '</ul>' : ''}
            </div>`).join('')}
        <div class="ps-card"><p class="text-xs text-[var(--text-secondary)] mb-3">Archivos en tu PC: <code>${esc(data.folder)}</code> (notes.md, processes.json y un diagrama Mermaid por proceso).</p>
            <button onclick="sendInterviewToBrain()" class="ps-btn ps-btn-secondary" ${data.meta.synced_to_brain ? 'disabled' : ''}>
                ${data.meta.synced_to_brain ? 'Ya enviada a tu base de conocimiento' : 'Enviar a mi base de conocimiento'}</button></div>`;
}

async function sendInterviewToBrain() {
    if (!ivCurrent) return;
    if (!(await confirmDialog('Se enviarán las notas y la transcripción (sin lo marcado como sensible) a tu webhook. ¿Enviar?'))) return;
    try {
        await ivFetch(`/${ivCurrent.meta.id}/send-to-brain`, {method: 'POST'});
        showToast('Enviada a tu base de conocimiento', 'ok');
        ivShow(await ivFetch(`/${ivCurrent.meta.id}`));
    } catch (e) { showToast(e.message); }
}
