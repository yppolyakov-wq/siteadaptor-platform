"""KA-12 E6.1: запрос клиента по DSGVO — выгрузка (Art. 15/20) и удаление (Art. 17).

Одна реализация для кабинета владельца, ЛК клиента и CLI `dsgvo_customer`.

Выгрузка обходит ВСЕ модели, ссылающиеся на клиента (`Customer._meta.related_objects`),
плюс копии по e-mail (отзывы, подарочные ваучеры, листы ожидания, лог уведомлений).
Удаление идёт по `ERASURE_POLICY`: у каждой связанной модели — своё правило. Замок
покрытия требует, чтобы новая модель с FK на клиента попала в политику, иначе CI красный.

Что сохраняется по закону — не молча, а с основанием (`KEPT_REASONS`, README выгрузки):
суммы сделок и счета (GoBD/HGB § 257, 10 лет), Meldeschein (§ 30 BMG, 1 год),
подписанный отказ участника (срок исковой давности).
"""

from __future__ import annotations

import datetime
import decimal
import json
import uuid

from django.db import transaction
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

ANONYMIZED_NAME = "—"

# Модели с FK на клиента → правило удаления.
#   anonymize — строка клиента остаётся (на неё ссылаются сделки), PII затирается
#   delete    — удалить строки
#   clear     — затереть перечисленные поля, строку оставить (суммы — по закону)
#   author    — автор поста/комментария: имя «—», ссылка на клиента снимается
#   purge     — документ: удалить запись И зашифрованный файл
#   keep      — оставить без изменений (основание в KEPT_REASONS)
ERASURE_POLICY = {
    "promotions.Reservation": ("clear", ("note",)),
    "loyalty.Voucher": ("keep", "money"),
    "loyalty.LoyaltyCard": ("delete", ()),
    "crm.CustomerNote": ("delete", ()),
    # NT-B5: выбранные темы рассылки — только согласие, без основания хранить.
    "promotions.CustomerNewsletterTopic": ("delete", ()),
    # Адреса на сделке — копии; счёт хранит свой снимок получателя (GoBD).
    "orders.Order": (
        "clear",
        (
            "note",
            "shipping_address",
            "billing_name",
            "billing_address",
            # SHP-2: пункт выдачи — номер Packstation и DHL-PostNummer клиента
            "pickup_point_ref",
            "pickup_point_postnummer",
            # FB-33 M2i-2: ответы на свои вопросы оформления
            "custom_answers",
        ),
    ),
    "orders.Offer": ("clear", ("customer_name", "customer_email", "note")),
    "booking.Pass": ("keep", "money"),
    "booking.Booking": ("clear", ("note", "billing_address")),
    "finance.RevenueEntry": ("keep", "money"),
    "finance.Invoice": ("keep", "invoice"),
    "stays.StayBooking": ("clear", ("note", "billing_address")),
    # SEC-G15: описание заявки — текст клиента (адрес, телефон, детали) — тоже стираем.
    # FB-33 M2i-2: ответы на свои вопросы формы заявки — тоже текст клиента.
    "jobs.Job": (
        "clear",
        ("site_address", "vehicle_plate", "description", "description_i18n", "custom_answers"),
    ),
    # KA-12 A-6: номер и FIN — ПДн; заявки остаются (vehicle_ref → NULL коллектором).
    # Марка/HSN/TSN на заявке не идентифицируют человека без номера — остаются.
    "jobs.Vehicle": ("delete", ()),
    "inbox.Conversation": ("delete", ()),
    "telegram.TelegramLink": ("delete", ()),
    "events.Ticket": ("clear", ("note", "answers")),
    "documents.SecureDocument": ("purge", ()),
    "community.FeedPost": ("author", ()),
    "community.FeedComment": ("author", ()),
}

#: FB-33 D5 (ответ владельца 2026-11-24 «стирать»): письма владельцу о сделке клиента несут
#: имя, контакты, состав и ответы на вопросы. Ключ такого письма — `<префикс>:<pk>:…:owner`
#: или `…:owner:tg` (`notify` / `telegram.notify.send_to_owner`). Метка модели сделки →
#: (префикс ключа, путь к pk от строки сделки): у треда — и сообщения, у билета — платежи
#: рассрочки. Замок `test_owner_mail_keys_registry_covers_code` сверяет реестр с кодом.
OWNER_MAIL_KEYS = {
    "orders.Order": (("order", "pk"),),
    "orders.Offer": (("offer", "pk"),),
    "jobs.Job": (("job", "pk"),),
    "booking.Booking": (("booking", "pk"),),
    "stays.StayBooking": (("stay", "pk"),),
    "events.Ticket": (
        ("ticket", "pk"),
        ("installment", "installment_plan__charges__id"),
        ("installment-plan", "installment_plan__id"),  # FB-33 26b: «нет мандата»
    ),
    "promotions.Reservation": (("resv", "pk"),),
    "inbox.Conversation": (("inbox:conv", "pk"), ("inbox:msg", "messages__id")),
}
#: Письма владельцу с тем же окончанием ключа, но не о сделке клиента.
OWNER_MAIL_EXEMPT = {
    "event": "минимум участников события — числа, без клиента",
    "event-cancel": "сводка отмены события — префиксы кодов билетов и числа, без имён (27j)",
}
OWNER_MAIL_SUFFIXES = (":owner", ":owner:tg")
#: Сделки без FK на клиента — по адресу (как `_email_linked`): метка → (поле адреса, префикс).
OWNER_MAIL_BY_EMAIL = {"orders.Offer": ("customer_email", "offer")}
#: FB-33 D4 (S13-D5-offer): предложение без FK на клиента. Из анонимного треда `send_offer`
#: создаёт его без имени и адреса (ПДн — в note), принятие пишет имя и адрес в заказ; с
#: человеком его связывают `order.customer` и `conversation.customer` (пока тред жив).
#: Старые данные могут нести снимок адреса — совпадение и по нему. Одно правило
#: (`_unlinked_offers`) — для стирания, писем владельцу и выгрузки; поля — правило `clear`
#: предложения в `ERASURE_POLICY`; суммы, позиции, статус и сроки остаются. Предложение
#: с FK на ДРУГУЮ карточку с тем же адресом — её данные: их стирает запрос по ней.
OFFER_BY_EMAIL_STAT = "orders.Offer.by_email"
OFFER_LINKED_STAT = "orders.Offer.linked"
#: Префиксов в одном OR — пачка; клиент с сотнями сделок даёт несколько UPDATE в той же atomic.
OWNER_MAIL_BATCH = 200

# Дочерние строки, которые входят в выгрузку вместе с родителем.
CHILDREN = {
    "orders.Order": ("items",),
    "orders.Offer": ("lines",),
    "jobs.Job": ("lines", "photos", "protocols"),
    "inbox.Conversation": ("messages",),
    "stays.StayBooking": ("registration",),
    "events.Ticket": ("waiver", "participants"),
}

# Поля, которые в выгрузку НЕ идут или идут маской (секреты/служебное).
MASKED = {"doc_number", "signed_ip", "public_token", "token", "path"}
# `author` (E6.4b) — сотрудник, написавший заметку: не данные клиента.
SKIPPED = {
    "stripe_payment_intent",
    "external_ref",
    "author",
    "uploaded_by",
    "created_by",
    "hu_reminder_sent_for",
}

KEPT_REASONS = {
    "money": _(
        "Umsätze bleiben 10 Jahre gespeichert (GoBD, § 147 AO, § 257 HGB); "
        "Kontaktdaten werden entfernt."
    ),
    "invoice": _(
        "Ausgestellte Rechnungen bleiben 10 Jahre unverändert (GoBD, § 147 AO); "
        "der Empfänger auf der Rechnung kann nicht geändert werden."
    ),
    "registration": _(
        "Meldescheine bleiben 1 Jahr gespeichert (§ 30 BMG) und werden dann gelöscht."
    ),
    "waiver": _("Unterschriebene Haftungsverzichte bleiben bis zum Ende der Verjährungsfrist."),
    # KA-12 A-5 ⚖️ (юр-вычитка): Abnahme запускает срок Gewährleistung (§ 634a BGB).
    "abnahme": _(
        "Abnahmeprotokolle (Prüfpunkte und Mängel) und Fotos der ausgeführten Arbeit bleiben "
        "bis zum Ende der Gewährleistungsfrist (§ 634a BGB) gespeichert; Namen und Bemerkungen "
        "werden entfernt."
    ),
}


class ErasureBlocked(Exception):
    """У клиента есть живая сделка — удалять нельзя (Art. 17 (3) b: исполнение договора)."""

    def __init__(self, reasons):
        super().__init__("; ".join(str(r) for r in reasons))
        self.reasons = reasons


def _value(value):
    if isinstance(value, datetime.datetime | datetime.date | datetime.time):
        return value.isoformat()
    if isinstance(value, decimal.Decimal | uuid.UUID):
        return str(value)
    if isinstance(value, bytes):
        return None
    return value


def _is_encrypted(field) -> bool:
    from apps.secrets.fields import EncryptedJSONField, EncryptedTextField

    # Ревью волны 3: ответы анкеты (EncryptedJSONField) — данные САМОГО субъекта,
    # Art. 15/20 требует их выдать; маской остаются секреты (токены, номера документов).
    return isinstance(field, EncryptedTextField) and not isinstance(field, EncryptedJSONField)


def _row(obj) -> dict:
    data = {}
    for field in obj._meta.concrete_fields:
        name = field.name
        if name in SKIPPED:
            continue
        if field.is_relation:
            target = getattr(obj, field.attname, None)
            data[name] = str(target) if target is not None else None
            continue
        raw = getattr(obj, field.attname, None)
        # Шифрованные поля и секреты — маской (ревью E6.1: новое шифрованное поле
        # не должно выгружаться открытым текстом по умолчанию).
        if name in MASKED or _is_encrypted(field):
            data[name] = "***" if raw else ""
            continue
        data[name] = _value(raw)
    return data


def _children(obj, label) -> dict:
    out = {}
    for accessor in CHILDREN.get(label, ()):
        try:
            related = getattr(obj, accessor)
        except Exception:  # noqa: BLE001 — one-to-one без строки
            continue
        if hasattr(related, "all"):
            out[accessor] = [_row(child) for child in related.all()]
        elif related is not None:
            out[accessor] = _row(related)
    return out


def _related_specs():
    from apps.promotions.models import Customer

    for rel in Customer._meta.related_objects:
        yield rel.related_model._meta.label, rel.related_model, rel.field.name


def _email_q(field, email):
    """Совпадение по адресу без учёта регистра и пробелов по краям — с обеих сторон
    (копии пишутся адресом карточки, CLI и формы — обрезанным). Пустой адрес → None:
    он не совпадает ни с чем."""
    from django.db.models import Q
    from django.db.models.functions import Trim
    from django.db.models.lookups import IExact

    stripped = (email or "").strip()
    if not stripped:
        return None
    return Q(IExact(Trim(field), stripped))


def _email_linked(email):
    """Копии по e-mail (без FK). Сопоставление ТОЛЬКО по e-mail, никогда по имени."""
    if _email_q("email", email) is None:
        return {}
    from django.apps import apps as django_apps

    specs = {
        "reviews.Review": "email",
        "catalog.ProductReview": "email",  # SEC-G15: отзыв о товаре (имя, e-mail, текст)
        "catalog.ProductWaitlist": "email",  # SEC-G15: лист ожидания товара
        "loyalty.GiftVoucher": "buyer_email",
        "promotions.WaitlistEntry": "email",
        "events.EventWaitlistEntry": "email",
        "notifications.Notification": "recipient",
    }
    out = {}
    for label, field in specs.items():
        try:
            model = django_apps.get_model(label)
        except LookupError:
            continue
        out[label] = model.objects.filter(_email_q(field, email))
    return out


def has_email_data(email) -> bool:
    """Есть ли за адресом данные без карточки: копии по адресу или предложения без FK."""
    return any(qs.exists() for qs in _email_linked(email).values()) or any(
        _unlinked_offers(email).values()
    )


def email_linked_rows(email, skip=()) -> dict[str, list]:
    """Выгрузка копий по адресу (`_email_linked`) — метка → строки `_row`, пустые не идут."""
    out = {}
    for label, qs in _email_linked(email).items():
        if label in skip:
            continue
        rows = [_row(obj) for obj in qs]
        if rows:
            out[label] = rows
    return out


def unlinked_offer_rows(email, customer=None) -> list[dict]:
    """Выгрузка предложений без FK (`_unlinked_offers`) — тем же `_row`/`_children`."""
    from django.apps import apps as django_apps

    Offer = django_apps.get_model("orders.Offer")  # без импорта apps.orders (взаимная зависимость)

    ids = [pk for pks in _unlinked_offers(email, customer).values() for pk in pks]
    rows = []
    for obj in Offer.objects.filter(pk__in=ids).order_by("created_at"):
        row = _row(obj)
        row.update(_children(obj, "orders.Offer"))
        rows.append(row)
    return rows


def export_customer(customer) -> dict:
    """Все данные клиента в этой схеме (Art. 15/20): машиночитаемый dict."""
    sections = {}
    for label, model, field in _related_specs():
        rows = []
        for obj in model.objects.filter(**{field: customer}):
            row = _row(obj)
            row.update(_children(obj, label))
            rows.append(row)
        if rows:
            sections[label] = rows
    for label, rows in email_linked_rows(customer.email).items():
        sections.setdefault(label, []).extend(rows)
    # FB-33 D4: предложения без FK — те же, что стирает Art. 17 (FK-строк среди них нет)
    offers = unlinked_offer_rows(customer.email, customer)
    if offers:
        sections.setdefault("orders.Offer", []).extend(offers)
    return {
        "exported_at": timezone.now().isoformat(),
        "customer": _row(customer),
        "data": sections,
        "kept": {key: str(text) for key, text in KEPT_REASONS.items()},
    }


def export_json(customer) -> str:
    return json.dumps(export_customer(customer), ensure_ascii=False, indent=2, default=str)


def erasure_blockers(customer, tenant=None) -> list:
    """Почему сейчас удалять нельзя (пусто — можно)."""
    from apps.promotions.models import Customer
    from apps.promotions.tasks import open_deal_q

    blocked = Customer.objects.filter(pk=customer.pk).filter(open_deal_q(tenant)).exists()
    # FB-33 D4 (владелец: «блокировать так же»): открытое предложение без FK, которое
    # `_unlinked_offers` относит к клиенту, держит стирание, как предложение по FK.
    # 27g: такое предложение не видно в карточке клиента — причина называет его сама.
    offers = _offer_blockers(_live_unlinked_offers(customer.email, customer))
    return (list(_BLOCKED) if blocked else []) + offers


def email_erasure_blockers(email) -> list:
    """Блокер для адреса без карточки (CLI): живое предложение без FK по адресу."""
    return _offer_blockers(_live_unlinked_offers(email))


def _live_unlinked_offers(email, customer=None):
    from django.apps import apps as django_apps

    from apps.promotions.tasks import live_offer_q

    ids = [pk for pks in _unlinked_offers(email, customer).values() for pk in pks]
    if not ids:
        return []
    Offer = django_apps.get_model("orders.Offer")
    return list(
        Offer.objects.filter(live_offer_q(), pk__in=ids)
        .prefetch_related("lines")
        .order_by("created_at")
    )


class Blocker(str):
    """Причина блокера (строка — для CLI и `ErasureBlocked`) и, если есть, ссылка в кабинет.

    FB-33 27g: ссылку экран DSGVO показывает только сотруднику с правом на её экран."""

    url = ""
    view_name = ""

    def __new__(cls, text, url="", view_name=""):
        obj = super().__new__(cls, text)
        obj.url, obj.view_name = url, view_name
        return obj


def _offer_blockers(offers) -> list:
    """FB-33 27g (ответ владельца 5 — A): у предложения нет номера и страницы кабинета —
    причина называет дату и сумму, ведёт в переписку (тред жив), а без срока — подсказка.
    Публичный `token` (ссылка клиента) в причину не идёт никогда."""
    from django.urls import NoReverseMatch, reverse
    from django.utils import formats
    from django.utils.translation import gettext

    from apps.core.form_fields import format_money

    out = []
    for offer in offers:
        text = gettext(
            "Offenes Angebot vom %(date)s über %(amount)s ohne Kundenkarte — bitte zuerst "
            "zurückziehen oder abschließen."
        ) % {
            "date": formats.date_format(timezone.localtime(offer.created_at), "SHORT_DATE_FORMAT"),
            "amount": f"{format_money(offer.total)} {offer.currency}",
        }
        if offer.valid_until is None:
            text += " " + gettext(
                "Das Angebot hat kein Ablaufdatum — bitte im Gespräch zurückziehen."
            )
        url = ""
        if offer.conversation_id:
            try:
                url = reverse("inbox:thread", args=[offer.conversation_id])
            except NoReverseMatch:  # маршрут переименован — причина без ссылки (замок 27g ловит)
                url = ""
        out.append(Blocker(text, url=url, view_name="inbox:thread" if url else ""))
    return out


_BLOCKED = [
    _(
        "Der Kunde hat noch eine offene Bestellung, Buchung, ein offenes Angebot oder "
        "eine unbezahlte Rechnung. Bitte zuerst abschließen oder stornieren."
    )
]


def _anonymize_customer(customer):
    customer.name = ANONYMIZED_NAME
    customer.email = ""
    customer.phone = ""
    customer.note = ""
    customer.tags = []
    customer.birthday = None
    customer.marketing_opt_in = False
    customer.save(
        update_fields=[
            "name",
            "email",
            "phone",
            "note",
            "tags",
            "birthday",
            "marketing_opt_in",
            "updated_at",
        ]
    )


def _clear_value(field):
    if field.null:
        return None
    from apps.secrets.fields import EncryptedJSONField

    if field.get_internal_type() == "JSONField" or isinstance(field, EncryptedJSONField):
        return field.default() if callable(field.default) else {}
    return ""


def erase_customer(customer, tenant=None) -> dict:
    """Art. 17: стереть персональные данные клиента по политике. Всё или ничего.

    → статистика (только числа — без персональных данных)."""
    from apps.promotions.models import Customer

    stats: dict[str, int] = {}
    documents = []
    chats: list[str] = []
    with transaction.atomic():
        customer = Customer.objects.select_for_update().get(pk=customer.pk)
        # Проверка ПОСЛЕ блокировки: сделка, открытая между проверкой и удалением,
        # не теряет заметку и адрес (ревью E6.1).
        blockers = erasure_blockers(customer, tenant)
        if blockers:
            raise ErasureBlocked(blockers)
        email = customer.email
        # FB-33 D4: предложения без FK — ДО стирания (связь через тред уходит с тредом)
        offers = _unlinked_offers(email, customer)
        # письма клиенту о предложениях карточки — по ключу (снимок адреса бывает старым)
        own_offers = {"own": list(customer.offers.values_list("pk", flat=True))}
        # FB-33 D5: ключи писем владельцу — ДО стирания (тред удаляется с сообщениями)
        owner_prefixes = _owner_mail_prefixes(customer, offers)
        for label, model, field in _related_specs():
            action, arg = ERASURE_POLICY[label]
            qs = model.objects.filter(**{field: customer})
            if action == "delete":
                if label == "telegram.TelegramLink":
                    chats = [c for c in qs.values_list("chat_id", flat=True) if c]
                count, _detail = qs.delete()
            elif action == "clear":
                fields = {name: _clear_value(model._meta.get_field(name)) for name in arg}
                count = qs.update(**fields)
            elif action == "author":
                count = qs.update(author_name=ANONYMIZED_NAME, author_customer=None)
            elif action == "purge":
                documents = list(qs)
                count = len(documents)
            else:
                count = 0
            stats[label] = count
        # FB-34.14: надпись на торте — имя и повод праздника; висит на позиции, не на заказе
        from django.apps import apps as django_apps

        # без импорта apps.orders (взаимная зависимость)
        OrderItem = django_apps.get_model("orders.OrderItem")
        texts = OrderItem.objects.filter(order__customer=customer).exclude(inscription="")
        stats["orders.OrderItem"] = texts.update(inscription="")
        # KA-12 T-5: участники группы висят на билете, не на клиенте — имена и
        # анкету (вкл. здоровье) удаляем вместе с ответами билета.
        from apps.events.models import TicketParticipant

        stats["events.TicketParticipant"], _detail = TicketParticipant.objects.filter(
            ticket__customer=customer
        ).delete()
        # KA-12 A-5: фото клиента к заявке удаляем (файлы — после фиксации); акты и
        # фото мастера остаются как доказательство Abnahme, имена/заметки — стираем.
        from apps.jobs.models import JobPhoto, JobProtocol

        customer_photos = list(
            JobPhoto.objects.filter(job__customer=customer, kind=JobPhoto.KIND_CUSTOMER)
        )
        files = [p.image.name for p in customer_photos if p.image]
        stats["jobs.JobPhoto"], _detail = JobPhoto.objects.filter(
            pk__in=[p.pk for p in customer_photos]
        ).delete()
        stats["jobs.JobProtocol"] = JobProtocol.objects.filter(job__customer=customer).update(
            signed_name="", confirmed_name="", notes=""
        )
        if files:
            transaction.on_commit(lambda: _delete_files(files))
        stats.update(_erase_email_linked(email, chats, offers))
        stats["notifications.offer"] += _erase_offer_customer_mails(own_offers)
        stats["notifications.owner"] = _erase_owner_mails(owner_prefixes)
        _anonymize_customer(customer)
        if documents:
            from apps.documents import services as document_services

            # Файл удаляется после фиксации: потерянный файл лучше потерянной записи.
            transaction.on_commit(lambda: _purge_documents(document_services, documents))
    return stats


def _owner_mail_prefixes(customer, offers) -> list[str]:
    """Префиксы ключей писем владельцу о сделках клиента (`OWNER_MAIL_KEYS`; предложения
    без FK — `offers` из `_unlinked_offers`, то же правило, что у их стирания):
    `"<префикс>:<pk>:"` — завершающий `:` не даёт совпасть иному pk с тем же началом.
    pk — через `_related_specs()`, без импорта моделей сделок."""
    prefixes = []
    for label, model, field in _related_specs():
        for prefix, path in OWNER_MAIL_KEYS.get(label, ()):
            ids = model.objects.filter(**{field: customer}).values_list(path, flat=True)
            prefixes.extend(f"{prefix}:{pk}:" for pk in ids if pk is not None)
    prefixes.extend(_offer_mail_prefixes(offers))
    return sorted(set(prefixes))


def _offer_mail_prefixes(offers) -> list[str]:
    _email_field, prefix = OWNER_MAIL_BY_EMAIL["orders.Offer"]
    return [f"{prefix}:{pk}:" for pks in offers.values() for pk in pks]


def _erase_owner_mails(prefixes) -> int:
    """Стереть тему и содержимое писем владельцу по префиксам — пачками по
    `OWNER_MAIL_BATCH`; ошибка доставки (адрес, фрагмент текста) — тоже; адрес владельца
    остаётся (не данные клиента)."""
    from django.db.models import Q

    from apps.notifications.models import Notification

    ends = Q()
    for suffix in OWNER_MAIL_SUFFIXES:
        ends |= Q(dedupe_key__endswith=suffix)
    count = 0
    for start in range(0, len(prefixes), OWNER_MAIL_BATCH):
        starts = Q()
        for prefix in prefixes[start : start + OWNER_MAIL_BATCH]:
            starts |= Q(dedupe_key__startswith=prefix)
        count += Notification.objects.filter(starts & ends).update(
            subject="", payload={}, last_error=""
        )
    return count


def _delete_files(names):
    """Файлы фото клиента — по одному: сбой хранилища на одном не держит остальные."""
    import logging

    from django.core.files.storage import default_storage

    for name in names:
        try:
            default_storage.delete(name)
        except Exception:  # noqa: BLE001 — запись уже удалена, файл осиротел
            logging.getLogger(__name__).exception("dsgvo: photo delete failed")


def _purge_documents(document_services, documents):
    """Файлы удаляются по одному: сбой хранилища на одном не оставляет остальные."""
    import logging

    for document in documents:
        try:
            document_services.purge(document)
        except Exception:  # noqa: BLE001 — строка останется, её уберёт retention
            logging.getLogger(__name__).exception("dsgvo: purge failed for %s", document.pk)


def _unlinked_offers(email, customer=None) -> dict[str, list]:
    """Предложения без FK на клиента, принадлежащие ему: метка счётчика → pk.

    По адресу (снимок старых данных; пустой адрес не совпадает ни с чем — иначе стёрлись
    бы все предложения без адреса) и, для карточки, по связи: заказ принятого предложения
    или тред. Предложения с FK (своей или чужой карточки) сюда не входят никогда."""
    from django.apps import apps as django_apps
    from django.db.models import Q

    Offer = django_apps.get_model("orders.Offer")  # без импорта apps.orders (взаимная зависимость)

    unlinked = Offer.objects.filter(customer__isnull=True)
    out = {}
    by_email = []
    email_field, _prefix = OWNER_MAIL_BY_EMAIL["orders.Offer"]
    match = _email_q(email_field, email)
    if match is not None:
        by_email = list(unlinked.filter(match).values_list("pk", flat=True))
        out[OFFER_BY_EMAIL_STAT] = by_email
    if customer is not None and customer.pk:
        linked = Q(order__customer=customer) | Q(conversation__customer=customer)
        out[OFFER_LINKED_STAT] = list(
            unlinked.filter(linked).exclude(pk__in=by_email).values_list("pk", flat=True)
        )
    return out


def _erase_offers(offers) -> dict:
    """Затереть поля правила `clear` предложения (`ERASURE_POLICY`) у `offers`."""
    from django.apps import apps as django_apps

    Offer = django_apps.get_model("orders.Offer")  # без импорта apps.orders (взаимная зависимость)

    _action, names = ERASURE_POLICY["orders.Offer"]
    fields = {name: _clear_value(Offer._meta.get_field(name)) for name in names}
    return {
        label: Offer.objects.filter(pk__in=pks).update(**fields) if pks else 0
        for label, pks in offers.items()
    }


def _erase_offer_customer_mails(offers) -> int:
    """Письма КЛИЕНТУ о стёртых предложениях (`offer:<pk>:…`, не владельцу) — по ключу, а не
    по адресу: снимок адреса в предложении бывает старым. Адресат, тема, данные, ошибка."""
    from django.db.models import Q

    from apps.notifications.models import Notification

    prefixes = _offer_mail_prefixes(offers)
    owner = Q()
    for suffix in OWNER_MAIL_SUFFIXES:
        owner |= Q(dedupe_key__endswith=suffix)
    count = 0
    for start in range(0, len(prefixes), OWNER_MAIL_BATCH):
        starts = Q()
        for prefix in prefixes[start : start + OWNER_MAIL_BATCH]:
            starts |= Q(dedupe_key__startswith=prefix)
        count += (
            Notification.objects.filter(starts)
            .exclude(owner)
            .update(recipient="", subject="", payload={}, last_error="")
        )
    return count


def _erase_email_linked(email, chats, offers=None) -> dict:
    """Копии по адресу. `offers` — предложения без FK, найденные `erase_customer` до
    стирания треда; без них (CLI по адресу без карточки) — по адресу, вместе с письмами
    владельцу о них."""
    stats = {}
    linked = _email_linked(email)
    for label, qs in linked.items():
        if label == "reviews.Review":
            stats[label] = qs.update(author_name=ANONYMIZED_NAME, email="")
        elif label == "loyalty.GiftVoucher":
            stats[label] = qs.update(buyer_name=ANONYMIZED_NAME, buyer_email="", recipient_name="")
        elif label == "notifications.Notification":
            # В теме/данных/ошибке письма тоже имя, текст заказа, адрес.
            stats[label] = qs.update(recipient="", subject="", payload={}, last_error="")
        else:
            stats[label], _detail = qs.delete()
    if offers is None:
        offers = _unlinked_offers(email)
        stats["notifications.owner"] = _erase_owner_mails(_offer_mail_prefixes(offers))
    stats.update(_erase_offers(offers))
    stats["notifications.offer"] = _erase_offer_customer_mails(offers)
    if chats:
        from apps.notifications.models import Notification

        stats["notifications.chat"] = Notification.objects.filter(recipient__in=chats).update(
            recipient="", subject="", payload={}, last_error=""
        )
    return stats
