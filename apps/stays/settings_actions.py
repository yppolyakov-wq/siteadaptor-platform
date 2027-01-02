"""UX-D D4.0: настроечные действия кабинета номеров — тарифы, правила цен и продаж,
Kurtaxe, часы, подача карточки.

Раньше жили веткой в POST-диспетчере ``views.units()`` (список номеров + 10 разделов
настроек одной страницей). Обработчики перенесены 1:1 — поведение и сообщения прежние;
``units()`` по-прежнему принимает эти действия (старые формы и открытые вкладки браузера),
а экраны волны D4 («Tarife», «Preise & Regeln», «Unterkunft») принимают только свои.
``HOME`` — куда вернуть после сохранения без ``next``; меняется по мере переезда экранов.
"""

from __future__ import annotations

import re

from django.contrib import messages
from django.db import transaction
from django.shortcuts import get_object_or_404
from django.urls import reverse
from django.utils.translation import gettext as _

from apps.core.i18n_input import apply_i18n_overlay
from apps.core.richtext import clean_input

from .form_input import (
    _int,
    _parse_hour,
    _rateplan_pk,
    _rateplan_scope,
    amount_cents,
    amounts,
    keep_refused,
)
from .models import RatePlan, StaySettings


def rateplan(request) -> None:
    """H1: тариф; Z-4 — для всех или выбранных категорий"""
    name = request.POST.get("name", "").strip()
    scope = _rateplan_scope(request.POST)
    surcharge = amount_cents(request.POST.get("surcharge_eur"))
    if name and scope is not None and not scope[0] and not scope[1]:
        messages.error(request, _("Bitte mindestens eine Kategorie wählen."))
    elif name and surcharge is None:
        messages.error(request, _("Bitte einen Betrag wie 25,00 angeben."))
    elif name:
        rp = RatePlan.objects.create(
            name=name[:120],
            description=request.POST.get("description", "").strip()[:300],
            percent_adjust=_int(request.POST.get("percent_adjust", "0"), 0, -90, 200),
            surcharge_cents=surcharge,
            meal_plan=request.POST.get("meal_plan", RatePlan.MEAL_NONE),
            cancellation=request.POST.get("cancellation", RatePlan.CANCEL_FLEXIBLE),
            free_cancel_days=_int(request.POST.get("free_cancel_days", "0"), 0, 0, 365),
            prepayment_percent=_int(request.POST.get("prepayment_percent", "0"), 0, 0, 100),
            sort_order=_int(request.POST.get("sort_order", "0"), 0, 0, 999),
            applies_to_all=scope is None or scope[0],
        )
        if scope is not None and not scope[0]:
            rp.units.set(scope[1])
        messages.success(request, _("Rate plan added."))
    else:
        messages.error(request, _("Please enter a rate plan name."))


def rateplan_units(request) -> None:
    """Z-4: правка категорий тарифа"""
    rp = get_object_or_404(RatePlan, pk=_rateplan_pk(request.POST))
    scope = _rateplan_scope(request.POST)
    if scope is None:
        pass  # W0: формы без поля охвата набор не трогают
    elif not scope[0] and not scope[1]:
        messages.error(request, _("Bitte mindestens eine Kategorie wählen."))
    else:
        with transaction.atomic():
            rp.applies_to_all = scope[0]
            rp.save(update_fields=["applies_to_all", "updated_at"])
            rp.units.set([] if scope[0] else scope[1])
        messages.success(request, _("Settings saved."))


def rateplan_toggle(request) -> None:
    rp = get_object_or_404(RatePlan, pk=_rateplan_pk(request.POST))
    rp.is_active = not rp.is_active
    rp.save(update_fields=["is_active", "updated_at"])
    messages.success(request, _("Settings saved."))


def rateplan_delete(request) -> None:
    RatePlan.objects.filter(pk=_rateplan_pk(request.POST)).delete()
    messages.success(request, _("Settings saved."))


def card_amenities(request) -> None:
    """HF-2: пиктограммы удобств на карточке номера"""
    from apps.core.config_write import put, update_config
    from apps.tenants import siteconfig

    keys = siteconfig.normalize_card_amenities(request.POST.getlist("card_amenity"))
    # Targeted-write (как board_settings): прочие ключи site_config целы.
    # Пусто = дефолт, ключ не храним.
    update_config(request.tenant, lambda row: put(row.site_config, keys, "stay_card_amenities"))
    messages.success(request, _("Settings saved."))


def kurtaxe(request) -> None:
    """H9 Kurtaxe (цена → preise.edit). UX-D D6.8: Hausordnung — своё действие
    ``house_rules`` со своим правом; здесь её поля не трогаем (W0)."""
    children = bool(request.POST.get("kurtaxe_children_present"))
    names = ["kurtaxe_eur"] + (["kurtaxe_child_eur"] if children else [])
    cents, bad = amounts(request.POST, names)
    if bad:
        # детские поля показываем набранными, только если форма их прислала
        shown = [*names, "kurtaxe_label"] + (["kurtaxe_children_free"] if children else [])
        keep_refused(request, "kurtaxe", shown, bad)
        messages.error(request, _("Bitte einen Betrag wie 25,00 angeben."))
        return
    settings_obj = StaySettings.load()
    settings_obj.kurtaxe_cents = cents["kurtaxe_eur"]
    settings_obj.kurtaxe_label = request.POST.get("kurtaxe_label", "").strip()[:80] or "Kurtaxe"
    fields = ["kurtaxe_cents", "kurtaxe_label", "updated_at"]
    # KA-12 Z-6: Kurtaxe детей — presence-guard (снятый чекбокс не приходит).
    if children:
        settings_obj.kurtaxe_children_free = bool(request.POST.get("kurtaxe_children_free"))
        settings_obj.kurtaxe_child_cents = cents["kurtaxe_child_eur"]
        fields += ["kurtaxe_children_free", "kurtaxe_child_cents"]
    settings_obj.save(update_fields=fields)
    messages.success(request, _("Settings saved."))


def house_rules(request) -> None:
    """H6 Hausordnung (право ``hausordnung.edit``, UX-D D6.8)"""
    if "house_rules" not in request.POST:  # W0: без поля не стираем текст
        messages.error(request, _("Die Hausordnung dürfen Sie nicht ändern."))
        return
    settings_obj = StaySettings.load()
    settings_obj.house_rules = clean_input(request.POST.get("house_rules", "").strip()[:8000])
    fields = ["house_rules", "updated_at"]
    # E9.10: переводы Hausordnung — в той же форме (выпадашка у заголовка).
    fields += apply_i18n_overlay(
        settings_obj, request.POST, getattr(request, "tenant", None), ("house_rules",)
    )
    settings_obj.save(update_fields=fields)
    messages.success(request, _("Settings saved."))


def stay_hours(request) -> None:
    """Z-5 Р-8: часы заезда/выезда"""
    checkin = _parse_hour(request.POST.get("checkin_hour"))
    checkout = _parse_hour(request.POST.get("checkout_hour"))
    if checkin is None or checkout is None:
        messages.error(request, _("Bitte eine Stunde von 0 bis 23 angeben."))
    else:
        settings_obj = StaySettings.load()
        settings_obj.checkin_hour, settings_obj.checkout_hour = checkin, checkout
        settings_obj.save(update_fields=["checkin_hour", "checkout_hour", "updated_at"])
        messages.success(request, _("Settings saved."))


def autodiscount_add(request) -> None:
    """G4: добавить правило авто-скидки"""
    settings_obj = StaySettings.load()
    kind = request.POST.get("kind", "")
    valid_kinds = {k for k, _ in StaySettings.AUTO_DISCOUNT_KINDS}
    threshold = _int(request.POST.get("threshold", "0"), 0, 1, 365)
    percent = _int(request.POST.get("percent", "0"), 0, 1, 90)
    if kind in valid_kinds and threshold and percent:
        rules = settings_obj.clean_auto_rules()
        rules.append({"kind": kind, "threshold": threshold, "percent": percent})
        settings_obj.auto_discount_rules = rules
        settings_obj.save(update_fields=["auto_discount_rules", "updated_at"])
        messages.success(request, _("Discount rule added."))
    else:
        messages.error(request, _("Please fill in the discount rule."))


def autodiscount_delete(request) -> None:
    """G4: удалить правило по индексу"""
    settings_obj = StaySettings.load()
    rules = settings_obj.clean_auto_rules()
    idx = _int(request.POST.get("index", "-1"), -1, 0, len(rules) - 1)
    if 0 <= idx < len(rules):
        rules.pop(idx)
        settings_obj.auto_discount_rules = rules
        settings_obj.save(update_fields=["auto_discount_rules", "updated_at"])
        messages.success(request, _("Settings saved."))


def booking_window(request) -> None:
    """G12: окно бронирования (глубина + мин. срок)"""
    settings_obj = StaySettings.load()
    settings_obj.max_advance_days = _int(request.POST.get("max_advance_days", "0"), 0, 0, 365)
    settings_obj.min_advance_days = _int(request.POST.get("min_advance_days", "0"), 0, 0, 90)
    settings_obj.save(update_fields=["max_advance_days", "min_advance_days", "updated_at"])
    messages.success(request, _("Settings saved."))


def restriction_add(request) -> None:
    """G12: правило продаж (Verkaufsregel)"""
    settings_obj = StaySettings.load()
    rule = {
        "start": request.POST.get("start", "").strip()[:10],
        "end": request.POST.get("end", "").strip()[:10],
        "unit": request.POST.get("unit", "").strip()[:40],
        "min_nights": _int(request.POST.get("min_nights", "0"), 0, 0, 365),
        "max_nights": _int(request.POST.get("max_nights", "0"), 0, 0, 365),
        "no_checkin": request.POST.getlist("no_checkin"),
        "no_checkout": request.POST.getlist("no_checkout"),
    }
    rules = settings_obj.clean_restriction_rules()
    rules.append(rule)
    settings_obj.restriction_rules = rules
    cleaned = settings_obj.clean_restriction_rules()
    if len(cleaned) > len(rules) - 1:  # правило не пустое → сохранилось
        settings_obj.restriction_rules = cleaned
        settings_obj.save(update_fields=["restriction_rules", "updated_at"])
        messages.success(request, _("Sales rule added."))
    else:
        messages.error(request, _("Please fill in at least one restriction."))


def restriction_delete(request) -> None:
    """G12: удалить правило по индексу"""
    settings_obj = StaySettings.load()
    rules = settings_obj.clean_restriction_rules()
    idx = _int(request.POST.get("index", "-1"), -1, 0, len(rules) - 1)
    if 0 <= idx < len(rules):
        rules.pop(idx)
        settings_obj.restriction_rules = rules
        settings_obj.save(update_fields=["restriction_rules", "updated_at"])
        messages.success(request, _("Settings saved."))


def occupancy_add(request) -> None:
    """PMS-D: правило «занятость ≥ X % → ±Y %»"""
    settings_obj = StaySettings.load()
    rules = settings_obj.clean_occupancy_rules()
    rules.append(
        {
            "occupancy": _int(request.POST.get("occupancy", "0"), 0, 0, 100),
            "percent": _int(request.POST.get("percent", "0"), 0, -50, 50),
        }
    )
    settings_obj.occupancy_rules = rules
    cleaned = settings_obj.clean_occupancy_rules()
    if len(cleaned) > len(rules) - 1:  # правило валидное → сохранилось
        settings_obj.occupancy_rules = cleaned
        settings_obj.save(update_fields=["occupancy_rules", "updated_at"])
        messages.success(request, _("Settings saved."))
    else:
        messages.error(request, _("Please fill in at least one restriction."))


def occupancy_delete(request) -> None:
    """PMS-D: удалить правило по индексу"""
    settings_obj = StaySettings.load()
    rules = settings_obj.clean_occupancy_rules()
    idx = _int(request.POST.get("index", "-1"), -1, 0, len(rules) - 1)
    if 0 <= idx < len(rules):
        rules.pop(idx)
        settings_obj.occupancy_rules = rules
        settings_obj.save(update_fields=["occupancy_rules", "updated_at"])
        messages.success(request, _("Settings saved."))


def gap_deal(request) -> None:
    """Lücken-Deal: скидка на короткие промежутки"""
    settings_obj = StaySettings.load()
    enabled = bool(request.POST.get("enabled"))
    settings_obj.gap_max_nights = (
        _int(request.POST.get("gap_max_nights", "3"), 3, 1, 14) if enabled else 0
    )
    settings_obj.gap_discount_percent = _int(
        request.POST.get("gap_discount_percent", "25"), 25, 1, 70
    )
    settings_obj.save(update_fields=["gap_max_nights", "gap_discount_percent", "updated_at"])
    messages.success(request, _("Settings saved."))


HANDLERS = {
    "rateplan": rateplan,
    "rateplan_units": rateplan_units,
    "rateplan_toggle": rateplan_toggle,
    "rateplan_delete": rateplan_delete,
    "autodiscount_add": autodiscount_add,
    "autodiscount_delete": autodiscount_delete,
    "occupancy_add": occupancy_add,
    "occupancy_delete": occupancy_delete,
    "gap_deal": gap_deal,
    "booking_window": booking_window,
    "restriction_add": restriction_add,
    "restriction_delete": restriction_delete,
    "kurtaxe": kurtaxe,
    "house_rules": house_rules,
    "stay_hours": stay_hours,
    "card_amenities": card_amenities,
}
ACTIONS = frozenset(HANDLERS)

# Куда вернуть после сохранения (url_name, query). Пока экраны D4.1–D4.4 не готовы —
# прежний адрес: вкладка «Einstellungen» списка номеров и её под-вкладка.
HOME: dict[str, tuple[str, str]] = {
    "rateplan": ("stays:rate-plans", ""),  # D4.1: свой экран
    "rateplan_units": ("stays:rate-plans", ""),  # D4.1: свой экран
    "rateplan_toggle": ("stays:rate-plans", ""),  # D4.1: свой экран
    "rateplan_delete": ("stays:rate-plans", ""),  # D4.1: свой экран
    "autodiscount_add": ("stays:price-rules", "tab=rabatte"),  # D4.2
    "autodiscount_delete": ("stays:price-rules", "tab=rabatte"),  # D4.2
    "occupancy_add": ("stays:price-rules", "tab=dynamik"),  # D4.2
    "occupancy_delete": ("stays:price-rules", "tab=dynamik"),  # D4.2
    "gap_deal": ("stays:price-rules", "tab=luecken"),  # D4.2
    "booking_window": ("stays:price-rules", "tab=regeln"),  # D4.2
    "restriction_add": ("stays:price-rules", "tab=regeln"),  # D4.2
    "restriction_delete": ("stays:price-rules", "tab=regeln"),  # D4.2
    "kurtaxe": ("stays:stay-settings", ""),  # D4.3
    "house_rules": ("stays:stay-settings", ""),  # D6.8
    "stay_hours": ("stays:stay-settings", ""),  # D4.3
    # HF-2: живёт рядом с прочей «подачей» номеров
    "card_amenities": ("stays:stay-settings", ""),  # D4.3
}


def home_url(action: str) -> str:
    """Адрес возврата после сохранения настроечного действия."""
    url_name, query = HOME[action]
    url = reverse(url_name)
    return f"{url}?{query}" if query else url


def handle(request, action: str) -> bool:
    """Выполнить настроечное действие; False — действие не настроечное."""
    handler = HANDLERS.get(action)
    if handler is None:
        return False
    handler(request)
    return True


# --- UX-D D4.1: тариф — строгий разбор формы (новый экран «Tarife») ----------------
#
# Старое действие ``rateplan`` списка номеров (выше) остаётся прежним: кривой
# процент или срок там молча 0, сумма — отказ (FB-34.90.0). Экран «Tarife» разбирает форму
# строго: ошибка у поля, введённое сохраняется, тариф не меняется.

RATE_PLAN_TEXT_FIELDS = ("name", "description")
MAX_SURCHARGE_CENTS = 100_000  # 1 000 € за ночь — потолок надбавки


_INT_RE = re.compile(r"-?[0-9]{1,4}")


def _strict_int(raw, lo, hi):
    """Целое ASCII-цифрами («1_0», «٣» и пр. — ошибка), в диапазоне; пусто → 0."""
    raw = (raw or "").strip().replace("−", "-")  # типографский минус из копипаста
    if not raw:
        return 0
    if not _INT_RE.fullmatch(raw):
        return None
    value = int(raw)
    return value if lo <= value <= hi else None


def parse_rate_plan(post) -> tuple[dict, dict]:
    """Поля формы тарифа → (значения модели, ошибки {поле формы: текст}).

    Охват (`rate_scope`) не входит: его разбирает ``_rateplan_scope`` (None —
    поля нет, не трогать)."""
    errors: dict[str, str] = {}
    values: dict = {}
    name = (post.get("name") or "").strip()
    if not name:
        errors["name"] = _("Please enter a rate plan name.")
    values["name"] = name[:120]
    values["description"] = (post.get("description") or "").strip()[:300]
    ints = {
        "percent_adjust": (-90, 200),
        "free_cancel_days": (0, 365),
        "prepayment_percent": (0, 100),
        "sort_order": (0, 999),
    }
    for field, (lo, hi) in ints.items():
        value = _strict_int(post.get(field), lo, hi)
        if value is None:
            errors[field] = _("Bitte eine Zahl von %(lo)s bis %(hi)s angeben.") % {
                "lo": lo,
                "hi": hi,
            }
        else:
            values[field] = value
    cents = amount_cents(post.get("surcharge_eur"))
    if cents is None or cents > MAX_SURCHARGE_CENTS:
        errors["surcharge_eur"] = _("Bitte einen Betrag wie 25,00 angeben.")
    else:
        values["surcharge_cents"] = cents
    meal = post.get("meal_plan") or RatePlan.MEAL_NONE
    if meal not in dict(RatePlan.MEALS):
        errors["meal_plan"] = _("Bitte eine Verpflegung wählen.")
    values["meal_plan"] = meal
    cancellation = post.get("cancellation") or RatePlan.CANCEL_FLEXIBLE
    if cancellation not in dict(RatePlan.CANCELLATIONS):
        errors["cancellation"] = _("Bitte eine Stornobedingung wählen.")
    values["cancellation"] = cancellation
    return values, errors


def scope_error(post):
    """Ошибка охвата «nur ausgewählte» без категорий (иначе тариф не продаётся нигде)."""
    scope = _rateplan_scope(post)
    if scope is not None and not scope[0] and not scope[1]:
        return scope, _("Bitte mindestens eine Kategorie wählen.")
    return scope, None


def save_rate_plan(rp: RatePlan | None, values: dict, scope, request) -> RatePlan:
    """Создать/обновить тариф одной транзакцией (поля + охват + переводы)."""
    with transaction.atomic():
        if rp is None:
            rp = RatePlan(**values)
            if scope is not None:
                rp.applies_to_all = scope[0]
            rp.save()
        else:
            for field, value in values.items():
                setattr(rp, field, value)
            fields = [*values, "updated_at"]
            if scope is not None:
                rp.applies_to_all = scope[0]
                fields.append("applies_to_all")
            rp.save(update_fields=fields)
        if scope is not None:
            rp.units.set([] if scope[0] else scope[1])
        i18n = apply_i18n_overlay(
            rp, request.POST, getattr(request, "tenant", None), RATE_PLAN_TEXT_FIELDS
        )
        # ревью D4.1 (F3): переводы режутся как база (maxlength — только в браузере)
        for field, cap in (("name_i18n", 120), ("description_i18n", 300)):
            overlay = getattr(rp, field) or {}
            setattr(rp, field, {k: str(v)[:cap] for k, v in overlay.items()})
        if i18n:
            rp.save(update_fields=[*i18n, "updated_at"])
    return rp
