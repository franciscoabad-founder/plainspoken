// Plainspoken - Escapado y render de Markdown, compartido por la app principal y la
// ventana de notas de reunion. Estaba duplicado en los dos lados y divergiendo.

function esc(s) {
    if (s === null || s === undefined) return '';
    const d = document.createElement('div');
    d.textContent = s;
    // innerHTML no escapa comillas y esc() se usa dentro de value="...":
    // un nombre de dispositivo con comillas romperia el atributo.
    return d.innerHTML.replace(/"/g, '&quot;');
}

// Render por bloques. La version anterior hacia replace() sueltos y terminaba
// metiendo un <br> entre cada </li> y el <li> siguiente: las minutas salian con
// ~30px de aire entre bullets y se veian al doble de largo. Ademas no escapaba
// la entrada, y el texto viene de un LLM.
function renderMarkdown(md) {
    if (!md) return '';

    const inline = (s) => esc(s)
        .replace(/\*\*(.+?)\*\*/g, '<strong>$1</strong>')
        .replace(/(^|[^*])\*([^*\n]+)\*/g, '$1<em>$2</em>')
        .replace(/`([^`]+)`/g, '<code>$1</code>');

    const out = [];
    let listOpen = false;
    let paragraph = [];

    const closeList = () => {
        if (listOpen) { out.push('</ul>'); listOpen = false; }
    };
    const flushParagraph = () => {
        if (paragraph.length) {
            out.push(`<p>${paragraph.map(inline).join('<br>')}</p>`);
            paragraph = [];
        }
    };

    for (const raw of String(md).replace(/\r\n/g, '\n').split('\n')) {
        const line = raw.trimEnd();
        if (!line.trim()) { flushParagraph(); closeList(); continue; }

        const heading = line.match(/^(#{1,6})\s+(.*)$/);
        if (heading) {
            flushParagraph();
            closeList();
            const tag = heading[1].length <= 2 ? 'h2' : 'h3';
            out.push(`<${tag}>${inline(heading[2])}</${tag}>`);
            continue;
        }

        const bullet = line.match(/^\s*[-*+]\s+(.*)$/) || line.match(/^\s*\d+[.)]\s+(.*)$/);
        if (bullet) {
            flushParagraph();
            if (!listOpen) { out.push('<ul>'); listOpen = true; }
            out.push(`<li>${inline(bullet[1])}</li>`);
            continue;
        }

        paragraph.push(line);
    }

    flushParagraph();
    closeList();
    return out.join('');
}

// Confirmacion propia en vez de window.confirm: dentro de la ventana pywebview
// los dialogos nativos del navegador no son confiables, y esto guarda borrados
// irreversibles (una reunion se lleva transcripcion, minuta y notas).
function confirmDialog(message, { confirmLabel = 'Borrar', danger = true } = {}) {
    return new Promise((resolve) => {
        const overlay = document.createElement('div');
        overlay.className = 'fixed inset-0 bg-black/40 z-[70] flex items-center justify-center p-4';
        overlay.innerHTML = `
            <div class="ps-card w-full max-w-sm" style="box-shadow:var(--shadow-modal)" role="alertdialog" aria-modal="true">
                <p class="text-sm text-[var(--text-secondary)] leading-relaxed">${esc(message)}</p>
                <div class="flex justify-end gap-2 mt-6">
                    <button data-act="cancel" class="ps-btn ps-btn-ghost">Cancelar</button>
                    <button data-act="ok" class="ps-btn ${danger ? 'ps-btn-danger' : 'ps-btn-primary'}">${esc(confirmLabel)}</button>
                </div>
            </div>`;

        const done = (value) => {
            document.removeEventListener('keydown', onKey);
            overlay.remove();
            resolve(value);
        };
        const onKey = (e) => {
            if (e.key === 'Escape') done(false);
            if (e.key === 'Enter') done(true);
        };

        overlay.addEventListener('click', (e) => {
            if (e.target === overlay) done(false);
            const act = e.target.closest('[data-act]')?.dataset.act;
            if (act === 'ok') done(true);
            if (act === 'cancel') done(false);
        });
        document.addEventListener('keydown', onKey);
        document.body.appendChild(overlay);
        overlay.querySelector('[data-act="ok"]').focus();
    });
}
