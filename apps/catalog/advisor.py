"""FB-34, дизайн «Berater»: вопросы и предложения из самих товаров — вид страницы Finder (`/finder/`).

Включает Finder владелец в кабинете (`apps.core.finder.enabled`); свои вопросы владельца сильнее.
Без них вопросы собираются из товаров: раздел, обязательный выбор («Womit kochen Sie?»), подборки,
цена. Ответы живут только в адресе (`?a=frage.antwort,…`), нигде не хранятся. Раздел — жёсткое
условие, остальное — по числу совпадений; причины на карточке — только правда.

Здесь же — строки «Zahlen zum Produkt»: «2 von 5 | Kräftig» — шкала, «Tipp | …» — совет."""

from __future__ import annotations

import re
from decimal import Decimal
from urllib.parse import quote

from django.urls import reverse
from django.utils.formats import number_format
from django.utils.text import slugify
from django.utils.translation import gettext as _

SCALES_MAX = 3
SCALE_TOP = 10
PICKS = 3
REST = 6
ANY = "egal"
#: короче 40 знаков — столько от ответа читает страница Finder
KEY_LEN = 40
PRICE_STEPS = (5, 10, 15, 20, 30, 50, 100, 200, 500, 1000)
PRICE_CHIPS = 3
INSTEAD = 2
#: это количество, а не вкус: «250 g или 500 g» выбирают на странице товара
_AMOUNTS = ("weight", "volume", "length", "pack")
_SCALE = re.compile(r"^(\d{1,2})\s*(?:/|von|of|из|з|із)\s*(\d{1,2})$", re.IGNORECASE)
_TIP = {"tipp", "tip", "совет", "порада", "ipucu", "i̇pucu"}


# --- строки о товаре ---------------------------------------------------------


def parts(text) -> dict:
    """{"plain": [{value, text}], "scales": [{label, value, max, steps}], "tip"}."""
    out = {"plain": [], "scales": [], "tip": "", "tips": 0}
    for line in (text or "").splitlines():
        value, _sep, label = (x.strip() for x in line.partition("|"))
        if not value:
            continue
        found = _SCALE.match(value)
        if found and label:
            n, top = int(found[1]), int(found[2])
            if 1 < top <= SCALE_TOP and 0 <= n <= top:
                steps = [i < n for i in range(top)]
                out["scales"].append({"label": label, "value": n, "max": top, "steps": steps})
                continue
        if label and value.casefold() in _TIP:
            out["tip"] = out["tip"] or label
            out["tips"] += 1
            continue
        out["plain"].append({"value": value, "text": label})
    return out


def of(product) -> dict:
    from apps.core.models import resolve_overlay

    return parts(resolve_overlay(product.facts, product.facts_i18n))


def instead(product) -> list[dict]:
    """«Kräftig: 5 statt 2» — товары того же раздела, у которых шкала заметно выше (у полной —
    ниже). По одному на шкалу, не больше двух."""
    from apps.promotions.price_layer import attach_promos

    from .facets import CatalogFacets
    from .models import Product

    own = {s["label"]: s for s in of(product)["scales"]}
    if not own or not product.category_id:
        return []
    pool = Product.objects.filter(is_active=True, category_id=product.category_id)
    pool = CatalogFacets._only_available(pool.exclude(pk=product.pk).exclude(facts=""))
    rows = [
        (p, {s["label"]: s for s in of(p)["scales"]})
        for p in pool.select_related("category").order_by("-is_featured", "-created_at")[:50]
    ]
    out, taken = [], set()
    for label, scale in own.items():
        up = scale["value"] < scale["max"]
        best = None
        for p, other in rows:
            there = other.get(label)
            if there is None or p.pk in taken or there["max"] != scale["max"]:
                continue
            step = (there["value"] - scale["value"]) * (1 if up else -1)
            if step >= 2 and (best is None or step > best[0]):
                best = (step, p, there["value"])
        if best:
            taken.add(best[1].pk)
            words = {"label": label, "n": best[2], "own": scale["value"]}
            out.append({"product": best[1], "why": _("%(label)s: %(n)s statt %(own)s") % words})
        if len(out) >= INSTEAD:
            break
    attach_promos([row["product"] for row in out])
    return out


# --- полка: что о товарах нужно знать для вопросов ---------------------------


def shelf() -> dict:
    """Товары в продаже — без самих объектов: {order, price, cats, cols, choices, …}.

    Число запросов не зависит от числа товаров."""
    from apps.collections.models import Collection

    from .facets import CatalogFacets, _on_request_q, lowest_paid
    from .models import Category, ModifierOption, Product, VariantOption

    items = CatalogFacets._only_available(Product.objects.filter(is_active=True))
    items = items.exclude(_on_request_q())
    order = list(
        items.order_by("-is_featured", "-created_at").values_list("pk", "category_id").distinct()
    )
    pks = [pk for pk, _c in order]
    goods = Product.objects.filter(pk__in=pks)
    cats = {c.pk: c for c in Category.objects.filter(is_active=True)}

    def line(cat_id):
        seen = []
        while cat_id in cats and cat_id not in seen:
            seen.append(cat_id)
            cat_id = cats[cat_id].parent_id
        return seen

    homes = {pk: line(cat_id) for pk, cat_id in order}
    collections: dict = {}
    for col in Collection.objects.filter(is_active=True).order_by("sort_order", "name"):
        collections[col.pk] = {"slug": col.slug, "label": col.name_localized(), "pks": set()}
    links = Collection.products.through.objects.filter(
        collection_id__in=list(collections), product_id__in=pks
    )
    for col_id, pk in links.values_list("collection_id", "product_id"):
        collections[col_id]["pks"].add(pk)
    choices: dict = {}

    def choice(pk, group, group_label, value, label):
        row = choices.setdefault(group, {"label": group_label, "values": {}})
        row["values"].setdefault(value, {"label": label, "pks": set()})["pks"].add(pk)

    for o in (
        ModifierOption.objects.filter(
            is_active=True,
            group__is_active=True,
            group__min_select__gte=1,
            group__product_id__in=pks,
        )
        .select_related("group")
        .order_by("group__sort_order", "sort_order", "created_at")
    ):
        group = o.group
        choice(
            group.product_id,
            group.name.casefold(),
            group.name_localized,
            o.label.casefold(),
            o.label_localized,
        )
    _variant_choices(pks, choice, VariantOption)
    return {
        "order": pks,
        "price": lowest_paid(goods),
        "cats": cats,
        "homes": homes,
        "slugs": {pk: {cats[c].slug for c in line_} for pk, line_ in homes.items()},
        "collections": [c for c in collections.values() if c["pks"]],
        "choices": choices,
    }


def _variant_choices(pks, choice, model) -> None:
    """Свои оси вариантов («Material», «Geschmack») — тоже выбор; вес и объём — нет."""
    from apps.core.models import resolve_overlay

    from . import option_types

    rows = (
        model.objects.filter(
            variant__product_id__in=pks, variant__is_active=True, option_type__is_active=True
        )
        .exclude(option_type__code__in=_AMOUNTS)
        .select_related("option_type", "value")
        .order_by("option_type__sort_order", "value__sort_order", "value__value")
        .values_list("variant__product_id", "option_type_id", "value_id")
    )
    rows = list(rows)
    if not rows:
        return
    from .models import OptionType, OptionValue

    types = {t.pk: t for t in OptionType.objects.filter(pk__in={r[1] for r in rows})}
    values = {v.pk: v for v in OptionValue.objects.filter(pk__in={r[2] for r in rows})}
    for pk, type_id, value_id in rows:
        kind, value = types[type_id], values[value_id]
        label = resolve_overlay(value.value, value.value_i18n or {})
        choice(
            pk, f"axis:{kind.code}", option_types.type_label(kind), value.value.casefold(), label
        )


# --- вопросы -----------------------------------------------------------------


def _key(text, used=()) -> str:
    """Ключ ответа в адресе; у слов без латиницы — номер, чтобы ключ не пропал."""
    key = slugify(text)[:KEY_LEN]
    return key if key and key not in used else f"{key[: KEY_LEN - 4]}-{len(used) + 1}"


def _chip(key, label, match, **more) -> dict:
    return {"key": key, "label": label, "match": match, **more}


def _sections(ix, pool) -> list[dict]:
    """Верхние разделы с товарами; единственный раздел сам не вопрос — берём его подразделы."""
    count: dict = {}
    for pk in pool:
        for cat_id in ix["homes"][pk]:
            count[cat_id] = count.get(cat_id, 0) + 1
    parent = None
    while True:
        level = [c for c in ix["cats"].values() if c.pk in count]
        level = [c for c in level if (c.parent_id if c.parent_id in ix["cats"] else None) == parent]
        if len(level) != 1:
            break
        parent = level[0].pk
    level.sort(key=lambda c: (c.sort_order, c.slug))
    # раздел из одного товара — не ответ на вопрос «что вы ищете»: там нечего подбирать
    worth = [c for c in level if count[c.pk] > 1]
    level = worth if len(worth) > 1 else level
    return [
        _chip(c.slug[:KEY_LEN], str(c), {"category": c.slug}, category=c, count=count[c.pk])
        for c in level
    ]


def _choice_question(ix, pool) -> dict | None:
    """Выбор, который есть у большинства товаров среза (не меньше двух товаров и ответов)."""
    best = None
    for group, row in ix["choices"].items():
        values = {v: r for v, r in row["values"].items() if r["pks"] & pool}
        covered = set().union(*(r["pks"] & pool for r in values.values())) if values else set()
        if len(values) < 2 or len(covered) < 2:
            continue
        if best is None or len(covered) > best[0]:
            best = (len(covered), group, row["label"], values)
    if best is None:
        return None
    chips: list = []
    for value, row in best[3].items():
        key = _key(value, [c["key"] for c in chips])
        match = {"choice": (best[1], value)}
        chips.append(_chip(key, row["label"], match, count=len(row["pks"] & pool)))
    return {"key": "wahl", "label": best[2], "chips": chips}


def _price_chips(ix, pool) -> list[dict]:
    prices = [ix["price"][pk] for pk in pool if pk in ix["price"]]
    chips, before = [], 0
    for limit in PRICE_STEPS:
        count = sum(1 for p in prices if p <= limit)
        if before < count < len(prices):
            label = _("Bis %(sum)s €") % {"sum": limit}
            chips.append(_chip(str(limit), label, {"price_max": limit}, count=count))
            before = count
    return chips[:PRICE_CHIPS]


def questions(ix, answers, custom=()) -> tuple[list[dict], set]:
    """([вопрос…], товары выбранного раздела). Набор зависит от раздела: про кофеварку чай не
    спрашивают."""
    pool = set(ix["order"])
    if custom:
        for q in custom:
            match = _answered(q, answers)
            if match and match.get("category"):
                pool = {pk for pk in pool if match["category"] in ix["slugs"][pk]} or pool
        return [dict(q) for q in custom], pool
    out = []
    sections = _sections(ix, pool)
    if len(sections) > 1:
        out.append({"key": "art", "label": _("Was suchen Sie?"), "chips": sections})
        match = _answered(out[0], answers)
        if match:
            pool = {pk for pk in pool if match["category"] in ix["slugs"][pk]}
    wahl = _choice_question(ix, pool)
    if wahl:
        out.append(wahl)
    tastes = [
        _chip(
            c["slug"][:KEY_LEN], c["label"], {"collection": c["slug"]}, count=len(c["pks"] & pool)
        )
        for c in ix["collections"]
        if c["pks"] & pool
    ]
    if len(tastes) > 1:
        out.append({"key": "kollektion", "label": _("Was mögen Sie?"), "chips": tastes})
    prices = _price_chips(ix, pool)
    if prices:
        out.append({"key": "preis", "label": _("Was darf es kosten?"), "chips": prices})
    for q in out:
        if q["key"] != "art":
            q["chips"] = [*q["chips"], _chip(ANY, _("Egal"), {})]
    return out, pool


def _answered(question, answers):
    """match выбранного ответа; None — вопрос без (известного) ответа."""
    want = answers.get(question["key"])
    chip = next((c for c in question["chips"] if c["key"] == want), None)
    return None if chip is None else chip.get("match") or {}


def _own(tenant) -> list[dict]:
    from apps.tenants import siteconfig

    cfg = tenant.site_config if isinstance(tenant.site_config, dict) else {}
    return siteconfig.normalize_finder(cfg.get("finder")).get("questions") or []


def active(tenant) -> bool:
    """Finder включён, и продаёт бизнес товары."""
    from apps.core import finder

    return finder.enabled(tenant) and finder.primary_kind(tenant) == "product"


def link(pairs) -> str:
    """Адрес Finder с ответами [(вопрос, ответ)…]."""
    tail = ",".join(f"{k}.{v}" for k, v in pairs)
    return reverse("storefront-finder") + (f"?a={quote(tail, safe=',.')}" if tail else "")


def read_answers(request) -> dict:
    """{вопрос: ответ} из `?a=frage.antwort,…`; остальное отбрасываем."""
    out = {}
    for pair in (request.GET.get("a") or "").split(",")[:20]:
        question, dot, answer = pair.partition(".")
        if dot and question and answer:
            out[question[:KEY_LEN]] = answer[:KEY_LEN]
    return out


# --- предложения -------------------------------------------------------------


def _verdict(ix, pk, label, match, texts) -> tuple[bool, str, Decimal]:
    """(подходит, слова, на сколько дороже) — один ответ покупателя против одного товара."""
    from apps.tenants.templatetags.siteui import cursym

    over, good = Decimal(0), True
    if match.get("choice"):
        group, value = match["choice"]
        good = pk in ix["choices"][group]["values"][value]["pks"]
    if match.get("collection"):
        good = good and any(
            pk in c["pks"] for c in ix["collections"] if c["slug"] == match["collection"]
        )
    if match.get("category"):
        good = good and match["category"] in ix["slugs"][pk]
    if match.get("words"):
        good = good and any(w.casefold() in texts.get(pk, "") for w in match["words"])
    price = ix["price"].get(pk)
    low, high = match.get("price_min"), match.get("price_max")
    if price is not None and low and price < Decimal(str(low)):
        good = False
    if price is not None and high and price > Decimal(str(high)):
        over = price - Decimal(str(high))
        total = f"{number_format(over, 2)} {cursym('EUR')}"
        return False, _("Kostet %(sum)s mehr als gewünscht") % {"sum": total}, over
    return good, label if good else _("Passt nicht zu: %(name)s") % {"name": label}, over


def _texts(custom) -> dict:
    """Имя и описание товаров — только когда свои вопросы владельца ищут по словам."""
    if not any(c.get("match", {}).get("words") for q in custom for c in q["chips"]):
        return {}
    from .models import Product

    rows = Product.objects.filter(is_active=True).values_list("pk", "name", "description")
    return {pk: f"{name} {text}".casefold() for pk, name, text in rows}


def _judge(ix, pk, said, texts) -> dict:
    good, bad, over = [], [], Decimal(0)
    for label, match in said:
        if not match:
            continue
        ok, words, more = _verdict(ix, pk, label, match, texts)
        over += more
        if not ok:
            bad.append(words)
        elif not match.get("category") or len(match) > 1:
            good.append(words)
    return {"good": good, "bad": bad, "over": over}


def _said(asked, answers) -> list[tuple]:
    """[(подпись ответа, match)] по вопросам, на которые уже ответили."""
    out = []
    for q in asked:
        match = _answered(q, answers)
        if match is not None:
            out.append(
                (next(c["label"] for c in q["chips"] if c["key"] == answers[q["key"]]), match)
            )
    return out


def resolve(tenant, answers, ix=None) -> dict | None:
    """Состояние страницы. None — спрашивать не о чем (меньше двух вопросов).

    Вопрос: {question, step, total, said, next}. Предложения: {picks, rest_goods, said, more_url}."""
    ix = ix or shelf()
    custom = _own(tenant)
    asked, pool = questions(ix, answers, custom)
    if not pool or (not custom and len(asked) < 2):
        return None
    known = {q["key"]: answers[q["key"]] for q in asked if _answered(q, answers) is not None}
    pairs = [(q["key"], known[q["key"]]) for q in asked if q["key"] in known]
    said = [
        {"label": label, "url": link([p for p in pairs if p[0] != key])}
        for (key, _v), (label, _m) in zip(pairs, _said(asked, known), strict=True)
    ]
    state = {"said": said, "total": len(asked), "carry": link(pairs).partition("?")[2]}
    for i, q in enumerate(asked):
        if q["key"] in known:
            continue
        chips = [{**c, "url": link([*pairs, (q["key"], c["key"])])} for c in q["chips"]]
        dots = [n <= i for n in range(len(asked))]
        return {**state, "question": {**q, "chips": chips}, "step": i + 1, "dots": dots}
    return {**state, **_suggest(ix, pool, _said(asked, known), _texts(custom))}


def _suggest(ix, pool, said, texts) -> dict:
    from apps.promotions.price_layer import attach_promos
    from apps.reviews import services as review_services

    from .models import Product
    from .prefetch import prefetch_cards

    place = {pk: i for i, pk in enumerate(ix["order"])}
    marks = {pk: _judge(ix, pk, said, texts) for pk in pool}
    ranked = sorted(pool, key=lambda pk: (len(marks[pk]["bad"]), marks[pk]["over"], place[pk]))
    shown = ranked[: PICKS + REST]
    found = Product.objects.filter(pk__in=shown).select_related("category")
    goods = {p.pk: p for p in prefetch_cards(found)}
    attach_promos(list(goods.values()))
    ratings = review_services.bulk_summary("product", shown)
    picks, rest = [], []
    for i, pk in enumerate(shown):
        product = goods.get(pk)
        if product is None:
            continue
        row = ratings.get(pk) or {}
        product.review_avg, product.review_count = row.get("avg"), row.get("count") or 0
        if i >= PICKS:
            rest.append(product)
            continue
        fits = not marks[pk]["bad"]
        word = _("Passt auch") if fits else _("Etwas anders")
        if i == 0:
            word = _("Passt am besten") if fits else _("Kommt am nächsten")
        picks.append({"product": product, "fits": fits, "word": word, **marks[pk]})
    section = next((m["category"] for _l, m in said if m.get("category")), "")
    more = reverse("storefront-category", args=[section]) if section else ""
    return {
        "picks": picks,
        "rest_goods": rest,
        "more_url": more or reverse("storefront-products"),
        "more_count": len(pool),
    }


def fit_line(request, product) -> list[str]:
    """Страница товара, открытая из предложений (`?a=…`): ответы, которым он правда подходит."""
    answers = read_answers(request)
    if not answers or not active(request.tenant):
        return []
    ix = shelf()
    if product.pk not in ix["slugs"]:
        return []
    custom = _own(request.tenant)
    asked, _pool = questions(ix, answers, custom)
    return _judge(ix, product.pk, _said(asked, answers), _texts(custom))["good"]


def menu_groups(tenant, slugs) -> dict:
    """{раздел: [{label, tone, links}]} для панели меню: вкусы — в каталог, выбор — в Finder."""
    ix = shelf()
    advice = active(tenant) and not _own(tenant)
    out = {}
    for slug in slugs:
        pool = {pk for pk in ix["order"] if slug in ix["slugs"][pk]}
        groups = []
        url = reverse("storefront-category", args=[slug])
        tastes = [
            {
                "label": c["label"],
                "count": len(c["pks"] & pool),
                "url": f"{url}?kollektion={quote(c['slug'])}",
            }
            for c in ix["collections"]
            if c["pks"] & pool
        ]
        if len(tastes) > 1:
            groups.append({"label": _("Was mögen Sie?"), "tone": "a", "links": tastes})
        wahl = _choice_question(ix, pool) if advice else None
        if wahl:
            start = [("art", slug[:KEY_LEN])]
            links = [{**c, "url": link([*start, ("wahl", c["key"])])} for c in wahl["chips"]]
            groups.append({"label": wahl["label"], "tone": "b", "links": links})
        if groups:
            out[slug] = groups
    return out
