"""FB-33 M4: адреса окна блока «Seitenaufbau» — для ⚙ Студии и ссылок в кабинете.

Окно блока открывается адресом экрана `?seite=<код>&block=<строка>[&tab=]` (M3-0…M3-2;
токен открытия `wopen` адрес не несёт — экран выдаёт новый). Студия знает только путь
канвы и ключ секции на ней (`data-sf-section`): `studio_settings_url` переводит их в адрес
окна. Всё, что уходит в адрес, — либо из белого списка, либо прошло `urlencode`; адрес
всегда внутри экрана «Seitenaufbau». Ничего не пишет (черновик только читается).
"""

from __future__ import annotations

import logging
import re
import uuid
from urllib.parse import urlencode, urlsplit

from django.contrib import messages
from django.urls import reverse
from django.utils.translation import gettext as _

logger = logging.getLogger(__name__)

#: ключ секции канвы: id C-блока, ключ секции/раздела, `pbhost:<хост>` (как `open_block` Студии)
REF_RE = re.compile(r"[A-Za-z0-9_:-]{1,40}")
#: обёртка области своих блоков страницы на канве (`data-sf-section="pbhost:<хост>"`)
PB_HOST_PREFIX = "pbhost:"
#: суффикс хостов деталей: раздел детали на канве — `<страница>_<раздел>` (`service_faq`)
DETAIL_SUFFIX = "_detail"
#: M6c1: объектов с одним адресом (`slug` товара не уникален), среди которых ищется путь
SLUG_CANDIDATES = 20


def schema_url() -> str:
    return reverse("site-schema")


def page_url(code: str, von: str = "") -> str:
    """Схема страницы без выбранного блока. `von` (E1) —
    путь страницы витрины, с которой пришли; экран сверяет его сам (`site_schema_views`)."""
    query = {"seite": code}
    if von:
        query["von"] = von
    return f"{schema_url()}?{urlencode(query)}"


def block_window_url(code: str, ref: str, tab: str = "", von: str = "") -> str:
    """Адрес окна строки `ref` страницы `code` (по образцу `site_schema.form_window_url`);
    вкладка — только из белого списка окна; `von` — как у `page_url`."""
    from apps.core import block_window

    query = {"seite": code, "block": ref}
    if tab in block_window.TAB_KEYS:
        query["tab"] = tab
    if von:
        query["von"] = von
    return f"{schema_url()}?{urlencode(query)}#schema-panel"


def _von(tenant, code: str, path: str) -> str:
    """E1: путь канвы для адреса окна — только когда он не образец строки `code` (первый
    объект типа; у своей строки объекта — он сам): без `von` адрес прежний (замки M4)."""
    from apps.core import site_schema

    if not path or site_schema.is_object_code(code):
        return ""
    try:
        pt, _host_key, _home = site_schema.resolve(tenant, code)
    except site_schema.SchemaError:
        return ""
    return "" if site_schema._preview_url(pt) == path else path


def clean_ref(raw) -> str:
    """Ключ секции из запроса — только безопасные символы ("" — мусор)."""
    if not isinstance(raw, str) or not REF_RE.fullmatch(raw):
        return ""
    return raw


def _host(tenant, code: str) -> str:
    from apps.core import site_schema

    try:
        _pt, host, _home = site_schema.resolve(tenant, code)
    except site_schema.SchemaError:
        return ""
    return host


def _refs(request, code: str, host: str) -> set[str]:
    """Строки схемы страницы — с черновиком «Seitenaufbau» (как их видит окно)."""
    from apps.core import aufbau_draft, site_schema
    from apps.tenants import siteconfig

    saved = siteconfig.normalize(request.tenant.site_config)
    draft = aufbau_draft.get(request, code)
    config = aufbau_draft.overlay(saved, draft) if draft else saved
    blocks = site_schema.blocks_for(
        config, code, host=host or None, summaries=False, tenant=request.tenant
    )
    refs = {b["ref"] for b in blocks}
    # FB-33 M5b-1: строка «Einstellungen der Seite» — там же, где её показывает экран
    if site_schema.page_row_ref(request.tenant, code, blocks) == site_schema.PAGE_REF:
        refs.add(site_schema.PAGE_REF)
    return refs


def _type_code(code: str) -> str:
    return code.split("@", 1)[0]


def _block_of(request, code: str, host: str, ref: str) -> str:
    """Строка схемы для ключа секции канвы ("" — такой строки нет)."""
    from apps.core import detail_parts, site_schema

    refs = _refs(request, code, host)
    if ref in refs:  # точное совпадение раньше снятия префикса: строка `service_x` ≠ раздел `x`
        return ref
    alias = site_schema.page_ref(ref)  # FB-33 M5b-2: старая ссылка «Seitentitel» → ★-строка
    if alias != ref and alias in refs:
        return alias
    base = detail_parts.shared_host(host or "")
    if base.endswith(DETAIL_SUFFIX):  # раздел детали: `service_faq` → `faq`
        prefix = base[: -len(DETAIL_SUFFIX)] + "_"
        if ref.startswith(prefix) and ref[len(prefix) :] in refs:
            return ref[len(prefix) :]
    return ""


def _is_page_key(code: str, host: str, ref: str) -> bool:
    """Ключ самой страницы канвы: обёртка списка/детали или область своих блоков."""
    from apps.core import detail_parts

    key = ref.removeprefix(PB_HOST_PREFIX)
    return key in {host, detail_parts.shared_host(host or ""), _type_code(code)} - {""}


def whole_page_refs() -> frozenset[str]:
    """Строки самой страницы — ключи из их единых мест: ★ основной список, «Einstellungen der
    Seite», «Seitentitel», «Kaufen»."""
    from apps.core import detail_parts, page_title, site_schema
    from apps.tenants import siteconfig

    return frozenset(
        {
            siteconfig.MAIN_LIST_KEY,
            site_schema.PAGE_REF,
            page_title.TITLE_REF,
            detail_parts.KAUF_REF,
        }
    )


def whole_page(ref: str) -> bool:
    """Строка самой страницы: у неё нет своего места на витрине — превью окна показывает
    страницу целиком."""
    return ref in whole_page_refs()


def canvas_key(request, code: str, ref: str, host: str | None = None) -> str:
    """FB-33 M3-7: ключ секции витрины (`data-sf-section`) для строки `ref` страницы `code` —
    обратная к `_block_of` (якорь «Vorschau» окна). Строка самой страницы — обёртка страницы
    (ключ хоста; "" — у главной её нет); раздел детали — `<страница>_<раздел>`
    (`service_faq`); C-блок и секция — свой id/ключ. "" — начало страницы. `host` — уже
    известный хост страницы (иначе — `site_schema.resolve`). Ничего не пишет."""
    from apps.core import detail_parts

    ref = clean_ref(ref)
    if not ref:
        return ""
    if host is None:
        host = _host(request.tenant, code)
    base = detail_parts.shared_host(host or "")
    if whole_page(ref):
        return clean_ref(base)
    if base.endswith(DETAIL_SUFFIX) and ref in detail_parts.section_keys(base):
        return clean_ref(base[: -len(DETAIL_SUFFIX)] + "_" + ref)
    return ref


def _own_object(code: str, path: str, user=None):
    """(вид, объект) страницы `code` / пути `path` или (вид, None): `code` — код страницы
    объекта, категории, группы (`<kind>@<хост>`) либо общий код типа, тогда объект — из пути
    (скрытый от посетителя — только у `user` с правом просмотра вида, как `_own_code`)."""
    from apps.core import object_structure, site_schema

    if "@" in code:
        r = object_structure.ref_for_code(code)
        if r is None:
            return "", None
        if r.kind == "promo_group":
            return r.kind, object_structure.group_page(r.key)
        model = object_structure.model_of(r.kind)
        return r.kind, model.objects.filter(pk=r.key).first()
    clean = (urlsplit(path).path or "/").rstrip("/") + "/"  # SR-L2: без query и с «/»
    key = _path_key(clean)
    if not key:
        return "", None
    for kind in object_structure.KINDS:
        if kind == "promo_group" or site_schema.OBJECT_PAGE_TYPES.get(kind, kind) != code:
            continue
        obj = _object_by_key(object_structure.model_of(kind), key, clean)
        if obj is None:
            continue
        if not site_schema._object_live(obj) and not object_structure.may_view(user, kind):
            continue  # ревью S1 (sec): скрытый объект — только с правом вида (как `_own_code`)
        return kind, obj
    return "", None


def _path_key(clean_path: str) -> str:
    """pk или адрес объекта из пути витрины (SEO-адрес товара — `pslug`); "" — без объекта."""
    from django.urls import Resolver404
    from django.urls import resolve as resolve_url

    try:
        kwargs = resolve_url(clean_path, urlconf="config.urls_tenant").kwargs
    except (Resolver404, ValueError):
        return ""
    return str(kwargs.get("pk") or kwargs.get("pslug") or kwargs.get("slug") or "")


def _same_path(a: str, b: str) -> bool:
    """Пути витрины равны без query, якоря и конечного слэша (SR-L2)."""

    def norm(p):
        return (urlsplit(p or "").path or "/").rstrip("/") + "/"

    return norm(a) == norm(b)


def _object_by_key(model, key: str, clean_path: str):
    """Объект пути витрины: по pk (uuid) или по адресу; по адресу — только тот, чей адрес
    страницы совпадает с путём, даже если кандидат один (DR-L5: событие и тур с одним
    `slug`, товар — адрес не уникален)."""
    try:
        return model.objects.filter(pk=uuid.UUID(key)).first()
    except ValueError:
        pass
    if not any(f.name == "slug" for f in model._meta.fields):
        return None
    found = model.objects.filter(slug=key)[:SLUG_CANDIDATES]
    return next(
        (o for o in found if _same_path(getattr(o, "get_absolute_url", str)(), clean_path)),
        None,
    )


def own_structure_code(code: str, path: str = "", user=None) -> str:
    """FB-33 M6c1 (решение 19): код страницы со своей структурой ("" — страница наследует
    общую, «не тронута» или это не страница объекта, категории, группы). `user` — для
    скрытого объекта пути (право просмотра вида)."""
    from apps.core import object_structure

    if not code:
        return ""
    kind, obj = _own_object(code, path, user)
    if obj is None or object_structure.state_of(obj) != object_structure.STATE_OWN:
        return ""
    return object_structure.code_of(object_structure.ref(kind, obj), obj)


def studio_settings_url(request, path: str, ref: str = "", tab: str = "") -> str:
    """⚙ Студии: адрес окна блока `ref` страницы канвы `path`. Без `ref` — схема страницы;
    ключ самой страницы — её настройки (`site_schema.settings_url`); строка общих блоков
    типа у страницы объекта — окно на общей схеме; иначе — страница без блока и подсказка."""
    from apps.core import site_schema

    tenant = request.tenant
    user = getattr(request, "user", None)
    code = site_schema.code_for_path(tenant, path, user)
    ref = clean_ref(ref)
    if not code:
        if ref:
            messages.info(request, _("Diesen Block finden Sie im Seitenaufbau nicht."))
        return schema_url()
    try:
        own = own_structure_code(code, path, user)
    except Exception:  # noqa: BLE001 — ⚙ не должна ронять переход: прежний путь
        logger.warning("window link: own structure of %s not resolved", code, exc_info=True)
        own = ""
    if own:
        # FB-33 M6c1 (решение 19): у страницы со своей структурой ⚙ ведёт в «Seitenaufbau»
        # ЭТОЙ страницы — не на общую схему типа и не в настройки типа
        block = ""
        if ref:
            try:
                block = _block_of(request, own, _host(tenant, own), ref)
            except Exception:  # noqa: BLE001 — нет строки: схема страницы
                logger.warning("window link: block %r of %s not resolved", ref, own, exc_info=True)
        return block_window_url(own, block, tab) if block else page_url(own)
    von = _von(tenant, code, path)
    if not ref:
        return page_url(code, von)
    host = _host(tenant, code)
    try:
        block = _block_of(request, code, host, ref)
        if block and site_schema.is_title_alias(ref) and block == site_schema.PAGE_REF:
            # FB-33 M5b-2 (A-M5): старый ⚙ «Seitentitel» — окно ★-строки, вкладка «Seite»
            return block_window_url(code, block, "seite", von)
        if block:
            return block_window_url(code, block, tab, von)
        if _is_page_key(code, host, ref):
            # 23s (S14-E1-L6): окно «Seite» правит настройки ТИПА, но канва «Vorschau»
            # и «Auf der Seite bearbeiten» — та страница, с которой пришли (`von`)
            return site_schema.settings_url(_type_code(code), von=von)
        if site_schema.is_object_code(code):
            # T2: общий блок типа на странице объекта правится на общей схеме типа
            shared = site_schema.OBJECT_PAGE_TYPES.get(_type_code(code), _type_code(code))
            block = _block_of(request, shared, _host(tenant, shared), ref)
            if block:
                # §9 №1: общая схема типа — с путём объекта (экран сверяет его тип)
                return block_window_url(shared, block, tab, _von(tenant, shared, path))
    except Exception:  # noqa: BLE001 — ⚙ не должна ронять переход: экран страницы
        logger.warning("window link: block %r of %s not resolved", ref, code, exc_info=True)
    messages.info(request, _("Diesen Block finden Sie im Seitenaufbau nicht."))
    return page_url(code, von)
