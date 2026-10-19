"""/svodka — о чём говорили в беседе за последние часы.

Нейросети тут нет, поэтому это не пересказ, а толковое оглавление. Бот ведёт журнал сообщений за неделю.
По команде режет его на разговоры — по паузам и по тому, где сменились слова, — и для каждого находит
слова, которые звучали заметно чаще, чем обычно бывает в этой беседе, и самое показательное сообщение.
Сверху — кто сколько писал, снизу — сообщение, на которое больше всех отвечали, и над чем ржали."""

import asyncio
import math
import re
import time
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import datetime
from html import escape
from typing import Callable

from aiogram.types import Message

import members
from config import LOCAL_TZ
from loader import db
from textstats import WORD_RE, count_with_word, fmt_num, is_boring, word_category, word_stem

KEEP_HOURS = 7 * 24          # столько журнал помнит, старое стирается
DEFAULT_HOURS = 6
TEXT_LIMIT = 1000            # длинные сообщения в журнале обрезаются
PAUSE_SECONDS = 30 * 60      # после такой паузы начинается новый разговор
PART_SIZE = 100              # разговоры длиннее режем там, где сменились слова…
TARGET_TOPICS = 6            # …а на больших сроках — так, чтобы вышло около стольких тем
WINDOW = 15                  # по скольку сообщений сравнивать слова до и после места разреза
MIN_TOPIC = 6                # меньше сообщений — не разговор, а пара реплик
MAX_TOPICS = 7
KEYWORDS = 5
QUOTE_LIMIT = 150
MESSAGE_LIMIT = 4000         # у Telegram 4096 символов
BACKGROUND_TTL = 6 * 3600    # как часто пересчитывать, какие слова в беседе обычны
PRUNE_EVERY = 300            # раз в столько сообщений чистить журнал

MESSAGES = ("сообщение", "сообщения", "сообщений")
KIND_NAMES = {
    "photo": "фото", "video": "видео", "gif": "гифка", "sticker": "стикер", "voice": "голосовое",
    "round": "кружок", "audio": "аудио", "document": "файл", "poll": "опрос", "dice": "кубик",
}

_URL_RE = re.compile(r"\S*(?:https?://|www\.|t\.me/)\S*", re.IGNORECASE)
# Чем в беседе смеются. 😭 и «умер» не берём: ими и плачут, а «ржали» над грустным хуже, чем пропуск
_LAUGH_MARKS = ("😂", "🤣", "😹", "💀", ":d", "xd", ")))")
_LAUGH_WORDS = {"умираю", "ору", "орнул", "орнула", "ржу", "ржака", "ржач", "хех", "хд", "лмао"}
_HOURS_RE = re.compile(r"^(\d+(?:[.,]\d+)?)\s*([a-zа-яё]*)\.?$")

_logged: dict[int, int] = {}
_backgrounds: dict[int, tuple[float, Counter]] = {}


# ── Журнал ────────────────────────────────────────────────────────────────────


def _kind(message: Message) -> str:
    for attr, kind in (("sticker", "sticker"), ("voice", "voice"), ("video_note", "round"), ("photo", "photo"),
                       ("video", "video"), ("animation", "gif"), ("audio", "audio"), ("document", "document"),
                       ("poll", "poll"), ("dice", "dice")):
        if getattr(message, attr):
            return kind
    return "text"


def log_entry(message: Message) -> tuple[int, int, str, str, int | None]:
    """Строка журнала для db.record_message: (message_id, время, вид, текст, ответ на)."""
    text = message.text or message.caption or ""
    if not text and message.poll:
        text = message.poll.question
    elif not text and message.sticker:
        text = message.sticker.emoji or ""
    reply = message.reply_to_message
    reply_to = reply.message_id if reply and not reply.forum_topic_created else None
    return message.message_id, int(message.date.timestamp()), _kind(message), text[:TEXT_LIMIT], reply_to


def note_logged(chat_id: int):
    """Раз в PRUNE_EVERY сообщений (и на первом после запуска) стираем то, что старше недели."""
    count = _logged[chat_id] = _logged.get(chat_id, 0) + 1
    if count % PRUNE_EVERY == 1:
        db.prune_chat_log(chat_id, int(time.time()) - KEEP_HOURS * 3600)


# ── Разбор ────────────────────────────────────────────────────────────────────


@dataclass
class Entry:
    message_id: int
    user_id: int
    sent_at: int
    kind: str
    text: str
    reply_to: int | None
    words: dict[str, str] = field(default_factory=dict)  # основа слова -> как написали

    def __post_init__(self):
        self.text = " ".join((self.text or "").split())
        if self.kind not in ("sticker", "dice"):
            self.words = topic_words(self.text)


@dataclass
class Topic:
    entries: list[Entry]
    keywords: list[str]
    quotes: list[Entry]

    @property
    def importance(self) -> float:
        return len(self.entries) * math.sqrt(len({e.user_id for e in self.entries}))


@dataclass
class Summary:
    entries: list[Entry]
    topics: list[Topic]                  # от важных к мелким
    hot: tuple[Entry, int] | None        # сообщение, на которое больше всех отвечали, и сколько раз
    funny: tuple[Entry, int] | None      # над чем ржали, и сколько человек


def word_key(word: str) -> str:
    """Основа, обрезанная до пяти букв: «обнулился», «обнуляюсь» и «обнулил» — одно слово. Изредка склеивает
    лишнее («интересно» и «интернет»), но для оглавления это не страшно."""
    return word_stem(word.lower().replace("ё", "е"))[:5]


def topic_words(text: str) -> dict[str, str]:
    """Слова, по которым можно понять тему: без ссылок, стоп-слов, смеха и мата."""
    result: dict[str, str] = {}
    for raw in WORD_RE.findall(_URL_RE.sub(" ", text)):
        word = raw.lower()
        if word.isdigit() or is_boring(word) or is_boring(word.replace("ё", "е")) \
                or word_category(word) in ("laugh", "swear"):
            continue
        result.setdefault(word_key(word), word)
    return result


def background_from_words(rows) -> Counter:
    """Как часто слова звучат в беседе вообще — из всей накопленной статистики (word, count)."""
    counts: Counter = Counter()
    for word, count in rows:
        counts[word_key(word)] += count
    return counts


def _idf(background: Counter, total: int) -> Callable[[str], float]:
    return lambda key: max(0.0, math.log((total + 1) / (background.get(key, 0) + 1)))


def _cosine(left: Counter, right: Counter, idf: Callable[[str], float]) -> float:
    dot = sum(n * right[k] * idf(k) ** 2 for k, n in left.items() if k in right)
    if not dot:
        return 0.0
    norm = math.sqrt(sum((n * idf(k)) ** 2 for k, n in left.items()) * sum((n * idf(k)) ** 2 for k, n in right.items()))
    return dot / norm if norm else 0.0


def _bag(entries: list[Entry]) -> Counter:
    bag: Counter = Counter()
    for e in entries:
        bag.update(e.words.keys())
    return bag


def _cut(part: list[Entry], limit: int, idf) -> list[list[Entry]]:
    """Длинный разговор режем в месте, где слова до и после меньше всего похожи (и где была пауза)."""
    if len(part) <= limit:
        return [part]
    edge = max(MIN_TOPIC, limit // 3)
    best, best_at = None, len(part) // 2
    for at in range(edge, len(part) - edge + 1):
        similarity = _cosine(_bag(part[max(0, at - WINDOW):at]), _bag(part[at:at + WINDOW]), idf)
        pause = part[at].sent_at - part[at - 1].sent_at
        score = similarity - 0.3 * min(pause / 600, 1.0)  # пауза минут в десять — почти точно новая тема
        if best is None or score < best:
            best, best_at = score, at
    return _cut(part[:best_at], limit, idf) + _cut(part[best_at:], limit, idf)


def _split(entries: list[Entry], idf) -> list[list[Entry]]:
    parts: list[list[Entry]] = []
    for e in entries:
        if parts and e.sent_at - parts[-1][-1].sent_at <= PAUSE_SECONDS:
            parts[-1].append(e)
        else:
            parts.append([e])
    limit = max(PART_SIZE, len(entries) // TARGET_TOPICS)
    return [piece for part in parts for piece in _cut(part, limit, idf)]


def _keywords(part: list[Entry], background: Counter, total: int, min_lift: float) -> list[tuple[float, str, str]]:
    """Слова, которые в этом разговоре звучали заметно чаще, чем обычно, — и от разных людей."""
    df: Counter = Counter()
    authors: dict[str, set] = defaultdict(set)
    forms: dict[str, Counter] = defaultdict(Counter)
    for e in part:
        for key, word in e.words.items():
            df[key] += 1
            authors[key].add(e.user_id)
            forms[key][word] += 1
    part_total = sum(df.values())
    scored = []
    for key, n in df.items():
        people = len(authors[key])
        if n < 2 or (people == 1 and n < 3):
            continue
        lift = (n / part_total) / ((background.get(key, 0) + 1) / total)
        if lift < min_lift:
            continue
        scored.append((n * math.log1p(lift) * (1 + 0.25 * min(people - 1, 4)), key, forms[key].most_common(1)[0][0]))
    scored.sort(reverse=True)
    return scored[:KEYWORDS]


def _quotes(part: list[Entry], keywords: list[tuple[float, str, str]], replies: Counter, count: int) -> list[Entry]:
    """Самые показательные сообщения: больше ключевых слов, не простыня, на них отвечали."""
    top = keywords[0][0] if keywords else 1.0
    weights = {key: score / top for score, key, _ in keywords}
    scored = []
    for e in part:
        size = len(e.text.split())
        if e.kind in ("sticker", "dice", "poll") or len(e.text) < 12 or size < 3:
            continue
        hits = sum(weights.get(key, 0.0) for key in e.words)
        score = hits / math.sqrt(1 + max(0, size - 20) / 10) + 0.3 * min(replies[e.message_id], 5)
        if score > 0.25:
            scored.append((score, e.message_id, e))
    scored.sort(reverse=True)
    result: list[Entry] = []
    for _, _, e in scored:
        if all(e.user_id != q.user_id for q in result):
            result.append(e)
        if len(result) == count:
            break
    return sorted(result, key=lambda e: e.sent_at)


def is_laugh(e: Entry) -> bool:
    text = e.text.lower()
    if any(mark in text for mark in _LAUGH_MARKS):
        return True
    return any(word in _LAUGH_WORDS or word_category(word) == "laugh" for word in re.findall(r"[а-яёa-z]+", text))


def _funniest(entries: list[Entry], by_id: dict[int, Entry]) -> tuple[Entry, int] | None:
    """Смех засчитываем сообщению, на которое ответили, или тому, что было прямо перед ним."""
    laughers: dict[int, set] = defaultdict(set)
    laughs: Counter = Counter()
    for i, e in enumerate(entries):
        if not is_laugh(e):
            continue
        target = by_id.get(e.reply_to) if e.reply_to else None
        if target is None:
            for prev in reversed(entries[max(0, i - 5):i]):
                if e.sent_at - prev.sent_at > 300:
                    break
                if prev.user_id != e.user_id and not is_laugh(prev):
                    target = prev
                    break
        if target is not None and target.user_id != e.user_id:
            laughers[target.message_id].add(e.user_id)
            laughs[target.message_id] += 1
    if not laughers:
        return None
    message_id, people = max(laughers.items(), key=lambda item: (len(item[1]), laughs[item[0]], item[0]))
    return (by_id[message_id], len(people)) if len(people) >= 2 else None


def analyze(entries: list[Entry], background: Counter) -> Summary:
    by_id = {e.message_id: e for e in entries}
    replies = Counter(
        e.reply_to for e in entries if e.reply_to in by_id and by_id[e.reply_to].user_id != e.user_id
    )
    min_lift = 3.0
    if sum(background.values()) < 20_000:  # беседа новая, что в ней обычно — неизвестно: берём просто частые слова
        background, min_lift = _bag(entries), 0.0
    total = sum(background.values()) or 1
    idf = _idf(background, total)

    topics = []
    for part in _split(entries, idf):
        if len(part) < MIN_TOPIC:
            continue
        keywords = _keywords(part, background, total, min_lift)
        topics.append(Topic(part, [word for _, _, word in keywords], _quotes(part, keywords, replies, 2)))
    topics.sort(key=lambda t: t.importance, reverse=True)

    hot = None
    if replies:
        message_id, n = max(replies.items(), key=lambda item: (item[1], item[0]))
        hot = (by_id[message_id], n) if n >= 3 else None
    return Summary(entries, topics, hot, _funniest(entries, by_id))


# ── Оформление ────────────────────────────────────────────────────────────────


def period_text(hours: float) -> str:
    if hours == 1:
        return "последний час"
    if hours == 24:
        return "сутки"
    if hours % 24 == 0:
        return count_with_word(int(hours // 24), ("день", "дня", "дней"))
    if hours < 1:
        return f"{round(hours * 60)} мин"
    if float(hours).is_integer():
        return count_with_word(int(hours), ("час", "часа", "часов"))
    return f"{fmt_num(float(hours))} часа"


def _clock(ts: int, now: datetime) -> str:
    moment = datetime.fromtimestamp(ts, LOCAL_TZ)
    days = (now.date() - moment.date()).days
    if days == 0:
        return f"{moment:%H:%M}"
    if days == 1:
        return f"вчера {moment:%H:%M}"
    return f"{moment:%d.%m %H:%M}"


def _span(start: int, end: int, now: datetime) -> str:
    first, last = datetime.fromtimestamp(start, LOCAL_TZ), datetime.fromtimestamp(end, LOCAL_TZ)
    if first.date() == last.date():
        return f"{_clock(start, now)}–{last:%H:%M}"
    return f"{_clock(start, now)} – {_clock(end, now)}"


def _short(text: str, limit: int = QUOTE_LIMIT) -> str:
    if len(text) > limit:
        text = text[:limit].rsplit(" ", 1)[0].rstrip(",.;:-—") + "…"
    return escape(text, quote=False).replace("@", "@⁠")  # чтобы цитата никого не пинговала


def _cite(e: Entry, link: Callable[[int], str | None]) -> str:
    """💬 (ссылка на само сообщение) «текст» — или что это было, если текста нет."""
    url = link(e.message_id)
    icon = f'<a href="{url}">💬</a>' if url else "💬"
    if e.text and e.kind not in ("sticker", "dice"):
        what = f" ({KIND_NAMES[e.kind]})" if e.kind in KIND_NAMES and e.kind != "poll" else ""
        return f"{icon} <i>«{_short(e.text)}»</i>{what}"
    return f"{icon} {KIND_NAMES.get(e.kind, 'сообщение')}" + (f" {e.text}" if e.kind == "sticker" else "")


def _people(entries: list[Entry], names: dict[int, str], limit: int = 3) -> str:
    ranked = [uid for uid, _ in Counter(e.user_id for e in entries).most_common()]
    shown = ", ".join(names.get(uid, "кто-то") for uid in ranked[:limit])
    rest = len(ranked) - limit
    return shown + (f" и ещё {rest}" if rest > 0 else "")


def _media_line(entries: list[Entry]) -> str:
    kinds = Counter(e.kind for e in entries)
    parts = []
    if kinds["sticker"]:
        parts.append(count_with_word(kinds["sticker"], ("стикер", "стикера", "стикеров")))
    visual = kinds["photo"] + kinds["video"] + kinds["gif"]
    if visual:
        parts.append(f"{fmt_num(visual)} фото и видео")
    voices = kinds["voice"] + kinds["round"]
    if voices:
        parts.append(count_with_word(voices, ("голосовое", "голосовых", "голосовых")))
    return " · ".join(parts)


def _topic_block(topic: Topic, quotes: int, now: datetime, names: dict[int, str], link) -> str:
    first, last = topic.entries[0], topic.entries[-1]
    span = _span(first.sent_at, last.sent_at, now)
    url = link(first.message_id)  # время — ссылка на начало разговора
    if url:
        span = f'<a href="{url}">{span}</a>'
    lines = [
        f"🕑 {span} · {count_with_word(len(topic.entries), MESSAGES)}",
        f"👥 {_people(topic.entries, names)}",
    ]
    if topic.keywords:
        lines.append(f"🏷 <b>{escape(' · '.join(topic.keywords), quote=False)}</b>")
    else:
        media = sum(1 for e in topic.entries if e.kind != "text")
        lines.append("🏷 в основном стикеры и картинки" if media * 2 >= len(topic.entries) else "🏷 обо всём понемногу")
    for quote in topic.quotes[:quotes]:
        lines.append(f"{_cite(quote, link)} — {names.get(quote.user_id, 'кто-то')}")
    return "\n".join(lines)


def render(summary: Summary, *, hours: float, now: datetime, log_start: int | None,
           names: dict[int, str], link: Callable[[int], str | None]) -> str:
    entries = summary.entries
    period = period_text(hours)
    since = now.timestamp() - hours * 3600
    note = ""
    if log_start is not None and log_start > since + 600:
        note = f"\n📝 Журнал веду с {_clock(log_start, now)} — что было раньше, не знаю."
    if not entries:
        if log_start is None:
            return "📭 Я только начал вести журнал беседы — сводка появится, когда тут что-нибудь напишут."
        return f"📭 За {period} в беседе никто ничего не писал." + note

    authors = Counter(e.user_id for e in entries)
    head = [
        f"📰 <b>Сводка за {period}</b> · {_span(entries[0].sent_at, entries[-1].sent_at, now)}",
        f"💬 {count_with_word(len(entries), MESSAGES)} от "
        f"{count_with_word(len(authors), ('человека', 'человек', 'человек'))}"
        + (f" · {media}" if (media := _media_line(entries)) else ""),
    ]
    if len(authors) > 1:
        top = ", ".join(f"{names.get(uid, 'кто-то')} — {n}" for uid, n in authors.most_common(3))
        head.append(f"🗣 Больше всех писали: {top}")
    head_text = "\n".join(head) + note

    shown = min(MAX_TOPICS, len(summary.topics))
    while True:
        topics = sorted(summary.topics[:shown], key=lambda t: t.entries[0].sent_at)
        quotes = 2 if shown <= 3 else 1
        blocks = [_topic_block(t, quotes, now, names, link) for t in topics]
        quoted = {q.message_id for t in topics for q in t.quotes[:quotes]}  # уже процитированное не повторяем
        tail = []
        if summary.hot and summary.hot[0].message_id not in quoted:
            e, n = summary.hot
            tail.append(f"↩️ Больше всего ответов ({n}) — {names.get(e.user_id, 'кто-то')}: {_cite(e, link)}")
            quoted.add(e.message_id)
        if summary.funny and summary.funny[0].message_id not in quoted:
            e, n = summary.funny
            tail.append(f"😂 Громче всего ржали ({count_with_word(n, ('человек', 'человека', 'человек'))}) — "
                        f"{names.get(e.user_id, 'кто-то')}: {_cite(e, link)}")
        hidden = len(summary.topics) - shown
        body = ""
        if blocks:
            body = "<b>О чём говорили</b>\n\n" + "\n\n".join(blocks)
            if hidden:
                body += f"\n\n…и ещё {count_with_word(hidden, ('разговор', 'разговора', 'разговоров'))} поменьше"
        text = "\n\n".join(part for part in (head_text, body, "\n".join(tail)) if part)
        if len(text) <= MESSAGE_LIMIT or shown <= 1:  # шапка с одной темой в лимит влезает всегда
            return text
        shown -= 1


# ── Команда ───────────────────────────────────────────────────────────────────


def parse_hours(args: str | None) -> float | None:
    """«6», «1.5», «6ч», «30м», «2д» → часы. None — не поняли или вне 15 минут…недели."""
    raw = (args or "").strip().lower()
    if not raw:
        return float(DEFAULT_HOURS)
    match = _HOURS_RE.match(raw)
    if not match:
        return None
    value, unit = float(match.group(1).replace(",", ".")), match.group(2)
    if unit.startswith(("м", "m")):
        value /= 60
    elif unit.startswith(("д", "d", "сут")):
        value *= 24
    elif unit and not unit.startswith(("ч", "h")):
        return None
    if not 0.25 <= value <= KEEP_HOURS:
        return None
    return value


def message_link(chat_id: int, username: str | None = None) -> Callable[[int], str | None]:
    if username:
        return lambda message_id: f"https://t.me/{username}/{message_id}"
    if str(chat_id).startswith("-100"):
        return lambda message_id: f"https://t.me/c/{str(chat_id)[4:]}/{message_id}"
    return lambda message_id: None  # в обычной группе на сообщение не сослаться


def _load(chat_id: int, since: int) -> tuple[list[Entry], int | None, Counter]:
    conn = db.connect_reader()
    try:
        rows = conn.execute(
            "SELECT message_id, user_id, sent_at, kind, text, reply_to FROM chat_log "
            "WHERE chat_id = ? AND sent_at >= ? ORDER BY sent_at, message_id",
            (chat_id, since),
        ).fetchall()
        log_start = conn.execute("SELECT MIN(sent_at) FROM chat_log WHERE chat_id = ?", (chat_id,)).fetchone()[0]
        cached = _backgrounds.get(chat_id)
        if cached and time.monotonic() - cached[0] < BACKGROUND_TTL:
            background = cached[1]
        else:
            background = background_from_words(conn.execute(
                "SELECT word, count FROM word_stats WHERE chat_id = ?", (chat_id,)
            ))
            _backgrounds[chat_id] = (time.monotonic(), background)
    finally:
        conn.close()
    return [Entry(*row) for row in rows], log_start, background


async def build(chat_id: int, hours: float, username: str | None = None) -> str:
    now = datetime.now(LOCAL_TZ)
    since = int(now.timestamp() - hours * 3600)

    def work():
        entries, log_start, background = _load(chat_id, since)
        return analyze(entries, background), log_start

    summary, log_start = await asyncio.to_thread(work)
    names = members.display_names({e.user_id for e in summary.entries})
    return render(summary, hours=hours, now=now, log_start=log_start, names=names,
                  link=message_link(chat_id, username))
