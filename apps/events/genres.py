"""FB-34.70.1: жанры бизнеса — имя, цвет, перевод (`site_config["event_genres"]`).

`Event.category` — свободный текст; жанр узнаёт его по `key` (что записано у события) или по имени.
Цвет — из закрытого списка: у каждого готовая пара для светлой и тёмной темы (`.g-<цвет>` в app.css),
контраст держит замок. Единственный писатель — `save`, единственный читатель списка — `genres_of`."""

from django.conf import settings
from django.db import transaction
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
        if not label or names & seen:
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
        if row.get("home") is True and not any(g.get("home") for g in out):
            genre["home"] = True  # своя полоса на главной — у одного жанра
        out.append(genre)
        if len(out) >= MAX_GENRES:
            break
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
            "home": bool(g.get("home")),
        }
        for g in normalize((config or {}).get("event_genres"))
    ]


def find(genres: list[dict], category) -> dict | None:
    """Жанр события: по ключу или по имени, регистр не важен."""
    wanted = _same(category)
    if not wanted:
        return None
    return next((g for g in genres if wanted in (_same(g["key"]), _same(g["label"]))), None)


def genre_for(genres: list[dict], category) -> dict:
    """Имя и цвет для показа; жанр без записи — словами события, без жанра — пустое имя."""
    from . import taxonomy

    known = find(genres, category)
    if known:
        return known
    word = _text(category)
    name = str(taxonomy.category_label(word)) or word
    return {"key": word, "label": word, "name": name, "color": NEUTRAL, "home": False}


def save(tenant, rows: list[dict]) -> list[dict]:
    """Единственный писатель: под блокировкой, пустой список ключ снимает."""
    from apps.core.pagecache import bump_storefront_cache
    from apps.tenants.models import Tenant

    clean = normalize(rows)
    with transaction.atomic():
        locked = Tenant.objects.select_for_update().get(pk=tenant.pk)
        config = dict(locked.site_config or {})
        config.pop("event_genres", None)
        if clean:
            config["event_genres"] = clean
        # queryset.update, не save(): `TenantMixin.save` трогает схему (как page_settings.write)
        Tenant.objects.filter(pk=locked.pk).update(site_config=config)
        transaction.on_commit(lambda: bump_storefront_cache(locked.schema_name))
    tenant.site_config = config
    return clean
