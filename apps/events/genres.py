"""FB-34.70.1: жанры бизнеса — имя, цвет, перевод (`site_config["event_genres"]`).

`Event.category` — свободный текст; жанр узнаёт его по `key` (что записано у события) или по имени.
Цвет — из закрытого списка: у каждого готовая пара для светлой и тёмной темы (`.g-<цвет>` в app.css),
контраст держит замок. Единственный писатель — `save`, единственный читатель списка — `genres_of`."""

import hashlib
import json

from django.conf import settings
from django.utils.translation import get_language
from django.utils.translation import gettext_lazy as _

#: дизайны, которые показывают жанры цветом (`sitetemplates.layout_of`)
LAYOUTS = ("spielplan",)
MAX_GENRES = 12
LABEL_MAX = 40

COLORS = (
    ("blau", _("Blau")),
    ("rot", _("Rot")),
    ("gruen", _("Grün")),
    ("gelb", _("Gelb")),
    ("violett", _("Violett")),
    ("petrol", _("Petrol")),
)
COLOR_KEYS = tuple(key for key, _label in COLORS)
#: жанр без записи: имя как записано у события, спокойный цвет
NEUTRAL = "grau"


def _text(value) -> str:
    return " ".join(value.split())[:LABEL_MAX] if isinstance(value, str) else ""


def _same(text) -> str:
    return _text(text).casefold()


def normalize(raw) -> list[dict]:
    """Список жанров к канону: без пустых, без двойников по ключу и имени, не длиннее потолка."""
    languages = {code for code, _name in settings.LANGUAGES}
    out, seen = [], set()
    for row in raw if isinstance(raw, list) else ():
        if not isinstance(row, dict):
            continue
        label = _text(row.get("label"))
        key = _text(row.get("key")) or label
        names = {_same(key), _same(label)}
        also = [_text(word) for word in row.get("also") or () if _text(word)]
        if not label:
            continue
        if names & seen:  # двойник: остаётся первая строка, вечера второй переходят к ней
            first = next(g for g in out if names & {_same(g["key"]), _same(g["label"])})
            first["also"] = [*first.get("also", []), key, label, *also]
            continue
        seen |= names
        color = row.get("color")
        genre = {"key": key, "label": label, "color": color if color in COLOR_KEYS else "blau"}
        src = row.get("label_i18n")
        words = {
            loc: _text(word)
            for loc, word in (src.items() if isinstance(src, dict) else ())
            if loc in languages and loc != settings.LANGUAGE_CODE and _text(word)
        }
        if words:
            genre["label_i18n"] = words
        if also:
            genre["also"] = also
        if row.get("home") is True and not any(g.get("home") for g in out):
            genre["home"] = True  # своя полоса на главной — у одного жанра
        out.append(genre)
        if len(out) >= MAX_GENRES:
            break
    for genre in out:  # слова-двойники: без повторов и без имён самостоятельных жанров
        extra = {_same(word): word for word in genre.pop("also", []) if _same(word) not in seen}
        if extra:
            genre["also"] = list(extra.values())[:MAX_GENRES]
    return out


def genres_of(config, lang: str | None = None) -> list[dict]:
    """Жанры в порядке владельца: `{key, name, color}` на языке гостя."""
    code = lang or get_language() or settings.LANGUAGE_CODE
    return [
        {
            "key": g["key"],
            "label": g["label"],
            "name": g.get("label_i18n", {}).get(code) or g["label"],
            "color": g["color"],
            "also": g.get("also", []),
            "home": bool(g.get("home")),
        }
        for g in normalize((config or {}).get("event_genres"))
    ]


def find(genres: list[dict], category) -> dict | None:
    """Жанр события: по ключу, имени или слову объединённого жанра; регистр не важен."""
    wanted = _same(category)
    if not wanted:
        return None
    return next((g for g in genres if wanted in map(_same, words_of(g))), None)


def words_of(genre: dict) -> list[str]:
    """Все слова событий, которые относятся к жанру."""
    return [genre["key"], genre["label"], *genre.get("also", [])]


def genre_for(genres: list[dict], category) -> dict:
    """Имя и цвет для показа; жанр без записи — словами события, без жанра — пустое имя."""
    from . import taxonomy

    known = find(genres, category)
    if known:
        return known
    word = _text(category)
    name = str(taxonomy.category_label(word)) or word
    return {"key": word, "label": word, "name": name, "color": NEUTRAL, "home": False}


class GenresChanged(Exception):
    """Список изменили в другом окне, пока форма была открыта."""


def stamp(config) -> str:
    """Отпечаток списка — форма несёт его, чтобы старая вкладка не затёрла новую правку."""
    raw = json.dumps(normalize((config or {}).get("event_genres")), sort_keys=True)
    return hashlib.sha256(raw.encode()).hexdigest()[:16]


def _carry(row: dict, before: dict) -> dict:
    """То, чего в форме нет: слова объединённых жанров и переводы выключенных языков."""
    old = before.get(_same(row.get("key")))
    if not old:
        return row
    words = {**old.get("label_i18n", {}), **(row.get("label_i18n") or {})}
    return {**row, "label_i18n": words, "also": old.get("also", [])}


def save(tenant, rows: list[dict], seen: str = "") -> list[dict]:
    """Единственный писатель: под блокировкой, пустой список ключ снимает. `seen` — отпечаток
    списка, который видел владелец: разошёлся → `GenresChanged`, ничего не записано."""
    from apps.core.config_write import put, update_config

    clean: list[dict] = []

    def mutate(row):
        if seen and seen != stamp(row.site_config):
            raise GenresChanged()
        before = {_same(g["key"]): g for g in normalize(row.site_config.get("event_genres"))}
        clean.extend(normalize([_carry(posted, before) for posted in rows]))
        put(row.site_config, list(clean), "event_genres")

    update_config(tenant, mutate)
    return clean
