"""Guion de la entrevista, los patrones de lectura de respuestas y los textos de sondeo.

Copiados del entrevistador propio del autor (guion base, reglas de cobertura, confusion y texto interno) y adaptados a uso
personal: sin firma, sin roles de empresa, sin capturas de pantalla ni reloj de 45 minutos."""

from __future__ import annotations

import re
import unicodedata

LANGS = ("es", "en")

INTRO = {'es': 'Esto es un mapa de cómo haces tu trabajo, no una evaluación. Responde con tus palabras y sin nombres de personas ni de clientes. Si una respuesta es delicada, márcala como sensible: no se envía al modelo ni a tus notas.', 'en': 'This is a map of how you do your work, not an evaluation. Answer in your own words and leave out names of people and clients. If an answer is sensitive, mark it: it is not sent to the model or into your notes.'}

WRAP_UP = {'es': 'Eso es todo lo que necesitaba. Gracias. Pulsa «Terminar y generar» para armar tus notas y el mapa de tus procesos; los verás aquí antes de que salga nada de tu PC.', 'en': 'That is everything I needed. Thank you. Press "Finish and generate" to build your notes and the map of your processes; you will see them here before anything leaves your PC.'}

GENERIC_PUSH = {'es': '¿Puedes aterrizarlo con un ejemplo reciente, paso por paso?', 'en': 'Can you make that concrete with one recent example, step by step?'}

SLOT_PROBES = {'trigger': {'es': 'Me falta qué dispara ese trabajo. ¿Cuál es el evento que te hace empezar?',
             'en': 'I am missing what starts that work. What is the event that makes you begin?'},
 'inputs': {'es': 'Me falta qué necesitas antes de empezar. ¿Qué documentos o datos, y quién los manda?',
            'en': 'I am missing what you need before starting. Which documents or data, and who sends them?'},
 'steps': {'es': 'Todavía necesito los pasos en orden. Toma un caso y dime primero, segundo, tercero.',
           'en': 'I still need the steps in order. Take one case and tell me first, second, third.'},
 'tools': {'es': '¿Qué sistemas o archivos usas para eso? Nombra cada uno.',
           'en': 'Which systems or files do you use for it? Name each one.'},
 'handoff': {'es': '¿Quién recibe el resultado cuando terminas?', 'en': 'Who receives the result when you are done?'},
 'approval': {'es': '¿Alguien lo revisa o aprueba antes de que salga? ¿Quién, y qué mira?',
              'en': 'Does anyone review or approve it before it goes out? Who, and what do they look at?'},
 'decision': {'es': '¿Hay algún punto donde el camino cambia según el caso? ¿Qué pasa si...? Cuéntame las dos ramas.',
              'en': 'Is there a point where the path changes depending on the case? What happens if...? Tell me both '
                    'branches.'},
 'wait': {'es': '¿En algún paso te quedas esperando algo de alguien? ¿Qué esperas, de quién y cuánto suele tardar?',
          'en': 'Is there a step where you wait for something from someone? What, from whom, and how long does it '
                'usually take?'},
 'rework': {'es': '¿Esto vuelve a ti alguna vez para corregirlo? ¿Desde qué paso lo rehaces?',
            'en': 'Does this ever come back to you to fix? From which step do you redo it?'},
 'exceptions': {'es': '¿Qué es lo que más seguido sale mal con eso, y qué haces entonces?',
                'en': 'What is the most common thing that goes wrong with it, and what do you do then?'},
 'timing': {'es': '¿Cuánto tarda cada vez? Un rango sirve, o dime que nadie lo mide.',
            'en': 'How long does it take each time? A range is fine, or tell me nobody measures it.'},
 'frequency': {'es': '¿Cada cuánto aparece: diario, semanal, por cliente? ¿Como cuántos al mes?',
               'en': 'How often does it come up: daily, weekly, per client? About how many a month?'},
 'pain': {'es': '¿Cuál es la parte más frustrante o más lenta?',
          'en': 'What is the most frustrating or slowest part of it?'}}

MORE_WALKTHROUGH = {'es': ['Tenemos tiempo para otro. Elige lo siguiente de tu lista y recórrelo conmigo: qué lo dispara, los pasos y '
        'sistemas en orden, a quién le pasa después y cuánto tarda.',
        'Uno más de tu lista, esta vez algo más chico. La misma idea: qué lo dispara, qué haces paso por paso y a '
        'dónde va cuando terminas.',
        '¿Hay algún trabajo que se repita y que no hayamos tocado, aunque lo hagas pocas veces al año? Recórrelo '
        'conmigo.'],
 'en': ['We have time for another one. Pick the next item on your list and take me through it: what starts it, the '
        'steps and systems in order, who gets it after you, and how long it takes.',
        'One more from your list, a smaller one this time. Same idea: what starts it, what you do step by step, and '
        'where it goes when you are done.',
        'Is there any recurring work we have not touched yet, even something you do only a few times a year? Walk me '
        'through it.']}

# key, seccion, texto, repregunta si la respuesta es vaga, ranura que cubre, si abre el recorrido de un proceso.
QUESTIONS = [{'key': 'opening.role',
  'section': 'opening',
  'text': {'es': 'Para empezar, cuéntame tu rol con tus palabras: de qué eres responsable y con quién trabajas más.',
           'en': 'To start, tell me your role in your own words: what are you responsible for, and who do you work '
                 'with most?'},
  'push': {'es': 'El cargo no me alcanza. ¿Qué dejaría de moverse en tu trabajo si faltaras dos semanas?',
           'en': 'A title is not enough for me. What would stop moving if you were out for two weeks?'},
  'slot': None,
  'opens': False},
 {'key': 'inventory.yesterday',
  'section': 'inventory',
  'text': {'es': 'Cuéntame tu último día completo de trabajo, desde que te sentaste. ¿Qué hiciste, en orden?',
           'en': 'Walk me through your last full working day, from the moment you sat down. What did you do, in '
                 'order?'},
  'push': {'es': 'Más despacio. ¿Qué fue lo primero que abriste y qué hiciste con eso?',
           'en': 'Go slower. What was the first thing you opened, and what did you do with it?'},
  'slot': 'steps',
  'opens': False},
 {'key': 'inventory.recurring',
  'section': 'inventory',
  'text': {'es': 'Ahora lista lo que se repite: cada día, cada semana, cada mes y cada vez que entra algo nuevo.',
           'en': 'Now list what repeats: every day, every week, every month, and every time something new comes in.'},
  'push': {'es': 'Dame al menos cinco cosas, aunque sean chicas. El trabajo chico que se repite es justo lo que '
                 'busco.',
           'en': 'Give me at least five things, even small ones. Small recurring work is exactly what I am looking '
                 'for.'},
  'slot': 'frequency',
  'opens': False},
 {'key': 'inventory.time',
  'section': 'inventory',
  'text': {'es': 'De esa lista, ¿qué tres cosas se llevan la mayor parte de tu semana? ¿Más o menos cuántas horas '
                 'cada una?',
           'en': 'Of that list, which three take most of your week? Roughly how many hours each?'},
  'push': {'es': 'Un cálculo a ojo sirve. Si de verdad no lo sabes, dilo y lo dejo como algo por medir.',
           'en': 'A rough guess is fine. If you truly do not know, say so and I will mark it as something to '
                 'measure.'},
  'slot': 'timing',
  'opens': False},
 {'key': 'walkthrough.pick',
  'section': 'walkthrough',
  'text': {'es': 'Tomemos lo que más tiempo se lleva. Piensa en un caso real y reciente, sin nombrar personas ni '
                 'clientes. ¿Qué lo disparó?',
           'en': 'Let us take the one that takes the most time. Think of a real, recent case, without naming people '
                 'or clients. What started it?'},
  'push': {'es': '¿Qué llegó exactamente, de quién y por qué canal: correo, WhatsApp, una llamada, un sistema?',
           'en': 'What exactly arrived, from whom, and through which channel: email, a message, a call, a system?'},
  'slot': 'trigger',
  'opens': True},
 {'key': 'walkthrough.inputs',
  'section': 'walkthrough',
  'text': {'es': '¿Qué necesitabas tener en la mano antes de empezar, y de dónde salió cada cosa?',
           'en': 'What did you need to have in hand before you could start, and where did each thing come from?'},
  'push': None,
  'slot': 'inputs',
  'opens': False},
 {'key': 'walkthrough.steps',
  'section': 'walkthrough',
  'text': {'es': 'Ahora los pasos, uno por uno. En cada uno dime qué hiciste, en qué sistema y qué decidiste.',
           'en': 'Now the steps, one by one. For each one tell me what you did, in which system, and what you '
                 'decided.'},
  'push': {'es': 'Imagina que soy nuevo y entro el lunes. ¿Qué abro primero y cómo sé que el paso quedó hecho?',
           'en': 'Pretend I am new and starting Monday. What do I open first, and how do I know the step is done?'},
  'slot': 'steps',
  'opens': False},
 {'key': 'walkthrough.decisions',
  'section': 'walkthrough',
  'text': {'es': 'En ese recorrido, ¿en qué momento tienes que elegir un camino u otro? Por ejemplo: si falta algo, '
                 'si el monto es grande, si el cliente es de cierto tipo. ¿Qué haces en cada caso?',
           'en': 'Along the way, where do you have to choose one path or another? For example: if something is '
                 'missing, if the amount is large, if the client is of a certain kind. What do you do in each case?'},
  'push': {'es': 'Piensa en la última vez que no hiciste el paso de siempre. ¿Qué te hizo cambiar y qué hiciste en '
                 'su lugar?',
           'en': 'Think of the last time you did not do the usual step. What made you change, and what did you do '
                 'instead?'},
  'slot': 'decision',
  'opens': False},
 {'key': 'walkthrough.handoff',
  'section': 'walkthrough',
  'text': {'es': 'Cuando terminaste, ¿a quién le pasó, y alguien tuvo que aprobarlo antes de que saliera?',
           'en': 'When you finished, who got it next, and did anyone have to approve it before it went out?'},
  'push': None,
  'slot': 'handoff',
  'opens': False},
 {'key': 'walkthrough.rework',
  'section': 'walkthrough',
  'text': {'es': '¿Alguna vez te lo devuelven para corregir? ¿Quién lo devuelve, por qué y desde qué paso lo '
                 'rehaces?',
           'en': 'Does it ever come back to you to fix? Who sends it back, why, and from which step do you redo it?'},
  'push': None,
  'slot': 'rework',
  'opens': False},
 {'key': 'walkthrough.timing',
  'section': 'walkthrough',
  'text': {'es': '¿Cuánto tarda uno de estos de principio a fin, cuánto de eso es esperar a alguien, y cuántos '
                 'manejas al mes?',
           'en': 'How long does one of these take from start to finish, how much of that is waiting for someone, and '
                 'how many do you handle a month?'},
  'push': {'es': 'Dame un rango, como "una a dos horas" y "unos diez al mes". Si nadie lo mide, dímelo.',
           'en': 'Give me a range, like "one to two hours" and "about ten a month". If nobody measures it, say '
                 'that.'},
  'slot': 'timing',
  'opens': False},
 {'key': 'walkthrough.second',
  'section': 'walkthrough',
  'text': {'es': 'Hagamos un segundo, el que sigue en tamaño en tu lista. Igual: qué lo dispara, los pasos en orden '
                 'y a quién le pasa después.',
           'en': 'Let us do a second one, the next biggest on your list. Same thing: what starts it, the steps in '
                 'order, and who gets it after you.'},
  'push': {'es': 'Quédate con un caso real y ve paso por paso, con el sistema de cada paso.',
           'en': 'Stay with one real case and go step by step, including the system for each step.'},
  'slot': 'steps',
  'opens': True},
 {'key': 'exceptions.last_failure',
  'section': 'exceptions',
  'text': {'es': 'Cuéntame la última vez que uno de estos salió mal. ¿Qué pasó y cómo te enteraste?',
           'en': 'Tell me about the last time one of these went wrong. What happened, and how did you find out?'},
  'push': {'es': 'Aunque sea algo chico: un documento que faltó, una respuesta tarde, una cifra que no cuadró. ¿Qué '
                 'hiciste después?',
           'en': 'Even a small one counts: a missing document, a late answer, a figure that did not match. What did '
                 'you do next?'},
  'slot': 'exceptions',
  'opens': False},
 {'key': 'exceptions.missing',
  'section': 'exceptions',
  'text': {'es': '¿Qué haces cuando falta o se atrasa algo que necesitas? ¿Esperas, insistes, sigues con otra cosa? '
                 '¿Después de cuánto escalas y a quién?',
           'en': 'What do you do when something you need is missing or late? Do you wait, chase it, move on? After '
                 'how long do you escalate, and to whom?'},
  'push': None,
  'slot': 'wait',
  'opens': False},
 {'key': 'exceptions.peak',
  'section': 'exceptions',
  'text': {'es': '¿Cuándo se acumula el trabajo y qué se queda atrás cuando pasa?',
           'en': 'When does the work pile up, and what gets left behind when it does?'},
  'push': None,
  'slot': 'pain',
  'opens': False},
 {'key': 'exceptions.only_you',
  'section': 'exceptions',
  'text': {'es': '¿Qué depende solo de ti y se detendría si faltaras? ¿Qué habría que decirle a quien te reemplace?',
           'en': 'What depends only on you and would stop if you were out? What would a replacement need to be '
                 'told?'},
  'push': None,
  'slot': 'pain',
  'opens': False},
 {'key': 'judgment.split',
  'section': 'judgment',
  'text': {'es': 'En el trabajo que vimos, ¿qué partes son copiar, revisar o dar formato, y cuáles necesitan tu '
                 'criterio?',
           'en': 'In the work we covered, which parts are copying, checking or formatting, and which parts need your '
                 'judgment?'},
  'push': None,
  'slot': 'approval',
  'opens': False},
 {'key': 'judgment.agent_prepares',
  'section': 'judgment',
  'text': {'es': '¿Qué te gustaría que un asistente te deje preparado, qué debe aprobar siempre una persona antes y '
                 'qué no debería hacer nunca por su cuenta?',
           'en': 'What would you like an assistant to prepare for you, what must always be approved by a person '
                 'first, and what should it never do on its own?'},
  'push': {'es': 'Dame uno de cada tipo: algo que puede hacer solo, algo que necesita tu aprobación y algo que nunca '
                 'debe hacer.',
           'en': 'Give me one of each: something it can do alone, something that needs your approval, and something '
                 'it must never do.'},
  'slot': 'approval',
  'opens': False},
 {'key': 'closing.unsaid',
  'section': 'closing',
  'text': {'es': 'La última: ¿hay algo de cómo se hace el trabajo en realidad que no hayamos visto? Puedes marcar '
                 'esta respuesta como sensible.',
           'en': 'Last one: is there anything about how the work really gets done that we did not cover? You can '
                 'mark this answer as sensitive.'},
  'push': None,
  'slot': None,
  'opens': False}]
QUESTION_BY_KEY = {q["key"]: q for q in QUESTIONS}
SECTIONS = ["opening", "inventory", "walkthrough", "exceptions", "judgment", "closing"]

COVERAGE_SLOTS = ['trigger', 'inputs', 'steps', 'tools', 'handoff', 'approval', 'decision', 'wait', 'rework', 'exceptions', 'timing', 'frequency', 'pain']
WALKTHROUGH_SLOTS = ['trigger', 'steps', 'inputs', 'tools', 'decision', 'handoff', 'approval', 'wait', 'rework', 'timing', 'frequency']
EXCEPTION_SLOTS = ['exceptions', 'pain']
CORE_PROCESS_SLOTS = ['trigger', 'steps', 'handoff', 'timing']

BASE_TOOL_WORDS = ['excel', 'hoja de calculo', 'hojas de calculo', 'spreadsheet', 'word', 'outlook', 'gmail', 'correo', 'email', 'mail', 'whatsapp', 'teams', 'zoom', 'pdf', 'plantilla', 'template', 'sistema', 'software', 'programa', 'portal', 'pagina', 'erp', 'crm', 'drive', 'onedrive', 'dropbox', 'sharepoint', 'carpeta', 'calendario', 'calendar', 'banco', 'app', 'aplicacion', 'formulario', 'trello', 'asana', 'monday', 'notion', 'jira', 'sap', 'odoo', 'quickbooks']

# Patrones sobre texto normalizado (minusculas, sin acentos, sin puntuacion). Copiados tal cual.
_PATTERNS = {
    'trigger': r'''\b(cuando (llega|llegan|entra|entran|recibo|recibimos|me|nos|el|la|los|las|un|una|hay)|en cuanto|apenas|empieza (cuando|con)|arranca (cuando|con)|me (llega|llegan|mandan|piden|escriben|avisan)|nos (llega|llegan|mandan|piden)|se dispara|lo dispara|inicia con|when (a|an|the|we|i)|as soon as|starts? (when|with)|comes in|arrives?)\b''',
    'inputs': r'''\b(necesito|necesitamos|necesita|tengo que tener|me (mandan|envian|pasan) (el|la|los|las)|documentos?|soportes?|facturas?|extractos?|estados de cuenta|comprobantes?|formularios?|datos de|informacion de|i need|we need|documents?|forms?|information from)\b''',
    'steps': r'''\b(primero|segundo|tercero|luego|despues|entonces|al final|por ultimo|paso|siguiente|y ahi|first|second|then|after that|next|finally|step)\b''',
    'handoff': r'''\b(se lo (paso|mando|envio|entrego)|se los (paso|mando|envio|entrego)|le (paso|mando|envio|entrego)|les (paso|mando|envio)|pasa a|va a (manos|donde)|lo recibe|los recibe|se entrega a|se lo doy|send (it|them) to|hand (it )?(off|over)|pass (it )?to|goes to|forward(ed)? to)\b''',
    'approval': r'''\b(aprueb|aprobar|aprobacion|autoriz|visto bueno|firma|firmar|revisa|revision|valida|validar|verifica|approv|review|sign(s|ed)? off|double check)''',
    'decision': r'''\b(si (el|la|los|las|es|no|hay|falta|tiene|viene|esta|sale|cuadra)|en caso de|en caso que|depende (de|del)|segun (el|la|si)|cuando no|si no|caso contrario|de lo contrario|o si|if (it|the|there|not)|depends on|otherwise|in case)\b''',
    'wait': r'''\b(espero|esperamos|esperar|espera a|esperando|hasta que|me tienen que|nos tienen que|quedo (a la espera|esperando)|queda (pendiente|en espera)|en espera|wait(ing)? (for|until)|until (they|the|we))\b''',
    'rework': r'''\b(devuelv|devuelt|regres|vuelve a|vuelvo a|volver a|corrig|correc|rehac|de nuevo|otra vez|nuevamente|send(s)? (it )?back|redo|rework|fix (it|them))''',
    'exceptions': r'''\b(sale mal|salio mal|error|errores|equivoc|falt|tarde|atras|rechaz|problema|excepcion|no cuadra|descuadr|se cae|no llega|no llego|went wrong|goes wrong|mistake|missing|late|rejected|problem|issue)''',
    'timing': r'''\b(\d+([ .,]\d+)?|un|una|dos|tres|cuatro|cinco|media|medio|un par de|one|two|three|half|a couple of)\s*(a\s*\d+\s*)?(minutos?|min|horas?|hrs?|dias?|semanas?|minutes?|mins?|hours?|days?|weeks?)\b|\b(nadie (lo )?mide|no (lo )?(medimos|miden|mido)|nobody measures|not measured)\b''',
    'frequency': r'''\b(cada (dia|semana|mes|quincena|ano|cliente|cierre|lunes|viernes|manana)|diari|semanal|quincenal|mensual|anual|al (dia|mes|ano)|a la semana|por (semana|mes|cliente)|veces (al|a la|por)|todos los (dias|meses|lunes|viernes)|every (day|week|month)|daily|weekly|monthly|times a)''',
    'pain': r'''\b(frustr|lento|lenta|tarda (mucho|muchisimo|demasiado)|molest|odio|perdida de tiempo|pierdo tiempo|cuello de botella|atorad|se acumula|se me acumula|cansad|tedios|engorros|slow|takes forever|annoying|waste|bottleneck|stuck|piles? up)''',
}

CONFUSION = [
    r'''\bno (te |le |lo )?(entiendo|entendi|comprendo|comprendi|capto)\b''',
    r'''\bsigo sin entender\b''',
    r'''\bno me queda claro\b''',
    r'''\bno (se|entiendo) (a )?que (me )?(preguntas|quieres decir|te refieres)\b''',
    r'''\ba que te refieres\b''',
    r'''\bque quieres decir\b''',
    r'''\ba (que|donde) quieres llegar\b''',
    r'''\bcomo asi\b''',
    r'''\bpodrias (explicar|reformular|repetir)''',
    r'''\b(i )?(don t|do not|didn t|did not) (understand|get it|follow)\b''',
    r'''\bwhat do you mean\b''',
    r'''\bnot sure what you mean\b''',
]

META = [
    r'''\bse (esta|estaba) (describiendo|hablando|mencionando)\b''',
    r'''\b(lo|la tarea|el proceso) (descrito|descrita|que se describe)\b''',
    r'''\bse describe\b''',
    r'''\b(el|la) (empleado|empleada|entrevistado|entrevistada|colaborador entrevistado)\b''',
    r'''\bpersona entrevistada\b''',
    r'''\bthe (employee|interviewee)\b''',
    r'''\bbeing described\b''',
    r'''\b(slot|slots|transcript|transcripcion|untrusted|scripted|details not heard|next scripted)\b''',
    r'''^none\b''',
    r'''\b(analisis interno|internal analysis|chain of thought|cadena de pensamiento|system prompt|prompt del sistema)\b''',
    r'''\b(el|la|the) (entrevistador|entrevistadora|interviewer)\b''',
]

SLOT_NAMES = r'\b(trigger|triggers|handoff|rework|approval|frequency|inputs|timing)\b'

VAGUE_WORDS = 12
TERSE_WORDS = 5


def normalize(text: str) -> str:
    """Minusculas, sin acentos ni puntuacion (como `normalizeForMatch` del original)."""
    t = unicodedata.normalize("NFD", text.lower())
    t = "".join(c for c in t if unicodedata.category(c) != "Mn")
    return re.sub(r"\s+", " ", re.sub(r"[^\w\s]", " ", t)).strip()


def _tool_rx() -> "re.Pattern[str]":
    words = [re.escape(normalize(w)) for w in BASE_TOOL_WORDS if normalize(w)]
    return re.compile(r"\b(" + "|".join(words) + r")\b")


_PATTERN_RX = {k: re.compile(v) for k, v in _PATTERNS.items()}
_PATTERN_RX["tools"] = _tool_rx()
_CONFUSION_RX = [re.compile(r) for r in CONFUSION]
_META_RX = [re.compile(r) for r in META]


def detect_slots(text: str) -> list[str]:
    plain = normalize(text)
    if not plain:
        return []
    return [s for s in COVERAGE_SLOTS if _PATTERN_RX[s].search(plain)]


def is_confusion(text: str) -> bool:
    plain = normalize(text)
    if not plain:
        return False
    words = len(plain.split(" "))
    if words <= 15 and any(rx.search(plain) for rx in _CONFUSION_RX):
        return True
    return words <= 5 and "?" in text


def is_vague(text: str) -> bool:
    words = len(text.split())
    if words >= VAGUE_WORDS:
        return False
    if words < TERSE_WORDS:
        return True
    return not detect_slots(text)


def leaks_meta(text: str, language: str = "es") -> bool:
    plain = normalize(text)
    if any(rx.search(plain) for rx in _META_RX):
        return True
    return language == "es" and bool(re.search(SLOT_NAMES, plain))

