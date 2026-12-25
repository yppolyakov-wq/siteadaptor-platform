from django.apps import AppConfig


class AggregatorConfig(AppConfig):
    name = "apps.aggregator"
    label = "aggregator"
    default_auto_field = "django.db.models.BigAutoField"

    def ready(self):
        # D2b-2: регистрация задачи ИИ-модерации (Celery-воркер должен её знать).
        # Сброс кэша резолвера host→портал при изменении AggregatorPortal.
        from django.db.models.signals import post_delete, post_save, pre_delete

        from . import (  # noqa: F401 — T-8.34d: и расширение запроса
            ai_expand,
            ai_moderation,
            ai_search,
        )
        from .middleware import clear_portal_cache
        from .models import AggregatorPortal

        post_save.connect(
            clear_portal_cache, sender=AggregatorPortal, dispatch_uid="agg_portal_cache_save"
        )
        post_delete.connect(
            clear_portal_cache, sender=AggregatorPortal, dispatch_uid="agg_portal_cache_delete"
        )

        # 34c2: связи с бизнесом у листинга нет — с удалением бизнеса его убирает сигнал.
        from apps.tenants.models import Tenant

        from .visibility import forget_deleted_business

        pre_delete.connect(
            forget_deleted_business, sender=Tenant, dispatch_uid="agg_forget_deleted_business"
        )

        # Ресинк листинга при правке активной акции (фото/цены/тексты) — SM-хук
        # покрывает только смену статуса.
        from apps.promotions.models import Promotion

        from .tasks import resync_on_promotion_save

        post_save.connect(
            resync_on_promotion_save, sender=Promotion, dispatch_uid="agg_resync_promo_save"
        )

        # A5/A6: листинги по датам (размещение/события). StayUnit без FSM —
        # синкаем по save/delete; Event — по save + EventSM-хуку (state_machine).
        from apps.events.models import Event
        from apps.stays.models import StayUnit

        from .tasks import resync_on_event_save, resync_on_stay_delete, resync_on_stay_save

        post_save.connect(resync_on_stay_save, sender=StayUnit, dispatch_uid="agg_resync_stay_save")
        post_delete.connect(
            resync_on_stay_delete, sender=StayUnit, dispatch_uid="agg_resync_stay_delete"
        )
        post_save.connect(resync_on_event_save, sender=Event, dispatch_uid="agg_resync_event_save")

        # 2026-11-09: честная «ab … / Nacht» номера зависит от сезонов, тарифов, цен по
        # дням, броней и блокировок — их правка пересчитывает номера схемы (окно 30 с).
        from apps.promotions.models import Promotion
        from apps.stays.models import (
            NightRate,
            RatePlan,
            SeasonRate,
            StayBooking,
            StaySettings,
            UnitBlock,
        )

        from .stay_reprice import on_change as stay_price_changed
        from .stay_reprice import on_promotion_change

        post_save.connect(
            on_promotion_change, sender=Promotion, dispatch_uid="agg_stay_reprice_promo_save"
        )
        post_delete.connect(
            on_promotion_change, sender=Promotion, dispatch_uid="agg_stay_reprice_promo_delete"
        )
        # StaySettings (окно бронирования, правила продаж, авто-скидки) — на все номера
        for model in (SeasonRate, RatePlan, NightRate, StayBooking, UnitBlock, StaySettings):
            uid = f"agg_stay_reprice_{model.__name__.lower()}"
            post_save.connect(stay_price_changed, sender=model, dispatch_uid=f"{uid}_save")
            post_delete.connect(stay_price_changed, sender=model, dispatch_uid=f"{uid}_delete")

        # MEN-5: наборы меню (Combo) — правка самого набора И его состава
        # (группы/опции правятся гранулярно → пересинк родителя, dedupe по id).
        from apps.catalog.models import Combo, ComboGroup, ComboOption

        from .tasks import resync_on_combo_part_save, resync_on_combo_save

        post_save.connect(resync_on_combo_save, sender=Combo, dispatch_uid="agg_resync_combo_save")
        post_delete.connect(
            resync_on_combo_save, sender=Combo, dispatch_uid="agg_resync_combo_delete"
        )
        for model, uid in ((ComboGroup, "group"), (ComboOption, "option")):
            post_save.connect(
                resync_on_combo_part_save, sender=model, dispatch_uid=f"agg_resync_combo_{uid}_save"
            )
            post_delete.connect(
                resync_on_combo_part_save, sender=model, dispatch_uid=f"agg_resync_combo_{uid}_del"
            )

        # T-8.11: товары/варианты/услуги → листинги каталога города.
        from apps.booking.models import Service
        from apps.catalog.models import Category, Product, ProductVariant

        from .tasks import (
            resync_on_category_save,
            resync_on_product_save,
            resync_on_service_save,
            resync_on_variant_save,
        )

        post_save.connect(
            resync_on_category_save, sender=Category, dispatch_uid="agg_resync_category_save"
        )
        post_delete.connect(
            resync_on_category_save, sender=Category, dispatch_uid="agg_resync_category_delete"
        )

        post_save.connect(
            resync_on_product_save, sender=Product, dispatch_uid="agg_resync_product_save"
        )
        post_delete.connect(
            resync_on_product_save, sender=Product, dispatch_uid="agg_resync_product_delete"
        )
        post_save.connect(
            resync_on_variant_save, sender=ProductVariant, dispatch_uid="agg_resync_variant_save"
        )
        post_delete.connect(
            resync_on_variant_save, sender=ProductVariant, dispatch_uid="agg_resync_variant_delete"
        )
        post_save.connect(
            resync_on_service_save, sender=Service, dispatch_uid="agg_resync_service_save"
        )
        post_delete.connect(
            resync_on_service_save, sender=Service, dispatch_uid="agg_resync_service_delete"
        )

        # T-8.26 п.3: остаток мимо save() (леджер) и места событий (билеты) → снимок.
        from apps.events.models import Ticket
        from apps.inventory.models import StockMovement

        from .stock_sync import resync_on_stock_movement, resync_on_ticket_change

        post_save.connect(
            resync_on_stock_movement, sender=StockMovement, dispatch_uid="agg_resync_stock_movement"
        )
        post_save.connect(
            resync_on_ticket_change, sender=Ticket, dispatch_uid="agg_resync_ticket_save"
        )
        post_delete.connect(
            resync_on_ticket_change, sender=Ticket, dispatch_uid="agg_resync_ticket_delete"
        )
