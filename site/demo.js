const query = new URLSearchParams(location.search);
const spanish = (query.get('lang') || navigator.language).toLowerCase().startsWith('es');
const language = document.querySelector('#language');
document.documentElement.lang = spanish ? 'es' : 'en';
if (spanish) {
  document.title = 'Plainspoken — Dictado y notas de reunión para Windows, macOS y Linux';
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

// Avoid guessing Mac processor type. Keep every package visible.
const ua = navigator.userAgent;
const platform = navigator.userAgentData?.platform || navigator.platform || '';
const mobile = /Android|iPhone|iPad|iPod/i.test(ua) ||
  (platform === 'MacIntel' && navigator.maxTouchPoints > 1);
const system = mobile ? '' :
  /Win/i.test(platform) && /Win64|x64|WOW64/i.test(ua) && !/ARM/i.test(ua) ? 'windows' :
  /Linux/i.test(platform) && /x86_64|x64/i.test(ua) && !/CrOS|Android/i.test(ua) ? 'linux' : '';
const cta = document.querySelector('.cta');
if (system) {
  const card = document.querySelector('#download-' + system);
  card.classList.add('recommended');
  const name = card.querySelector('h3').textContent;
  cta.textContent = (spanish ? 'Descargar para ' : 'Download for ') + name + ' ↓';
  cta.href = card.querySelector('.get').href;
  const all = document.createElement('a');
  all.href = '#setup';
  all.style.cssText = 'display:block;width:fit-content;margin-top:13px;font-size:15px';
  all.textContent = spanish ? 'Otros sistemas e instrucciones' : 'Other platforms and setup';
  cta.after(all);
} else if (!mobile && /Mac/i.test(platform)) {
  cta.textContent = spanish ? 'Ver descargas para Mac ↓' : 'See Mac downloads ↓';
}
