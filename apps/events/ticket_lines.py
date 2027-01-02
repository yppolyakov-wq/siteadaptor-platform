"""FB-34.70.21: строки билета — виды, число и цена каждого. Единственное чтение `Ticket.lines`.

Один вид (и все билеты до этого шага) хранится как прежде: `tier_label`, `price_cents`, `quantity`,
`lines` пуст. Несколько видов — снимок в `lines`, `quantity` — все люди, `price_cents` = 0,
`tier_label` — слова для списков. Поэтому цену места берём только отсюда."""

from __future__ import annotations

LABEL_MAX = 120  # Ticket.tier_label


def rows(ticket) -> list[dict]:
    """[{label, price_cents, quantity}] — у любого билета хотя бы одна строка."""
    return list(getattr(ticket, "lines", None) or []) or [
        {
            "label": getattr(ticket, "tier_label", "") or "",
            "price_cents": int(getattr(ticket, "price_cents", 0) or 0),
            "quantity": int(getattr(ticket, "quantity", 1) or 1),
        }
    ]


def seats_cents(ticket) -> int:
    """Места билета, центы — без допов, проживания и скидки."""
    return sum(row["price_cents"] * row["quantity"] for row in rows(ticket))


def words(lines, limit=LABEL_MAX) -> str:
    """«2× Erwachsene + 1× Ermäßigt» — для списков и писем; длинное обрезано многоточием (CSV — без
    обрезки: `limit=None`)."""
    text = " + ".join(f"{row['quantity']}× {row['label']}" for row in lines)
    return text if limit is None or len(text) <= limit else text[: limit - 1] + "…"


def sold(tickets) -> dict:
    """{id события: {вид: мест}} по выборке билетов — один запрос, смешанные билеты разложены."""
    from django.db.models import Count, Sum

    found: dict = {}
    grouped = (
        tickets.order_by()
        .values("event_id", "tier_label", "lines")
        .annotate(people=Sum("quantity"), orders=Count("pk"))
    )
    for group in grouped:
        kinds = found.setdefault(group["event_id"], {})
        if not group["lines"]:
            label = group["tier_label"]
            kinds[label] = kinds.get(label, 0) + (group["people"] or 0)
        for row in group["lines"] or []:
            kinds[row["label"]] = kinds.get(row["label"], 0) + row["quantity"] * group["orders"]
    return found


def kind(event, label) -> dict | None:
    """Вид билета по имени. Одноимённых два («K» до даты и «K» потом) — тот, что ещё продаётся,
    иначе первый: и страница, и запись берут один и тот же, показано = списано."""
    from .details import tier_open

    same = [tier for tier in event.tier_list if tier["label"] == label]
    return next((tier for tier in same if tier_open(tier)), same[0] if same else None)


def wanted(event, kinds) -> list[dict]:
    """Запрос «вид → число» → строки снимка в порядке видов события. Один вид дважды — одна строка;
    неизвестный вид, отрицательное число и пустой заказ — ValueError, а не догадка."""
    counts: dict = {}
    for label, number in kinds:
        if number < 0:
            raise ValueError("negative number of tickets")
        counts[label] = counts.get(label, 0) + number
    known = dict.fromkeys(tier["label"] for tier in event.tier_list)
    if unknown := [label for label, number in counts.items() if number and label not in known]:
        raise ValueError(f"unknown ticket kind: {unknown[0]!r}")
    lines = [
        {
            "label": label,
            "price_cents": int(kind(event, label)["price_cents"]),
            "quantity": number,
        }
        for label in known
        if (number := counts.get(label))
    ]
    if not lines:
        raise ValueError("no tickets chosen")
    return lines
