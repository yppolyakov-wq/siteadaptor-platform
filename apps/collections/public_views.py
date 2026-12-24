"""M4-B Lookbook: публичная страница образа `/lookbook/<slug>/`.

Подборка товаров с фото («Herbst-Looks») получает свою страницу: галерея образа
+ грид товаров, из которых он собран. Без фото подборка остаётся обычным
фасет-чипом каталога — страницы у неё нет (404), чтобы в выдачу/меню не попадали
пустые «луки».
"""

from django.http import Http404
from django.shortcuts import render
from django.utils.translation import get_language

from apps.catalog.models import Product
from apps.core import page_settings
from apps.tenants import siteconfig

from . import scene
from .models import Collection


def _cover_composition(request, surface: str) -> dict:
    """STU-18d: композиция листинга без под-сущностей — только «С обложкой».

    Под-сущностей (подборок, тем, направлений) у страницы нет, поэтому из реестра
    доступна одна композиция; без фото сайта она честно проваливается в обычную
    сетку (гейт `NEEDS_PHOTO`).
    """
    from apps.core import listing_composition

    tenant = request.tenant
    cfg = page_settings.raw_config(request)
    return listing_composition.context(
        cfg,
        surface,
        hero=lambda: listing_composition.hero_from_tenant(tenant, cfg),
    )


def lookbook(request, slug):
    collection = Collection.objects.filter(slug=slug, is_active=True).first()
    if collection is None or not collection.images:
        raise Http404
    products = list(
        Product.objects.filter(is_active=True, collections=collection).order_by("name")[:60]
    )
    # FB-34 D5: у фото есть точки — вместо первого кадра галереи стоит образ с товарами
    looked = None
    if (scene.photo_of(collection) or {}).get("points"):
        from apps.promotions.price_layer import attach_promos

        attach_promos(products)
        looked = scene.build(collection.slug, products)
        if looked:  # ниже — только остальные товары: дважды один товар не показываем
            shown = {r["p"].pk for r in looked["rows"]}
            products = [p for p in products if p.pk not in shown]
    locale = get_language()
    return render(
        request,
        "storefront/lookbook.html",
        {
            "collection": collection,
            "collection_name": collection.name_localized(locale),
            "collection_description": collection.description_localized(locale),
            "products": products,
            "scene": looked,
            # LAY-3a-2: раскладка сетки товаров образа (пусто → прежние классы).
            **siteconfig.page_layout_ctx(
                siteconfig.normalize(page_settings.raw_config(request)),
                "lookbook_layout",
                "lookbook",
            ),
            **_cover_composition(request, "lookbook"),
        },
    )
