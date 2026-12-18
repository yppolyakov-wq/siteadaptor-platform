"""FB-29.2: библиотека баннеров — единственный писатель и читатель модели `Banner`.

Баннер несёт те же поля, что слайд прежнего `site_config["heroes"]`, и чистится тем же
нормализатором (`siteconfig.normalize_heroes`): безопасные схемы ссылок, цели из списка
целей меню, оформление из реестра. Место показа хранит выбор — список UUID; `resolve`
превращает его в слайды той же формы, что уже рисует витрина.
"""

from __future__ import annotations

import datetime
import json
import logging
import re
import uuid
from types import SimpleNamespace

from django.utils import timezone

logger = logging.getLogger(__name__)

#: Поля слайда, которые баннер хранит строками как есть.
_TEXT_FIELDS = ("title", "text", "button_label", "button_url", "link")
_STYLE_FIELDS = ("align", "overlay", "tone")
_I18N_FIELDS = (
    ("title", "title_i18n"),
    ("text", "text_i18n"),
    ("button_label", "button_label_i18n"),
)


#: Сколько баннеров показывает одно место (слайдер); лишнее в выборе отбрасывается.
MAX_SLIDES = 10


def _day(value):
    """Дата срока. Пусто — None; мусор — ValueError (молча превратить битую дату в
    «показывать всегда» нельзя: баннер вне срока вышел бы на сайт)."""
    if value in (None, ""):
        return None
    if isinstance(value, datetime.date):
        return value
    try:
        return datetime.date.fromisoformat(str(value))
    except ValueError as exc:
        raise ValueError("date") from exc


#: Адрес фото баннера: свой путь или http(s), без пробелов, кавычек, скобок и «\\».
_SAFE_IMAGE_URL = re.compile(r"^(?:https?://|/(?!/))[^\s'\"()\\<>]*$")


def clean_fields(raw: dict, *, stored_url: str | None = None) -> dict:
    """Сырые поля формы/переноса → значения модели. Та же санитизация, что у слайда
    баннера главной; пустой баннер (ни фото, ни заголовка, ни текста) — ValueError.

    FB-33 30e: `stored_url` — запись владельца (новый баннер — ""; правка — сохранённый адрес):
    адрес фото — по единому правилу `siteconfig.keep_photo_url` (неизменённый сохранённый — как
    есть, новый не свой — ValueError("url")). `None` — перенос сохранённых данных (слайды
    `heroes[]`, C-блоки «Banner»): только чистка формата, сохранённое раньше не режем."""
    from apps.tenants import siteconfig

    raw = raw if isinstance(raw, dict) else {}
    image = raw.get("image") if isinstance(raw.get("image"), dict) else {}
    url = str(image.get("url") or "") if image else str(raw.get("image") or "")
    if stored_url is not None:
        url, refused = siteconfig.keep_photo_url(url, stored_url)
        if refused:
            raise ValueError("url")
    if not _SAFE_IMAGE_URL.match(url):
        url = ""  # адрес попадает в `style="background-image:url('…')"` — без кавычек и скобок
    starts, ends = _day(raw.get("starts")), _day(raw.get("ends"))
    slide = {
        **{k: raw.get(k) for k in (*_TEXT_FIELDS, *_STYLE_FIELDS)},
        "image": url,
        "click_all": bool(raw.get("click_all")),
    }
    cleaned = siteconfig.normalize_heroes([slide])
    if not cleaned:
        raise ValueError("empty banner")
    slide = cleaned[0]
    ref = {"url": slide["image"]} if slide["image"] else {}
    if ref and image.get("path"):
        ref["path"] = str(image["path"])
    if ref and image.get("alt"):
        alt = image["alt"]  # FileRef хранит alt словарём по языкам; у ручного ввода — строка
        ref["alt"] = alt if isinstance(alt, dict) else str(alt)[:300]
    out = {k: slide.get(k, "") for k in (*_TEXT_FIELDS, *_STYLE_FIELDS)}
    out.update(image=ref, click_all=bool(slide.get("click_all")), starts=starts, ends=ends)
    # «включён» меняется, только когда поле прислано: частичная правка не включает
    # выключенный баннер обратно
    if "is_active" in raw:
        out["is_active"] = bool(raw["is_active"])
    return out


def create(raw: dict, *, sort_order: int | None = None, legacy_key: str = ""):
    """Новый баннер. Порядок и ключ переноса задаёт только код (не форма владельца).
    С `legacy_key` — перенос сохранённых данных; без него — запись владельца (правило адреса
    фото, 30e)."""
    from apps.core.models import Banner

    fields = clean_fields(raw, stored_url=None if legacy_key else "")
    if sort_order is not None:
        fields["sort_order"] = max(0, int(sort_order))
    if legacy_key:
        if len(legacy_key) > 80:
            raise ValueError("legacy_key")  # обрезка склеила бы два разных слайда
        fields["legacy_key"] = legacy_key
    return Banner.objects.create(**fields)


def update(banner, raw: dict):
    """Правка баннера. Сменился текст основного языка — его переводы снимаются: иначе
    сайт на других языках показывал бы прежний текст. Адрес фото — правило записи (30e):
    неизменённый сохранённый остаётся, новый не свой — ValueError("url")."""
    fields = clean_fields(raw, stored_url=(banner.image or {}).get("url") or "")
    for base, overlay in _I18N_FIELDS:
        if fields.get(base, "") != getattr(banner, base):
            setattr(banner, overlay, {})
    for field, value in fields.items():
        setattr(banner, field, value)
    banner.save()
    return banner


def to_slide(banner, locale: str | None = None) -> dict:
    """Запись → слайд той формы, что рисует витрина (`normalize_heroes`), с переводом."""
    slide = {
        "image": (banner.image or {}).get("url", ""),
        "button_url": banner.button_url,
    }
    for base, overlay in _I18N_FIELDS:
        slide[base] = banner.get_overlay(base, overlay, locale)
    if banner.link:
        slide["link"] = banner.link
    for key in _STYLE_FIELDS:
        if getattr(banner, key):
            slide[key] = getattr(banner, key)
    if banner.starts:
        slide["starts"] = banner.starts.isoformat()
    if banner.ends:
        slide["ends"] = banner.ends.isoformat()
    if banner.click_all:
        slide["click_all"] = True
    if (banner.image or {}).get("alt"):
        slide["alt"] = banner.image["alt"]
    slide["id"] = str(banner.pk)
    return slide


def clean_pick(pick) -> list[str]:
    """Выбор места показа → UUID-строки без мусора и повторов, в порядке владельца."""
    out: list[str] = []
    for value in pick if isinstance(pick, (list, tuple)) else []:
        try:
            key = str(uuid.UUID(str(value)))
        except (ValueError, AttributeError, TypeError):
            continue
        if key not in out:
            out.append(key)
        if len(out) >= MAX_SLIDES:
            break
    return out


def resolve(pick, legacy=None, locale: str | None = None) -> list[dict]:
    """Слайды места показа. Есть выбор — записи, активные СЕГОДНЯ, в порядке выбора
    (удалённая или выключенная запись просто выпадает). Выбора нет — прежние слайды
    `legacy` как есть (их фильтрует и дополняет ссылкой тег витрины)."""
    from apps.core.models import Banner

    keys = clean_pick(pick)
    if not keys:
        return list(legacy or [])
    today = timezone.localdate()
    found = {str(b.pk): b for b in Banner.objects.filter(pk__in=keys, is_active=True)}
    out = []
    for key in keys:
        banner = found.get(key)
        if banner is None:
            continue
        if banner.starts and banner.starts > today:
            continue
        if banner.ends and banner.ends < today:
            continue
        out.append(to_slide(banner, locale))
    return out


def _picks(config: dict):
    """Все места, где хранится выбор баннеров: (подпись места, словарь с ключом `pick`)."""
    hero = config.get("hero_banners")
    if isinstance(hero, dict):
        yield "home", hero
    for item in config.get("sections") or []:
        if isinstance(item, dict) and isinstance(item.get("data"), dict) and item.get("id"):
            yield "home", item["data"]
    blocks = config.get("page_blocks") if isinstance(config.get("page_blocks"), dict) else {}
    for host, items in blocks.items():
        for item in items or []:
            if isinstance(item, dict) and isinstance(item.get("data"), dict):
                yield host, item["data"]


def set_home(tenant, banner, on: bool) -> bool:
    """FB-30.7: показывать ли баннер в приветственном баннере главной — единственный
    писатель выбора главной ВНЕ экрана «Seitenaufbau». Под блокировкой строки бизнеса;
    другие выбранные баннеры, их порядок и настройки слайдера не трогаются. Открытый
    черновик главной увидит изменение как конфликт при «Speichern» (не перезапишет молча).
    Вернуть: изменилось ли."""
    from django.db import transaction

    from apps.tenants.models import Tenant

    key = str(banner.pk)
    with transaction.atomic():
        fresh = Tenant.objects.select_for_update().filter(pk=getattr(tenant, "pk", None)).first()
        if fresh is None:
            return False
        config = dict(fresh.site_config or {})
        hero = dict(config.get("hero_banners") or {})
        pick = clean_pick(hero.get("pick"))
        if on and key not in pick:
            if len(pick) >= MAX_SLIDES:
                raise ValueError("full")
            pick.append(key)
        elif not on and key in pick:
            pick.remove(key)
        else:
            return False
        hero["pick"] = pick
        config["hero_banners"] = hero
        fresh.site_config = config
        fresh.save(update_fields=["site_config", "updated_at"])
        tenant.site_config = config
    return True


def home_full(tenant, banner=None) -> bool:
    """На главной уже столько баннеров, сколько показывает слайдер (этот не среди них)."""
    hero = (getattr(tenant, "site_config", None) or {}).get("hero_banners") or {}
    pick = clean_pick(hero.get("pick"))
    return len(pick) >= MAX_SLIDES and (banner is None or str(banner.pk) not in pick)


def safe_image_url(url) -> str:
    """Адрес фото для показа в кабинете: только то, что прошло бы `clean_fields`."""
    url = str(url or "")
    return url if _SAFE_IMAGE_URL.match(url) else ""


def on_home(tenant, banner) -> bool:
    hero = (getattr(tenant, "site_config", None) or {}).get("hero_banners") or {}
    return str(banner.pk) in clean_pick(hero.get("pick"))


def status(tenant, banner) -> list[str]:
    """FB-30.7: строка состояния формы — где баннер стоит и показывается ли сегодня."""
    from django.utils.translation import gettext as _

    out = []
    if on_home(tenant, banner):
        out.append(_("auf der Startseite"))
    if banner.show_on:
        out.append(_("auf %(n)s Seiten") % {"n": len(banner.show_on)})
    today = timezone.localdate()
    if not banner.is_active:
        out.append(_("ausgeschaltet"))
    elif (banner.starts and banner.starts > today) or (banner.ends and banner.ends < today):
        out.append(_("außerhalb des Zeitraums"))
    return out


def places(tenant, banner) -> list[str]:
    """Где баннер выбран: коды мест («home», хост страницы) без повторов. FB-33 M6b1b (§6.2 Б):
    и в своих структурах объектов — место такой страницы называется её прежним хостом
    (`object_structure.legacy_host`), как у не тронутой."""
    key = str(banner.pk)
    out: list[str] = []
    for place, holder in _picks(tenant.site_config or {}):
        if key in (holder.get("pick") or []) and place not in out:
            out.append(place)
    for place in _structure_places(_structures_with({key})):
        if place and place not in out:
            out.append(place)
    return out


def _row_picks(value):
    """Данные блоков своей структуры (`rows` — только список), где может храниться `pick`."""
    rows = value.get("rows") if isinstance(value, dict) else None
    for item in rows if isinstance(rows, list) else ():
        if isinstance(item, dict) and isinstance(item.get("data"), dict):
            yield item["data"]


#: jsonpath отбора копий в БД: в выборе блока стоит один из ключей `$ks` (сравнение с
#: последовательностью — «хотя бы один»; не-строки и не-списки в lax-режиме не совпадают)
_PICK_JSONPATH = "$.rows[*].data.pick[*] ? (@ == $ks[*])"

#: предел повторов `patch_system` по `remaining` (потолок `PATCH_WEB_MAX` за вызов)
_DROP_ROUNDS_MAX = 20


def _structures_with(keys: set) -> list:
    """FB-33 M6b1b: адреса своих структур живых объектов, в чьих блоках выбран один из
    баннеров `keys` — отбор в БД (`jsonb_path_exists` с параметрами, один запрос на вид),
    JSON копий не выгружается. Пустой набор — без запросов."""
    from django.db.models import BooleanField
    from django.db.models.expressions import RawSQL

    from apps.core import object_structure

    keys = sorted(k for k in keys or () if isinstance(k, str) and k)
    if not keys:
        return []
    params = (_PICK_JSONPATH, json.dumps({"ks": keys}))
    out = []
    for kind in object_structure.KINDS:
        model = object_structure.model_of(kind)
        column = f'"{model._meta.db_table}"."{model._meta.get_field("structure").column}"'
        has_pick = RawSQL(
            f"jsonb_path_exists({column}, %s::jsonpath, %s::jsonb)",
            params,
            output_field=BooleanField(),
        )
        name = "key" if kind == "promo_group" else "pk"
        found = (
            model.objects.filter(structure__has_key="rows", structure__v=object_structure.VERSION)
            .filter(has_pick)
            .values_list(name, flat=True)
        )
        out += [object_structure.Ref(kind, key) for key in found]
    return out


def _structure_places(refs) -> list[str]:
    """Прежние хосты страниц (`catalog:<slug>`, `<kind>:<hex>`, `promo_group:<md5>`) —
    у категории слаг читается одним запросом на всех; категория без слага (удалена) места
    не даёт."""
    from apps.core import object_structure

    slugs = {}
    cats = [r.key for r in refs if r.kind == "category"]
    if cats:
        model = object_structure.model_of("category")
        slugs = dict(model.objects.filter(pk__in=cats).values_list("pk", "slug"))
    out = []
    for r in refs:
        if r.kind == "category":
            slug = slugs.get(r.key) or ""
            if not slug:
                continue
            out.append(object_structure.legacy_host(r, SimpleNamespace(slug=slug)))
            continue
        out.append(object_structure.legacy_host(r, None))
    return out


def _drop_picks_in_structures(keys: set, *, refs=None, pop_empty: bool = False) -> None:
    """FB-33 M6b1b (§5.2a, §6.2 Б): убрать баннеры `keys` из выбора блоков своих структур —
    только узким системным входом `patch_system(caller="banner_delete")`, по `remaining`
    до пустого (не больше `_DROP_ROUNDS_MAX` вызовов). `refs` — адреса, отобранные ДО
    транзакции (`_structures_with`; `patch_system` перечитывает копии под блокировкой).
    Отказ проверки копии (`SchemaError`/`ValueError`) удаление баннера не откатывает: в
    журнал — вид и ключ, мёртвая ссылка в копии безвредна (`resolve` её пропускает)."""
    from apps.core import object_structure

    refs = list(_structures_with(keys) if refs is None else refs)
    if not refs:
        return

    def transform(value):
        changed = False
        for holder in _row_picks(value):
            pick = holder.get("pick")
            if not isinstance(pick, list):
                continue
            kept = [p for p in pick if not (isinstance(p, str) and p in keys)]
            if len(kept) != len(pick):
                holder["pick"] = kept
                if pop_empty and not kept:
                    holder.pop("pick")
                changed = True
        return value if changed else None

    skipped = 0
    for _round in range(_DROP_ROUNDS_MAX):
        try:
            result = object_structure.patch_system(refs, transform, caller="banner_delete")
        except ValueError:
            # M6c2b: отказ одной копии `patch_system` сам относит в `skipped` (M6c2a) — сюда
            # доходит только отказ всего вызова; удаление баннера он не откатывает
            logger.exception("banners: picks of %d structures not dropped", len(refs))
            break
        skipped += result.skipped
        refs = list(result.remaining)
        if not refs:
            break
    if skipped or refs:
        logger.warning(
            "banners: picks left in %d structures (skipped %d, capped %d)",
            skipped + len(refs),
            skipped,
            len(refs),
        )


def delete(tenant, banner) -> None:
    """Удалить баннер и убрать его из выбора всех мест показа — иначе в настройках сайта
    копились бы ссылки на несуществующую запись. Точечная запись под блокировкой строки."""
    import copy

    from django.db import transaction

    from apps.tenants.models import Tenant

    key = str(banner.pk)
    refs = _structures_with({key})  # отбор копий — до блокировки (M6b1b, ревью БД)
    with transaction.atomic():
        fresh = Tenant.objects.select_for_update().filter(pk=tenant.pk).first()
        if fresh is not None:
            config = copy.deepcopy(fresh.site_config or {})
            changed = False
            for _place, holder in _picks(config):
                pick = holder.get("pick")
                if isinstance(pick, list) and key in pick:
                    holder["pick"] = [p for p in pick if p != key]
                    changed = True
            if changed:
                fresh.site_config = config
                fresh.save(update_fields=["site_config", "updated_at"])
                tenant.site_config = config
        _drop_picks_in_structures({key}, refs=refs)
        path = (banner.image or {}).get("path") or ""
        banner.delete()
        if path:
            # файл баннера уходит вместе с ним — после записи в базе, не раньше
            still = json.dumps(getattr(tenant, "site_config", None) or {}, default=str)
            if path not in still:  # прежняя копия слайда (откат) ещё показывает этот файл
                transaction.on_commit(lambda: _drop_file(path, tenant))


def _drop_file(path: str, tenant=None) -> None:
    """Удалить файл фото удалённого баннера, если им больше ничто не пользуется — по общему
    реестру медиа (`media_registry.used_paths`: другие баннеры, страницы, товары, галерея).
    Только свои загрузки (папка `hero/`). Удаление — попытка после фиксации записи: любая
    ошибка хранилища или базы пишется в лог и удалению баннера не мешает."""
    from django.core.files.storage import default_storage

    from apps.core import media_registry

    if not path.startswith("hero/") or ".." in path:
        return
    try:
        if path in media_registry.used_paths(tenant):
            return
        default_storage.delete(path)
    except Exception:  # noqa: BLE001 — S3/сеть/база: файл останется, баннер уже удалён
        logging.getLogger(__name__).exception("banner delete: file %s not removed", path)


def first_image(config: dict) -> str:
    """Фото первого баннера главной — запасное фото шапок страниц и композиций. Выбраны
    баннеры из библиотеки — первый показываемый сегодня; иначе первый прежний слайд.
    Ошибка базы не роняет страницу: фото просто нет."""
    import logging

    from django.db import DatabaseError, transaction

    config = config or {}
    pick = (config.get("hero_banners") or {}).get("pick")
    if pick:
        try:
            with transaction.atomic():
                slides = resolve(pick)
        except DatabaseError:
            logging.getLogger(__name__).exception("banners: first image lookup failed")
            slides = []
        return slides[0]["image"] if slides else ""
    heroes = config.get("heroes") or []
    first = heroes[0] if heroes and isinstance(heroes[0], dict) else {}
    return first.get("image", "") or ""


# ───────── перенос прежних слайдов (`site_config["heroes"]`) в библиотеку ─────────

_LEGACY_PREFIX = "heroes:"


def _hero_translations(config: dict, index: int) -> dict:
    """Переводы слайда №index из позиционного оверлея `i18n[<язык>]["heroes"]`."""
    out: dict = {overlay: {} for _base, overlay in _I18N_FIELDS}
    for locale, layer in (config.get("i18n") or {}).items():
        slides = layer.get("heroes") if isinstance(layer, dict) else None
        slide = slides[index] if isinstance(slides, list) and index < len(slides) else None
        if not isinstance(slide, dict):
            continue
        for base, overlay in _I18N_FIELDS:
            if isinstance(slide.get(base), str) and slide[base].strip():
                out[overlay][locale] = slide[base].strip()
    return out


def import_legacy(tenant) -> dict:
    """Слайды баннера главной → записи библиотеки; главная начинает показывать их по
    выбору. Повторяемо (ключ `heroes:<i>`), прежние слайды в настройках остаются — для
    отката. Выбор, который владелец уже сделал сам, не трогается. Слайд, который не
    проходит чистку, пропускается и считается. S7: собственные слайды блоков «Banner»
    переносятся тоже (`_import_blocks`) — все баннеры живут в библиотеке."""
    import copy
    import logging

    from django.db import IntegrityError, transaction

    from apps.core.models import Banner
    from apps.tenants import siteconfig
    from apps.tenants.models import Tenant

    report = {"created": 0, "skipped": 0}
    log = logging.getLogger(__name__)
    with transaction.atomic():
        fresh = Tenant.objects.select_for_update().filter(pk=tenant.pk).first()
        if fresh is None:
            return report
        raw = copy.deepcopy(fresh.site_config or {})
        changed = False
        current = raw.get("hero_banners") if isinstance(raw.get("hero_banners"), dict) else {}
        # Перенос слайдов главной — один раз: выбор уже есть (владельца или прошлого
        # переноса) либо записи переноса уже лежат в библиотеке — ничего не создаём. Иначе
        # повтор вернул бы баннеры, которые владелец удалил, и подменил бы правленые.
        heroes_done = bool(current.get("pick")) or bool(
            Banner.objects.filter(legacy_key__startswith=_LEGACY_PREFIX)
        )
        items = raw.get("heroes") if isinstance(raw.get("heroes"), list) else []
        pick = []
        # индекс — по СЫРОМУ списку: по нему же лежат переводы (`i18n[...]["heroes"][i]`);
        # слайд, который чистка отбрасывает, переносу не мешает
        for index, item in enumerate([] if heroes_done else items):
            cleaned = siteconfig.normalize_heroes([item])
            if not cleaned or len(pick) >= siteconfig._MAX_HEROES:
                continue
            try:
                with transaction.atomic():
                    banner = create(
                        cleaned[0], sort_order=index, legacy_key=f"{_LEGACY_PREFIX}{index}"
                    )
            except (ValueError, IntegrityError):
                log.warning(
                    "banner import: slide %s of %s skipped (does not pass cleaning)",
                    index,
                    fresh.schema_name,
                )
                report["skipped"] += 1
                continue
            for overlay, value in _hero_translations(raw, index).items():
                setattr(banner, overlay, value)
            banner.save()
            report["created"] += 1
            pick.append(str(banner.pk))
        if pick:
            raw["hero_banners"] = {**current, "pick": pick}
            changed = True
        # S7: собственные слайды блоков «Banner» (главная и все страницы) — тоже записи
        # библиотеки; блок выбирает свою запись. Свои поля слайда в блоке остаются (откат).
        if _import_blocks(raw, fresh.schema_name, report):
            changed = True
        if changed:
            fresh.site_config = raw
            fresh.save(update_fields=["site_config", "updated_at"])
            tenant.site_config = raw
    return report


_BLOCK_PREFIX = "block:"
_OWN_SLIDE = ("url", "title", "text")


def _banner_blocks(config: dict):
    """Блоки «Banner» главной и всех страниц: (хост | "" у главной, блок)."""
    for item in config.get("sections") or []:
        if isinstance(item, dict) and item.get("id") and item.get("key") == "banner":
            yield "", item
    blocks = config.get("page_blocks") if isinstance(config.get("page_blocks"), dict) else {}
    for host, items in blocks.items():
        for item in items or []:
            if isinstance(item, dict) and item.get("id") and item.get("key") == "banner":
                yield host, item


def _localized_configs(raw: dict) -> dict:
    """Локализованный конфиг на каждую локаль с переводами — один раз на перенос."""
    import logging

    from apps.tenants import siteconfig

    out = {}
    for locale in [loc for loc in (raw.get("i18n") or {}) if isinstance(loc, str)]:
        try:
            out[locale] = siteconfig.localize(siteconfig.normalize(raw), locale)
        except Exception:  # noqa: BLE001 — перенос важнее перевода одной локали
            logging.getLogger(__name__).exception("banner import: locale %s unreadable", locale)
    return out


def _block_translations(shown_by_locale: dict, host: str, block_id: str, base: dict) -> dict:
    """Переводы своего слайда блока — из того же локализованного конфига, что рисует сайт."""
    out: dict = {overlay: {} for _base, overlay in _I18N_FIELDS}
    for locale, shown in shown_by_locale.items():
        items = (
            shown.get("sections") or []
            if not host
            else (shown.get("page_blocks") or {}).get(host) or []
        )
        data = next(
            (b.get("data") or {} for b in items if isinstance(b, dict) and b.get("id") == block_id),
            {},
        )
        for field, overlay in _I18N_FIELDS:
            value = data.get(field)
            if isinstance(value, str) and value.strip() and value.strip() != base.get(field, ""):
                out[overlay][locale] = value.strip()
    return out


def _import_blocks(raw: dict, schema_name: str, report: dict) -> bool:
    """Свой слайд блока «Banner» → запись библиотеки с ключом `block:<id>`; блок получает
    выбор. Один раз на блок (ключ уникален); блок с выбором владельца, блок-место и
    пустой блок не трогаются. Возвращает, менялся ли конфиг."""
    import logging

    from django.db import IntegrityError, transaction

    from apps.core.models import Banner

    done = set(
        Banner.objects.filter(legacy_key__startswith=_BLOCK_PREFIX).values_list(
            "legacy_key", flat=True
        )
    )
    changed = False
    shown_by_locale = _localized_configs(raw)  # до правок: переводы своих слайдов
    made: dict = {}  # ключ → запись этого прогона: один id блока на двух страницах
    for host, block in _banner_blocks(raw):
        data = block.get("data") if isinstance(block.get("data"), dict) else {}
        key = f"{_BLOCK_PREFIX}{block['id']}"
        if data.get("pick") or data.get("from_page") or len(key) > 80:
            continue
        if key in made and any(str(data.get(f) or "").strip() for f in _OWN_SLIDE):
            block["data"] = {**data, "pick": [made[key]]}  # тот же блок-копия — та же запись
            changed = True
            continue
        if key in done:
            continue
        if not any(str(data.get(f) or "").strip() for f in _OWN_SLIDE):
            continue
        slide = {**data, "image": data.get("url") or ""}
        try:
            with transaction.atomic():
                banner = create(slide, legacy_key=key)
        except (ValueError, IntegrityError):
            logging.getLogger(__name__).warning(
                "banner import: block %s of %s skipped (does not pass cleaning)",
                block["id"],
                schema_name,
            )
            report["skipped"] += 1
            continue
        base = {field: getattr(banner, field) for field, _overlay in _I18N_FIELDS}
        translations = _block_translations(shown_by_locale, host, block["id"], base)
        for overlay, value in translations.items():
            setattr(banner, overlay, value)
        banner.save()
        block["data"] = {**data, "pick": [str(banner.pk)]}
        made[key] = str(banner.pk)
        report["created"] += 1
        changed = True
    return changed


def undo_legacy(tenant) -> int:
    """Обратный ход переноса: перенесённые записи удаляются и уходят из выбора главной;
    баннеры, созданные владельцем, и его собственный выбор остаются. Возвращает число
    удалённых записей."""
    import copy

    from django.db import transaction
    from django.db.models import Q

    from apps.core.models import Banner
    from apps.tenants.models import Tenant

    imported_q = Q(legacy_key__startswith=_LEGACY_PREFIX) | Q(legacy_key__startswith=_BLOCK_PREFIX)
    # отбор копий — до блокировки (M6b1b, ревью БД); `patch_system` перечитывает их под ней
    refs = _structures_with(
        {str(pk) for pk in Banner.objects.filter(imported_q).values_list("pk", flat=True)}
    )
    with transaction.atomic():
        imported = list(Banner.objects.filter(imported_q))
        keys = {str(b.pk) for b in imported}
        fresh = Tenant.objects.select_for_update().filter(pk=tenant.pk).first()
        if fresh is not None and keys:
            raw = copy.deepcopy(fresh.site_config or {})
            changed = False
            for _place, holder in _picks(raw):
                pick = holder.get("pick")
                if isinstance(pick, list) and keys & set(pick):
                    holder["pick"] = [p for p in pick if p not in keys]
                    changed = True
                    if not holder["pick"] and holder is not raw.get("hero_banners"):
                        holder.pop("pick")  # блок снова показывает свой слайд
            if isinstance(raw.get("hero_banners"), dict) and not raw["hero_banners"].get("pick"):
                raw["hero_banners"].pop("pick", None)
                if not raw["hero_banners"]:
                    raw.pop("hero_banners")
                changed = True
            if changed:
                fresh.site_config = raw
                fresh.save(update_fields=["site_config", "updated_at"])
                tenant.site_config = raw
        if fresh is not None and keys:
            _drop_picks_in_structures(keys, refs=refs, pop_empty=True)
        for banner in imported:
            banner.delete()
    return len(imported)


def pick_state(request, choice: dict, place_capable: bool = False) -> dict:
    """Панель «Seitenaufbau»: выбранные баннеры (в порядке владельца), предложения из
    библиотеки (с поиском), настройки слайдера. Удалённая запись в выборе не показывается;
    выключенная или вне срока — помечается: на сайте её сейчас нет."""
    import logging

    from django.db import DatabaseError

    choice = choice if isinstance(choice, dict) else {}
    try:
        return _pick_state(request, choice, place_capable)
    except DatabaseError:
        # S8: схема без таблицы баннеров (миграция ещё не дошла) — панель без выбора,
        # а не ошибка 500 на всём экране «Seitenaufbau».
        logging.getLogger(__name__).exception("banner picker: library unavailable")
        return {
            "entries": [], "offers": [], "lookup": "", "full": False, "total": 0,
            "auto": True, "interval": "6", "intervals": [str(n) for n in range(4, 13)],
            "arrows": False, "place_capable": False, "from_page": False, "unavailable": True,
        }  # fmt: skip


def _pick_state(request, choice: dict, place_capable: bool) -> dict:
    from django.db.models import Q
    from django.utils import timezone

    from apps.core.models import Banner
    from apps.tenants import siteconfig

    pick = clean_pick(choice.get("pick"))
    lookup = (request.GET.get("lookup") or "").strip()[:80]
    today = timezone.localdate()
    found = {str(b.pk): b for b in Banner.objects.filter(pk__in=pick)}

    def row(banner):
        live = banner.is_active and not (
            (banner.starts and banner.starts > today) or (banner.ends and banner.ends < today)
        )
        return {
            "pk": str(banner.pk),
            "label": banner.title or banner.text[:60],
            "image": (banner.image or {}).get("url", ""),
            "live": live,
        }

    entries = [row(found[key]) for key in pick if key in found]
    full = len(entries) >= siteconfig.BANNER_PICK_MAX
    offers = []
    if not full:
        rows = Banner.objects.exclude(pk__in=pick)
        if lookup:
            rows = rows.filter(Q(title__icontains=lookup) | Q(text__icontains=lookup))
        offers = [row(b) for b in rows[:24]]
    return {
        "entries": entries,
        "offers": offers,
        "lookup": lookup,
        "full": full,
        "total": Banner.objects.count(),
        "auto": choice.get("auto") is not False,
        "interval": str(choice.get("interval") or 6),
        "intervals": [str(n) for n in range(4, 13)],
        "arrows": bool(choice.get("arrows")),
        # FB-32 S3: показ — «Ein Banner» (первый из выбранных) или «Slider»
        "single": bool(choice.get("single")),
        # S6: блок-место — «баннеры этой страницы» (только там, где у страницы есть объект)
        "place_capable": place_capable,
        "from_page": place_capable and bool(choice.get("from_page")),
    }


# ───────── FB-29.2c: «Wo zeigen» — баннер сам показывается на выбранных страницах ─────────

#: виды мест — страницы объектов (у них свои блоки и блок-место «Banner dieser Seite»)
OBJECT_PLACE_TYPES = ("category", "product", "service", "promotion", "stay", "event", "tour")
#: FB-33 23b (ответ №8 = A): + «Katalog» (листинг витрины целиком, `katalog:<код>`) и
#: «Seite» (своя опубликованная страница `ContentPage`, `seite:<slug>`)
SHOW_ON_TYPES = (*OBJECT_PLACE_TYPES, "katalog", "seite")
SHOW_ON_MAX = 50
#: FB-33 23b: листинги витрины для места «Katalog» — код места → (url-name, модуль).
#: Код стабилен (хранится в `Banner.show_on`); листинг есть, пока модуль активен (у туров —
#: и пока есть опубликованный тур: страница /touren/ — часть модуля «Veranstaltungen»).
LISTING_PLACES = {
    "products": ("storefront-products", "catalog"),
    "services": ("storefront-termin", "booking"),
    "stays": ("storefront-unterkunft", "stays"),
    "events": ("storefront-events", "events"),
    "tours": ("storefront-tours", "events"),
    "promos": ("storefront-aktionen", "promotions"),
}
#: виды, у которых цель — слаг (строкой), а не pk
_SLUG_KINDS = ("category", "seite")
_SEITE_SLUG = re.compile(r"^[-a-zA-Z0-9_]{1,80}\Z")


def place_key(kind: str, obj) -> str:
    """Ключ места показа страницы — то же значение, что у цели ссылки меню. У «Katalog» —
    код листинга строкой, у «Seite» — страница либо её слаг строкой (системные страницы)."""
    if kind not in SHOW_ON_TYPES or obj is None:
        return ""
    if isinstance(obj, str):
        target = obj if kind in (*_SLUG_KINDS, "katalog") else ""
    elif kind in _SLUG_KINDS:
        target = getattr(obj, "slug", "")
    else:
        target = getattr(obj, "pk", "")
    key = f"{kind}:{target}" if target else ""
    return key if _place_ok(key) else ""


def _place_ok(value) -> bool:
    if not isinstance(value, str) or len(value) > 120 or ":" not in value:
        return False
    kind, target = value.split(":", 1)
    if kind == "katalog":
        return target in LISTING_PLACES
    if kind == "seite":
        return bool(_SEITE_SLUG.match(target))
    return kind in SHOW_ON_TYPES and bool(target.strip())


def set_show_on(banner, *, keep, add, allowed=None) -> list[str]:
    """Записать места показа баннера. `keep` — отмеченные в форме из уже сохранённых
    (оставить можно только то, что было); `add` — новые, только из `allowed` (цели,
    которые сайт сейчас открывает). Порядок — как добавляли, без повторов, с потолком."""
    current = [v for v in (banner.show_on or []) if _place_ok(v)]
    kept = set(keep or [])
    out = [v for v in current if v in kept]
    wanted = [v for v in (add or []) if _place_ok(v) and v not in out]
    wanted = wanted[: max(0, SHOW_ON_MAX - len(out))]  # ревью R1: предел — до запроса
    if allowed is None:
        allowed = set(place_labels(wanted))  # R1: допустимо то, что есть на сайте
    for value in wanted:
        if value in allowed and value not in out:
            out.append(value)
    out = out[:SHOW_ON_MAX]
    if out != (banner.show_on or []):
        banner.show_on = out
        banner.save(update_fields=["show_on", "updated_at"])
    return out


#: FB-29 R1: сколько страниц одного вида предлагает поиск «Wo zeigen».
PLACE_SEARCH_LIMIT = 30
#: T3: сколько записей вида читает поиск ПОСЛЕ фильтра в базе (фильтр шире подписи:
#: совпадение в другом языке названия отсеивается уже в Python).
PLACE_SEARCH_READ = 200
#: Поля названия у видов мест (строка либо JSON по языкам).
_PLACE_NAME_FIELDS = ("name", "title", "name_i18n", "title_i18n")
#: Символы, которые JSON хранит экранированными (сравнение текста JSON их не найдёт).
_JSON_ESCAPED = re.compile(r'["\\]|[^\x20-\x7e\u00a0-\uffff]')


def _name_filter(base, query: str):
    """Записи, в названии которых (на любом языке) есть `query` — фильтр в базе."""
    from django.db.models import Q, TextField
    from django.db.models.functions import Cast

    cond, extra = Q(), {}
    for field in base.model._meta.get_fields():
        if field.name not in _PLACE_NAME_FIELDS or not getattr(field, "concrete", False):
            continue
        if field.get_internal_type() == "JSONField":
            extra[f"_{field.name}_text"] = Cast(field.name, TextField())
            cond |= Q(**{f"_{field.name}_text__icontains": query})
        else:
            cond |= Q(**{f"{field.name}__icontains": query})
    return base.annotate(**extra).filter(cond) if cond else base


def _place_sources() -> dict:
    """Вид места → (записи, которые сайт показывает, поле цели, подпись группы).
    «Katalog» — не записи, а листинги (`_listings`)."""
    from django.utils.translation import gettext_lazy as _

    from apps.booking.models import Service
    from apps.catalog.models import Category, Product
    from apps.core.models import ContentPage
    from apps.events.models import Event, Tour
    from apps.promotions.models import Promotion
    from apps.stays.models import StayUnit

    return {
        "category": (Category.objects.filter(is_active=True), "slug", _("Kategorien")),
        "product": (Product.objects.filter(is_active=True), "pk", _("Produkte")),
        "service": (Service.objects.filter(is_active=True), "pk", _("Leistungen")),
        # ревью R1: черновики и завершённые акции не предлагаются
        "promotion": (Promotion.objects.filter(status="active"), "pk", _("Aktionen")),
        "stay": (StayUnit.objects.filter(is_active=True), "pk", _("Zimmer")),
        "event": (
            Event.objects.filter(status=Event.STATUS_PUBLISHED),
            "pk",
            _("Veranstaltungen"),
        ),
        "tour": (Tour.objects.filter(is_published=True), "pk", _("Reisen")),
        # FB-33 23b: свои страницы (и системные «Über uns»/«Versand») — только опубликованные
        "seite": (ContentPage.objects.filter(is_published=True), "slug", _("Seite")),
    }


def _site_tenant(tenant=None):
    """Бизнес, чьи модули решают про листинги: явный либо тенант соединения (витрина и
    кабинет под django-tenants); вне бизнеса (public, заглушка) — нет."""
    from django.db import connection

    from apps.tenants.models import Tenant

    tenant = tenant if tenant is not None else getattr(connection, "tenant", None)
    return tenant if isinstance(tenant, Tenant) else None


def _listings(tenant=None) -> dict:
    """FB-33 23b: листинги витрины, которые сайт сейчас открывает: код → название
    («Sortiment», «Aktionen»…), по порядку `LISTING_PLACES`."""
    from django.utils.translation import gettext as _

    from apps.core import modules

    tenant = _site_tenant(tenant)
    if tenant is None:
        return {}
    out: dict = {}
    for code, (_url, key) in LISTING_PLACES.items():
        if not modules.is_module_active(tenant, key):
            continue
        if code == "tours":
            from apps.events.models import Tour

            if not Tour.objects.filter(is_published=True).exists():
                continue
            out[code] = _("Touren")
            continue
        spec = modules.get_module(key)
        out[code] = str(spec.storefront_label or spec.label_de)
    return out


def _listing_label(listings: dict, code: str) -> str:
    """Подпись места «Katalog»: один листинг на сайте — просто «Katalog»."""
    from django.utils.translation import gettext as _

    group = _("Katalog")
    return group if len(listings) == 1 else f"{group}: {listings[code]}"


def _place_label(obj) -> str:
    for attr in ("name_localized", "title_text", "title_localized", "name", "title"):
        value = getattr(obj, attr, None)
        if callable(value):
            try:
                value = value()
            except TypeError:  # метод с обязательным аргументом — берём следующее поле
                continue
        if isinstance(value, dict):
            value = value.get("de") or next(iter(value.values()), "")
        if value:
            return str(value)
    return str(obj)


def _targets(kind: str, values) -> list:
    """Цели вида в форме, пригодной для запроса (UUID либо слаг); мусор отбрасывается."""
    if kind in _SLUG_KINDS:
        return [v for v in values if v]
    out = []
    for value in values:
        try:
            out.append(uuid.UUID(str(value)))
        except (ValueError, TypeError):
            continue
    return out


def place_labels(values, strict: bool = False, tenant=None, listings=None) -> dict:
    """Ключ места → «Группа: название» для существующих страниц (по запросу на вид).
    `strict` (FB-33 M3-6): ошибка базы — исключение, а не «такой страницы нет».
    `tenant` (23b) — чьи модули решают про «Katalog» (по умолчанию тенант соединения);
    `listings` — уже прочитанные `_listings` (ревью 23b: окно читает их один раз)."""
    from django.db import DatabaseError

    by_kind: dict = {}
    for value in values or []:
        if _place_ok(value):
            kind, target = value.split(":", 1)
            by_kind.setdefault(kind, []).append(target)
    out: dict = {}
    sources = _place_sources()
    for kind, targets in by_kind.items():
        if kind == "katalog":
            try:
                found = _listings(tenant) if listings is None else listings
            except DatabaseError:
                logging.getLogger(__name__).exception("banner places: listings failed")
                if strict:
                    raise
                continue
            for code in targets:
                if code in found:
                    out[f"katalog:{code}"] = _listing_label(found, code)
            continue
        base, field, group = sources[kind]
        try:
            rows = base.filter(**{f"{field}__in": _targets(kind, targets)})
            for obj in rows:
                out[f"{kind}:{getattr(obj, field)}"] = f"{group}: {_place_label(obj)}"
        except DatabaseError:
            logging.getLogger(__name__).exception("banner places: labels failed for %s", kind)
            if strict:
                raise
    return out


def place_exists(value) -> bool:
    """Есть ли такая страница на сайте — проверка нового места по базе (а не по списку
    целей меню с его потолком)."""
    return _place_ok(value) and value in place_labels([value])


def _katalog_kind(tenant=None, listings=None) -> list[dict]:
    from django.db import DatabaseError
    from django.utils.translation import gettext as _

    try:
        listings = _listings(tenant) if listings is None else listings
    except DatabaseError:
        logging.getLogger(__name__).exception("banner places: listings failed")
        return []
    if not listings:
        return []
    kind = {"key": "katalog", "label": _("Katalog")}
    if len(listings) == 1:
        kind["only"] = f"katalog:{next(iter(listings))}"  # одна плитка, без второго шага
    return [kind]


def place_kinds(tenant=None, listings=None) -> list[dict]:
    """FB-30.7: шаг 1 «＋ Ort hinzufügen» — виды страниц, у которых есть что выбрать.
    23b: «Katalog» с одним листингом несёт `only` — ключ места (добавляется сразу)."""
    from django.db import DatabaseError

    out = []
    for kind, (base, _field, group) in _place_sources().items():
        if kind == "seite":
            out += _katalog_kind(tenant, listings)  # «Katalog» — перед своими страницами
        try:
            if not base.exists():
                continue
        except DatabaseError:  # модуль без таблиц в этой схеме — вида нет
            logging.getLogger(__name__).exception("banner places: kind %s failed", kind)
            continue
        out.append({"key": kind, "label": str(group)})
    return out


def _katalog_group(query: str, skip: set, tenant=None, listings=None) -> list[dict]:
    from django.db import DatabaseError
    from django.utils.translation import gettext as _

    try:
        listings = _listings(tenant) if listings is None else listings
    except DatabaseError:
        logging.getLogger(__name__).exception("banner places: listings failed")
        return []
    group = _("Katalog")
    items = [
        {"value": f"katalog:{code}", "label": group if len(listings) == 1 else name}
        for code, name in listings.items()
        if f"katalog:{code}" not in skip
        and (not query or query in name.lower() or query in group.lower())
    ]
    return [{"label": group, "items": items}] if items else []


def place_search(
    query: str = "", exclude=(), kind: str = "", tenant=None, listings=None
) -> list[dict]:
    """Страницы для «Seite hinzufügen»: [{label, items: [{value, label}]}]. С запросом —
    поиск по названию во всех записях вида; без запроса — начало списка. `kind` —
    только этот вид (FB-30.7: сначала выбирают вид страницы)."""
    from django.db import DatabaseError

    query = (query or "").strip()[:80].lower()
    skip = set(exclude or ())
    groups = []
    for name, (base, field, group) in _place_sources().items():
        if name == "seite" and kind in ("", "katalog"):
            groups += _katalog_group(query, skip, tenant, listings)  # «Katalog» — первым
        if kind and name != kind:
            continue
        items = []
        try:
            rows = base.order_by("pk")
            # T3: фильтр по названию — в базе; точная сверка подписи (язык кабинета) —
            # ниже в Python. Кавычка и обратная черта в JSON экранированы: такой запрос
            # в базе не сравнить — читаем вид с потолком, как раньше.
            # Короткий запрос («de», «en») совпал бы с ключами языков у каждой записи.
            if len(query) >= 3 and not _JSON_ESCAPED.search(query):
                rows = _name_filter(rows, query)[:PLACE_SEARCH_READ]
            elif query:
                rows = rows[:2000]
            else:
                rows = rows[: PLACE_SEARCH_LIMIT * 2]
            for obj in rows:
                value = f"{name}:{getattr(obj, field)}"
                label = _place_label(obj)
                if value in skip or (query and query not in label.lower()):
                    continue
                items.append({"value": value, "label": label})
                if len(items) >= PLACE_SEARCH_LIMIT:
                    break
        except DatabaseError:
            logging.getLogger(__name__).exception("banner places: search failed for %s", name)
        if items:
            groups.append({"label": str(group), "items": items})
    return groups


def show_on_rows(tenant, banner) -> list[dict]:
    """Сохранённые места с названиями (место, которого сайт сейчас не открывает, —
    с пометкой: запись выключена или удалена)."""
    values = [v for v in (banner.show_on or []) if _place_ok(v)]
    labels = place_labels(values, tenant=tenant)
    return [{"value": v, "label": labels.get(v, ""), "missing": v not in labels} for v in values]


def rename_place(old: str, new: str) -> int:
    """Адрес страницы сменился (категория, своя страница) — место переезжает; пустой `new` —
    убрать. Строки баннеров — под блокировкой (ревью 23b: параллельная правка «Wo zeigen»
    не теряется); вызывающий держит блокировку тенанта раньше (порядок: Tenant → Banner)."""
    from django.db import transaction

    from apps.core.models import Banner

    changed = 0
    with transaction.atomic():
        rows = Banner.objects.select_for_update().filter(show_on__contains=[old]).order_by("pk")
        for banner in rows:
            places = [new if v == old else v for v in banner.show_on]
            banner.show_on = [v for i, v in enumerate(places) if v and v not in places[:i]]
            banner.save(update_fields=["show_on", "updated_at"])
            changed += 1
    return changed


def picks_for_place(key: str) -> list[str]:
    """Баннеры места показа по порядку библиотеки (отбор по сроку и «включён» делает
    `resolve`). Ошибка базы (нет таблицы до миграции) — пусто: страница важнее баннера."""
    import logging

    from django.db import DatabaseError

    from apps.core.models import Banner

    if not key:
        return []
    try:
        rows = Banner.objects.filter(show_on__contains=[key], is_active=True)
        return [
            str(pk)
            for pk in rows.order_by("sort_order", "created_at").values_list("pk", flat=True)[
                :MAX_SLIDES
            ]
        ]
    except DatabaseError:
        logging.getLogger(__name__).exception("banner places: lookup failed for %s", key)
        return []


def page_place_key(context) -> str:
    """Ключ места показа текущей страницы витрины — по объекту в контексте шаблона."""
    for kind, name in (
        ("product", "product"),
        ("service", "service"),
        ("promotion", "promotion"),
        ("stay", "unit"),
        ("event", "event"),
        ("tour", "tour"),
        ("category", "current_category"),
    ):
        obj = context.get(name)
        if obj is not None and getattr(obj, "pk", None):
            return place_key(kind, obj)
    return ""


def place_block_present(rows) -> bool:
    """Стоит ли в этих строках страницы включённый блок «Banner» с источником «баннеры этой
    страницы» — тогда место баннеров задаёт он, а место по умолчанию молчит. FB-33 M6b1b
    (А-9): получает строки (эффективной страницы или старых хостов), а не имена хостов."""
    for block in rows or ():
        if (
            isinstance(block, dict)
            and block.get("key") == "banner"
            and block.get("enabled", True)
            and isinstance(block.get("data"), dict)
            and block["data"].get("from_page")
        ):
            return True
    return False
