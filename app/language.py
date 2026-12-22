"""Languages: detection, opt-out wording, writing guidance and message checks.

Country never decides language. Detection uses the page's own lang attribute
and the words in the text; a person can always correct it (language_source
becomes 'manual' and detection no longer overrides it).

Adding a language: add it to the languages table, then add its stop words,
opt-out line and guidance below. Nothing else in the app changes.

Two-language emails (owner decision 2026-12-20): an email in a language listed in
TRANSLATED_INTO carries a full translation under the original, after the line
"— English version —" (Brazil: Portuguese, then English). The opt-out line comes in
both languages. Checks read the language of the part above that line.
"""
from __future__ import annotations

import re
import unicodedata

STOPWORDS: dict[str, set[str]] = {
    "en": {"the", "and", "for", "with", "our", "your", "you", "are", "from", "this", "that",
           "we", "travel", "tours", "about", "contact", "of", "to", "in", "is"},
    "es": {"el", "la", "los", "las", "y", "para", "con", "nuestro", "nuestros", "su", "sus",
           "viajes", "que", "del", "una", "por", "somos", "usted", "es", "en", "de"},
    "it": {"il", "lo", "gli", "le", "e", "per", "con", "nostro", "nostri", "che", "della",
           "dei", "viaggi", "una", "siamo", "sono", "è", "di", "in", "un"},
    "pt": {"não", "você", "vocês", "nós", "do", "da", "dos", "das", "nosso", "nossa", "nossos", "nossas",
           "com", "em", "uma", "também", "são", "está", "agência", "viagens", "pelo", "pela", "ao", "seu", "sua"},
    "ar": set(),  # detected by script
}

# Languages whose emails carry a translation underneath, and the heading line that separates them.
TRANSLATED_INTO: dict[str, str] = {"pt": "en"}
TRANSLATION_HEADING = {"en": "— English version —"}
_HEADING_RE = re.compile(r"^[ \t]*[—–-]+[ \t]*English version[ \t]*[—–-]+[ \t]*$", re.IGNORECASE | re.MULTILINE)

OPT_OUT: dict[str, str] = {
    "en": "If you would rather not hear from us again, simply reply \"unsubscribe\" and we will not contact you again.",
    "es": "Si prefiere no recibir más mensajes nuestros, responda «baja» y no volveremos a escribirle.",
    "it": "Se preferisce non ricevere altri messaggi, risponda «cancellami» e non la contatteremo più.",
    "ar": "إذا كنت تفضّل عدم تلقي رسائل منا مرة أخرى، يُرجى الرد بكلمة «إلغاء» ولن نتواصل معك مجددًا.",
    "pt": "Se preferir não receber mais mensagens nossas, basta responder «sair» e não voltaremos a escrever.",
}

GUIDANCE: dict[str, str] = {
    "en": "Write in clear, warm British/international business English. Short paragraphs, no hype.",
    "es": ("Escribe en español nativo y profesional. Trata al lector de usted (al equipo, de ustedes) "
           "y el saludo termina en dos puntos ('Estimado equipo de X:'). Adapta el registro: "
           "España usa 'agencia de viajes', 'turoperador'; en Latinoamérica es habitual 'operador "
           "turístico'. Nada de traducciones literales del inglés ni anglicismos innecesarios."),
    "it": ("Scrivi in italiano nativo e professionale. A un'agenzia o a un team dai del voi, dall'inizio alla "
           "fine ('vi', 'vostro', 'vorreste'); il Lei solo a una persona indicata per nome. Apertura cortese "
           "(es. 'Gentile ...'), tono caldo ma sobrio, frasi naturali, mai traduzioni letterali "
           "dall'inglese."),
    "ar": "اكتب بالعربية الفصحى المهنية بأسلوب مهذب وموجز، دون ترجمة حرفية من الإنجليزية.",
    "pt": ("Escreva em português do Brasil, nativo e profissional (nunca português de Portugal). Abertura "
           "cordial como 'Prezada equipe da X,' e trate o leitor por 'você'. Tom caloroso e direto, frases "
           "naturais, sem traduções literais do inglês. Não diga que a OceanAir tem equipe que fala "
           "português."),
}

# How the seller introduces themselves in a first email: who they are, then what they can do for the partner.
# The wording is the owner's (2026-12-22) and code puts it in, never the AI: it is the only sentence about price
# an email may carry without a quotation. `without_approved_wording` takes exactly these sentences out before the
# price and hype checks, so any other wording about prices is still stopped.
INTRODUCES_AS = {      # a seller whose job title is Operations Director
    "en": "I am {name}, Operations Director at OceanAir Travels in Dubai.",
    "es": "Soy {name} y dirijo las operaciones de OceanAir Travels en Dubái.",
    "it": "Sono {name} e dirigo le operazioni di OceanAir Travels a Dubai.",
    "ar": "أنا {name}، وأدير العمليات في OceanAir Travels بدبي.",
    "pt": "Sou {name} e dirijo as operações da OceanAir Travels em Dubai.",
}
INTRODUCES_PLAINLY = {     # any other job title
    "en": "I am {name} from OceanAir Travels in Dubai.",
    "es": "Soy {name}, de OceanAir Travels en Dubái.",
    "it": "Sono {name} di OceanAir Travels a Dubai.",
    "ar": "أنا {name} من OceanAir Travels بدبي.",
    "pt": "Sou {name}, da OceanAir Travels em Dubai.",
}
OFFERS_HELP = {
    "en": "I can help you get the best service at a reasonable price.",
    "es": "Puedo ayudarles a conseguir el mejor servicio a un precio razonable.",
    "it": "Posso aiutarvi a ottenere il miglior servizio a un prezzo ragionevole.",
    "ar": "يسعدني أن أساعدكم في الحصول على أفضل خدمة بسعر معقول.",
    "pt": "Posso ajudar vocês a conseguir o melhor serviço por um preço razoável.",
}


def introduction(language: str, name: str, job_title: str | None = "") -> str:
    """The seller's approved introduction, in the email's language."""
    who = INTRODUCES_AS if "operations director" in (job_title or "").lower() else INTRODUCES_PLAINLY
    return f"{(who.get(language) or who['en']).format(name=name)} {OFFERS_HELP.get(language) or OFFERS_HELP['en']}"


def without_approved_wording(text: str | None) -> str:
    """The text without the approved "best service at a reasonable price" sentence."""
    for sentence in OFFERS_HELP.values():
        text = re.sub(r"\s+".join(map(re.escape, sentence.split())), "", text or "")
    return text or ""


def _sequences(text: str, n: int = 5) -> set[tuple[str, ...]]:
    words = re.findall(r"\w+", without_approved_wording(text).lower())
    return {tuple(words[i:i + n]) for i in range(len(words) - n + 1)}


def shared_wording(text: str, other: str) -> float:
    """How much of `text` is also in `other`, 0 to 1: the share of its five-word sequences found there."""
    mine = _sequences(text)
    return len(mine & _sequences(other)) / len(mine) if mine else 0.0


# Always an opt-out, wherever they appear in the reply.
UNSUBSCRIBE_PHRASES = [
    "unsubscribe", "remove me", "stop emailing", "do not contact", "don't contact",
    "darme de baja", "dar de baja", "darse de baja", "no me escriban", "no deseo recibir",
    "eliminar de su lista", "elimínenme",
    "cancellami", "disiscrivimi", "non scrivetemi", "rimuovetemi", "non desidero ricevere",
    "إلغاء الاشتراك", "لا ترسلوا",
    "descadastrar", "descadastre", "cancelar inscrição", "cancelar a inscrição", "remover da lista",
    "removam meu", "não quero receber", "não desejo receber", "não me escrevam", "parem de enviar",
]
# The single words our opt-out lines ask for. They also occur in normal business
# text ("temporada baja", "cancel the booking"), so they count only in a short reply.
UNSUBSCRIBE_KEYWORDS = ["baja", "stop", "إلغاء", "sair"]
OUT_OF_OFFICE = ["out of office", "automatic reply", "auto-reply", "autoreply",
                 "fuera de la oficina", "respuesta automática", "fuori ufficio",
                 "risposta automatica", "assente", "ausente", "رد تلقائي",
                 "fora do escritório", "resposta automática", "mensagem automática"]
NOT_INTERESTED = ["not interested", "no estamos interesados", "no nos interesa",
                  "non siamo interessati", "non ci interessa", "غير مهتمين",
                  "não temos interesse", "não estamos interessados", "não nos interessa"]

# Words that mean the text talks money or terms: such messages need the owner.
COMMERCIAL_RE = re.compile(
    r"(\b(AED|EUR|USD|GBP|SAR|QAR|EGP|MAD|BRL)\b|[€$£]|\d+\s?%|\bdirhams?\b|\beuros?\b|\breais\b|"
    r"\b(discount|descuento|sconto|desconto|prices?|precios?|prezz[oi]|pre[çc]os?|rates?|tarifas?|tariff[ae]|"
    r"commission|comisi[oó]n|commissione|comiss[aã]o|comiss[oõ]es|net\s+rates?|netas?|nett[ae]|l[ií]quidas?|"
    r"quote|quotation|cotizaci[oó]n|cota[çc][aã]o|presupuesto|or[çc]amento|preventivo|offerta\s+economica)\b|"
    r"خصم|سعر|أسعار)", re.IGNORECASE)

# Claims the AI must never make on its own.
FORBIDDEN_CLAIMS_RE = re.compile(
    r"\b(reviews?|reseñas?|recensioni|valoraciones|avalia[çc][oõ]es|stars?|estrelas?|estrellas|stelle|"
    r"tripadvisor|michelin|award|premio|pr[êe]mios?|premiad[oa]|guaranteed availability|"
    r"disponibilidad garantizada|disponibilità garantita|disponibilidade garantida|booking confirmed|"
    r"reserva confirmada|prenotazione confermata|in partnership with|en alianza con|in collaborazione con|"
    r"em parceria com|official partner|socio oficial|partner ufficiale|parceir[oa] oficial)\b", re.IGNORECASE)

# Promotional claims a first contact should not make: a reviewer gets a warning.
HYPE_RE = re.compile(
    r"\b(garantiz\w*|garantir\w*|garantim\w*|garantend\w*|garantisc\w*|guarantee\w*|exclusiv\w*|esclusiv\w*|"
    r"the best|el mejor|la mejor|il migliore|la migliore|o melhor|a melhor|unique|"
    r"unforgettable|inolvidables?|indimenticabil[ei]|inesquec[ií]ve(?:l|is)|m[aá]xima calidad|"
    r"massima qualit[aà]|m[aá]xima qualidade|highest quality)\b", re.IGNORECASE)


# Template leftovers that must never reach a prospect: [NAME], {{first_name}},
# {company}, <COMPANY>, XXX, TODO, TBD, lorem ipsum.
PLACEHOLDER_RE = re.compile(
    r"\[[^\]\n]{1,40}\]|\{\{[^}\n]{1,40}\}\}|\{[a-z_]{2,30}\}|<[A-Z][A-Z _]{1,30}>|"
    r"\bX{3,}\b|\bTODO\b|\bTBD\b|(?i:lorem ipsum)")

# Web links in a message ("https://..." or "www...").
URL_RE = re.compile(r"\b(?:https?://|www\.)[^\s<>()\"'\]]+", re.IGNORECASE)


def placeholders(text: str) -> list[str]:
    return list(dict.fromkeys(m.group(0) for m in PLACEHOLDER_RE.finditer(text or "")))


def link_hosts(text: str) -> list[str]:
    """Host names of every link in the text, lower case, without 'www.'."""
    from urllib.parse import urlparse
    hosts = []
    for m in URL_RE.finditer(text or ""):
        url = m.group(0).rstrip(".,;:!?")
        host = (urlparse(url if "://" in url else "http://" + url).hostname or "").lower()
        host = host[4:] if host.startswith("www.") else host
        if host and host not in hosts:
            hosts.append(host)
    return hosts


def spanish_question_without_opening_mark(text: str) -> bool:
    """A Spanish question that ends with '?' but never opens with '¿'."""
    return any("¿" not in q for q in re.findall(r"[^.!?\n]*\?", text))


def _words(text: str) -> list[str]:
    return re.findall(r"[a-zàáâãäèéêëìíîïòóôõöùúûüñç']+", text.lower())


def detect(text: str, html_lang: str | None = None) -> tuple[str | None, float]:
    """Best guess at the language of `text`: (code, confidence 0..1).

    The visible words win over the page's lang attribute when they clearly
    disagree: many sites keep a template's lang="en" on Spanish or Italian pages."""
    from_text = _detect_text(text)
    if html_lang:
        code = html_lang.strip().lower()[:2]
        if code in OPT_OUT and (from_text[0] in (None, code) or from_text[1] < 0.6):
            return code, 0.9
    return from_text


def _detect_text(text: str) -> tuple[str | None, float]:
    if not text.strip():
        return None, 0.0
    arabic = sum(1 for ch in text if "ARABIC" in unicodedata.name(ch, ""))
    letters = sum(1 for ch in text if ch.isalpha()) or 1
    if arabic / letters > 0.3:
        return "ar", min(1.0, arabic / letters + 0.2)
    words = _words(text)
    if not words:
        return None, 0.0
    counts = {code: sum(1 for w in words if w in sw) for code, sw in STOPWORDS.items() if sw}
    best = max(counts, key=counts.get)
    total = sum(counts.values())
    if counts[best] == 0:
        return None, 0.0
    return best, round(counts[best] / total, 2)


def opt_out_line(language: str) -> str:
    """The opt-out sentence; for a two-language email, in both languages (one per line)."""
    line = OPT_OUT.get(language, OPT_OUT["en"])
    second = TRANSLATED_INTO.get(language)
    return f"{line}\n{OPT_OUT[second]}" if second else line


def translation_language(language: str) -> str | None:
    """The language a message in `language` must also carry ('pt' -> 'en'), or None."""
    return TRANSLATED_INTO.get(language)


def with_translation(text: str, translation: str | None, language: str) -> str:
    """The original text, then the heading line, then its translation."""
    second = TRANSLATED_INTO.get(language)
    if not second or not (translation or "").strip():
        return text
    return f"{text.strip()}\n\n{TRANSLATION_HEADING[second]}\n\n{translation.strip()}"


def split_translation(text: str) -> tuple[str, str | None]:
    """(original, translation): the text above and below the '— English version —' line."""
    m = _HEADING_RE.search(text or "")
    if not m:
        return text or "", None
    return text[:m.start()].strip(), text[m.end():].strip() or None


def is_commercial(*texts: str | None) -> bool:
    return any(COMMERCIAL_RE.search(without_approved_wording(t)) for t in texts)


def _strip_quoted(body: str) -> str:
    """The new part of a reply: stop at the quoted original."""
    keep = []
    for line in body.splitlines():
        s = line.strip()
        if s.startswith(">") or re.match(r"^(on .+ wrote:|el .+ escribió:|il .+ ha scritto:|-----)", s):
            break
        keep.append(line)
    return "\n".join(keep).strip()


def classify_reply_by_rules(subject: str, body: str, from_address: str,
                            headers: dict[str, str] | None = None) -> str | None:
    """The safe classifications are decided by rules, never by the AI."""
    headers = {k.lower(): v for k, v in (headers or {}).items()}
    sender = (from_address or "").lower()
    text = f"{subject}\n{body}".lower()
    if (sender.startswith(("mailer-daemon", "postmaster"))
            or any(p in text for p in ("delivery status notification", "undeliverable",
                                       "mail delivery failed", "address not found"))):
        return "bounce"
    # Opt-out first: an unsubscribe inside an auto-reply still counts.
    head = _strip_quoted(body.lower())[:2000]  # ignore the quoted original
    scope = f"{subject.lower()}\n{head}"
    if any(re.search(rf"(^|\W){re.escape(p)}(\W|$)", scope) for p in UNSUBSCRIBE_PHRASES):
        return "unsubscribe"
    if len(head.split()) <= 12 and any(re.search(rf"(^|\W){re.escape(k)}(\W|$)", head)
                                       for k in UNSUBSCRIBE_KEYWORDS):
        return "unsubscribe"
    if headers.get("auto-submitted", "no").lower() != "no" or any(p in text for p in OUT_OF_OFFICE):
        return "out_of_office"
    if any(p in head for p in NOT_INTERESTED):
        return "not_interested"
    return None
