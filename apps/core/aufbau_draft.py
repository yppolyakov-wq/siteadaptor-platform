"""FB-27 R2: черновик экрана «Seitenaufbau» — правки копятся и попадают на сайт
только по «Speichern».

Решение владельца (2026-11-11): черновик свой у каждого типа страницы, «Speichern» /
«Verwerfen», счётчик изменений. Хранение — сессия (план, вариант V1): `site_config`
не трогается, поэтому нет гонки с автосейвом Студии; цена — черновик не переживает
закрытие браузера и не переходит на другое устройство.

Черновик хранит блоки страницы целиком и отпечаток сохранённого состояния, с которого
начат (`base`). Если к моменту «Speichern» сохранённое изменилось в другом месте,
запись отклоняется (`DraftConflict`) — владелец решает: отбросить черновик или записать
поверх.
"""

from __future__ import annotations

import copy
import hashlib
import json
import logging
import re
import secrets
import threading
import time

from django.db import transaction

from apps.core import detail_parts, site_schema

logger = logging.getLogger(__name__)

SESSION_KEY = "aufbau_draft"
#: FB-33 M6c2b (§7.4, A-11): черновики страниц своей структуры (объект, категория, группа
#: акций) — свой ключ сессии (= `detail_parts.OWN_DRAFT_KEY`, его читает превью); прежний код
#: его не видит, новый не применяет к таким кодам черновик старой формы из `SESSION_KEY`
OWN_KEY = "aufbau_own"
#: версия формы черновика своей структуры
OWN_FORM = 1
#: Потолок числа черновиков в сессии (страниц с несохранёнными правками).
MAX_DRAFTS = 10


class DraftConflict(Exception):
    """Сохранённое состояние страницы изменилось с момента начала черновика."""


def _saved_state(config: dict, home: bool, host: str) -> dict:
    state = {"items": site_schema.load_items(config, home, host)}
    from apps.core import page_title

    if page_title.has_head(host):
        # FB-33 M2d: «Seitentitel» — часть страницы в черновике (правка в другом месте —
        # конфликт, возврат к сохранённому — черновика нет); стопка 15 M5e-2b: и у каталога,
        # читает тот же писатель `page_title.head` (черновик до среза — `_base_fingerprint`)
        state["title"] = page_title.head(config, host)
    from apps.core import confirmation_page, detail_parts

    if host == confirmation_page.HOST:
        # FB-33 M2h-5: «Was passiert jetzt» — часть страницы в черновике (как «Seitentitel»)
        state["next"] = confirmation_page.clean_next(config.get(confirmation_page.NEXT_KEY))
    if detail_parts.is_cart_summary(host, detail_parts.CART_SUMMARY_REF):
        # FB-33 ст.23 23k: «Überschrift»/«Hinweis» итога корзины — часть страницы в черновике
        state["csum"] = detail_parts.cart_summary_texts(config)
    if detail_parts.object_kind(host):
        # R8: разделы объекта живут в нём самом — их правка в другом месте (вкладка
        # карточки, другая вкладка браузера) тоже конфликт черновика
        obj = detail_parts.object_for_host(host)
        state["override"] = getattr(obj, "page_override", None) or {}
    from apps.tenants import siteconfig

    if siteconfig.is_seo_page_host(host):
        # FB-33 M3-6: свой заголовок/описание для поисковиков — часть страницы в черновике
        # (правка на экране «Seiten» — конфликт; возврат к сохранённому — черновика нет)
        from apps.core import page_window

        state["seo"] = page_window.saved_seo(config, host)
    return state


def _has_section_rows(draft: dict) -> bool:
    from apps.core import detail_parts

    keys = set(detail_parts.section_keys(str(draft.get("host") or "")))
    return any(
        isinstance(r, dict) and r.get("key") in keys and not r.get("id")
        for r in draft.get("items") or []
    )


def _default_rows(host: str) -> tuple[list, str]:
    """Строки-умолчания, которые `siteconfig.page_rows` дописывает хосту, пока они не
    сохранены, и их место: «tail» — в хвосте, «star» — вплотную перед ★."""
    from apps.tenants import siteconfig

    if host == siteconfig.RUECKRUF_HOST:  # 21c2: «Rückruf» страницы «Anfrage»
        return [siteconfig.rueckruf_default_row()], "tail"
    if host == "promos":  # 21d2: полосы страницы акций
        return [siteconfig.promo_strip_row(k) for k in siteconfig.PROMO_STRIP_DEFAULT_ORDER], "star"
    return [], ""


def _without_default_rows(saved: dict, draft: dict) -> dict:
    """21c2/21d2 (ревью): черновик, начатый до строк-умолчаний `page_rows` («Rückruf» у
    «Anfrage», полосы у «Aktionen»; в черновике их нет), — сравнение без них (приём «ключа
    нет в черновике», как у `title`/`next`/`seo`). Снимаются только неизменённые умолчания
    на своём месте: скрытая, переставленная или перенесённая строка — настоящая правка в
    другом месте (конфликт)."""
    from apps.tenants import siteconfig

    defaults, place = _default_rows(str(draft.get("host") or ""))
    if not defaults:
        return saved
    keys = {row["key"] for row in defaults}
    if any(isinstance(it, dict) and it.get("key") in keys for it in draft.get("items") or []):
        return saved
    items = list(saved.get("items") or [])
    if place == "tail":
        at = len(items) - len(defaults)
    else:
        star = next(
            (
                i
                for i, b in enumerate(items)
                if isinstance(b, dict) and siteconfig.is_main_marker(b)
            ),
            None,
        )
        at = -1 if star is None else star - len(defaults)
    if at < 0 or items[at : at + len(defaults)] != defaults:
        return saved
    return {**saved, "items": items[:at] + items[at + len(defaults) :]}


def _base_fingerprint(saved: dict, config: dict, draft: dict) -> str:
    """Отпечаток сохранённого состояния в форме черновика: черновик «Über uns», начатый до
    строк разделов (FB-32 S6a), считал отпечаток с карточкой контактов отдельным ключом — иначе
    чистый черновик выглядел бы конфликтом."""
    if draft.get("host") == "info" and "contact" in draft and not _has_section_rows(draft):
        saved = {**saved, "contact": config.get("about_contact") is not False}
    if "title" not in draft:
        # FB-33 M2d (ревью): черновик, начатый до «Seitentitel», — отпечаток без него
        saved = {k: v for k, v in saved.items() if k != "title"}
    if "next" not in draft:  # FB-33 M2h-5: то же у «Was passiert jetzt»
        saved = {k: v for k, v in saved.items() if k != "next"}
    if "csum" not in draft:  # 23k: черновик корзины, начатый до текстов итога, — без них
        saved = {k: v for k, v in saved.items() if k != "csum"}
    if "seo" not in draft:  # FB-33 M3-6: черновик, начатый до SEO в окне, — без него
        saved = {k: v for k, v in saved.items() if k != "seo"}
    saved = _without_default_rows(saved, draft)  # 21c2/21d2: черновик до умолчаний строк
    saved = _without_unseen_view(saved, draft)  # 21a2: черновик до поля вида раздела
    return _fingerprint(saved)


def _without_unseen_view(saved: dict, draft: dict) -> dict:
    """FB-33 стопка 21 (21a2): черновик, начатый до среза, поля вида в строке «Weitere
    Termine» не несёт (и вид не меняет, `detail_parts.lift`) — отпечаток сохранённого
    считается без него, иначе чистый черновик выглядел бы конфликтом."""
    from apps.core import detail_parts

    host = str(draft.get("host") or "")
    mine = detail_parts.view_row(draft.get("items"), host)
    theirs = detail_parts.view_row(saved.get("items"), host)
    if mine is None or theirs is None:
        return saved
    name = detail_parts.view_field(host, theirs["key"])
    if name in mine or name not in theirs:
        return saved
    items = [
        {k: v for k, v in row.items() if k != name} if row is theirs else row
        for row in saved["items"]
    ]
    return {**saved, "items": items}


def _fingerprint(state: dict) -> str:
    raw = json.dumps(state, sort_keys=True, default=str).encode()
    return hashlib.sha1(raw, usedforsecurity=False).hexdigest()[:16]


def _keys_fingerprint(config: dict, codes) -> str:
    """Отпечаток сохранённых значений настроек типа (FB-27 R4). Многие ключи общие для
    нескольких страниц (форма карточки, ширина текста) — так видно, что значение успели
    изменить на другой странице."""
    from apps.core import page_settings

    return _fingerprint({c: page_settings.stored(config, c) for c in codes or ()})


def _settings(draft: dict) -> dict:
    from apps.core import page_settings

    pending = draft.get("settings")
    if not isinstance(pending, dict):
        return {}
    # FB-31 P2 (ревью): общие настройки правятся на «Design» — черновик, начатый до
    # переноса, их не пишет и не показывает (в панели их больше не отменить)
    return {k: v for k, v in pending.items() if k not in page_settings.DESIGN_SETTINGS}


def _apply_settings(config: dict, draft: dict) -> dict:
    """Настройки черновика поверх `config` (для показа и превью). Недопустимая запись
    пропускается: превью не должно падать из-за устаревшего черновика."""
    from apps.core import page_settings

    for code, entry in _settings(draft).items():
        try:
            config = page_settings.apply_override(
                config, code, (entry or {}).get("v"), (entry or {}).get("o")
            )
        except (page_settings.PageSettingError, AttributeError, KeyError, TypeError, ValueError):
            continue
    return config


def _all(request, key: str = SESSION_KEY) -> dict:
    session = getattr(request, "session", None)
    drafts = session.get(key) if session is not None else None
    return drafts if isinstance(drafts, dict) else {}


#: FB-33 стопка 19 M6d1 (ревью R2): виды из `object_structure.KINDS`, чью свою структуру
#: витрина ещё не читает: их коды идут прежним путём черновика (иначе правка копии молча не
#: видна на сайте). После свода волны (M6d2 — Kombi, блог, учитель; M6e1 — своя страница)
#: набор пуст; новый вид в `KINDS` без читателя витрины ставится сюда (замок
#: `test_m6d1_new_kinds_not_editable_until_readers` с обратной проверкой: вьюха витрины вида
#: кладёт `own_page` — вид снять).
NOT_YET_EDITABLE: frozenset[str] = frozenset()


def object_code(code) -> bool:
    """Код страницы ОБЪЕКТА вида из `object_structure.KINDS` — без запросов к объекту: хост
    с префиксом вида; у `text` — только `seite:<slug>` своей страницы (M6d1 R1: `text`,
    `text@versand` — хосты ТИПА «Über uns» и «Versand», системные слаги — не объекты,
    `object_structure.text_host`). Права объекта (`_require`) и гейт просмотра экрана
    (`site_schema_views`, M6d1 R10) — по нему; «своя структура» — `is_own_code`."""
    if not isinstance(code, str) or code.count("@") != 1:
        return False
    from apps.core import object_structure

    kind, host = code.split("@", 1)
    spec = object_structure.KINDS.get(kind)
    if spec is None or not host.startswith(spec.prefix):
        return False
    if kind == "text":
        return object_structure.text_host(host[len(spec.prefix) :]) == host
    return True


def is_own_code(code) -> bool:
    """Код страницы своей структуры (`object_code` вида не из `NOT_YET_EDITABLE`) — без
    запросов; живой ли объект, решает `object_structure.ref_for_code`. Дешёвая проверка
    набора — первой (M6d1 R13)."""
    if not isinstance(code, str) or code.split("@", 1)[0] in NOT_YET_EDITABLE:
        return False
    return object_code(code)


def _key(code: str) -> str:
    return OWN_KEY if is_own_code(code) else SESSION_KEY


def _text_page_code(code) -> bool:
    """Код страницы под адресом своей текстовой страницы (`text@seite:*`) — без проверки
    слага (E6: системные слаги — тоже)."""
    from apps.core import object_structure

    spec = object_structure.KINDS["text"]
    return isinstance(code, str) and code.startswith(f"{spec.code}@{spec.prefix}")


def _require(request, code) -> None:
    """FB-33 M6c2b (§7.4, Р3-S3): у кода своей структуры каждая точка входа черновика первым
    действием проверяет оба права (`website.edit` и право формы вида, `object_structure.require`)
    — до чтения и создания черновика: черновик приходит от клиента, проверки на входе страницы
    мало. Вид — из префикса кода (права от объекта не зависят); жив ли объект, решает разбор
    кода дальше (`object_structure.ref_for_code`). Отказ — `SchemaError("rights")`.
    M6d1 R2: и у видов `NOT_YET_EDITABLE` (прежний путь черновика) — права те же.
    Стопка 19 M6e2 (E6, ревью M6e1): любой код `text@seite:*` — с правом своей страницы, даже
    если это слаг системной страницы (не объект, `object_structure.text_host`)."""
    if not object_code(code) and not _text_page_code(code):
        return
    from apps.core import object_structure

    kind = code.split("@", 1)[0]
    object_structure.require(getattr(request, "user", None), object_structure.Ref(kind, None))


def may_edit(request, code) -> bool:
    """Стопка 19 M6e2 (решение 30, 18c-1): страницу `code` этот пользователь может править —
    то же правило, что у каждой точки входа черновика (`_require`); без него экран страницы
    объекта — только чтение целиком (запись и так отказана сервером)."""
    try:
        _require(request, code)
    except site_schema.SchemaError:
        return False
    return True


def _expired(draft: dict) -> bool:
    """«Пустой» черновик (только снимок окна, FB-33 M3-1b) старше суток — как его нет."""
    if not draft.get(IDLE_KEY):
        return False
    at = draft.get(IDLE_AT)
    return not isinstance(at, (int, float)) or time.time() - at > IDLE_TTL


def _raw(request, code: str) -> dict | None:
    own = is_own_code(code)
    draft = _all(request, _key(code)).get(code)
    if own and isinstance(draft, dict) and draft.get("sv") == OWN_FORM:
        if not isinstance(draft.get("items"), list):
            draft = {**draft, "items": []}  # строки — только представление копии для экрана
    if not isinstance(draft, dict) or not isinstance(draft.get("items"), list):
        return None
    if own and draft.get("sv") != OWN_FORM:
        return None
    if _expired(draft):
        return None
    _rename_legacy_title(request, code, draft)
    return draft


def _request_token(request) -> str:
    """Токен открытия окна из запроса (правка окна — POST, открытие окна — GET)."""
    for source in (getattr(request, "POST", None), getattr(request, "GET", None)):
        token = clean_token(source.get("wopen")) if source is not None else ""
        if token:
            return token
    return ""


def _rename_legacy_title(request, code: str, draft: dict) -> None:
    """FB-33 M5b-2: черновик сессии до слияния ★-строк — снимок окна «Seitentitel» и его
    переводы лежат под `__title`; один раз переименовываются в `__page` (в шести функциях
    `block_i18n` и в окне псевдонимов нет).

    У формы до слияния бывают оба снимка (окна «Einstellungen der Seite» и «Seitentitel»);
    снимок теперь — одного окна, поэтому они сливаются (ревью M5b-2 №1): основа — снимок окна,
    чей токен прислан, из второго переносится то, чего в основе нет (прежде всего `title`), —
    «Abbrechen» откатывает и настройки, и заголовок. Без токена (или с чужим) выбрать основу
    нечем — оба ждут своего окна. Переводы `btr` сливаются по языкам. Что отброшено — в лог."""
    from apps.core import page_title

    old, new = page_title.TITLE_REF, site_schema.PAGE_REF
    renamed: list[str] = []
    dropped: list[str] = []
    window = draft.get(WINDOW_KEY)
    if isinstance(window, dict) and old in window:
        renamed.extend(_rename_window(code, window, old, new, _request_token(request), dropped))
        if not window:
            draft.pop(WINDOW_KEY, None)
    for key in _block_i18n().DRAFT_KEYS:
        part = draft.get(key)
        if isinstance(part, dict) and old in part:
            value = part.pop(old)
            if new not in part:
                part[new] = value
            elif key == "btr":
                part[new] = _merge_tr(part[new], value, dropped, key)
            elif part[new] != value:
                dropped.append(key)  # отпечаток `__page` остаётся: правку под ним сверяют с ним
            renamed.append(key)
    if renamed:
        logger.info("aufbau draft %s: legacy keys __title -> __page (%s)", code, ", ".join(renamed))
    if dropped:
        logger.info("aufbau draft %s: legacy __title merge dropped %s", code, ", ".join(dropped))
    if renamed:
        session = getattr(request, "session", None)
        if session is not None:
            session.modified = True


#: поля снимка, которые описывают само открытие окна, — у слитого снимка они от основы
_SNAPSHOT_IDENTITY = ("item", "at", "after", "base", "wopen")


def _rename_window(code: str, window: dict, old: str, new: str, token: str, dropped: list):
    """Снимок `old` → `new` в `window` (см. `_rename_legacy_title`); что сделано — для лога."""
    if not isinstance(window[old], dict):
        # повреждённая сессия: такой снимок «Abbrechen» не вернёт — отбросить, не падать
        window.pop(old)
        logger.warning("aufbau draft %s: broken window snapshot %s dropped", code, old)
        return [WINDOW_KEY]
    if not isinstance(window.get(new), dict):
        if new in window:
            logger.warning("aufbau draft %s: broken window snapshot %s replaced", code, new)
        window[new] = window.pop(old)
        return [WINDOW_KEY]
    mine = next((r for r in (new, old) if token and window[r].get("wopen") == token), "")
    if not mine:
        return []  # без токена (или с чужим) основы нет — оба снимка ждут своего окна
    other = old if mine == new else new
    taken: list[str] = []
    merged = _merge_snapshot(window[mine], window[other], taken, dropped)
    window.pop(old)
    window[new] = merged
    return [f"{WINDOW_KEY} merged from {other}: {', '.join(taken) or '-'}"]


def _merge_snapshot(primary: dict, secondary: dict, taken: list, dropped: list) -> dict:
    """Снимок окна `primary` и то из `secondary`, чего в нём нет (FB-33 M5b-2, ревью №1)."""
    out = copy.deepcopy(primary)
    extra = secondary.get("settings") if isinstance(secondary.get("settings"), dict) else {}
    for key, value in secondary.items():
        if key in _SNAPSHOT_IDENTITY or key == "settings":
            continue
        if key == "codes":
            have = out.setdefault("codes", [])
            mine = out.get("settings") if isinstance(out.get("settings"), dict) else {}
            for c in value or ():
                if c not in have:
                    have.append(c)
                    if c in extra:
                        out.setdefault("settings", {})[c] = copy.deepcopy(extra[c])
                    taken.append(f"codes.{c}")
                elif extra.get(c) != mine.get(c):
                    dropped.append(f"settings.{c}")
        elif key == "btr_ref" and isinstance(value, dict):
            entry = out.get("btr_ref")
            if not isinstance(entry, dict):
                out["btr_ref"] = copy.deepcopy(value)
            else:
                entry["tr"] = _merge_tr(entry.get("tr"), value.get("tr"), dropped, "btr_ref")
                if entry.get("base") is None:
                    entry["base"] = value.get("base")
            taken.append(key)
        elif key not in out:
            out[key] = copy.deepcopy(value)
            taken.append(key)
        elif out[key] != value:
            dropped.append(key)
    return out


def _merge_tr(primary, secondary, dropped: list, label: str):
    """Переводы `{язык: {ключ: текст}}`: `primary` и ключи `secondary`, которых в нём нет;
    ключ в обоих с разным текстом — остаётся `primary`, отброшенное — в `dropped`."""
    if not isinstance(secondary, dict):
        return primary
    out = copy.deepcopy(primary) if isinstance(primary, dict) else {}
    for lang, texts in secondary.items():
        if not isinstance(texts, dict):
            continue
        mine = out.get(lang)
        if not isinstance(mine, dict):
            out[lang] = copy.deepcopy(texts)
            continue
        for k, text in texts.items():
            if k not in mine:
                mine[k] = text
            elif mine[k] != text:
                dropped.append(f"{label}.{lang}.{k}")
    return out if out or isinstance(primary, dict) else primary


def get(request, code: str) -> dict | None:
    """Черновик страницы. «Пустой» (правки вернули руками, а окно блока ещё открыто —
    в нём живёт только снимок для «Abbrechen», FB-33 M3-1b) — как его нет: экран, превью
    и список черновиков показывают сохранённое."""
    draft = _raw(request, code)
    if draft is None or draft.get(IDLE_KEY):
        return None
    if is_own_code(code):
        # S-3: хост — из кода, разобранного сервером, а не из полей черновика
        draft = {**draft, "host": code.split("@", 1)[1], "home": False}
    if draft.get(SCOPE_KEY):
        from apps.core import list_panel

        if not list_panel.scope_allowed(request):
            # FB-33 M4c (ревью M1): право на типы акций отозвали — показ (`overlay`) вид
            # типу не отдаёт, как и «Speichern»; пометка — в копии, в сессию не пишется
            return {**draft, SCOPE_OFF: True}
    return draft


def _put(request, code: str, draft: dict | None) -> None:
    key = _key(code)
    drafts = dict(_all(request, key))
    if draft is None:
        drafts.pop(code, None)
    else:
        drafts.pop(code, None)  # свежий — в конец: при переполнении уходит самый старый
        drafts[code] = draft
        # FB-33 M3-1b: «пустые» (только снимок окна) — отдельный лимит и срок, места
        # настоящих черновиков они не занимают
        drafts = {c: d for c, d in drafts.items() if not (isinstance(d, dict) and _expired(d))}
        for idle, limit in ((False, MAX_DRAFTS), (True, MAX_IDLE)):
            mine = [c for c, d in drafts.items() if bool((d or {}).get(IDLE_KEY)) is idle]
            for c in mine[: max(len(mine) - limit, 0)]:
                drafts.pop(c)
        if key == OWN_KEY:
            _check_own_size(draft, drafts)  # до записи в сессию: отказ её не меняет
    if drafts:
        request.session[key] = drafts
    else:
        request.session.pop(key, None)
    request.session.modified = True  # вложенный словарь: сессия видит правку явно


def _size(value) -> int:
    return len(json.dumps(value, ensure_ascii=False, default=str).encode())


def _check_own_size(draft: dict, drafts: dict) -> None:
    """§4.4 (S-11, Р3-S7): черновик страницы своей структуры не больше `DRAFT_MAX_BYTES`, весь
    ключ `aufbau_own` вместе со снимками окон — не больше `DRAFTS_TOTAL_MAX_BYTES`; иначе
    отказ операции существующим сообщением потолка."""
    from apps.core import object_structure

    if _size(draft) > object_structure.DRAFT_MAX_BYTES:
        raise site_schema.SchemaError("too_big")
    if _size(drafts) > object_structure.DRAFTS_TOTAL_MAX_BYTES:
        raise site_schema.SchemaError("too_big")


def dirty_codes(request) -> list[str]:
    """Коды страниц с несохранёнными правками (для пометок в списке страниц) — оба ключа
    сессии (Р3-S7)."""
    codes = [code for code in _all(request) if not is_own_code(code)]
    codes += [code for code in _all(request, OWN_KEY) if is_own_code(code)]
    return [code for code in codes if get(request, code)]


def overlay(config: dict, draft: dict, *, scope: bool = True) -> dict:
    """Копия `config` с блоками черновика на месте сохранённых — для показа схемы и
    превью. Базу не читает: хост записан в самом черновике. `scope=False` (окно блока) —
    блоки «Liste» с охватом «Den ganzen Typ» остаются со своими осями вида (FB-33 M4c)."""
    out = copy.deepcopy(config)
    home, host = bool(draft.get("home")), str(draft.get("host") or "")
    items = copy.deepcopy(draft.get("items") or [])
    from apps.tenants import siteconfig

    if draft.get("sv") == OWN_FORM:
        # FB-33 M6c2b: структура своей страницы — копией черновика (`page(draft=…)`, строки
        # экрана — `_own_overlay`); сюда — только части «не структуры» (§7.2a)
        _own_overlay(out, draft)
    elif home:
        site_schema.lift_hero_choice(out, items)  # FB-29.2: выбор баннеров главной
        # FB-33 M3-5c: переводы блоков — за своим блоком и в показе черновика (как `store_items`)
        siteconfig.realign_block_overlays(out, new_sections=items)
        out["sections"] = items
    elif host:
        from apps.core import detail_parts

        if detail_parts.module_of(host):  # FB-31 P5: порядок/видимость разделов — на место
            items = detail_parts.lift(out, host, items)
        # R8 (превью разделов объекта служебным ключом) снят, 20-m7a-r8: объект любого вида идёт
        # своей структурой (`sv == OWN_FORM`), черновика старой формы у него нет (`_drop_old_form`)
        page_blocks = dict(out.get("page_blocks") or {})
        page_blocks[host] = items
        siteconfig.realign_block_overlays(out, new_page_blocks=page_blocks)  # FB-33 M3-5c
        out["page_blocks"] = page_blocks
    if host == "info" and "contact" in draft and not _has_section_rows(draft):
        # FB-32 S6a: черновик, начатый до строк разделов, — карточка контактов как раньше
        if draft["contact"]:
            out.pop("about_contact", None)
        else:
            out["about_contact"] = False
    if "title" in draft:
        _put_title(out, host, draft["title"])
    if "next" in draft:
        _put_next(out, draft["next"])
    if "csum" in draft:  # 23k: тексты итога корзины
        detail_parts.put_cart_summary(out, draft["csum"])
    if "seo" in draft:  # FB-33 M3-6: SEO страницы из окна «Einstellungen der Seite»
        from apps.core import page_window

        page_window.put_shown(out, host, draft)
    if "form" in draft and site_schema.form_of(host):
        out = _put_form(out, draft, site_schema.form_of(host))
    if draft.get(FORM_ASK) and site_schema.form_of(host):
        out[form_spec_key()] = copy.deepcopy(draft[FORM_ASK])  # 21h: ждёт подтверждения типа
    if "faq" in draft:
        _put_faq_shown(out, draft)
    if "faq_title" in draft:  # FB-33 E5: общий заголовок FAQ — в окне и «Vorschau»
        from apps.core import faq_content

        faq_content.put_title(out, draft["faq_title"])

    if "ofaq" in draft or _block_i18n().explicit(draft, "ofaq"):  # свои вопросы — в превью
        _object_faq().put_shown(out, draft)
    if "htx" in draft:  # FB-33 стопка 15 M5e-1b: тексты секций главной — до переводов окна
        _home_texts().put_shown(out, draft)
    if "btr" in draft:  # FB-33 M3-5c: переводы текстов блока из окна
        _block_i18n().put_shown(out, draft)
    if scope and draft.get(SCOPE_KEY) and not draft.get(SCOPE_OFF):
        # FB-33 M4c: «Den ganzen Typ» — предпросмотр показывает то, что запишет «Speichern»
        from apps.core import list_blocks

        rows = copy.deepcopy(items) if draft.get("sv") == OWN_FORM else _scope_rows(out, home, host)
        list_blocks.apply_type_scope(out, draft[SCOPE_KEY], rows)
    return _apply_settings(out, draft)


# ───────────── FB-33 M3-5b: вопросы FAQ в окне блока (вкладка «Texte») ─────────────
# Вопросы — общие для всех страниц (`site_config["faq"]`), пишет их `faq_content`. Черновик
# держит состояние правки (`faq` = {items, src}, src — индекс вопроса в сохранённом списке)
# и отпечаток сохранённого на первой правке (`faq_base`) — вне `_saved_state`: черновик другой
# страницы с нетронутым FAQ не конфликтует, когда вопросы правят в Студии. Состояние, равное
# сохранённому, черновик не держит (как `form`).
FAQ_KEYS = ("faq", "faq_base")
#: FB-33 E5: общий заголовок FAQ (`section_titles.faq`) из окна — правка и сохранённое на
#: первой правке (вне `_saved_state`, как вопросы); пишет `faq_content.put_title`
FAQ_TITLE_KEYS = ("faq_title", "faq_title_base")
#: сессия: номер вопроса, который только что двигали (окно откроет его, один раз)
FAQ_OPENED = "aufbau_faq_opened"


def _is_faq_row(draft: dict, item) -> bool:
    """Строка, в окне которой правятся общие вопросы: секция главной и блок «FAQ» страниц
    (у детальных секция «faq» — свои вопросы объекта, не эти)."""
    from apps.tenants import siteconfig

    if not isinstance(item, dict):
        return False
    key = item.get("key") or ""
    if key == "faq" and not item.get("id"):
        return bool(draft.get("home"))
    # FB-33 M2b-2b: блок со своими вопросами объекта (`data.source == "object"`) — не общий FAQ
    data = item.get("data")
    if isinstance(data, dict) and data.get("source") == "object":
        return False
    return bool(item.get("id")) and (siteconfig.cblock_type(key) or key) == "faq_ref"


def _row(draft: dict, ref: str):
    return next((it for it in draft.get("items") or [] if _ident(it) == ref), None)


def is_faq_edit(request, draft: dict, ref: str, op_name: str) -> bool:
    """Форма вопросов окна (сентинел `faq_present`, без `panel_present`) — правка FAQ."""
    post = getattr(request, "POST", None) or {}
    return (
        op_name in ("update", "faq_update")
        and post.get("faq_present") == "1"
        and _is_faq_row(draft, _row(draft, ref))
    )


def _is_tiles_edit(draft: dict, ref: str, op_name: str, fields) -> bool:
    from apps.tenants import siteconfig

    item = _row(draft, ref)
    key = (item or {}).get("key") or ""
    return (
        op_name == "update"
        and isinstance(fields, dict)
        and fields.get("tiles_present") == "1"
        and bool((item or {}).get("id"))
        and (siteconfig.cblock_type(key) or key) == "quick_links"
    )


def _tiles_op(draft: dict, ref: str, fields: dict, notes: list | None = None) -> None:
    """Форма плашек окна → данные блока (`hero_tiles.update_data`); без изменений — блок не
    трогаем (канонизация не создаёт «правку»). Форма несёт отпечаток данных, с которых
    открыта (`tiles_rev`): не совпал (другая вкладка успела сменить набор) — отказ."""
    from apps.core import hero_tiles

    item = _row(draft, ref)
    old = hero_tiles.clean_data(item.get("data") or {})
    if fields.get("tiles_rev") != hero_tiles.revision(old):
        if notes is not None:
            notes.append(hero_tiles.stale_note())
        return
    new = hero_tiles.update_data(old, fields)
    if new != old:
        item["data"] = new


def faq_conflict(config: dict, draft: dict) -> bool:
    """Вопросы, которые держит черновик, успели изменить в другом месте (Студия, канва)."""
    from apps.core import faq_content

    if "faq" not in draft:
        return False
    return draft.get("faq_base") != faq_content.fingerprint(faq_content.base_items(config))


def ofaq_conflict(draft: dict, host: str, obj=None) -> bool:
    """3.7: свои вопросы объекта, которые держит черновик, успели изменить в другом месте
    (отпечаток `ofaq_base`; «Speichern» без `force` в этом случае отказывает). `obj` — объект
    страницы, если вызывающий его уже нашёл (`_own_info`), иначе — поиск по хосту."""
    from apps.core import detail_parts, object_faq

    kind = detail_parts.object_kind(host)
    if kind not in object_faq.KINDS or not isinstance(draft.get("ofaq"), dict):
        return False
    if obj is None:
        obj = detail_parts.object_for_host(host)
    return obj is not None and draft.get("ofaq_base") != object_faq.fingerprint(obj, kind)


def title_conflict(config: dict, draft: dict) -> bool:
    """FB-33 E5: общий заголовок FAQ, который держит черновик, успели изменить в другом месте
    (только пока в черновике есть строка FAQ — без неё заголовок и не публикуется)."""
    from apps.core import faq_content

    if "faq_title" not in draft:
        return False
    if not any(_is_faq_row(draft, it) for it in draft.get("items") or ()):
        return False
    return draft.get("faq_title_base") != faq_content.title(config)


def _faq_op(config: dict, draft: dict, ref: str, post, notes: list | None, request=None) -> str:
    """Правка вопросов в черновике. Кнопки ↑↓/Entfernen несут отпечаток состояния (`faq_rev`):
    вторая вкладка браузера со старым номером — отказ с сообщением, ничего не меняется."""
    from apps.core import faq_content

    items, src = faq_content.state(config, draft)
    saved = faq_content.base_items(config)
    stale = post.get("faq_rev") != faq_content.revision(items, src)
    if "faq" not in draft and post.get("faq_base") not in (None, faq_content.fingerprint(saved)):
        stale = True
    if stale:
        if notes is not None:
            notes.append(faq_content.stale_note())
        return ref
    info: dict = {}
    new_items, new_src = faq_content.apply_ops(items, src, post, notes, info)
    session = getattr(request, "session", None)
    if session is not None and "opened" in info:
        # ревью a11y: после ↑↓ окно открывает сдвинутый вопрос и ставит на него фокус (раз)
        session[FAQ_OPENED] = info["opened"]
    if new_items == saved and new_src == list(range(len(saved))):
        for key in FAQ_KEYS:  # вернули как сохранено — правки нет
            draft.pop(key, None)
    else:
        draft["faq"] = {"items": new_items, "src": new_src}
        draft.setdefault("faq_base", faq_content.fingerprint(saved))
    if "faq_title" in post:  # FB-33 E5: поле есть только у общего источника (H3)
        _faq_title_op(config, draft, post.get("faq_title"))
    return ref


def _faq_title_op(config: dict, draft: dict, value) -> None:
    """FB-33 E5: общий заголовок FAQ в черновике; равный сохранённому — правки нет (ревью H2)."""
    from apps.core import faq_content

    saved = faq_content.title(config)
    new = faq_content.clean_title(value)
    if new == saved:
        for key in FAQ_TITLE_KEYS:
            draft.pop(key, None)
    else:
        draft["faq_title"] = new
        draft.setdefault("faq_title_base", saved)


def _put_faq_shown(config: dict, draft: dict) -> None:
    """Вопросы черновика — для показа и превью (переводы тем же писателем; сохранённое успели
    изменить — по тексту, без записи в лог на каждый показ)."""
    from apps.core import faq_content

    pending = draft.get("faq") or {}
    src = pending.get("src") if not faq_conflict(config, draft) else None
    # FB-33 M3-5c: переводы вопросов из окна — тем же писателем (без конфликта)
    tr = _block_i18n().explicit(draft, "faq")  # ревью M1: у своего пункта и при конфликте
    faq_content.put(
        config, pending.get("items") or [], src, explicit=tr, explicit_src=pending.get("src")
    )


# ───────────── FB-33 M2i-5: поля формы заявки (вкладка «Felder») ─────────────
# Черновик хранит состояние вкладки (`form`) и сохранённое на момент первой правки
# (`form_base`) — вне `_saved_state`/отпечатка: правка старой панели «Anfrage-Formular» между
# ними не конфликт, запись сливает трёхсторонне (`form_spec.merge`, ревью H2).
FORM_KEYS = ("form", "form_base")
#: 21h (Л30): {id вопроса: новый тип} — смена «Art der Antwort» ждёт подтверждения (`form_op`
#: ниже): без JS второй POST (`f_type_ok`/`f_type_no`), с JS — диалог `aufbau.js`. Не данные
#: сайта: «Speichern» не пишет, «Fertig»/«Abbrechen» снимают; показ — `form_spec.ASK_KEY`.
FORM_ASK = "form_ask"

# FB-33 стопка 3: части черновика ВНЕ `_saved_state`/отпечатка — одна таблица для `_settle`
# (черновик только с такой частью не «чистый») и `_revert` («Abbrechen» окна). Новый срез
# дописывает СВОЮ строку (между строками разных срезов — зазор, чтобы стопка собиралась
# без ручного слияния); снимок (`_snapshot`) у каждой части свой — там условие по строке.
SIDE_PARTS = (
    ("form", FORM_KEYS),  # FB-33 M2i-5 «Felder»
    ("faq", FAQ_KEYS),  # FB-33 M3-5b вопросы FAQ
    ("faq_title", FAQ_TITLE_KEYS),  # FB-33 E5 общий заголовок FAQ (снимок — у строки FAQ)
    ("ofaq", ("ofaq", "ofaq_base")),  # FB-33 M2b-2b свои вопросы объекта (`object_faq`)
    ("show_on", ("show_on", "show_on_base")),  # FB-33 M3-6 «Wo zeigen» баннера (`window_banner`)
    ("btr", ("btr", "btr_base")),  # FB-33 M3-5c переводы текстов блока (`block_i18n`)
    ("scope", ("scope", "scope_base")),  # FB-33 M4c охват вида «Liste» (снимок — по блоку)
    ("htx", ("htx", "htx_base")),  # FB-33 стопка 15 M5e-1b тексты секций главной (`home_texts`)
    ("form_ask", ("form_ask",)),  # 21h (Л30): смена типа своего вопроса ждёт подтверждения
)

# ───────────── FB-33 M4c: «Ansicht gilt für» блока «Liste» в окне блока ─────────────
# Охват «Den ganzen Typ» — не данные блока (`siteconfig._clean_list_block` его не хранит):
# черновик держит выбор отдельно, {id блока: тип акции на момент выбора}, и отпечатки
# сохранённых настроек затронутых типов на момент выбора (`scope_base`, {тип: отпечаток}) —
# вне `_saved_state`: правка «Aktionstypen» конфликтует только с черновиком, который сам
# отдаёт вид этому типу. Вид типу отдаёт `list_blocks.apply_type_scope` — в показе и в
# «Speichern». У типа — один источник вида: выбор у блока снимает выбор у других блоков типа.
SCOPE_KEY = "scope"
SCOPE_BASE = "scope_base"
#: пометка копии черновика из `get`: права на типы акций нет — показ вид типу не отдаёт
SCOPE_OFF = "scope_off"


def scope_of(draft: dict | None, ref: str) -> str:
    """Выбранный охват вида блока `ref`: "type" или ""."""
    pending = (draft or {}).get(SCOPE_KEY)
    return "type" if isinstance(pending, dict) and pending.get(ref) else ""


def _scope_rows(config: dict, home: bool, host: str):
    """Строки страницы черновика в `config` — только их блоки отдают вид типу (ревью L1)."""
    if home:
        return config.get("sections")
    pages = config.get("page_blocks")
    return pages.get(host) if isinstance(pages, dict) else None


def _type_fingerprint(config: dict, kind: str) -> str:
    from apps.promotions import promo_types

    # разобранные настройки: запись «только шаблон» строкой и словарём — одно и то же
    return _fingerprint(promo_types.settings_for(config.get("promo_groups"), kind))


def promo_types_allowed(request) -> bool:
    """Право писать настройки типа акции (`promo_groups`) — маршрут экрана «Aktionstypen»,
    как у `list_panel.scope_allowed`, но строго: без пользователя или без членства — нет
    (решение владельца 2026-11-30: общие ключи со страницы объекта — только с правом типа;
    `scope_allowed` для хрома пропускает не членов команды)."""
    from apps.core import view_perms

    user = getattr(request, "user", None)
    return user is not None and view_perms.allowed(user, "promotions:promo-type-save", "POST")


def _take_scope(request, draft: dict, ref: str, wanted: str, allowed: bool | None = None) -> None:
    """Поле «Ansicht gilt für» формы окна — в черновик, с типом блока на момент выбора.
    Без права на типы акций поддельный запрос охват не ставит (поля в окне нет); блок без
    своих осей вида охват не получает. Выбор у блока снимает выбор у других блоков типа.
    `allowed` — право, проверенное вызывающим (страница своей структуры — строго,
    `promo_types_allowed`); None — `list_panel.scope_allowed`."""
    from apps.core import list_blocks, list_panel

    if allowed is None:
        allowed = list_panel.scope_allowed(request)

    pending = dict(draft.get(SCOPE_KEY) or {}) if isinstance(draft.get(SCOPE_KEY), dict) else {}
    if wanted != "type":
        pending.pop(ref, None)
    elif ref not in pending and allowed:
        item = next((it for it in draft.get("items") or [] if _ident(it) == ref), None)
        kind = list_blocks.type_scope_kind(item)
        if kind:
            pending = {r: k for r, k in pending.items() if k != kind}
            pending[ref] = kind
    draft[SCOPE_KEY] = pending


def _sync_scope(config: dict, draft: dict) -> None:
    """Охват держится только у блоков черновика, которые могут отдать вид ТОМУ ЖЕ типу, что
    при выборе («Liste», акции, свои оси вида): блок удалили, сменили источник или тип, оси
    сбросили — выбор снят. Отпечаток типа — с первой правки, где тип появился среди
    затронутых."""
    from apps.core import list_blocks

    pending = draft.get(SCOPE_KEY)
    pending = pending if isinstance(pending, dict) else {}
    kinds = {
        it["id"]: pending[it["id"]]
        for it in draft.get("items") or []
        if isinstance(it, dict)
        and it.get("id") in pending
        and pending[it["id"]]
        and list_blocks.type_scope_kind(it) == pending[it["id"]]
    }
    if not kinds:
        draft.pop(SCOPE_KEY, None)
        draft.pop(SCOPE_BASE, None)
        return
    base = draft.get(SCOPE_BASE) if isinstance(draft.get(SCOPE_BASE), dict) else {}
    draft[SCOPE_KEY] = kinds
    draft[SCOPE_BASE] = {
        kind: base.get(kind) or _type_fingerprint(config, kind)
        for kind in sorted(set(kinds.values()))
    }


def _scope_conflict(config: dict, draft: dict) -> bool:
    """Настройки типа акции, которому черновик отдаёт вид, изменили в другом месте."""
    base = draft.get(SCOPE_BASE)
    if not isinstance(base, dict) or not draft.get(SCOPE_KEY):
        return False
    return any(_type_fingerprint(config, kind) != mark for kind, mark in base.items())


def form_state(config: dict, draft: dict, notes: list | None = None, form: str = "anfrage") -> dict:
    """Состояние вкладки черновика поверх СЕЙЧАС сохранённого `config` (трёхстороннее).
    FB-33 C5: `form` — форма страницы черновика (`site_schema.form_of`: заявка, корзина)."""
    from apps.core import form_spec

    saved = form_spec.edit_state(config, form)
    if "form" not in draft:
        return saved
    return form_spec.merge(draft.get("form_base", saved), draft["form"], saved, form, notes)


def _put_form(config: dict, draft: dict, form: str = "anfrage") -> dict:
    """Поля формы черновика — для показа и превью тем же писателем `form_spec.put`, что и
    «Speichern» (на копии: при отказе — сохранённое, отметка `FORM_ERROR_KEY` для экрана)."""
    from apps.core import form_spec

    state = form_state(config, draft, form=form)
    out = copy.deepcopy(config)
    try:
        form_spec.put(out, form, state)
    except form_spec.FormSpecError:
        config[form_spec.FORM_ERROR_KEY] = True
        out = config
    out[form_spec.EDIT_KEY] = state  # панель — с временными id
    return out


def form_spec_key() -> str:
    from apps.core import form_spec

    return form_spec.ASK_KEY


def _form_op_asking(tenant, config, draft, fields, notes, host):
    """21h (Л30): вкладка «Felder» — смена типа своего вопроса не пишется, пока владелец не
    подтвердил (`form_spec.split_type_changes`); остальные правки того же POST идут как обычно,
    вопрос о типе — в черновик (`form_ask`), его покажет окно (без JS — кнопки второго POST).
    Новый POST без смены типа снимает прежний вопрос."""
    from apps.core import form_spec

    asks: dict = {}
    if isinstance(fields, dict):
        current = form_state(config, draft, form=site_schema.form_of(host))
        fields, asks = form_spec.split_type_changes(fields, current)
    ref = site_schema.form_op(tenant, config, draft, fields, notes, host)
    if asks:  # ревью M3: вопрос, удалённый тем же POST, о типе уже не спрашиваем
        left = {
            q.get("id")
            for q in form_state(config, draft, form=site_schema.form_of(host)).get("custom") or ()
            if isinstance(q, dict)
        }
        asks = {qid: kind for qid, kind in asks.items() if qid in left}
    if asks:
        draft[FORM_ASK] = asks
    else:
        draft.pop(FORM_ASK, None)
    return ref


def _seed_legacy_title(config: dict, draft: dict, saved: dict, host: str) -> None:
    """Ревью 1 (M5e-2b): черновик, начатый до шапки в черновике (у каталога — до среза), без
    `title`. Правка шапки идёт от сохранённой (иначе правка только заголовка стёрла бы
    вступление); отпечаток основы переносится, только если в остальном он совпадает (иначе
    конфликт остаётся конфликтом)."""
    if "title" in draft or "title" not in saved:
        return
    fresh = _base_fingerprint(saved, config, draft) == draft.get("base")
    draft["title"] = copy.deepcopy(saved["title"])
    if fresh:
        draft["base"] = _base_fingerprint(saved, config, draft)
    logger.warning(
        "aufbau draft %s: started without the page head — title seeded from saved (%s)",
        host,
        "rebased" if fresh else "conflict kept",
    )


def _put_title(config: dict, host: str, title) -> None:
    """FB-33 M2d: «Seitentitel» страницы `host` — единственным писателем шапки
    (`page_title.put_head`: `page_titles` у списков и форм, ключи каталога у «Produkte»)."""
    from apps.core import page_title

    page_title.put_head(config, host, title)


def _put_next(config: dict, text) -> None:
    """FB-33 M2h-5: «Was passiert jetzt» подтверждения (пусто — ключа нет)."""
    from apps.core import confirmation_page

    value = confirmation_page.clean_next(text)
    if value:
        config[confirmation_page.NEXT_KEY] = value
    else:
        config.pop(confirmation_page.NEXT_KEY, None)


#: поля вида строки/★, каждое изменение которых — правка черновика
_VIEW_FIELDS = ("style", "grid", "grouping", "focus")


def changes(saved: dict, draft: dict) -> int:
    """Число несохранённых изменений: добавлено + удалено + скрыто/показано +
    ширина + порядок (один раз) + карточка контактов."""

    def ident(item):
        return item.get("id") or item.get("key")

    saved = _without_default_rows(saved, draft)  # 21c2/21d2: черновик до умолчаний строк
    old = {ident(i): i for i in saved["items"]}
    new = {ident(i): i for i in draft["items"]}
    common = [k for k in new if k in old]
    count = len(set(new) - set(old)) + len(set(old) - set(new))
    count += sum(
        1 for k in common if bool(old[k].get("enabled", True)) != bool(new[k].get("enabled", True))
    )
    # FB-27 R3: ширина и «с новой строки» — одно изменение на блок.
    count += sum(
        1
        for k in common
        if (old[k].get("width") or "contained", bool(old[k].get("newline")))
        != (new[k].get("width") or "contained", bool(new[k].get("newline")))
    )
    # FB-33 ст.23 23h (Л62): «Zeigen auf» — одно изменение на блок
    from apps.tenants import siteconfig

    count += sum(
        1
        for k in common
        if siteconfig._clean_hidden_on(old[k].get("hidden_on"))
        != siteconfig._clean_hidden_on(new[k].get("hidden_on"))
    )
    # FB-27 R3b: содержимое блока (текст, подпись, ссылка) — одно изменение на блок;
    # FB-33 M2e: смена вида (ключ блока при том же id) — тоже
    count += sum(
        1
        for k in common
        if (old[k].get("data") or {}) != (new[k].get("data") or {})
        or old[k].get("key") != new[k].get("key")
    )
    # FB-30.16 (ревью R4): вид блоков каталога (вид «Kategorien», вид/сетка ★)
    count += sum(
        1
        for k in common
        # FB-31 P3 (ревью R5): и абзацы ★ «Aktionen», и «Im Fokus»
        if tuple(old[k].get(f) for f in _VIEW_FIELDS) != tuple(new[k].get(f) for f in _VIEW_FIELDS)
    )
    if [k for k in old if k in new] != common:
        count += 1
    if (
        "contact" in draft
        and not _has_section_rows(draft)
        and bool(draft["contact"]) != bool(saved.get("contact", True))
    ):
        count += 1
    from apps.core import page_window, window_banner

    count += page_window.changed(draft, saved) + window_banner.count(draft)  # FB-33 M3-6

    # FB-33 M2d: «Seitentitel» — одно изменение
    if "title" in draft and draft["title"] != saved.get("title", {}):
        count += 1
    if "next" in draft and draft["next"] != saved.get("next", ""):
        count += 1  # FB-33 M2h-5
    if "csum" in draft and draft["csum"] != saved.get("csum", draft["csum"]):
        count += 1  # 23k: тексты итога корзины — одно изменение
    # FB-33 M2i-5: вкладка «Felder» — одно изменение; «равно сохранённому» черновик не держит
    # (`site_schema.form_op` снимает ключи), поэтому сравнение с сохранённым не нужно
    if "form" in draft:
        count += 1
    if draft.get(FORM_ASK):  # ревью 21h M1: неотвеченный вопрос о типе — одно изменение
        count += 1
    if "faq" in draft:  # FB-33 M3-5b: вопросы FAQ — одно изменение
        count += 1
    if "faq_title" in draft:  # FB-33 E5: общий заголовок FAQ — своё одно изменение
        count += 1

    if "ofaq" in draft:  # FB-33 M2b-2b: свои вопросы объекта — одно изменение
        count += 1
    count += _block_i18n().count(draft)  # FB-33 M3-5c: переводы — одно на окно блока
    count += len(_home_texts().clean_htx(draft))  # стопка 15 M5e-1b: тексты — одно на секцию
    if isinstance(draft.get(SCOPE_KEY), dict):  # FB-33 M4c: охват вида — одно на блок
        count += len(draft[SCOPE_KEY])
    # FB-27 R4: настройки типа страницы — по одному изменению на настройку.
    count += len(_settings(draft))
    return count


def info(request, config: dict, code: str) -> dict:
    """Состояние черновика страницы для экрана: {"count", "conflict"} (count=0 — чисто)."""
    draft = get(request, code)
    if not draft:
        return {"count": 0, "conflict": False, "skipped": False}
    if is_own_code(code):  # FB-33 M6c2b
        return _own_info(request, config, code, draft)
    saved = _saved_state(config, bool(draft.get("home")), str(draft.get("host") or ""))
    from apps.core import window_banner

    banner_moved = window_banner.conflict(draft)  # FB-33 M3-6: «Wo zeigen» правили в библиотеке
    return {
        "count": changes(saved, draft),
        "conflict": banner_moved
        or _base_fingerprint(saved, config, draft) != draft.get("base")
        or _keys_conflict(config, draft)
        or _scope_conflict(config, draft)  # FB-33 M4c
        or faq_conflict(config, draft)
        # 3.7: свои вопросы объекта; сейчас недостижимо (объект любого вида идёт `_own_info`) —
        # на случай заполнения `NOT_YET_EDITABLE`
        or ofaq_conflict(draft, str(draft.get("host") or ""))
        or title_conflict(config, draft)  # FB-33 E5: экран конфликта с «Trotzdem speichern»
        or _block_i18n().conflict(config, draft)  # FB-33 M3-5c
        or bool(_home_texts().conflicts(config, draft)),  # стопка 15 M5e-1b
        "skipped": False,
    }


def _keys_conflict(config: dict, draft: dict) -> bool:
    """Значение настройки, которую держит черновик, успели изменить в другом месте."""
    if "kbase" not in draft:  # черновик без настроек (или начатый до R4)
        return False
    return _keys_fingerprint(config, draft.get("kcodes")) != draft["kbase"]


# ───────────── FB-33 M3-1b: окно блока — «Fertig» и «Abbrechen» ─────────────
#: снимки блоков на момент открытия окна: {ref: прообраз}; вне `_saved_state` (отпечаток,
#: счётчик и конфликт их не видят)
WINDOW_KEY = "window"
#: черновик без правок, который держится только ради снимка (см. `get`)
IDLE_KEY = "idle"
IDLE_AT = "idle_at"
#: «пустой» черновик живёт сутки и не занимает места настоящих (`MAX_DRAFTS`)
IDLE_TTL = 24 * 3600
MAX_IDLE = 10
#: снимков не больше трёх (по блоку; две вкладки браузера — два снимка)
WINDOW_MAX = 3
WINDOW_OPS = ("window_done",)
#: операции не из окна блока (перетаскивание в списке, добавление) — снимка не пишут
_NO_SNAPSHOT_OPS = frozenset({"add", "add_row", "adopt", "reset", "move", "delete", "revert"})
#: токен открытия окна (`wopen`): новый при каждом открытии, переживает действия окна
_TOKEN_RE = re.compile(r"^[A-Za-z0-9_-]{4,32}$")
#: итог «Abbrechen»
CANCEL_DONE, CANCEL_NOTHING, CANCEL_CONFLICT = "done", "nothing", "conflict"


def new_token() -> str:
    return secrets.token_urlsafe(6)


def clean_token(value) -> str:
    return value if isinstance(value, str) and _TOKEN_RE.match(value) else ""


def _ident(item) -> str:
    return (item.get("id") or item.get("key") or "") if isinstance(item, dict) else ""


def _window_setting_codes(tenant, code: str, ref: str) -> list[str]:
    """Настройки, которые правятся в окне строки `ref`: свои у строки раздела, все
    настройки типа — у строки, которую даёт единое правило `site_schema.page_row_ref` (★,
    носитель или «Einstellungen der Seite» — как их показывает окно)."""
    own = site_schema.row_settings(code, ref)
    if own:
        return list(own)
    # FB-33 M5b-1 (ревью): строка — по правилу без проверки настроек; их список — ниже, со
    # своим предупреждением на сбой
    if ref and ref == site_schema.page_row_ref(None, code):
        try:
            return list(site_schema.setting_codes(tenant, code))
        except site_schema.SchemaError:
            # снимок без настроек: «Abbrechen» их не вернёт — видно в логе, не молча
            logger.warning("aufbau window: setting codes of %s/%s unavailable", code, ref)
            return []
    return []


def _record_codes(draft: dict, proto: dict, codes) -> None:
    """Прежнее значение настроек — до первой их правки в этом окне (и «на все списки»)."""
    pending = _settings(draft)
    have = proto.setdefault("codes", [])
    for c in codes or ():
        if c not in have:
            have.append(c)
            if c in pending:
                proto.setdefault("settings", {})[c] = copy.deepcopy(pending[c])


def _snapshot(tenant, code, host, draft, ref, token="", codes=(), source=None) -> None:
    """Прообраз блока `ref` в `draft` — на первой правке после открытия окна. Без токена
    открытия (`wopen`: правка не из окна — список «Blöcke», меню строки) снимка нет; другое
    открытие (другой токен) — снимок заново. `source` — состояние ДО правки: снимок
    записывают после успешной операции (ревью 2)."""
    from apps.core import confirmation_page
    from apps.tenants import siteconfig

    if not token or not ref:
        return
    source = draft if source is None else source
    window = dict(draft.get(WINDOW_KEY) or {}) if isinstance(draft.get(WINDOW_KEY), dict) else {}
    old = window.get(ref)
    if isinstance(old, dict) and old.get("wopen") == token:
        _record_codes(source, old, codes)
        if "title" not in old and _window_has_title(host, ref):
            # FB-33 M5b-2 (ревью №2): окно ★-строки, открытое до деплоя, полей заголовка не
            # несло — заголовок в снимок попадает до первой правки в этом окне после деплоя
            # (до неё заголовок в этом окне не правили): «Abbrechen» откатит и его
            old["title"] = ["title" in source, copy.deepcopy(source.get("title"))]
        if "faq_title" not in old and isinstance(old.get("faq"), dict):
            # FB-33 E5: окно FAQ, открытое до деплоя, — заголовок в снимок до первой правки
            old["faq_title"] = {k: source[k] for k in FAQ_TITLE_KEYS if k in source}
        draft[WINDOW_KEY] = window
        return
    items = source.get("items") or []
    at = next((i for i, it in enumerate(items) if _ident(it) == ref), None)
    proto = {
        "item": copy.deepcopy(items[at]) if at is not None else None,
        "at": at,
        # место — по соседу сверху (индекс сдвигается, когда в другой вкладке правят выше)
        "after": _ident(items[at - 1]) if at else None,
        "base": source.get("base"),
        "wopen": token,
    }
    if _window_has_title(host, ref):
        proto["title"] = ["title" in source, copy.deepcopy(source.get("title"))]
    if host == confirmation_page.HOST and ref == site_schema.NEXT_REF:
        proto["next"] = ["next" in source, source.get("next")]
    if detail_parts.is_cart_summary(host, ref):  # 23k: «Abbrechen» возвращает тексты итога
        proto["csum"] = ["csum" in source, copy.deepcopy(source.get("csum"))]
    if ref == site_schema.PAGE_REF:  # FB-33 M3-6: SEO страницы — в окне «Einstellungen»
        proto["seo"] = ["seo" in source, copy.deepcopy(source.get("seo"))]
        proto["seo_base"] = ["seo_base" in source, copy.deepcopy(source.get("seo_base"))]
    if at is not None and site_schema.banner_place(items[at]):  # M3-6: «Wo zeigen»
        # 3.12: только баннеры ЭТОГО блока — «Abbrechen» не возвращает места другого блока
        pks = _banner_pks(items[at])
        proto["show_on"] = {
            "pks": pks,
            **{
                k: {pk: copy.deepcopy(source[k][pk]) for pk in pks if pk in source[k]}
                for k in dict(SIDE_PARTS)["show_on"]
                if isinstance(source.get(k), dict)
            },
        }

    if site_schema.form_of(host) and ref == site_schema.FORM_REF:
        proto["form"] = {k: copy.deepcopy(source[k]) for k in FORM_KEYS if k in source}
        proto["form_ask"] = {}  # 21h: «Abbrechen» снимает вопрос о типе (ключа в снимке нет)
    if at is not None and _is_faq_row(source, items[at]):  # FB-33 M3-5b: вопросы FAQ
        proto["faq"] = {k: copy.deepcopy(source[k]) for k in FAQ_KEYS if k in source}
        # FB-33 E5: общий заголовок FAQ — «Abbrechen» по той же таблице `SIDE_PARTS`
        proto["faq_title"] = {k: source[k] for k in FAQ_TITLE_KEYS if k in source}

    if at is not None and siteconfig.cblock_type(items[at].get("key")) == "list":
        # FB-33 M4c: охват только этого блока (тип на момент выбора или "")
        was = source.get(SCOPE_KEY)
        proto[SCOPE_KEY] = str((was.get(ref) if isinstance(was, dict) else "") or "")

    _object_faq().snapshot(proto, source, items[at] if at is not None else None)  # M2b-2b
    _block_i18n().snapshot(proto, source, ref)  # FB-33 M3-5c: переводы только этого окна
    row = items[at] if at is not None else None
    if source.get("home") and isinstance(row, dict) and not row.get("id"):
        if row.get("key") in _home_texts().FIELDS:  # стопка 15 M5e-1b: тексты этой секции
            _home_texts().snapshot(proto, source, row["key"])
    _record_codes(source, proto, [*_window_setting_codes(tenant, code, ref), *codes])
    window.pop(ref, None)
    idents = {_ident(it) for it in draft.get("items") or []}
    # снимки блоков, которых больше нет, места не занимают
    window = {
        r: p
        for r, p in window.items()
        if isinstance(p, dict) and (p.get("item") is None or r in idents)
    }
    window[ref] = proto
    while len(window) > WINDOW_MAX:
        window.pop(next(iter(window)))
    draft[WINDOW_KEY] = window


def _window_has_title(host: str, ref: str) -> bool:
    """Окно строки `ref` несёт поля «Seitentitel»: старая строка `__title` или (FB-33 M5b-2,
    после слияния) ★-строка страницы с заголовком."""
    from apps.core import page_title

    if site_schema.is_title_alias(ref):
        return True
    return ref == site_schema.PAGE_REF and page_title.has_head(host)


def _alias(ref: str) -> str:
    """FB-33 M5b-2: ref окна после слияния ★-строк (`__title` → `__page`)."""
    return site_schema.page_ref(ref)


def _drop_snapshot(draft: dict, ref: str) -> None:
    window = {k: v for k, v in (draft.get(WINDOW_KEY) or {}).items() if k != ref}
    if window:
        draft[WINDOW_KEY] = window
    else:
        draft.pop(WINDOW_KEY, None)


def _restore_key(draft: dict, key: str, entry) -> None:
    present, value = entry
    if present:
        draft[key] = value
    else:
        draft.pop(key, None)


def _place(items: list, proto: dict) -> int:
    """Куда вернуть строку: сразу после прежнего соседа сверху; его нет — прежний индекс."""
    after = proto.get("after")
    if "after" in proto and after is None:
        return 0
    if after:
        at = next((i for i, it in enumerate(items) if _ident(it) == after), None)
        if at is not None:
            return at + 1
    at = proto.get("at")
    return min(max(at if isinstance(at, int) else len(items), 0), len(items))


def _banner_pks(item) -> list[str]:
    """Баннеры выбора блока — чьи места «Wo zeigen» правит окно (`window_banner`); у блока-места
    (`from_page`) своих баннеров нет, как у `window_banner._chosen`."""
    from apps.tenants import siteconfig

    data = item.get("data") if isinstance(item, dict) else None
    choice = siteconfig.clean_banner_choice(data) if data else {}
    return [] if choice.get("from_page") else list(choice.get("pick") or [])


def _revert_show_on(draft: dict, snap: dict, pks) -> None:
    """3.12: «Abbrechen» возвращает места только баннеров этого блока (в снимке и в выборе
    блока сейчас); места баннеров других блоков черновика не трогаются."""
    for key in dict(SIDE_PARTS)["show_on"]:
        part = dict(draft.get(key) or {}) if isinstance(draft.get(key), dict) else {}
        for pk in pks:
            if pk in (snap.get(key) or {}):
                part[pk] = copy.deepcopy(snap[key][pk])
            else:
                part.pop(pk, None)
        if part:
            draft[key] = part
        else:
            draft.pop(key, None)


def _revert(draft: dict, ref: str, proto: dict) -> None:
    """«Abbrechen»: блок `ref` — как в снимке (строка на своём месте, тексты, настройки
    окна); прочие правки черновика (другие блоки, другие вкладки) не трогаются."""
    _drop_snapshot(draft, ref)
    old_pks = _banner_pks(next((it for it in draft.get("items") or [] if _ident(it) == ref), None))
    items = [it for it in draft.get("items") or [] if _ident(it) != ref]
    if proto.get("item") is not None:
        items.insert(_place(items, proto), proto["item"])
    draft["items"] = items
    for key in ("title", "next", "csum", "seo", "seo_base"):  # M3-6: SEO; 23k: итог корзины
        if key in proto:
            _restore_key(draft, key, proto[key])
    if isinstance(proto.get("seo"), list) and not proto["seo"][0]:
        # M3-6 (ревью): черновик, начатый до SEO в окне, — правка пересчитала отпечаток с SEO;
        # ключ снят — и отпечаток прежний
        draft["base"] = proto.get("base")
    if isinstance(proto.get("show_on"), dict) and "pks" in proto["show_on"]:
        _revert_show_on(draft, proto["show_on"], [*proto["show_on"]["pks"], *old_pks])
    for part, keys in SIDE_PARTS:
        # FB-33 M2i-5 «Felder», M3-5b вопросы FAQ — как при открытии окна
        if part == "show_on" and "pks" in (proto.get("show_on") or {}):
            continue  # 3.12: снимок по баннерам блока (выше); без `pks` — старый формат сессии
        if isinstance(proto.get(part), dict):
            for key in keys:
                if key in proto[part]:
                    draft[key] = copy.deepcopy(proto[part][key])
                else:
                    draft.pop(key, None)
    if isinstance(proto.get(SCOPE_KEY), str):
        # FB-33 M4c: охват вида этого блока — как при открытии окна (`cancel` затем сверяет
        # выбор с блоками, `_sync_scope`)
        pending = dict(draft.get(SCOPE_KEY) or {})
        if proto[SCOPE_KEY]:
            pending[ref] = proto[SCOPE_KEY]
        else:
            pending.pop(ref, None)
        draft[SCOPE_KEY] = pending
    _block_i18n().revert(draft, ref, proto)  # FB-33 M3-5c: proto["btr_ref"] — только своё
    _home_texts().revert(draft, proto)  # стопка 15 M5e-1b: proto["htx_ref"] — только своя секция
    codes = proto.get("codes") or []
    if codes:
        pending = {k: v for k, v in _settings(draft).items() if k not in codes}
        pending.update(proto.get("settings") or {})
        if pending:
            draft["settings"] = pending
        else:
            for key in ("settings", "kbase", "kcodes"):
                draft.pop(key, None)


def _check_normalized(config: dict, draft: dict, home: bool, host: str) -> None:
    """После отката черновик проходит ту же нормализацию, что и витрина (ревью M3-1b): строки
    после нормализации нормализуются в то же самое (идемпотентно) — иначе в лог; черновик
    молча не правится."""
    from apps.tenants import siteconfig

    try:
        once = site_schema.load_items(siteconfig.normalize(overlay(config, draft)), home, host)
        again = site_schema.load_items(
            siteconfig.normalize(overlay(config, {**draft, "items": once})), home, host
        )
    except Exception:  # noqa: BLE001
        logger.warning("aufbau window: draft after revert does not normalize", exc_info=True)
        return
    if once != again:
        logger.warning("aufbau window: draft after revert differs after normalize (%s)", host)


def _working_draft(request, code: str, saved: dict, home: bool, host: str) -> tuple[dict, bool]:
    """Черновик для правки и был ли он. «Пустой» (только снимок) начинается заново с
    сохранённого — снимки окна остаются."""
    raw = _raw(request, code)
    if raw and not raw.get(IDLE_KEY):
        return raw, True
    draft = {**copy.deepcopy(saved), "base": _fingerprint(saved), "home": home, "host": host}
    if raw and raw.get(WINDOW_KEY):
        draft[WINDOW_KEY] = raw[WINDOW_KEY]
    return draft, raw is not None


def cancel(request, tenant, code: str, ref: str, token: str = "") -> str:
    """«Abbrechen» окна блока: `CANCEL_DONE` — блок как на момент открытия;
    `CANCEL_NOTHING` — откатывать нечего (снимка нет: окно без правок, другое открытие,
    «Speichern»/«Verwerfen» в другой вкладке, сессия истекла); `CANCEL_CONFLICT` — страницу
    тем временем сохранили в другом месте, черновик не трогаем."""
    from apps.tenants import siteconfig

    _require(request, code)  # FB-33 M6c2b: права — до черновика
    if is_own_code(code):  # FB-33 M6c2b
        return _own_cancel(request, tenant, code, ref, token)
    _pt, host, home = site_schema.resolve(tenant, code)
    ref = _alias(ref)
    if _raw(request, code) is None:
        return CANCEL_NOTHING
    config = siteconfig.normalize(tenant.site_config)
    saved = _saved_state(config, home, host)
    draft, _existed = _working_draft(request, code, saved, home, host)
    proto = (draft.get(WINDOW_KEY) or {}).get(ref)
    if not isinstance(proto, dict):
        return CANCEL_NOTHING
    token = clean_token(token)
    if not token or proto.get("wopen") != token:
        # снимок прежнего открытия: в этом окне правок не было — откатывать нечего
        _drop_snapshot(draft, ref)
        _settle(request, code, draft, saved, ref)
        return CANCEL_NOTHING
    probe = draft
    if isinstance(proto.get("seo"), list) and not proto["seo"][0]:
        probe = {k: v for k, v in draft.items() if k != "seo"}  # M3-6: черновик до SEO в окне
    if proto.get("base") != _base_fingerprint(saved, config, probe):
        return CANCEL_CONFLICT
    _revert(draft, ref, proto)
    _sync_scope(config, draft)  # FB-33 M4c
    _check_normalized(config, draft, home, host)
    _settle(request, code, draft, saved, ref)
    return CANCEL_DONE


def op(
    request,
    tenant,
    code: str,
    op_name: str,
    ref: str = "",
    block_type: str = "",
    value: str = "",
    fields: dict | None = None,
    token: str = "",
    notes: list | None = None,
    after: str = "",
    row_edit: bool = False,
) -> str:
    """Одна правка схемы — в черновик (база не меняется). SchemaError на недопустимом.
    `token` — токен открытия окна блока (`wopen`, FB-33 M3-1b); `notes` — сюда правка
    вкладки «Felder» кладёт сообщения владельцу (FB-33 M2i-5); `after` — позиция вставки
    `add`/`add_row` (FB-33 M5c-1, `site_schema.mutate`); `row_edit` — правка из «⋯» строки
    схемы (FB-33 M5c-2, ревью L3): снимок открытого окна этого блока снимается — «Abbrechen»
    окна иначе молча откатил бы и её (скрытие, перестановку)."""
    from apps.tenants import siteconfig

    _require(request, code)  # FB-33 M6c2b: права — до черновика и до разбора операции
    if is_own_code(code):  # FB-33 M6c2b: страница своей структуры — черновик копии
        return _own_op(
            request,
            tenant,
            code,
            op_name,
            ref,
            block_type,
            value,
            fields,
            token,
            notes,
            after,
            row_edit,
        )
    _pt, host, home = site_schema.resolve(tenant, code)
    asked, ref = ref, _alias(ref)  # FB-33 M5b-2: до снимка окна и переводов
    config = siteconfig.normalize(tenant.site_config)
    saved = _saved_state(config, home, host)
    draft, existed = _working_draft(request, code, saved, home, host)
    if op_name in WINDOW_OPS:
        # FB-33 M3-1b: «Fertig» — снимок больше не нужен. Без черновика — писать нечего.
        if not existed:
            return ref
        draft.pop(FORM_ASK, None)  # 21h: окно закрыто — вопрос о типе снят
        _drop_snapshot(draft, ref)
        return _settle(request, code, draft, saved, ref)
    token = clean_token(token)
    window_ref = ref
    if op_name == "update" and detail_parts.is_cart_summary(host, ref) and "csum" not in draft:
        # 23k (ревью MEDIUM-2): старый черновик корзины — тексты итога от сохранённого ДО
        # снимка переводов, иначе «немецкий изменился» с пустого и перевод снимается; отпечаток
        # основы переносится, только если в остальном совпадает (как `_seed_legacy_title`)
        fresh = _base_fingerprint(saved, config, draft) == draft.get("base")
        draft["csum"] = detail_parts.cart_summary_texts(config)
        if fresh:
            draft["base"] = _base_fingerprint(saved, config, draft)
    # FB-33 M3-5c: переводы окна — немецкие тексты и номера вопросов ДО правки
    tr_prior = (
        _block_i18n().before(config, draft, ref)
        if op_name in ("update", "faq_update") and _block_i18n().kinds(draft, ref)
        else None
    )
    # снимок — ПОСЛЕ успешной правки, с состояния до неё (отказ SchemaError его не пишет)
    before = copy.deepcopy(draft) if token and op_name not in _NO_SNAPSHOT_OPS else None
    wanted_scope = None
    if op_name == "update" and isinstance(fields, dict) and "scope" in fields:
        # FB-33 M4c: «Ansicht gilt für» — поле формы окна, не данные блока
        wanted_scope = str(fields["scope"])
        fields = {k: v for k, v in fields.items() if k != "scope"}
    if is_htx_edit(draft, ref, op_name, fields, config):
        # FB-33 стопка 15 M5e-1b: «Texte» секции главной — своя ветка ДО прочих (строка на месте)
        _home_texts().window_op(
            config,
            draft,
            _row(draft, ref)["key"],
            fields,
            notes,
            tenant,
            getattr(request, "session", None),
        )
    elif (
        op_name in ("add", "add_row", "adopt")
        and host.startswith(siteconfig.CATEGORY_HOST_PREFIX)
        and siteconfig.category_hosts_full(config, host)
    ):
        raise site_schema.SchemaError("hosts")
    elif (
        op_name in ("add", "add_row")
        and siteconfig.is_object_host(host)
        and siteconfig.object_hosts_full(config, host)
        and not _room_after_purge(tenant, host)
    ):
        raise site_schema.SchemaError("objects")
    elif op_name in ("adopt", "reset"):
        # FB-27 R7: своя схема категории — взять блоки каталога или вернуться к ним.
        draft["items"] = site_schema.category_items(config, host, draft["items"], op_name)
        draft.pop(WINDOW_KEY, None)  # строки заменены целиком — их снимки больше не годятся
        ref = ""
    elif site_schema.is_page_title_edit(ref, fields):
        # FB-33 M5b-2: «Seitentitel» на ★-строке страницы — тот же писатель, что у `__title`
        # (раньше `_m36_edit`: SEO окна — поля `seo_*`, не заголовка)
        _seed_legacy_title(config, draft, saved, host)
        ref = site_schema.title_op(host, draft, op_name, fields, notes)
    elif site_schema.is_cart_summary_edit(host, ref, op_name, fields):
        # FB-33 ст.23 23k: свои тексты итога корзины — в черновике (до `_m36_edit`: прочие
        # правки правовой строки по-прежнему отказ); старый черновик засеян выше
        ref = site_schema.cart_summary_op(host, draft, op_name, fields)
    elif _m36_edit(host, ref, op_name, fields):
        # FB-33 M3-6: SEO страницы, вид категории, «Wo zeigen», закреплённые правовые строки
        ref = _m36_op(request, config, draft, code, host, saved, op_name, ref, fields, notes)
    elif site_schema.is_title_alias(asked):
        # FB-33 M2d: «Seitentitel» — не строка `page_blocks`: тексты и вид — в черновике
        _seed_legacy_title(config, draft, saved, host)
        ref = site_schema.title_op(host, draft, op_name, fields, notes)
    elif site_schema.is_next_edit(host, ref, op_name):
        # FB-33 M2h-5: текст «Was passiert jetzt» — в черновике, строка остаётся на месте
        ref = site_schema.next_op(host, draft, op_name, fields)
    elif site_schema.is_form_edit(host, ref, op_name):
        # FB-33 M2i-5: вкладка «Felder» — поля формы заявки в черновике, строка на месте
        ref = _form_op_asking(tenant, config, draft, fields, notes, host)
    elif _is_tiles_edit(draft, ref, op_name, fields):
        # FB-33 M3-5b: плашки Schnellzugriff и набор — одной формой окна
        _tiles_op(draft, ref, fields, notes)

    elif _object_faq().is_window_edit(request, draft, ref, op_name):
        # FB-33 M2b-2b: FAQ на детальной — свои вопросы, выбор источника (общие — `_faq_op`)
        ref = _object_faq().window_op(request, config, draft, ref, notes)
    elif is_faq_edit(request, draft, ref, op_name):
        # FB-33 M3-5b: вопросы FAQ в окне блока — в черновике, строка на месте
        ref = _faq_op(config, draft, ref, request.POST, notes, request)
    else:
        ref = site_schema.mutate(
            draft["items"],
            code,
            op_name,
            ref,
            block_type,
            value,
            fields,
            config.get("block_templates"),
            notes,
            after=after,
            config=config,  # стопка 15 M5e-3 (A8): сохранённый конфиг — для осей своей категории
            tenant=tenant,  # 21c2 (ревью): гейт модуля блока (`MODULE_BLOCKS`) — на писателе
        )
    if wanted_scope is not None:
        _take_scope(request, draft, window_ref, wanted_scope)
    _sync_scope(config, draft)  # FB-33 M4c: и после смены типа/источника, удаления блока
    if tr_prior is not None:
        # FB-33 M3-5c: переводы из окна и снятие перевода изменённого немецкого текста
        _block_i18n().take(request, config, draft, window_ref, tr_prior, fields, notes)
    if row_edit:
        _drop_snapshot(draft, window_ref)
    if op_name == "delete":
        _drop_snapshot(draft, window_ref)  # блока больше нет — и снимка его
        _block_i18n().drop(draft, window_ref)  # ревью H1: и его переводов
    elif before is not None:
        _snapshot(tenant, code, host, draft, window_ref, token, source=before)
    return _settle(request, code, draft, saved, ref)


def _m36_edit(host: str, ref: str, op_name: str, fields) -> bool:
    """FB-33 M3-6: правка окна, которую ведут `page_window`, `window_banner`, `legal_buttons`."""
    from apps.core import legal_buttons, page_window, window_banner

    return (
        legal_buttons.is_legal(host, ref)
        or page_window.is_seo_edit(host, ref, op_name, fields)
        or page_window.is_view_reset(host, ref, op_name)
        or window_banner.is_places_edit(op_name)
    )


def _m36_op(request, config, draft, code, host, saved, op_name, ref, fields, notes) -> str:
    from apps.core import legal_buttons, page_window, window_banner

    if legal_buttons.is_legal(host, ref):
        # подпись кнопки заказа задаёт закон (§ 312j BGB): строку не правит ни одна операция
        raise site_schema.SchemaError("fixed")
    if page_window.is_seo_edit(host, ref, op_name, fields):
        return page_window.seo_op(config, draft, host, fields, saved)
    if page_window.is_view_reset(host, ref, op_name):
        return page_window.view_reset(draft, ref)
    return window_banner.places_op(request, config, draft, code, host, ref, notes)


def _settle(request, code: str, draft: dict, saved: dict, ref: str = "") -> str:
    if "title" not in draft:  # черновик до «Seitentitel» (ревью M2d) — сравнение без него
        saved = {k: v for k, v in saved.items() if k != "title"}
    if "next" not in draft:
        saved = {k: v for k, v in saved.items() if k != "next"}
    if "csum" not in draft:  # 23k
        saved = {k: v for k, v in saved.items() if k != "csum"}
    if "seo" not in draft:  # FB-33 M3-6: черновик до SEO в окне — сравнение без него
        saved = {k: v for k, v in saved.items() if k != "seo"}
    saved = _without_default_rows(saved, draft)  # 21c2/21d2: черновик до умолчаний строк
    current = {k: draft.get(k) for k in saved}
    # Вернулись к сохранённому (скрыл и снова показал) — черновика нет.
    clean = (
        _fingerprint(current) == _fingerprint(saved) == draft.get("base")
        and not _settings(draft)
        and not any(part in draft for part, _keys in SIDE_PARTS)  # M2i-5, M3-5b, …
    )
    if clean and draft.get(WINDOW_KEY):
        # FB-33 M3-1b: окно блока открыто — снимок для «Abbrechen» держится, но черновика
        # для экрана нет (`get`); у «пустого» черновика — срок
        draft[IDLE_KEY] = True
        draft[IDLE_AT] = int(time.time())
        _put(request, code, draft)
    else:
        draft.pop(IDLE_KEY, None)
        draft.pop(IDLE_AT, None)
        _put(request, code, None if clean else draft)
    return ref


def setting_op(
    request,
    tenant,
    code: str,
    setting: str,
    value,
    output: dict | None = None,
    apply_all: bool = False,
    ref: str = "",
    token: str = "",
    notes: list | None = None,
) -> list[str]:
    """FB-27 R4: настройка типа страницы — в черновик. Возвращает коды «на все списки»,
    которым значение не подошло (их пропустили). SchemaError / PageSettingError — если
    саму настройку здесь менять нельзя или значение недопустимо. `notes` — сообщения правки
    (A2 первой копии своей структуры, ревью a11y M1)."""
    from apps.core import page_settings
    from apps.tenants import siteconfig

    _require(request, code)  # FB-33 M6c2b: права — до черновика
    if is_own_code(code):
        # FB-33 M6c2b (§6.3, §7.4): настройка страницы своей структуры — в копию черновика, не
        # в настройки типа; «auf alle Listen» здесь нет — отказ, не молчание (§8.5, ревью sec-2)
        if apply_all:
            raise site_schema.SchemaError("setting")
        _own_setting_op(request, tenant, code, setting, value, output, ref, token, notes)
        return []
    _pt, host, home = site_schema.resolve(tenant, code)
    codes = site_schema.setting_codes(tenant, code)
    if setting not in codes:
        raise site_schema.SchemaError("setting")
    config = siteconfig.normalize(tenant.site_config)
    saved = _saved_state(config, home, host)
    draft, _existed = _working_draft(request, code, saved, home, host)
    targets = [setting]
    if apply_all and setting in page_settings.APPLY_ALL_LAYOUTS:
        targets += [
            other
            for other in page_settings.APPLY_ALL_LAYOUTS
            if other != setting
            and page_settings.type_active(tenant, page_settings.APPLY_ALL_TYPES[other])
        ]
    before = copy.deepcopy(draft)
    pending = dict(_settings(draft))
    gate = page_settings.composition_gate(config)
    skipped = []
    for target in targets:
        shown = _apply_settings(copy.deepcopy(config), {"settings": pending})
        try:
            cleaned = page_settings.validate(tenant, target, value, gate, config=shown)
            after = page_settings.apply_override(config, target, cleaned, output)
        except page_settings.PageSettingError:
            if target == setting:
                raise
            skipped.append(target)
            continue
        # Равно сохранённому — записи в черновике нет («вернул как было»).
        same = siteconfig.normalize(after) == config
        if same:
            pending.pop(target, None)
        else:
            pending[target] = {"v": cleaned, "o": output}
    if pending:
        draft["settings"] = pending
        if "kbase" not in draft:
            tracked = sorted(set(codes) | set(pending))
            draft["kcodes"] = tracked
            draft["kbase"] = _keys_fingerprint(config, tracked)
    else:
        for key in ("settings", "kbase", "kcodes"):
            draft.pop(key, None)
    # FB-33 M3-1b: снимок окна ★/носителя — со всеми настройками, которые правка задела
    # (и «на все списки»), с состояния до неё; отказ PageSettingError его не пишет
    _snapshot(tenant, code, host, draft, ref, clean_token(token), targets, source=before)
    _settle(request, code, draft, saved)
    return skipped


def discard(request, code: str) -> None:
    _require(request, code)  # FB-33 M6c2b: права — до черновика
    _put(request, code, None)
    if is_own_code(code) and code in _all(request):
        _drop_old_form(request, code)


@transaction.atomic
def commit(request, tenant, code: str, *, force: bool = False, notes: list | None = None) -> bool:
    """Записать черновик страницы на сайт. `DraftConflict`, если сохранённое успели
    изменить в другом месте (и не задан `force`). False — черновика нет (двойная
    отправка, сессия истекла): вызывающий не должен сообщать об успехе."""
    from apps.tenants import siteconfig
    from apps.tenants.models import Tenant

    _require(request, code)  # FB-33 M6c2b: права — до черновика; `force` их не снимает
    from apps.core import object_structure

    # ревью M6c2b db-4: строка `Tenant` держится до конца записи — чужая занятая строка
    # объекта или баннера не вешает запрос (отказ, вьюха просит повторить)
    object_structure.web_lock_timeout()
    if is_own_code(code):  # FB-33 M6c2b: копия — писателем, конфиг — по ключам
        return _own_commit(request, tenant, code, force, notes)
    draft = get(request, code)
    if not draft:
        return False
    try:
        _pt, host, home = site_schema.resolve(tenant, code)
    except site_schema.SchemaError:
        # Страницы больше нет (модуль выключен, страница удалена): черновик некуда
        # записать — убираем его, иначе он висел бы невидимым до конца сессии.
        _put(request, code, None)
        raise
    gate = None
    if _settings(draft):
        from apps.core import page_settings

        # ~10 EXISTS по таблицам тенанта — до блокировки строки, как в `write`
        gate = page_settings.composition_gate(tenant.site_config or {})
    locked = Tenant.objects.select_for_update().get(pk=tenant.pk)
    config = siteconfig.normalize(locked.site_config)
    if not force and (
        _base_fingerprint(_saved_state(config, home, host), config, draft) != draft.get("base")
        or _keys_conflict(config, draft)
        or _scope_conflict(config, draft)  # FB-33 M4c: тип акции правили в «Aktionstypen»
        # FB-33 E5 (ревью №3): заголовок FAQ правили в другом месте — до записи, как страница
        or title_conflict(config, draft)
    ):
        raise DraftConflict(code)
    faq_moved = faq_conflict(config, draft)  # FB-33 M3-5b: только при вопросах в черновике
    from apps.core import faq_content

    if faq_moved and not force:
        # своё сообщение: страницу никто не трогал — изменились общие вопросы (Студия, канва)
        raise site_schema.SchemaError("faq_conflict")
    htx_moved = _home_texts().conflicts(config, draft)  # стопка 15 M5e-1b: до любой записи
    if htx_moved and not force:
        raise site_schema.SchemaError("htx_conflict", *htx_moved)
    # FB-33 M3-5c: переводы окна изменили в другом месте — до записи (позже правка немецкого
    # и перестановка уже сдвинули бы сохранённые переводы)
    _block_i18n().check(config, draft, force)
    from apps.core import page_window, window_banner

    # FB-33 M3-6: «Wo zeigen» баннеров (под блокировкой баннера) и SEO страницы
    window_banner.commit(config, draft, code, host, force=force, notes=notes, request=request)
    page_window.commit(config, host, draft)

    from apps.core import hero_tiles

    old_blocks = {
        it.get("id"): it.get("data")
        for it in site_schema.load_items(config, home, host)
        if isinstance(it, dict) and it.get("id")
    }
    site_schema.store_items(config, home, host, copy.deepcopy(draft["items"]))
    # FB-33 M3-5b: переводы своих подписей плашек — только у неизменённых немецких подписей
    hero_tiles.prune_label_overlays(config, home, host, old_blocks)
    if draft.get(SCOPE_KEY):
        # FB-33 M4c: «Den ganzen Typ» — вид блока уходит типу акции, оси у блока снимаются
        # (та же функция, что в показе черновика). Право на типы отозвали — страница
        # сохраняется, вид остаётся у блока (с пометкой)
        from apps.core import list_blocks, list_panel

        if list_panel.scope_allowed(request):
            list_blocks.apply_type_scope(config, draft[SCOPE_KEY], _scope_rows(config, home, host))
        elif notes is not None:
            notes.append(list_panel.scope_rights_note())
    if "title" in draft:
        _put_title(config, host, draft["title"])
    if "next" in draft:
        _put_next(config, draft["next"])
    if "csum" in draft:  # 23k: тексты итога корзины — единственным писателем ключей
        detail_parts.put_cart_summary(config, draft["csum"])
    if "faq" in draft:
        # FB-33 M3-5b: вопросы — под блокировкой строки, единственным писателем; запись
        # поверх (force) при изменённом сохранённом — по тексту и в лог (`faq_content.put`)
        pending = draft["faq"]
        if not any(_is_faq_row(draft, it) for it in draft["items"]):
            # блок FAQ из черновика убрали — правку вопросов «в тени» не публикуем
            if notes is not None:
                notes.append(faq_content.dropped_note())
        else:
            faq_content.put(
                config,
                pending.get("items") or [],
                pending.get("src"),
                draft.get("faq_base"),
                explicit=_block_i18n().explicit(draft, "faq"),  # FB-33 M3-5c
            )
            if faq_moved and notes is not None:
                notes.append(faq_content.faq_forced_note())
    elif _block_i18n().explicit(draft, "faq") and any(
        _is_faq_row(draft, it) for it in draft["items"]
    ):
        # FB-33 M3-5c: только переводы общих вопросов — вопросы те же, по своим местам; список
        # изменили в другом месте (запись поверх) — номера ничего не значат: не применяем (ревью)
        if _block_i18n().faq_moved(config, draft):
            if notes is not None:
                notes.append(_block_i18n().window_skipped_note())
        else:
            kept = faq_content.base_items(config)
            faq_content.put(
                config, kept, list(range(len(kept))), explicit=_block_i18n().explicit(draft, "faq")
            )
    if "faq_title" in draft:
        # FB-33 E5: общий заголовок FAQ — отдельно от цепочки вопросов и переводов (ревью №1);
        # конфликт уже отвергнут выше (без `force`), с `force` — поверх. Блока FAQ в черновике
        # нет — заголовок «в тени» не публикуем (ревью H2)
        if any(_is_faq_row(draft, it) for it in draft["items"]):
            faq_content.put_title(config, draft["faq_title"])
        elif notes is not None and faq_content.dropped_note() not in notes:
            notes.append(faq_content.dropped_note())
    if "form" in draft and site_schema.form_of(host):
        # FB-33 M2i-5: поля формы заявки — под блокировкой строки бизнеса: дельта черновика
        # поверх заблокированного сохранённого (ревью H2), номера новых вопросов — от
        # СОХРАНЁННОГО `next_id` (`form_spec.put`, единственный писатель). FB-33 C5: у
        # корзины — только `form_fields.checkout`
        from apps.core import form_spec

        form = site_schema.form_of(host)
        state = form_state(config, draft, notes, form)
        try:
            form_spec.put(config, form, state)
        except form_spec.FormSpecError as exc:
            raise site_schema.SchemaError("ids") from exc
    if host == "info" and "contact" in draft and not _has_section_rows(draft):
        # FB-32 S6a: черновик, начатый до строк разделов, — карточка контактов как раньше
        if draft["contact"]:
            config.pop("about_contact", None)
        else:
            config["about_contact"] = False
    if "htx" in draft:
        # FB-33 стопка 15 M5e-1b: тексты секций главной — тем же писателем, что Студия (снятие
        # перевода изменённого немецкого поля); переводы, набранные в окне, ложатся ниже. Не
        # главная или секции нет среди строк — не пишется, с заметкой (`home_texts.commit`)
        _home_texts().commit(config, draft, force, notes, home=home)
    # FB-33 M3-5c: переводы текстов блоков, «Seitentitel», «Was passiert jetzt», плашек — после
    # записи блоков и чистки подписей плашек (позиции — по записанным блокам)
    _block_i18n().apply(config, draft, home, host)
    if _settings(draft):
        # FB-27 R4: настройки типа — в той же транзакции, что блоки; каждая проверяется
        # заново по заблокированной строке. Недопустимая → PageSettingError, ничего не
        # записано, черновик остаётся.
        config = page_settings.apply_many(locked, config, _settings(draft), gate)
    locked.site_config = siteconfig.normalize(config)
    locked.save(update_fields=["site_config", "updated_at"])
    tenant.site_config = locked.site_config
    if draft.get(FORM_ASK) and notes is not None and site_schema.form_of(host):
        from django.utils.translation import gettext

        # ревью 21h M2: смена типа без ответа не пишется — но и не молча
        notes.append(gettext("Die neue Antwortart wurde nicht bestätigt und nicht gespeichert."))
    _put(request, code, None)
    return True


def _object_faq():
    """FB-33 M2b-2b: свои вопросы FAQ объекта (`apps.core.object_faq`, ленивый импорт)."""
    from apps.core import object_faq

    return object_faq


def _home_texts():
    """FB-33 стопка 15 M5e-1b: тексты секций главной (`apps.core.home_texts`, ленивый импорт)."""
    from apps.core import home_texts

    return home_texts


def is_htx_edit(draft: dict, ref: str, op_name: str, fields, config: dict | None = None) -> bool:
    """Форма «Texte» секции главной окна (сентинел `htx_present` у полей панели); у строки —
    «Texte» по тому же правилу, что окно и переводы (`home_texts.has_texte`)."""
    return (
        op_name == "update"
        and bool(draft.get("home"))
        and isinstance(fields, dict)
        and fields.get("htx_present") == "1"
        and _home_texts().has_texte(_row(draft, ref), config)
    )


def _block_i18n():
    """FB-33 M3-5c: переводы текстов блока в окне (`apps.core.block_i18n`, ленивый импорт)."""
    from apps.core import block_i18n

    return block_i18n


def _lock_object(host: str):
    """Объект хоста своих блоков под `FOR NO KEY UPDATE` (None — его нет): тот же режим, что
    у писателя копии (`object_structure._lock_object`), — без апгрейда блокировки в одной
    транзакции (ревью db-5, класс D5)."""
    from apps.core import detail_parts

    obj = detail_parts.object_for_host(host)
    if obj is None:
        return None
    return type(obj).objects.select_for_update(no_key=True).filter(pk=obj.pk).first()


def _room_after_purge(tenant, host) -> bool:
    """FB-29.4b: места для своих блоков объекта нет — сначала убрать блоки удалённых
    объектов (хосты-призраки), затем проверить ещё раз."""
    from apps.core import object_structure
    from apps.tenants import siteconfig

    if not object_structure.purge_ghost_hosts(tenant):
        return False
    tenant.refresh_from_db(fields=["site_config"])
    return not siteconfig.object_hosts_full(siteconfig.normalize(tenant.site_config), host)


def prune(request, known_codes) -> None:
    """Убрать черновики страниц, которых на экране больше нет (тип выключен, страница
    удалена) — открыть их нельзя, а место в сессии они занимали бы до её конца."""
    known = set(known_codes)
    for code in [c for c in _all(request) if c not in known]:
        if is_own_code(code):
            _drop_old_form(request, code)
        else:
            _put(request, code, None)
    for code in [c for c in _all(request, OWN_KEY) if c not in known]:
        _put(request, code, None)  # Р3-S7: и ключ своих структур


# ═════════ FB-33 M6c2b: черновик своей структуры (объект, категория, группа акций) ═════════
# План §7.2 (A2), §7.2a (части «не структуры», решение 28), §7.3 (сброс), §7.4 (черновик).
# Черновик живёт под `OWN_KEY` и несёт копию v1 (`copy`) или сброс (`reset`), отпечатки
# сохранённого поля (`base`) и общей структуры (`shared_base`), строки редактора (`items` —
# только представление копии для операций окна и экрана) и части `SIDE_PARTS` как прежде.
# «Speichern» пишет копию единственным писателем `object_structure.write`, части — своими
# писателями, из `site_config` — только поимённые ключи (`OWN_CONFIG_KEYS`).

#: §7.2a: часть черновика → есть ли она у страницы (объект, категория, группа акций). Новая
#: строка `SIDE_PARTS` без классификации — красный замок `test_m6_side_parts_table_is_complete`
OWN_SIDE_PARTS = {
    "form": (False, False, False),  # «Felder» — только `anfrage` и `cart`
    "faq": (True, True, True),
    "faq_title": (True, True, True),
    "ofaq": (True, False, False),  # свои вопросы — у видов `object_faq.KINDS`
    "show_on": (True, True, False),  # «Wo zeigen» — `site_schema.place_capable`
    "btr": (True, True, True),
    "scope": (True, True, True),
    "htx": (False, False, False),  # тексты секций — только главная
    "form_ask": (False, False, False),  # 21h: подтверждение типа ответа — только «Felder»
    "seo": (False, False, False),  # стопка 19 M6e2: SEO — только своя страница `seite:`
}

#: Стопка 19 M6e2 (К13): части черновика ТОЛЬКО своей структуры, вне `SIDE_PARTS` (у прежнего
#: пути SEO — в сохранённом состоянии и отпечатке, `_saved_state`): SEO своей страницы
#: `seite:<slug>` («Einstellungen der Seite»). Писатель — `content_pages.put_page_seo` через
#: `page_window.commit`; пути конфига — `OWN_CONFIG_KEYS` с `OWN_HOST`.
OWN_ONLY_PARTS = (("seo", ("seo", "seo_base")),)
#: виды страниц, у которых SEO своей страницы — часть черновика (`siteconfig.is_seo_page_host`)
SEO_KINDS = frozenset({"text"})

#: §7.2a №1: ключи `site_config`, которые вправе изменить «Speichern» своей структуры —
#: пути от корня; `*` — любой язык или тип акции. Больше ничего.
#: `OWN_HOST` — хост открытой страницы (стопка 19 M6e2: SEO своей страницы `seite:` и
#: переводы SEO, которые снимает `put_page_seo`), чужие хосты не пишутся.
OWN_HOST = "<host>"
OWN_CONFIG_KEYS = (
    ("faq",),
    ("section_titles", "faq"),
    ("promo_groups", "*"),
    ("i18n", "*", "faq"),
    ("i18n", "*", "section_titles", "faq"),
    ("seo", "pages", OWN_HOST),
    ("i18n", "*", "seo", "pages", OWN_HOST),
)


#: §7.2a: виды объектов без «Wo zeigen» на своей странице (у тура его нет, ревью django L-7;
#: `site_schema.place_capable`)
NO_SHOW_ON_KINDS = frozenset({"tour"})


def side_part_allowed(part: str, kind: str) -> bool:
    """Часть `part` черновика есть у страницы вида `kind` (§7.2a)."""
    row = OWN_SIDE_PARTS.get(part)
    if row is None:
        return False
    if kind == "category":
        return row[1]
    if kind == "promo_group":
        return row[2]
    from apps.core import object_faq, object_structure

    if kind not in object_structure.KINDS:
        return False
    if part == "ofaq":
        return kind in object_faq.KINDS
    if part == "show_on" and kind in NO_SHOW_ON_KINDS:
        return False
    if part == "seo":
        return kind in SEO_KINDS
    return row[0]


def _own_parts() -> tuple:
    """Части черновика своей структуры вне копии: общие (`SIDE_PARTS`) и свои (`OWN_ONLY_PARTS`)."""
    return SIDE_PARTS + OWN_ONLY_PARTS


def a2_note() -> str:
    from django.utils.translation import gettext as _

    return _("Diese Seite hat jetzt eine eigene Struktur. Mit „Speichern“ wird es wirksam.")


def skipped_note() -> str:
    """Решение 26: страница, пропущенная переносом, — над кнопками до «Speichern»."""
    from django.utils.translation import gettext as _

    return _(
        "Diese Seite wurde nicht automatisch übernommen. Bitte prüfen Sie die Vorschau, "
        "bevor Sie speichern."
    )


def _page_window():
    from apps.core import page_window

    return page_window


def _drop_old_form(request, code: str) -> bool:
    """Черновик старой формы у кода своей структуры (до деплоя) — снять (A-11, Л21)."""
    drafts = dict(_all(request))
    if drafts.pop(code, None) is None:
        return False
    if drafts:
        request.session[SESSION_KEY] = drafts
    else:
        request.session.pop(SESSION_KEY, None)
    request.session.modified = True
    return True


def _own_target(tenant, code: str):
    """(ref, объект, хост) страницы своей структуры по КОДУ (S-3) либо `SchemaError("page")`."""
    from apps.core import object_structure

    _pt, host, _home = site_schema.resolve(tenant, code)
    r = object_structure.ref_for_code(code, tenant)
    if r is None:
        raise site_schema.SchemaError("page")
    return r, _own_object(r), host


def _own_object(r):
    """Объект страницы своей структуры (у группы — строка `PromoGroupPage` или None); объекта
    нет — `SchemaError("page")`."""
    from apps.core import object_structure

    if r.kind == "promo_group":
        return object_structure.group_page(r.key)
    obj = object_structure.model_of(r.kind)._base_manager.filter(pk=r.key).first()
    if obj is None:
        raise site_schema.SchemaError("page")
    return obj


#: ревью M6c2b db-2: «сохранённые» переводы страницы своей структуры — один разбор на конфиг
#: и страницу (окно и конфликт спрашивают по каждому блоку); однослотная памятка потока, как
#: `object_structure._norm`: ссылка на конфиг держится — `id` не переиспользуется
_SAVED_I18N = threading.local()


def own_saved_i18n(config: dict, host: str, draft: dict | None = None, tenant=None) -> dict:
    """FB-33 M6c2b (§7.2a `btr`, замок 74): переводы текстов блоков, которые страница своей
    структуры `host` показывает без черновика, — `{язык: {id: {"data": …}}}` (сохранённая
    копия, наследование или старые данные — `object_structure.candidate` по `config`; у
    черновика со сбросом — наследуемые, `inherit_body`). Это «сохранённое» окна переводов
    (`block_i18n.saved_for`): показ, снятие при правке немецкого и отпечаток конфликта.
    `tenant` — сайт запроса (нет — сайт соединения). Страницы нет — {}."""
    from django.db import connection

    from apps.core import object_structure

    tenant = tenant if tenant is not None else getattr(connection, "tenant", None)
    reset = bool(isinstance(draft, dict) and draft.get("reset"))
    stamp = (
        tuple((k, id(v)) for k, v in config.items()) if isinstance(config, dict) else (),
        str(host),
        reset,
        getattr(tenant, "pk", None),
    )
    slot = getattr(_SAVED_I18N, "slot", None)
    if slot is not None and slot[0] is config and slot[1] == stamp:
        return copy.deepcopy(slot[2])
    kind = _host_kind(host)
    r = object_structure.ref_for_code(f"{kind}@{host}", tenant)
    tr: dict = {}
    if r is not None:
        try:
            obj = _own_object(r)
        except site_schema.SchemaError:
            obj = r = None
    if r is not None:
        body = (
            object_structure.inherit_body(config, r)
            if reset
            else object_structure.candidate(config, r, obj)
        )
        found = body.get("i18n")
        tr = found if isinstance(found, dict) else {}
    _SAVED_I18N.slot = (config, stamp, copy.deepcopy(tr))
    return tr


def own_label(tenant, code: str) -> str:
    """Подпись страницы своей структуры для списка черновиков ("" — страницы нет): имя
    категории, ключ группы акций, название объекта."""
    from apps.core import object_structure

    r = object_structure.ref_for_code(code, tenant)
    if r is None:
        return ""
    try:
        obj = _own_object(r)
    except site_schema.SchemaError:
        return ""
    if r.kind == "promo_group":
        return str(r.key)
    return str(obj) if obj is not None else ""


def _host_kind(host) -> str:
    """Вид страницы своей структуры по хосту (`<префикс вида>…`), "" — не такой хост."""
    from apps.core import object_structure

    return next(
        (k for k, spec in object_structure.KINDS.items() if str(host).startswith(spec.prefix)),
        "",
    )


def _host_object(kind: str, host: str):
    """Объект страницы своей структуры по хосту — одним запросом, без проверки типа (её делает
    экран, открывший страницу); нет — None."""
    from apps.core import detail_parts, object_structure
    from apps.tenants import siteconfig

    if kind == "promo_group":
        return object_structure.group_page_for_host(host)
    if kind == "category":
        slug = host[len(object_structure.KINDS[kind].prefix) :]
        if siteconfig.category_host(slug) != host:
            return None
        model = object_structure.model_of(kind)
        return model.objects.filter(slug=slug).order_by("pk").first()
    if kind == "text":  # ревью F11: своя страница `seite:<slug>` — по слагу
        if not siteconfig.is_content_page_host(host):
            return None
        slug = host[len(object_structure.KINDS[kind].prefix) :]
        return object_structure.model_of(kind).objects.filter(slug=slug).first()
    return detail_parts.object_for_host(host)


def _is_host_object(kind: str, host: str, obj) -> bool:
    """Переданный объект — объект страницы `host` (пока — только своя текстовая страница
    `seite:<slug>` по слагу); иначе его не берут и ищут по хосту."""
    from apps.core import object_structure

    if obj is None or kind != "text":
        return False
    model = object_structure.model_of(kind)
    slug = host[len(object_structure.KINDS[kind].prefix) :]
    return isinstance(obj, model) and getattr(obj, "slug", None) == slug


#: 23o3 (ответ владельца по 2А): виды, чей экран без копии — прежний путь R8 (общие строки
#: пунктиром), а не строки кандидата: Kombi — как есть
_R8_SCREEN_KINDS: frozenset[str] = frozenset({"combo"})


def own_saved(config: dict, host: str, obj=None, tenant=None) -> tuple[list[dict] | None, object]:
    """FB-33 M6c2b (ревью django-1): строки экрана страницы своей структуры БЕЗ черновика и её
    объект (одним запросом; его берут и прежние читатели экрана — без второго поиска). У
    сохранённой копии (`state_of` — own) строки те же, с которых начнётся черновик
    (`_body_items` по `object_structure.candidate`): блоки копии, а не старый хост
    `<вид>:<hex>`; 23o3 — и без копии (наследует, старые данные `{}`): строки кандидата. Строк
    нет (None) — прежний путь: объекта нет, своя страница читает старый хост `seite:<slug>`.
    `obj` — объект страницы, уже прочитанный списком страниц (стык стопки 19: своя `ContentPage`
    хоста `seite:<slug>`; берётся, только если это объект этого хоста), — без запроса на строку
    списка; None — найти по хосту. `tenant` — сайт (системные слаги своей страницы); None —
    сайт соединения."""
    from apps.core import detail_parts, object_structure

    kind = _host_kind(host)
    if kind in NOT_YET_EDITABLE and not object_structure.is_structure_host(host):
        # своя страница `seite:<slug>` прежним путём объекта не искала — запроса нет (ревью F11)
        return None, detail_parts.MISSING
    if not (kind and _is_host_object(kind, host, obj)):
        obj = _host_object(kind, host) if kind else None
    if kind in NOT_YET_EDITABLE:  # M6d1 R2: экран — прежний путь, как правка (`is_own_code`)
        return None, obj
    if obj is None:
        return None, obj
    state = object_structure.state_of(obj)
    if kind in _R8_SCREEN_KINDS and state != object_structure.STATE_OWN:
        return None, obj
    r = object_structure.ref(kind, obj)
    if state == object_structure.STATE_OWN:  # битую копию кандидат читает мягко сам
        return _body_items(config, r, host, object_structure.candidate(config, r, obj)), obj
    if kind == "text" and object_structure.text_reads_old_host(config, host, obj, tenant):
        # 23o3 (решение 2А): страница, которая читает старый хост `seite:<slug>` (системный
        # слаг или «не тронута» со своими блоками там) — прежний путь, как витрина (M6g2 H1)
        return None, obj
    # 23o3 (решение 1А): и без копии (наследует, «не тронута») — строки кандидата, с которых
    # начнётся черновик (`_own_working`): экран A и первая правка не расходятся (18c-3)
    try:
        return _body_items(config, r, host, object_structure.candidate(config, r, obj)), obj
    except (ValueError, KeyError):  # и SchemaError (подкласс ValueError); не ошибки кода
        # битые данные одного объекта экран не роняют — прежний путь (R8); первая правка
        # получит отказ (`_own_working`), не 500. В журнал — раз на объект, событием Sentry
        _candidate_failed(r, host)
        return None, obj


def _candidate_failed(r, host: str) -> None:
    from apps.core import object_structure

    object_structure._warn_once(
        f"{r.kind}/candidate",  # своя отметка: не гасится предупреждением чтения копии
        r.key,
        f"aufbau: candidate rows failed for {host}",
        level=logging.ERROR,
        exc_info=True,
    )


def _stored(obj) -> dict:
    value = getattr(obj, "structure", None) if obj is not None else None
    return value if isinstance(value, dict) else {}


def _own_config(config: dict, host: str) -> dict:
    """Рабочий словарь редактора (CRITICAL A-1, правило 1): хосты чужих своих структур убраны —
    потолок хостов `normalize` срезать редактируемую страницу не может; хоста этой страницы в
    нём тоже нет (строки страницы — в черновике)."""
    from apps.core import object_structure

    out = dict(config)
    pages = config.get("page_blocks")
    if isinstance(pages, dict):
        out["page_blocks"] = {
            h: rows for h, rows in pages.items() if not object_structure.is_structure_host(h)
        }
    return out


def _base_body(config: dict, r, obj, draft: dict | None) -> dict:
    """Что страница показывает без правок черновика: сброс — общая структура, иначе
    сохранённое (копия, наследование или старые данные `{}` — `candidate`)."""
    from apps.core import object_structure

    if draft and draft.get("reset"):
        return object_structure.inherit_body(config, r)
    return object_structure.candidate(config, r, obj)


def _body_items(config: dict, r, host: str, body: dict) -> list[dict]:
    """Копия → строки редактора: у видов с разделами — якоря разделов (видимость и порядок
    копии) вперемешку с блоками (`detail_parts.edit_rows`), иначе блоки с маркером списка."""
    from apps.core import detail_parts, object_structure
    from apps.tenants import siteconfig

    body = object_structure.materialize(r.kind, copy.deepcopy(body))
    rows = copy.deepcopy(body.get("rows") or [])
    if object_structure.section_module(r.kind):
        sec = body.get("sections") or {}
        order = list(sec.get("order") or []) or None
        items = detail_parts.edit_rows(config, host, rows, order, set(sec.get("hidden") or []))
        # 21a2: явный вид раздела копии — в его строку (нет ключа — строка без поля)
        detail_parts.put_row_view(items, host, sec.get(object_structure.SECTION_VIEW_KEY))
        return copy.deepcopy(items)
    return copy.deepcopy(
        siteconfig.main_list_sequence(object_structure.shared_host(config, r.kind), rows)
    )


def _items_body(config: dict, r, host: str, items: list, template: dict) -> dict:
    """Строки редактора → копия v1 (строки — каноническая форма общего хоста, порядок разделов
    — `from_editor_rows`, скрытые — по строкам разделов); настройки, вид раздела и переводы —
    из `template`, переводы ушедших блоков сняты."""
    from apps.core import detail_parts, object_structure

    out = copy.deepcopy(template)
    items = [it for it in items or [] if isinstance(it, dict)]
    module = object_structure.section_module(r.kind)
    if module:
        rows, order = object_structure.from_editor_rows(r.kind, items)
        keys = detail_parts.section_keys(host)
        rows_of = {it.get("key"): it for it in items if not it.get("id")}
        was = set((template.get("sections") or {}).get("hidden") or [])
        hidden = []
        for key in keys:
            row = rows_of.get(key)
            off = row.get("enabled") is False if row is not None else key in was
            if off and detail_parts.hideable(host, key):
                hidden.append(key)
        out["rows"] = rows
        out["sections"] = {**(out.get("sections") or {}), "order": order, "hidden": hidden}
        # 21a2: выбор вида в строке раздела — ключом копии; строки или поля нет (черновик
        # начат до среза), мусор — вид шаблона как был; 21a3: «wie die Website» — без ключа
        view = detail_parts.row_choice(detail_parts.view_row(items, host), host)
        if r.kind in object_structure.SECTION_VIEW_KINDS:
            if view:
                out["sections"][object_structure.SECTION_VIEW_KEY] = view
            elif view == detail_parts.VIEW_SITE:
                out["sections"].pop(object_structure.SECTION_VIEW_KEY, None)
    else:
        shared = object_structure.shared_host(config, r.kind)
        out["rows"] = object_structure.canonical_rows(shared, items)
    ids = {row["id"] for row in out["rows"] if row.get("id")}
    i18n = {
        lang: {bid: entry for bid, entry in per.items() if bid in ids}
        for lang, per in (out.get("i18n") or {}).items()
        if isinstance(per, dict)
    }
    out["i18n"] = {lang: per for lang, per in i18n.items() if per}
    return out


def _check_no_loss(r, config: dict, before: list, after: list, body: dict, op_name, ref) -> None:
    """§7.4 правило 3 (Р3-A3): после операции блоки и их данные целы — отказ при потере блока
    (кроме удалённого самой операцией) или его данных при переводе в копию; сжатие якорей
    каноникализацией — не потеря."""
    from apps.core import object_structure

    gone = {ref} if op_name == "delete" else set()
    had = {it["id"] for it in before if isinstance(it, dict) and it.get("id")} - gone
    shared = object_structure.shared_host(config, r.kind)
    now = {row["id"]: row.get("data") for row in body.get("rows") or [] if row.get("id")}
    if had - set(now):
        raise site_schema.SchemaError("rows")
    edited = object_structure.canonical_rows(
        shared, [it for it in after if isinstance(it, dict) and it.get("id")]
    )
    if any(now.get(row["id"]) != row.get("data") for row in edited):
        raise site_schema.SchemaError("rows")


def _own_working(request, code: str, config: dict, r, obj, host: str) -> tuple[dict, bool]:
    """Черновик для правки (копия словаря сессии: отказ операции сессию не меняет) и был ли
    он. Новый — с отпечатками сохранённого поля и общей структуры и строками того, что
    страница показывает сейчас."""
    from apps.core import object_structure

    raw = _raw(request, code)
    if raw and not raw.get(IDLE_KEY):
        draft = copy.deepcopy(raw)
        if not draft.get("reset"):
            body = draft["copy"] if isinstance(draft.get("copy"), dict) else _stored(obj)
            _heal_view(draft.get("items"), host, body)
        return draft, True
    draft = {
        "sv": OWN_FORM,
        "copy": None,
        "reset": False,
        "base": object_structure.fingerprint(_stored(obj)),
        "shared_base": object_structure.shared_fingerprint(config, r.kind),
        "home": False,
        "host": host,
        "items": _start_items(config, r, obj, host),
    }
    if raw and raw.get(WINDOW_KEY):
        draft[WINDOW_KEY] = copy.deepcopy(raw[WINDOW_KEY])
    return draft, raw is not None


def _start_items(config: dict, r, obj, host: str) -> list[dict]:
    """Строки нового черновика — те же, что экран без него (`own_saved`). Битые данные
    кандидата — отказ операции (`SchemaError`: «Diese Änderung ist hier nicht möglich.»), а
    не 500 (ревью 23o3 MEDIUM-2)."""
    try:
        return _body_items(config, r, host, _base_body(config, r, obj, None))
    except site_schema.SchemaError:
        raise
    except (ValueError, KeyError) as exc:
        _candidate_failed(r, host)
        raise site_schema.SchemaError("candidate") from exc


def _own_sync(
    config, r, obj, host, draft, before, op_name, ref, notes, force=False, tenant=None, first=None
) -> None:
    """После операции: строки редактора → копия черновика. Совпала с тем, что страница
    показывает без черновика, — копии нет (A); отличается — копия, проверенная писателем
    (`validate`); первая копия — текст A2 в живую область (и отметка «пропущено переносом»).
    `first` — копии до операции не было (вызывающий, который уже положил копию-шаблон в
    черновик, — правка настройки); None — по самому черновику."""
    from apps.core import object_structure

    base = _base_body(config, r, obj, draft)
    template = draft.get("copy") if isinstance(draft.get("copy"), dict) else base
    body = _items_body(config, r, host, draft["items"], template)
    _settle_view(r, host, base, before, draft["items"], body)
    # §7.2a `btr` (замок 74): переводы текстов блоков — часть копии: то, что страница
    # показывает без черновика, и поверх — переводы окна (`block_i18n.apply_own`)
    shown = _items_body(config, r, host, draft["items"], {**template, "i18n": base.get("i18n")})
    body["i18n"] = _block_i18n().apply_own(shown["i18n"], draft, body["rows"])
    _check_no_loss(r, config, before, draft["items"], body, op_name, ref)
    plain = _items_body(config, r, host, _body_items(config, r, host, base), base)
    if body == plain and not force and not draft.get("adopt"):
        draft["copy"] = None
        draft.pop("skipped", None)
        return
    object_structure.validate(
        r, object_structure.materialize(r.kind, copy.deepcopy(body)), tenant=tenant, config=config
    )
    if (draft.get("copy") is None) if first is None else first:
        if notes is not None:
            notes.append(a2_note())
        if object_structure.was_skipped(r):
            draft["skipped"] = True
    draft["copy"] = body


def _settle_view(r, host: str, base: dict, before: list, items: list, body: dict) -> None:
    """Вид «Weitere Termine» у объекта после операции окна. 21a3 (ответ владельца 23): ЛЮБОЙ
    явный выбор (и «Zeilen», и равный общему виду сайта) — выбор: он остаётся в строке и ключом
    копии; путь назад к общему виду — пункт «wie die Website» (прежнее правило «равен общему —
    снять» снято: оно молча проглатывало закрепление). Меняет вид САМА операция (строки до
    `before` и после) — иначе любая правка черновика трогала бы вид, сменённый в другом месте.
    «wie die Website» — ключа в копии нет (снял `_items_body`); при базе БЕЗ ключа это то же, что
    «не выбирали», — поле со строки снимается (туда-обратно не оставляет след); при базе с
    ключом поле остаётся: без него строка значила бы «вид как был» (черновик до среза), и
    следующая операция вернула бы ключ. Операция СНЯЛА выбор («Abbrechen» окна вернул строку без
    поля) — вид как без черновика: явный ключ базы, без него ключа нет."""
    from apps.core import detail_parts, object_structure

    if r.kind not in object_structure.SECTION_VIEW_KINDS:
        return
    key = object_structure.SECTION_VIEW_KEY
    now = _row_view(items, host)
    if _row_view(before, host) == now:
        return
    base_sec = base.get("sections") if isinstance(base.get("sections"), dict) else {}
    base_view = detail_parts.clean_view(base_sec.get(key))
    sec = body.get("sections")
    if now == detail_parts.VIEW_SITE:
        if not base_view:
            detail_parts.put_row_view(items, host, "")
        return
    if now is None:
        # ревью HIGH-1 (круг 2): операция СНЯЛА выбор («Abbrechen» окна вернул строку без
        # поля) — вид как без черновика: явный ключ базы, без него ключа нет. Черновик,
        # начатый до среза, сюда не попадает: поля у него нет ни до, ни после
        if isinstance(sec, dict):
            if base_view:
                sec[key] = base_view
            else:
                sec.pop(key, None)
        return


def _row_view(items, host: str) -> str | None:
    """Выбор в строке раздела: вид, `VIEW_SITE` — «wie die Website»; None — поля или строки
    нет, мусор (`detail_parts.row_choice`)."""
    from apps.core import detail_parts

    return detail_parts.row_choice(detail_parts.view_row(items, host), host)


def _own_settle(request, code: str, draft: dict, ref: str = "") -> str:
    """Чистый черновик (ни копии, ни сброса, ни частей) — его нет; окно открыто — «пустой»."""
    clean = (
        draft.get("copy") is None
        and not draft.get("reset")
        and not any(part in draft for part, _keys in _own_parts())
    )
    if clean and draft.get(WINDOW_KEY):
        draft[IDLE_KEY] = True
        draft[IDLE_AT] = int(time.time())
        _put(request, code, draft)
    else:
        draft.pop(IDLE_KEY, None)
        draft.pop(IDLE_AT, None)
        _put(request, code, None if clean else draft)
    return ref


def _own_refused(request, draft, host, ref, op_name, fields, config, kind="") -> bool:
    """Правка части, которой у страницы своей структуры нет (§7.2a №3): «Felder», тексты
    главной, «Seitentitel», «Was passiert jetzt», SEO (кроме своей страницы `seite:`, стопка 19
    M6e2), закреплённые правовые кнопки."""
    from apps.core import legal_buttons, page_window

    return (
        is_htx_edit(draft, ref, op_name, fields, config)
        or site_schema.is_page_title_edit(ref, fields)
        or site_schema.is_title_alias(ref)
        or site_schema.is_next_edit(host, ref, op_name)
        or site_schema.is_cart_summary_edit(host, ref, op_name, fields)
        or site_schema.is_form_edit(host, ref, op_name)
        or legal_buttons.is_legal(host, ref)
        or (
            page_window.is_seo_edit(host, ref, op_name, fields)
            and not side_part_allowed("seo", kind)
        )
    )


def _own_seo_op(config: dict, draft: dict, host: str, fields: dict) -> str:
    """Стопка 19 M6e2 (К13): заголовок и описание своей страницы для поисковиков — часть
    черновика вне копии (`OWN_ONLY_PARTS`); база правки — сохранённое на первой правке
    (`page_window.SEO_BASE_KEY`: «Speichern» пишет только изменённые поля). Вернулись к
    сохранённому или к базе правки (ревью F5: сохранённое могли сменить в другом месте) — части
    нет."""
    from apps.core import page_window

    saved = page_window.saved_seo(config, host)
    if page_window.SEO_KEY not in draft:
        draft[page_window.SEO_KEY] = copy.deepcopy(saved)
    ref = page_window.seo_op(config, draft, host, fields, {})
    seo = draft.get(page_window.SEO_KEY)
    if seo == saved or seo == draft.get(page_window.SEO_BASE_KEY):
        draft.pop(page_window.SEO_KEY, None)
        draft.pop(page_window.SEO_BASE_KEY, None)
    return ref


def _own_op(
    request, tenant, code, op_name, ref, block_type, value, fields, token, notes, after, row_edit
) -> str:
    """`op` для страницы своей структуры (§7.2, §7.4)."""
    from apps.core import window_banner
    from apps.tenants import siteconfig

    r, obj, host = _own_target(tenant, code)
    ref = _alias(ref)
    full = siteconfig.normalize(tenant.site_config)
    config = _own_config(full, host)
    draft, existed = _own_working(request, code, full, r, obj, host)
    if op_name in WINDOW_OPS:
        if not existed:
            return ref
        _drop_snapshot(draft, ref)
        return _own_settle(request, code, draft, ref)
    token = clean_token(token)
    window_ref = ref
    if _own_refused(request, draft, host, ref, op_name, fields, config, r.kind):
        raise site_schema.SchemaError("block")
    # переводы — по полному конфигу: «сохранённое» своей страницы — её кандидат, у старых
    # данных — со старым хостом (`own_saved_i18n`)
    tr_prior = (
        _block_i18n().before(full, draft, ref)
        if op_name in ("update", "faq_update") and _block_i18n().kinds(draft, ref)
        else None
    )
    before = copy.deepcopy(draft) if token and op_name not in _NO_SNAPSHOT_OPS else None
    items_before = copy.deepcopy(draft["items"])
    wanted_scope = None
    if op_name == "update" and isinstance(fields, dict) and "scope" in fields:
        wanted_scope = str(fields["scope"])
        fields = {k: v for k, v in fields.items() if k != "scope"}
        if not side_part_allowed("scope", r.kind):
            raise site_schema.SchemaError("block")
    post = getattr(request, "POST", None) or {}
    adopt = False
    if op_name == "reset":
        # §7.3: копия черновика снимается, флаг «сброс»; до «Speichern» сайт не меняется
        draft["reset"] = True
        draft["copy"] = None
        draft.pop("adopt", None)
        draft.pop("skipped", None)
        draft["items"] = _body_items(full, r, host, _base_body(full, r, obj, draft))
        draft.pop(WINDOW_KEY, None)
        # ревью django-1: переводы окна — часть копии; сброс снимает и их (иначе следующая
        # правка «оживила» бы перевод снятой копии)
        for key in _block_i18n().DRAFT_KEYS:
            draft.pop(key, None)
        _sync_scope(config, draft)
        return _own_settle(request, code, draft, "")
    if op_name == "adopt":
        # FB-27 R7 → M6c2b: «своя схема категории» — та же копия-кандидат (A2); у других
        # видов такой операции нет (ревью sec-1, §8.5)
        if r.kind != "category":
            raise site_schema.SchemaError("op")
        draft["adopt"] = adopt = True
        draft.pop(WINDOW_KEY, None)
        ref = ""
    elif window_banner.is_places_edit(op_name):
        if not side_part_allowed("show_on", r.kind):
            raise site_schema.SchemaError("block")
        ref = window_banner.places_op(request, config, draft, code, host, ref, notes)
    elif _is_tiles_edit(draft, ref, op_name, fields):
        _tiles_op(draft, ref, fields, notes)
    elif _page_window().is_seo_edit(host, ref, op_name, fields):
        ref = _own_seo_op(full, draft, host, fields)  # допуск — `_own_refused` выше
    elif _page_window().is_view_reset(host, ref, op_name):
        # своя ось вида категории («zurücksetzen» у ★) — правка строк копии
        ref = _page_window().view_reset(draft, ref)
    elif (
        post.get("faq_present") == "1"
        and post.get("faq_source") == "object"
        and (not side_part_allowed("ofaq", r.kind))
    ):
        raise site_schema.SchemaError("block")
    elif _object_faq().is_window_edit(request, draft, ref, op_name):
        ref = _object_faq().window_op(request, config, draft, ref, notes)
    elif is_faq_edit(request, draft, ref, op_name):
        if not side_part_allowed("faq", r.kind):
            raise site_schema.SchemaError("block")
        ref = _faq_op(config, draft, ref, post, notes, request)
    else:
        ref = site_schema.mutate(
            draft["items"],
            code,
            op_name,
            ref,
            block_type,
            value,
            fields,
            config.get("block_templates"),
            notes,
            after=after,
            config=config,
            tenant=tenant,  # 21c2 (ревью): гейт модуля блока — и у своей структуры
        )
    if wanted_scope is not None:
        # решение владельца 2026-11-30: охват пишет `promo_groups` (ключ сайта) — только с
        # правом на типы акций, проверенным явно; без него — заметка, части объекта пишутся
        scope_ok = promo_types_allowed(request)
        if wanted_scope == "type" and not scope_ok and notes is not None:
            from apps.core import list_panel

            notes.append(list_panel.scope_rights_note())
        _take_scope(request, draft, window_ref, wanted_scope, allowed=scope_ok)
    _sync_scope(config, draft)
    if tr_prior is not None:
        _block_i18n().take(request, full, draft, window_ref, tr_prior, fields, notes)
    if row_edit:
        _drop_snapshot(draft, window_ref)
    if op_name == "delete":
        _drop_snapshot(draft, window_ref)
        _block_i18n().drop(draft, window_ref)
    elif before is not None:
        _snapshot(tenant, code, host, draft, window_ref, token, source=before)
    _own_sync(
        full,
        r,
        obj,
        host,
        draft,
        items_before,
        op_name,
        window_ref,
        notes,
        force=adopt,
        tenant=tenant,
    )
    return _own_settle(request, code, draft, ref)


def _own_cancel(request, tenant, code: str, ref: str, token: str) -> str:
    """«Abbrechen» окна блока на странице своей структуры: блок как при открытии окна, копия
    черновика пересчитывается по строкам (вернулись к сохранённому — копии нет)."""
    from apps.core import object_structure
    from apps.tenants import siteconfig

    r, obj, host = _own_target(tenant, code)
    ref = _alias(ref)
    if _raw(request, code) is None:
        return CANCEL_NOTHING
    full = siteconfig.normalize(tenant.site_config)
    draft, _existed = _own_working(request, code, full, r, obj, host)
    proto = (draft.get(WINDOW_KEY) or {}).get(ref)
    if not isinstance(proto, dict):
        return CANCEL_NOTHING
    token = clean_token(token)
    if not token or proto.get("wopen") != token:
        _drop_snapshot(draft, ref)
        _own_settle(request, code, draft, ref)
        return CANCEL_NOTHING
    if draft.get("base") != object_structure.fingerprint(_stored(obj)):
        return CANCEL_CONFLICT
    before = copy.deepcopy(draft["items"])
    _revert(draft, ref, proto)
    _restore_own_settings(full, r, obj, draft, proto)
    _sync_scope(_own_config(full, host), draft)
    _own_sync(full, r, obj, host, draft, before, "delete", ref, None, tenant=tenant)
    _own_settle(request, code, draft, ref)
    return CANCEL_DONE


#: ключ снимка окна: настройки копии до первой их правки в этом окне (`{код: значение}`)
OWN_SETTINGS_SNAPSHOT = "osettings"


def _own_template(config: dict, r, obj, draft: dict) -> dict:
    """Копия черновика или то, что страница показывает без него (шаблон `_own_sync`)."""
    if isinstance(draft.get("copy"), dict):
        return copy.deepcopy(draft["copy"])
    return copy.deepcopy(_base_body(config, r, obj, draft))


def _restore_own_settings(config: dict, r, obj, draft: dict, proto: dict) -> None:
    """«Abbrechen» окна: настройки копии, правленные в этом окне, — как при его открытии."""
    saved = proto.get(OWN_SETTINGS_SNAPSHOT)
    if not isinstance(saved, dict) or not saved:
        return
    body = _own_template(config, r, obj, draft)
    settings = dict(body.get("settings") or {})
    settings.update(copy.deepcopy(saved))
    body["settings"] = settings
    draft["copy"] = body


def _own_setting_op(request, tenant, code, setting, value, output, ref, token, notes=None) -> None:
    """`setting_op` страницы своей структуры (§6.3, §7.4): значение — в `settings` копии
    черновика (форма — как в нормализованном конфиге под `config_key`), настройки типа не
    меняются. Коды — только те, что копия хранит (`stored_setting_codes`); иначе
    `SchemaError("setting")`. Совпала копия с тем, что страница показывает без черновика, —
    копии нет (`_own_sync`)."""
    from apps.core import object_structure, page_settings
    from apps.tenants import siteconfig

    r, obj, host = _own_target(tenant, code)
    if setting not in object_structure.stored_setting_codes(r.kind):
        raise site_schema.SchemaError("setting")
    ref = _alias(ref)
    full = siteconfig.normalize(tenant.site_config)
    draft, _existed = _own_working(request, code, full, r, obj, host)
    body = _own_template(full, r, obj, draft)
    settings = dict(body.get("settings") or {})
    shown = {**full, object_structure.config_key(setting): copy.deepcopy(settings.get(setting))}
    gate = page_settings.composition_gate(full)
    cleaned = page_settings.validate(tenant, setting, value, gate, config=shown)
    after = page_settings.apply_override(shown, setting, cleaned, output)
    key = object_structure.config_key(setting)
    token = clean_token(token)
    before = copy.deepcopy(draft) if token and ref else None
    previous = copy.deepcopy(settings.get(setting))
    first = draft.get("copy") is None  # до копии-шаблона: A2 — только у первой копии
    settings[setting] = copy.deepcopy(siteconfig.normalize(after).get(key))
    body["settings"] = settings
    draft["copy"] = body
    items_before = copy.deepcopy(draft["items"])
    if before is not None:
        _snapshot(tenant, code, host, draft, ref, token, source=before)
        proto = (draft.get(WINDOW_KEY) or {}).get(ref)
        if isinstance(proto, dict):
            kept = proto.setdefault(OWN_SETTINGS_SNAPSHOT, {})
            kept.setdefault(setting, previous)
    # ревью a11y M1: первая копия правкой настройки (★) — тот же A2, что у правки блока
    _own_sync(
        full, r, obj, host, draft, items_before, "setting", ref, notes, tenant=tenant, first=first
    )
    _own_settle(request, code, draft, ref)


def _own_info(request, config: dict, code: str, draft: dict) -> dict:
    from apps.core import object_structure, window_banner

    try:
        r, obj, host = _own_target(request.tenant, code)
    except site_schema.SchemaError:
        return {"count": 0, "conflict": False, "skipped": False}
    moved = draft.get("base") != object_structure.fingerprint(_stored(obj))
    count = int(draft.get("copy") is not None or bool(draft.get("reset")))
    count += sum(1 for part, _keys in _own_parts() if part in draft)
    return {
        "count": count,
        "conflict": moved
        or window_banner.conflict(draft)
        or _scope_conflict(config, draft)
        or faq_conflict(config, draft)
        or ofaq_conflict(draft, host, obj)  # 3.7: свои вопросы объекта (объект уже найден)
        or title_conflict(config, draft)
        or _block_i18n().conflict(config, draft),
        "skipped": bool(draft.get("skipped")) and draft.get("copy") is not None,
    }


def _heal_view(items, host: str, body) -> None:
    """Строка раздела без поля вида (черновик до 21a2/21a3), а у копии (черновика или
    сохранённой) явный ключ: поле строки — этот ключ. Окно показывает вид, который рисует
    витрина, а «Übernehmen» без изменений ключ не снимает (ревью django-1)."""
    from apps.core import detail_parts, object_structure

    row = detail_parts.view_row(items, host)
    if row is None or detail_parts.view_field(host, row["key"]) in row:
        return
    sec = body.get("sections") if isinstance(body, dict) else None
    key = detail_parts.clean_view((sec or {}).get(object_structure.SECTION_VIEW_KEY))
    if key and detail_parts.follows_site(host):
        detail_parts.put_row_view(items, host, key)


def _own_overlay(out: dict, draft: dict) -> None:
    """Показ черновика своей структуры (экран, окно): строки черновика — служебным ключом для
    `site_schema.load_items`; структура на витрине — `object_structure.page(draft=…)`."""
    pending = dict(out.get(site_schema.OWN_ITEMS_KEY) or {})
    host = str(draft.get("host") or "")
    pending[host] = copy.deepcopy(draft.get("items") or [])
    if not draft.get("reset") and isinstance(draft.get("copy"), dict):
        _heal_view(pending[host], host, draft["copy"])
    out[site_schema.OWN_ITEMS_KEY] = pending


def _own_commit(request, tenant, code: str, force: bool, notes: list | None) -> bool:
    """«Speichern» страницы своей структуры (§7.4): копия или сброс — `object_structure.write`
    (только если они есть), части — своими писателями, из `site_config` — только
    `OWN_CONFIG_KEYS` в перечитанный под блокировкой конфиг. Рабочий словарь не пишется."""
    from apps.core import faq_content, object_structure, window_banner
    from apps.tenants import siteconfig
    from apps.tenants.models import Tenant

    draft = get(request, code)
    if not draft:
        if _drop_old_form(request, code):
            # A-11: черновик старой формы новый код не применяет — честный конфликт
            raise DraftConflict(code)
        return False
    _drop_old_form(request, code)
    try:
        r, _obj, host = _own_target(tenant, code)
    except site_schema.SchemaError:
        _put(request, code, None)
        raise
    user = getattr(request, "user", None)
    locked = Tenant.objects.select_for_update().get(pk=tenant.pk)
    config = siteconfig.normalize(locked.site_config)
    pristine = copy.deepcopy(config)
    structure = draft.get("copy") is not None or bool(draft.get("reset"))
    if not force and (_scope_conflict(config, draft) or title_conflict(config, draft)):
        raise DraftConflict(code)
    faq_moved = faq_conflict(config, draft)
    if faq_moved and not force:
        raise site_schema.SchemaError("faq_conflict")
    _block_i18n().check(config, draft, force)
    value = copy.deepcopy(draft.get("copy")) if draft.get("copy") is not None else None
    if draft.get(SCOPE_KEY):
        from apps.core import list_blocks, list_panel

        if promo_types_allowed(request):  # решение 2026-11-30: строго, не `scope_allowed`
            # копии нет (A) — оси у блока общей страницы не снимаются (решение 28)
            rows = value["rows"] if value is not None else copy.deepcopy(draft["items"])
            list_blocks.apply_type_scope(config, draft[SCOPE_KEY], rows)
        elif notes is not None:
            notes.append(list_panel.scope_rights_note())
    if structure:
        object_structure.write(
            r,
            value,
            user=user,
            base=draft.get("base"),
            shared_base=draft.get("shared_base"),
            force=force,
            tenant=locked,
        )
    window_banner.commit(config, draft, code, host, force=force, notes=notes, request=request)
    _commit_own_faq(host, draft, user, notes, force)
    rows = draft["items"]
    has_faq = any(_is_faq_row(draft, it) for it in rows)
    if "faq" in draft:
        if not has_faq:
            if notes is not None:
                notes.append(faq_content.dropped_note())
        else:
            pending = draft["faq"]
            faq_content.put(
                config,
                pending.get("items") or [],
                pending.get("src"),
                draft.get("faq_base"),
                explicit=_block_i18n().explicit(draft, "faq"),
            )
            if faq_moved and notes is not None:
                notes.append(faq_content.faq_forced_note())
    elif _block_i18n().explicit(draft, "faq") and has_faq:
        if _block_i18n().faq_moved(config, draft):
            if notes is not None:
                notes.append(_block_i18n().window_skipped_note())
        else:
            kept = faq_content.base_items(config)
            faq_content.put(
                config, kept, list(range(len(kept))), explicit=_block_i18n().explicit(draft, "faq")
            )
    if "faq_title" in draft:
        if has_faq:
            faq_content.put_title(config, draft["faq_title"])
        elif notes is not None and faq_content.dropped_note() not in notes:
            notes.append(faq_content.dropped_note())
    if side_part_allowed("seo", r.kind):
        # стопка 19 M6e2 (К13): SEO своей страницы — писателем `put_page_seo` (только поля,
        # изменённые в окне, поверх сохранённого под блокировкой)
        _page_window().commit(config, host, draft)
        # 19-seo-seite-tr: переводы SEO из окна ★ — после немецкого (снятие перевода изменённого
        # поля) тем же путём, что у общих страниц; `apply` у страницы своей структуры пишет
        # только вид `seo` (тексты блоков копии — `apply_own`), пути — `OWN_CONFIG_KEYS`
        _block_i18n().apply(config, draft, False, host)
    _write_named_keys(locked, pristine, config, host)
    if not structure:
        # ревью db-1: «Speichern» только частей (свои вопросы, «Wo zeigen», охват) — витрина
        # меняется, а писатель копии (он сбрасывает кэш сам) не звался: сброс после коммита
        object_structure._bump_on_commit(locked.schema_name)
    tenant.site_config = locked.site_config
    _put(request, code, None)
    return True


def _commit_own_faq(host: str, draft: dict, user, notes, force: bool) -> None:
    """Свои вопросы объекта — писателем `object_faq.commit` под блокировкой объекта (после
    `Tenant`; копия уже записана в той же транзакции — порядок Tenant → объект)."""
    from apps.core import detail_parts

    kind = detail_parts.object_kind(host)
    if not kind or not ("ofaq" in draft or _block_i18n().explicit(draft, "ofaq")):
        return
    locked = _lock_object(host)
    if locked is None:
        if notes is not None:
            notes.append(_object_faq().gone_note())
        return
    fields = _object_faq().commit(locked, kind, draft, user, notes, force)
    if not fields:
        return
    if any(f.name == "updated_at" for f in locked._meta.concrete_fields):
        fields.append("updated_at")
    locked.save(update_fields=list(dict.fromkeys(fields)))


def _paths(config: dict, path: tuple, prefix: tuple = (), host: str = "") -> list[tuple]:
    """Пути `OWN_CONFIG_KEYS` с раскрытым `*` по ключам `config` и `OWN_HOST` — хостом
    страницы (без хоста путь не пишется)."""
    if not path:
        return [prefix]
    head, rest = path[0], path[1:]
    if head == OWN_HOST:
        return _paths(config, rest, (*prefix, host), host) if host else []
    if head != "*":
        return _paths(config, rest, (*prefix, head), host)
    node = config
    for step in prefix:
        node = node.get(step) if isinstance(node, dict) else None
    keys = list(node) if isinstance(node, dict) else []
    out: list = []
    for key in keys:
        out += _paths(config, rest, (*prefix, key), host)
    return out


def _dig(config, path: tuple):
    node = config
    for step in path:
        if not isinstance(node, dict) or step not in node:
            return None, False
        node = node[step]
    return node, True


def _write_named_keys(locked, pristine: dict, after: dict, host: str = "") -> None:
    """§7.2a №1–2: в СЫРОЙ конфиг под блокировкой переносятся только изменённые значения
    поимённых ключей (`OWN_HOST` — хост страницы `host`); конфиг сохраняется, только если
    хоть один изменился."""
    raw = copy.deepcopy(locked.site_config) if isinstance(locked.site_config, dict) else {}
    changed = False
    for spec in OWN_CONFIG_KEYS:
        paths = set(_paths(pristine, spec, host=host)) | set(_paths(after, spec, host=host))
        for path in sorted(paths):
            old, had = _dig(pristine, path)
            new, has = _dig(after, path)
            if (old, had) == (new, has):
                continue
            node = raw
            for step in path[:-1]:
                if not isinstance(node.get(step), dict):
                    node[step] = {}
                node = node[step]
            if has:
                node[path[-1]] = copy.deepcopy(new)
            else:
                node.pop(path[-1], None)
            changed = True
    if not changed:
        return
    locked.site_config = raw
    locked.save(update_fields=["site_config", "updated_at"])
