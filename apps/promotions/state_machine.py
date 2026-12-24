"""Машины состояний для Promotion и Reservation.

Спецификация: docs/references/patterns/state-machine.md. База — apps.core.fsm.
Каждый переход пишет audit-событие (через StateMachine._audit).
"""

from django.db.models import F

from apps.core.fsm import StateMachine, Transition


class PromotionSM(StateMachine):
    transitions = [
        Transition("draft", "scheduled", "promotion.scheduled"),
        # прямая активация черновика без расписания — для ручного запуска
        Transition("draft", "active", "promotion.activated"),
        Transition("draft", "archived", "promotion.archived"),
        Transition("scheduled", "active", "promotion.activated"),
        Transition("scheduled", "archived", "promotion.archived"),
        Transition("active", "paused", "promotion.paused"),
        Transition("paused", "active", "promotion.activated"),
        Transition("active", "ended", "promotion.ended"),
        Transition("paused", "ended", "promotion.ended"),
    ]

    def on_transition(self, instance, t, **kw):
        # SF-7 (§11 PAngV): момент снижения цены = реальный старт. Черновик без
        # расписания получает `starts_at` при активации — иначе окно 30-дневного
        # минимума считалось бы от `created_at` и не видело бы повышения цены
        # между созданием черновика и запуском (ревью 2026-10-16, H1).
        if t.dst == "active" and t.src == "draft" and instance.starts_at is None:
            from django.utils import timezone

            instance.starts_at = timezone.now()
            instance.save(update_fields=["starts_at"])
        # Авто-публикация в локальный агрегатор: active → upsert листинга,
        # ended/paused/archived → удаление. Через очередь; схема — из текущего
        # соединения (акция живёт в TENANT-схеме). Сам upsert/remove решает задача.
        if t.dst in ("active", "ended", "paused", "archived"):
            from django.db import connection, transaction

            from apps.aggregator.tasks import sync_aggregator_listing

            # SEC-D4b: после коммита — переход идёт в транзакции apply(), и задача,
            # взятая воркером раньше коммита, прочла бы старый статус.
            kwargs = {
                "dedupe_key": f"agg:{instance.id}:{t.dst}",
                "tenant_schema": connection.schema_name,
                "promotion_id": str(instance.id),
            }
            # 33b1: robust — акция уже записана, отказ брокера не должен стать ошибкой 500 и
            # отменить остальные колбэки (каналы ниже).
            transaction.on_commit(lambda: sync_aggregator_listing.delay(**kwargs), robust=True)

            # Каналы публикации (S4.3): active → publish, ended/paused/archived → remove.
            from apps.publishing.services import on_promotion_transition

            on_promotion_transition(instance, t.dst)


class ReservationSM(StateMachine):
    kind = "reservation"
    transitions = [
        Transition("pending", "confirmed", "reservation.confirmed"),
        Transition("pending", "cancelled", "reservation.cancelled"),
        Transition("pending", "expired", "reservation.expired"),
        Transition("confirmed", "fulfilled", "reservation.fulfilled"),
        Transition("confirmed", "cancelled", "reservation.cancelled"),
        Transition("confirmed", "expired", "reservation.expired"),
    ]

    def on_transition(self, instance, t, **kw):
        # W7c (аудит 2026-08-05): таймстемпы статуса — в FSM. Сервисы confirm/
        # fulfill/cancel ставят их ДО apply (тогда тут no-op), но доска зовёт
        # apply() напрямую — и брони теряли confirmed_at/fulfilled_at/cancelled_at.
        ts_field = {
            "confirmed": "confirmed_at",
            "fulfilled": "fulfilled_at",
            "cancelled": "cancelled_at",
        }.get(t.dst)
        if ts_field and getattr(instance, ts_field, "") is None:
            from django.utils import timezone

            setattr(instance, ts_field, timezone.now())
            instance.save(update_fields=[ts_field])

        # KA-12 E6.6 (Р-2): подтверждённый владельцем резерв держится полный срок
        # (неподтверждённый — коротко, см. services._reserve_locked).
        if t.dst == "confirmed":
            from .services import full_hold_until

            full = full_hold_until(instance.promotion, instance.created_at)
            if instance.expires_at is None or instance.expires_at < full:
                instance.expires_at = full
                instance.save(update_fields=["expires_at"])

        # Возврат остатка при отмене/истечении — в той же транзакции, что и смена
        # статуса (см. anti-oversell.md::cancel). Только у акций с лимитом.
        if t.dst in ("cancelled", "expired"):
            from .models import Promotion

            Promotion.objects.filter(
                id=instance.promotion_id, available_quantity__isnull=False
            ).update(available_quantity=F("available_quantity") + instance.quantity)
            from apps.aggregator.stock_sync import touch_promotion

            touch_promotion(instance.promotion_id)  # T-8.26 п.3
            # T-8.23f: и удержанный остаток товара (если учёт склада включён).
            from .services import release_product_stock

            release_product_stock(instance)

            # Лист ожидания: место освободилось → одно письмо на запись (S6.4).
            from .services import notify_waitlist_available

            promo = Promotion.objects.filter(id=instance.promotion_id).first()
            if promo is not None:
                notify_waitlist_available(promo)

        # email-уведомление клиенту (ставится в очередь после коммита)
        if t.dst in ("confirmed", "cancelled", "expired"):
            from .notifications import enqueue_reservation_email

            enqueue_reservation_email(instance, t.dst)

        # Выдана → запись в журнал выручки (Track D / D4a): цена акции × количество.
        # Без цены (акция-анонс) выручку не угадываем — запись не создаём.
        if t.dst == "fulfilled":
            from apps.finance.services import record_revenue

            price = instance.promotion.new_price
            if price:
                record_revenue(
                    source="reservation",
                    source_ref=str(instance.id),
                    amount=price * instance.quantity,
                    currency=instance.promotion.currency,
                    customer=instance.customer,
                    note=instance.reference_code,
                )
