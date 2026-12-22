const query = new URLSearchParams(location.search);
const spanish = (query.get('lang') || navigator.language).toLowerCase().startsWith('es');
const language = document.querySelector('#language');
document.documentElement.lang = spanish ? 'es' : 'en';
if (spanish) {
  document.title = 'Plainspoken — Dictado y notas de reunión para Windows';
  language.textContent = 'EN';
  language.lang = 'en';
}
language.href = '?lang=' + (spanish ? 'en' : 'es') + location.hash;
const examples = spanish ? [
  ['“hola Ana eh pasamos el standup a las diez de mañana”', 'Texto en el chat', 'Hola, Ana. ¿Pasamos el standup a las diez de mañana?'],
  ['“salimos el lunes y Luis les manda el enlace el viernes”', 'Minuta', 'Lanzamiento el lunes. Luis enviará el enlace el viernes.'],
  ['“cuando llega un pedido reviso el stock y si hay lo envío”', 'Mapa del proceso', 'Recibir pedido → Revisar stock → Enviar si hay existencias.']
] : [
  ['“hey Ana um can we move the standup to ten tomorrow”', 'Pasted into chat', 'Hey Ana, can we move the standup to ten tomorrow?'],
  ['“so we launch on Monday and Luis can you send the link Friday yeah I can”', 'Meeting notes', 'Launch on Monday. Luis will send the link on Friday.'],
  ['“when an order comes in I check our stock and if we have it I ship it”', 'Process map', 'Receive order → Check stock → Ship if available.']
];

const buttons = document.querySelectorAll('.choices button');
function showExample(index, animate = false) {
  const motion = animate && !matchMedia('(prefers-reduced-motion: reduce)').matches;
  buttons.forEach((button, i) => button.setAttribute('aria-pressed', String(i === index)));
  const [speech, kind, output] = examples[index];
  document.querySelector('#speech').textContent = speech;
  document.querySelector('#kind').textContent = kind;
  document.querySelector('#output').textContent = output;
  document.querySelector('.tape b').textContent = '0' + (index + 1) + ' / 03';
  const wave = document.querySelector('#wave');
  wave.replaceChildren();
  for (let i = 0; i < 84; i++) {
    const bar = document.createElement('i');
    const x = i + index * 7;
    const amplitude = Math.sin(i * Math.PI / 84) * Math.sin(x * .19) * Math.cos(x * 1.93);
    bar.style.height = (6 + 92 * Math.abs(amplitude)) + '%';
    wave.append(bar);
    if (motion && bar.animate) {
      bar.animate([{transform:'scaleY(.1)'}, {transform:'scaleY(1)'}], {duration:270, delay:i * 3, fill:'backwards'});
    }
  }
}
buttons.forEach((button, i) => button.addEventListener('click', () => {
  showExample(i, true);
}));
showExample(0);

document.querySelector('#copy').addEventListener('click', async () => {
  const code = document.querySelector('.command code');
  const status = document.querySelector('[role=status]');
  try {
    await navigator.clipboard.writeText(code.textContent);
    status.textContent = spanish ? 'Comando copiado.' : 'Command copied.';
  } catch {
    const range = document.createRange();
    range.selectNodeContents(code);
    const selection = window.getSelection();
    selection.removeAllRanges();
    selection.addRange(range);
    status.textContent = spanish ? 'Pulsa Ctrl + C para copiar.' : 'Press Ctrl + C to copy.';
  }
});
