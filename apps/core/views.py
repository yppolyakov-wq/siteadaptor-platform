"""Общие tenant-facing вьюхи (живут в схеме арендатора)."""

import copy
import logging
import re
from urllib.parse import quote

from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db import OperationalError, connection, transaction
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme
from django.utils.translation import gettext as _
from django.utils.translation import ngettext
from django.views.decorators.http import require_GET, require_POST

from apps.catalog import category_styles
from apps.catalog.option_styles import VARIANT_STYLES
from apps.core import (
    block_catalog,
    compositions,
    config_write,
    faq_content,
    home_texts,
    list_blocks,
    permissions,
    presence,
    site_schema,
    studio_pages,
    view_perms,
)
from apps.core.permissions import has_perm
from apps.core.site_schema import structure_hash as site_schema_hash
from apps.core.view_perms import perm_required
from apps.promotions import group_styles
from apps.tenants import domains
from apps.tenants.forms import BusinessSettingsForm
from apps.tenants.models import CustomDomain


@login_required
def extras_view(request):
    """#7: универсальные доп-услуги (Extra) — CRUD на одной странице.

    Один движок на все архетипы (stays/booking/events); scope ограничивает
    применимость. Сейчас на витрине подключены stays."""
    from apps.core.i18n_input import save_row_translations
    from apps.core.models import Extra

    if request.method == "POST":
        action = request.POST.get("action", "")
        if action == "add":
            # UX-D D6.1: один строгий разбор с шторкой и страницей допа (старые вкладки
            # до D6.1 ещё шлют сюда полную форму «New extra»).
            from apps.core.extras_pages import parse

            values, errors = parse(request.POST, full=True)
            if errors:
                messages.error(request, next(iter(errors.values())))
            else:
                extra = Extra.objects.create(**values)
                _set_extra_image(request, extra)  # A5: опц. фото при создании
                # E9.10: переводы названия (поля языков из выпадашки у заголовка).
                save_row_translations(
                    extra, request.POST, getattr(request, "tenant", None), ("label",)
                )
                messages.success(request, _("Extra added."))
        elif action == "i18n":  # E9.10: переводы названия существующей доп. услуги
            extra = get_object_or_404(Extra, pk=request.POST.get("extra"))
            save_row_translations(extra, request.POST, getattr(request, "tenant", None), ("label",))
            messages.success(request, _("Saved."))
        elif action == "set_image":  # A5: загрузить/заменить фото доп-услуги
            extra = get_object_or_404(Extra, pk=request.POST.get("extra"))
            if _set_extra_image(request, extra):
                messages.success(request, _("Photo updated."))
            else:
                messages.error(request, _("Couldn't upload the image — please try another file."))
        elif action == "toggle":
            extra = get_object_or_404(Extra, pk=request.POST.get("extra"))
            extra.is_active = not extra.is_active
            extra.save(update_fields=["is_active", "updated_at"])
        elif action == "delete":
            Extra.objects.filter(pk=request.POST.get("extra")).delete()
            messages.success(request, _("Extra removed."))
        return redirect("extras")

    return render(
        request,
        "tenant/extras.html",
        {
            "nav": "extras",
            "extras": _extras_with_labels(),
            "scopes": Extra.SCOPES,
            "trackers": Extra.TRACKERS,
            # MX-2: селект адресности (подписи «Gilt für» аннотирует _extras_with_labels).
            "entity_choices": _extra_entity_choices(request),
            "suppliers": _extra_suppliers(),
            # v2: Вещи для stock-трекера (учёт остатка не обязателен — списание
            # без счётчика просто пишет леджер).
            "stock_products": _extra_stock_products(),
        },
    )


def _extra_stock_products():
    """v2: активные товары для селекта складской опции (лениво, без падений)."""
    try:
        from apps.catalog.models import Product

        return list(Product.objects.filter(is_active=True).order_by("created_at")[:200])
    except Exception:  # noqa: BLE001 — каталог пуст/недоступен → без селекта
        return []


def _extra_entity_kinds() -> set:
    return {"service", "stay", "event"}


def _extra_entity_choices(request):
    """MX-2: [(value «kind:pk», label)] активных сущностей для адресной опции.
    Только активные модули тенанта; лениво и без падений на пустых аппах."""
    tenant = getattr(request, "tenant", None)
    out = []
    if tenant is None:
        return out
    from django.apps import apps as django_apps

    # msgid выносим из f-строк наружу: xgettext не парсит выражения внутри
    # f-строки, обёрнутая там строка в каталоги не попадает (I18N-13).
    service_label = _("Leistung")
    stay_label = _("Zimmer")
    event_label = _("Termin")
    if tenant.is_module_active("booking"):
        for svc in django_apps.get_model("booking", "Service").objects.filter(is_active=True):
            out.append((f"service:{svc.pk}", f"{service_label}: {svc.name}"))
    if tenant.is_module_active("stays"):
        for unit in django_apps.get_model("stays", "StayUnit").objects.filter(is_active=True):
            out.append((f"stay:{unit.pk}", f"{stay_label}: {unit.name}"))
    if tenant.is_module_active("events"):
        from django.utils import timezone as _tz

        events_qs = django_apps.get_model("events", "Event").objects.filter(
            status="published", starts_at__gte=_tz.now()
        )
        for ev in events_qs:
            out.append((f"event:{ev.pk}", f"{event_label}: {ev.title}"))
    return out


def _extras_with_labels():
    """MX-2: список Extras с аннотацией .entity_label для колонки «Gilt für»
    (батч-резолв имён — без запроса на строку)."""
    from apps.core.models import Extra

    extras = list(Extra.objects.all())
    labels = _extra_entity_labels()
    for e in extras:
        e.entity_label = labels.get(f"{e.entity_kind}:{e.entity_id}", "") if e.entity_kind else ""
    return extras


def _extra_entity_labels() -> dict:
    """{«kind:pk»: имя} для колонки «Gilt für» — один проход по адресным опциям."""
    from django.apps import apps as django_apps

    from apps.core.models import Extra

    labels = {}
    pks = {"service": [], "stay": [], "event": []}
    for e in Extra.objects.exclude(entity_kind="").values("entity_kind", "entity_id"):
        if e["entity_kind"] in pks:
            pks[e["entity_kind"]].append(e["entity_id"])
    model_map = {
        "service": ("booking", "Service", "name"),
        "stay": ("stays", "StayUnit", "name"),
        "event": ("events", "Event", "title"),
    }
    for kind, ids in pks.items():
        if not ids:
            continue
        app, model, attr = model_map[kind]
        for obj in django_apps.get_model(app, model).objects.filter(pk__in=ids):
            labels[f"{kind}:{obj.pk}"] = getattr(obj, attr, str(obj))
    return labels


def _extra_suppliers():
    from apps.inventory.models import Lieferant

    return list(Lieferant.objects.filter(is_active=True).order_by("name"))


def _set_extra_image(request, extra) -> bool:
    """A5: сохранить загруженное фото доп-услуги в extra.image (FileRef). True при
    успехе; False — файла нет или он невалиден (CRUD не роняем)."""
    uploaded = request.FILES.get("image")
    if not uploaded:
        return False
    from django.core.exceptions import ValidationError

    from apps.catalog import images

    try:
        images.validate_image(uploaded)
        ref = images.save_product_image(uploaded, folder="extras")
    except (ValidationError, ValueError, OSError):
        return False
    extra.image = ref
    extra.save(update_fields=["image", "updated_at"])
    return True


@login_required
def dashboard(request):
    """Главная кабинета владельца."""
    from apps.tenants import onboarding

    state = onboarding.get_state(request.tenant)
    # AB5 (анти-Битрикс): свежезарегистрированный владелец, ещё не тронувший
    # мастер (нетронутое состояние: первый шаг, ничего не выполнено и не
    # пропущено, не завершён), попадает сразу в Onboarding-Wizard, а не в пустой
    # кабинет. Любое действие в мастере (Weiter/Überspringen/Zurück) уводит из
    # нетронутого состояния и снимает редирект — остальной кабинет не гейтится.
    untouched = (
        not state["completed"]
        and state["step"] in (onboarding.STEP_KEYS[0], onboarding.visible_keys(request.tenant)[0])
        and not state["skipped"]
        and not state["done"]
    )
    from apps.core import tg_login

    # T-8.30: мастер в Telegram недоступен — без редиректа сразу «Mein Laden».
    if untouched and not tg_login.is_tg_session(request):
        return redirect("setup")
    # T-8.31a: лёгкий кабинет — своя главная «Start» по макету (было: список акций).
    from apps.core import lite_cabinet

    if lite_cabinet.is_lite_request(request):
        from apps.core import lite_home

        return lite_home.render_home(request)

    from apps.core import archetypes, sales_page
    from apps.core import dashboard as dash

    tenant = request.tenant
    # X3 (вариант B плана cabinet-cleanup): первый экран = РАБОЧАЯ ПЕТЛЯ архетипа
    # (отель → Belegungsplan, салон → Tagesplan, магазин/гастро → заказы, заявки →
    # доска), а не набор плиток. Контекст и тело — те же, что у страницы Verkäufe
    # (`body_context` + `core/_sales_body.html`), поэтому петля не форкается.
    loop_kind = (sales_page.visible_kinds(tenant) or [""])[0]
    if not permissions.chrome_allows(request.user, "verkaeufe.view"):
        loop_kind = ""  # E6.7e: главная открыта всем, петля продаж — по праву раздела
    loop_view = sales_page.resolve_view(tenant, loop_kind) if loop_kind else ""
    loop_ctx = {}
    if loop_kind == "stay":
        # UX-D D1.4 (Р-1): главная отеля — СВОДКА ДНЯ, а не шахматка (она — на
        # «Verkäufe»). Сквозной ?box=1 шахматки здесь больше не нужен (Р-D1-c):
        # бронь открывается шторкой (booking-detail), ?buchung= — автооткрытие.
        from apps.stays import home_summary

        loop_ctx = home_summary.summary(request)
    elif loop_kind and _day_home_applies(loop_kind):
        # UX-D D8.1: у заказов/записей/заявок/билетов — та же логика, что у отеля:
        # главная = сводка дня, а рабочая поверхность — на «Verkäufe».
        from apps.core import day_home

        loop_ctx = day_home.summary(request, loop_kind)
    elif loop_kind:
        sub = sales_page.body_context(request, loop_kind, loop_view)
        # Ревью 2026-08-19: тело поверхности может вернуть HttpResponse —
        # fetch-фрагмент карточки брони (?box=1). Belegungsplan шлёт fetch по
        # ТЕКУЩЕМУ пути, а X3 показывает его и здесь, поэтому фрагмент обязан
        # уйти как есть (иначе в панель вставлялся целый кабинет).
        if not isinstance(sub, dict):
            return sub
        loop_ctx = sub
        # KA-12 E2.1: массовые действия — только на странице «Verkäufe».
        loop_ctx.pop("bulk_kind", None)
        loop_ctx.pop("bulk_options", None)
        # KA-P4a: пейджер списка на главной ведёт на ту же вкладку Verkäufe
        # (главная `?seite=` не читает).
        from django.urls import reverse

        loop_ctx["pager_base"] = reverse("verkaeufe")
        loop_ctx["pager_params"] = {"tab": loop_kind, "view": loop_view}
        # FLT-4: фильтры списка на главной ведут туда же, куда пейджер (главная их
        # не листает) — иначе «стр. 2» теряла бы поиск/статус/сортировку.
        if loop_ctx.get("list_lf") is not None:
            loop_ctx["list_lf"].action = loop_ctx["pager_base"]
    from apps.core import freshness

    ctx = {
        "nav": "dashboard",
        # X2a: ОДИН механизм прогресса — единый чек-лист (реестр шагов мастера +
        # перенесённый пункт часов).
        "checklist": None if onboarding.is_v4(tenant) else onboarding.setup_checklist(tenant),
        # AIS W4-5c: мастер v4 — карточки «Nächster Schritt» ВМЕСТО чек-листа (один механизм)
        "next_steps": _next_steps(request) if onboarding.is_v4(tenant) else [],
        # ST-4a: виджеты «что сегодня» — сжаты в полосу над петлёй (X3).
        "widgets": dash.widgets_for(request.user, dash.home_widgets(tenant)),
        # X3: сама петля — через общий партиал тела продаж.
        "active_kind": loop_kind,
        "active_view": loop_view,
        "sales_primary_is_stays": archetypes.primary_module(tenant) == "stays",
        # LS-2: карточка присутствия «Jetzt erreichbar» (режим + живой статус).
        "presence_mode": presence.mode(tenant),
        "presence_now": presence.available_now(tenant),
        "presence_number": getattr(tenant, "whatsapp_number", ""),
        # Г3: позиции, которые скоро уйдут из каталога города без подтверждения.
        "freshness": freshness.banner(tenant),
        # Д1 (T-8.10c): «Was heute starten?» — подсказки акции из своих данных.
        "today_suggestions": _today_suggestions(request),
        # Полосы «Heute» здесь НЕТ: X3 поглотил её петлёй архетипа (те же
        # сделки), а kind-агностичный вид живёт на `?view=heute` странице
        # продаж. Вычисление осталось мёртвым грузом в 5-6 запросов — снято.
    }
    return render(request, "tenant/dashboard.html", {**loop_ctx, **ctx})


def _next_steps(request) -> list:
    from apps.core import next_steps

    try:
        return next_steps.cards(request)
    except Exception:  # noqa: BLE001 — карточки не роняют главную
        import logging

        logging.getLogger(__name__).exception("dashboard: next steps failed")
        return []


def _day_home_applies(kind: str) -> bool:
    from apps.core import day_home

    return day_home.applies(kind)


def _today_suggestions(request) -> list:
    from apps.promotions import today

    if not request.tenant.is_module_active("promotions"):
        return []
    return today.card_context(request)


def _pruefen_photo(request, kinds) -> None:
    """AIS-W W4-2: фото номера прямо в шаге (без фото онлайн-брони нет)."""
    from django.core.exceptions import ValidationError

    from apps.stays.models import StayUnit
    from apps.stays.photos import add_unit_photos

    if "zimmer" not in kinds:
        messages.error(request, _("Dafür fehlt Ihnen die Berechtigung."))
        return
    try:
        unit = StayUnit.objects.get(pk=request.POST.get("unit", ""))
    except (StayUnit.DoesNotExist, ValueError, ValidationError):
        messages.error(request, _("Zimmer nicht gefunden."))
        return
    files = request.FILES.getlist("photo")
    if not files:
        messages.error(request, _("Bitte ein Foto auswählen."))
        return
    saved, failed = add_unit_photos(unit, files)
    if saved:
        messages.success(request, _("Foto gespeichert: „%(name)s“.") % {"name": unit.name})
    if failed:
        messages.error(request, " ".join(failed))


def _pruefen_scan(request, kinds) -> None:
    """AIS-W W4-4: «Foto lesen» — фото меню/прайса уходят на фоновое чтение ИИ."""
    from apps.core import offer_photo

    kind = request.POST.get("kind", "")
    if kind not in offer_photo.kinds_for(kinds):
        messages.error(request, _("Dafür fehlt Ihnen die Berechtigung."))
        return
    if offer_photo.state(request) == "pending":
        # Двойной клик / вторая вкладка: первое чтение ещё идёт — вторую задачу не ставим.
        messages.info(request, _("Die Datei wird gelesen …"))
        return
    code = offer_photo.start(
        request,
        kind,
        request.FILES.getlist("menu_photo"),
        base_text=request.POST.get("offer_text", ""),
    )
    if code:
        messages.error(request, str(offer_photo.ERRORS.get(code, offer_photo.ERRORS["error"])))


def _pruefen_scan_apply(request, kinds) -> None:
    """AIS-W W4-4: «Ergebnis anzeigen» — готовые строки в черновик «Prüfen» (POST, не GET)."""
    from apps.core import offer_photo

    applied = offer_photo.apply(request, kinds)
    if applied.status == "pending":
        messages.info(request, _("Noch nicht fertig — bitte einen Moment warten."))
    elif applied.status == "error":
        messages.error(request, applied.error)
    elif applied.status == "done" and applied.dropped:
        messages.warning(
            request,
            _("%(n)s Zeilen aus der Datei passen nicht mehr in die Liste — bitte danach eintragen.")
            % {"n": applied.dropped},
        )


def _pruefen_action(request, action: str) -> None:
    from apps.core import offer_batch, offer_examples, offer_lines

    tenant = request.tenant
    kinds = offer_batch.offer_kinds(tenant, request.user)
    if action == "offer_photo":
        _pruefen_photo(request, kinds)
        return
    if action == "offer_scan":
        _pruefen_scan(request, kinds)
        return
    if action == "offer_scan_apply":
        _pruefen_scan_apply(request, kinds)
        return
    if action == "offer_directions":
        from apps.core.permissions import has_perm

        if not has_perm(request.user, "funktionen.edit"):
            messages.error(request, _("Dafür fehlt Ihnen die Berechtigung."))
            return
        problems = offer_batch.choose_directions(tenant, request.POST.getlist("direction"))
        offer_batch.clear_draft(request)
        if problems:
            messages.warning(
                request,
                _("Nicht in Ihrem Paket enthalten: %(items)s") % {"items": ", ".join(problems)},
            )
        return
    if action == "offer_confirm":
        report = offer_batch.confirm(request, tenant)
        if report.error:
            messages.error(request, report.error)
            return
        parts = [_("Angelegt: %(n)s") % {"n": len(report.created)}]
        if report.replay:
            parts = [_("Schon angelegt: %(n)s") % {"n": len(report.created)}]
        if report.skipped:
            shown = report.skipped[:10]
            reasons = "; ".join(f"„{name}“: {why}" for name, why in shown)
            if len(report.skipped) > len(shown):
                reasons += " " + _("und %(n)s weitere") % {"n": len(report.skipped) - len(shown)}
            parts.append(
                _("Übersprungen: %(n)s (%(reasons)s)")
                % {"n": len(report.skipped), "reasons": reasons}
            )
        if report.staff:
            parts.append(
                _("Mitarbeiter „%(name)s“ angelegt — umbenennen unter Ressourcen.")
                % {"name": report.staff}
            )
        if report.staff_missing:
            parts.append(_("Für buchbare Termine fehlt noch ein Mitarbeiter (Ressourcen)."))
        text = " · ".join(parts)
        if report.created:
            messages.success(request, text)
        else:
            messages.warning(request, text)
        return
    draft = offer_batch.get_draft(request) or {}
    kind = request.POST.get("kind") or draft.get("kind", "")
    if kind not in kinds:
        messages.error(request, _("Dafür fehlt Ihnen die Berechtigung."))
        return
    if action == "offer_edit":
        request.session[offer_batch.SESSION_KEY] = {**draft, "batch": ""}
        return
    if action == "offer_examples":
        text = offer_examples.examples_for(tenant.business_type, kind)
        request.session[offer_batch.SESSION_KEY] = {"kind": kind, "text": text, "batch": ""}
        messages.info(request, _("Beispiele eingefügt — bitte Preise anpassen."))
        return
    text = request.POST.get("offer_text", "")
    if len(text) > offer_lines.MAX_TEXT:
        messages.error(request, _("Zu viel Text — bitte in mehreren Schritten eintragen."))
        return
    if not text.strip():
        messages.error(request, _("Bitte mindestens eine Zeile eintragen."))
        return
    # W4-4 (Р-3): повторный «Prüfen» того же вида после фото сохраняет пометку «aus dem Foto».
    source = draft.get("source") if draft.get("kind") == kind else ""
    offer_batch.new_draft(request, kind, text, source=source or "")


@login_required
@require_GET
def setup_offer_photo_state(request):
    """AIS-W W4-4: опрос чтения фото меню. Только состояние — строки забирает шаг."""
    from django.http import JsonResponse

    from apps.core import offer_photo

    return JsonResponse({"state": offer_photo.state(request)})


@login_required
def setup_view(request):
    """Onboarding-Wizard: тонкий диспетчер шагов (AB6.1).

    Слайды (сохранение полей + контекст) — реестр apps.core.setup_steps.HANDLERS;
    порядок/статусы — apps.tenants.onboarding.SETUP_STEPS (state v2 в
    site_config["onboarding"], легаси-int-шаги мапятся). Рельса прогресса
    позволяет прыгнуть к любому шагу (?step=<key>) и дозаполнить пропущенное;
    здесь остаются только глобальные action'ы мастера.
    """
    from apps.core import setup_steps
    from apps.tenants import demo, onboarding

    tenant = request.tenant

    if request.method == "POST":
        action = request.POST.get("action", "")
        # 32-CR: шаг, на котором нарисована форма, — поля пишет его обработчик, а не тот шаг, куда
        # мастер ушёл с тех пор (второй «Weiter», поздний live, вторая вкладка)
        step = onboarding.form_step(tenant, request.POST.get("setup_step", ""))
        if action == "skip":
            onboarding.advance(tenant, skip=True, step=step)
            return redirect("setup")
        if action == "back":
            onboarding.back(tenant, step=step)
            return redirect("setup")
        # AB6.9 «Später fertigstellen»: выйти в кабинет (мастер помечается тронутым,
        # AB5-редирект не зациклит; владелец может вернуться позже).
        if action == "exit":
            onboarding.leave(tenant)
            return redirect("dashboard")
        # B.1 (анти-Битрикс): наполнить сайт демо-контентом прямо из мастера, чтобы
        # после онбординга витрина была НЕ пустой (обратимо). Остаёмся на шаге.
        if action == "load_demo":
            if demo.load_demo(tenant):
                messages.success(request, _("Example content added — your site isn't empty."))
            return redirect("setup")
        if action == "clear_demo":
            if demo.clear_demo(tenant):
                messages.info(request, _("Example content removed."))
            return redirect("setup")
        # AB6.2c: мини-форма слайда «Angebot» — создать первую сущность (товар/услуга/
        # номер/событие по архетипу) и остаться на слайде (можно добавить ещё).
        if action == "create_offer":
            setup_steps.create_offer(request)
            return redirect("setup")
        # AB3/AB6.9 «Mit Beispielen starten» (слайд start): залить БОГАТОЕ демо — товары/
        # услуги/номера с ФОТО + hero-баннер + галерея (load_demo обогащён), затем шагнуть
        # дальше. Вид витрины (шаблон/раскладку) владелец выбирает на слайде «Stil» — здесь
        # авто-шаблон НЕ применяем (не перехватывать выбор). На escape-hatch business ещё
        # сохраняет тип (apply_business_type — no-op на слайде start).
        if action == "demo_start":
            setup_steps.apply_business_type(tenant, request.POST.get("business_type", ""))
            if demo.load_demo(tenant):
                messages.success(
                    request, _("Example content added — just edit it, no blank pages.")
                )
            onboarding.advance(tenant, step=step)
            return redirect("setup")
        # AIS-W W4-1: «Website veröffentlichen» — сначала сохранить правовые поля шага,
        # затем публикация с перепроверкой на сервере (fail-closed).
        if action == "publish":
            if setup_steps.HANDLERS["recht"].post(request) is False:
                return redirect("setup")
            blockers = onboarding.publish(tenant)
            if blockers:
                messages.error(
                    request,
                    _("Noch nicht veröffentlicht. Es fehlt: %(items)s")
                    % {"items": ", ".join(str(b["label"]) for b in blockers)},
                )
                return redirect("setup")
            onboarding.goto(tenant, "done")
            messages.success(request, _("Ihre Website ist jetzt online."))
            return redirect("setup")
        # AIS-W W4-2: шаг «Angebot prüfen» — образцы/проверка/правка/подтверждение пачки.
        # До «offer_confirm» в базе ничего не создаётся (черновик — в сессии).
        if action in (
            "offer_examples",
            "offer_preview",
            "offer_edit",
            "offer_confirm",
            "offer_photo",
            "offer_scan",
            "offer_scan_apply",
            "offer_directions",
        ):
            _pruefen_action(request, action)
            return redirect("setup")
        handler = setup_steps.HANDLERS[step]
        # KA-H2: post-хендлер вправе вернуть False — ошибка ввода, слайд не листаем.
        if handler.post and handler.post(request) is False and action != "live":
            onboarding.goto(tenant, step)  # 32-ER: ошибка — рядом со своей формой
            return redirect("setup")
        # AB3-v2 «живое превью»: action=live сохраняет поля текущего шага БЕЗ перехода
        # дальше (debounced fetch при вводе) — iframe-превью сразу перечитывает витрину.
        if action == "live":
            from django.http import HttpResponse

            return HttpResponse(status=204)
        onboarding.advance(tenant, step=step)
        return redirect("setup")

    # GET: рельса открывает любой шаг — ?step=<key> персистится (escape-hatch к
    # скрытому business тоже), невалидный ключ игнорируется. Без ?step= позиция на
    # скрытом шаге (свежий тенант стоит на business) → снап к первому видимому.
    onboarding.touch_start(tenant)  # AIS-0: первый показ мастера (одна запись)
    wanted = request.GET.get("step")
    if wanted:
        state = onboarding.goto(tenant, wanted)
    else:
        state = onboarding.get_state(tenant)
        visible = onboarding.visible_keys(tenant)
        if state["step"] not in visible and visible:
            state = onboarding.goto(tenant, visible[0])
    step = state["step"]
    handler = setup_steps.HANDLERS[step]
    # «Step N of M» — по ВИДИМЫМ шагам тенанта; escape-hatch (скрытый шаг, напр.
    # business) не в рельсе → показываем его как «доп. шаг» без искажения счётчика.
    visible = onboarding.visible_keys(tenant)
    step_num = visible.index(step) + 1 if step in visible else len(visible)
    context = {
        "nav": "dashboard",
        "step": step,
        "step_num": step_num,
        "total": len(visible),
        "state": state,
        "steps": onboarding.steps_with_status(tenant),
        "step_template": handler.template,
        "show_preview": handler.preview,
        "live_save": handler.live,
    }
    if handler.context:
        context.update(handler.context(request))
    return render(request, "tenant/setup.html", context)


# LB-1: поля строки редактора блока «Liste» (плоские, как у остальных C-блоков).
# Поля ОБОИХ источников читаются всегда — normalize хранит только поля выбранного.
_LIST_BLOCK_FIELDS = (
    "source",
    "type",
    "endet",
    "rabatt",
    "ziel",
    "category",
    "collection",
    "event_category",
    "country",
    "entity",
    "stars",
    "only",
    "sort",
    "limit",
    "title",
    "intro",
    "out",
    "cols",
    "rows",
    "card",
    "style",  # LB-4c: вид-композиция (прайс-лист / spotlight / формы плиток)
    # FB-27 R5: ручной состав («Einzeln») правится в «Seitenaufbau»; строка Студии несёт
    # его скрытым полем, иначе её Save стёр бы выбор владельца (W0).
    "pick",
    # FB-33 M4c: охват вида («Ansicht gilt für») выбирают в окне блока — форма Студии его
    # не читает (`aufbau_draft.SCOPE_KEY`).
)


def _builtin_list_row(config, row) -> dict:
    """LB-4b → FB-33 M4b: что строке секции нужно в Студии. `builtin_source` — источник
    встроенного списка (кнопка «Als eigenen Block kopieren»); `win_list`/`win_style` —
    что правит только окно блока (`site_schema.window_owned`): эти контролы строка не
    рисует, а ведёт в окно; `win_quick` — кнопки плашки, ведущие в окно."""
    from apps.core import site_schema
    from apps.tenants import siteconfig

    owned = site_schema.window_owned(row)
    quick = []
    if owned["list"] and row.get("key") in siteconfig.GRID_SECTION_DEFAULTS:
        quick.append("layout")
    if owned["style"] and siteconfig.SECTION_STYLES.get(row.get("key")):
        quick.append("style")
    return {
        "builtin_source": siteconfig.BUILTIN_LIST_SOURCES.get(row.get("key"), ""),
        "win_list": owned["list"],
        "win_style": owned["style"],
        "win_quick": " ".join(quick),
    }


def _copy_builtin_list(request, key: str):
    """LB-4b: копия встроенного списка `key` блоком «Liste» сразу после него; id блока
    или None (не встроенная строка)."""
    import uuid

    from apps.core import list_blocks
    from apps.tenants import siteconfig

    if key not in siteconfig.BUILTIN_LIST_SOURCES:
        return None
    cfg = _studio_config(request)
    row = next((s for s in cfg["sections"] if s.get("key") == key and "id" not in s), None)
    if row is None:
        return None
    # FB-33 M4b: выборку строки правит окно блока — копия берёт сохранённую (полей «ЧТО»
    # в Студии больше нет; присланные устаревшей вкладкой не действуют)
    data = list_blocks.section_data(dict(row))
    # LB-4c: копия выглядит как оригинал — вид секции (прайс-лист, spotlight…) уходит в блок
    if row.get("style") in siteconfig.list_styles(data["source"]):
        data["style"] = row["style"]
    layout = row.get("layout") or {}
    if layout.get("scroll"):
        data["out"] = "slider"
    for axis in ("cols", "rows", "speed"):
        if layout.get(axis):
            data[axis] = layout[axis]
    limit = list_blocks.section_limit(cfg, row)
    if limit:
        data["limit"] = min(int(limit), siteconfig.LIST_LIMIT_MAX)
    title = (cfg.get("section_titles") or {}).get(key)
    if title:
        data["title"] = title
    new_id = uuid.uuid4().hex[:12]
    rows = list(cfg["sections"])
    _insert_after_section(rows, {"key": "list", "id": new_id, "enabled": True, "data": data}, key)
    siteconfig.realign_block_overlays(cfg, new_sections=rows)
    cfg["sections"] = rows
    _studio_write(request, cfg)
    return new_id


def _read_cblock_data(
    post, bid: str, btype: str, notes: list | None = None, stored: dict | None = None
) -> dict:
    """D.2b: собрать data C-блока из полей формы `cb_<id>_<field>` (normalize чистит).
    FB-33 M3-3d (ревью): тексты «Text»/«Foto + Text» — под потолками ввода; обрезка —
    сообщением в `notes`. M3-5a (ревью): `stored` — данные блока в конфиге сейчас:
    неизменённый длинный текст из прошлого не режется (ссылка кнопки не ломается)."""
    from apps.tenants import siteconfig

    btype = siteconfig.cblock_type(btype) or btype
    # FB-33 29c (`28-C-review-low` (6)): чужой адрес фото — прежний адрес и сообщение (до обрезки)
    fields, refused = siteconfig.check_photo_url(
        btype, _read_cblock_fields(post, bid, btype), stored=stored
    )
    data, capped = siteconfig.cap_block_texts(btype, fields, stored=stored)
    if notes is not None:
        if refused:
            notes.append(siteconfig.photo_url_note())
        if capped:
            notes.append(siteconfig.cap_note())
    return data


def _read_cblock_fields(post, bid: str, btype: str) -> dict:
    from apps.tenants import siteconfig

    # LB-1: легаси-ключ (вкладка Студии, открытая до деплоя) читается как новый тип.
    btype = siteconfig.cblock_type(btype) or btype

    def f(name):
        return post.get(f"cb_{bid}_{name}", "").strip()

    # UC6-2: стиль текста (align/size/color) — text и image_text; normalize
    # держит только валидные не-дефолтные значения (_text_style).
    style = {"align": f("align"), "size": f("size"), "color": f("color")}
    if btype == "text":
        return {"title": f("title"), "body": f("body"), **style}
    if btype == "image":
        # UC6-4: rounded — скругление фото (normalize валидирует).
        return {"url": f("url"), "caption": f("caption"), "rounded": f("rounded")}
    if btype == "image_text":
        return {
            "url": f("url"),
            "title": f("title"),
            "body": f("body"),
            "side": f("side"),
            "rounded": f("rounded"),
            **style,
        }
    if btype == "button":
        return {"label": f("label"), "url": f("url")}
    if btype == "promo":
        # UE1 (D2=LIVE): promo_pk — просто строка; show_button — чекбокс.
        return {
            "promo_pk": f("promo_pk"),
            "align": f("align"),
            "badge_pos": f("badge_pos"),
            "show_button": post.get(f"cb_{bid}_show_button") == "on",
            "button_label": f("button_label"),
            "style_hint": f("style_hint"),  # UC6-6f (normalize валидирует)
        }
    if btype == "newsletter":
        # GK-8: оверрайды заголовка/текста/кнопки (normalize держит непустые).
        return {"title": f("title"), "body": f("body"), "button_label": f("button_label")}
    if btype == "spacer":
        # STU-12e: высота отступа. Ветки не было вовсе — Save ТЕРЯЛ высоту, заданную
        # пресетом вставки (normalize её знает: "sm"/"lg"/"xl", пусто = стандарт).
        return {"height": f("height")}
    if btype == "banner":
        # FB-22b: поля слайда; снятый чекбокс браузер не шлёт → False (нормализатор
        # держит click_all только при True).
        return {
            **{
                name: f(name)
                for name in (
                    "url",
                    "title",
                    "text",
                    "button_label",
                    "button_url",
                    "link",
                    "align",
                    "overlay",
                    "tone",
                    "starts",
                    "ends",
                    "height",
                )
            },
            "click_all": post.get(f"cb_{bid}_click_all") in ("1", "on"),
        }
    if btype == "stats":
        # GK-4: textarea «wert | label» построчно — канонизацию в rows-список
        # делает строковая ветка _clean_cblock_data (normalize).
        return {"rows": post.get(f"cb_{bid}_rows", "")}
    if btype == "textpage":
        # FB-27 R6: скрытые поля строки — Save Студии не стирает выбранную страницу.
        return {"page": f("page"), "mode": f("mode")}
    if btype == "contact_card":
        return {"style": f("style")}
    if btype == "list":
        # LB-1 (вырос из PT-6, где ветки не было и первый Save стирал выбранный тип —
        # замок класса test_cblock_field_roundtrip).
        return {name: f(name) for name in _LIST_BLOCK_FIELDS}
    return {}


def _stored_cblock_row(config: dict, bid: str) -> dict:
    """Сохранённая строка C-блока `bid` (главная или страницы); нет блока — {}."""
    rows = list(config.get("sections") or [])
    for blocks in (config.get("page_blocks") or {}).values():
        rows.extend(blocks or [])
    return next((r for r in rows if isinstance(r, dict) and r.get("id") == bid), None) or {}


def _stored_cblock_data(config: dict, bid: str, btype: str = "") -> dict:
    """FB-33 M3-5a (ревью): сохранённые данные C-блока `bid` (главная или страницы) — для
    потолков ввода: присланное без изменений не режется. Нет блока — {}.
    29-BR (ревью security/django): `btype` — вид из формы; блок становится фото-видом из
    другого (кнопка → фото) — сохранённый `url` не «своё фото» и не проходит неизменённым."""
    from apps.tenants import siteconfig

    row = _stored_cblock_row(config, bid)
    data = row.get("data")
    if not isinstance(data, dict):
        return {}
    btype = siteconfig.cblock_type(btype) or btype
    if (
        btype in siteconfig.PHOTO_URL_BLOCKS
        and row.get("key") not in siteconfig.PHOTO_URL_BLOCKS
        and "url" in data
    ):
        return {k: v for k, v in data.items() if k != "url"}
    return data


_PHOTO_CBLOCKS = (
    "image",
    "image_text",
)  # 28g: только их фото меняет канва (`site_cblock_photo_edit`)


def _keep_fresh_cblock_photo(saved_cfg: dict, fresh_cfg, post) -> None:
    """FB-33 28g (`26d-stale-tab-photo`): фото C-блока, заменённое на канве ДРУГОЙ вкладкой, не
    откатывается Save/автосохранением этой. `post` несёт `cb_<id>_url` и исходный адрес формы
    `cb_<id>_url0`: присланное == исходному, а у свежей строки (под блокировкой записи) другое →
    берётся свежий адрес. Ручная правка в этой вкладке (url ≠ url0) и форма без `url0` (старая
    вкладка) — как прислано. `fresh_cfg` — конфиг или кортеж конфигов, первый с блоком решает.
    Меняет `saved_cfg` на месте."""
    from apps.tenants import siteconfig

    fresh_list = fresh_cfg if isinstance(fresh_cfg, (list, tuple)) else (fresh_cfg,)
    rows = list(saved_cfg.get("sections") or [])
    for blocks in (saved_cfg.get("page_blocks") or {}).values():
        rows.extend(blocks or [])
    for row in rows:
        if not isinstance(row, dict) or row.get("key") not in _PHOTO_CBLOCKS:
            continue
        bid, data = row.get("id"), row.get("data")
        if not isinstance(bid, str) or not bid or not isinstance(data, dict):
            continue
        url0 = post.get(f"cb_{bid}_url0")
        if url0 is None or (data.get("url") or "") != url0:
            continue
        found = next(
            (
                (i, r)
                for i, cfg in enumerate(fresh_list)
                if isinstance(cfg, dict)
                for r in [_stored_cblock_row(cfg, bid)]
                if r
            ),
            None,
        )
        if not found or found[1].get("key") not in _PHOTO_CBLOCKS:
            continue  # блок удалён или сменил тип в другом месте — решает сборка
        fresh_data = found[1].get("data")
        fresh_url = fresh_data.get("url") if isinstance(fresh_data, dict) else None
        # 30-ABR (security M-2): опубликованное (первый конфиг) — как есть; адрес только из
        # черновика (`_draft`, мог записаться до 30d) — под правилом записи
        if found[0] and not siteconfig.photo_url_ok(fresh_url):
            continue
        if isinstance(fresh_url, str) and fresh_url != url0:
            data["url"] = fresh_url
            # FB-33 29c (`28-C-review-low` (4)): схема и оба адреса — по логу видно, чьё и что заменено
            logging.getLogger(__name__).info(
                "studio: stale photo of block %s in %s kept fresh "
                "(photo replaced in another tab): %r -> %r",
                bid[:64],
                getattr(connection, "schema_name", "?"),
                url0[:200],
                fresh_url[:200],
            )


def _photo_fresh_cfgs(row, content_loc: str) -> tuple:
    """28g: где искать свежий адрес фото — опубликованное свежей строки, затем БД-`_draft` (блок мог
    быть добавлен только в черновике). 28-C ревью (HIGH): опубликованное — первым: патч фото пишет и
    его, и черновик, так что расхождение черновика у опубликованного блока — чужая ручная правка, а не
    замена фото, и Save не должен её публиковать. Черновик чужого языка (`_draft_lang` ≠ языку
    контента) не участвует вовсе — форма его не подставляет."""
    published = row.site_config if isinstance(row.site_config, dict) else {}
    draft = published.get("_draft")
    draft_lang = published.get("_draft_lang")
    if isinstance(draft_lang, str) and draft_lang and draft_lang != content_loc:
        draft = None
    return (published, draft if isinstance(draft, dict) else {})


def _draft_photo_url0(data: dict) -> dict:
    """28g: исходные адреса фото из тела автосохранения (`url0` строки C-блока) — в виде полей
    формы Save (`cb_<id>_url0`), чтобы правило было одно."""
    out = {}
    for item in data.get("sections") or []:
        if isinstance(item, dict) and isinstance(item.get("id"), str):
            url0 = item.get("url0")
            if isinstance(url0, str):
                out[f"cb_{item['id']}_url0"] = url0
    return out


def _cblock_entry_from_post(
    post,
    bid: str,
    btype: str,
    notes: list | None = None,
    stored: dict | None = None,
    hidden_on=None,
) -> dict:
    """UC6-7b: полный entry C-блока из POST-строки формы (data + width/pos/newline/
    visual) — общий для блоков главной (cb_id) и блоков страниц (pb_id); normalize
    валидирует. enabled/order читает вызывающий цикл (маркеры у списков разные)."""
    from apps.tenants import siteconfig

    return {
        "key": siteconfig.cblock_type(btype) or btype,
        "id": bid,
        "enabled": post.get(f"enabled_cb_{bid}") == "on",
        "data": _read_cblock_data(post, bid, btype, notes, stored),
        # UC6-3: ширина/положение блока (normalize валидирует;
        # раньше width C-блока терялся при Save — жил только в черновике).
        "width": post.get(f"width_cb_{bid}", "contained"),
        "pos": post.get(f"pos_cb_{bid}", ""),
        # UC6-3a: принудительный перенос ряда узких блоков.
        "newline": post.get(f"newline_cb_{bid}") == "on",
        # FB-33 ст.23 23h (Л60): «Zeigen auf» правит только окно блока — из СОХРАНЁННОЙ строки,
        # не из формы (иначе сверка `structure_attempted` видела бы «попытку структуры»)
        "hidden_on": list(hidden_on) if isinstance(hidden_on, list) else [],
        # UC6-6b: visual блока (normalize._clean_visual клампит;
        # фон — только при включённом тоггле, color-input шлёт всегда).
        "visual": {
            "radius": post.get(f"visual_radius_px_cb_{bid}"),
            "shadow": post.get(f"visual_shadow_cb_{bid}") == "on",
            "background": (
                post.get(f"visual_bg_cb_{bid}", "")
                if post.get(f"visual_bg_on_cb_{bid}") == "on"
                else ""
            ),
            "padding": post.get(f"visual_padding_cb_{bid}"),
        },
    }


def _promo_style_options():
    """UC6-6f: [(key, DE-label)] стилей скидки для селекта промо-блока (без "").
    Fail-safe: без promotions — пустой список (селект скрыт)."""
    try:
        from apps.promotions.models import Promotion

        return [(k, label) for k, label in Promotion.DISCOUNT_STYLES if k]
    except Exception:  # noqa: BLE001
        return []


def _promos_for_blocks(request):
    """UE1: [(pk, подпись)] активных/запланированных промо для селектора блока.
    Fail-safe: без модуля promotions/ошибке — пустой список (блок просто пуст)."""
    try:
        from apps.promotions.models import Promotion

        return [
            (str(p.pk), p.title_text or str(p.pk))
            for p in Promotion.objects.filter(status__in=("active", "scheduled")).order_by(
                "-created_at"
            )[:50]
        ]
    except Exception:  # noqa: BLE001
        return []


def _promo_types_for_blocks(request):
    """PT-6: [(ключ, подпись)] живых типов акции для селектора блока.

    Тот же список, что на экране «Aktionstypen»: свои рубрики + встроенные
    механики с живыми акциями. Fail-safe: без модуля/при ошибке — пустой список
    (блок тогда просто не выводится).
    """
    try:
        from apps.promotions.views import _promo_type_rows

        return [(row["key"], row["label"]) for row in _promo_type_rows(request)]
    except Exception:  # noqa: BLE001
        return []


def _list_categories_for_blocks(request):
    """LB-1: [(слаг, подпись)] категорий для фильтра блока «Liste» — направления и под
    ними их подкатегории (выдача категории включает прямых детей, KAT-1).
    Fail-safe: без каталога/при ошибке — пустой список (фильтр не предлагается)."""
    try:
        if not request.tenant.is_module_active("catalog"):
            return []
        from apps.catalog.models import Category

        cats = list(Category.objects.filter(is_active=True).order_by("sort_order", "slug"))
    except Exception:  # noqa: BLE001
        return []
    children: dict = {}
    for cat in cats:
        children.setdefault(cat.parent_id, []).append(cat)
    out = []

    def walk(parent_id, depth):
        for cat in children.get(parent_id, []):
            out.append((cat.slug, "— " * depth + str(cat)))
            if depth < 3:
                walk(cat.pk, depth + 1)

    walk(None, 0)
    return out


def _list_sources_for_blocks(request):
    """LB-3d: [(ключ, подпись)] источников блока «Liste» с включённым модулем.

    Источник выключенного модуля не предлагаем (правило STU-9 — не обещать пустого);
    источник самого блока остаётся выбранным, даже если модуль выключили (W0) —
    его добавляет `list_blocks.editor_options`.
    """
    from apps.core import list_blocks
    from apps.tenants import siteconfig

    tenant = getattr(request, "tenant", None)
    out = []
    for key, spec in siteconfig.LIST_SOURCES.items():
        try:
            active = bool(tenant and tenant.is_module_active(spec["module"]))
        except Exception:  # noqa: BLE001
            active = False
        if active:
            # LB-3d-2: у наборов подпись по типу бизнеса («Menü-Pakete» у гастро)
            out.append((key, list_blocks.source_label(key, tenant)))
    return out


def _list_collections_for_blocks(request):
    """LB-3d: [(слаг, подпись, источники)] активных подборок для фильтра блока «Liste».

    Источники — где в подборке что-то есть (товары / услуги / номера): пункт виден
    только у них, как сортировки и формы карточки. Fail-safe: пустой список.
    """
    from django.utils.translation import get_language

    try:
        from apps.collections.models import Collection

        active = Collection.objects.filter(is_active=True)
        # кто в какой подборке — три запроса на весь список, а не три на подборку
        members = {
            source: set(
                active.filter(**{relation + "__isnull": False})
                .values_list("pk", flat=True)
                .distinct()
            )
            for source, relation in (
                ("products", "products"),
                ("services", "services"),
                ("stays", "stay_units"),
            )
        }
        locale = get_language()
        out = []
        for col in active.order_by("sort_order", "name"):
            srcs = [source for source, ids in members.items() if col.pk in ids]
            if srcs:
                out.append((col.slug, col.name_localized(locale), " ".join(srcs)))
        return out
    except Exception:  # noqa: BLE001
        return []


def _event_categories_for_blocks(request):
    """LB-3d: [(ключ, подпись)] тем предстоящих событий — пресет таксономии в его
    порядке, затем свои категории владельца (MX-6), как фильтр «Thema» листинга."""
    try:
        if not request.tenant.is_module_active("events"):
            return []
        from apps.events import listing, public_views

        return public_views._event_facets(listing.upcoming_events())["cat"]
    except Exception:  # noqa: BLE001
        return []


def _tour_countries_for_blocks(request):
    """LB-3d-2: [(страна, подпись)] опубликованных туров — фильтр «Land» блока «Liste».

    Значение — БАЗОВОЕ (по нему `/touren/` строит группы), подпись — на языке
    кабинета; порядок — первого появления в порядке туров владельца, как группы
    страницы. Fail-safe: без модуля событий/при ошибке — пустой список.
    """
    try:
        if not request.tenant.is_module_active("events"):
            return []
        from apps.events.models import Tour

        seen: dict = {}
        for tour in Tour.objects.filter(is_published=True).exclude(country=""):
            key = tour.country.strip()
            if key and key not in seen:
                seen[key] = tour.country_text or key
        return list(seen.items())
    except Exception:  # noqa: BLE001
        return []


def _review_kinds_for_blocks(request):
    """LB-3d-3: [(вид, подпись)] сущностей отзывов с включённым модулем (fail-safe)."""
    try:
        from apps.core import list_blocks

        return list_blocks.review_kinds(getattr(request, "tenant", None))
    except Exception:  # noqa: BLE001
        return []


def _library_variants(request, config, btype, variants):
    """UC6-6c → LB-4d: пресеты типа блока для инсертера «＋». У блока «Liste» —
    библиотека ЭТОГО бизнеса (модули, наполненность, главный товар первым); у
    наборов подпись по типу бизнеса («Menü-Pakete» у гастро)."""
    if btype != "list":
        return variants
    from apps.core import list_blocks

    tenant = getattr(request, "tenant", None)
    out = []
    for v in list_blocks.library_presets(tenant, config):
        if (v.get("data") or {}).get("source") == "combos":
            v = {**v, "label": list_blocks.source_label("combos", tenant)}
        out.append(v)
    return out


def _promo_targets_for_blocks(request):
    """LB-4d: [(цель, подпись)] пунктов «Gilt für» с включённым модулем (fail-safe)."""
    try:
        from apps.core import list_blocks

        return list_blocks.promo_targets(getattr(request, "tenant", None))
    except Exception:  # noqa: BLE001
        return []


def _cblock_row_lists(request) -> dict:
    """Селекторы строки C-блока — ОДИН набор для формы билдера и для строки, вставленной
    без перезагрузки (`_add_block_fetch_response`). Раньше списки перечислялись в двух
    местах, и новый селектор легко было забыть во втором — вставленный блок показал бы
    пустой выбор."""
    return {
        # UE1: селектор промо для промо-блока (активные+запланированные).
        "promos_for_blocks": _promos_for_blocks(request),
        # PT-6 → LB-1: тип акции у блока «Liste».
        "promo_types_for_blocks": _promo_types_for_blocks(request),
        # UC6-6f: стили вывода скидки для селекта промо-блока (fail-safe).
        "promo_style_options": _promo_style_options(),
        # LB-1: категории для фильтра товаров блока «Liste».
        "list_categories_for_blocks": _list_categories_for_blocks(request),
        # LB-3d: источники по включённым модулям, подборки и темы событий.
        "list_sources_for_blocks": _list_sources_for_blocks(request),
        "list_collections_for_blocks": _list_collections_for_blocks(request),
        "event_categories_for_blocks": _event_categories_for_blocks(request),
        # LB-3d-2: страны опубликованных туров
        "tour_countries_for_blocks": _tour_countries_for_blocks(request),
        # LB-3d-3: виды отзываемых сущностей с включённым модулем
        "review_kinds_for_blocks": _review_kinds_for_blocks(request),
        # LB-4d: «Gilt für» — цели акций с включённым модулем
        "promo_targets_for_blocks": _promo_targets_for_blocks(request),
    }


# LB-2: значение `add_after`/`insert_after` инсертера «＋» над основным списком.
_ABOVE_MAIN = "pbmain"


def _main_list_row(host: str, order: int, tenant=None) -> dict:
    """LB-2: строка «Hauptliste» панели — у маркера нет данных; id уникален по хосту
    (имена полей формы глобальны), хост несёт `pb_page_<id>`. FB-33 M5b-2: имя — как у
    блока «Liste» той же сущности (`site_schema.main_list_name`), «как выглядит список» —
    ссылка на окно ★-строки страницы, вкладка «Seite» (настройки типа)."""
    from apps.core import page_window, window_links
    from apps.tenants import siteconfig

    row = {
        "id": "main-" + host.replace(":", "-"),
        "type": siteconfig.MAIN_LIST_KEY,
        "order": order,
        "main_name": site_schema.main_list_name(host, tenant),
    }
    code = site_schema.page_code_of_host(host)
    # ревью M5b-2 №2: правило с тенантом — у бизнеса без ★-строки страницы ссылки нет
    ref = site_schema.page_row_ref(tenant, code) if code else ""
    if ref == site_schema.PAGE_REF:
        row["page_url"] = window_links.block_window_url(code, ref, "seite")
        row["page_where"] = page_window.star_name(page_window.label(host))
    return row


def _insert_page_block(rows: list, host: str, block: dict, after: str) -> list:
    """Вставка C-блока на страницу. `after == "pbmain"` (инсертер над основным
    списком) — сразу ПЕРЕД маркером; неявный маркер для этого материализуется."""
    from apps.tenants import siteconfig

    if after == _ABOVE_MAIN and siteconfig.has_main_list(host):
        rows = siteconfig.main_list_sequence(host, rows)
        at = next(i for i, b in enumerate(rows) if siteconfig.is_main_marker(b))
        rows.insert(at, block)
        return rows
    rows = list(rows)
    _insert_after_section(rows, block, after)
    return rows


def _insert_after_section(sections: list, block: dict, after: str) -> None:
    """SE-4c: вставить block сразу ПОСЛЕ секции с key/id == after (инсертер «+» на
    канвасе). Пусто/не найдено → в конец. Общий путь для add_block и use_block_template."""
    after = (after or "").strip()
    if after:
        for i, s in enumerate(sections):
            if s.get("id") == after or s.get("key") == after:
                sections.insert(i + 1, block)
                return
    sections.append(block)


def _save_logo(request) -> None:
    """M1: загрузить лого бизнеса (Tenant.logo_url) — в шапке витрины вместо
    текстового имени. Реюз catalog.images (валидация Pillow + storage)."""
    from django.core.exceptions import ValidationError

    from apps.catalog.images import save_product_image

    uploaded = request.FILES.get("logo")
    if not uploaded:
        return
    try:
        ref = save_product_image(uploaded, folder="logo")
    except ValidationError as exc:
        messages.error(request, "; ".join(exc.messages))
        return
    request.tenant.logo_url = ref["url"]
    request.tenant.save(update_fields=["logo_url", "updated_at"])
    messages.success(request, _("Logo updated."))


def _delete_logo(request) -> None:
    """M1: убрать лого — в шапке снова текстовое имя бизнеса."""
    request.tenant.logo_url = ""
    request.tenant.save(update_fields=["logo_url", "updated_at"])
    messages.success(request, _("Logo removed."))


def _hero_slide_from_post(request) -> tuple[dict, dict | None]:
    """M2: слайд баннера из формы — текст + опц. фото файлом. FB-33 30e: поля адреса фото у слайда
    шаблон не выводит — адрес из POST (`hero_s_image_url`) не читается: фото — сохранённое
    слайда или своя загрузка (`save_product_image`). Возвращает (слайд, загруженный файл или None);
    без загрузки `image` пуст — сохранённое фото подставляет запись от свежей строки (32b2)."""
    uploaded_ref = None
    slide = {
        "image": "",
        "title": request.POST.get("hero_s_title", "").strip(),
        "text": request.POST.get("hero_s_text", "").strip(),
        "button_label": request.POST.get("hero_s_btn_label", "").strip(),
        "button_url": request.POST.get("hero_s_btn_url", "").strip(),
        # FB-22: ссылка из списка целей, оформление, даты показа (санитайзит normalize)
        "link": request.POST.get("hero_s_link", "").strip(),
        "align": request.POST.get("hero_s_align", ""),
        "overlay": request.POST.get("hero_s_overlay", ""),
        "tone": request.POST.get("hero_s_tone", ""),
        "starts": request.POST.get("hero_s_starts", "").strip(),
        "ends": request.POST.get("hero_s_ends", "").strip(),
        "click_all": bool(request.POST.get("hero_s_click_all")),
    }
    uploaded = request.FILES.get("hero_s_image")
    if uploaded:
        from django.core.exceptions import ValidationError

        from apps.catalog.images import save_product_image

        try:
            uploaded_ref = save_product_image(uploaded, folder="hero")
            slide["image"] = uploaded_ref["url"]
        except ValidationError as exc:
            messages.error(request, "; ".join(exc.messages))
    return slide, uploaded_ref


def _hero_slide_index(request) -> int:
    try:
        return int(request.POST.get("slide_index", ""))
    except (ValueError, TypeError):
        return -1


def _fresh_slide_index(request, heroes: list, idx: int) -> int:
    """Номер слайда из запроса → место ТОГО ЖЕ слайда в свежем списке `heroes`; -1 — его уже нет.

    Номер относится к списку начала запроса: другая вкладка могла за это время удалить или
    переставить слайды. Слайд не узнан, но длина та же — его правили на месте."""
    seen = _studio_config(request).get("heroes") or []
    if not 0 <= idx < len(seen):
        return -1
    slide = seen[idx]
    if idx < len(heroes) and heroes[idx] == slide:
        return idx
    if slide in heroes:
        return heroes.index(slide)
    return idx if len(heroes) == len(seen) else -1


def _drop_photo_file(tenant, ref: dict) -> None:
    """32-ABR: удалить файл фото, когда запись конфига уже решена: сбой хранилища — в журнал с сайтом
    и путём (по ним ищут сироту), ответ владельцу он не отменяет."""
    from apps.catalog.images import delete_stored_image

    try:
        delete_stored_image(ref)
    except Exception:  # noqa: BLE001 — хранилище бросает своё; конфиг уже записан
        logging.getLogger(__name__).exception(
            "studio photo: file %s not deleted for %s", ref.get("path"), tenant.schema_name
        )


def _save_hero_slide(request) -> None:
    """M2: создать/обновить слайд баннера (site_config['heroes'], ≤6). slide_index пуст → добавить.
    Слайд, который тем временем удалила другая вкладка, не воскресает (32-ABR) — отказ с сообщением."""
    from apps.tenants import siteconfig

    slide, uploaded = _hero_slide_from_post(request)
    posted = _hero_slide_index(request)
    known = 0 <= posted < len(_studio_config(request).get("heroes") or [])
    full, gone = [], []

    def put_slide(cfg):
        heroes = list(cfg.get("heroes") or [])
        idx = _fresh_slide_index(request, heroes, posted)
        if known and idx < 0:
            gone.append(True)
            return config_write.SKIP
        if idx >= 0:
            heroes[idx] = {**slide, "image": slide["image"] or heroes[idx]["image"]}
        elif len(heroes) < siteconfig._MAX_HEROES:
            heroes.append(slide)
        else:
            full.append(True)
            return config_write.SKIP
        cfg["heroes"] = heroes
        return cfg

    _studio_update(request, put_slide)
    if full or gone:
        if uploaded:
            _drop_photo_file(request.tenant, uploaded)
        if full:
            messages.info(request, _("Slide limit reached (max 6)."))
        else:
            messages.error(
                request,
                _(
                    "Der Seitenaufbau wurde inzwischen an anderer Stelle geändert. "
                    "Ihre Eingaben hier wurden nicht gespeichert – bitte erneut vornehmen."
                ),
            )
        return
    messages.success(request, _("Banner slide saved."))


def _delete_hero_slide(request) -> None:
    """M2: удалить слайд баннера по индексу."""
    removed = []

    def change(cfg):
        heroes = list(cfg.get("heroes") or [])
        idx = _fresh_slide_index(request, heroes, _hero_slide_index(request))
        if idx < 0:
            return config_write.SKIP
        removed.append(heroes.pop(idx))
        cfg["heroes"] = heroes
        return cfg

    _studio_update(request, change)
    if removed:
        messages.success(request, _("Slide removed."))


def _move_hero_slide(request) -> None:
    """M2: переставить слайд баннера (up/down)."""

    def change(cfg):
        heroes = list(cfg.get("heroes") or [])
        idx = _fresh_slide_index(request, heroes, _hero_slide_index(request))
        j = idx + (-1 if request.POST.get("dir") == "up" else 1)
        if not (0 <= idx < len(heroes) and 0 <= j < len(heroes)):
            return config_write.SKIP
        heroes[idx], heroes[j] = heroes[j], heroes[idx]
        cfg["heroes"] = heroes
        return cfg

    _studio_update(request, change)


def _parse_opening_hours(request) -> dict:
    """Структурные часы из формы (P1b): по дню оба поля заполнены → интервал."""
    out = {}
    for wd in range(7):
        o = (request.POST.get(f"oh_{wd}_open") or "").strip()
        c = (request.POST.get(f"oh_{wd}_close") or "").strip()
        if o and c:
            out[str(wd)] = [o, c]
    from apps.tenants import openinghours

    return openinghours.normalize(out)  # валидация (open<close, формат)


def _opening_hours_rows(tenant) -> list:
    """7 строк для редактора часов: (индекс, DE-метка, open, close)."""
    from apps.tenants import openinghours

    hours = openinghours.normalize(tenant.opening_hours_structured)
    rows = []
    for wd in range(7):
        rng = hours.get(str(wd)) or ["", ""]
        rows.append(
            {"wd": wd, "label": openinghours.weekday_abbr(wd), "open": rng[0], "close": rng[1]}
        )
    return rows


@login_required
def settings_view(request):
    """Настройки бизнеса: контакты, часы работы (структурно) и правовые тексты."""
    was_category = getattr(request.tenant, "city_category", "")
    form = BusinessSettingsForm(request.POST or None, instance=request.tenant)
    if request.method == "POST" and form.is_valid():
        tenant = form.save(commit=False)
        tenant.opening_hours_structured = _parse_opening_hours(request)
        # W7a: пишем ТОЛЬКО поля формы + часы — голый save() затирал параллельные
        # записи других колонок (site_config черновика билдера, owner_chat_id из
        # Telegram-вебхука, Stripe-callback) снимком на момент загрузки страницы.
        tenant.save(
            update_fields=[
                *BusinessSettingsForm.Meta.fields,
                "opening_hours_structured",
                "updated_at",
            ]
        )
        # T-8.17: город/район/имя — в листинги каталога города (раньше не доходили).
        from apps.aggregator.tasks import refresh_tenant_fields

        refresh_tenant_fields(tenant)
        if tenant.city_category != was_category:
            # T-8.22: смена основной категории — пересобрать рубрики листингов.
            from apps.aggregator.visibility import apply_visibility

            apply_visibility(tenant)
        messages.success(request, _("Gespeichert."))
        return redirect("settings")
    from apps.core import modules as _mod

    return render(
        request,
        "tenant/settings.html",
        {
            "form": form,
            "nav": "settings",
            "opening_hours_rows": _opening_hours_rows(request.tenant),
            # W4-2: гейт нерелевантных полей по модулю (скрытие ТОЛЬКО CSS — поля
            # остаются в DOM, иначе Save затрёт, урок W0). Лояльность → voucher/
            # auto-redeem; зона обслуживания → Handwerker(jobs)/доставка(orders).
            "settings_show_loyalty": _mod.is_module_active(request.tenant, "loyalty"),
            "settings_show_service_area": _mod.is_module_active(request.tenant, "jobs")
            or _mod.is_module_active(request.tenant, "orders"),
            # X5-4: перекрёстная ссылка «часы бизнеса ↔ расписание слотов записи»
            # (владелец правил часы и не понимал, почему на витрине нет слотов —
            # это разные вещи; фидбэк 2026-07-30).
            "settings_show_booking_hint": _mod.is_module_active(request.tenant, "booking"),
            # Д3-2: вход «Mit Google abgleichen» — экран только владельцу, нужен GBP.
            "settings_gbp_connected": _gbp_hours_link(request.user),
        },
    )


def _gbp_hours_link(user) -> bool:
    from apps.core.permissions import has_perm
    from apps.publishing.models import Channel

    config = (
        Channel.objects.filter(type=Channel.GOOGLE_BUSINESS)
        .values_list("config", flat=True)
        .first()
    )
    if not (isinstance(config, dict) and config.get("refresh_token") and config.get("location")):
        return False
    return has_perm(user, "kanaele.edit")


def save_payment_settings(request) -> list[str]:
    """W4-3: POST-диспетчер оплаты/доставки — секция сохраняется ТОЛЬКО при своём
    скрытом сентинеле `sec_*` (рендерится лишь когда секция показана → скрытая секция
    не затирает свои поля, guard потери). ОБЩИЙ для экрана `payment_settings` и слайда
    мастера «Zahlung» (AB6.2 payment); та же логика записи, что у старых экранов."""
    from apps.billing.views import save_stripe_methods
    from apps.orders.views import (
        save_delivery,
        save_gift_wrap,
        save_invoice_b2b,
        save_pickup_slots,
        save_prepay,
        save_vorkasse,
    )

    tenant = request.tenant
    if request.POST.get("sec_stripe"):
        save_stripe_methods(tenant, request)
    if request.POST.get("sec_prepay"):
        save_prepay(tenant, request)
    errors: list[str] = []
    if request.POST.get("sec_vorkasse"):
        errors += save_vorkasse(tenant, request)
    if request.POST.get("sec_delivery"):
        save_delivery(tenant, request)
    # SH-23: счёт юрлицу (Kauf auf Rechnung) — свой сентинел.
    if request.POST.get("sec_invoice"):
        save_invoice_b2b(tenant, request)
    # KA-W1: время самовывоза — свой сентинел (секция доставки не затирает его).
    if request.POST.get("sec_pickup_slots"):
        save_pickup_slots(tenant, request)
    if request.POST.get("sec_gift_wrap"):  # FB-34.D3
        errors += save_gift_wrap(tenant, request)
    # FB-30.12b: подвид «оплаты на месте» и «auch bei Lieferung».
    if request.POST.get("sec_on_site"):
        save_on_site(tenant, request)
    return errors


def save_on_site(tenant, request) -> None:
    """FB-30.12b: точечная запись подвида `site_config["payment_on_site"]` (остальные
    ключи конфига не трогаем; `delivery` — наследство 30.12, остаётся как было)."""
    from apps.core import payment_methods as pm
    from apps.tenants import siteconfig

    # FB-30.13: «bei Lieferung» задаётся в способах доставки — прежнее значение не трогаем
    delivery = pm.on_site_settings(tenant)["delivery"]
    raw = {"kind": request.POST.get("on_site_kind", ""), "delivery": delivery}
    value = siteconfig.normalize_payment_on_site(raw)
    from django.db import transaction

    from apps.tenants.models import Tenant

    # Ревью 12b: конфиг перечитывается под блокировкой — параллельная запись
    # конструктора или черновика «Seitenaufbau» не затирается снимком начала запроса.
    with transaction.atomic():
        fresh = Tenant.objects.select_for_update().get(pk=tenant.pk)
        config = dict(fresh.site_config or {})
        config["payment_on_site"] = value
        fresh.site_config = config
        fresh.save(update_fields=["site_config", "updated_at"])
    tenant.site_config = config


def _pickup_slots_ctx(tenant) -> dict:
    from apps.orders import pickup_slots
    from apps.tenants import openinghours

    cfg = pickup_slots.config(tenant)
    return {
        "on": bool(cfg),
        "cfg": cfg or {"step": 30, "capacity": 0, "lead": 60, "days": 7},
        "has_hours": bool(
            openinghours.normalize(getattr(tenant, "opening_hours_structured", None))
        ),
    }


def payment_settings_context(request) -> dict:
    """W4-3: контекст формы оплаты/доставки (GET) — ОБЩИЙ для экрана `payment_settings`
    и слайда мастера «Zahlung» (партиал `_payment_fields.html`/`_payment_connect.html`)."""
    from apps.billing import connect
    from apps.billing.views import STRIPE_METHOD_CHOICES
    from apps.core import iban as iban_mod
    from apps.core import modules as _mod
    from apps.core.roles import is_owner
    from apps.orders.views import GIFT_WRAP_INPUT_KEY, _zone_rows

    tenant = request.tenant

    def _eur(cents):
        return f"{(cents or 0) / 100:.2f}"

    from apps.orders import shipping_views as _ship_views
    from apps.tenants import siteconfig

    wrap = siteconfig.normalize_gift_wrap((tenant.site_config or {}).get("gift_wrap"))
    return {
        # SHP-3: способы доставки (список на вкладке «Lieferung & Abholung»)
        **_ship_views.list_context(request.tenant),
        "orders_active": _mod.is_module_active(tenant, "orders"),
        # SH-24: доставка настраивается и у архетипов на jobs (кейтеринг).
        "jobs_active": _mod.is_module_active(tenant, "jobs"),
        # SH-23: счёт юрлицу — тумблер, срок оплаты, удержание по Vorkasse.
        "invoice_b2b_enabled": tenant.invoice_b2b_enabled,
        "invoice_terms_days": tenant.invoice_terms_days,
        "vorkasse_hold_days": tenant.vorkasse_hold_days,
        # Stripe-Connect + Zahlarten (E7-3).
        "connect_configured": connect.is_connect_configured(),
        "connected": bool(tenant.stripe_connect_id),
        "payments_enabled": tenant.payments_enabled,
        "method_choices": STRIPE_METHOD_CHOICES,
        "selected_methods": set(getattr(tenant, "stripe_payment_methods", None) or []),
        # Vorkasse + Bank.
        "vorkasse_enabled": tenant.vorkasse_enabled,
        "bank_holder": tenant.bank_holder,
        "bank_iban": tenant.bank_iban,
        # KA-H2: реквизиты правит только владелец; сотрудник видит маску.
        "can_edit_bank": is_owner(request.user),
        "bank_iban_masked": iban_mod.mask_iban(tenant.bank_iban),
        "bank_bic": tenant.bank_bic,
        # Abholung/Prepay.
        "orders_prepay": tenant.orders_prepay,
        # Lieferung/Versand (значения в €, как order_list).
        "delivery_enabled": tenant.delivery_enabled,
        "delivery_fee_eur": _eur(tenant.delivery_fee_cents),
        "delivery_free_eur": _eur(tenant.delivery_free_cents),
        "delivery_min_eur": _eur(tenant.delivery_min_cents),
        "delivery_area": tenant.delivery_area,
        "pickup_min_eur": _eur(tenant.pickup_min_cents),
        # KA-W1: время самовывоза — сохранённая настройка (None = выключено) и
        # предупреждение «без часов работы окон нет».
        "pickup_slots": _pickup_slots_ctx(tenant),
        "gift_wrap": wrap,  # FB-34.D3
        # Непринятая цена — один раз обратно в поле (None — ошибки не было).
        "gift_wrap_input": (
            request.session.pop(GIFT_WRAP_INPUT_KEY, None) if request.method == "GET" else None
        ),
        "gift_wrap_eur": f"{wrap['price_cents'] / 100:.2f}".replace(".", ",") if wrap else "",
        "delivery_restrict_to_zones": tenant.delivery_restrict_to_zones,
        "delivery_zone_rows": _zone_rows(tenant),
        "pickup_locations_text": "\n".join(
            f"{p['name']} | {p['address']}".rstrip(" |")
            for p in getattr(tenant, "pickup_points", [])
        ),
    }


@login_required
def payment_settings(request):
    """W4-3: единый экран «Zahlung & Versand» — свод оплаты/доставки, раньше размазанных
    по 3 экранам (Stripe-Zahlarten billing, Vorkasse/Lieferung/Abholung orders).

    Одна форма, один Save. POST диспатчит на извлечённые save-хелперы через
    `save_payment_settings`; контекст — `payment_settings_context`. Оба переиспользуются
    в слайде мастера «Zahlung». Старые экраны billing-payments/orders-settings живы.
    """
    ctx = payment_settings_context(request)
    # UX-D D9: вкладки «Zahlung» и «Lieferung & Abholung» (одна форма на вкладку;
    # сентинелы sec_* пишут только секции этой вкладки — другая не затирается).
    has_delivery = ctx["orders_active"] or ctx["jobs_active"]
    tab = (request.POST if request.method == "POST" else request.GET).get("tab", "")
    if tab not in ("zahlung", "lieferung") or (tab == "lieferung" and not has_delivery):
        tab = "zahlung"
    if request.method == "POST":
        errors = save_payment_settings(request)
        for error in errors:
            messages.error(request, error)
        if not errors:
            messages.success(request, _("Gespeichert."))
        url = reverse("payment-settings")
        return redirect(f"{url}?tab=lieferung" if tab == "lieferung" else url)
    if tab == "zahlung":
        # FB-30.12b: вкладка «Zahlung» — карточками (макет 7); мастер — прежними секциями.
        from apps.core import payment_cards

        ctx.update(
            payment_cards.cards_context(
                request.tenant, ctx, payment_cards.art_from(request.GET.get("art"))
            )
        )
    return render(
        request,
        "tenant/payment_settings.html",
        {"nav": "payments", "pay_tab": tab, "has_delivery": has_delivery, **ctx},
    )


@login_required
def finder_settings(request):
    """FD-3-lite: кабинет Finder — тумблер опции + предпросмотр дерева вопросов.

    Finder — ОПЦИЯ витрины (решение владельца 2026-07-18): страница /finder/
    отвечает 404, пока не включено. Targeted-write: пишем только `enabled` —
    кастом-вопросы (полный редактор FD-3) не трогаются. Превью показывает
    актуальное дерево (кастом → пресет архетипа)."""
    from apps.core import finder as finder_mod
    from apps.tenants import siteconfig

    tenant = request.tenant
    kind = finder_mod.primary_kind(tenant)
    # FD-3: тип slug-маппинга по primary-kind (events — только words/price:
    # у Event category — CharField, slug-скоринг не работает — селектор скрыт).
    slug_field = {"product": "category", "service": "collection", "stay": "collection"}.get(
        kind, ""
    )
    if request.method == "POST":
        action = request.POST.get("action", "")
        # FD-3: собрать сырой questions-dict — normalize_finder валидирует
        # (капы 6×8×10, дроп мусора, presence-minimal).
        questions = (
            _finder_questions_from_post(request.POST, slug_field)
            if action == "save_questions"
            else None
        )

        def mutate(row):
            stored = row.site_config.get("finder")
            fnd = dict(stored) if isinstance(stored, dict) else {}
            if action == "save_questions":
                # enabled НЕ трогаем (замок toggle_preserves_custom_questions);
                # пусто → normalize снимет ключ, возврат к пресету архетипа
                fnd["questions"] = questions
            elif action == "load_preset":
                # «Branchen-Vorlage laden» — пресет как стартовая точка редактирования.
                fnd["questions"] = finder_mod.preset_tree(row)
            else:  # FD-3-lite: тумблер опции
                fnd["enabled"] = bool(request.POST.get("enabled"))
            # W9-3: targeted-write узла finder (normalize_finder валидирует: капы,
            # дроп мусора, presence-minimal) — без пересборки полного конфига.
            config_write.put(row.site_config, siteconfig.normalize_finder(fnd), "finder")

        config_write.update_config(tenant, mutate)
        messages.success(request, _("Vorlage geladen.") if action == "load_preset" else _("Saved."))
        return redirect("finder-settings")
    # FD-3: живые slug-опции для селектора маппинга (не свободный ввод —
    # мёртвый slug молча даёт 0 совпадений; принцип LS-3).
    slug_options = []
    if slug_field == "category":
        from apps.catalog.models import Category

        slug_options = list(Category.objects.values_list("slug", "name")[:100])
    elif slug_field == "collection":
        from apps.collections.models import Collection

        slug_options = list(Collection.objects.values_list("slug", "name")[:100])
    cfg_now = siteconfig.normalize(tenant.site_config)
    custom_questions = (cfg_now.get("finder") or {}).get("questions") or []
    return render(
        request,
        "tenant/finder_settings.html",
        {
            "nav": "finder",
            "finder_enabled": finder_mod.enabled(tenant),
            "tree": finder_mod.tree_for(tenant),
            "has_kind": bool(kind),
            # FD-3: редактор — существующие кастом-вопросы + пустые слоты.
            "finder_editor_rows": _finder_editor_rows(custom_questions),
            "finder_has_custom": bool(custom_questions),
            "finder_slug_field": slug_field,
            "finder_slug_options": slug_options,
        },
    )


def _finder_questions_from_post(post, slug_field):
    """FD-3: сырой questions-список из индексированных полей формы (q_<i>_… /
    q_<i>_chip_<j>_…). Пустые слоты пропускаются; key автогенерятся slugify с
    суффиксом при коллизии; капы/валидацию делает normalize_finder."""
    from django.utils.text import slugify

    from apps.tenants import siteconfig

    def uniq(base, used, fallback):
        key = slugify(base)[:40] or fallback
        candidate, n = key, 2
        while candidate in used:
            candidate, n = f"{key[:36]}-{n}", n + 1
        used.add(candidate)
        return candidate

    rows = []
    used_q = set()
    for i in range(siteconfig._MAX_FINDER_QUESTIONS):
        qlabel = (post.get(f"q_{i}_label") or "").strip()
        if not qlabel:
            continue
        try:
            pos = int(post.get(f"q_{i}_pos", "") or i)
        except (TypeError, ValueError):
            pos = i
        chips = []
        used_c = set()
        for j in range(siteconfig._MAX_FINDER_CHIPS):
            clabel = (post.get(f"q_{i}_chip_{j}_label") or "").strip()
            if not clabel:
                continue
            match = {}
            words = [
                w.strip() for w in (post.get(f"q_{i}_chip_{j}_words") or "").split(",") if w.strip()
            ]
            if words:
                match["words"] = words
            slug = (post.get(f"q_{i}_chip_{j}_slug") or "").strip()
            if slug and slug_field:
                match[slug_field] = slug
            for pf in ("price_min", "price_max"):
                raw = (post.get(f"q_{i}_chip_{j}_{pf}") or "").replace(",", ".").strip()
                if raw:
                    match[pf] = raw
            chips.append(
                {"key": uniq(clabel, used_c, f"chip-{j + 1}"), "label": clabel, "match": match}
            )
        if chips:
            rows.append(
                (
                    pos,
                    {
                        "key": uniq(qlabel, used_q, f"frage-{i + 1}"),
                        "label": qlabel,
                        "chips": chips,
                    },
                )
            )
    rows.sort(key=lambda r: r[0])
    return [q for _p, q in rows]


def _finder_editor_rows(custom_questions):
    """FD-3: слоты формы — существующие кастом-вопросы + 1 пустой (до капа);
    у вопроса — его чипы + 2 пустых слота (до капа). Без JS: «добавить ещё» =
    сохранить и открыть снова (слоты дорастают)."""
    from apps.tenants import siteconfig

    rows = []
    for i in range(siteconfig._MAX_FINDER_QUESTIONS):
        q = custom_questions[i] if i < len(custom_questions) else None
        if q is None and i > len(custom_questions):
            break  # ровно один пустой слот после существующих
        chips = list((q or {}).get("chips") or [])
        chip_rows = []
        for j in range(siteconfig._MAX_FINDER_CHIPS):
            c = chips[j] if j < len(chips) else None
            if c is None and j > len(chips) + 1:
                break  # два пустых чип-слота
            match = (c or {}).get("match") or {}
            chip_rows.append(
                {
                    "j": j,
                    "label": (c or {}).get("label", ""),
                    "words": ", ".join(match.get("words") or []),
                    "slug": match.get("collection") or match.get("category") or "",
                    "price_min": match.get("price_min", ""),
                    "price_max": match.get("price_max", ""),
                }
            )
        rows.append({"i": i, "label": (q or {}).get("label", ""), "chips": chip_rows})
    return rows


@login_required
def languages_view(request):
    """L2 (Волна L): кабинет «Sprachen» — какие языки витрины включены + дефолт.

    Владелец включает подмножество языков из системного реестра `settings.LANGUAGES`
    (что вообще есть в платформе) и выбирает дефолтный. Пишет `Tenant.enabled_locales`
    / `default_locale` (без миграции — поля уже есть). Витрина/оверлей/переключатель
    сразу отражают это через резолвер `Tenant.active_locales` (L1). Генерик по N
    локалям — новая локаль в реестре появляется здесь без правки кода. Инварианты:
    минимум один язык включён; дефолт ∈ включённые.
    """
    tenant = request.tenant
    if request.method == "POST":
        if save_languages(request):
            messages.success(request, _("Saved."))
            return redirect("languages")
        messages.error(request, _("Please enable at least one language."))
    return render(
        request,
        "tenant/languages.html",
        {"languages": languages_context(tenant), "nav": "languages"},
    )


def save_languages(request) -> bool:
    """L2/AB6.2-lang: сохранить включённые языки витрины + дефолт из POST
    (`locales` чекбоксы + `default_locale`). ОБЩИЙ для кабинета «Sprachen» и слайда
    мастера. Инварианты: минимум один язык; дефолт ∈ включённые. False = ничего
    не выбрано (настройки не тронуты)."""
    registry = [code for code, _label in settings.LANGUAGES]
    # Порядок — как в реестре (стабильно), дубли/не-реестр отфильтрованы.
    chosen = set(request.POST.getlist("locales"))
    enabled = [code for code in registry if code in chosen]
    if not enabled:
        return False
    default = request.POST.get("default_locale", "")
    if default not in enabled:
        default = enabled[0]  # инвариант: дефолт ∈ включённые
    tenant = request.tenant
    tenant.enabled_locales = enabled
    tenant.default_locale = default
    tenant.save(update_fields=["enabled_locales", "default_locale"])
    return True


def languages_context(tenant) -> list[dict]:
    """L2/AB6.2-lang: языки реестра как [{code,label,enabled,is_default}] — общий
    контекст кабинета «Sprachen» и слайда мастера."""
    registry = [code for code, _label in settings.LANGUAGES]
    lang_names = dict(settings.LANGUAGES)
    current = set(tenant.active_locales)
    return [
        {
            "code": code,
            "label": lang_names.get(code, code.upper()),
            "enabled": code in current,
            "is_default": code == tenant.default_locale,
        }
        for code in registry
    ]


def _lite_impressum_missing(tenant):
    from apps.core.lite_cabinet import impressum_missing

    return impressum_missing(tenant)


@login_required
@perm_required(view_perms.FLOOR)
def legal_docs_view(request):
    """L5/E-2: кабинет «Recht & Steuern» — налоговые и Impressum-реквизиты.

    M21.10: сами правовые тексты (LegalDoc) правятся в «Website › Seiten»
    (`legal-page-edit`); здесь — ссылки на них.
    """
    from apps.core.models import LegalDoc
    from apps.finance import ustva

    tenant = request.tenant
    if request.method == "POST":
        # W9-5: реквизиты (USt-IdNr./Steuernummer/§19/Register/Verantwortlicher)
        # переехали сюда из «Mein Geschäft» — свой сентинел + update_fields
        # (единственный писатель; форма настроек их больше не содержит).
        if request.POST.get("sec_steuer"):
            tenant.vat_id = request.POST.get("vat_id", "").strip()[:32]
            tenant.tax_number = request.POST.get("tax_number", "").strip()[:32]
            # KA-12 B2-8a: Soll/Ist/§ 19 одной группой; без поля (старая форма) —
            # прежний чекбокс Kleinunternehmer, режим не трогаем.
            # Пусто/чужое значение — § 19 не трогаем (иначе устаревшая форма молча
            # выключала бы Kleinunternehmer).
            if not ustva.apply_regime(tenant, request.POST.get("tax_regime", "")) and (
                "small_business" in request.POST
            ):
                tenant.small_business = bool(request.POST.get("small_business"))
            tenant.register_entry = request.POST.get("register_entry", "").strip()[:200]
            tenant.legal_responsible = request.POST.get("legal_responsible", "").strip()[:200]
            # KA-12 E7.1: структурные поля Impressum (те же, что в лёгком «Geschäft»).
            form = request.POST.get("legal_form", "")
            tenant.legal_form = form if form in dict(tenant.LEGAL_FORMS) else ""
            for f, n in (
                ("legal_representative", 200),
                ("register_court", 80),
                ("register_number", 40),
                ("chamber", 200),
                ("profession", 200),
            ):
                setattr(tenant, f, request.POST.get(f, "").strip()[:n])
            tenant.save(
                update_fields=[
                    "vat_id",
                    "tax_number",
                    "small_business",
                    "tax_regime",
                    "register_entry",
                    "legal_responsible",
                    "legal_form",
                    "legal_representative",
                    "register_court",
                    "register_number",
                    "chamber",
                    "profession",
                    "updated_at",
                ]
            )
        # M21.10: правовые ТЕКСТЫ правятся в «Website › Seiten» (legal-page-edit,
        # единственный писатель legal.save_legal_doc). Старые поля doc_* из
        # закешированной формы здесь игнорируются — ничего не пишут и не удаляют.
        messages.success(request, _("Saved."))
        return redirect("legal-docs")
    kinds = [{"kind": kind, "label": label} for kind, label in LegalDoc.KIND_CHOICES]
    return render(
        request,
        "tenant/legal_docs.html",
        {
            "kinds": kinds,
            "nav": "legal-docs",
            "steuer": tenant,
            "tax_regimes": ustva.REGIME_CHOICES,
            "tax_regime": ustva.regime_of(tenant),
            "legal_forms": tenant.LEGAL_FORMS,
            "impressum_missing": _lite_impressum_missing(tenant),
        },
    )


def _upload_photos(request, *, folder: str, cap: int, read, write) -> None:
    """Добавить загруженные фото (`images`) в список конфига (32b2): файлы сохраняются ДО
    блокировки строки, потолок `cap` проверяется под ней по свежему списку, не поместившиеся файлы
    удаляются. `read(cfg)` отдаёт список, `write(cfg, список)` кладёт его обратно."""
    from django.core.exceptions import ValidationError

    from apps.catalog.images import save_product_image

    files = request.FILES.getlist("images")
    if not files:
        return
    refs = []
    for f in files[:cap]:
        try:
            refs.append(save_product_image(f, folder=folder))
        except ValidationError as exc:
            messages.error(request, f"{f.name}: {'; '.join(exc.messages)}")
    extra = []

    def change(cfg):
        rows = list(read(cfg) or [])
        room = max(cap - len(rows), 0)
        extra.extend(refs[room:])
        if not refs[:room]:
            return config_write.SKIP
        rows += [{**ref, "sort_order": len(rows) + i} for i, ref in enumerate(refs[:room])]
        write(cfg, rows)
        return cfg

    _studio_update(request, change)
    for ref in extra:
        _drop_photo_file(request.tenant, ref)
    if extra or len(files) > cap:
        messages.info(request, _("Galerie-Limit erreicht."))
    if len(refs) > len(extra):
        messages.success(request, _("Bilder hochgeladen."))


def _delete_photo(request, image_id: str, *, read, write) -> None:
    """Убрать фото из списка конфига; файл удаляется только после фиксации записи (32b2)."""
    removed = []

    def change(cfg):
        rows = read(cfg) or []
        removed.extend(ref for ref in rows if ref.get("id") == image_id)
        if not removed:
            return config_write.SKIP
        write(cfg, [ref for ref in rows if ref.get("id") != image_id])
        transaction.on_commit(lambda: _drop_photo_file(request.tenant, removed[-1]), robust=True)
        return cfg

    _studio_update(request, change)
    if removed:
        messages.success(request, _("Bild gelöscht."))


def _write_gallery(cfg: dict, rows: list) -> None:
    cfg["gallery"] = rows


def _upload_gallery_images(request) -> None:
    """Сохранить загруженные фото в site_config['gallery'] (M20 ⑤b).

    Переиспользуем catalog.images.save_product_image (валидация Pillow + storage);
    галерея — FileRef-список в site_config, как Product.images.
    """
    from apps.tenants import siteconfig

    _upload_photos(
        request,
        folder="gallery",
        cap=siteconfig._MAX_GALLERY,
        read=lambda cfg: cfg.get("gallery"),
        write=_write_gallery,
    )


def _delete_gallery_image(request, image_id: str) -> None:
    """Удалить одно фото галереи (из storage + site_config)."""
    _delete_photo(request, image_id, read=lambda cfg: cfg.get("gallery"), write=_write_gallery)


@login_required
def site_view(request):
    """W11-5 (Website-свод): страница «Site» умерла — Studio единственный вход.

    Её функции переехали в билдер: quick-start (шаблоны + демо) — область
    «Schnellstart» рейки, фон баннера/быстрый заказ — форма билдера, видео
    галереи — область «Медиа», контент-секции и галерея были общими и раньше.
    Остаётся 302 с переносом GET (прецедент W10-6): старые ссылки/закладки живы.
    """
    from django.http import HttpResponseRedirect
    from django.urls import reverse

    qs = request.GET.urlencode()
    return HttpResponseRedirect(reverse("site-home") + (f"?{qs}" if qs else ""))


# SE-9c → UC1-3: иконки секций переехали в реестр (siteconfig.SECTION_ICONS —
# KEYS+LABELS+ICONS вместе); вьюха читает их через siteconfig. Дефолт — 🧩.


#: STU-7: сколько символов допускаем в значении параметра, задающего страницу
#: (слаг группы акций). Кап — против абсурдного адреса, а не против атаки: origin
#: уже удержан требованием ведущего «/» и пустых scheme/netloc.
_PREVIEW_QUERY_VALUE_MAX = 120


def _hits_deny_zone(path: str) -> bool:
    """Попадает ли путь в DENY-зону кабинета (killswitch канвы T-6) ПОСЛЕ нормализации.

    Сравнение по сырой строке дырявое: браузер приводит адрес к каноническому виду сам,
    поэтому `/%64ashboard/site/home/`, `/a/../dashboard/site/home/` и `/./dashboard/...`
    не совпадали с префиксом, но грузились в кадр как страница кабинета — XFO DENY,
    мёртвая канва. (Дыра пред-существующая, класс тот же, что закрытый пробельный обход:
    urlsplit режет таб/CR/LF, а эти формы — нет.) Проверяем ВСЕ формы, до которых адрес
    может свернуться: как есть, после %-декодирования и после снятия dot-сегментов.
    """
    from posixpath import normpath
    from urllib.parse import unquote

    from apps.core.middleware import StorefrontFrameOptionsMiddleware

    forms = {path}
    try:
        forms.add(unquote(path))
    except Exception:  # pragma: no cover — unquote на str не бросает, но контракт узкий
        pass
    for form in list(forms):
        if form.startswith("/"):
            # normpath снимает «..»/«.» и схлопывает слэши; хвостовой слэш не важен —
            # префиксы DENY-зоны оканчиваются на «/», поэтому сверяем и с ним.
            collapsed = normpath(form)
            forms.add(collapsed)
            forms.add(collapsed + "/")
    return any(f.startswith(StorefrontFrameOptionsMiddleware._BLOCK_PREFIXES) for f in forms)


def _safe_preview_page(raw):
    """T-6.1: стартовая страница канвы из ?page= (deep-link «Edit design» с витрины).

    Только внутренний path витрины: абсолютные URL/схемы, протокол-relative
    (``//…``), бэкслэши и DENY-зона кабинета (killswitch канвы, см. T-6)
    откатываются на главную.

    STU-7: параметры, ЗАДАЮЩИЕ страницу (`studio_pages.PAGE_QUERY_KEYS` — сегодня
    `?gruppe=` страницы группы акций), сохраняются. Раньше query срезался целиком, и
    группа акций была недостижима адресом, а живая перерисовка черновика сбрасывала
    владельца на обзор. Всё остальное отбрасываем сознательно: фильтры посетителя
    страницу не адресуют, а служебные `preview`/`look`/`bundle` подменили бы вид
    канвы (stateless-превью ST-1b) втихую. Фрагмент отбрасывается всегда.
    """
    from urllib.parse import parse_qsl, urlencode, urlsplit

    from apps.core import studio_pages

    raw = raw or ""
    if "\\" in raw:
        return "/"
    try:
        parts = urlsplit(raw)
    except ValueError:
        # `//[` и подобные незакрытые IPv6-скобки: urlsplit БРОСАЕТ, а не разбирает.
        # Старая проверка по сырой строке бросить не могла, и без этого перехвата
        # `?page=//[` отдавал бы 500 на самом билдере (и на редиректе после вставки
        # блока — уже сохранённого). Контракт функции: что угодно подозрительное → «/».
        return "/"
    path = parts.path
    if (
        parts.scheme
        or parts.netloc
        or not path.startswith("/")
        or path.startswith("//")
        or _hits_deny_zone(path)
    ):
        return "/"
    keep, seen = [], set()
    for key, value in parse_qsl(parts.query):
        value = (value or "").strip()
        if (
            key not in studio_pages.PAGE_QUERY_KEYS
            or key in seen
            or not value
            or len(value) > _PREVIEW_QUERY_VALUE_MAX
        ):
            continue
        seen.add(key)
        keep.append((key, value))
    return f"{path}?{urlencode(keep)}" if keep else path


def _redirect_builder(request, block_id: str = ""):
    """UC6-7b: возврат в билдер ПОСЛЕ действия инсертера — канва открывается на той
    же странице, где вставляли (page_path из POST → ?page= deep-link, см. T-6.1).

    STU-12e: `block_id` (вставленный блок) уезжает как `?block=` — билдер откроет его
    настройки сразу. Без этого владелец после вставки искал новый блок в списке руками.
    """
    from urllib.parse import quote

    from django.urls import reverse

    page_path = _safe_preview_page(request.POST.get("page_path"))
    params = []
    if page_path != "/":
        params.append(f"page={quote(page_path)}")
    if block_id:
        params.append(f"block={quote(block_id)}")
    base = reverse("site-home")
    return redirect(f"{base}?{'&'.join(params)}" if params else base)


#: FB-33 M7d-fs: ключи строки встроенной секции, которые прежде писала группа «Feinschliff».
_STUDIO_VIEW_KEYS = ("hidden_on", "style", "font", "layout", "img_h", "tile_info", "visual")
#: Имена полей той группы (`<имя>_<ключ секции>`); `img_h_categories`/`tile_*_categories` — у категорий.
_STUDIO_VIEW_FIELDS = (
    "layout_preset",
    "cols",
    "mobile",
    "tablet",
    "balance",
    "scroll",
    "tail",
    "grid_rows",
    "speed",
    "style",
    "font",
    "hide_mobile",
    "hide_tablet",
    "hide_desktop",
    "visual_radius",
    "visual_radius_px",
    "visual_shadow",
    "visual_bg_on",
    "visual_bg",
    "visual_padding",
)
_STUDIO_VIEW_CATEGORY_FIELDS = (
    "img_h_categories",
    "tile_price_categories",
    "tile_count_categories",
)


def _studio_view_from_post(post, key: str, stored: dict) -> dict:
    """FB-33 M7d-fs: вид встроенной секции из формы Студии. Группы «Feinschliff» в форме нет:
    ни одного её поля в POST — вид «как сохранено» (грабля W0: «поля нет» не значит «сбросить»).
    Поля прислала форма старой вкладки (до деплоя) — разбор прежний: что не отмечено, то снято
    (кроме «скрыть на…» — стопка 23, 23h)."""
    from apps.tenants import siteconfig

    out = {k: copy.deepcopy(stored[k]) for k in _STUDIO_VIEW_KEYS if k in stored}
    names = [f"{f}_{key}" for f in _STUDIO_VIEW_FIELDS]
    if key == "categories":
        names += list(_STUDIO_VIEW_CATEGORY_FIELDS)
    if not any(n in post for n in names):
        return out
    for k in _STUDIO_VIEW_KEYS:
        out.pop(k, None)
    # FB-33 ст.23 23h (Л71): «скрыть на…» правит только окно блока («Zeigen auf») — `hide_*`
    # старой вкладки не читаются, сохранённое остаётся (и слияние берёт его из сохранённой
    # строки, `site_schema._OWNED_FIELDS`)
    if "hidden_on" in stored:
        out["hidden_on"] = copy.deepcopy(stored["hidden_on"])
    out["style"] = post.get(f"style_{key}", "")
    out["font"] = post.get(f"font_{key}", "")
    if key in siteconfig.GRID_SECTION_DEFAULTS:
        preset = post.get(f"layout_preset_{key}", "")
        lay = {"preset": preset} if preset in siteconfig.LAYOUT_PRESETS else {}
        for fld in ("cols", "mobile", "tablet"):
            v = post.get(f"{fld}_{key}", "")
            if v != "":
                lay[fld] = v
        # FB-30: вид «N в строке» и число колонок — одно значение (сменили вид — он задаёт колонки)
        if "cols" in lay and preset in siteconfig.LAYOUT_PRESETS:
            was = stored.get("layout") or {}
            stored_view = siteconfig.preset_for_cols(was.get("preset"), was.get("cols"))
            if preset != stored_view:
                lay.pop("cols", None)
            else:
                lay["preset"] = siteconfig.preset_for_cols(preset, lay["cols"]) or preset
        for fld in ("balance", "scroll"):
            if post.get(f"{fld}_{key}") == "on":
                lay[fld] = True
        if post.get(f"tail_{key}", "") in siteconfig._LAYOUT_TAILS:
            lay["tail"] = post.get(f"tail_{key}")
        for _fld, _key in (("grid_rows", "rows"), ("speed", "speed")):
            _v = (post.get(f"{_fld}_{key}", "") or "").strip()
            if _v:
                lay[_key] = _v
        if lay:
            out["layout"] = lay
    if key == "categories":
        if post.get("img_h_categories", ""):
            out["img_h"] = post.get("img_h_categories")
        ti = [
            name
            for name, field in (
                ("price", "tile_price_categories"),
                ("count", "tile_count_categories"),
            )
            if post.get(field) == "on"
        ]
        if ti:
            out["tile_info"] = ti
    raw_px = post.get(f"visual_radius_px_{key}")
    if raw_px not in (None, ""):
        try:
            radius = max(0, min(24, int(raw_px)))
        except (TypeError, ValueError):
            radius = 0
    else:
        radius = 16 if post.get(f"visual_radius_{key}") == "on" else 0
    out["visual"] = {
        "radius": radius,
        "shadow": post.get(f"visual_shadow_{key}") == "on",
        "background": (
            post.get(f"visual_bg_{key}", "") if post.get(f"visual_bg_on_{key}") == "on" else ""
        ),
        "padding": post.get(f"visual_padding_{key}", ""),
    }
    return out


def _add_block_fetch_response(request, new_id, host):
    """UC6-7c-2: JSON-ответ инсертера-без-перезагрузки — HTML строки нового C-блока
    (тот же партиал `_cb_row.html`, что и в форме) для вставки в редактор без
    навигации. Только для хостов страниц (host); главная/ошибка → {ok:false} (клиент
    откатывается на форм-POST с перезагрузкой). Блок уже сохранён в add_block."""
    from django.http import JsonResponse
    from django.template.loader import render_to_string

    from apps.tenants import siteconfig

    if not new_id or not host:
        return JsonResponse({"ok": False})
    cfg = siteconfig.normalize(request.tenant.site_config)
    # LB-2: нумерация как у формы — с маркером основного списка (неявный — первым).
    container = [
        s
        for s in siteconfig.main_list_sequence(host, (cfg.get("page_blocks") or {}).get(host, []))
        if siteconfig.is_main_marker(s) or s.get("id")  # FB-31 P3: строки осей не считаем
    ]
    row, order = None, 1
    for i, s in enumerate(container, start=1):
        if s.get("id") == new_id:
            row, order = s, i
            break
    if row is None:
        return JsonResponse({"ok": False})
    b = {
        "id": row["id"],
        "type": row["key"],
        "enabled": row["enabled"],
        "data": row["data"],
        "order": order,
        "width": row.get("width", "contained"),
        "pos": row.get("pos", ""),
        "newline": bool(row.get("newline")),
        "visual": row.get("visual") or {},
    }
    row_html = render_to_string(
        "tenant/_cb_row.html",
        {
            "b": b,
            "pb_page": host,
            **_cblock_row_lists(request),
            # FB-22b: выбор цели у баннера — тот же список, что в меню
            "menu_target_options": _menu_target_options(request) if b["type"] == "banner" else [],
        },
        request=request,
    )
    from apps.core import site_schema

    return JsonResponse(
        {
            "ok": True,
            "id": new_id,
            "host": host,
            "row_html": row_html,
            # FB-27 R0: вставка без перезагрузки меняет структуру — форма получает новый отпечаток.
            "struct_hash": site_schema.structure_hash(request.tenant.site_config),
        }
    )


def _menu_target_options(request):
    from apps.tenants import menu as menu_mod

    return menu_mod.target_options(request.tenant)


def _menu_rows(items, options):
    """STU-16d: строки редактора меню Студии = узел + его ЦЕЛЬ для селекта.

    `target_value` — пара "<type>:<target>" (её же кладёт обратно JS). Узел, чья
    пара не встречается в реестре целей (внешняя ссылка/якорь из «Menü-Generator»),
    получает `target_unknown` — партиал добавит ему свою опцию, иначе селект
    показал бы «— Ziel wählen —» у РАБОЧЕГО пункта и пометил бы его незаполненным.
    """
    known = {o["value"] for o in options}
    rows = []
    for node in items:
        value = f"{node.get('type', '')}:{node.get('target', '')}"
        row = dict(node)
        row["target_value"] = value if value != ":" else ""
        row["target_unknown"] = bool(row["target_value"]) and value not in known
        row["target_raw"] = node.get("target") or node.get("type", "")
        rows.append(row)
    return rows


def _design_look_label(config: dict) -> str:
    """Читаемое имя применённого Look'а ("" — не применён ни один).

    Ключ `design.look` пишут apply_look/apply_bundle (ST-1b/DL-8); метку берём из
    реестра семейств, чтобы панель и экран оформления называли Look одинаково.
    """
    from apps.tenants import sitetemplates

    key = ((config.get("design") or {}).get("look") or "").strip()
    for fam in sitetemplates.LOOK_FAMILIES:
        if fam.get("key") == key:
            return fam.get("label") or key
    return key


# STU-19a: the gate moved to `page_settings` so the cabinet tab, the Studio and the
# AI helper read one function; the old name stays for existing callers/tests.
def _composition_gate(config: dict | None = None) -> dict[str, set[str]]:
    from apps.core import page_settings

    return page_settings.composition_gate(config)


def _catalog_pages_live(tenant) -> bool:
    """STU-19 review: catalog is a core module, but a "Nur Aktionen" shop has no
    catalog/cart pages — their Studio rows would be empty shells."""
    from apps.core.page_settings import type_active

    return type_active(tenant, "catalog")


def _structure_is_stale(request, posted_hash):
    """FB-27 R0: форма Студии открыта со структурой, которой в базе уже нет?

    Сверка и уборка черновика — в одной транзакции под блокировкой строки (вызванная
    внутри транзакции записи, блокировка держится до её конца): иначе сама ветка отказа перезаписала бы снимком то, что сохранили между чтением и записью.
    При отказе черновик Студии (сессия + `_draft*`) сбрасывается — он собран от
    устаревшей структуры и при следующем открытии вернул бы её в форму."""
    from apps.tenants.models import Tenant

    with transaction.atomic():
        row = Tenant.objects.select_for_update().only("site_config").get(pk=request.tenant.pk)
        fresh = row.site_config if isinstance(row.site_config, dict) else {}
        if posted_hash == site_schema_hash(fresh):
            return False
        if any(k.startswith("_draft") for k in fresh):
            cleaned = {k: v for k, v in fresh.items() if not k.startswith("_draft")}
            Tenant.objects.filter(pk=row.pk).update(site_config=cleaned)
    if hasattr(request, "session"):
        request.session.pop("site_preview_draft", None)
    messages.error(
        request,
        _(
            "Der Seitenaufbau wurde inzwischen an anderer Stelle geändert. "
            "Ihre Eingaben hier wurden nicht gespeichert – bitte erneut vornehmen."
        ),
    )
    return True


_HTX_FP = re.compile(r"[0-9a-f]{16}")


def _draft_htx(raw) -> dict:
    """S15-draft-fp: `_draft_htx` из строки конфига (или тела автосохранения) — {секция: отпечаток};
    чужие ключи и не-отпечатки отбрасываются, старый `_draft` без ключа даёт {} (Л4)."""
    value = raw.get("_draft_htx") if isinstance(raw, dict) else None
    if not isinstance(value, dict):
        return {}
    return {
        k: v
        for k, v in value.items()
        if k in home_texts.FIELDS and isinstance(v, str) and _HTX_FP.fullmatch(v)
    }


def _studio_keeps_structures(config: dict, current) -> dict:
    """FB-33 M6c1 (решения 10, 19): Студия хостов своих структур (объект, категория, группа
    акций) не правит — их блоки и оверлеи переводов берутся из сохранённой строки бизнеса
    `current` (прочитанной под блокировкой), а не из собранного конфига."""
    from apps.core import object_structure

    return object_structure.keep_structure_hosts(config, current or {})


def _studio_store(tenant, config: dict, current, *, update_fields=None) -> None:
    """FB-33 M6c1 ревью DR-M1: запись `site_config` Студии там, где строку уже держит сам
    вызывающий (главный Save, канва; прочие — `_studio_write` / `_studio_update`) — поддерево хостов своих структур всегда из `current` (замок AST)."""
    tenant.site_config = _studio_keeps_structures(config, current)
    tenant.save(update_fields=list(update_fields or ("site_config", "updated_at")))


def _guard_photos(config: dict, current) -> tuple[dict, list[str]]:
    """FB-33 31c1: правило адреса фото на нормализованном конфиге против строки бизнеса `current`,
    прочитанной под блокировкой. Хосты своих структур — сразу из `current` (31-ABR: запись всё равно
    берёт их оттуда, отказ по ним был бы ложным). Был отказ — конфиг нормализуется ещё раз (слайд
    или кейс без фото выпадает вместе со своими переводами). Возвращает (конфиг, места отказов)."""
    from apps.tenants import siteconfig

    config = _studio_keeps_structures(config, current)
    refused = siteconfig.guard_photo_urls(config, siteconfig.normalize(current))
    if refused:
        config = siteconfig.normalize(siteconfig.drop_photoless_rows(config))
    return config, refused


def _guard_draft_photos(tenant, draft: dict, current, where: str) -> tuple[dict, bool]:
    """FB-33 31c2: `_guard_photos` для черновика Студии (автосейв, восстановление, «Teilen»):
    отказ — INFO в журнал; акцент черновика (`_accent`), который `normalize` снимает, остаётся.
    `draft` не меняется. Возвращает (черновик, был ли отказ)."""
    guarded, refused = _guard_photos(copy.deepcopy(draft), current)
    if not refused:
        return draft, False
    if "_accent" in draft:
        guarded["_accent"] = draft["_accent"]
    logging.getLogger(__name__).info(
        "%s: photo urls refused for %s: %s", where, tenant.schema_name, refused
    )
    return guarded, True


def _studio_config(request) -> dict:
    """Конфиг бизнеса из начала запроса — СВОЯ копия, её можно менять на месте (32b2): `normalize`
    отдаёт слои `i18n.<язык>`, снимки истории и фото галерей по ссылке, и правка на месте изменила бы
    `request.tenant.site_config` — слияние в `_studio_write` сочло бы ключ нетронутым."""
    from apps.tenants import siteconfig

    return siteconfig.normalize(copy.deepcopy(request.tenant.site_config))


_ABSENT = object()


def _config_unit(config: dict, key: str) -> tuple:
    """Верхний ключ вместе со своими переводами: (значение, {язык: оверлей этого ключа})."""
    i18n = config.get("i18n") or {}
    return config.get(key, _ABSENT), {loc: ov[key] for loc, ov in i18n.items() if key in ov}


def _studio_merge(config: dict, base: dict, fresh: dict) -> dict:
    """FB-33 32b2: трёхстороннее слияние (все три — после `normalize`): ключ, который запрос не менял
    (`config` == `base`, начало запроса), — из свежей строки `fresh`; изменённый или удалённый
    запросом — из `config`.

    Единица — ключ вместе со своими `i18n.<язык>.<ключ>`: переводы списков и блоков лежат по позиции,
    взятые порознь они сели бы на чужие строки. Правки двух вкладок ВНУТРИ одного ключа слияние не
    спасает — для списков есть `_studio_update`. Ключ с блоками без `id` `normalize` меняет каждый раз
    (новый id) — он считается изменённым запросом, как и до слияния."""
    configs = (config, base, fresh)
    keys = [k for c in configs for k in c if k != "i18n"]
    keys += [k for c in configs for ov in (c.get("i18n") or {}).values() for k in ov]
    out, i18n = {}, {}
    for key in dict.fromkeys(keys):
        unit = _config_unit(config, key)
        value, overlays = _config_unit(fresh, key) if unit == _config_unit(base, key) else unit
        if value is not _ABSENT:
            out[key] = value
        for loc, overlay in overlays.items():
            i18n.setdefault(loc, {})[key] = overlay
    if i18n:
        out["i18n"] = i18n
    return out


def _studio_update(request, change) -> list[str]:
    """Правка конфига Студии на СВЕЖЕЙ строке бизнеса (32b2): `change(cfg)` получает её
    нормализованную копию под блокировкой, меняет и возвращает конфиг (`config_write.SKIP` — записи
    нет). Правила для `change` — как у `config_write.update_config`: без загрузки файлов и `messages`,
    файл удалять в `on_commit`.
    Хосты своих структур — из той же строки (DR-M2, SR-L1); правило адреса фото — против неё же
    (31c1): отказ виден владельцу одним «Ungültige URL.»; возвращает места отказов."""
    from apps.tenants import siteconfig

    refused: list[str] = []

    def mutate(row):
        config = change(siteconfig.normalize(copy.deepcopy(row.site_config)))
        if config is config_write.SKIP:
            return config
        config, places = _guard_photos(siteconfig.normalize(config), row.site_config)
        refused.extend(places)
        row.site_config = _studio_keeps_structures(config, row.site_config)

    config_write.update_config(request.tenant, mutate)
    if refused:
        logging.getLogger(__name__).info(
            "studio write: photo urls refused for %s: %s", request.tenant.schema_name, refused
        )
        messages.warning(request, siteconfig.photo_url_note(), fail_silently=True)
    return refused


def _studio_write(request, config: dict) -> list[str]:
    """Запись конфига Студии, собранного от начала запроса (`_studio_config`): ключи, которые запрос
    не менял, берутся из свежей строки (`_studio_merge`), остальное — `_studio_update`."""
    from apps.tenants import siteconfig

    own, base = siteconfig.normalize(config), _studio_config(request)
    return _studio_update(request, lambda fresh: _studio_merge(own, base, fresh))


def _refuse_structure_host(request) -> None:
    """FB-33 M6c1: отказ Студии на хосте своей структуры — понятной фразой, без внутреннего."""
    messages.info(
        request, _("Neue Blöcke, Breite und Inhalt der Blöcke stellen Sie im Seitenaufbau ein.")
    )


@login_required
def home_builder_view(request):
    """Конструктор главной (S2b): порядок/видимость блоков главной + тизеры
    архетипов. Отдельная страница — «подключать/выключать выведение блоков».

    Контент блоков (тексты hero/about, FAQ, галерея, цвета, шрифты, навигация)
    правится на «Site»; здесь — только композиция главной. Сохранение мёржит в
    текущий site_config (остальные настройки не затрагиваются).
    """
    from apps.core.seo import _dumps as _safe_json  # LOW: инлайн-<script>-safe JSON
    from apps.tenants import demo, siteconfig, sitetemplates, storefront

    # LAY-6a: редактор работает в ОДНОМ языке контента — том, что показан на канве.
    # Источник один (кука витрины), поэтому панель и кадр не могут разойтись.
    # Переключение: `?clang=<локаль>` → валидация по включённым локалям → кука →
    # возврат на тот же адрес без параметра (кадр перезагрузится уже с новой).
    if request.method == "GET" and "clang" in request.GET:
        params = request.GET.copy()
        want = (params.pop("clang") or [""])[-1]
        target = request.path + (("?" + params.urlencode()) if params else "")
        resp = redirect(target)
        if want in (getattr(request.tenant, "active_locales", None) or []):
            resp.set_cookie(settings.LANGUAGE_COOKIE_NAME, want, max_age=60 * 60 * 24 * 365)
        return resp
    content_loc = siteconfig.content_locale(request, request.tenant)

    if request.method == "POST":
        # M20e: медиа галереи — отдельные multipart-формы (upload/delete), общие
        # с «Site» хелперы; обрабатываем до основной формы композиции.
        if request.POST.get("action") == "upload_gallery":
            _upload_gallery_images(request)
            return _redirect_builder(request)
        if request.POST.get("action") == "delete_gallery_image":
            _delete_gallery_image(request, request.POST.get("image_id", ""))
            return _redirect_builder(request)
        # W11-5: видео галереи (перенос со страницы «Site») — targeted-write одним
        # ключом; early-return, чтобы форма области не проваливалась в main-save.
        if request.POST.get("action") == "save_gallery_video":
            cfg = _studio_config(request)
            cfg["gallery_video"] = request.POST.get("gallery_video", "").strip()
            _studio_write(request, cfg)
            messages.success(request, _("Gespeichert."))
            return _redirect_builder(request)
        # M1: лого бизнеса (multipart) — в шапку витрины.
        if request.POST.get("action") == "upload_logo":
            _save_logo(request)
            return _redirect_builder(request)
        if request.POST.get("action") == "delete_logo":
            _delete_logo(request)
            return _redirect_builder(request)
        # M2: слайды баннера (heroes[]) — создать/обновить/удалить/переставить (multipart).
        if request.POST.get("action") == "save_hero_slide":
            _save_hero_slide(request)
            return _redirect_builder(request)
        if request.POST.get("action") == "delete_hero_slide":
            _delete_hero_slide(request)
            return _redirect_builder(request)
        if request.POST.get("action") == "move_hero_slide":
            _move_hero_slide(request)
            return _redirect_builder(request)
        # M3: обложка раздела (archetypes[key].hero_image) — загрузка прямо из билдера.
        if request.POST.get("action") == "upload_cover_hero":
            _upload_cover_hero(request, request.POST.get("archetype", ""))
            return _redirect_builder(request)
        # STU-12g (4A): шаблоны витрины и демо-контент живут на экране «Design des
        # Shops» (design_page). Ветки-дубли из Студии удалены вместе с их областью.
        # D.2b: добавить пустой C-блок (text/image/…) — появится в списке для правки.
        # E.3: необязательный `add_after` (ключ фикс-секции или id C-блока) — вставить
        # новый блок сразу ПОСЛЕ него (инсертер «+» на канвасе); иначе — в конец.
        if request.POST.get("action") == "add_block":
            import uuid

            btype = request.POST.get("block_type", "")
            # UC6-7c-2: инсертер на СТРАНИЦЕ шлёт fetch → отвечаем HTML новой строки
            # (вставка без перезагрузки билдера); обычный форм-POST — прежний редирект.
            is_fetch = request.headers.get("X-Requested-With") == "fetch"
            new_id = None
            page_key = request.POST.get("page_key", "")
            host = page_key if siteconfig.is_page_block_host(page_key) else ""
            # UC6-7c (ревью-фикс): fetch-вставка с невалидным page_key НЕ должна молча
            # уйти на главную — вернём ok:false без сохранения (клиент перезагрузит; на
            # практике page_key всегда валиден — из data-pb-host витрины).
            if is_fetch and page_key and not host:
                return _add_block_fetch_response(request, None, "")
            # FB-33 M6c1 (решения 10, 19): блоки своей структуры объекта, категории, группы
            # Студия не добавляет — их правит «Seitenaufbau» этой страницы
            from apps.core import object_structure

            if object_structure.is_structure_host(host):
                if is_fetch:
                    return _add_block_fetch_response(request, None, "")
                _refuse_structure_host(request)
                return _redirect_builder(request)
            # UC2-3(b): ссылочные секции-справочники валидны ТОЛЬКО на странице
            # (host); на главной живут настоящие секции — там тип отклоняется.
            _allowed = siteconfig.REPEATABLE_BLOCKS + (siteconfig.PAGE_REF_BLOCKS if host else ())
            btype = siteconfig.cblock_type(btype) or btype
            if btype in _allowed:
                cfg = _studio_config(request)
                new_id = uuid.uuid4().hex[:12]
                # UC6-5/6c: новый блок — демо-данные + опц. пресет отображения
                # (variant из двухшагового инсертера; normalize валидирует). id задаём
                # ЯВНО (после спреда) — чтобы найти блок для fetch-ответа/рендера строки.
                new_block = {
                    "key": btype,
                    "enabled": True,
                    **siteconfig.cblock_insert_preset(btype, request.POST.get("variant", "")),
                    "id": new_id,
                }
                # UC6-7b: инсертер на НЕ-главной шлёт page_key (хост из data-pb-host
                # канвы) → блок кладём в page_blocks[хост]; add_after="pbhost:<key>"
                # (якорь пустой страницы) не матчится по id → append в конец.
                # LB-2 §11.7: вставка в середину сдвигала переводы соседей — выравниваем.
                if host:
                    pb = dict(cfg.get("page_blocks") or {})
                    pb[host] = _insert_page_block(
                        pb.get(host) or [], host, new_block, request.POST.get("add_after")
                    )
                    siteconfig.realign_block_overlays(cfg, new_page_blocks=pb)
                    cfg["page_blocks"] = pb
                else:
                    rows = list(cfg["sections"])
                    _insert_after_section(rows, new_block, request.POST.get("add_after"))
                    siteconfig.realign_block_overlays(cfg, new_sections=rows)
                    cfg["sections"] = rows
                _studio_write(request, cfg)
                if not is_fetch:
                    messages.success(request, _("Block added."))
            if is_fetch:
                return _add_block_fetch_response(request, new_id, host)
            return _redirect_builder(request, block_id=new_id)
        # SE-4a: блок-шаблоны (многоразовые C-блоки). action кодирует id через ":" —
        # save_block_template:<cb_id> (сохранить текущий C-блок как шаблон, данные из
        # POST → ловим несохранённые правки), use_block_template:<tpl_id> (вставить
        # копию в конец), delete_block_template:<tpl_id>.
        action = request.POST.get("action", "")
        # LB-4b: «Als eigenen Block kopieren» — второй список того же источника рядом
        # со встроенным: блок «Liste» с той же выборкой, колонками/лентой и лимитом строки.
        # FB-33 M4b: копируется СОХРАНЁННОЕ (выбор правит окно блока); несохранённые
        # правки той же формы Студии в копию не попадают.
        if action.startswith("copy_builtin:"):
            new_id = _copy_builtin_list(request, action.partition(":")[2])
            if new_id:
                messages.success(request, _("Block added."))
            return _redirect_builder(request, block_id=new_id)
        if action.startswith(
            ("save_block_template:", "use_block_template:", "delete_block_template:")
        ):
            import uuid

            verb, _sep, ident = action.partition(":")
            cfg = _studio_config(request)
            tpls = dict(cfg.get("block_templates") or {})
            inserted_id = ""  # STU-12e: заполняется только веткой вставки
            if verb == "save_block_template":
                btype = siteconfig.cblock_type(request.POST.get(f"cb_type_{ident}", ""))
                if btype:
                    label = (request.POST.get(f"tpl_label_{ident}") or "").strip()
                    cut: list[str] = []  # M3-5a (ревью): обрезка — сообщением, не молча
                    tpls[uuid.uuid4().hex[:12]] = {
                        "key": btype,
                        "label": label or btype,
                        "data": _read_cblock_data(
                            request.POST, ident, btype, cut, _stored_cblock_data(cfg, ident, btype)
                        ),
                    }
                    messages.success(request, _("Block saved as template."))
                    for note in dict.fromkeys(cut):
                        messages.warning(request, note)
            elif verb == "use_block_template" and ident in tpls:
                from apps.core import object_structure

                if object_structure.is_structure_host(request.POST.get("page_key", "")):
                    # FB-33 M6c1: в свою структуру шаблон не вставляется (решение 10)
                    _refuse_structure_host(request)
                    return _redirect_builder(request)
                tpl = tpls[ident]
                # STU-12e: id задаём здесь (а не оставляем normalize) — только так вставленный
                # блок можно открыть сразу (`?block=`), как и при обычной вставке.
                inserted_id = uuid.uuid4().hex[:12]
                new_block = {
                    "key": tpl["key"],
                    "enabled": True,
                    "data": copy.deepcopy(tpl["data"]),
                    "id": inserted_id,
                }
                # FB-33 30d (29h, решение §3 п. 1): шаблон мог сохраниться до 29c с внешним
                # адресом фото — вставка не переносит его (пусто + «Ungültige URL.»)
                new_block["data"], photo_refused = siteconfig.check_photo_url(
                    tpl["key"], new_block["data"], None
                )
                if photo_refused:
                    messages.warning(request, siteconfig.photo_url_note())
                if tpl["key"] == "textpage":
                    # FB-33 M3-3d (ревью): страница шаблона на этой странице может не
                    # годиться (удалена, это она сама) — снимаем и говорим об этом
                    notes: list = []
                    host = request.POST.get("page_key", "")
                    new_block["data"] = site_schema.drop_unembeddable_page(
                        new_block["data"],
                        host if siteconfig.is_page_block_host(host) else "",
                        notes,
                    )
                    for note in notes:
                        messages.warning(request, note)
                # SE-4c: опц. insert_after (инсертер «+» на канвасе) → вставка в позицию;
                # иначе в конец (back-compat с кнопкой «Insert» в библиотеке).
                # UC6-7b: на НЕ-главной (page_key) шаблон вставляется в page_blocks[хост].
                page_key = request.POST.get("page_key", "")
                if siteconfig.is_page_block_host(page_key):
                    pb = dict(cfg.get("page_blocks") or {})
                    pb[page_key] = _insert_page_block(
                        pb.get(page_key) or [],
                        page_key,
                        new_block,
                        request.POST.get("insert_after"),
                    )
                    siteconfig.realign_block_overlays(cfg, new_page_blocks=pb)  # LB-2 §11.7
                    cfg["page_blocks"] = pb
                else:
                    rows = list(cfg["sections"])
                    _insert_after_section(rows, new_block, request.POST.get("insert_after"))
                    siteconfig.realign_block_overlays(cfg, new_sections=rows)  # LB-2 §11.7
                    cfg["sections"] = rows
                messages.success(request, _("Template inserted."))
            elif verb == "delete_block_template" and ident in tpls:
                tpls.pop(ident)
                messages.success(request, _("Template removed."))
            cfg["block_templates"] = tpls
            _studio_write(request, cfg)
            return _redirect_builder(request, block_id=inserted_id)
        # SE-4b: применить/удалить шаблон страницы. use_page_template:<id> ЗАМЕНЯЕТ весь
        # набор секций снимком (это шаблон СТРАНИЦЫ, не вставка); delete_page_template:<id>
        # убирает из библиотеки. Сохранение шаблона — в основном потоке (ниже), чтобы
        # снимок ловил несохранённые правки порядка/видимости из формы.
        if action.startswith(("use_page_template:", "delete_page_template:")):
            verb, _sep, ident = action.partition(":")
            cfg = _studio_config(request)
            ptpls = dict(cfg.get("page_templates") or {})
            if verb == "use_page_template" and ident in ptpls:
                # внешний адрес фото из шаблона не переносится (30d) — правило в `_studio_write`
                cfg["sections"] = copy.deepcopy(ptpls[ident]["sections"])
                messages.success(request, _("Page template applied."))
            elif verb == "delete_page_template" and ident in ptpls:
                ptpls.pop(ident)
                cfg["page_templates"] = ptpls
                messages.success(request, _("Page template removed."))
            _studio_write(request, cfg)
            return redirect("site-home")
        # FB-33 M7d-fs: `use_page_preset:` и `add_type_block:` (шаблоны страниц и «＋ <тип>» в
        # Студии) сняты — неизвестное действие, конфиг не меняется (см. ниже общий отказ).
        if action.startswith(("use_page_preset:", "add_type_block:")):
            return _redirect_builder(request)
        # STU-12g: сборки (Startpaket) применяются на экране «Design des Shops».
        # A3: сохранить ИМЕНОВАННУЮ версию текущего конфига (снимок в начало истории;
        # публикация не меняется — безопасная точка отката перед экспериментами).
        if action == "save_version":
            cfg = _studio_config(request)
            label = (request.POST.get("version_label") or "").strip()[:60]
            snap = {k: v for k, v in cfg.items() if k not in siteconfig._SNAPSHOT_EXCLUDE}
            # FB-33 M6c1 ревью DR-L7: свои структуры откат версии не берёт — в снимок их не кладём
            snap = _studio_keeps_structures(snap, {})
            entry = {"ts": timezone.now().isoformat(), "config": snap}
            if label:
                entry["label"] = label
            cfg["history"] = siteconfig.normalize_history([entry] + list(cfg.get("history") or []))
            _studio_write(request, cfg)
            messages.success(request, _("Version saved."))
            return redirect("site-home")
        # A3: переименовать снимок истории (label_version:<idx> + version_label).
        if action.startswith("label_version:"):
            _verb, _sep, ident = action.partition(":")
            cfg = _studio_config(request)
            history = list(cfg.get("history") or [])
            try:
                idx = int(ident)
            except (TypeError, ValueError):
                idx = -1
            if 0 <= idx < len(history):
                label = (request.POST.get("version_label") or "").strip()[:60]
                if label:
                    history[idx]["label"] = label
                else:
                    history[idx].pop("label", None)
                cfg["history"] = siteconfig.normalize_history(history)
                _studio_write(request, cfg)
                messages.success(request, _("Version renamed."))
            return redirect("site-home")
        # SE-5b: откат на версию из истории. restore_version:<idx> — заменить текущий
        # конфиг снимком, а ТЕКУЩИЙ положить в начало истории (сам откат undoable).
        if action.startswith("restore_version:"):
            _verb, _sep, ident = action.partition(":")
            cfg = _studio_config(request)
            history = cfg.get("history") or []
            try:
                idx = int(ident)
            except (TypeError, ValueError):
                idx = -1
            if 0 <= idx < len(history):
                # 30-ABR (LOW): глубокая копия — снимок истории цел
                target = copy.deepcopy(history[idx]["config"])
                # FB-31.7 B3a: версия до переноса держит вид старыми кодами — перед откатом её
                # шаблоны переносятся в строки (вид тот же; после B3b коды не читаются)
                from apps.core import page_axes_migration, page_axes_objects

                migrated, report = page_axes_migration.migrate(
                    target, objects=page_axes_objects.build_index()
                )
                if report.mismatches:
                    # ревью B3b: коды этой версии строками не выразились, а старые коды
                    # витрина больше не читает — вид этих страниц будет «как обычно»; говорим
                    # об этом владельцу, а не молчим
                    logging.getLogger(__name__).warning(
                        "restore_version: templates of %s not moved to rows: %s",
                        request.tenant.schema_name,
                        report.mismatches,
                    )
                    messages.warning(
                        request,
                        _(
                            "Version restored, but the page templates of this version could "
                            "not be taken over — please check the page structure."
                        ),
                    )
                else:
                    target = migrated
                # FB-33 30d (29h): откат — запись нового значения: внешний адрес фото версии не
                # переносится (текущее фото того же места, нет — пусто; решение §3 п. 1)
                # — правило и предупреждение в `_studio_write` (31c1)
                current_snap = {k: v for k, v in cfg.items() if k != "history"}
                target["history"] = [
                    {"ts": timezone.now().isoformat(), "config": current_snap}
                ] + history
                # FB-33 M6c1 (решение 19): свои структуры объектов откат версии не трогает —
                # поддерево их хостов и переводов остаётся как сейчас (и у объектов `{}`)
                _studio_write(request, target)
                messages.success(request, _("Version restored."))
            return redirect("site-home")
        # SE-2c-1: быстрое создание категории прямо в редакторе (мини-форма «+ Kategorie»,
        # по образцу add_block). Создаёт живую Category через CategoryForm (валидация/slug/
        # parent переиспользуются); категория сразу видна чипом на канве каталога. Категории
        # живут в БД, не в site_config, поэтому редактор просто редиректит на site-home.
        if request.POST.get("action") == "add_category":
            if request.tenant.is_module_active("catalog"):
                from apps.catalog.forms import CategoryForm

                # Мини-форма шлёт только name_de (+ опц. parent); sort_order в
                # CategoryForm обязателен — подставляем дефолт, не трогая общую форму.
                post = request.POST.copy()
                post.setdefault("sort_order", "0")
                form = CategoryForm(post)
                if form.is_valid():
                    category = form.save(commit=False)
                    category.is_active = True  # быстрая категория сразу видима на витрине
                    category.save()
                    messages.success(request, _("Category added."))
                else:
                    first = next(iter(form.errors.values()))[0]
                    messages.error(request, first)
            # STU-12f: «＋ Kategorie» вызывается с канвы любой страницы — возвращаем туда же.
            return _redirect_builder(request)
        from apps.core import archetypes

        # FB-27 R0 → R8d: форма несёт отпечаток структуры, с которой была открыта. Раньше
        # устаревшая вкладка получала отказ и теряла набранный текст; с R8a структуру этот
        # Save не пишет вовсе (берёт сохранённую), поэтому текст сохраняется, а владелец
        # получает пояснение. Гонку «схему сохранили, пока шёл этот запрос» по-прежнему
        # ловит сверка под блокировкой строки перед записью — с отпечатком начала запроса.
        posted_hash = (request.POST.get("struct_hash") or "").strip()
        start_hash = site_schema_hash(request.tenant.site_config)
        stale_tab = bool(posted_hash) and posted_hash != start_hash
        save_notes: list[str] = []  # FB-33 M3-3d: обрезанные тексты, снятая страница

        config = _studio_config(request)
        # LAY-6b: панель показывает тексты ВЫБРАННОЙ локали, поэтому Save приносит их
        # в базовых полях. Снимок базы делаем ДО сборки — по нему `split_translation`
        # вернёт базовые строки на место, а правки уведёт в перевод. Локаль берём из
        # скрытого поля формы (что было отрисовано, то и сохраняем), а не из куки:
        # владелец мог переключить язык в соседней вкладке.
        save_loc = (request.POST.get("content_lang") or "").strip() or content_loc
        translating = siteconfig.is_translation_locale(request.tenant, save_loc)
        base_snapshot = None
        if translating:
            base_snapshot = copy.deepcopy(config)
            # Стартовый конфиг тоже локализуем — ровно то, что видела панель. Иначе
            # поля, которых в форме НЕТ (чужая страница, свёрнутая группа), пришли бы
            # базовыми, и разбор счёл бы «владелец вписал немецкий» — стёр бы перевод.
            # Оверлеи прочих локалей возвращаем: `localize` служебный ключ убирает.
            config = siteconfig.localize(config, save_loc)
            if base_snapshot.get("i18n"):
                config["i18n"] = copy.deepcopy(base_snapshot["i18n"])
        # H0: секции скрытых (нерелевантных архетипу) типов в форму не выводятся →
        # их полей в POST нет. Чтобы не затереть (enabled/layout/visual), сохраняем их
        # существующую запись как есть, на прежнем месте. Lookup по ключу фикс-секции.
        existing_fixed = {
            s["key"]: (idx, s)
            for idx, s in enumerate(config["sections"])
            if isinstance(s, dict)
            and s.get("key") in {k for k, _l, _d in siteconfig.SECTIONS}
            and "id" not in s
        }
        # Фикс-секции (порядок/видимость/раскладка) — как раньше, но как (order, entry)
        # пары, чтобы слить с C-блоками в один отсортированный список.
        items = []
        for key, _label, _default in siteconfig.SECTIONS:
            # H0: скрытая из редактора секция (чужой неактивный архетип) → carry-forward.
            if not archetypes.section_visible_for(request.tenant, key) and key in existing_fixed:
                _idx, _entry = existing_fixed[key]
                items.append((_idx, _entry))
                continue
            try:
                order = int(request.POST.get(f"order_{key}", "999"))
            except (TypeError, ValueError):
                order = 999
            entry = {"key": key, "enabled": request.POST.get(f"enabled_{key}") == "on"}
            # FB-33 M7d-fs: вид секции («Feinschliff» — раскладка, колонки, хвост ряда, стиль,
            # шрифт, «скрыть на…», скругление/тень/фон/отступы, плитка категорий) в Студии
            # больше не правят: поля нет в POST — берётся сохранённое (Л1 плана), прислано —
            # пишется (старая вкладка до деплоя; normalize валидирует).
            stored_row = (existing_fixed.get(key) or (None, {}))[1]
            entry.update(_studio_view_from_post(request.POST, key, stored_row))
            # FB-33 M4b: «Höchstens», источник товаров и оси «ЧТО» встроенного списка
            # правит окно блока — `site_schema.merge_structure` берёт их из сохранённого.
            if key == "products":
                # MEN-24c: кап строк прайс-вида (пусто → normalize ключ не пишет)
                entry["rows"] = request.POST.get("rows_products", "")
            if key in siteconfig.SECTION_VIEWALL_KEYS:
                entry["show_all"] = request.POST.get(f"show_all_{key}") == "on"
            items.append((order, entry))
        # D.2b: C-блоки — читаем посланные строки (id+тип+данные), удалённые пропускаем.
        for bid in request.POST.getlist("cb_id"):
            btype = request.POST.get(f"cb_type_{bid}", "")
            if not siteconfig.cblock_type(btype):
                continue
            if request.POST.get(f"delete_cb_{bid}") == "on":
                continue  # удалён владельцем
            try:
                order = int(request.POST.get(f"order_cb_{bid}", "999"))
            except (TypeError, ValueError):
                order = 999
            stored = _stored_cblock_data(config, bid, btype)  # M3-5a: неизменённое не режется
            hidden = _stored_cblock_row(config, bid).get("hidden_on")  # 23h: окно блока
            items.append(
                (
                    order,
                    _cblock_entry_from_post(request.POST, bid, btype, save_notes, stored, hidden),
                )
            )
        items.sort(key=lambda row: row[0])
        # FB-27 R8: структура главной (порядок, состав, видимость, ширина) — как
        # сохранено; из формы — содержимое и вид. Правит структуру «Seitenaufbau».
        posted_sections = [entry for _o, entry in items]
        new_sections = site_schema.merge_structure(
            config["sections"], posted_sections, fixed=True, keep_data=stale_tab
        )
        # Форма пыталась изменить структуру (или прислала галочку удаления) — скажем об
        # этом после записи: молчаливое «Gespeichert» было бы неправдой.
        # Секция, строки которой в форме нет (частичная или старая форма), попыткой не
        # считается — иначе сообщение появлялось бы без повода.
        sent_rows = [
            e for e in posted_sections if e.get("id") or f"order_{e.get('key')}" in request.POST
        ]
        structure_ignored = site_schema.structure_attempted(sent_rows, new_sections) or any(
            k.startswith("delete_cb_") for k in request.POST
        )
        # LB-2 §11.7: переводы C-блоков едут за своим блоком — оверлей мёржится по
        # позиции, и перестановка/удаление сдвигали бы их на чужие блоки. В языке
        # перевода свою локаль выравнивает `split_translation` (ниже), остальные — здесь.
        siteconfig.realign_block_overlays(
            config, new_sections=new_sections, skip_locale=save_loc if translating else None
        )
        config["sections"] = new_sections
        # UC6-7b: C-блоки СТРАНИЦ (page_blocks) — пересборка целиком из pb_id-строк
        # под presence-guard (POST без формы страниц не должен стереть конфиг).
        # В форме рендерится строка КАЖДОГО непустого хоста (page_cblocks; пустых
        # хостов в конфиге и не бывает — normalize_page_blocks дропает `if blocks`),
        # поэтому пересборка из всех pb_id-строк не теряет блоки других страниц.
        if request.POST.get("pb_present") == "1":
            from apps.core import object_structure

            pb_items: dict[str, list] = {}
            for bid in request.POST.getlist("pb_id"):
                host = request.POST.get(f"pb_page_{bid}", "")
                btype = request.POST.get(f"cb_type_{bid}", "")
                if not siteconfig.is_page_block_host(host):
                    continue
                if object_structure.is_structure_host(host):
                    # FB-33 M6c1 (решение 10): блоки своей структуры Студия не правит —
                    # строка формы для такого хоста (старая вкладка, подделка) отклоняется
                    structure_ignored = True
                    continue
                # LB-2: строка «Hauptliste» — маркер основного списка на своей позиции
                # (normalize оставит его, только если над списком есть блоки).
                if btype == siteconfig.MAIN_LIST_KEY:
                    if siteconfig.has_main_list(host):
                        try:
                            order = int(request.POST.get(f"order_cb_{bid}", "999"))
                        except (TypeError, ValueError):
                            order = 999
                        pb_items.setdefault(host, []).append(
                            (order, {"key": siteconfig.MAIN_LIST_KEY})
                        )
                    continue
                # UC2-3(b): на страницах валидны и ссылочные секции-справочники.
                if not siteconfig.cblock_type(btype) and btype not in siteconfig.PAGE_REF_BLOCKS:
                    continue
                if request.POST.get(f"delete_cb_{bid}") == "on":
                    continue  # удалён владельцем
                try:
                    order = int(request.POST.get(f"order_cb_{bid}", "999"))
                except (TypeError, ValueError):
                    order = 999
                stored = _stored_cblock_data(config, bid, btype)  # M3-5a: неизменённое не режется
                hidden = _stored_cblock_row(config, bid).get("hidden_on")  # 23h: окно блока
                pb_items.setdefault(host, []).append(
                    (
                        order,
                        _cblock_entry_from_post(
                            request.POST, bid, btype, save_notes, stored, hidden
                        ),
                    )
                )
            # FB-27 R8: хосты, состав и порядок блоков страниц — как сохранено.
            posted_pages = {
                host: [entry for _o, entry in sorted(rows, key=lambda r: r[0])]
                for host, rows in pb_items.items()
            }
            new_pages = site_schema.merge_pages(
                config.get("page_blocks") or {}, posted_pages, keep_data=stale_tab
            )
            # FB-33 M3-3d (ревью): страницу блока «Von einer Seite», сменённую формой
            # Студии, проверяем так же, как в «Seitenaufbau» (есть и не она сама)
            site_schema.check_changed_pages(config.get("page_blocks") or {}, new_pages, save_notes)
            structure_ignored = structure_ignored or any(
                site_schema.structure_attempted(rows, new_pages.get(host, []))
                for host, rows in posted_pages.items()
            )
            siteconfig.realign_block_overlays(
                config, new_page_blocks=new_pages, skip_locale=save_loc if translating else None
            )
            config["page_blocks"] = new_pages
        # SE-4b: сохранить текущую компоновку как шаблон страницы. Снимок берём из только
        # что собранного config["sections"] → ловит несохранённые правки порядка/видимости
        # (как save_block_template ловит правки C-блока). normalize() ниже санитизирует.
        if request.POST.get("action") == "save_page_template":
            import uuid

            ptpls = dict(config.get("page_templates") or {})
            label = (request.POST.get("page_tpl_label") or "").strip()
            ptpls[uuid.uuid4().hex[:12]] = {
                "label": label or _("Page template"),
                "sections": copy.deepcopy(config["sections"]),
            }
            config["page_templates"] = ptpls
            messages.success(request, _("Page saved as template."))
        # Пер-архетипные оверрайды тизеров (заголовок/описание/видимость).
        # W6: форма билдера владеет ТОЛЬКО этими тремя ключами. Остальное у архетипа
        # (intro, обложка hero_image, кнопка, галерея) пишет другой экран — загрузчик
        # обложек; пересборка словаря с нуля стирала их каждым сохранением билдера.
        # FB-33 стопка 15 M5e-1a: тексты — один писатель `home_texts` (только тизеры, чьи поля
        # пришли в форме; отпечаток секции — A3), видимость — там же
        htx_stored = siteconfig.normalize(request.tenant.site_config)
        htx_stale, htx_written = home_texts.put_form(
            config,
            request.POST.get,
            ("archetypes",),
            stored=htx_stored,
            translating=translating,
            notes=save_notes,
            tenant=request.tenant,
        )
        home_texts.put_teaser_visibility(config, request.POST.get, request.tenant)
        # M20U-7: кастомные заголовки секций главной (normalize чистит/обрезает). FB-33 E5
        # (ревью M6): пересобираются только ключи формы, прочие (общий заголовок FAQ окна
        # блока) переносятся как есть
        kept = config.get("section_titles")
        titles = {
            k: v
            for k, v in (kept.items() if isinstance(kept, dict) else ())
            if k not in siteconfig.SECTION_TITLE_KEYS
        }
        for tkey in siteconfig.SECTION_TITLE_KEYS:
            tval = request.POST.get(f"title_{tkey}", "").strip()
            if tval:
                titles[tkey] = tval
        config["section_titles"] = titles
        # STU-19f-2: page grids (`*_layout`: preset + output axis) are written by the
        # cabinet («Seitenvorlage») only — the Studio Save does not touch them, nor the
        # legacy `promo_layout` ribbon key (the cabinet retires it, LAY-7c).
        # STU-19f-4: catalog sort/filters/subcategories — cabinet only.
        # FB-31 P6 (решение владельца): шаблоны страниц (каталог, девять листингов) пишет
        # только «Seitenaufbau» (строки-оси) — Save Студии их не трогает (устаревшая форма
        # с плитками «Vorlage» не откатывает правку схемы).
        # STU-19f-4: menu prices/labels and the cart cross-sell — cabinet only.
        # FB-31 P6 (решение владельца): разделы деталей (порядок, видимость, раскладка)
        # правит только «Seitenaufbau» — Save Студии их не пишет (раньше инспектор
        # перезаписывал `*_detail` целиком и откатывал правку схемы).
        # STU-12g: типографику пишет ТОЛЬКО экран «Design des Shops» (решение 1B).
        # Раньше эта ветка писала ключ БЕЗУСЛОВНО — после переезда полей первый же
        # Save Студии обнулил бы выбор владельца (класс W6).
        # SE-2d: глобальный стиль карточек («весь сайт»). normalize_site_defaults
        # клампит radius (0..24) и приводит мусор к 0 → дефолт = текущее поведение.
        prev_sd = dict(config.get("site_defaults") or {})
        # STU-12g: глобальный дизайн («Карточки и фото»: radius/shadow/padding/card_bg/
        # page_bg/card_chrome/media_shape/variant_style/card_slider) переехал на экран
        # «Design des Shops». Студия владеет только настройками СТРАНИЦЫ, поэтому
        # пересборка стартует с прежнего словаря — иначе Save канвы стирал бы дизайн,
        # выставленный в кабинете (класс W6; раньше словарь собирался с нуля).
        sd = dict(prev_sd)
        # STU-19e-2/19f-3: шаблоны категорий/групп/страницы акции и формы карточки
        # (товар/акция) пишет только кабинет — Save Студии их не трогает.
        # STU-19f-4: text width — cabinet only.
        config["site_defaults"] = sd
        # STU-19f-4: listing sorts and offer grouping — cabinet only.
        # FB-31 P6: шаблон обзора акций пишет только «Seitenaufbau» (строки-оси).
        # S4: стартовая страница витрины (общая главная или один архетип).
        # STU-12g: presence-guard — поле живёт в панели главной, и POST со страницы
        # без него (панель другого типа) сбрасывал бы витрину на «home» молча.
        if "storefront_root" in request.POST:
            config["storefront_root"] = (
                request.POST.get("storefront_root", "home").strip() or "home"
            )
        # STU-12c: верхний уровень меню правится в колонке «Kopf- & Fußzeile» (hidden
        # menus_json в #home-form). Presence-guard + валидность: без поля или с битым/
        # чужим payload `menus` НЕ трогаем (второй писатель — Menü-Generator; normalize
        # санитайзит дерево). Идёт ДО зеркала стиля — оно ложится поверх дерева.
        if "menus_json" in request.POST:
            import json as _json

            try:
                _menus = _json.loads(request.POST.get("menus_json") or "")
            except (ValueError, TypeError):
                _menus = None
            if isinstance(_menus, dict) and ("top" in _menus or "bottom" in _menus):
                config["menus"] = _menus
        # STU-12c: CTA-Button в шапке (nav.cta, DS-3b) — впервые в UI; чекбокс →
        # сентинел присутствия (unchecked не шлётся; без сентинела не трогаем).
        if request.POST.get("nav_cta_present") == "1":
            _nav = dict(config.get("nav") or {})
            if request.POST.get("nav_cta") == "on":
                _nav["cta"] = True
            else:
                _nav.pop("cta", None)
            config["nav"] = _nav
        # SE-7c: область «Меню» — стиль шапки + sticky. Presence-guard (правим лишь когда
        # инспектор Меню прислан, т.е. есть nav_style), иначе config["nav"] остаётся как был
        # (пункты меню — в полном билдере /dashboard/site/menu/, их не трогаем).
        if "nav_style" in request.POST:
            nav = dict(config.get("nav") or {})
            ns = request.POST.get("nav_style")
            nav["style"] = ns if ns in siteconfig.NAV_STYLES else nav.get("style", "classic")
            nav["sticky"] = request.POST.get("nav_sticky") == "on"
            config["nav"] = nav
            # ФИКС (2026-07-16): шапка витрины рендерит menus.top (top_meta) — зеркалим
            # style/sticky и туда, иначе на конфиге с материализованным `menus`
            # (после первого Save) пикер стиля/пресеты UC6-6h были no-op. Без `menus`
            # в конфиге normalize сам выведет top из nav — зеркалить нечего.
            menus = config.get("menus")
            if isinstance(menus, dict) and isinstance(menus.get("top"), dict):
                menus["top"]["style"] = nav["style"]
                menus["top"]["sticky"] = nav["sticky"]
        # SE-7d / LAY-1a: тексты баннера и «О нас» — presence-guard (POST без полей секции их
        # не стирает, W0); FB-33 стопка 15 M5e-1a: пишет `home_texts` (потолки, снятие перевода
        # изменённого поля, отпечаток секции)
        _stale, _written = home_texts.put_form(
            config,
            request.POST.get,
            home_texts.SCALAR_KEYS,
            stored=htx_stored,
            translating=translating,
            notes=save_notes,
        )
        htx_stale += _stale
        htx_written.update(_written)
        # W11-5: фон баннера по URL (перенос со страницы «Site») — presence-guard.
        if "hero_image" in request.POST:
            # FB-33 29g: баннер — только свои фото (правило C-блока, `keep_photo_url`).
            config["hero_image"], refused = siteconfig.keep_photo_url(
                request.POST.get("hero_image", ""), config.get("hero_image")
            )
            if refused:
                logging.getLogger(__name__).info(
                    "hero_image url refused: %r", request.POST["hero_image"][:200]
                )
                save_notes.append(siteconfig.photo_url_note())
        # STU-12g: quick_add, wishlist и шрифт правятся на экране «Design des Shops».
        # DL-13 C1: стиль баннера — селект hero_style (5 стилей). Легаси-чекбокс
        # hero_accent (старые формы) — прежняя семантика. Раньше Save писал
        # accent/plain БЕЗУСЛОВНО и затирал split любой сборки Fokus (класс W0).
        hero_style = request.POST.get("hero_style")
        if hero_style in siteconfig.HERO_STYLES:
            config["hero_style"] = hero_style
        else:
            config["hero_style"] = "accent" if request.POST.get("hero_accent") == "on" else "plain"
        # STU-12g: тёмная тема — тумблер экрана «Design des Shops» (сентинел theme_present).
        # M20d: контент-секции (CTA/FAQ/Testimonials/Process/Team/Trust) — тот же парсер.
        # STU-12e: парсер пишет ВСЕ 11 ключей без presence-гарда, а поля переехали из общего
        # ящика в строки своих секций. POST без них (чужая форма, будущий гейт строки) стёр бы
        # тексты — поэтому гейт по сентинелу, который рисует сама форма конструктора.
        if "content_sections_present" in request.POST:
            _sections = siteconfig.parse_content_sections(request.POST.get)
            # FB-33 стопка 15 M5e-1a: секции главной пишет `home_texts` (тот же разбор; переводы
            # списков выравнивает он же, вслед за базой — LAY-6d; при сохранении ПЕРЕВОДА —
            # нет, LAY-6b); здесь остаётся FAQ
            for _key in home_texts.CONTENT_KEYS:
                _sections.pop(_key, None)
            if not translating:
                # FB-33 M3-5b: вопросы FAQ пишет один писатель (`faq_content`): переводы —
                # по номеру поля (индекс источника), если форма несёт отпечаток списка,
                # с которого открыта; без него (старая форма) — по тексту вопроса
                faq_in = faq_content.from_form(request.POST.get, save_notes)
                faq_fp = (request.POST.get("faq_base") or "").strip()
                if faq_fp and faq_fp != faq_content.fingerprint(config["faq"]):
                    # вопросы успели изменить (окно блока, канва): записываем эту форму,
                    # переводы — по тексту (`put`), владелец видит сообщение
                    save_notes.append(faq_content.faq_forced_note())
                if faq_in is None:
                    faq_in = (_sections["faq"], None)
                _sections.pop("faq", None)
                faq_content.put(config, faq_in[0], faq_in[1] if faq_fp else None, faq_fp or None)
            _stale, _written = home_texts.put_form(
                config,
                request.POST.get,
                home_texts.CONTENT_KEYS,
                stored=htx_stored,
                translating=translating,
                notes=save_notes,
            )
            htx_stale += _stale
            htx_written.update(_written)
            config.update(_sections)
        # STU-12g: акцент (Tenant.primary_color) — поле экрана «Design des Shops».
        update_fields = ["site_config", "updated_at"]
        # LAY-6b: разложить собранное на базу и перевод — ДО истории, чтобы снимок
        # версии хранил базовый конфиг, а не тексты одной локали.
        if translating:
            siteconfig.split_translation(config, base_snapshot, save_loc)
        from apps.core import page_settings

        saved_cfg = siteconfig.normalize(config)
        # FB-27 R0: сверка под блокировкой строки, в одной транзакции с записью — схему
        # могли сохранить в другом месте, пока шёл этот запрос (запись целого конфига
        # откатила бы её). Сверяем с отпечатком начала запроса — и для форм без поля.
        try:
            with transaction.atomic():
                if _structure_is_stale(request, start_hash):
                    return _redirect_builder(request)
                # FB-33 стопка 15 M5e-1a (A3, ревью №5): тексты секций главной сверяются со СВЕЖЕЙ
                # строкой под той же блокировкой — окно блока или канва могли записать их, пока шёл
                # этот запрос; такая секция и пропущенные остаются как в свежей строке
                from apps.tenants.models import Tenant

                fresh_row = (
                    Tenant.objects.select_for_update().only("site_config").get(pk=request.tenant.pk)
                )
                fresh_cfg = siteconfig.normalize(copy.deepcopy(fresh_row.site_config))
                # FB-33 32b2: ключи, которые этот Save не менял, — из свежей строки, до сверок ниже
                saved_cfg = _studio_merge(saved_cfg, _studio_config(request), fresh_cfg)
                # STU-19a, FB-33 32-G3: настройки кабинета — всегда из строки под блокировкой, а не из
                # формы. ПОСЛЕ слияния: иначе ключ выглядел бы изменённым этим запросом, и его
                # некабинетные соседи (`site_defaults`: радиус, тень) взялись бы старыми
                saved_cfg = page_settings.protect_owned(request.tenant, saved_cfg, stored=fresh_cfg)
                # SE-5b: снимок опубликованной версии (свежей строки) в историю перед публикацией
                # новой (точки отката = явные «Сохранить»; инкрементальные действия её не пишут)
                saved_cfg["history"] = siteconfig.push_history(
                    fresh_row.site_config, fresh_cfg.get("history"), timezone.now().isoformat()
                )
                htx_stale += home_texts.recheck(
                    saved_cfg,
                    fresh_cfg,
                    htx_stale,
                    htx_written,
                )
                # FB-33 28g (H4): фото C-блока, заменённое на канве другой вкладкой, — по СВЕЖЕЙ
                # строке под блокировкой (сборка выше шла по `request.tenant` без неё)
                _keep_fresh_cblock_photo(
                    saved_cfg,
                    _photo_fresh_cfgs(
                        fresh_row, siteconfig.content_locale(request, request.tenant)
                    ),
                    request.POST,
                )
                # FB-33 31c1: правило адреса фото — после переноса свежих фото, со свежей строкой
                saved_cfg, photo_refused = _guard_photos(saved_cfg, fresh_row.site_config)
                if photo_refused:
                    logging.getLogger(__name__).info(
                        "studio save: photo urls refused for %s: %s",
                        request.tenant.schema_name,
                        photo_refused,
                    )
                    save_notes.append(siteconfig.photo_url_note())
                # FB-33 стык M6b2+M6c1: служебный `scope` в своих структурах — та же транзакция
                copies = list_blocks.apply_type_scope_copies(saved_cfg)
                # FB-33 M6c1 (решения 10, 19): хосты своих структур — как в свежей строке
                if copies is not None and copies.done:
                    saved_cfg = siteconfig.normalize(saved_cfg)  # вид типа — в `promo_groups`
                _studio_store(
                    request.tenant, saved_cfg, fresh_row.site_config, update_fields=update_fields
                )
        except OperationalError as exc:
            # ревью M6c2b (веб-вызывающие patch_system): копии своих структур держит другая
            # запись дольше потолка веб-записи — ничего не записано, повторить позже
            from apps.core import config_migration

            if not config_migration.is_lock_timeout(exc):
                raise
            logging.getLogger(__name__).warning(
                "studio save: refused in %s — row busy", request.tenant.schema_name
            )
            messages.error(request, _("Bitte einen Moment warten und erneut versuchen."))
            return _redirect_builder(request)
        if copies is not None and copies.refused:
            logging.getLogger(__name__).error(
                "studio save: type scope of own structures refused (%s) in %s",
                copies.refused,
                request.tenant.schema_name,
            )
            messages.warning(request, _("Diese Einstellung kann hier nicht gespeichert werden."))
        left = (
            copies.skipped + len(copies.remaining)
            if copies is not None and not copies.refused
            else 0
        )
        if left:
            # FB-33 M6c2b (отложенное 18b2): пропущенные копии и отложенные потолком — видны
            # владельцу, а не только в логе обходчика (ревью a11y M4: число — ngettext)
            messages.warning(
                request,
                ngettext(
                    "Die Ansicht wurde auf %(n)s Seite mit eigener Struktur nicht übernommen. "
                    "Bitte diese Seite im Seitenaufbau anpassen.",
                    "Die Ansicht wurde auf %(n)s Seiten mit eigener Struktur nicht übernommen. "
                    "Bitte diese Seiten im Seitenaufbau anpassen.",
                    left,
                )
                % {"n": left},
            )
        if copies is None or not (copies.refused or left):
            # ревью L-8: «Gespeichert.» при отказе или пропуске копий — неправда (чеклист)
            messages.success(request, _("Gespeichert."))
        # ревью №1: пропуск секции виден — заметка на каждую
        section_labels = {key: label for key, label, _default in siteconfig.SECTIONS}
        for key in dict.fromkeys(htx_stale):
            messages.warning(request, home_texts.stale_note(section_labels.get(key, key)))
        for note in dict.fromkeys(save_notes):
            messages.warning(request, note)
        if stale_tab:
            messages.info(
                request,
                _(
                    "Der Seitenaufbau wurde inzwischen an anderer Stelle geändert. Ihre Inhalte "
                    "wurden gespeichert, der Aufbau bleibt wie dort festgelegt."
                ),
            )
        elif structure_ignored:
            messages.info(
                request,
                _(
                    "Reihenfolge, Sichtbarkeit und Breite der Blöcke ändern Sie unter "
                    "„Seitenaufbau“ – hier wurden nur die Inhalte gespeichert."
                ),
            )
        # UC6-7b: Save с канвы на подстранице возвращает канву на ТУ ЖЕ страницу
        # (page_path — скрытое поле формы, синкается JS при навигации кадра).
        return _redirect_builder(request)

    from apps.core import archetypes, modules

    # SE-5b-2: восстановить несохранённый черновик из БД (после закрытия браузера/смены
    # устройства — сессия пуста, но `_draft` пережил). Форма открывается на черновике,
    # превью синхронизируем через сессию. Если правок не было — обычный нормализованный
    # опубликованный конфиг (без регрессии).
    raw_cfg = request.tenant.site_config if isinstance(request.tenant.site_config, dict) else {}
    db_draft = raw_cfg.get("_draft")
    # Черновок чужого языка не подставляем в форму (см. `_draft_lang` выше); он не
    # удаляется — вернувшись на свой язык, владелец его снова увидит. Метки нет
    # (черновик до LAY-6) → ведём себя как раньше.
    draft_lang = raw_cfg.get("_draft_lang")
    if isinstance(draft_lang, str) and draft_lang and draft_lang != content_loc:
        db_draft = None
    from_draft = isinstance(db_draft, dict)
    if from_draft:
        # FB-33 M6c1 ревью DR-M3: хостов своих структур в `_draft` нет — они из опубликованного
        # FB-33 31c2: черновик, записанный до 30d, мог сохранить внешний адрес фото — в форму он
        # не возвращается (опубликованное место или пусто); Save причину уже не покажет — здесь
        draft_cfg, photo_refused = _guard_draft_photos(
            request.tenant, siteconfig.normalize(db_draft), raw_cfg, "studio draft restore"
        )
        config = _studio_keeps_structures(draft_cfg, raw_cfg)
        if hasattr(request, "session") and not request.session.get("site_preview_draft"):
            request.session["site_preview_draft"] = copy.deepcopy(config)
        messages.info(request, _("Restored your unpublished draft."))
        if photo_refused:
            messages.warning(request, siteconfig.photo_url_note())
    else:
        config = siteconfig.normalize(request.tenant.site_config)
    # LAY-6a: панель показывает тексты ТОГО языка, на котором стоит канва. Раньше
    # `localize` не звался ни разу: канва на русском — поля панели немецкие, владелец
    # правил не то, что видит. Структура (порядок, раскладки, стили) от локали не
    # зависит — `localize` накладывает только совпадающие по форме строки.
    # Черновик своего языка локализовать НЕ нужно: он уже набран в нём, а наложение
    # оверлея затёрло бы несохранённую правку опубликованным переводом.
    if not from_draft and siteconfig.is_translation_locale(request.tenant, content_loc):
        config = siteconfig.localize(config, content_loc)
    labels = {key: label for key, label, _default in siteconfig.SECTIONS}
    root_options = [{"key": "home", "label": _("Combined homepage")}] + [
        {"key": a.key, "label": a.label} for a in modules.storefront_archetypes(request.tenant)
    ]
    # SE-2a-1: страницы для переключателя превью в редакторе (главная + лендинги
    # активных архетипов). URL резолвим тут (tenant urlconf); недоступный — пропускаем.
    from django.urls import NoReverseMatch, reverse

    # Part D: каждый пункт несёт «группу вывода» (home / лендинг архетипа / деталь /
    # текстовая) — билдер по ней показывает в панели ТОЛЬКО блоки этой страницы.
    preview_pages = [{"label": _("Homepage"), "url": "/", "group": "home"}]
    for a in modules.storefront_archetypes(request.tenant):
        try:
            preview_pages.append({"label": a.label, "url": reverse(a.url_name), "group": a.key})
        except NoReverseMatch:
            continue
    # KAT-1/фидбэк 2026-08-26: страницы КАТЕГОРИЙ — тоже страницы витрины. Без них
    # Studio не могла открыть «/sortiment/<slug>/», а значит и добавить туда блоки
    # (галерея/отзывы/команда): панель показывала бы настройки главной, а «+» слал
    # бы блок не в тот хост. Группа та же, что у каталога.
    if request.tenant.is_module_active("catalog"):
        from apps.catalog.models import Category

        # Только ВЕРХНИЙ уровень и не больше восьми: страница-лента Studio
        # (ST-3b) рисует чип на каждый пункт — полный список подкатегорий сделал
        # бы её нечитаемой. Блоки подкатегории конфиг всё равно хранит.
        _cats = Category.objects.filter(is_active=True, parent__isnull=True)
        for _cat in _cats.order_by("sort_order", "slug")[:8]:
            try:
                preview_pages.append(
                    {
                        "label": str(_cat),
                        "url": reverse("storefront-category", args=[_cat.slug]),
                        "group": "catalog",
                    }
                )
            except NoReverseMatch:
                continue
    # H0/H1: страницы-ДЕТАЛИ активных архетипов (товар/номер/событие — первый пример) —
    # чтобы деталь можно было открыть на канве и править инлайн (H1.2) / порядок секций.
    preview_pages.extend(archetypes.example_detail_pages(request.tenant))
    # Корзина (Click&Collect) — отдельная группа страницы: владелец открывает её на канве,
    # панель билдера показывает настройки корзины (а не блоки главной). Только при каталоге.
    if request.tenant.is_module_active("catalog"):
        try:
            preview_pages.append(
                {"label": _("Cart"), "url": reverse("storefront-cart"), "group": "cart"}
            )
        except NoReverseMatch:
            pass
    # H1 «простые страницы»: универсальные инфо/правовые страницы тоже доступны в
    # переключателе превью — владелец видит их вид и (для «О нас») правит about-тексты.
    for url_name, label in (
        ("storefront-about", _("About page")),
        ("storefront-impressum", _("Impressum")),
        ("storefront-privacy", _("Privacy")),
        ("storefront-withdrawal", _("Withdrawal")),
    ):
        try:
            preview_pages.append({"label": label, "url": reverse(url_name), "group": "text"})
        except NoReverseMatch:
            continue
    # STU-12a (решение 3A): «Seite ▾» в верхней строке — единственный путь к
    # страницам, до которых кликом по канве не дойти. Kasse в preview_pages не
    # было вовсе; страницы групп акций адресуются параметром (?gruppe=, STU-7).
    # Ключ `section` делит список на «кликабельно на сайте» / «только отсюда» /
    # «группы акций» — рейки больше нет, и это единственная навигация кроме канвы.
    # STU-14: пункт «Kasse» снят — СТРАНИЦЫ КАССЫ НЕТ. `storefront-checkout` это
    # POST-приёмник корзины (@require_POST): переход из Студии открывал 405, а панель
    # «Diese Seite» была пуста по построению. Оформление шага оплаты правится на
    # странице корзины (тип `cart`), где эти блоки и живут.
    if request.tenant.is_module_active("promotions"):
        from apps.promotions.models import Promotion

        seen_groups: set[str] = set()
        try:
            _aktionen = reverse("storefront-aktionen")
        except NoReverseMatch:
            _aktionen = ""
        if _aktionen:
            for _promo in (
                Promotion.objects.filter(status="active").exclude(group="").order_by("group")
            ):
                if _promo.group in seen_groups:
                    continue
                seen_groups.add(_promo.group)
                preview_pages.append(
                    {
                        "label": _promo.group_localized,
                        "url": f"{_aktionen}?gruppe={quote(_promo.group)}",
                        "group": "promo_group",
                        "section": "groups",
                    }
                )
    for _p in preview_pages:
        _p.setdefault("section", "here" if _p.get("group") == "cart" else "site")
    studio_page_menu = [
        {"key": key, "label": label, "items": [p for p in preview_pages if p["section"] == key]}
        for key, label in (
            ("site", _("Auf der Website erreichbar")),
            ("here", _("Nur von hier erreichbar")),
            ("groups", _("Aktionsgruppen")),
        )
    ]
    studio_page_menu = [sec for sec in studio_page_menu if sec["items"]]
    # Фикс-секции и C-блоки идут в одном `config["sections"]`; index = глобальный
    # порядок (его пишем в order_*-поля, чтобы при сохранении сохранить чередование).
    sections = []
    cblocks = []
    # UC6-7b: C-блоки страниц (page_blocks) — строки формы для набора «Landing pages»
    # (общий партиал _cb_row; порядок хостов стабильный — по PAGE_BLOCK_HOSTS).
    page_cblocks = []
    # KAT-1/фидбэк 2026-08-26: кроме фикс-страниц, свои блоки может иметь КАЖДАЯ
    # категория (хост «catalog:<slug>») — берём такие хосты из самого конфига.
    # FB-33 M6c1 (решение 10): хосты своих структур (объект, категория, группа) в форме не
    # рисуются — их блоки правит только «Seitenaufbau» этой страницы
    from apps.core import object_structure

    _hosts = list(siteconfig.PAGE_BLOCK_HOSTS) + sorted(
        h
        for h in (config.get("page_blocks") or {})
        if h not in siteconfig.PAGE_BLOCK_HOSTS
        and siteconfig.is_page_block_host(h)
        and not object_structure.is_structure_host(h)
    )
    from apps.core import window_links  # E2: адрес окна блока страницы

    known_slugs: dict = {}  # стопка 15 M5e-3: тип подстраниц → живые слаги (один запрос)

    for host in _hosts:
        stored = (config.get("page_blocks") or {}).get(host) or []
        if not stored:
            continue
        # LB-2: строка «Hauptliste» стоит среди блоков на своей позиции (неявная —
        # первой): владелец видит и двигает основной список, как любой блок.
        host_rows = [
            _main_list_row(host, index, request.tenant)
            if siteconfig.is_main_marker(s)
            else {
                "id": s["id"],
                "type": s["key"],
                "enabled": s["enabled"],
                "data": s["data"],
                "order": index,
                "width": s.get("width", "contained"),
                "pos": s.get("pos", ""),
                "newline": bool(s.get("newline")),
                "visual": s.get("visual") or {},
            }
            # FB-31 P0 (ревью): встроенные строки без id (блок «Kategorien» каталога,
            # строки осей акций P3) — не свои блоки; у Студии для них полей нет, и номера
            # строк Студии их не считают
            for index, s in enumerate(
                [
                    s
                    for s in siteconfig.main_list_sequence(host, stored)
                    if siteconfig.is_main_marker(s) or s.get("id")
                ],
                start=1,
            )
        ]
        # FB-33 стопка 14 E2: «Fenster öffnen» и «Seitenaufbau öffnen» блока страницы ведут в
        # окно этого блока — адрес готов здесь (партиал хоста не разбирает); нет кода — нет ссылки.
        # Вкладка — как у тех же ссылок главной: «Liste» — «Wie», баннер — без вкладки.
        host_code = site_schema.page_code_of_host(host)
        # стопка 15 M5e-3 (S14-E2-ghost, A13): только у живой страницы — блоки удалённой
        # категории, страницы или группы остаются в конфиге; страницы проверяет `host_for`
        # по слагам, загруженным один раз на тип (`known_slugs_for`)
        if "@" in host_code:
            kind = host_code.split("@", 1)[0]
            if kind not in known_slugs:
                known_slugs[kind] = site_schema.known_slugs_for(host_code)
            live = site_schema.known_live_kwargs(host_code, known_slugs[kind])
            if site_schema.host_for(host_code, **live) != host:
                host_code = ""
        for row in host_rows if host_code else ():
            tab = {"list": "wie", "banner": ""}.get(row.get("type"))
            if tab is not None:
                row["window_url"] = window_links.block_window_url(host_code, row["id"], tab)
        page_cblocks.append({"page_key": host, "blocks": host_rows})
    for index, s in enumerate(config["sections"], start=1):
        if s["key"] in siteconfig.REPEATABLE_BLOCKS:
            cblocks.append(
                {
                    "id": s["id"],
                    "type": s["key"],
                    "enabled": s["enabled"],
                    "data": s["data"],
                    "order": index,
                    # UC6-3: текущие ширина/положение — для селектов формы блока.
                    "width": s.get("width", "contained"),
                    "pos": s.get("pos", ""),
                    "newline": bool(s.get("newline")),  # UC6-3a
                    "visual": s.get("visual") or {},  # UC6-6b
                }
            )
            continue
        if s["key"] not in labels:
            continue
        # H0 (архетипы как сущности): секции чужих (неактивных) архетипов скрываем из
        # списка редактора — пекарня не видит Stay/Events/Services/Handwerker. Их рендер
        # на витрине и так гейтится модулем; конфиг сохраняется POST-гардом (carry-forward).
        if not archetypes.section_visible_for(request.tenant, s["key"]):
            continue
        sections.append(
            {
                "key": s["key"],
                "label": labels[s["key"]],
                "enabled": s["enabled"],
                "order": index,
                "icon": siteconfig.SECTION_ICONS.get(s["key"], "🧩"),  # SE-9c: иконка рейла
                "is_grid": s["key"] in siteconfig.GRID_SECTION_DEFAULTS,
                # FB-30: вид «N в строке» показывается по действующему числу колонок
                "layout_preset": siteconfig.preset_for_cols(
                    (s.get("layout") or {}).get("preset", ""), (s.get("layout") or {}).get("cols")
                )
                or "",
                # SE-3c: пер-девайс число колонок (0 для tablet = «авто»).
                "layout_cols": (s.get("layout") or {}).get("cols", ""),
                "layout_mobile": (s.get("layout") or {}).get("mobile", ""),
                "layout_tablet": (s.get("layout") or {}).get("tablet", 0),
                # DS-5: симметрия/лента + плитка категорий (высота фото, инфо).
                "layout_balance": bool((s.get("layout") or {}).get("balance")),
                "layout_scroll": bool((s.get("layout") or {}).get("scroll")),
                # DL-11: хвост неполного ряда ("" = обрезать, "show" = всё)
                "layout_tail": (s.get("layout") or {}).get("tail", ""),
                # LAY-3c: сколько рядов показывать в секции-превью (пусто = как раньше).
                "layout_rows": (s.get("layout") or {}).get("rows", ""),
                "img_h": s.get("img_h", 0),
                "tile_info": s.get("tile_info", []),
                "has_limit": s["key"] in siteconfig.GRID_SECTION_LIMITS,
                "limit": s.get("limit", ""),
                "has_title": s["key"] in siteconfig.SECTION_TITLE_KEYS,
                "title": (config.get("section_titles") or {}).get(s["key"], ""),
                "has_source": s["key"] == "products",
                "source": s.get("source", ""),
                "rows": s.get("rows", ""),  # MEN-24c: кап строк прайс-вида
                "has_viewall": s["key"] in siteconfig.SECTION_VIEWALL_KEYS,
                "show_all": s.get("show_all", True),
                "visual_radius": bool(s.get("visual", {}).get("radius", 0) > 0),
                "visual_radius_px": int(s.get("visual", {}).get("radius", 0)),
                "visual_shadow": bool(s.get("visual", {}).get("shadow", False)),
                "visual_bg": s.get("visual", {}).get("background", ""),
                "visual_padding": int(s.get("visual", {}).get("padding", 0)),
                # SE-3c-mid: на каких устройствах секция скрыта.
                "hidden_on": s.get("hidden_on", []),
                # SE-3e: ширина контейнера секции (contained/full).
                "width": s.get("width", "contained"),
                # H1.5: пер-секционный шрифт (или "" = наследовать глобальный).
                "font": s.get("font", ""),
                # UC6-6d: вариант отображения секции (FAQ и др. из SECTION_STYLES).
                "style": s.get("style", ""),
                "style_options": [
                    (sk, siteconfig.SECTION_STYLE_LABELS.get(sk, sk))
                    for sk in siteconfig.SECTION_STYLES.get(s["key"], ())
                ],
                **_builtin_list_row(config, s),
            }
        )
    preset_options = [
        ("list", _("List")),
        ("cols2", _("2 per row")),
        ("cols3", _("3 per row")),
        ("cols4", _("4 per row")),
        ("cols5", _("5 per row")),  # DS-6
        ("cols6", _("6 per row")),  # DS-6
        ("gallery", _("Gallery")),
    ]
    # DS-5c (HIGH-находка ревью): селект каталога канвы обязан знать прайс-виды —
    # иначе сохранённый preisliste* не матчится ни одной опцией, браузер шлёт
    # первую ("list") и Save молча откатывает вид (класс W0).
    catalog_preset_options = preset_options + [
        (k, siteconfig.SECTION_STYLE_LABELS.get(k, k))
        for k in siteconfig.PAGE_EXTRA_PRESETS["catalog_layout"]
    ]
    # STU-15c: варианты сортировки листингов — из провайдеров фасетов (единый
    # источник с витринным тулбаром: подписи не разъезжаются).
    from apps.core import facets as facets_registry

    # MEN-18: у листинга услуг — свои прайс-виды (тот же класс W0: опция обязана
    # существовать, иначе Save молча откатывает сохранённый вид).
    service_preset_options = preset_options + [
        (k, siteconfig.SECTION_STYLE_LABELS.get(k, k))
        for k in siteconfig.PAGE_EXTRA_PRESETS["service_index_layout"]
    ]
    source_options = [
        ("featured_first", _("Featured first")),
        ("newest", _("Newest")),
        ("featured_only", _("Featured only")),
    ]
    archetypes_enabled = any(s["key"] == "archetypes" and s["enabled"] for s in config["sections"])
    # FB-31 P6: разделы детальных страниц правит «Seitenaufbau» — инспектора в Студии нет.
    # SE-2c-1: живые категории каталога — для parent-select мини-формы «+ Kategorie».
    catalog_categories = []
    if request.tenant.is_module_active("catalog"):
        from apps.catalog.models import Category

        catalog_categories = list(Category.objects.filter(is_active=True))
    # STU-16d: цели пунктов меню — тот же реестр, что у «Menü-Generator».
    from apps.tenants import menu as _menu_mod

    _menu_targets = _menu_mod.target_options(request.tenant)
    # STU-18c/18d: гейт композиций считается ОДИН раз — его читают и плитки
    # каталога/акций (`comp_off`), и строки девяти листингов.
    _comp_gate = _composition_gate(config)
    # STU-19e: settings the cabinet owns — the Studio shows them as a summary + link
    from apps.core import page_settings as _ps

    _stu19 = _ps.summaries(request.tenant)
    # LB-1b: селекторы строк C-блоков считаются один раз — список живых типов питает
    # и селектор типа, и карту видов типов для пилюли охвата блока «Liste».
    _row_lists = _cblock_row_lists(request)
    return render(
        request,
        "tenant/site_home.html",
        {
            "nav": "site",
            "can_edit_prices": _perm_chrome(request.user, "preise.edit"),
            # FB-33 24g: подписи плашки действий — из «+ Block» (`block_catalog.bar_labels`)
            "bar_block_labels": block_catalog.bar_labels(),
            # LAY-6a: язык контента (= язык канвы) и выбор из включённых локалей.
            "content_loc": content_loc,
            # FB-27 R0: отпечаток СОХРАНЁННОЙ структуры (не черновика) — см. Save.
            "struct_hash": site_schema_hash(request.tenant.site_config),
            "content_locales": [
                {"code": code, "label": label}
                for code, label in settings.LANGUAGES
                if code in (getattr(request.tenant, "active_locales", None) or [])
            ],
            "sections": sections,
            "product_detail_layout": siteconfig.product_detail_layout(config),  # DL-16.6
            # STU-15c: дефолт сортировки листингов — префилл + варианты ИЗ провайдеров
            # (те же подписи, что видит посетитель в тулбаре листинга).
            "services_sort": config.get("services_sort", ""),
            "stays_sort": config.get("stays_sort", ""),
            "events_sort": config.get("events_sort", ""),
            "service_sort_options": facets_registry.provider_for("service").sort_options(),
            "stay_sort_options": facets_registry.provider_for("stay").sort_options(),
            "event_sort_options": facets_registry.provider_for("event").sort_options(),
            # STU-15b: раскладка страницы услуги/номера/события — префилл селектов.
            "service_detail_layout": siteconfig.detail_layout(config, "service"),
            "stay_detail_layout": siteconfig.detail_layout(config, "stay"),
            "event_detail_layout": siteconfig.detail_layout(config, "event"),
            "catalog_categories": catalog_categories,
            # SE-7c: область «Меню» — стиль шапки (classic/centered/minimal) + sticky
            # (пункты меню — в полном билдере /dashboard/site/menu/).
            "nav_style": config["nav"]["style"],
            "nav_sticky": config["nav"]["sticky"],
            "nav_styles": siteconfig.NAV_STYLES,
            # STU-12c: колонка «Kopf- & Fußzeile» — CTA шапки + верхний уровень меню.
            "nav_cta": bool(config["nav"].get("cta")),
            "menu_top_items": _menu_rows(config["menus"]["top"]["items"], _menu_targets),
            "menu_target_options": _menu_targets,
            "menus_json": _safe_json(config["menus"]),
            # SE-7d: область «Баннер» — заголовок/текст hero (картинка — на канве/в галерее).
            "hero_title": config["hero_title"],
            "hero_text": config["hero_text"],
            # M3: обложки разделов (archetypes[key].hero_image) — загрузка из билдера.
            "cover_specs": storefront.cover_specs(request.tenant),
            # D.2b: C-блоки (кубики) + типы для кнопок «добавить».
            "cblocks": cblocks,
            "page_cblocks": page_cblocks,  # UC6-7b
            # SE-4a: библиотека сохранённых блок-шаблонов (id/тип/имя) для вставки.
            "block_templates": [
                {"id": tid, "key": t["key"], "label": t["label"]}
                for tid, t in config["block_templates"].items()
            ],
            # SE-4b: библиотека шаблонов страниц (применить/удалить).
            "page_templates": [
                {"id": tid, "label": t["label"], "count": len(t["sections"])}
                for tid, t in config["page_templates"].items()
            ],
            # SE-5b: история версий (откат публикации).
            "history": [
                {"idx": i, "ts": h["ts"], "label": h.get("label", "")}
                for i, h in enumerate(config["history"])
            ],
            # Селекторы строк C-блоков (промо, тип акции, стиль скидки, категории LB-1).
            **_row_lists,
            # UC6-5: карточки библиотеки блоков — иконка + подсказка (вставка даёт
            # демо-данные из siteconfig.CBLOCK_DEMO_DATA). FB-33 M2a: каталог блоков.
            "block_types": block_catalog.studio_block_types(),
            "catalog_preset_options": catalog_preset_options,  # DS-5c: канва-селект каталога
            "service_preset_options": service_preset_options,  # MEN-18: прайс-виды услуг
            "source_options": source_options,
            "archetype_specs": storefront.teaser_specs(request.tenant),
            "archetypes_enabled": archetypes_enabled,
            "root_options": root_options,
            "preview_pages": preview_pages,
            "studio_page_menu": studio_page_menu,
            # UC6-1b: карта «путь → группа» для авто-скоупа панели по фактической
            # странице кадра (селектор страниц из тулбара убран). JSON, не escapejs —
            # тот кодирует дефисы (-) и ломает literal-сравнение путей.
            "preview_page_groups_json": _safe_json(
                {p["url"]: p.get("group") or "home" for p in preview_pages}
            ),
            # STU-7: параметры адреса, ЗАДАЮЩИЕ страницу. Клиент удерживает их в
            # previewPath вместе с путём (реестр — единственный источник списка).
            "studio_page_query_keys_json": _safe_json(list(studio_pages.PAGE_QUERY_KEYS)),
            # STU-2: подписи типов страниц для уровня «эта страница». Клиент берёт
            # код типа с <body> кадра (data-stu-page) — на пути тип не написан.
            "studio_page_labels_json": _safe_json(
                {p.code: str(p.label) for p in (*studio_pages.PAGE_TYPES, studio_pages.OTHER)}
            ),
            # UC6-6c: пресеты типов блоков для двухшагового инсертера «+».
            # UC6-6e: + props пресета — JS рисует миниатюру-картинку варианта.
            "cblock_variants_json": _safe_json(
                {
                    t: [
                        {
                            "key": v["key"],
                            "label": v["label"],
                            "w": v.get("width", ""),
                            "pos": v.get("pos", ""),
                            "align": (v.get("data") or {}).get("align", ""),
                            "color": (v.get("data") or {}).get("color", ""),
                            "side": (v.get("data") or {}).get("side", ""),
                            "rounded": (v.get("data") or {}).get("rounded", ""),
                            "shadow": bool((v.get("visual") or {}).get("shadow")),
                            "bg": (v.get("visual") or {}).get("background", ""),
                            "hint": (v.get("data") or {}).get("style_hint", ""),
                            # ST-7a: высота spacer-варианта для миниатюры.
                            "height": (v.get("data") or {}).get("height", ""),
                            # GK-4: число пар полосы цифр (0 = демо-набор из 3).
                            "count": len((v.get("data") or {}).get("rows", []) or []),
                            # LB-4d: миниатюра блока «Liste» — сетка или лента
                            "out": (v.get("data") or {}).get("out", ""),
                        }
                        for v in _library_variants(request, config, t, vs)
                    ]
                    for t, vs in siteconfig.CBLOCK_VARIANTS.items()
                }
            ),
            # T-6.1: deep-link — канва стартует со страницы, где нажали «Edit design».
            "preview_start_path": _safe_preview_page(request.GET.get("page")),
            # STU-12e: `?block=<id|key>` — открыть настройки этого блока сразу (вставка).
            "open_block": re.sub(r"[^A-Za-z0-9_:-]", "", request.GET.get("block", ""))[:40],
            # STU-12a (1B): «Design des Shops →» уводит в кабинет и обязан вернуть на
            # ТУ ЖЕ страницу канвы (JS обновляет адрес при навигации кадра).
            "studio_return_url": (
                f"{request.path}?page={quote(_safe_preview_page(request.GET.get('page')), safe='/')}"
            ),
            # SE-2a-2/SE-2b-1: per-page инспектор раскладки лендингов (по активным модулям).
            "has_catalog": request.tenant.is_module_active("catalog"),
            # STU-19 review: catalog is a core module, but a "Nur Aktionen" shop has no
            # catalog/cart pages — their Studio rows would be empty shells
            "has_catalog_pages": _catalog_pages_live(request.tenant),
            "catalog_preset": (config.get("catalog_layout") or {}).get("preset", ""),
            # LAY-3b: сами раскладки — для контролов «типа вывода» (сетка/слайдер,
            # ряды, размер страницы, скорость). Пресет остаётся отдельной строкой:
            # его читают прежние селекты и миниатюры.
            "catalog_layout": config.get("catalog_layout") or {},
            "events_layout": config.get("events_index_layout") or {},
            "stay_layout": config.get("stay_index_layout") or {},
            "service_layout": config.get("service_index_layout") or {},
            # LAY-3a-2: раскладки страниц, где сетка была зашита в шаблоне. Имя
            # переменной = ключ конфига, поэтому строка панели и Save читают одно и
            # то же (список живёт в реестре siteconfig.OPTIONAL_PAGE_LAYOUTS).
            # LAY-7c: у страницы акций панель обязана показывать то, что видно на
            # канве: легаси-ключ `promo_layout` включает ту же ленту, что и ось
            # вывода, поэтому режим резолвится ОДНИМ правилом (иначе селект писал
            # бы «Raster» над лентой — ровно та рассинхронизация, ради которой
            # дубль и снимали).
            **{
                key: siteconfig.apply_legacy_promo_slider(
                    config.get(key) or {}, config.get("promo_layout")
                )
                if key == "promo_index_layout"
                else (config.get(key) or {})
                for key in siteconfig.OPTIONAL_PAGE_LAYOUTS
            },
            "catalog_show_filters": config.get("catalog_show_filters", True),
            "catalog_sort": config.get("catalog_sort", "newest"),
            "catalog_subcats_first": config.get("catalog_subcats_first", True),
            # DL-21.1: шаблон корневой страницы каталога + реестр (без preisliste).
            "catalog_page_style": siteconfig.page_template_code(config, "catalog_page_style"),
            "catalog_root_styles": category_styles.root_styles(),
            "cart_show_upsell": config.get("cart_show_upsell", True),
            # STU-5: переехало со страницы «Pages» (см. save-блок выше).
            "menu_prices_on": config.get("menu_show_prices") is not False,
            "menu_labels_on": bool(config.get("menu_labels")),
            "orders_active_for_prices": request.tenant.is_module_active("orders"),
            "is_food_type": _pages_is_food_type(request),
            "related_preset": config["detail_related_layout"]["preset"],
            "has_events": request.tenant.is_module_active("events"),
            "events_preset": (config.get("events_index_layout") or {}).get("preset", ""),
            "has_stays": request.tenant.is_module_active("stays"),
            "stay_preset": (config.get("stay_index_layout") or {}).get("preset", ""),
            "has_booking": request.tenant.is_module_active("booking"),  # UA4-1 slice C
            # UB1-1: пресет листинга услуг; "" = ключ не задан (легаси-грид «Standard»).
            "service_preset": (config.get("service_index_layout") or {}).get("preset", ""),
            "storefront_root": config.get("storefront_root", "home"),
            # M20f: дизайн вживую — текущие значения + варианты шрифта.
            "font": config.get("font", "system"),
            # DL-13 C1: селект стиля баннера (plain/accent/split/fullscreen/bento).
            "hero_style": config.get("hero_style", "plain"),
            "hero_style_options": siteconfig.HERO_STYLE_LABELS,
            "accent": request.tenant.primary_color or "#4f46e5",
            # ST-1b: Look-карточки архетипа (клик выставляет контролы формы) +
            # текущая тема (hidden-input `theme` — round-trip при Save).
            "looks": sitetemplates.looks_for(
                request.tenant.business_type, sitetemplates.layout_of(request.tenant.site_config)
            ),
            "bundles": sitetemplates.bundles_for(
                request.tenant.business_type, request.tenant
            ),  # DS-3c
            "theme": config.get("theme", ""),
            # SE-3b: типографика — текущие значения + варианты для селекторов.
            "typo_weight_head": config["typography"]["weight_head"],
            "typo_line_height": config["typography"]["line_height"],
            "typo_weight_options": [
                (300, _("Light")),
                (400, _("Normal")),
                (500, _("Medium")),
                (600, _("Semibold")),
                (700, _("Bold")),
                (800, _("Extra bold")),
            ],
            "typo_line_height_options": [1.4, 1.5, 1.6, 1.8, 2.0],
            # SE-3a: микрошаблоны «Quick styles» для секций-сеток (распаковка на фронте).
            # SE-2d/SE-3d: текущий глобальный стиль карточек («весь сайт») для контролов.
            "card_radius": config["site_defaults"]["card_radius"],
            "card_shadow": config["site_defaults"]["card_shadow"],
            "card_bg": config["site_defaults"]["card_bg"],
            "card_padding": config["site_defaults"]["card_padding"],
            # DL-19: варианты формы карточки для плиток-предпросмотра (реестр)
            # STU-18b: порядок групп панели — из реестра, а не из разметки.
            "studio_axes": studio_pages.AXES,
            # STU-18c (Р-5): гейт доступности композиций. `available_for` описан
            # волной LAY, но не вызывался ни разу — «Полки» и «Вкладки»
            # предлагались там, где под-сущностей нет, и выбор ничего не менял.
            "comp_off": _comp_gate,
            # STU-18d: строки композиции девяти листингов — данными, а не девятью
            # почти одинаковыми блоками разметки (они разъехались бы при первой
            # правке). Значение читается из ОДНОГО ключа `page_styles`.
            # STU-19e-1: these templates are changed in the cabinet only — the row
            # shows a summary and a link (the registry ⇄ panel lock keeps the row).
            "listing_composition_rows": [
                {
                    "surface": surface,
                    "name": f"{surface}_page_style",
                    "summary": _stu19.get(f"{surface}_page_style"),
                }
                for surface in sorted(compositions.LISTING_SURFACES)
            ],
            "stu19": _stu19,
            "comp_off_note": _("Ohne Unterkategorien oder Sets nicht verfügbar"),
            # STU-18e (Р-3): шрифт и цвет остаются на «Оформлении сайта», но панель
            # показывает, чем оформлен сайт, — иначе владелец правит страницу вслепую.
            "design_look_label": _design_look_label(config),
            # DL-20: шаблон страницы категории — префилл + реестр для плиток.
            "category_page_style": siteconfig.page_template_code(config, "category_page_style"),
            "promo_group_style": siteconfig.page_template_code(config, "promo_group_style"),
            # STU-15a: шаблон страницы одной акции — префилл + реестр для плиток.
            "promo_detail_style": siteconfig.page_template_code(config, "promo_detail_style"),
            "media_shape": config["site_defaults"].get("media_shape", ""),  # DL-10
            "card_slider": config["site_defaults"].get("card_slider", ""),
            # LAY-7c: «сетка или лента» страницы акций — в общей оси вывода, отдельного
            # контрола нет (ключ `promo_layout` остаётся только в хранении легаси-конфигов).
            # DL-21.2: шаблон обзорной страницы акций + реестр для плиток.
            "promo_page_style": siteconfig.page_template_code(config, "promo_page_style"),
            "promo_page_styles": group_styles.PROMO_PAGE_STYLES,
            # DL-2/DL-17.3: префилл контролов фона страницы и хрома карточек.
            "page_bg": config["site_defaults"].get("page_bg", ""),
            "card_chrome": config["site_defaults"].get("card_chrome", ""),
            "text_width": config["site_defaults"].get("text_width", ""),
            # O-2: дефолтный вид выбора вариантов + реестр видов для селекта.
            "variant_style": config["site_defaults"].get("variant_style", ""),
            "variant_styles": VARIANT_STYLES,
            # M20d: контент-секции — те же поля/партиал, что на «Site».
            "config": config,
            "faq_text": siteconfig.pairs_to_text(config["faq"], "q", "a"),
            # LAY-1b: FAQ правится ПАРАМИ полей (запрос владельца) — слоты дорастают
            # после Save на один пустой, как в редакторе Finder (FD-3) и в attributes/
            # FAQ услуги. `faq_text` оставлен: его читают старые формы и демо-киты.
            "faq_rows": [
                {"i": i, "q": f.get("q", ""), "a": f.get("a", "")}
                for i, f in enumerate(list(config["faq"]) + [{}])
            ],
            # FB-33 M3-5b: отпечаток списка, с которого открыта форма (номера полей — его
            # индексы; Save из устаревшей вкладки сопоставит переводы по тексту)
            "faq_base": faq_content.fingerprint(config["faq"]),
            # FB-33 стопка 15 M5e-1a (A3): отпечатки СОХРАНЁННЫХ текстов секций главной —
            # Save из устаревшей вкладки (или с восстановленного черновика) не вернёт тексты,
            # записанные тем временем окном блока или канвой
            # S15-draft-fp: форма на `_draft` несёт отпечатки, с которых набран он (`_draft_htx`),
            # а не опубликованные — иначе Save её не заметил бы тексты окна после черновика
            "htx_base": {
                **home_texts.fingerprints(siteconfig.normalize(request.tenant.site_config)),
                **(_draft_htx(raw_cfg) if from_draft else {}),
            },
            "testimonials_text": siteconfig.testimonials_to_text(config["testimonials"]),
            "process_text": siteconfig.pairs_to_text(config["process"], "title", "text"),
            "team_text": "\n".join(
                f"{m['name']} | {m['role']}".rstrip(" |") for m in config["team"]
            ),
            "trust_marks_text": "\n".join(config["trust"]["marks"]),
            # W11-5: quick-start (шаблоны витрины + демо) — перенос со страницы «Site».
            "site_templates": sitetemplates.template_cards(request.tenant.business_type),
            "has_demo": demo.has_demo(request.tenant),
        },
    )


def _cover_archetype_keys(tenant) -> set:
    from apps.tenants import storefront

    return {s["key"] for s in storefront.cover_specs(tenant)}


def _cover_gallery_access(key: str) -> tuple:
    """(читать, писать) галерею раздела `archetypes[key]` — для `_upload_photos` / `_delete_photo`."""

    def read(cfg):
        return ((cfg.get("archetypes") or {}).get(key) or {}).get("gallery")

    def write(cfg, rows):
        config_write.put(cfg, rows, "archetypes", key, "gallery")

    return read, write


def _upload_cover_gallery(request, key: str) -> None:
    """S3b: загрузить фото в галерею раздела key (site_config['archetypes'][key])."""
    from apps.tenants import siteconfig

    if key not in _cover_archetype_keys(request.tenant):
        return
    read, write = _cover_gallery_access(key)
    _upload_photos(
        request, folder="cover", cap=siteconfig._MAX_COVER_GALLERY, read=read, write=write
    )


def _upload_cover_hero(request, key: str) -> None:
    """Загрузить ОДНО фото как баннер раздела (archetypes[key]['hero_image']) —
    альтернатива вводу URL вручную. Реюз save_product_image (валидация + storage)."""
    from django.core.exceptions import ValidationError

    from apps.catalog.images import save_product_image

    if key not in _cover_archetype_keys(request.tenant):
        return
    upload = request.FILES.get("image")
    if not upload:
        return
    try:
        ref = save_product_image(upload, folder="cover")
    except ValidationError as exc:
        messages.error(request, f"{upload.name}: {'; '.join(exc.messages)}")
        return

    def put_hero(cfg):
        config_write.put(cfg, ref["url"], "archetypes", key, "hero_image")
        return cfg

    _studio_update(request, put_hero)
    messages.success(request, _("Banner hochgeladen."))


def _delete_cover_image(request, key: str, image_id: str) -> None:
    read, write = _cover_gallery_access(key)
    _delete_photo(request, image_id, read=read, write=write)


@login_required
def site_preview(request):
    """Live-предпросмотр витрины (Z): актуальный сайт в iframe + переключатель
    ширины (Desktop/Tablet/Mobile)."""
    return render(request, "tenant/site_preview.html", {"nav": "site"})


@login_required
@require_POST
def site_preview_draft(request):
    """V1 live-preview: принять черновик композиции главной (sections +
    оверрайды тизеров) из конструктора, смёржить в текущий site_config и
    положить в сессию. Витрина `/?preview=1` рендерит этот черновик — без записи
    в БД. Возврат 204."""
    import json

    from django.http import HttpResponse

    from apps.tenants import siteconfig

    # FB-33 24i: мусор, JSON-массив или строка в теле — 400 с записью в лог, не 500 (`data.get`)
    # и не молчаливое «пустое» превью
    try:
        data = json.loads(request.body or b"{}")
    except (ValueError, TypeError, RecursionError):  # RecursionError — глубокая вложенность
        data = None
    if not isinstance(data, dict):
        logging.getLogger(__name__).warning(
            "studio preview draft: body is not a JSON object (%s, %d bytes)",
            request.tenant.schema_name,
            len(request.body or b""),
        )
        return HttpResponse(status=400)
    cfg = siteconfig.normalize(request.tenant.site_config)
    if isinstance(data.get("sections"), list):
        known = {k for k, _l, _d in siteconfig.SECTIONS}
        seen, rows = set(), []
        stored_view = {
            s["key"]: s for s in cfg["sections"] if isinstance(s, dict) and "id" not in s
        }
        for item in data["sections"]:
            key = item.get("key") if isinstance(item, dict) else None
            if key in known and key not in seen:
                row = {"key": key, "enabled": bool(item.get("enabled"))}
                # FB-33 M7d-fs: «Feinschliff» из Студии снят — вид секции черновик берёт из
                # сохранённого; присланное (старая вкладка) поверх него отражается в превью.
                stored_row = stored_view.get(key) or {}
                row.update(
                    {k: copy.deepcopy(stored_row[k]) for k in _STUDIO_VIEW_KEYS if k in stored_row}
                )
                # M20U-7: пресет раскладки секции-сетки — отражаем в превью.
                lay = item.get("layout") if isinstance(item, dict) else None
                if key in siteconfig.GRID_SECTION_DEFAULTS and isinstance(lay, dict):
                    sub = {}
                    if lay.get("preset") in siteconfig.LAYOUT_PRESETS:
                        sub["preset"] = lay["preset"]
                    # SE-3c: пер-девайс число колонок → в превью (normalize клампит).
                    for fld in ("cols", "mobile", "tablet"):
                        if isinstance(lay.get(fld), (int, str)):
                            sub[fld] = lay[fld]
                    # DS-5: симметрия/лента → в превью (только truthy).
                    for fld in ("balance", "scroll"):
                        if lay.get(fld):
                            sub[fld] = True
                    # DL-17.3: хвост неполного ряда (show/fill/spread) → в превью.
                    if lay.get("tail") in siteconfig._LAYOUT_TAILS:
                        sub["tail"] = lay["tail"]
                    if sub:
                        row["layout"] = {**(row.get("layout") or {}), **sub}
                # DS-5: плитка категорий → в превью (normalize клампит/whitelist).
                if key == "categories":
                    if isinstance(item.get("img_h"), (int, str)):
                        row["img_h"] = item["img_h"]
                    if isinstance(item.get("tile_info"), list):
                        row["tile_info"] = item["tile_info"]
                # M20U-7: лимит секции-превью → в черновик (normalize клампит).
                if key in siteconfig.GRID_SECTION_LIMITS and isinstance(
                    item.get("limit"), (int, str)
                ):
                    row["limit"] = item["limit"]
                # M20U-7: источник товаров → в черновик.
                if key == "products" and item.get("source") in siteconfig.PRODUCT_SOURCES:
                    row["source"] = item["source"]
                # MEN-24c: кап строк прайс-вида → в черновик (normalize клампит).
                if key == "products" and isinstance(item.get("rows"), (int, str)):
                    row["rows"] = item["rows"]
                # M20U-7: видимость «View all» → в черновик.
                if key in siteconfig.SECTION_VIEWALL_KEYS and "show_all" in item:
                    row["show_all"] = bool(item["show_all"])
                # SE-3d: визуальные параметры секции (radius/shadow/bg/padding) →
                # в черновик для live-preview (normalize/_clean_visual санитайзит).
                if isinstance(item.get("visual"), dict):
                    row["visual"] = item["visual"]
                # SE-3c-mid: скрыть секцию на устройстве → в превью.
                if isinstance(item.get("hidden_on"), list):
                    row["hidden_on"] = item["hidden_on"]
                # SE-3e: ширина контейнера секции (contained/full) → в превью.
                if item.get("width") in ("contained", "full"):
                    row["width"] = item["width"]
                if item.get("style"):
                    row["style"] = item["style"]  # UC6-6d
                # H1.5: пер-секционный шрифт → в превью (normalize валидирует по FONTS).
                if "font" in item:
                    row["font"] = item["font"]
                # LB-4b: оси «ЧТО» встроенного списка (фильтр/сортировка/форма карточки)
                # → в черновик; normalize оставит только поля источника строки. Без этой
                # ветки фильтр строки на канве не действовал до Save (найдено стендом).
                if key in siteconfig.BUILTIN_LIST_SOURCES and isinstance(item.get("data"), dict):
                    row["data"] = item["data"]
                rows.append(row)
                seen.add(key)
            elif siteconfig.cblock_type(key):
                # D.2b: C-блок (text/image/…) — ключ-ТИП повторяется, различаем по id
                # (не дедупим по ключу!). Без этой ветки cblocks выпадали из черновика
                # → только что добавленный блок «не появлялся» в live-preview редактора.
                cbid = item.get("id") if isinstance(item, dict) else None
                if isinstance(cbid, str) and cbid and cbid not in seen:
                    cb = {"key": key, "id": cbid, "enabled": bool(item.get("enabled"))}
                    if isinstance(item.get("data"), dict):
                        cb["data"] = item["data"]
                    # UC6-3: + w23/w12 и положение (normalize валидирует по CBLOCK_WIDTHS).
                    if item.get("width") in siteconfig.CBLOCK_WIDTHS:
                        cb["width"] = item["width"]
                    if item.get("pos") in ("left", "right"):
                        cb["pos"] = item["pos"]
                    if item.get("newline"):
                        cb["newline"] = True  # UC6-3a
                    if isinstance(item.get("visual"), dict):
                        cb["visual"] = item["visual"]  # UC6-6b
                    if "font" in item:
                        cb["font"] = item["font"]
                    if isinstance(item.get("hidden_on"), list):
                        cb["hidden_on"] = item["hidden_on"]
                    rows.append(cb)
                    seen.add(cbid)
        if rows:
            # FB-27 R8: превью = результат Save — порядок, состав, видимость и ширина
            # блоков как сохранено; черновик несёт только содержимое и вид.
            rows = site_schema.merge_structure(cfg["sections"], rows, fixed=True)
            # LB-2 §11.7: превью = результат Save — переводы за своими блоками.
            siteconfig.realign_block_overlays(cfg, new_sections=rows)
            cfg["sections"] = rows
    # FB-33 стопка 15 M5e-1a: тексты главной в превью пишет тот же `home_texts`, что и Save;
    # переводы превью не трогает (`translating=True`, как раньше)
    if isinstance(data.get("archetypes"), dict):
        _teasers = {}
        for key, ov in data["archetypes"].items():
            if isinstance(ov, dict):
                _teasers[f"arch_label_{key}"] = str(ov.get("label", ""))
                _teasers[f"arch_blurb_{key}"] = str(ov.get("blurb", ""))
                if not ov.get("hidden"):
                    _teasers[f"arch_visible_{key}"] = "on"
        home_texts.put(cfg, "archetypes", _teasers.get, translating=True, tenant=request.tenant)
        home_texts.put_teaser_visibility(cfg, _teasers.get, request.tenant)
    # M20U-7: кастомные заголовки секций — в превью (normalize чистит ключи/длину). FB-33 E5
    # (ревью M6): как Save — из черновика только ключи формы, прочие — сохранённые
    if isinstance(data.get("section_titles"), dict):
        kept = cfg.get("section_titles")
        cfg["section_titles"] = {
            **{
                k: v
                for k, v in (kept.items() if isinstance(kept, dict) else ())
                if k not in siteconfig.SECTION_TITLE_KEYS
            },
            **{
                k: v
                for k, v in data["section_titles"].items()
                if k in siteconfig.SECTION_TITLE_KEYS
            },
        }
    # H1: описания секций — в превью (normalize чистит ключи/длину).
    if isinstance(data.get("section_intros"), dict):
        cfg["section_intros"] = data["section_intros"]
    # UC2-1 (слайс B): все page-scoped ключи драфта (детальные секции, раскладки
    # лендингов, catalog-флаги/сорт, корзина) — одним generic-наложением по
    # реестру siteconfig.PAGE_CONFIG_KEYS; семантика веток 1:1 (см. план-док).
    siteconfig.apply_page_payload(cfg, data)
    # UC6-7b: C-блоки страниц — passthrough целиком (collect шлёт ВСЕ хосты из
    # формы, включая опустевшие после удаления); normalize_page_blocks чистит
    # (whitelist хостов, _clean_cblock, кап) на normalize ниже.
    if isinstance(data.get("page_blocks"), dict):
        # FB-27 R8: хосты и состав страниц — как сохранено (см. Save).
        # M6c1: блоки своих структур черновик Студии не несёт (решение 10)
        from apps.core import object_structure

        pages = site_schema.merge_pages(
            cfg.get("page_blocks") or {},
            {
                h: b
                for h, b in data["page_blocks"].items()
                if isinstance(b, list) and not object_structure.is_structure_host(h)
            },
        )
        siteconfig.realign_block_overlays(cfg, new_page_blocks=pages)
        cfg["page_blocks"] = pages
    # SE-2d: глобальный стиль карточек («весь сайт») — в превью (normalize_site_defaults
    # клампит). Применяется через context-процессор на любой странице под ?preview=1.
    if isinstance(data.get("site_defaults"), dict):
        # DL-17.3: МЕРДЖ, а не замена: форма присылает только свои оси, а в
        # site_defaults живут и ключи без контрола в этой форме — замена гасила
        # их в превью, хотя Save сохранял (класс W0: «превью врёт о результате»).
        _sd = cfg.get("site_defaults")
        cfg["site_defaults"] = {**(_sd if isinstance(_sd, dict) else {}), **data["site_defaults"]}
    # SE-3b: глобальная типографика → в превью (normalize_typography клампит).
    if isinstance(data.get("typography"), dict):
        cfg["typography"] = data["typography"]
    # M20f: дизайн вживую — шрифт + стиль hero (поля site_config).
    if data.get("font") in siteconfig.FONTS:
        cfg["font"] = data["font"]
    if data.get("hero_style") in siteconfig.HERO_STYLES:
        cfg["hero_style"] = data["hero_style"]
    # ST-1b: тёмный Look → в превью (пустое значение снимает тёмную тему).
    if "theme" in data:
        if data.get("theme") == "dark":
            cfg["theme"] = "dark"
        else:
            cfg.pop("theme", None)
    # STU-12c: дерево меню из колонки «Kopf- & Fußzeile» → в превью (только валидное;
    # мусор не трогает сохранённое). Идёт ДО стиля — зеркало стиля ложится поверх.
    _menus = data.get("menus")
    if isinstance(_menus, dict) and ("top" in _menus or "bottom" in _menus):
        cfg["menus"] = _menus
    # STU-12c: CTA шапки (nav.cta) — bool, иначе не трогаем.
    if isinstance(data.get("nav_cta"), bool):
        _nav = dict(cfg.get("nav") or {})
        if data["nav_cta"]:
            _nav["cta"] = True
        else:
            _nav.pop("cta", None)
        cfg["nav"] = _nav
    # SE-8b: стиль шапки (Меню) + заголовок/текст баннера → в превью (видно вживую).
    if data.get("nav_style") in siteconfig.NAV_STYLES:
        nav = dict(cfg.get("nav") or {})
        nav["style"] = data["nav_style"]
        nav["sticky"] = bool(data.get("nav_sticky"))
        cfg["nav"] = nav
        # STU-12c: шапка читает menus.top (top_meta) — зеркалим стиль/sticky и в
        # материализованное дерево, как делает Save (иначе в превью стиль не менялся).
        _mm = cfg.get("menus")
        if isinstance(_mm, dict) and isinstance(_mm.get("top"), dict):
            _mm["top"]["style"] = nav["style"]
            _mm["top"]["sticky"] = nav["sticky"]

    def _draft_get(name, default=None):
        value = data.get(name)
        return value if isinstance(value, str) else default

    home_texts.put(cfg, "hero", _draft_get, translating=True)
    # W11-5: фон баннера (URL) и быстрый заказ на карточках — перенесены со страницы
    # «Site» в билдер; в превью, иначе правка видна только после Save.
    if isinstance(data.get("hero_image"), str):
        cfg["hero_image"] = data["hero_image"].strip()
    # LAY-1a: тексты «О нас» — в живой черновик (иначе правка видна только после Save).
    home_texts.put(cfg, "about", _draft_get, translating=True)
    if isinstance(data.get("quick_add"), bool):
        cfg["quick_add"] = data["quick_add"]
    if isinstance(data.get("wishlist"), bool):
        cfg["wishlist"] = data["wishlist"]
    # M20d: контент-секции — отражаем в превью, только если присланы (иначе не трём).
    if any(k in data for k in siteconfig.CONTENT_FIELDS):
        _parsed = siteconfig.parse_content_sections(data.get)
        for _key in home_texts.CONTENT_KEYS:
            _parsed.pop(_key, None)
            home_texts.put(cfg, _key, _draft_get, translating=True)
        if "faq_present" not in data and "faq_text" not in data:
            # FB-33 M3-5b: вопросов FAQ в присланном нет (пары полей превью не шлёт) —
            # черновик их не стирает (иначе восстановленный `_draft` открыл бы Студию с
            # пустым FAQ, и Save стёр бы вопросы)
            _parsed.pop("faq", None)
        cfg.update(_parsed)
    draft = siteconfig.normalize(cfg)
    # Акцент — отдельное поле Tenant; кладём override в черновик как `_accent`
    # (валидный hex), читается context-процессором под ?preview=1.
    accent = data.get("accent")
    if isinstance(accent, str) and re.fullmatch(r"#[0-9a-fA-F]{6}", accent.strip()):
        draft["_accent"] = accent.strip()
    # SE-5b-2: автосейв черновика в БД — переживает закрытие браузера/смену устройства
    # (сессия теряется, черновик — нет). Пишем через .update(): (1) не триггерит сигнал
    # сброса кэша витрины (опубликованный контент не менялся), (2) дешевле полного save().
    # `_draft`/`_draft_ts` — служебные: normalize() дропает их из выдачи, push_history —
    # из истории, так что опубликованная витрина и история остаются чистыми.
    from apps.core import page_settings
    from apps.tenants.models import Tenant

    # LAY-6b: черновик помечаем языком, на котором он набран. Иначе русский черновик
    # восстановился бы в НЕМЕЦКОЙ форме, и следующий Save записал бы русские строки в
    # базу — та самая порча, ради которой затевалась волна.
    # FB-27 R0: опубликованное берём СВЕЖЕЙ строкой под блокировкой, а не из
    # `request.tenant` — тот загружен в начале запроса, и схема, сохранённая тем
    # временем в «Seitenaufbau», была бы стёрта.
    with transaction.atomic():
        row = Tenant.objects.select_for_update().only("site_config").get(pk=request.tenant.pk)
        published = row.site_config if isinstance(row.site_config, dict) else {}
        # STU-19a, FB-33 32-G3: настройки кабинета в черновике — из строки под блокировкой
        draft = page_settings.protect_owned(
            request.tenant, draft, stored=siteconfig.normalize(copy.deepcopy(published))
        )
        # FB-33 M6c1 (решение 10): хосты своих структур в черновике — как опубликовано; в
        # `_draft` базы их нет вовсе (ревью DR-M3): восстановление берёт их из опубликованного
        draft = _studio_keeps_structures(draft, published)
        # FB-33 28g (M4): фото C-блока, заменённое на канве другой вкладкой, — по свежей строке
        _keep_fresh_cblock_photo(
            draft,
            _photo_fresh_cfgs(row, siteconfig.content_locale(request, request.tenant)),
            _draft_photo_url0(data),
        )
        # FB-33 30d (29h, решение §3 п. 3), 31c1: адреса фото черновика — то же правило, что у Save,
        # со свежей строкой; отказ молча (автосейв без сообщений, причину покажет Save)
        draft, _refused = _guard_draft_photos(
            request.tenant, draft, published, "studio preview draft"
        )
        new_cfg = {
            **published,
            "_draft": _studio_keeps_structures(draft, {}),
            "_draft_ts": timezone.now().isoformat(),
            "_draft_lang": siteconfig.content_locale(request, request.tenant),
        }
        # S15-draft-fp: отпечатки секций формы автосохранения; тело без них ключ не трогает
        # (старая вкладка: ложный STALE лучше тихой потери текста окна). Карта ПОЛНАЯ: секции
        # вне тела — отпечаток опубликованного, из которого черновик берёт их тексты (не
        # прошлый `_draft_htx`: тот дал бы ложный STALE, пропуск — тихую перезапись)
        raw_htx = data.get("htx_base")
        htx = _draft_htx({"_draft_htx": raw_htx})
        if isinstance(raw_htx, dict) and len(htx) < len(raw_htx):
            logging.getLogger(__name__).info(
                "studio autosave: htx_base dropped %d of %d entries",
                len(raw_htx) - len(htx),
                len(raw_htx),
            )
        if htx:
            base = home_texts.fingerprints(siteconfig.normalize(published))
            new_cfg["_draft_htx"] = {**base, **htx}
        Tenant.objects.filter(pk=row.pk).update(site_config=new_cfg)
    request.session["site_preview_draft"] = draft
    return HttpResponse(status=204)


SHARE_PREVIEW_TTL = 7 * 24 * 3600  # A4: срок жизни share-ссылки на черновик


@login_required
@require_POST
def share_preview_issue(request):
    """A4: выпуск share-ссылки на превью черновика (read-only, без логина).

    Снапшот фиксируется В МОМЕНТ выпуска (cache, TTL 7 дней) — дальнейшие
    правки владельца ссылку не меняют. Источник: черновик сессии → БД-`_draft`
    (автосейв) → нормализованный опубликованный конфиг. Просмотр —
    `shared_preview` (promotions.public_views): снапшот в сессию посетителя
    → `/?preview=1` (штатный draft-путь витрины).
    """
    import secrets

    from django.core.cache import cache
    from django.http import JsonResponse

    from apps.tenants import siteconfig

    raw = request.tenant.site_config if isinstance(request.tenant.site_config, dict) else {}
    draft = request.session.get("site_preview_draft")
    if not isinstance(draft, dict):
        db_draft = raw.get("_draft")
        draft = db_draft if isinstance(db_draft, dict) else siteconfig.normalize(raw)
    # FB-33 31c2: старый черновик с внешним адресом фото посетителям не раздаём
    draft, _refused = _guard_draft_photos(request.tenant, draft, raw, "share preview")
    # хостов своих структур в `_draft` нет — без них посетитель увидел бы страницы без блоков
    draft = _studio_keeps_structures(draft, raw)
    token = secrets.token_urlsafe(32)
    cache.set(f"share_preview:{token}", draft, SHARE_PREVIEW_TTL)
    from django.urls import reverse

    return JsonResponse(
        {"url": request.build_absolute_uri(reverse("shared-preview", args=[token]))}
    )


@login_required
@require_POST
def site_cblock_photo_edit(request):
    """UC6-4: замена фото C-блока (image/image_text) прямо на канве превью.

    Файл — реюз save_product_image (валидация+storage); новый url пишем в data
    блока ПУБЛИКУЕМОГО конфига и зеркалим в сессионный черновик + БД-`_draft`
    (иначе следующий push() черновика откатит фото на старое из формы — форму
    синхронизирует JS по ответу {url})."""
    from django.core.exceptions import ValidationError
    from django.http import JsonResponse

    from apps.catalog.images import (
        CBLOCK_FOLDER,
        delete_stored_image,
        photo_error,
        save_product_image,
    )
    from apps.tenants import siteconfig

    bid = (request.POST.get("pk") or "").strip()
    upload = request.FILES.get("image")
    if not bid or not upload:
        return JsonResponse({"error": _("Kein Bild ausgewählt.")}, status=400)
    try:
        ref = save_product_image(upload, folder=CBLOCK_FOLDER)
    except ValidationError as exc:
        return photo_error(exc)  # FB-33 29b: один писатель ответа
    if not siteconfig.photo_url_ok(ref["url"]):
        # FB-33 29c: адрес своего хранилища обязан пройти тот же помощник, что Save Студии;
        # не прошёл — настройка хранилища расходится с проверкой: громко, конфиг не трогаем
        logging.getLogger(__name__).error(
            "studio: stored cblock photo url refused by photo_url_ok: %r", ref["url"][:200]
        )
        try:
            delete_stored_image(ref)
        except Exception:  # noqa: BLE001 — 29-B-review-low (5): сбой хранилища — лог, ответ прежний
            logging.getLogger(__name__).exception(
                "studio: refused cblock photo not deleted: %r", ref.get("path")
            )
        return JsonResponse({"error": _("Ungültige URL.")}, status=400)

    def _patch(cfg_dict) -> bool:
        hit = False
        for s in cfg_dict.get("sections", []):
            if (
                isinstance(s, dict)
                and s.get("id") == bid
                and s.get("key") in _PHOTO_CBLOCKS  # FB-33 29b: одна константа (28g)
            ):
                data = dict(s.get("data") or {})
                data["url"] = ref["url"]
                s["data"] = data
                hit = True
        return hit

    from apps.tenants.models import Tenant

    # FB-33 24j (Л50): опубликованное и `_draft*` читаем СВЕЖЕЙ строкой под той же блокировкой, что
    # пишем, — `request.tenant` загружен в начале запроса, и автосохранение/Save другой вкладки,
    # успевшее тем временем, иначе откатилось бы (`_draft`/`_draft_ts`/`_draft_htx`, тексты).
    # Запись — `_studio_store` (save только site_config/updated_at: сброс кэша витрины SE-5a).
    # FB-33 26d (24B-1): блок, которого ещё нет в опубликованном (добавлен в черновике), — патчим
    # черновик (БД-`_draft` и сессию), опубликованное не трогаем: фото появится при публикации.
    sess = request.session.get("site_preview_draft")
    # FB-33 28h: глубокая копия — `_patch` меняет вложенные секции, сессия не тронута до записи
    sess = copy.deepcopy(sess) if isinstance(sess, dict) else None
    in_session = sess is not None and _patch(sess)
    with transaction.atomic():
        row = Tenant.objects.select_for_update().only("site_config").get(pk=request.tenant.pk)
        published = row.site_config if isinstance(row.site_config, dict) else {}
        cfg = siteconfig.normalize(published)
        found = _patch(cfg)
        # SE-5b-2: `_draft` живёт вне normalize — патчим и его, чтобы восстановление
        # черновика не вернуло старое фото.
        db_draft = published.get("_draft")
        draft = siteconfig.normalize(db_draft) if isinstance(db_draft, dict) else None
        in_draft = draft is not None and _patch(draft)
        if found or in_draft:
            new_cfg = siteconfig.normalize(cfg)
            if draft is not None:
                new_cfg = {**new_cfg, "_draft": draft, "_draft_ts": published.get("_draft_ts", "")}
                if _draft_htx(published):  # S15-draft-fp: отпечатки черновика переживают патч фото
                    new_cfg["_draft_htx"] = _draft_htx(published)
                # LAY-6b: метка языка черновика переживает патч фото — иначе ru-черновик откроется в
                # немецкой форме, и Save запишет русские строки в базу (normalize метку сбрасывает)
                if published.get("_draft_lang"):
                    new_cfg["_draft_lang"] = published["_draft_lang"]
            _studio_store(request.tenant, new_cfg, row.site_config)  # FB-33 M6c1: одна точка записи
    if not (found or in_draft or in_session):
        # блока нет нигде (удалён другой вкладкой) — файл не оставляем сиротой
        logging.getLogger(__name__).warning(
            "studio photo patch: block %s not found (%s)", bid[:64], request.tenant.schema_name
        )
        delete_stored_image(ref)
        return JsonResponse(
            {"error": _("Block nicht mehr vorhanden — Seite neu laden.")}, status=404
        )
    if in_session:
        request.session["site_preview_draft"] = sess
    return JsonResponse({"url": ref["url"]})


@login_required
@require_POST
def site_inline_edit(request):
    """V3 inline-edit: сохранить одно текстовое поле, отредактированное прямо на
    превью (contenteditable). Белый список полей — тексты hero/about; запись в
    site_config. Возврат 204."""
    import json

    from django.http import HttpResponse, HttpResponseBadRequest

    from apps.tenants import siteconfig

    try:
        data = json.loads(request.body or b"{}")
    except (ValueError, TypeError):
        return HttpResponseBadRequest()
    field = data.get("field")
    value = data.get("value", "")
    if not isinstance(value, str):
        return HttpResponseBadRequest()  # ревью M5e-1a №6: не текст — не «пустая строка»
    value = value.strip()
    cfg = _studio_config(request)
    # LAY-6c: сначала РАЗБИРАЕМ поле в путь, потом решаем, куда писать — в базу или
    # в перевод. Раньше запись была вшита в каждую ветку, и локаль учесть было негде:
    # правка русского текста уходила в немецкое поле, немецкая витрина показывала
    # русскую фразу, а на канве правка не появлялась вовсе (оверлей замещает базу).
    path = None
    if field in home_texts.INLINE_FIELDS:
        # FB-33 стопка 15 M5e-1a: тексты главной (баннер, «О нас», CTA) — один писатель
        # `home_texts.set_text` (правка немецкого снимает перевод этого поля, потолки), под
        # блокировкой строки бизнеса и от СВЕЖЕГО конфига (Студия или окно блока могли
        # записать тексты тем временем)
        from apps.tenants.models import Tenant

        key, name = home_texts.INLINE_FIELDS[field]
        locale = (data.get("locale") or "").strip()
        if not siteconfig.is_translation_locale(request.tenant, locale):
            locale = ""
        with transaction.atomic():
            locked = Tenant.objects.select_for_update().get(pk=request.tenant.pk)
            cfg = siteconfig.normalize(locked.site_config)
            result = home_texts.set_text(cfg, key, name, value, locale)
            if result == home_texts.REJECTED:
                return HttpResponse(status=422)  # небезопасная ссылка — не записано
            _studio_store(locked, siteconfig.normalize(cfg), locked.site_config)
        request.tenant.site_config = locked.site_config
        if result == home_texts.CAPPED:
            # ревью №4: обрезанное — ответ с тем, что сохранено (канва показывает правду)
            from django.http import JsonResponse

            stored = (
                siteconfig.localize(locked.site_config, locale) if locale else locked.site_config
            )
            return JsonResponse({"capped": True, "value": home_texts.values(stored, key)[name]})
        return HttpResponse(status=204)
    from apps.core import page_title

    head_field = page_title.inline_field(field)
    if head_field is not None:
        # стопка 15 M5e-2b (ревью 1): шапка списка и каталога — тем же писателем и потолками,
        # что окно (`page_title.set_field`), под блокировкой строки бизнеса и от свежего конфига
        from apps.tenants.models import Tenant

        host, name = head_field
        locale = (data.get("locale") or "").strip()
        if not siteconfig.is_translation_locale(request.tenant, locale):
            locale = ""
        with transaction.atomic():
            locked = Tenant.objects.select_for_update().get(pk=request.tenant.pk)
            cfg = siteconfig.normalize(locked.site_config)
            result = page_title.set_field(cfg, host, name, value, locale)
            _studio_store(locked, siteconfig.normalize(cfg), locked.site_config)
        request.tenant.site_config = locked.site_config
        if result == page_title.CAPPED:
            from django.http import JsonResponse

            stored = (
                siteconfig.localize(locked.site_config, locale) if locale else locked.site_config
            )
            return JsonResponse(
                {"capped": True, "value": page_title.shown_text(stored, host, name)}
            )
        return HttpResponse(status=204)
    if field in siteconfig.TEXT_FIELDS:
        path = (field,)
    elif field in siteconfig.NESTED_TEXT_FIELDS:
        # M20: вложенное поле секции ("cta.title") — пишем в дочерний словарь.
        path = tuple(field.split(".", 1))
    elif field and field.startswith("section_titles."):
        # V3+: заголовки секций главной правятся прямо на превью (клик по «heading»).
        key = field.split(".", 1)[1]
        if key not in siteconfig.SECTION_TITLE_KEYS:
            return HttpResponseBadRequest()
        path = ("section_titles", key)  # пусто → normalize вернёт дефолтный заголовок
    elif field and field.startswith("faq."):
        # LAY-1b: пара FAQ правится прямо в блоке на канве («faq.<i>.q» / «faq.<i>.a»).
        # Индекс обязан существовать: контент-эндпоинт не создаёт новых вопросов —
        # их добавляют в панели, иначе мусорный индекс молча плодил бы пустые пары.
        parts = field.split(".")
        if len(parts) != 3 or parts[2] not in ("q", "a") or not parts[1].isdigit():
            return HttpResponseBadRequest()
        # FB-33 M3-5b: запись — `faq_content.set_text` (правка немецкого снимает перевод
        # именно этого поля, как у Студии и окна блока); пустой вопрос удалил бы пару
        # Ревью M3-5b: под блокировкой строки бизнеса и от СВЕЖЕГО конфига (Студия или окно
        # блока могли записать вопросы тем временем); отпечаток списка, если канва его прислала
        # (`faq_base`), не совпал — номер вопроса устарел, отказ 409.
        from apps.tenants.models import Tenant

        locale = (data.get("locale") or "").strip()
        if not siteconfig.is_translation_locale(request.tenant, locale):
            locale = ""
        with transaction.atomic():
            locked = Tenant.objects.select_for_update().get(pk=request.tenant.pk)
            cfg = siteconfig.normalize(locked.site_config)
            base = data.get("faq_base")
            if isinstance(base, str) and base and base != faq_content.fingerprint(cfg["faq"]):
                return HttpResponse(status=409)
            if not faq_content.set_text(cfg, int(parts[1]), parts[2], value, locale):
                return HttpResponseBadRequest()
            _studio_store(locked, siteconfig.normalize(cfg), locked.site_config)
        request.tenant.site_config = locked.site_config
        return HttpResponse(status=204)
    elif field and field.startswith("section_intros."):
        # H1: описания секций главной правятся инлайн на превью (как заголовки).
        key = field.split(".", 1)[1]
        if key not in siteconfig.SECTION_INTRO_KEYS:
            return HttpResponseBadRequest()
        path = ("section_intros", key)  # пусто → normalize уберёт ключ
    else:
        return HttpResponseBadRequest()
    # Локаль присылает КАДР (`documentElement.lang` витрины) — сервер её узнать не
    # может: панель живёт на пути кабинета, где активен язык кабинета, а канва — на
    # пути витрины с языком посетителя. Неизвестная или выключенная у тенанта локаль
    # игнорируется (fail-closed): пишем базу, мусорного оверлея не создаём.
    # База — `settings.LANGUAGE_CODE`, а не `default_locale` тенанта (§12.3 плана):
    # у тенанта с русским дефолтом оверлей `ru` существует и замещает базу, так что
    # правка, ушедшая в базу, не была бы видна вовсе.
    locale = (data.get("locale") or "").strip()
    if siteconfig.is_translation_locale(request.tenant, locale):
        siteconfig.set_overlay_value(cfg, locale, path, value)
    else:
        siteconfig.set_value(cfg, path, value)
    _studio_write(request, cfg)
    return HttpResponse(status=204)


@login_required
def sections_view(request):
    """Обложки разделов (S3): интро-текст + hero-фото на каждый лендинг архетипа.
    Рендерятся поверх его публичной страницы (storefront/_archetype_cover.html).
    Сохранение мёржит в site_config, сохраняя оверрайды тизеров (label/blurb)."""
    from apps.tenants import siteconfig, storefront

    if request.method == "POST":
        # S3b: загрузка/удаление фото галереи раздела (multipart, отдельно).
        action = request.POST.get("action")
        if action == "upload_cover_gallery":
            _upload_cover_gallery(request, request.POST.get("archetype", ""))
            return redirect("site-sections")
        if action == "delete_cover_image":
            _delete_cover_image(
                request, request.POST.get("archetype", ""), request.POST.get("image_id", "")
            )
            return redirect("site-sections")
        # Загрузка баннера раздела файлом (альтернатива URL-полю).
        if action == "upload_cover_hero":
            _upload_cover_hero(request, request.POST.get("archetype", ""))
            return redirect("site-sections")
        # FB-33 31d: форма ложится на СВЕЖУЮ строку под блокировкой — конфиг из начала запроса
        # стёр бы параллельное сохранение; запись — общая точка Студии (хосты своих структур, фото)
        keys = [spec["key"] for spec in storefront.cover_specs(request.tenant)]
        cover_refused = []
        link_refused = []

        def put_covers(config):
            arch = dict(config.get("archetypes") or {})
            for key in keys:
                cur = dict(arch.get(key) or {})
                cur["intro"] = request.POST.get(f"intro_{key}", "").strip()
                # FB-33 30d (29-G-review (1)): обложка — только свои фото (одно правило записи)
                cur["hero_image"], refused = siteconfig.keep_photo_url(
                    request.POST.get(f"hero_{key}", ""), cur.get("hero_image")
                )
                if refused:
                    cover_refused.append(key)
                # Фидбэк 2026-07-28: кнопка на слайдере обложки (пусто = дефолт «Discover»).
                cur["button_label"] = request.POST.get(f"btn_label_{key}", "").strip()
                # FB-33 32g: опасную схему (`javascript:`) не пишем — остаётся прежняя ссылка
                sent = request.POST.get(f"btn_url_{key}", "").strip()
                link = siteconfig.cover_href(sent)
                if sent and not link:
                    link_refused.append(key)
                    link = siteconfig.cover_href(cur.get("button_url"))
                cur["button_url"] = link
                arch[key] = cur
            config["archetypes"] = arch
            return config

        _studio_update(request, put_covers)
        if cover_refused:
            messages.warning(request, siteconfig.photo_url_note())
        if link_refused:
            messages.warning(request, home_texts.url_note(_("Button link")))
        messages.success(request, _("Gespeichert."))
        return redirect("site-sections")

    return render(
        request,
        "tenant/site_sections.html",
        {"nav": "site", "cover_specs": storefront.cover_specs(request.tenant)},
    )


# UA4-1: подписи секций детальной (event/product) переехали в единый реестр
# `apps.core.detail_sections` (KEYS+LABELS вместе); читаются через `section_labels`.


def _pages_is_food_type(request) -> bool:
    """MEN-24a: гейт чекбокса маркировки — только гастро-типам (fail-closed)."""
    try:
        from apps.catalog.views import FOOD_BUSINESS_TYPES

        return getattr(request.tenant, "business_type", "") in FOOD_BUSINESS_TYPES
    except Exception:  # noqa: BLE001
        return False


@login_required
def pages_view(request):
    """STU-5: экран «Pages» умер — он был ВТОРЫМ писателем раскладок листингов.

    Все его настройки (раскладки каталога/номеров/событий/услуг, цены и маркировка
    в меню, сетка «Passt dazu», порядок секций детали события) живут в уровне
    «эта страница» Студии. Здесь остаётся редирект, чтобы старые ссылки и закладки
    не ломались (прецедент W10-6/W11-5).
    """
    return redirect("site-home")


# FB-33 M5c-4m: вкладки экрана «Menü» — белый список для `?tab=` и скрытого поля формы.
MENU_TABS = ("top", "bottom", "footer")


def _menu_tab(value):
    """Вкладка экрана «Menü» из адреса или формы; чужое значение — первая вкладка."""
    return value if value in MENU_TABS else MENU_TABS[0]


@login_required
def menu_builder_view(request):
    """FB-23c: экран «Website › Menü» — шапка, нижняя панель (телефон) и подвал.

    Редактор — на клиенте (ванильный JS, дерево до 3 уровней с перетаскиванием):
    модель сериализуется в скрытый JSON, сервер санитайзит через siteconfig.normalize
    (источник правды по схеме). Запись — под блокировкой строки тенанта: Save Студии в
    ту же секунду не перетрёт меню и наоборот; прочие ключи конфига не трогаются.
    """
    import json

    from django.db import transaction

    from apps.tenants import siteconfig
    from apps.tenants.models import Tenant

    if request.method == "POST":
        try:
            data = json.loads(request.POST.get("menus_json", "") or "{}")
        except (ValueError, TypeError):
            data = None
        # Битый/пустой payload не трогает меню (не затираем при сбое редактора);
        # валидное дерево (есть top/bottom) — пишем, normalize санитайзит.
        if isinstance(data, dict) and ("top" in data or "bottom" in data):
            with transaction.atomic():
                locked = Tenant.objects.select_for_update().get(pk=request.tenant.pk)
                config = siteconfig.normalize(locked.site_config)
                config["menus"] = data
                # FB-33 31c1: картинка пункта — только свои фото; сохранённый адрес остаётся
                config, photo_refused = _guard_photos(
                    siteconfig.normalize(config), locked.site_config
                )
                locked.site_config = config
                locked.save(update_fields=["site_config", "updated_at"])
            request.tenant.site_config = locked.site_config
            if photo_refused:
                logging.getLogger(__name__).info(
                    "menu screen: photo urls refused for %s: %s",
                    request.tenant.schema_name,
                    photo_refused,
                )
                messages.warning(request, siteconfig.photo_url_note())
            messages.success(request, _("Gespeichert."))
        else:
            messages.error(request, _("Das Menü konnte nicht gespeichert werden."))
        tab = _menu_tab(request.POST.get("tab"))
        if tab == MENU_TABS[0]:
            return redirect("site-menu")
        return redirect(f"{reverse('site-menu')}?tab={tab}")

    from apps.core.i18n_input import form_locales
    from apps.core.models import MediaAsset
    from apps.tenants import menu as menu_mod

    tenant = request.tenant
    menus = siteconfig.normalize(tenant.site_config)["menus"]
    menus.setdefault("footer", {"columns": []})
    # STU-16d: списки целей строит `menu.target_sets` — ОДИН источник для этого
    # экрана и для селекта цели в панели Студии.
    targets = menu_mod.target_sets(tenant)
    try:
        media = list(
            MediaAsset.objects.filter(mime_type__startswith="image/")
            .exclude(url="")
            .exclude(folder="works")  # FB-34.50.31: согласие — только на показ работы
            .order_by("-pk")
            .values_list("url", flat=True)[:60]
        )
    except Exception:  # noqa: BLE001 — без медиатеки остаётся поле адреса
        media = []
    builder = {
        "menus": menus,
        "types": list(siteconfig.MENU_NODE_TYPES),
        **targets,
        "styles": list(siteconfig.NAV_STYLES),
        "layouts": list(siteconfig.MENU_LAYOUTS),
        "max_depth": siteconfig._MENU_MAX_DEPTH,
        "max_items": siteconfig._MAX_MENU_ITEMS,
        "footer_max_columns": siteconfig._FOOTER_MAX_COLUMNS,
        "footer_max_links": siteconfig._FOOTER_MAX_LINKS,
        "locales": form_locales(tenant)[1:],
        "media": media,
    }
    return render(
        request,
        "tenant/site_menu.html",
        {
            "nav": "site-menu",
            "builder": builder,
            "menu_tab": _menu_tab(request.GET.get("tab")),
        },
    )


@login_required
def seo_settings_view(request):
    """SEO-2: кабинет мета-заготовок (title/description per-тип страницы).

    GET — редактор с текущими шаблонами, плейсхолдер-подсказки и live-превью
    Google-сниппета (JS). POST — сохранить в site_config["seo"]["templates"]
    (normalize сохраняет ключ через normalize_seo; движок seo_meta резолвит на
    витрине). Пустые поля → тип не пишется → архетип-дефолт (прогрессивность)."""
    import json

    from apps.core import seo_meta
    from apps.tenants import siteconfig

    if request.method == "POST":
        # W9-3: targeted-write ТОЛЬКО узла seo (normalize_seo валидирует его) —
        # пересборка полного конфига через normalize() из save-пути настроек
        # запрещена (класс W0/W6: терялись ключи соседних экранов).
        templates = {}
        for pt in seo_meta.PAGE_TYPES:
            entry = {}
            title = (request.POST.get(f"title_{pt}") or "").strip()
            desc = (request.POST.get(f"desc_{pt}") or "").strip()
            if title:
                entry["title"] = title
            if desc:
                entry["description"] = desc
            if entry:
                templates[pt] = entry
        # SEO-3b: чекбокс «ИИ-индексацию разрешить» снят → allow_ai=False (robots блокирует
        # AI-краулеров). Отмечен/дефолт → разрешено (ключ не пишем, golden-паритет).
        form = {"templates": templates, "allow_ai": request.POST.get("allow_ai") == "on"}

        def mutate(row):
            # `seo.pages` пишет экран «Seiten» — форма его не показывает, значит и не трогает
            stored = row.site_config.get("seo")
            node = {**(stored if isinstance(stored, dict) else {}), **form}
            config_write.put(row.site_config, siteconfig.normalize_seo(node), "seo")

        config_write.update_config(request.tenant, mutate)
        messages.success(request, _("Gespeichert."))
        return redirect("site-seo")

    tenant = request.tenant
    seo_cfg = siteconfig.normalize(tenant.site_config).get("seo") or {}
    saved = seo_cfg.get("templates") or {}
    allow_ai = seo_cfg.get("allow_ai") is not False  # дефолт True
    page_labels = {
        "home": _("Homepage"),
        "listing": _("Listings (catalog, rooms, events)"),
        "detail": _("Detail pages (product, service, room)"),
        "category": _("Category pages"),
    }
    # Пример-значения для превью per-тип (что подставляется на реальной странице).
    samples = {
        "home": {},
        "listing": {"heading": str(_("Sortiment"))},
        "detail": {"name": str(_("Bio-Honig 500 g"))},
        "category": {"category": str(_("Brot & Backwaren"))},
    }
    name = (tenant.name or "").strip()
    city = (getattr(tenant, "city", "") or "").strip()
    rows = []
    for pt in seo_meta.PAGE_TYPES:
        entry = saved.get(pt) or {}
        preview = seo_meta.resolve(tenant, pt, samples.get(pt))
        # sample для клиентского live-превью (те же значения, что даёт resolve).
        sample = {"tenant": name, "city": city, **samples.get(pt, {})}
        sample["tenant_sfx"] = f" · {name}" if name else ""
        sample["city_sfx"] = f" · {city}" if city else ""
        rows.append(
            {
                "key": pt,
                "label": page_labels.get(pt, pt),
                "title": entry.get("title", ""),
                "description": entry.get("description", ""),
                "default_title": seo_meta.DEFAULTS[pt]["title"],
                "default_desc": seo_meta.DEFAULTS[pt]["description"],
                "preview_title": preview["title"],
                "preview_desc": preview["description"],
                "sample_json": json.dumps(sample),
            }
        )
    return render(
        request,
        "tenant/site_seo.html",
        {
            # SM-4: свой nav-ключ — подсветка подпункта «SEO» раздела Website
            # (якорь мапится через site-хаб; раньше был общий "site").
            "nav": "seo",
            "rows": rows,
            "placeholders": ["{tenant}", "{city}", "{heading}", "{name}", "{category}"],
            "title_max": seo_meta.TITLE_MAX,
            "desc_max": seo_meta.DESC_MAX,
            "allow_ai": allow_ai,
        },
    )


@login_required
def modules_view(request):
    """AIS-M M-1c: «Richtungen & Funktionen» — направления карточками, дополнения по
    направлениям, базовые модули скрыты (кроме выключенных). Каждая карточка — свой POST
    с одним ключом (`directions_screen.apply` → единственные писатели под блокировкой).
    Read-only при gated-подписке обеспечивает SubscriptionGatingMiddleware."""
    from django.http import HttpResponseBadRequest

    from apps.core import directions_screen

    tenant = request.tenant
    if request.method == "POST":
        action = request.POST.get("action", "")
        key = request.POST.get("key", "")
        on = request.POST.get("on")
        if on not in ("0", "1"):
            return HttpResponseBadRequest()
        problems = directions_screen.apply(tenant, action, key, on == "1")
        if problems is None:
            return HttpResponseBadRequest()
        for code in dict.fromkeys(problems.values()):
            messages.warning(request, directions_screen.problem_text(code))
        if not problems:
            messages.success(request, _("Gespeichert."))
        return redirect("modules")
    return render(
        request,
        "tenant/modules.html",
        {"nav": "modules", **directions_screen.context(tenant)},
    )


@login_required
@require_POST
def set_presence_view(request):
    """LS-2: режим присутствия «Jetzt erreichbar» (auto/on/off).

    Targeted-write: правит ТОЛЬКО ключ presence —
    остальной site_config цел. auto = отсутствие ключа (presence-minimal)."""
    new_mode = request.POST.get("mode", "")
    # auto — дефолт, ключ убираем
    node = {"mode": new_mode} if new_mode in ("on", "off") else None
    config_write.update_config(
        request.tenant, lambda row: config_write.put(row.site_config, node, "presence")
    )
    return redirect(_safe_dashboard_referer(request))


@login_required
@require_POST
def set_cabinet_lang_view(request):
    """T1 (FB-12): переключатель ЯЗЫКА КАБИНЕТА из шапки — пишет выбор в сессию
    (валидируется по CABINET_LANGUAGES), возвращает назад. Отдельно от языка витрины."""
    from apps.core.i18n_cabinet import set_cabinet_locale

    set_cabinet_locale(request, request.POST.get("lang", ""))
    return redirect(_safe_dashboard_referer(request))


def _safe_dashboard_referer(request):
    """Безопасный редирект назад: Referer, только если он свой (same-host) и под
    /dashboard/ — иначе на дашборд. Защита от open-redirect."""
    from urllib.parse import urlparse

    ref = request.META.get("HTTP_REFERER") or ""
    parsed = urlparse(ref)
    same_host = not parsed.netloc or parsed.netloc == request.get_host()
    if ref and same_host and parsed.path.startswith("/dashboard/"):
        return ref
    return "dashboard"


@login_required
def domains_view(request):
    """Список custom-доменов бизнеса + форма добавления и DNS-инструкция."""
    return render(
        request,
        "tenant/domains.html",
        {
            "nav": "domains",
            "domains": request.tenant.custom_domains.all(),
            "target_ip": getattr(settings, "CUSTOM_DOMAIN_TARGET_IP", ""),
        },
    )


@login_required
@require_POST
def domain_add(request):
    try:
        domain = domains.validate_new_domain(request.POST.get("domain", ""))
    except domains.DomainError as exc:
        messages.error(request, str(exc))
        return redirect("domains")
    CustomDomain.objects.create(domain=domain, tenant=request.tenant)
    messages.success(request, _("Domain added. Set the DNS A record, then verify."))
    return redirect("domains")


@login_required
@require_POST
def domain_verify(request, pk):
    custom = get_object_or_404(CustomDomain, pk=pk, tenant=request.tenant)
    if domains.verify(custom):
        messages.success(request, _("Domain verified and active."))
    else:
        messages.error(request, custom.last_check_error or _("Verification failed."))
    return redirect("domains")


@login_required
@require_POST
def domain_remove(request, pk):
    custom = get_object_or_404(CustomDomain, pk=pk, tenant=request.tenant)
    domains.remove(custom)
    messages.success(request, _("Domain removed."))
    return redirect("domains")


@login_required
def media_library(request):
    """CM-4: медиа-библиотека — все загруженные файлы тенанта (реестр MediaAsset).

    Пустой реестр при первом заходе — ленивый backfill из FileRef-копий.
    Alt-редактор пишет в реестр + write-back в копии (источник рендера —
    FileRef). Удаление — только незанятых (media_registry.delete_unused).
    """
    from apps.core import media_registry
    from apps.core.models import MediaAsset

    tenant = getattr(request, "tenant", None)
    if request.method == "POST":
        action = request.POST.get("action", "")
        asset = MediaAsset.objects.filter(pk=request.POST.get("pk", None) or None).first()
        if asset is not None:
            if action == "alt":
                alt = dict(asset.alt or {})
                alt["de"] = (request.POST.get("alt_de") or "").strip()[:200]
                asset.alt = alt
                asset.save(update_fields=["alt", "updated_at"])
                media_registry.write_back_alt(asset.path, alt, tenant)
                messages.success(request, _("Alt text saved."))
            elif action == "delete":
                if media_registry.delete_unused(asset, tenant):
                    messages.success(request, _("File deleted."))
                else:
                    messages.error(request, _("File is still in use."))
        return redirect("media-library")

    if not MediaAsset.objects.exists():
        media_registry.backfill(tenant)  # первый заход — засеять из существующего
    folder = request.GET.get("ordner", "")
    assets_qs = MediaAsset.objects.all()
    if folder:
        assets_qs = assets_qs.filter(folder=folder)
    used = media_registry.used_paths(tenant)
    assets = [{"asset": a, "used": a.path in used} for a in assets_qs[:200]]
    folders = list(
        MediaAsset.objects.exclude(folder="")
        .values_list("folder", flat=True)
        .distinct()
        .order_by("folder")
    )
    return render(
        request,
        "tenant/media_library.html",
        {"nav": "media", "assets": assets, "folders": folders, "folder": folder},
    )


# --- U-D2: единая Kanban-доска транзакций ------------------------------------


@login_required
def verkaeufe(request):
    """Единая страница продаж (2026-08-03): вкладки по kind (primary всегда,
    прочие — при наличии продаж), в каждой — переключатель видов
    Kalender/Board/Liste. Переключение вкладки = обычная навигация `?tab=`
    (неактивные вкладки не запрашиваются вовсе)."""

    from apps.core import sales_page

    tenant = request.tenant
    kinds = sales_page.visible_kinds(tenant) or ["order"]
    active = request.GET.get("tab", "")
    # SH-15: «Kunden» — вкладка страницы продаж (не направление сделок): у неё
    # нет ни видов, ни «＋»-цели, тело — список клиентов CRM.
    customers_tab = active == sales_page.KUNDEN_TAB and sales_page.customers_allowed(
        tenant, request.user
    )
    if not customers_tab and active not in kinds:
        active = kinds[0]
    view = (
        ""
        if customers_tab
        else sales_page.resolve_view(tenant, active, request.GET.get("view", ""))
    )
    # W10-4: kind-агностичный вид «Heute» (?view=heute) — не персистится и не
    # входит в KIND_VIEWS (переключатель видов остаётся per-kind).
    if not customers_tab and request.GET.get("view") == "heute":
        view = "heute"
    # Ревью 2026-08-19: фильтр в адресе обязан быть ИСПОЛНЕН, а не молча
    # проигнорирован телом вида (board не принимает ни ?status=, ни ?q=).
    if not customers_tab:
        view = sales_page.view_for_filters(active, view, request.GET)
    # W10-3: «＋» из любого вида — цель создания по kind (есть только у
    # календарных движков: walk-in формы живут в их телах/на stay-new).
    create_target = sales_page.create_target(active, customers=customers_tab)
    if not view_perms.url_allowed(request.user, create_target, "POST"):
        create_target = ""  # E6.7e: «＋» только при праве создавать
    from apps.core import zusatz as zusatz_mod

    ctx = {
        "nav": "board",
        "sales_tabs": sales_page.tab_descriptors(tenant, active),
        "customers_tab": sales_page.customers_tab(tenant, active, request.user),
        "sales_views": [] if customers_tab else sales_page.view_descriptors(tenant, active, view),
        "active_kind": active,
        "active_view": view,
        "create_target": create_target,
        "create_in_drawer": sales_page.opens_in_drawer(create_target),  # UX-D D5.3
        # MX-2c: вход к сводным доп-продажам — только когда опции заведены.
        "has_zusatz": zusatz_mod.has_any_options(),
    }
    # X3: тело поверхности строит ОБЩАЯ функция — её же зовёт главная кабинета
    # (одна петля архетипа, один источник контекста).
    sub = sales_page.body_context(request, active, view)
    if not isinstance(sub, dict):  # ?box=1 — fetch-фрагмент карточки брони
        return sub
    ctx = {**sub, **ctx}
    return render(request, "core/verkaeufe.html", ctx)


@login_required
def zusatzverkaeufe(request):
    """MX-2c: сводный экран доп-продаж — все проданные опции по направлениям.

    Отвечает на «сколько завтраков завтра» / «сколько аренд байка на заезд»;
    опция при этом остаётся видимой в карточке своей сделки. Окно — по дню
    ИСПОЛНЕНИЯ (заезд/термин/событие/слот выдачи), дефолт 14 дней вперёд."""
    from datetime import timedelta

    from django.utils import timezone as _tz

    from apps.core import zusatz

    today = _tz.localdate()

    def _parse(raw, fallback):
        from datetime import date as _date

        try:
            return _date.fromisoformat(raw or "")
        except ValueError:
            return fallback

    von = _parse(request.GET.get("von"), today)
    bis = _parse(request.GET.get("bis"), today + timedelta(days=14))
    # MX-4: закупка от опции («сколько продали — столько заказать») и смена
    # статуса Anbieter-Buchung прямо со сводного экрана.
    if request.method == "POST":
        from apps.core.models import Extra
        from apps.events.logistics import SupplierBooking
        from apps.events.tour_finance import sync_expense

        action = request.POST.get("action", "")
        if action == "bestellen":
            option = Extra.objects.filter(
                pk=request.POST.get("option"), tracker=Extra.TRACKER_PURCHASE
            ).first()
            if option is None:
                messages.error(request, _("Unknown action."))
            else:
                event_id = option.entity_id if option.entity_kind == "event" else None
                _sb, created = zusatz.order_from_option(
                    option, qty=request.POST.get("qty", "1"), event_id=event_id
                )
                messages.success(
                    request,
                    _("Anbieter-Buchung angelegt.")
                    if created
                    else _("Dafür ist bereits eine offene Anbieter-Buchung da."),
                )
        elif action == "sb_status":
            sb = SupplierBooking.objects.filter(pk=request.POST.get("id")).first()
            target = request.POST.get("status", "")
            if sb is not None and target in dict(SupplierBooking.STATUSES):
                sb.status = target
                sb.save(update_fields=["status", "updated_at"])
                sync_expense(sb)  # «Bezahlt» → расход; откат статуса снимает его
                messages.success(request, _("Updated."))
        return redirect(request.get_full_path())
    rows = zusatz.sold_options(request.tenant, von, bis)
    kind = request.GET.get("kind", "")
    if kind in zusatz.KIND_LABELS:
        rows = [r for r in rows if r["kind"] == kind]
    summary = zusatz.summary(rows)
    # MX-4: сводке purchase-опций — кнопка закупки с префиллом qty=продано.
    from apps.core.models import Extra

    purchase_by_id = {str(e.pk): e for e in Extra.objects.filter(tracker=Extra.TRACKER_PURCHASE)}
    for entry in summary:
        opt = None
        for r in rows:
            if r["label"] == entry["label"] and r["option_id"] in purchase_by_id:
                opt = purchase_by_id[r["option_id"]]
                break
        entry["purchase_option"] = opt
    return render(
        request,
        "core/zusatzverkaeufe.html",
        {
            "nav": "board",
            "von": von,
            "bis": bis,
            "rows": rows,
            "summary": summary,
            "kind_labels": zusatz.KIND_LABELS,
            "active_filter_kind": kind,
            "procurement": zusatz.procurement_rows(),
            "sb_statuses": [],
        },
    )


@login_required
def verkaeufe_view_set(request):
    """Persist выбранного вида вкладки (targeted-write `sales_views[kind]`)."""
    from django.http import HttpResponseNotAllowed

    from apps.core.sales_page import KIND_VIEWS

    if request.method != "POST":
        return HttpResponseNotAllowed(["POST"])
    kind = request.POST.get("kind", "")
    view = request.POST.get("view", "")
    if view in KIND_VIEWS.get(kind, ()):
        config_write.update_config(
            request.tenant,
            lambda row: config_write.put(row.site_config, view, "sales_views", kind),
        )
    from django.urls import reverse

    # W10-1: возврат на ПОЛНЫЙ исходный путь (next=, только внутренний) — иначе
    # переключение вида сбрасывало ?von=/?tag=/?q=/?buchung= (аудит 2026-08-05).
    nxt = request.POST.get("next", "")
    if nxt.startswith("/") and not nxt.startswith("//"):
        return redirect(nxt)
    return redirect(reverse("verkaeufe") + f"?tab={kind}")


def _safe_next(nxt: str, fallback: str) -> str:
    """Только внутренний путь: без `//host`, `/\\host` и схем."""
    if (
        nxt.startswith("/")
        and "\\" not in nxt
        and url_has_allowed_host_and_scheme(nxt, allowed_hosts=None)
    ):
        return nxt
    return fallback


@login_required
@require_POST
def sales_bulk_action(request):
    """KA-12 E2.1: массовая смена статуса из списка продаж (до 50 сделок).

    Пересечение переходов и права считаются на сервере (`bulk_actions.apply_bulk`);
    каждый объект идёт штатным путём одиночной кнопки (`apply_action`)."""
    from django.urls import reverse

    from apps.core import bulk_actions, refunds

    kind = request.POST.get("kind", "")
    back = _safe_next(request.POST.get("next", ""), reverse("verkaeufe") + f"?tab={kind}")
    try:
        result = bulk_actions.apply_bulk(
            request.tenant,
            kind,
            request.POST.getlist("ids"),
            request.POST.get("action", ""),
            confirm=request.POST.get("confirm") == "1",
            actor=request.user,
            # Флеш сразу после каждого возврата — подсказка про остаток наличными
            # относится к СВОЕЙ сделке (contextvar перезаписывается следующей).
            on_refund=lambda refund: refunds.flash(request, refund, kind),
        )
    except bulk_actions.BulkRefused as exc:
        messages.error(request, str(exc))
        return redirect(back)
    parts = [
        ngettext("%(n)s Eintrag geändert", "%(n)s Einträge geändert", result.changed)
        % {"n": result.changed}
    ]
    if result.already:
        parts.append(
            ngettext("%(n)s war schon so", "%(n)s waren schon so", result.already)
            % {"n": result.already}
        )
    for reason, n in result.skipped.items():
        parts.append(_("%(n)s übersprungen (%(reason)s)") % {"n": n, "reason": reason})
    level = messages.warning if result.skipped else messages.success
    level(request, " · ".join(parts))
    if result.check_codes:
        messages.error(
            request,
            _("Erstattung bitte prüfen: %(codes)s")
            % {"codes": ", ".join(f"#{c}" for c in result.check_codes)},
        )
    from apps.core.audit import audit_event

    audit_event(
        action="sales.bulk_status",
        resource_type=kind,
        resource_id="",
        actor=request.user,
        context={
            "target": request.POST.get("action", "")[:20],
            "changed": result.changed,
            "skipped": sum(result.skipped.values()),
        },
    )
    return redirect(back)


@login_required
@perm_required("kunden.export")
def sales_export_csv(request):
    """KA-12 E2.2: CSV продаж вкладки — те же фильтры и сортировка, что в списке.

    Персональные данные клиентов → только владелец (KA-H11; префикс в
    право kunden.export в view_perms + perm_required). В журнал — число строк и фильтры без
    поисковой строки (в ней бывает e-mail)."""
    from django.http import Http404, HttpResponse

    from apps.core import roles, sales_export, sales_page, transactions

    kind = request.GET.get("tab", "")
    if kind not in sales_export.EXPORT_KINDS or not request.tenant.is_module_active(
        transactions.KIND_MODULE[kind]
    ):
        raise Http404
    status, q = "", (request.GET.get("q") or "").strip()
    if kind == "order":
        qs, status, q, _versand, _sort = sales_page.order_list_queryset(request.GET)
    else:
        status = (request.GET.get("status") or "").strip()
        if status not in {c for c, _l in transactions.status_filter_options(request.tenant, kind)}:
            status = ""
        qs = transactions._managed_queryset(
            kind, event_order=True, q=q, status=status, sort=request.GET.get("sort", "")
        )
    response = HttpResponse(content_type="text/csv; charset=utf-8")
    response["Content-Disposition"] = f'attachment; filename="verkaeufe-{kind}.csv"'
    response.write("\ufeff")  # BOM: Excel открывает UTF-8 с умлаутами без кракозябр
    rows = sales_export.write_rows(response, kind, qs, request.tenant)
    roles.audit_export(request, f"sales_{kind}", rows, status=status[:20], has_q=bool(q))
    return response


def _board_stage_rows(tenant):
    """W5: строки панели «Spalten anpassen» (переименование/порядок/скрытие) —
    общие для доски и экрана «Abläufe» (W9-8)."""
    from apps.core import pipeline
    from apps.tenants import siteconfig

    board_cfg = siteconfig.normalize_board((tenant.site_config or {}).get("board"))
    labels = board_cfg.get("labels", {})
    hidden = set(board_cfg.get("hidden", []))
    order = board_cfg.get("order") or list(pipeline.STAGES)
    order = order + [s for s in pipeline.STAGES if s not in order]
    return [
        {
            "stage": s,
            "default_label": str(pipeline.STAGE_LABELS[s]),
            "label": labels.get(s, ""),
            "hidden": s in hidden,
            "pos": i + 1,
        }
        for i, s in enumerate(order)
    ]


def _process_map(tenant, kind, stage_rows):
    """VK-4 (фидбэк владельца 2026-08-20, пп. 4/5 «настройки вообще не понятны»):
    карта процесса — какие статусы попадают в какую колонку доски.

    Экран настроек не объяснял связи с тем, что владелец видит на доске: три
    свёрнутых панели с жаргоном. Карта строится по ТЕМ ЖЕ строкам колонок, что и
    редактор ниже (`stage_rows`), поэтому переименование/скрытие/порядок видны
    сразу. Статусы — встроенные ∪ кастом тенанта (SM-3), подписи — с учётом своих
    имён (FB-4a).
    """
    from apps.core import status_labels, status_registry, transactions

    custom_names = status_labels.custom_labels(tenant, kind)
    builtin_names = transactions.builtin_status_labels(kind)
    descriptors = status_registry.all_descriptors(kind, tenant)

    by_stage: dict[str, list[dict]] = {}
    for code, d in descriptors.items():
        label = custom_names.get(code) or (d.label if not d.builtin else "")
        by_stage.setdefault(d.stage, []).append(
            {
                "code": code,
                "label": label or builtin_names.get(code, code),
                "custom": not d.builtin,
            }
        )
    return [
        {
            "stage": r["stage"],
            "label": r["label"] or r["default_label"],
            "hidden": r["hidden"],
            "statuses": by_stage.get(r["stage"], []),
        }
        for r in stage_rows
    ]


def _status_manager_context(tenant, kind) -> dict:
    """VK-3: контекст редактора СВОИХ статусов — общий для отдельного экрана
    `status_manager` и для секции на «Abläufe» (раньше редактор был доступен
    только ссылкой внутри свёрнутой панели переходов)."""
    from apps.core import status_registry, transactions

    builtin = status_registry.descriptors(kind)
    custom = status_registry.custom_descriptors(tenant, kind)
    edges = status_registry.custom_edges(tenant, kind)
    blabels = transactions.builtin_status_labels(kind)

    def label_of(code):
        d = custom.get(code)
        return d.label if d else blabels.get(code, code)

    def role_of(code):
        d = builtin.get(code) or custom.get(code)
        return d.role if d else ""

    all_codes = list(builtin) + list(custom)
    trans_rows = []
    for c, d in custom.items():
        # SM-3: рёбер ИЗ cancelled-роли не бывает (терминальный статус терминален,
        # как в builtin-графе; слой чтения custom_edges их отбросит) → источником
        # не предлагаем отменённые, а у cancel-роли кастома нет блока «Führt zu».
        # Молчаливо-мёртвая галочка хуже отсутствующей.
        sources = [
            {"code": o, "label": label_of(o), "checked": (o, c) in edges}
            for o in all_codes
            if o != c and role_of(o) != "cancelled"
        ]
        targets = (
            [
                {"code": o, "label": label_of(o), "checked": (c, o) in edges}
                for o in all_codes
                if o != c
            ]
            if d.role != "cancelled"
            else []
        )
        trans_rows.append({"code": c, "label": d.label, "sources": sources, "targets": targets})
    return {
        "kind": kind,
        "kind_label": transactions.KIND_LABEL.get(kind, kind),
        "roles": [(r, status_registry.ROLE_LABELS[r]) for r in status_registry.ROLES],
        "custom_rows": [
            {"code": c, "label": d.label, "role": d.role, "no_refund": d.no_refund}
            for c, d in custom.items()
        ],
        "trans_rows": trans_rows,
        # KA-12 A-6b: кнопка «Werkstatt-Vorlage laden» — у заявок типа с пресетом.
        "status_preset": kind == "job" and _job_status_preset(tenant),
    }


def _job_status_preset(tenant) -> bool:
    from apps.jobs import status_presets

    return status_presets.has_preset(getattr(tenant, "business_type", ""))


def _status_kinds_for(tenant):
    """Активные kind'ы с настраиваемыми статусами: [(kind, label)].

    SM-2 (2026-08-10): паритет всем шести направлениям — имена статусов и
    правила переходов настраиваются у каждого модуля продаж, не только у
    order/booking/stay."""
    from apps.core import transactions

    _kind_modules = (
        ("order", "orders"),
        ("booking", "booking"),
        ("stay", "stays"),
        ("job", "jobs"),
        ("ticket", "events"),
        ("reservation", "promotions"),
    )
    return [
        (k, transactions.KIND_LABEL.get(k, k))
        for k, m in _kind_modules
        if tenant.is_module_active(m)
    ]


@login_required
def board(request):
    """X2b: легаси-доска снесена → 302 на единую страницу продаж (W10-6, GET-carry).

    Ссылок из шаблонов на неё не было уже с X0 («Full view» ведёт в Verkäufe);
    доска оставалась третьей поверхностью продаж с собственными вкладками и
    панелью колонок. Паритет достигнут: канбан — вид вкладки Verkäufe, панель
    «⚙️ Spalten» и настройки статусов живут на «Abläufe» (W9-8).
    Семантика параметра: доска знала `?kind=`, единая страница — `?tab=`.
    """
    from apps.core import sales_page

    params = {"kind": None}  # старый ключ не тащим в новый адрес
    kind = request.GET.get("kind", "")
    if kind:
        params["tab"] = kind
    return sales_page.legacy_redirect(request, **params)


@login_required
@require_POST
def board_settings(request):
    """W5: сохранить настройки Kanban-доски (переименование/порядок/скрытие колонок)
    в site_config['board']. Правила переходов (FSM) НЕ трогаем (V4). Targeted-write
    — прочие ключи site_config целы."""
    from apps.core import pipeline
    from apps.tenants import siteconfig

    labels, hidden, order_pairs = {}, [], []
    for stage in pipeline.STAGES:
        lbl = (request.POST.get(f"label_{stage}") or "").strip()
        # VK-6 (2026-08-20): панель показывает ДЕЙСТВУЮЩЕЕ имя колонки в поле
        # (Trello-стиль), поэтому «своим» считаем только то, что отличается от
        # дефолта — иначе первый же Save материализовал бы четыре метки и
        # заморозил их на языке кабинета (presence-minimal, класс W6).
        if lbl and lbl != str(pipeline.STAGE_LABELS[stage]):
            labels[stage] = lbl
        if request.POST.get(f"hidden_{stage}"):
            hidden.append(stage)
        try:
            pos = int(request.POST.get(f"order_{stage}", ""))
        except (TypeError, ValueError):
            pos = 999
        order_pairs.append((pos, stage))
    order = [s for _, s in sorted(order_pairs, key=lambda p: p[0])]
    board_in = {"labels": labels, "hidden": hidden}
    if order != list(pipeline.STAGES):  # дефолтный порядок не материализуем
        board_in["order"] = order
    board = siteconfig.normalize_board(board_in)
    config_write.update_config(
        request.tenant, lambda row: config_write.put(row.site_config, board, "board")
    )
    messages.success(request, _("Gespeichert."))
    # W9-8: панель колонок теперь и на «Abläufe» — next= возвращает туда (только
    # внутренний путь; паттерн status_labels_save).
    nxt = request.POST.get("next", "")
    if nxt.startswith("/") and not nxt.startswith("//"):
        return redirect(nxt)
    # X2b: доска снесена — панель колонок живёт на «Abläufe» (W9-8).
    return redirect("ablaeufe")


@login_required
@require_POST
def kanban_action(request, kind, pk):
    """UD2-2: применить FSM-переход к транзакции с доски (drag-drop / кнопка).

    Единая точка: резолвит модель+FSM по kind и зовёт SM().apply(target) — тот
    же путь, что per-app экраны (revenue/письма/склад на on_transition, без
    дублей; src==dst — no-op). IllegalTransition → 409 (fetch: клиент откатывает
    карточку) либо сообщение+redirect (обычный POST). Успех fetch → перерисованная
    карточка (свежие бейдж/кнопки, остаётся в новой колонке)."""
    from django.http import HttpResponse, HttpResponseBadRequest
    from django.urls import reverse

    from apps.core import transactions
    from apps.core.fsm import IllegalTransition, PaymentRequired

    if kind not in transactions.TRANSACTION_KINDS:
        return HttpResponseBadRequest("unknown kind")
    obj = get_object_or_404(transactions.model_for(kind), pk=pk)
    target = request.POST.get("action", "")
    is_fetch = request.headers.get("X-Requested-With") == "fetch"
    # W7c: тот же канбан встроен на главную и Verkäufe — non-fetch POST (без JS/
    # сбой fetch) возвращаемся на исходную поверхность (только внутренний путь),
    # а не выбрасываем владельца на легаси /dashboard/board/.
    back = request.POST.get("next", "")
    # KA-12 E2.4 (security-ревью): `/\host` и `/%09/host` браузер нормализует в
    # `//host` — общий валидатор внутреннего пути.
    # X2b: доска снесена — фолбэк во вкладку единой страницы продаж.
    back = _safe_next(back, reverse("verkaeufe") + f"?tab={kind}")
    from apps.core import refunds

    try:
        # W10-5: единая точка — спец-поля поверхности (tracking_code при
        # «Versendet» заказа-доставки) едут в extra и пишутся ДО apply.
        refund = transactions.apply_action(
            kind,
            obj,
            target,
            actor=request.user,
            extra=request.POST,
            tenant=getattr(request, "tenant", None),
        )
    except PaymentRequired:
        msg = _("Erst nach Zahlungseingang: die Bestellung ist noch nicht bezahlt.")
        if is_fetch:
            return HttpResponse(msg, status=409)
        messages.error(request, msg)
        return redirect(back)
    except IllegalTransition:
        if is_fetch:
            return HttpResponse(status=409)
        messages.error(request, _("Dieser Schritt ist im aktuellen Status nicht möglich."))
        return redirect(back)
    except refunds.RefundNotAllowed:
        msg = str(refunds.NOT_ALLOWED_MSG)
        if is_fetch:
            return HttpResponse(msg, status=403)
        messages.error(request, msg)
        return redirect(back)
    except refunds.RefundChoiceRequired:
        # KA-D3: оплаченная бронь — выбор «erstatten / nicht erstatten» только в карточке.
        msg = _(
            "Die Buchung ist bezahlt. Bitte in der Buchung wählen: erstatten oder nicht erstatten."
        )
        if is_fetch:
            return HttpResponse(msg, status=409)
        messages.error(request, msg)
        return redirect(back)
    # KA-H4: отмена оплаченной сделки вернула деньги (или Stripe отказал).
    from apps.core import refunds

    refunds.flash(request, refund, kind)
    obj.refresh_from_db()
    # FB-4a/b имена + FB-3 правила переходов — на перерисованной карточке (доска кабинета).
    from apps.core import status_labels, transition_rules

    tenant = getattr(request, "tenant", None)
    tx = transactions.transaction_for(
        kind,
        obj,
        status_labels.custom_labels(tenant, kind),
        transition_rules.subset_for(tenant, kind),
    )
    if is_fetch:
        # kanban_next: сохранить исходный next в перерисованной карточке (иначе
        # hidden-поле указывало бы на URL самого action-эндпоинта).
        resp = render(
            request,
            "core/_kanban_card.html",
            {"tx": tx, "kind": kind, "kanban_next": request.POST.get("next", "")},
        )
        # KA-H4: результат возврата для клиента доски (flash придёт на следующей
        # загрузке страницы).
        if refund != refunds.RefundResult.NONE:
            resp["X-Refund"] = str(refund)
        return resp
    return redirect(back)


@login_required
@require_POST
def status_labels_save(request, kind):
    """FB-4a/FB-4b: сохранить свои имена статусов (order/booking/stay) — кабинет-
    отображение. Targeted-write в site_config['status_labels'][kind]; FSM/переходы/
    письма/витрину не трогаем. `next` (локальный путь) — куда вернуться."""
    from django.http import Http404
    from django.urls import reverse

    from apps.core import status_labels
    from apps.tenants import siteconfig

    statuses = siteconfig.status_label_statuses(kind)
    if statuses is None:
        raise Http404("unknown status kind")
    status_labels.save_labels(request.tenant, kind, statuses, request)
    messages.success(request, _("Gespeichert."))
    nxt = request.POST.get("next", "")
    if not nxt.startswith("/") or nxt.startswith("//"):
        nxt = reverse("ablaeufe")  # X2b: доска снесена — настройки статусов там
    return redirect(nxt)


@login_required
@require_POST
def transitions_save(request, kind):
    """FB-3: сохранить правила переходов статусов (order/booking/stay) — какие уже-легальные
    не-danger переходы показывать. FSM/apply()/побочки/письма НЕ трогаем (жёсткий пол);
    danger/отмена не прячется. `next` (локальный путь) — куда вернуться."""
    from django.http import Http404
    from django.urls import reverse

    from apps.core import transition_rules
    from apps.tenants import siteconfig

    if siteconfig.status_label_statuses(kind) is None:
        raise Http404("unknown status kind")
    transition_rules.save(request.tenant, kind, request)
    messages.success(request, _("Gespeichert."))
    nxt = request.POST.get("next", "")
    if not nxt.startswith("/") or nxt.startswith("//"):
        nxt = reverse("ablaeufe")  # X2b: доска снесена — правила переходов там
    return redirect(nxt)


@login_required
@require_POST
def deal_customer_edit(request, kind, pk):
    """SH-5 (фидбэк владельца 2026-08-20 «редактировать клиента … у ВСЕХ архетипов»):
    правка контакта с карточки ЛЮБОЙ сделки.

    Каждая сделка ссылается на своего клиента (`obj.customer`), поэтому приёмник
    один и kind-агностичный — как `board-action` для статусов. Пишем в
    СУЩЕСТВУЮЩЕГО клиента: сделка и её история остаются на том же контакте
    (дубль в CRM был бы хуже опечатки)."""
    from django.http import Http404
    from django.urls import reverse

    from apps.core import transactions

    if kind not in transactions.TRANSACTION_KINDS:
        raise Http404("unknown kind")
    obj = get_object_or_404(transactions.model_for(kind), pk=pk)
    customer = getattr(obj, "customer", None)
    if customer is None:
        raise Http404("deal has no customer")
    from apps.core import contact_access as contacts

    fields = []
    # E6.7g: без права «Kontaktdaten sehen» форма полей контакта не показывает —
    # правится только имя (подделанный POST контакты не меняет).
    attrs = ("name", "email", "phone") if contacts.can_see(request.user) else ("name",)
    for attr in attrs:
        value = (request.POST.get(attr) or "").strip()
        if value and getattr(customer, attr, None) != value:
            setattr(customer, attr, value)
            fields.append(attr)
    if fields:
        customer.save(update_fields=fields + ["updated_at"])
        messages.success(request, _("Kundendaten gespeichert."))
    nxt = request.POST.get("next", "")
    if not url_has_allowed_host_and_scheme(nxt, allowed_hosts=None) or not nxt.startswith("/"):
        nxt = transactions.transaction_for(kind, obj).manage_url or reverse("verkaeufe")
    return redirect(nxt)


@login_required
@require_POST
def deal_billing_edit(request, kind, pk):
    """CO-2b: получатель счёта сделки — Privat/Firma, фирма, USt-IdNr; выбор из
    справочника компаний или «Ins Firmenverzeichnis übernehmen» (решение В-3: в
    справочник — только по кнопке владельца, не автоматически с витрины)."""
    from django.core.exceptions import ValidationError
    from django.http import Http404
    from django.urls import reverse

    from apps.core import payment_methods, transactions
    from apps.crm.companies import normalize_vat
    from apps.crm.models import Company

    if kind not in payment_methods.KINDS or kind not in transactions.TRANSACTION_KINDS:
        raise Http404("unknown kind")
    obj = get_object_or_404(transactions.model_for(kind), pk=pk)
    if not hasattr(obj, "customer_type"):
        raise Http404("deal has no buyer type")
    customer = getattr(obj, "customer", None)
    if request.POST.get("action") == "to_directory":
        name = (obj.billing_company or "").strip()
        if obj.customer_type == payment_methods.COMPANY and name:
            key = normalize_vat(obj.billing_vat_id)
            company = next(
                (
                    c
                    for c in Company.objects.filter(name__iexact=name)
                    if not key or normalize_vat(c.vat_id) == key
                ),
                None,
            ) or Company.objects.create(name=name[:200], vat_id=(obj.billing_vat_id or "")[:40])
            if customer is not None and customer.company_id != company.pk:
                customer.company = company
                customer.save(update_fields=["company"])
            messages.success(request, _("Firma ins Verzeichnis übernommen."))
    elif request.POST.get("billing_present") == "1":  # W0: без сентинела — не трогаем
        company = None
        picked = (request.POST.get("company") or "").strip()
        if picked:
            try:
                company = Company.objects.filter(pk=picked).first()
            except (ValueError, ValidationError):  # мусор вместо pk — ручной ввод
                company = None
        if company is not None:
            obj.customer_type = payment_methods.COMPANY
            obj.billing_company = company.name[:200]
            obj.billing_vat_id = (company.vat_id or "")[:30]
            if hasattr(obj, "billing_address"):
                obj.billing_address = ""  # адрес — из выбранной компании, не из витрины
            if customer is not None and customer.company_id != company.pk:
                customer.company = company
                customer.save(update_fields=["company"])
        else:
            obj.customer_type = payment_methods.customer_type_of(
                request.POST.get("customer_type", "")
            )
            obj.billing_company = (request.POST.get("billing_company") or "").strip()[:200]
            obj.billing_vat_id = (request.POST.get("billing_vat_id") or "").strip()[:30]
        fields = ["customer_type", "billing_company", "billing_vat_id", "updated_at"]
        if hasattr(obj, "billing_address") and (
            company is not None or "billing_address" in request.POST
        ):
            if company is None:
                obj.billing_address = (request.POST.get("billing_address") or "").strip()[:1000]
            fields.append("billing_address")
        obj.save(update_fields=fields)
        messages.success(request, _("Rechnungsempfänger gespeichert."))
    nxt = request.POST.get("next", "")
    if not url_has_allowed_host_and_scheme(nxt, allowed_hosts=None) or not nxt.startswith("/"):
        nxt = transactions.transaction_for(kind, obj).manage_url or reverse("verkaeufe")
    return redirect(nxt)


@login_required
@require_POST
def deal_invoice(request, kind, pk):
    """DC-6: счёт из сделки — один приёмник на все виды.

    Черновик ПЕРЕИСПОЛЬЗУЕТСЯ (повторный клик не плодит дубли в Finanzen;
    номер присваивает только `issue_invoice` — GoBD цел). Гейт — активный
    модуль «Finanzen»: без него страница счёта упёрлась бы в гейт путей."""
    from django.http import Http404
    from django.urls import reverse

    from apps.core import transactions
    from apps.core.deal_invoice import invoice_for_deal, supports

    tenant = getattr(request, "tenant", None)
    if not supports(kind) or not (tenant and tenant.is_module_active("finance")):
        raise Http404("no invoice for this deal")
    obj = get_object_or_404(transactions.model_for(kind), pk=pk)
    invoice, created = invoice_for_deal(kind, obj, tenant=tenant)
    if created:
        messages.success(request, _("Rechnungsentwurf erstellt."))
    return redirect(reverse("finance:invoice-detail", args=[invoice.pk]))


@login_required
@require_POST
def deal_advance_invoice(request, kind, pk):
    """KA-12 B2-8b: Anzahlungsrechnung с карточки сделки (stay/booking/job).

    Повтор клика — тот же документ. Выставление — финансовое действие:
    владелец/админ (как Gutschrift), сотрудник — 403."""
    from django.core.exceptions import PermissionDenied
    from django.http import Http404
    from django.urls import reverse

    from apps.core import transactions
    from apps.core.permissions import has_perm
    from apps.finance import advance

    tenant = getattr(request, "tenant", None)
    if (
        not advance.enabled()
        or kind not in advance.KINDS
        or not (tenant and tenant.is_module_active("finance"))
    ):
        raise Http404("no advance invoice")
    if not has_perm(request.user, "finanzen.korrektur"):
        raise PermissionDenied
    obj = get_object_or_404(transactions.model_for(kind), pk=pk)
    try:
        invoice = advance.create_advance_invoice(kind, obj, tenant)
    except advance.AdvanceError as exc:
        messages.error(request, str(exc))
        return redirect(transactions.transaction_for(kind, obj).manage_url or reverse("verkaeufe"))
    messages.success(
        request, _("Anzahlungsrechnung %(num)s erstellt.") % {"num": invoice.number_display}
    )
    return redirect(reverse("finance:invoice-detail", args=[invoice.pk]))


@login_required
@require_POST
def deal_discount_edit(request, kind, pk):
    """DC-5: скидка владельца с карточки ЛЮБОЙ сделки — один приёмник.

    Сумма вводится в евро (немецкая запятая тоже принимается), пересчёт итога
    делает домен (`core.deal_discount`), поэтому скидка попадает в общую цену
    и в письма/PDF, а не остаётся подписью на экране."""
    from decimal import Decimal, InvalidOperation

    from django.http import Http404
    from django.urls import reverse

    from apps.core import deal_discount, transactions
    from apps.orders.editing import OrderLocked

    if not deal_discount.supports(kind):
        raise Http404("kind has no discount")
    obj = get_object_or_404(transactions.model_for(kind), pk=pk)
    if not deal_discount.supports(kind, obj):
        messages.error(
            request, _("Der Rabatt kann nach der Beauftragung nicht mehr geändert werden.")
        )
        nxt = transactions.transaction_for(kind, obj).manage_url or reverse("verkaeufe")
        return redirect(nxt)
    from apps.core.money import parse_amount, to_cents

    try:  # UX-D D6.0b: общий разбор; NaN/∞/«1,234» — ошибка у поля
        cents = to_cents(parse_amount(request.POST.get("discount")) or Decimal("0"))
    except (InvalidOperation, ValueError):
        messages.error(request, _("Bitte einen gültigen Betrag eingeben."))
        cents = None
    if cents is not None:
        try:
            deal_discount.set_discount(
                kind,
                obj,
                cents=cents,
                note=(request.POST.get("discount_note") or "").strip(),
                scope=(request.POST.get("discount_scope") or "").strip(),
                tenant=getattr(request, "tenant", None),
            )
        except (deal_discount.CertificateLocked, OrderLocked) as exc:
            messages.error(request, str(exc))
        else:
            messages.success(request, _("Rabatt gespeichert."))
    nxt = request.POST.get("next", "")
    if not (nxt.startswith("/") and not nxt.startswith("//")):
        nxt = transactions.transaction_for(kind, obj).manage_url or reverse("verkaeufe")
    return redirect(nxt)


@login_required
@require_POST
def deal_external_edit(request, kind, pk):
    """DC-4 (ТЗ владельца 2026-08-25): внешний номер сделки — ОДИН приёмник на все
    виды (как `deal-customer-edit` для контакта и `board-action` для статусов).

    Собственный `reference_code` не трогаем: на него ссылаются письма, PDF,
    платежи и поиск. Внешний номер — свободное поле рядом (касса, портал,
    бумажная книга), ищется поиском сделок."""
    from django.http import Http404
    from django.urls import reverse

    from apps.core import transactions

    if kind not in transactions.TRANSACTION_KINDS:
        raise Http404("unknown kind")
    model = transactions.model_for(kind)
    if not hasattr(model, "external_code"):
        raise Http404("kind has no external code")
    obj = get_object_or_404(model, pk=pk)
    value = (request.POST.get("external_code") or "").strip()[:50]
    if value != obj.external_code:
        obj.external_code = value
        obj.save(update_fields=["external_code", "updated_at"])
        messages.success(request, _("Externe Nummer gespeichert."))
    nxt = request.POST.get("next", "")
    if not (nxt.startswith("/") and not nxt.startswith("//")):
        nxt = transactions.transaction_for(kind, obj).manage_url or reverse("verkaeufe")
    return redirect(nxt)


@login_required
def deal_link_view(request, kind, pk):
    """VS-3c: экран привязки сделки (кабинет). GET — поиск кандидатов, POST — привязка.

    Две роли (план §6): `child` (по умолчанию) — ЭТА сделка становится
    прикреплённой к выбранной; `anchor` — выбранная прикрепляется К ЭТОЙ.
    Поиск — существующий `_managed_queryset(kind, q=…)` по видимым направлениям:
    новых способов читать данные не вводим (гейты модулей наследуются).
    """
    from django.http import Http404
    from django.urls import reverse

    from apps.core import deal_links, sales_page, transactions
    from apps.core.owner_login import safe_next

    if kind not in transactions.TRANSACTION_KINDS:
        raise Http404("unknown kind")
    tenant = request.tenant
    obj = get_object_or_404(transactions.model_for(kind), pk=pk)
    current = transactions.transaction_for(kind, obj)
    role = "anchor" if request.GET.get("role") == "anchor" else "child"
    back = safe_next(
        request, request.GET.get("next", ""), current.manage_url or reverse("verkaeufe")
    )

    if request.method == "POST":
        target_kind = request.POST.get("target_kind", "")
        target_id = request.POST.get("target_id", "")
        note = request.POST.get("note", "")
        try:
            if role == "anchor":
                deal_links.attach(kind, obj.pk, target_kind, target_id, note=note)
            else:
                deal_links.attach(target_kind, target_id, kind, obj.pk, note=note)
            messages.success(request, _("Verknüpft."))
        except ValueError:
            # Осмысленная причина: правила связи (§4 плана) — не «что-то пошло не так».
            messages.error(
                request,
                _("Verknüpfen nicht möglich: eine Leistung hängt an genau einer Buchung."),
            )
        return redirect(safe_next(request, request.POST.get("next", ""), back))

    q = (request.GET.get("q") or "").strip()
    candidates = []
    if len(q) >= 2:
        linked = {
            (link.child_kind, str(link.child_id)) for link in deal_links.DealLink.objects.all()
        }
        anchors = {
            (link.anchor_kind, str(link.anchor_id)) for link in deal_links.DealLink.objects.all()
        }
        for other in sales_page.visible_kinds(tenant):
            for found in transactions._managed_queryset(other, q=q)[:5]:
                if (other, found.pk) == (kind, obj.pk):
                    continue  # сама себе не пара
                tx = transactions.transaction_for(other, found)
                key = (other, str(found.pk))
                candidates.append(
                    {
                        "tx": tx,
                        "kind": other,
                        "kind_label": transactions.KIND_LABEL.get(other, other),
                        # правило §4.3: один уровень — уже прикреплённая сделка не
                        # может быть якорем, а якорь не может стать спутником
                        "blocked": (key in linked if role == "anchor" else key in anchors),
                    }
                )
            if len(candidates) >= 15:
                break

    return render(
        request,
        "core/deal_link.html",
        {
            "nav": "board",
            "kind": kind,
            "obj_pk": obj.pk,
            "current": current,
            "kind_label": transactions.KIND_LABEL.get(kind, kind),
            "role": role,
            "q": q,
            "candidates": candidates,
            "back": back,
        },
    )


@login_required
@require_POST
def deal_unlink_view(request, kind, pk):
    """VS-3c: снять привязку. `kind/pk` — СПУТНИК (у него одна связь)."""
    from django.http import Http404
    from django.urls import reverse

    from apps.core import deal_links, transactions

    if kind not in transactions.TRANSACTION_KINDS:
        raise Http404("unknown kind")
    if deal_links.detach(kind, pk):
        messages.success(request, _("Verknüpfung gelöst."))
    nxt = request.POST.get("next", "")
    if not nxt.startswith("/") or nxt.startswith("//"):
        nxt = reverse("verkaeufe")
    return redirect(nxt)


@login_required
def ablaeufe_view(request):
    """W9-8: «Abläufe» — настройки процессов продаж в ОДНОМ месте: имена статусов
    (FB-4a/b), правила переходов (FB-3), свои статусы (status-manager) и колонки
    доски (W5). Раньше панели были разбросаны (список заказов/ресурсы booking, у
    stays — мёртвый контекст) — аудит 2026-08-05. Сохранение — прежние эндпоинты
    (status-labels-save/transitions-save/board-settings) через next= сюда."""
    from apps.core import site_schema, status_labels, transition_rules

    tenant = request.tenant
    kinds = _status_kinds_for(tenant)
    active = request.GET.get("kind", "")
    if active not in [k for k, _label in kinds]:
        active = kinds[0][0] if kinds else ""
    label_rows, transition_rows = [], []
    stage_rows = _board_stage_rows(tenant)
    ctx_status_manager: dict = {}
    process_map: list = []
    if active:
        label_rows = status_labels.label_rows(tenant, active, _status_choices(active))
        transition_rows = transition_rules.editor_rows(tenant, active)
        # VK-3/VK-4 (фидбэк 2026-08-20): карта процесса + редактор своих статусов
        # прямо на странице — раньше редактор был ссылкой внутри свёрнутой панели.
        process_map = _process_map(tenant, active, stage_rows)
        ctx_status_manager = _status_manager_context(tenant, active)
    # X5-3 (план x5-settings §2): «Abläufe» — ОДНА страница с двумя входами.
    # Заход из подпункта «Verkäufe» раньше телепортировал: подсвечивался якорь
    # «Einstellungen» и рисовался таб-бар настроек. С ?from=board страница
    # остаётся в контексте продаж (хлебная крошка вместо табов).
    from_board = request.GET.get("from") == "board"
    ctx = {
        "nav": "ablaeufe",
        "kinds": kinds,
        "active_kind": active,
        "status_label_rows": label_rows,
        "transition_rows": transition_rows,
        "board_stage_rows": stage_rows,
        "process_map": process_map,
        "from_board": from_board,
        # X2c: настройки публичной формы заявки жили на легаси-странице заявок
        # (которая схлопывается) — их место в «Abläufe» (процессы продаж).
        "anfrage_enabled": tenant.is_module_active("jobs"),
        # FB-33 M2i-5 (решение владельца): поля формы — во вкладке «Felder» окна формы
        # в «Seitenaufbau» (там же «Branchen-Vorlage»); здесь — ссылка туда
        "anfrage_form_url": site_schema.form_window_url(),
        "delivery_enabled": getattr(tenant, "delivery_enabled", False),
    }
    ctx.update(ctx_status_manager)  # VK-3: секция «Eigene Status» на самой странице
    if from_board:
        ctx["nav_anchor_override"] = "board"
    return render(request, "tenant/ablaeufe.html", ctx)


def _status_choices(kind):
    """Дефолт-choices статусов kind для панели имён (ленивые импорты моделей)."""
    if kind == "order":
        from apps.orders.models import Order

        return Order.STATUSES
    if kind == "booking":
        from apps.booking.models import Booking

        return Booking.STATUSES
    if kind == "job":
        from apps.jobs.models import Job

        return Job.STATUSES
    if kind == "ticket":
        from apps.events.models import Ticket

        return Ticket.STATUSES
    if kind == "reservation":
        # У Reservation модельных choices нет (UD1) — подписи из реестра ролей.
        return [
            ("pending", _("Offen")),
            ("confirmed", _("Bestätigt")),
            ("fulfilled", _("Eingelöst")),
            ("cancelled", _("Storniert")),
            ("expired", _("Abgelaufen")),
        ]
    from apps.stays.models import StayBooking

    return StayBooking.STATUSES


@login_required
def status_manager(request, kind):
    """FB-3 Вариант B Phase 5 (+SM-3: все шесть направлений): редактор своих
    статусов + переходов. Владелец выбирает роль — стадия/поведение следуют;
    переходы — чекбоксами.

    VK-3 (2026-08-20): тот же редактор встроен секцией на «Abläufe» (общий
    контекст `_status_manager_context` + партиал) — отдельный экран остаётся
    для deep-link'ов и палитры Ctrl+K."""
    from django.http import Http404

    from apps.tenants import siteconfig

    if siteconfig.status_label_statuses(kind) is None:
        raise Http404("unknown status kind")
    ctx = _status_manager_context(request.tenant, kind)
    ctx["nav"] = "board"
    ctx["next"] = request.GET.get("next", "")
    return render(request, "tenant/status_manager.html", ctx)


@login_required
@require_POST
def status_manager_save(request, kind):
    """FB-3 Вариант B Phase 5 (+SM-3): сохранить свои статусы (def_from_role) + переходы.
    Targeted-write status_defs/status_edges; normalize + presence-minimal. FSM built-in
    не трогаем. Существующий код с НЕИЗМЕНЁННОЙ ролью сохраняет свой деф (продвинутые
    флаги вроде counts_in_reports, выставленные через site_config, не слетают)."""
    from django.http import Http404
    from django.urls import reverse

    from apps.core import status_registry
    from apps.tenants import siteconfig

    if siteconfig.status_label_statuses(kind) is None:
        raise Http404("unknown status kind")
    tenant = request.tenant
    nxt = request.POST.get("next", "")
    if not nxt.startswith("/") or nxt.startswith("//"):
        nxt = reverse("status-manager", args=[kind])
    if kind == "job" and request.POST.get("load_preset"):
        # KA-12 A-6b: «Werkstatt-Vorlage laden» — слияние, правки владельца целы.
        from apps.jobs import status_presets

        def merge_preset(row):
            cfg, changed = status_presets.merge(row.site_config, row.business_type)
            if not changed:
                return config_write.SKIP
            row.site_config = cfg

        if config_write.update_config(tenant, merge_preset):
            messages.success(request, _("Vorlage übernommen."))
        else:
            messages.info(request, _("Die Vorlage ist schon vollständig übernommen."))
        return redirect(nxt)
    builtin_codes = set(status_registry.descriptors(kind))

    def _slug(v):
        # SM-3: кламп 20 = max_length поля status (согласован с normalize)
        return re.sub(r"[^a-z0-9_]+", "_", (v or "").strip().lower()).strip("_")[:20]

    # KA-12 E1.12 (ревью): «ohne Erstattung» — политика денег, решает только владелец;
    # у сотрудника флаг остаётся прежним (новый статус — без флага).
    owner = bool(getattr(request.user, "pk", None)) and has_perm(request.user, "geld.richtlinie")

    def mutate(fresh):
        # прежние дефы (их флаги форма не показывает) — из свежей строки
        stored = {
            d["code"]: d
            for d in siteconfig.normalize_status_defs(fresh.site_config.get("status_defs")).get(
                kind, []
            )
        }
        defs, seen = [], set()
        for code in request.POST.getlist("custom_code"):
            if request.POST.get(f"del_{code}"):
                continue
            label = (request.POST.get(f"label_{code}") or "").strip()[:40]
            role = request.POST.get(f"role_{code}") or "active"
            old = stored.get(code)
            if not label and old is not None:
                label = old["label"]  # FB-33 32h: пустая подпись — не удаление
            if code and label and code not in seen:
                seen.add(code)
                if old is not None and old.get("role") == role:
                    row = {**old, "label": label}  # роль та же → флаги целы
                else:
                    row = status_registry.def_from_role(code, label, role, kind=kind)
                # KA-12 E1.12: чекбокс «ohne Erstattung» рисуется у каждой строки
                if owner:
                    row["no_refund"] = bool(request.POST.get(f"norefund_{code}"))
                else:
                    row["no_refund"] = bool(old and old.get("no_refund"))
                defs.append(row)
        # FB-33 32h: статус соседней вкладки форма не показывала — молчание не удаление (сделки
        # в нём перестали бы занимать место); удаляет только явный `del_<код>`
        kept = {c for c in stored if c not in seen and not request.POST.get(f"del_{c}")}
        defs.extend(d for c, d in stored.items() if c in kept)
        seen |= kept
        new_label = (request.POST.get("new_label") or "").strip()[:40]
        if new_label:
            new_code = _slug(new_label)
            if new_code and new_code not in builtin_codes and new_code not in seen:
                row = status_registry.def_from_role(
                    new_code, new_label, request.POST.get("new_role") or "active", kind=kind
                )
                row["no_refund"] = owner and bool(request.POST.get("new_no_refund"))
                defs.append(row)
                seen.add(new_code)

        valid_defs = siteconfig.normalize_status_defs({kind: defs}).get(kind, [])
        valid_codes = {d["code"] for d in valid_defs}
        known = builtin_codes | valid_codes
        edges = []
        pairs = [tuple(v.split("|", 1)) for v in request.POST.getlist("edge") if "|" in v]
        # FB-33 32h: переходы такого статуса форма тоже не показывала — берём из свежей строки
        old_edges = siteconfig.normalize_status_edges(fresh.site_config.get("status_edges"))
        pairs += [
            (e["src"], e["dst"])
            for e in old_edges.get(kind, [])
            if e["src"] in kept or e["dst"] in kept
        ]
        for src, dst in pairs:
            # SM-3: рёбра ИЗ cancelled-роли не сохраняем (слой чтения их отбросил бы —
            # мёртвый конфиг); роль src: builtin-дескриптор или только что валидированный деф.
            src_desc = status_registry.descriptors(kind).get(src)
            src_role = (
                src_desc.role
                if src_desc
                else next((d["role"] for d in valid_defs if d["code"] == src), "")
            )
            if (
                src in known
                and dst in known
                and src != dst
                and (src in valid_codes or dst in valid_codes)
                and src_role != "cancelled"
            ):
                edges.append({"src": src, "dst": dst})
        valid_edges = siteconfig.normalize_status_edges({kind: edges}).get(kind, [])

        config_write.put(fresh.site_config, valid_defs, "status_defs", kind)
        config_write.put(fresh.site_config, valid_edges, "status_edges", kind)

    config_write.update_config(tenant, mutate)
    messages.success(request, _("Gespeichert."))
    return redirect(nxt)


# --- FB-8: единый обзор продаваемых сущностей --------------------------------


#: KA-P4a: позиций одного вида в обзоре Sortiment; дальше — «Alle N anzeigen».
SORTIMENT_OVERVIEW_LIMIT = 50
SORTIMENT_PAGE_SIZES = (20, 50, 100)  # M21.5: «20 / 50 / 100 pro Seite»


def _pop_sellable_undo(request, sm):
    """KA-M4: одноразовое «Rückgängig» после тумблера видимости (см. sellable_visibility)."""
    session = getattr(request, "session", None)
    undo = session.pop("sellable_undo", None) if session is not None else None
    if not isinstance(undo, dict) or undo.get("kind") not in sm.MANAGE_KINDS:
        return None
    return undo


def _perm_chrome(user, key):
    from apps.core.permissions import chrome_allows

    return chrome_allows(user, key)


@login_required
def sellable_manage(request):
    """FB-8: «Angebote» — один экран со всеми продаваемыми сущностями (товар/услуга/
    номер/событие/комбо): обзор + видимость + переход к РОДНОЙ форме. Единый CRUD НЕ
    делаем — родные формы остаются авторитетными."""
    from apps.core import sellable_manage as sm

    tenant = request.tenant
    # X6-2: поиск по всем продаваемым сущностям сразу (владелец ищет по имени,
    # не зная kind). Пустой q = прежний обзор.
    q = (request.GET.get("q") or "").strip()
    # SR-1: фильтры-паритет умершей страницы товаров (строго product-ные).
    # pk категории — UUID (мусор отбивается до запроса, иначе ValueError в ORM).
    category = (request.GET.get("kategorie") or "").strip()
    if category:
        import uuid as _uuid

        try:
            category = str(_uuid.UUID(category))  # FLT-4: каноническая форма — селект и пилюля
        except ValueError:
            category = ""
    active = request.GET.get("status") or ""
    if active not in ("1", "0"):
        active = ""
    # KA-P4a: «Alle N anzeigen» — один вид постранично (белый список видов).
    kind_only = request.GET.get("art") or ""
    if kind_only not in sm.MANAGE_KINDS:
        kind_only = ""
    # M21.5: размер страницы списка — 20/50/100 (по умолчанию 50, как у всех списков).
    from apps.core.pagination import CABINET_PAGE_SIZE

    try:
        per_page = int(request.GET.get("pro_seite") or 0)
    except ValueError:
        per_page = 0
    if per_page not in SORTIMENT_PAGE_SIZES:
        per_page = CABINET_PAGE_SIZE
    # SR-1: вид Kacheln ↔ Liste — явный GET сильнее сохранённого (паттерн
    # sales_page.resolve_view), персист — POST-сеттер `sortiment-view`.
    requested = request.GET.get("ansicht") or ""
    saved = (tenant.site_config or {}).get("sortiment_view", "")
    view = requested if requested in ("kacheln", "liste") else (saved or "kacheln")
    catalog_active = tenant.is_module_active("catalog")
    categories = []
    if catalog_active:
        from apps.catalog.models import Category

        categories = list(Category.objects.all())
    filtered = bool(q or category or active)
    from apps.core import list_filters as lfm

    # FLT-4d: поиск в строке, Kategorie/Status — в шторке; «Alle N» (art) и явный
    # вид (ansicht) переживают поиск и шторку — они в адресе, строка их переносит.
    sortiment_fields = []
    if catalog_active and categories:
        sortiment_fields.append(
            lfm.Field(
                "kategorie",
                _("Kategorie"),
                options=tuple((str(c.pk), str(c)) for c in categories),
                value=category,
                empty_label=_("All categories"),
            )
        )
    sortiment_fields.append(
        lfm.Field(
            "status",
            _("Status"),
            options=(("1", _("Active")), ("0", _("Inactive"))),
            value=active,
            empty_label=_("Any status"),
        )
    )
    sortiment_lf = lfm.build(
        request,
        sortiment_fields,
        search_value=q,
        search_label=_("Suche im Sortiment…"),
        keep=("art", "ansicht", "pro_seite"),
        exclude=("art", "ansicht", "pro_seite"),
        force=(
            ("art", kind_only),
            ("ansicht", requested if requested in ("kacheln", "liste") else ""),
            ("pro_seite", str(per_page) if per_page != CABINET_PAGE_SIZE else ""),
        ),
    )
    return render(
        request,
        "tenant/sellable_manage.html",
        {
            "nav": "sellables",
            "q": q,
            # STU-19c: the setup helper bar answers on the Seitenvorlage tab (catalog only)
            # (the bar submits to a website.view screen — no bar without that right)
            "setup_ask": tenant.is_module_active("catalog")
            and has_perm(request.user, "website.view"),
            "undo": _pop_sellable_undo(request, sm),
            "sortiment_view": view,
            "sel_category": category,
            "sel_active": active,
            "categories": categories,
            "catalog_active": catalog_active,
            "sections": sm.sellable_manage_sections_for(
                tenant,
                q=q,
                category=category,
                active=active,
                limit=SORTIMENT_OVERVIEW_LIMIT,
                kind_only=kind_only,
                page_raw=(request.GET.get("seite") or "1") if (kind_only or category) else None,
                per_page=per_page,
            ),
            "per_page": per_page,
            "per_page_options": SORTIMENT_PAGE_SIZES,
            "kind_only": kind_only,
            "sortiment_lf": sortiment_lf,
            "add_options": sm.add_options(tenant),
            # MX-7: цифровые Вещи (абонементы/сертификат) — на общей полке.
            # При любом активном фильтре полка прячется (как раньше при q).
            "digital_shelf": [] if filtered else sm.digital_shelf(tenant),
            "filtered": filtered,
            # W11-4: гейт кнопки «% Aktion» на карточках (цель PL из строки).
            "promotions_active": tenant.is_module_active("promotions"),
            # KA-12 WR-6: массовая правка цен и выгрузка — по праву (сервер проверяет сам).
            "can_edit_prices": _perm_chrome(request.user, "preise.edit"),
            "can_delete_products": _perm_chrome(request.user, "sortiment.delete"),
            "can_export_products": _perm_chrome(request.user, "lager.export"),
            # ST-5a: карточный грид.
            # Во вьюхе (не processor) — как dashboard: работает и на public-схеме.
        },
    )


@login_required
@require_POST
def sortiment_view_set(request):
    """SR-1: персист вида «Kacheln ↔ Liste» обзора Sortiment (зеркало
    `verkaeufe_view_set`): targeted-write одного ключа site_config, дефолт
    kacheln ключа не материализует (presence-minimal, golden целы)."""
    from django.urls import reverse

    view = request.POST.get("view") or ""
    if view in ("kacheln", "liste"):
        node = view if view == "liste" else None
        config_write.update_config(
            request.tenant, lambda row: config_write.put(row.site_config, node, "sortiment_view")
        )
    nxt = request.POST.get("next", "")
    if not nxt.startswith("/") or nxt.startswith("//"):
        nxt = reverse("sellable-manage")
    return redirect(nxt)


@login_required
@require_POST
def sellable_visibility(request, kind, pk):
    """FB-8: тумблер видимости сущности (is_active) — product/service/stay/combo. Event
    публикуется через FSM (draft↔published) на своей форме → сюда не приходит."""
    from django.urls import reverse
    from django.utils.http import url_has_allowed_host_and_scheme

    from apps.core import sellable_manage as sm

    raw = request.POST.get("visible", "")
    visible = {"1": True, "0": False}.get(raw)
    obj = sm.toggle_visibility(kind, pk, visible)
    shown = bool(getattr(obj, "is_active", False))
    # KA-M4: один промах пальцем на телефоне прячет товар — даём «Rückgängig» на
    # следующем экране (одноразово, в сессии; ключ перезаписывается последним действием).
    request.session["sellable_undo"] = {"kind": kind, "pk": str(obj.pk), "visible": not shown}
    messages.success(request, _("Sichtbar.") if shown else _("Ausgeblendet."))
    nxt = request.POST.get("next", "")
    if not url_has_allowed_host_and_scheme(
        nxt, allowed_hosts={request.get_host()}, require_https=request.is_secure()
    ) or not nxt.startswith("/"):
        nxt = reverse("sellable-manage")
    return redirect(nxt)


@login_required
@require_POST
def sellable_sold_out(request, pk):
    """KA-12 E3.4: «Heute ausverkauft» / «Wieder verfügbar» у товара."""
    from django.urls import reverse
    from django.utils.http import url_has_allowed_host_and_scheme

    from apps.catalog.models import Product
    from apps.core import sellable_manage as sm

    get_object_or_404(Product, pk=pk)
    sold_out = request.POST.get("sold_out") == "1"
    sm.toggle_sold_out_today(pk, sold_out)
    messages.success(request, _("Heute ausverkauft.") if sold_out else _("Wieder verfügbar."))
    nxt = request.POST.get("next", "")
    if not url_has_allowed_host_and_scheme(
        nxt, allowed_hosts={request.get_host()}, require_https=request.is_secure()
    ) or not nxt.startswith("/"):
        nxt = reverse("sellable-manage")
    return redirect(nxt)


# --- U-D4: настройки каналов уведомлений (email ∥ Telegram) -------------------


@login_required
def notifications_settings(request):
    """UD4-2: матрица каналов per-событие (клиент) + owner-каналы + привязка
    Telegram владельца. Хранение — Tenant.site_config['notify'] (без миграции);
    owner_chat_id/owner_link_token в том же узле НЕ затираем при сохранении."""
    from apps.notifications import prefs
    from apps.platform_bot import links as platform_links
    from apps.telegram import bots
    from apps.telegram.notify import (
        _notify_node,
        active_bot,
        owner_chat_id,
        owner_deep_link,
    )

    tenant = request.tenant
    if request.method == "POST":
        if request.POST.get("action") == "disconnect_owner":
            # Telegram ВЛАДЕЛЬЦА отключает только владелец (как кнопки общего бота).
            if not has_perm(request.user, "kanaele.edit"):
                messages.error(request, _("Nur der Inhaber kann das ändern."))
                return redirect("notifications-settings")
            platform_links.disconnect(tenant)  # T-8.10h: единственный писатель привязки
            messages.success(request, _("Telegram getrennt."))
            return redirect("notifications-settings")
        from django.db import transaction

        from apps.tenants.models import Tenant

        # T-8.10h: привязку владельца в том же узле пишет бот (Celery) — перечитываем узел
        # под замком, иначе устаревший объект запроса воскресил бы отключённый чат.
        with transaction.atomic():
            tenant = Tenant.objects.select_for_update().get(pk=tenant.pk)
            request.tenant = tenant
            cfg = tenant.site_config if isinstance(tenant.site_config, dict) else {}
            node = dict(cfg.get("notify")) if isinstance(cfg.get("notify"), dict) else {}
            _save_notify_matrix(request, tenant, cfg, node)
        messages.success(request, _("Benachrichtigungen gespeichert."))
        return redirect("notifications-settings")

    node = _notify_node(tenant)
    owner_via = node.get("owner_bot") or ("tenant" if owner_chat_id(tenant) else "")
    # Общий бот: «подключено» — только при живой связи в таблице (заблокировал бот → нет).
    owner_linked = bool(owner_chat_id(tenant)) and (
        owner_via != "platform" or platform_links.platform_linked(tenant)
    )
    platform = bots.platform_bot()
    return render(
        request,
        "tenant/notifications.html",
        {
            "nav": "notifications",
            "matrix": prefs.customer_matrix(tenant),
            "owner": prefs.owner_channels(tenant),
            # SEC-A3: ссылка «свой бот» — только владельцу канала (sensitive `kanaele.edit`);
            # сотруднику с einstellungen.view она делала его чатом владельца.
            "owner_deep_link": (
                owner_deep_link(tenant, user=request.user)
                if has_perm(request.user, "kanaele.edit")
                else ""
            ),
            "owner_linked": owner_linked,
            "owner_via": owner_via if owner_linked else "",
            # T-8.10h H-3: подключение к общему боту — только владельцу бизнеса.
            "platform_bot_available": platform is not None
            and bool(platform.username)
            and has_perm(request.user, "kanaele.edit"),
            "platform_bot_username": platform.username if platform else "",
            # FB-10: КУДА идут owner-письма (и предупреждение, если адрес пуст —
            # частая причина «уведомления не приходят»).
            "owner_email": tenant.owner_email,
            # W9-7: read-only статус бизнес-бота — Telegram-строки матрицы бессмысленны
            # без активного бота, владелец должен видеть это ЗДЕСЬ, не гадая.
            "bot": active_bot(),
            # KA-12 E8.6: бывший экран «Integrationen» — секция «Verbindungen» здесь.
            "integration_cards": _integration_cards(tenant),
            "own_bot": _own_bot_safe(tenant),
            "can_activate": _is_owner_safe(request.user),
        },
    )


def _save_notify_matrix(request, tenant, cfg, node) -> None:
    from apps.notifications import prefs

    customer = {}
    for domain, events in prefs.CUSTOMER_EVENTS.items():
        if not tenant.is_module_active(prefs.DOMAIN_MODULE[domain]):
            continue
        for event, _label in events:
            customer[f"{domain}:{event}"] = {
                "email": bool(request.POST.get(f"c-{domain}-{event}-email")),
                "telegram": bool(request.POST.get(f"c-{domain}-{event}-telegram")),
            }
    # W7a: мержим, а не заменяем — строки временно выключенных модулей не были
    # в форме, и их выбор должен пережить Save (иначе включение модуля обратно
    # тихо вернёт письма, которые владелец отключал).
    merged = dict(node.get("customer")) if isinstance(node.get("customer"), dict) else {}
    merged.update(customer)
    node["customer"] = merged
    node["owner"] = {
        "email": bool(request.POST.get("o-email")),
        "telegram": bool(request.POST.get("o-telegram")),
    }
    cfg["notify"] = node
    tenant.site_config = cfg
    tenant.save(update_fields=["site_config"])


@login_required
@require_POST
def platform_bot_connect(request):
    """T-8.10h H-3: «Mit Telegram verbinden» — одноразовая ссылка на общий бот (15 мин)."""
    from django.http import Http404, HttpResponseForbidden
    from django.utils import translation

    from apps.core import ratelimit
    from apps.platform_bot import connect
    from apps.telegram import bots

    if not has_perm(request.user, "kanaele.edit"):
        return HttpResponseForbidden()
    if bots.platform_bot() is None:
        raise Http404
    tenant = request.tenant
    if ratelimit.hit("tgplat-issue", tenant.schema_name, limit=10, window=3600):
        messages.error(request, _("Zu viele Versuche. Bitte später erneut."))
        return redirect("notifications-settings")
    link = connect.issue(tenant, request.user, lang=translation.get_language() or "")
    if not link:
        raise Http404
    return redirect(link)


@login_required
@require_POST
def platform_bot_disconnect(request):
    from django.http import HttpResponseForbidden

    from apps.platform_bot import links as platform_links

    if not has_perm(request.user, "kanaele.edit"):
        return HttpResponseForbidden()
    platform_links.disconnect(request.tenant)
    messages.success(request, _("Telegram getrennt."))
    return redirect("notifications-settings")


@login_required
def payments_page(request):
    """R7-3 «Zahlungen» (фидбэк владельца 2026-08-24 «чтоб можно было посмотреть
    оплаты отдельно»): деньги сделок одной таблицей — кто заплатил, кто должен,
    чем платили. Свои таблицы не заводим: слой ЧТЕНИЯ поверх сделок
    (`payments_page.payment_rows`), статусы оплаты меняются штатным путём на
    карточке сделки. Модуль finance для страницы НЕ требуется — это продажи."""
    from apps.core import payments_page as pay

    tenant = request.tenant
    state = request.GET.get("state", "open")
    method = request.GET.get("method", "")
    from apps.core import payment_methods as _pm
    from apps.core.pagination import CABINET_PAGE_SIZE, QueryPage, page_number

    # KA-P4a: страницы слитого списка (раньше молча 200 на вид).
    total = pay.payment_count(tenant, state, method)
    pages = max(1, -(-total // CABINET_PAGE_SIZE))
    num = min(page_number(request.GET.get("seite")), pages)
    offset = (num - 1) * CABINET_PAGE_SIZE
    rows = pay.payment_rows(tenant, state, method, limit=CABINET_PAGE_SIZE, offset=offset)
    page = QueryPage(
        items=rows,
        page=num,
        pages=pages,
        has_prev=num > 1,
        has_next=num < pages,
        total=total,
        start=offset + 1 if rows else 0,
        end=offset + len(rows),
        offset=offset,
    )
    return render(
        request,
        "core/payments.html",
        {
            "nav": "zahlungen",
            "rows": rows,
            "page": page,
            "summary": pay.payment_summary(tenant),
            "state": state,
            "method": method,
            "filters": pay.FILTERS,
            # SH-23d: фильтр по способу — по общему реестру (способ есть у всех
            # видов сделок, а не только у заказов).
            "payment_methods": _pm.METHOD_CHOICES,
            "finance_active": tenant.is_module_active("finance"),
        },
    )


def _integration_cards(tenant):
    from apps.core import integration_status as st

    try:
        return st.cards(tenant)
    except Exception:  # noqa: BLE001 — секция подключений не валит страницу уведомлений
        return []


def _own_bot_safe(tenant):
    from apps.core import integration_status as st

    return st.own_bot(tenant)  # сам fail-safe


def _is_owner_safe(user):
    try:
        return has_perm(user, "kanaele.edit")
    except Exception:  # noqa: BLE001 — кнопку не показываем, страница цела
        return False


@login_required
def marketing_home(request):
    """KA-12 E8.6 (решение владельца KA-4): лендинг Marketing-центра убран — раздел
    ведёт на свой первый активный экран (Nachrichten → Aktionen → Bewertungen → Kunden).
    Сводка авто-касаний и результатов (apps/core/marketing_home.py) осталась на главной."""
    from apps.core import modules, nav_registry, sales_page

    anchor = next(a for a in nav_registry.ANCHORS if a.nav_key == "promotions")
    hidden = modules.owner_hidden_for(request.user)
    return sales_page.legacy_redirect(
        request, _url_name=nav_registry.anchor_target(anchor, request.tenant, hidden)
    )


@login_required
def palette_search(request):
    """X8: JSON-поиск по ДАННЫМ для палитры Ctrl+K (сделки/клиенты/предложения).

    `@login_required` обязателен (класс дефектов X0: без него данные бизнеса
    читал бы аноним — Membership-гейт мидлвари анонима не трогает). Источники
    и их модульные гейты — `apps.core.palette_search`."""
    from django.http import JsonResponse

    from apps.core import palette_search as ps
    from apps.core import permissions, setup_assistant

    perms = permissions.effective(request.user)
    sections = ps.search(
        request.tenant, request.GET.get("q", ""), owner="kunden.kontakte" in perms, perms=perms
    )
    # STU-19g: "neue Leistung Haarschnitt 25 €" → a jump to the setup helper
    create = setup_assistant.palette_section(request.tenant, request.user, request.GET.get("q"))
    if create:
        sections = [create, *sections]
    return JsonResponse(
        {
            "sections": [
                {"key": sec["key"], "label": str(sec["label"]), "items": sec["items"]}
                for sec in sections
            ]
        }
    )


@login_required
def integrations_home(request):
    """KA-12 E8.6 (решение владельца KA-4): отдельный экран «Integrationen» убран —
    карточки подключений живут секцией «Verbindungen» на «Kanäle & Benachrichtigungen».
    Адрес остаётся 302 с переносом GET (закладки, письма, ссылки бота)."""
    from apps.core import sales_page

    return sales_page.legacy_redirect(request, _url_name="notifications-settings")


@login_required
@require_POST
def integrations_telegram_activate(request):
    """T-8.29: включить модуль «свой Telegram-бот» и открыть его настройку.

    Только владелец (CabinetOwnerAccessMiddleware); пишем ровно этот модуль. Само
    включение клиентам ничего не меняет, пока не сохранён токен бота."""
    from apps.core import modules

    if modules.enable_module(request.tenant, "telegram") and modules.is_module_active(
        request.tenant, "telegram"
    ):
        messages.success(request, _("Eigener Telegram-Bot aktiviert — jetzt Token eintragen."))
    from apps.core import owner_login

    # T-8.31c: со страницы «Sichtbarkeit» — назад туда (токен вводится там же).
    return redirect(owner_login.local_next(request) or "telegram-settings")


@login_required
def google_reviews_settings(request):
    """GK-11: Place ID + кэш Google-рейтинга. Targeted-save (W7a: голый save()
    затирал бы конкурентные записи site_config/Stripe); «Jetzt aktualisieren» —
    синхронный fetch с честной ошибкой (без ключа/битый ID)."""
    from apps.tenants import google_places
    from apps.tenants.forms import GoogleRatingForm

    tenant = request.tenant
    form = GoogleRatingForm(request.POST or None, instance=tenant)
    if request.method == "POST":
        if request.POST.get("action") == "refresh" and tenant.google_place_id:
            try:
                rating, count = google_places.fetch_rating(tenant.google_place_id)
            except Exception:
                messages.error(
                    request,
                    _(
                        "Aktualisierung fehlgeschlagen — Place ID prüfen; "
                        "der Plattform-API-Schlüssel muss konfiguriert sein."
                    ),
                )
            else:
                tenant.google_rating = rating
                tenant.google_rating_count = count
                tenant.google_rating_updated_at = timezone.now()
                tenant.save(
                    update_fields=[
                        "google_rating",
                        "google_rating_count",
                        "google_rating_updated_at",
                        "updated_at",
                    ]
                )
                messages.success(request, _("Aktualisiert."))
            return redirect("google-reviews-settings")
        if form.is_valid():
            form.save(commit=False)
            tenant.save(update_fields=[*GoogleRatingForm.Meta.fields, "updated_at"])
            messages.success(request, _("Gespeichert."))
            return redirect("google-reviews-settings")
    return render(
        request, "tenant/google_reviews_settings.html", {"nav": "integrations", "form": form}
    )


@login_required
@require_POST
def deal_pay_link(request, kind, pk):
    """KA-12 B2-5 (E1.11): «🔗 Zahlungslink senden» — письмо клиенту со ссылкой на
    онлайн-оплату ОСТАТКА после Anzahlung (номер/запись/билет).

    Гейты — те же, что у публичной страницы оплаты (`balance_pay.rest_payable`):
    ссылка, которая уводит в никуда, хуже, чем её отсутствие."""
    from decimal import Decimal

    from django.http import Http404
    from django.template.loader import render_to_string
    from django.urls import reverse
    from django.utils import timezone, translation

    from apps.core import balance_pay, transactions
    from apps.notifications.services import email_locale, notify

    if kind not in balance_pay.KINDS:
        raise Http404("unknown kind")
    obj = get_object_or_404(transactions.model_for(kind), pk=pk)
    email = getattr(getattr(obj, "customer", None), "email", "") or getattr(obj, "email", "")
    if not balance_pay.rest_payable(kind, obj, getattr(request, "tenant", None)):
        messages.error(request, _("Für diese Buchung ist kein Restbetrag online zu zahlen."))
    elif not email:
        messages.error(request, _("Der Kunde hat keine E-Mail-Adresse."))
    else:
        ctx = {
            "name": getattr(getattr(obj, "customer", None), "name", "") or getattr(obj, "name", ""),
            "code": obj.reference_code,
            "eur": f"{Decimal(balance_pay.rest_cents(kind, obj)) / 100:.2f}".replace(".", ","),
            "pay_url": request.build_absolute_uri(balance_pay.pay_path(kind, obj)),
        }
        with translation.override(email_locale()):
            subject = render_to_string("emails/deal_rest_link_subject.txt", ctx).strip()
            body = render_to_string("emails/deal_rest_link.txt", ctx)
        sent = notify(
            dedupe_key=f"rest-link:{request.tenant.schema_name}:{kind}:{obj.pk}:"
            f"{timezone.now():%Y%m%d%H%M%S}",
            type="deal_rest_link",
            recipient=email,
            subject=subject,
            body=body,
        )
        if sent is None:
            messages.warning(request, _("Der Zahlungslink wurde gerade schon gesendet."))
        else:
            messages.success(
                request, _("Zahlungslink wurde an %(email)s gesendet.") % {"email": email}
            )
    nxt = request.POST.get("next", "")
    if (
        not url_has_allowed_host_and_scheme(nxt, allowed_hosts={request.get_host()})
        or not nxt.startswith("/")
        or "\\" in nxt
    ):
        nxt = transactions.transaction_for(kind, obj).manage_url or reverse("verkaeufe")
    return redirect(nxt)


@login_required
@require_POST
def deal_refund(request, kind, pk):
    """KA-12 B2-4 (MC-E8): частичный возврат с карточки сделки — только владелец
    (решение P-1). Сумма — в немецком формате («12,50»)."""
    from django.http import Http404, HttpResponseForbidden
    from django.urls import reverse

    from apps.core import folio, refunds, transactions
    from apps.core.money import parse_money

    if kind not in folio.FOLIO_KINDS:
        raise Http404("unknown kind")
    if not has_perm(request.user, "geld.korrektur"):
        return HttpResponseForbidden()
    obj = get_object_or_404(transactions.model_for(kind), pk=pk)
    try:
        amount = parse_money(request.POST.get("amount"))
    except ValueError:
        amount = None
    if amount is None or amount <= 0:
        messages.error(request, _("Bitte einen gültigen Betrag eingeben."))
    else:
        result = refunds.refund_partial(
            kind,
            obj,
            cents=int((amount * 100).to_integral_value()),
            method=request.POST.get("method", ""),
            row_pk=request.POST.get("row") or None,
            tenant=getattr(request, "tenant", None),
            user=request.user,
            # KA-12 T-4: «stornogebuehr» — только из самоотмены (refund_cancel_fee).
            reason=("minderung" if request.POST.get("reason") == "minderung" else "ueberzahlung"),
        )
        if result == refunds.RefundResult.REFUNDED:
            messages.success(
                request,
                _("%(amount)s € erstattet.") % {"amount": f"{amount:.2f}".replace(".", ",")},
            )
        elif result == refunds.RefundResult.REFUSED:
            messages.error(
                request,
                _(
                    "Dieser Betrag kann nicht erstattet werden: höher als möglich, "
                    "oder die Rechnung ist schon ausgestellt (dann Rechnungskorrektur)."
                ),
            )
        elif result == refunds.RefundResult.PRICE_UNCHANGED:
            messages.warning(
                request,
                _(
                    "Der Betrag wurde erstattet, aber der Preis konnte nicht angepasst "
                    "werden. Bitte setzen Sie den Rabatt von Hand."
                ),
            )
        elif result == refunds.RefundResult.UNCERTAIN:
            messages.warning(
                request,
                _("Stripe hat nicht geantwortet. Bitte prüfen Sie die Erstattung in Stripe."),
            )
        elif result == refunds.RefundResult.ALREADY:
            messages.warning(request, _("Die Erstattung wurde bereits ausgeführt."))
        else:
            messages.error(request, _("Refund failed — please check Stripe."))
    nxt = request.POST.get("next", "")
    if (
        not url_has_allowed_host_and_scheme(nxt, allowed_hosts={request.get_host()})
        or not nxt.startswith("/")
        or "\\" in nxt
    ):
        nxt = transactions.transaction_for(kind, obj).manage_url or reverse("verkaeufe")
    return redirect(nxt)


@login_required
@perm_required("betriebsferien.ganz")
def betriebsferien_view(request):
    """KA-12 E4.1a: Betriebsferien — закрыть весь бизнес на дни одной формой.

    Пишет `ClosedDate(resource=None)` через `core.closures` (тот же хелпер, что
    диапазон в календаре записи): запись, самовывоз, «Jetzt geöffnet» и баннер
    витрины видят закрытие сразу (сброс кэша витрины)."""
    from datetime import date, timedelta

    from django.utils import timezone

    from apps.booking.models import ClosedDate

    from . import closures

    def _day(raw):
        try:
            return date.fromisoformat((raw or "").strip())
        except ValueError:
            return None

    if request.method == "POST":
        von, bis = _day(request.POST.get("von")), _day(request.POST.get("bis"))
        if not closures.valid_range(von, bis):
            messages.error(request, _("Invalid date."))
        elif request.POST.get("mode") == "open":
            closures.clear_range(von, bis)
            messages.success(request, _("Zeitraum wieder geöffnet."))
        else:
            closures.set_range(von, bis, reason=request.POST.get("reason", "").strip())
            messages.success(request, _("Betriebsferien gespeichert."))
        return redirect("betriebsferien")
    today = timezone.localdate()
    days = list(
        ClosedDate.objects.filter(resource__isnull=True, date__gte=today)
        .order_by("date")
        .values_list("date", "reason")[: closures.MAX_RANGE_DAYS]
    )
    ranges = []
    for day, reason in days:
        if ranges and ranges[-1]["bis"] + timedelta(days=1) == day:
            ranges[-1]["bis"] = day
        else:
            ranges.append({"von": day, "bis": day, "reason": reason})
    return render(
        request,
        "tenant/betriebsferien.html",
        {"ranges": ranges, "today": today, "nav": "betriebsferien"},
    )


@login_required
@perm_required("einstellungen.view")
def verkauf_oeffnen(request):
    """AIS W4-5a: «Verkauf öffnen» — вопросы по направлению; по форме на вопрос, PRG, без JS.
    Запись — `sell_questions.answer` (узкие писатели + отметка «нет» под блокировкой)."""
    from . import sell_questions

    if request.method == "POST":
        key = (request.POST.get("frage") or "")[:40]
        try:
            sell_questions.answer(request, key, request.POST.get("antwort") or "")
        except sell_questions.AnswerError as exc:
            if str(exc) == "forbidden":
                messages.error(request, _("Dafür fehlt Ihnen die Berechtigung."))
            elif str(exc) == "blocked":
                messages.error(request, _("Diese Frage lässt sich hier noch nicht beantworten."))
            elif str(exc) == "last":
                messages.error(
                    request,
                    _(
                        "Mindestens eine Versandart muss aktiv bleiben, "
                        "sonst können Kunden nicht bestellen."
                    ),
                )
            else:
                messages.error(request, _("Diese Antwort wurde nicht gespeichert."))
        else:
            messages.success(request, _("Gespeichert."))
        url = reverse("verkauf-oeffnen")
        if key in sell_questions.BY_KEY:
            url += f"#{sell_questions.anchor(key)}"
        return redirect(url)
    rows = sell_questions.questions_for(request)
    return render(
        request,
        "tenant/verkauf_oeffnen.html",
        {
            "nav": "settings",
            "questions": rows,
            "open": sum(1 for r in rows if r["state"] == "open"),
            "failed": sum(1 for r in rows if r["state"] == "error"),
            "can_edit": has_perm(request.user, sell_questions.PERM),
        },
    )


@login_required
@require_POST
def next_step_hide(request):
    """AIS W4-5c: «Später» у карточки «Nächster Schritt» — спрятать на 14 дней."""
    from . import next_steps

    next_steps.hide(request.tenant, (request.POST.get("karte") or "")[:40])
    return redirect("dashboard")
