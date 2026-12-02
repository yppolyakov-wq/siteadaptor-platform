"""M21.6: свои страницы сайта — витрина ``/seite/<slug>/`` и кабинет «Website › Seiten».

Права кабинета — ``view_perms`` (чтение W, запись WE), правила — ``content_pages``.
"""

from types import SimpleNamespace

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.http import Http404, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.cache import patch_cache_control
from django.utils.translation import gettext as _
from django.views.decorators.http import require_POST

from apps.core import content_pages, page_starters
from apps.core.models import ContentPage
from apps.core.richtext import sanitize_page
from apps.core.view_perms import perm_required


def _can_preview(request) -> bool:
    """Черновик видит тот, кто может открыть «Website › Seiten» (ревью: не любой
    сотрудник кабинета)."""
    from apps.core import view_perms
    from apps.core.roles import has_cabinet_access

    user = getattr(request, "user", None)
    if not (user and user.is_authenticated and has_cabinet_access(user)):
        return False
    return view_perms.allowed(user, "content-pages", "GET")


def _text_flow(config, host: str) -> dict:
    """Поток своей страницы (`page_flow`, `tail_part`): строки хоста и разделы в порядке
    `page_detail.order` (решение 14; у своей копии — её `sections.order`, его кладёт
    `detail_parts.page_config`). Своих блоков нет — прежняя разметка."""
    from apps.core import detail_parts
    from apps.tenants import siteconfig

    if not ((config or {}).get("page_blocks") or {}).get(host):
        return {"page_flow": [], "tail_part": "after"}
    norm = siteconfig.normalize(config)
    rows = siteconfig.page_rows(norm, host)
    module = detail_parts.module_of(host)
    order = detail_parts.locked_in_place(detail_parts.full_order(norm, module), host)
    hidden = siteconfig.detail_section_hidden(norm, module)
    shown = [k for k in order if k not in hidden]
    return {
        "page_flow": detail_parts.flow(rows, host, shown, all_order=order),
        "tail_part": detail_parts.tail_part(rows, host, order),
    }


def _reads_old_host(raw, host: str, own_page) -> bool:
    """Страница рисует блоки старого хоста `seite:<slug>`: системный слаг (`own_page` None) или
    «не тронута» (`{}`) со своими блоками там (перенос — M6g1). Иначе — путь своей структуры
    (общий хост «Textseite» или копия). Одно правило для витрины и вкладки «Blöcke» (В7)."""
    from apps.core import object_structure

    if own_page is None:
        return True
    legacy_own = own_page.state == object_structure.STATE_LEGACY
    return bool(legacy_own and ((raw or {}).get("page_blocks") or {}).get(host))


def _text_blocks(request, raw, page, own_page) -> dict:
    """FB-33 стопка 19 M6e1: блоки своей страницы по её эффективной странице `own_page`.

    Наследует (и «не тронута» без своих блоков) — общий хост «Textseite»; своя копия — её
    строки под тем же хостом (`detail_parts.page_config`); «не тронута» со своими блоками
    (`page_blocks["seite:<slug>"]`) — эти блоки, как раньше (перенос — M6g1). Системный слаг
    («Über uns», «Versand» при заказах, `own_page` None) — не объект: старый хост `seite:<slug>`."""
    from apps.core import detail_parts

    host = f"{detail_parts.PAGE_PREFIX}{page.slug}"
    if _reads_old_host(raw, host, own_page):
        return {"pb_host": host, "pb_shared": False, **_text_flow(raw, host)}
    config = detail_parts.request_page_config(request, raw, own_page)
    return {
        "own_page": own_page,
        "pb_host": own_page.shared_host,
        "pb_shared": True,
        **_text_flow(config, own_page.shared_host),
    }


def storefront_page(request, slug):
    page = ContentPage.objects.filter(slug=slug).first()
    if page is None or (not page.is_published and not _can_preview(request)):
        raise Http404
    target = content_pages.system_url(page.slug, getattr(request, "tenant", None))
    if target and page.is_published:
        return redirect(target, permanent=True)
    from apps.core import detail_parts, object_structure, page_settings

    raw = page_settings.raw_config(request)
    own_page = None
    drafted = False
    if object_structure.text_host(page.slug, getattr(request, "tenant", None)):
        own_page = detail_parts.object_page(request, raw, "text", page)
        drafted = detail_parts.draft_applies(request, "text", page)
    response = render(
        request,
        "storefront/content_page.html",
        {
            "page": page,
            "page_title": page.title_localized(),
            "page_body": sanitize_page(page.body_localized()),
            "is_draft": not page.is_published,
            # SEO — по адресу страницы, не по общему хосту блоков
            "seo_host": f"seite:{page.slug}",
            # FB-32 S6a: свои блоки над текстом; пусто — прежняя разметка
            **_text_blocks(request, raw, page, own_page),
        },
    )
    if not page.is_published:
        response["Cache-Control"] = "private, no-store"  # черновик не кэшируется
    elif drafted:
        # E7 (ревью M6e1): превью черновика копии опубликованной страницы — не в кэш
        patch_cache_control(response, private=True, no_store=True)
    return response


def storefront_page_legacy(request, slug):
    """M21.11: старый адрес /seite/<slug>/ — 301 на короткий /<slug>/ (ссылки из писем,
    поисковиков и меню не ломаются). Короткий занят системной страницей — отдаём
    страницу здесь же."""
    # Ревью безопасности: редирект только у опубликованной — иначе 301/404 выдавал бы,
    # какие черновики существуют. Черновик команде показывает storefront_page ниже.
    published = ContentPage.objects.filter(slug=slug, is_published=True).exists()
    if content_pages.short_url_free(slug) and published:
        target = reverse("storefront-content-page", args=[slug])
        query = request.META.get("QUERY_STRING", "")
        return redirect(f"{target}?{query}" if query else target, permanent=True)
    return storefront_page(request, slug)


# --- кабинет ------------------------------------------------------------------------


@login_required
def pages_list(request):
    """M21.11: ОДИН список всех текстовых страниц сайта — системные (Über uns, Versand),
    правовые и свои вперемешку, без групп (решение владельца)."""
    return render(
        request,
        "tenant/content_pages.html",
        {
            "rows": content_pages.all_rows(getattr(request, "tenant", None)),
            "starters": page_starters.STARTERS,
            "nav": "content-pages",
        },
    )


#: FB-27 «Seiten»: вкладки страницы (`?tab=`); «text» — по умолчанию.
PAGE_TABS = ("bloecke", "suche")


def _blocks_tab(request, slug: str, page=None) -> dict:
    """Вкладка «Blöcke»: блоки страницы из «Seitenaufbau» (с его черновиком). Правки идут
    теми же операциями на тот же экран — второго писателя нет. `page` — страница формы
    (`_form`; у системной без записи в БД — None)."""
    from urllib.parse import urlencode

    from apps.core import aufbau_draft, site_schema
    from apps.tenants import siteconfig

    tenant = getattr(request, "tenant", None)
    host, code = content_pages.schema_ref(slug, tenant)
    saved = siteconfig.normalize(getattr(tenant, "site_config", None) or {})
    draft = aufbau_draft.get(request, code)
    config = aufbau_draft.overlay(saved, draft) if draft else saved
    if not draft and aufbau_draft.is_own_code(code):
        # M6e1 (план §9 В7): без черновика — та же страница, что на витрине
        # (`storefront_page`): наследующая — общий хост «Textseite», «не тронутая» со своими
        # блоками — старый `seite:<slug>`, своя копия — её строки. Черновик строк экрана
        # отдаёт `blocks_for` по коду (тот же источник, что у «Seitenaufbau»)
        config, host = _own_tab_source(request, saved, page, host, config)
    query = {"preview": "1", "aufbau": code} if draft else {"preview": "1", "stand": "saved"}
    from apps.core import view_perms

    return {
        # Кнопки — только тому, кто вправе МЕНЯТЬ структуру (право просмотра «Seitenaufbau»
        # кнопок не даёт: нажатие получило бы отказ).
        "schema_can_edit": view_perms.allowed(request.user, "site-schema", "POST"),
        "schema_code": code,
        "schema_blocks": site_schema.blocks_for(config, code, host=host, tenant=tenant),
        "schema_draft": aufbau_draft.info(request, saved, code) if draft else None,
        "schema_url": f"{reverse('site-schema')}?{urlencode({'seite': code})}",
        "schema_preview_query": urlencode(query),
    }


def _own_tab_source(request, saved, page, host: str, config) -> tuple:
    """(конфиг, хост) строк вкладки «Blöcke» страницы своей структуры без черновика —
    `detail_parts.object_page` (как витрина): наследующая — общий хост «Textseite», своя
    копия — её строки под тем же хостом (`request_page_config`, те же id блоков, с которых
    начнётся черновик); старый путь — (`config`, `host`) как есть. `page` — страница формы
    (E11: без второго чтения по слагу); системная без записи в БД (None) — старый путь."""
    from apps.core import detail_parts, object_structure

    tenant = getattr(request, "tenant", None)
    if page is None or page._state.adding or not object_structure.text_host(page.slug, tenant):
        return config, host
    own_page = detail_parts.object_page(request, saved, "text", page)
    if _reads_old_host(saved, host, own_page):
        return config, host
    # E9: копию по коду (`aufbau_draft.own_saved`) экран читает только у хостов
    # `is_structure_host`, а `seite:<slug>` не из них — строки копии берём здесь, как витрина
    return detail_parts.request_page_config(request, saved, own_page), own_page.shared_host


def _page_row(request, page) -> dict:
    """FB-33 M6f1: данные строки «Seite im Shop» формы страницы (`object_structure.page_row`)."""
    from apps.core import object_structure

    if page._state.adding or not object_structure.text_host(
        page.slug, getattr(request, "tenant", None)
    ):
        return {}
    return object_structure.page_row(request, "text", page)


def _form(request, page, *, created: bool):
    """Форма страницы. Системная (Über uns/Versand) — с закреплённым адресом."""
    # UUID-pk есть и у несохранённой страницы — признак записи в БД только _state.
    saved_slug = "" if page._state.adding else page.slug
    # до разбора POST: при ошибке форма показывает набранный слаг, а строка — сохранённую страницу;
    # строка — только на вкладке «Text» (ревью M6f1 LOW-2: вкладка — то же правило, что ниже)
    page_row = _page_row(request, page) if request.GET.get("tab", "") not in PAGE_TABS else {}
    # Форма вкладки «Suchmaschinen» шлёт только свои поля — текст страницы она не трогает.
    if request.method == "POST" and request.POST.get("seo_present") != "1":
        try:
            content_pages.save_page(
                page,
                title=request.POST.get("title", ""),
                slug=request.POST.get("slug", ""),
                body=request.POST.get("body", ""),
                is_published=request.POST.get("is_published") == "1",
                # M21.9: галочка есть только у «Versand» — без сентинела поле не трогаем.
                show_shipping_methods=(request.POST.get("show_shipping_methods") == "1")
                if request.POST.get("shipping_present")
                else None,
            )
        except content_pages.PageError as exc:
            messages.error(request, str(exc))
            # Ввод не теряем: форма показывает то, что набрал владелец.
            page.title = request.POST.get("title", "")[:200]
            if page.slug not in content_pages.SYSTEM_PAGES:  # адрес системной закреплён
                page.slug = request.POST.get("slug", "")[: content_pages.SLUG_MAX]
            page.body = sanitize_page(request.POST.get("body", ""))
        else:
            messages.success(request, _("Seite angelegt.") if created else _("Seite gespeichert."))
            return redirect("content-page-edit", pk=page.pk)
    # FB-27 «Seiten»: вкладки страницы — Text · Blöcke · Suchmaschinen. У новой своей
    # страницы адреса ещё нет — только Text; неизвестная вкладка — тоже Text.
    schema_slug = saved_slug or (page.slug if page.slug in content_pages.SYSTEM_PAGES else "")
    tab = request.GET.get("tab", "")
    tab = tab if schema_slug and tab in PAGE_TABS else "text"
    extra = _blocks_tab(request, schema_slug, page) if tab == "bloecke" else {}
    if tab == "suche":
        tenant = getattr(request, "tenant", None)
        host = content_pages.schema_ref(schema_slug, tenant)[0]
        if request.method == "POST" and request.POST.get("seo_present") == "1":
            # стопка 16 T1b: здесь — только немецкое; переводы правятся в окне «Seitenaufbau»,
            # изменённое немецкое поле снимает их (`put_page_seo`) — об этом сообщение
            dropped: list = []
            try:
                content_pages.save_page_seo(
                    tenant,
                    host,
                    {
                        "title": request.POST.get("seo_title", ""),
                        "description": request.POST.get("seo_description", ""),
                        "noindex": request.POST.get("seo_noindex") == "1",
                    },
                    dropped=dropped,
                )
            except content_pages.PageError as exc:
                messages.error(request, str(exc))
            else:
                messages.success(request, _("Gespeichert."))
                if dropped:
                    from apps.core import block_i18n

                    messages.info(request, block_i18n.dropped_note(dropped))
            return redirect(f"{request.path}?tab=suche")
        from apps.core.richtext import to_plain
        from apps.tenants import siteconfig

        extra = {
            "seo": content_pages.page_seo(tenant, host),
            "seo_title_max": siteconfig.SEO_PAGE_TITLE_MAX,
            "seo_description_max": siteconfig.SEO_PAGE_DESCRIPTION_MAX,
            # что поисковик покажет, пока свои поля пусты
            "seo_auto_title": f"{page.title} — {getattr(tenant, 'name', '') or 'Shop'}",
            "seo_auto_description": " ".join(to_plain(page.body or "").split())[:155],
        }
    return render(
        request,
        "tenant/content_page_form.html",
        {
            **extra,
            "tab": tab,
            "has_tabs": bool(schema_slug),
            "page": page,
            # FB-33 M6f1: строка «Seite im Shop» — у сохранённой своей страницы (у новой и у
            # системной «Über uns»/«Versand» страницы вида `text` нет — хост типа, не объект)
            "page_row": page_row,
            "created": created,
            "page_url": content_pages.page_url(
                SimpleNamespace(slug=saved_slug), getattr(request, "tenant", None)
            )
            if saved_slug
            else "",
            "is_saved": bool(saved_slug),
            "saved_slug": saved_slug,
            "system_label": content_pages.SYSTEM_LABELS.get(saved_slug or page.slug, ""),
            "is_system": (saved_slug or page.slug) in content_pages.SYSTEM_PAGES,
            # FB-27 «Seiten»: удаление — отдельным шагом с вопросом (решение владельца:
            # «Entfernen — с подтверждением»); GET ничего не пишет.
            "confirm_delete": bool(saved_slug) and request.GET.get("loeschen") == "1",
            "nav": "content-pages",
        },
    )


@login_required
@perm_required("seiten.edit")
def page_new(request):
    """M21.11 P4: «＋ Neue Seite» — пустая или заготовка (`?vorlage=`). GET ничего не
    пишет: заготовка только заполняет форму, страница появится по «Speichern»."""
    page = ContentPage(is_published=True)
    if request.method == "GET":
        page.title, page.body = page_starters.build(
            request.GET.get("vorlage", ""), getattr(request, "tenant", None)
        )
    return _form(request, page, created=True)


@login_required
@perm_required("seiten.edit")
def page_system(request, slug):
    """M21.10: «Bearbeiten» системной страницы (Über uns, Versand). Есть своя страница —
    открываем её; нет — форма с несохранённой заготовкой: GET ничего не пишет
    (security-review), страница появляется только по «Speichern» (POST + CSRF)."""
    tenant = getattr(request, "tenant", None)
    if not content_pages.system_available(slug, tenant):
        raise Http404
    page = ContentPage.objects.filter(slug=slug).first()
    if page is not None:
        return redirect("content-page-edit", pk=page.pk)
    return _form(request, content_pages.initial_system_page(slug, tenant), created=True)


@login_required
@perm_required("seiten.edit")
def page_edit(request, pk):
    page = get_object_or_404(ContentPage, pk=pk)
    return _form(request, page, created=False)


@login_required
@perm_required("seiten.edit")
@require_POST
def page_delete(request, pk):
    page = ContentPage.objects.filter(pk=pk).first()
    if page is not None:
        refs = content_pages.menu_references(page.slug, getattr(request, "tenant", None))
        slug = page.slug
        page.delete()
        content_pages.move_page_blocks(slug, None)
        messages.success(request, _("Seite gelöscht."))
        if refs:
            messages.warning(
                request,
                _(
                    "Der Menüpunkt zu dieser Seite wird nicht mehr angezeigt — bitte im Menü entfernen."
                ),
            )
    return redirect("content-pages")


@login_required
@perm_required("seiten.edit")
def page_media_list(request):
    """M21.11 P5: «🗂 Aus der Mediathek» — уже загруженные картинки бизнеса (JSON).

    Только чтение; только адреса нашей папки медиа (санитайзер страниц иных не
    пропустит). Подпись — описание картинки на языке бизнеса, если оно есть."""
    from django.conf import settings

    from apps.core import media_registry
    from apps.core.models import MediaAsset

    if not MediaAsset.objects.exists():
        media_registry.backfill(getattr(request, "tenant", None))
    media = (getattr(settings, "MEDIA_URL", "") or "/media/").strip()
    items = []
    assets = MediaAsset.objects.filter(mime_type__startswith="image/").order_by("-created_at")
    for a in assets[:120]:
        url = a.url or ""
        if not url.startswith(media) or media in ("", "/"):
            continue
        alt = a.alt.get("de", "") if isinstance(a.alt, dict) else ""
        items.append({"url": url, "alt": str(alt)[:300]})
        if len(items) >= 60:
            break
    return JsonResponse({"items": items})


@login_required
@perm_required("seiten.edit")
@require_POST
def page_image_upload(request):
    """M21.8 B4: «🖼 Bild» в редакторе своей страницы — файл с компьютера.

    Тот же путь, что фото товара (проверка формата/размера, реестр медиа) + снятие
    EXIF (SEC-G14);
    ответ — адрес картинки у нас (санитайзер страниц пропускает только /media/…)."""
    from django.core.exceptions import ValidationError

    from apps.catalog.images import (
        save_product_image,
        shrink_large_photo,
        strip_metadata,
        validate_image,
    )
    from apps.core import ratelimit

    tenant = getattr(request, "tenant", None)
    ident = f"{getattr(tenant, 'schema_name', '')}:{request.user.pk}"
    if ratelimit.hit("page-image", ident, limit=60, window=3600):
        return JsonResponse({"error": _("Zu viele Uploads. Bitte später erneut.")}, status=429)
    uploaded = request.FILES.get("image")
    if uploaded is None:
        return JsonResponse({"error": _("Bitte ein Bild wählen.")}, status=400)
    try:
        uploaded = shrink_large_photo(uploaded)
        # Картинка страницы публична — без EXIF (GPS-координаты, модель телефона).
        uploaded = strip_metadata(uploaded, validate_image(uploaded))
        ref = save_product_image(uploaded, folder="pages")
    except ValidationError as exc:
        return JsonResponse({"error": " ".join(exc.messages)}, status=400)
    except ValueError:  # слишком большое изображение для перекодирования
        return JsonResponse({"error": _("Das Bild konnte nicht hochgeladen werden.")}, status=400)
    return JsonResponse({"url": ref["url"]})


@login_required
@perm_required("seiten.edit")
@require_POST
def page_image_crop(request):
    """M21.11: «✂ Zuschneiden» в окне фото — новая обрезанная копия, ответ — её адрес."""
    from apps.core import page_images, ratelimit

    tenant = getattr(request, "tenant", None)
    ident = f"{getattr(tenant, 'schema_name', '')}:{request.user.pk}"
    if ratelimit.hit("page-image", ident, limit=60, window=3600):
        return JsonResponse({"error": _("Zu viele Uploads. Bitte später erneut.")}, status=429)
    try:
        url = page_images.crop_page_image(
            request.POST.get("src", ""),
            [request.POST.get(k) for k in ("x", "y", "w", "h")],
        )
    except page_images.CropError as exc:
        return JsonResponse({"error": str(exc)}, status=400)
    return JsonResponse({"url": url})


# --- M21.10: правовые тексты прямо в «Seiten» ----------------------------------------


@login_required
@perm_required("seiten.edit")
def legal_page_edit(request, kind):
    """Правовой текст (Impressum/Datenschutz/Widerruf/AGB) по языкам — тот же редактор,
    что у страниц. Хранилище — ``LegalDoc``, писатель — ``legal.save_legal_doc``.
    Право — только владелец (``view_perms``: FLOOR на GET и POST, § 5 DDG)."""
    from django.conf import settings

    from apps.core import legal
    from apps.core.models import LegalDoc

    labels = dict(LegalDoc.KIND_CHOICES)
    if kind not in labels:
        raise Http404
    tenant = request.tenant
    locales = list(tenant.active_locales) or [settings.LANGUAGE_CODE]
    posted = {}
    if request.method == "POST":
        posted = {
            loc: request.POST.get(f"doc_{loc}")
            for loc in locales
            if request.POST.get(f"doc_{loc}") is not None  # presence-guard
        }
        if any(len(v) > legal.LEGAL_TEXT_MAX for v in posted.values()):
            messages.error(request, _("Der Text ist zu lang."))  # ничего не пишем, ввод цел
        else:
            for loc, value in posted.items():
                legal.save_legal_doc(kind, loc, value)
            messages.success(request, _("Gespeichert."))
            return redirect("legal-page-edit", kind=kind)
    docs = dict(LegalDoc.objects.filter(kind=kind).values_list("locale", "text"))
    docs.update({loc: sanitize_page(v) for loc, v in posted.items()})
    names = dict(settings.LANGUAGES)
    shown = settings.LANGUAGE_CODE if settings.LANGUAGE_CODE in locales else locales[0]
    cells = [
        {
            "locale": loc,
            "locale_label": str(names.get(loc, loc.upper())),
            "text": docs.get(loc, ""),
            # что покажет витрина при пустом поле — и чем можно заполнить поле
            "fallback": ""
            if kind == "agb"
            else legal.legal_text(tenant, kind, locale=loc)
            if not docs.get(loc)
            else "",
        }
        for loc in locales
    ]
    url_name = dict(content_pages.LEGAL_PAGES)[kind]
    from django.urls import reverse

    return render(
        request,
        "tenant/legal_page_form.html",
        {
            "kind": kind,
            "label": labels[kind],
            "cells": cells,
            "page_url": reverse(url_name),
            "legal_shown_locale": shown,
            "i18n_groups": [
                {"code": loc, "label": str(names.get(loc, loc.upper())), "is_base": loc == shown}
                for loc in locales
            ],
            "i18n_multi": len(locales) > 1,
            "nav": "content-pages",
        },
    )
