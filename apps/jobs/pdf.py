"""PDF Angebot / Kostenvoranschlag (G6 / F2) — reportlab, зеркало finance.pdf.

Шапка-отправитель из Tenant, получатель из Job, позиции из JobLine, итоги-снимок,
§19-Hinweis. Без юридических Pflichtangaben счёта (это смета, не Rechnung).

I18N-7b: язык — активный в момент сборки (вьюха оборачивает в override),
шрифт/форматы — `apps.core.documents`. Немецкие налоговые идентификаторы
(USt-IdNr./Steuernummer) и ссылка на § 19 UStG не переводятся.
"""

import io

from django.utils.translation import gettext as _
from reportlab.lib.pagesizes import A4
from reportlab.lib.units import mm
from reportlab.pdfgen import canvas

from apps.core.documents import doc_date, doc_datetime, fonts, money, qty

_INK = (0.10, 0.10, 0.12)
_MUTED = (0.42, 0.42, 0.48)
_ANSWER_LINES = 6  # FB-33 M2i-2: строк на один ответ клиента в PDF
_BOTTOM = 40 * mm  # ниже — новая страница (таблица позиций не налезает)
_MARGIN = 15 * mm  # нижнее поле листа
_TOTALS_ROOM = 60 * mm  # итоги (Netto, ставки, Gesamt) и Hinweise


def build_quote_pdf(job, tenant) -> bytes:
    font, font_bold = fonts()
    buffer = io.BytesIO()
    page_w, page_h = A4
    c = canvas.Canvas(buffer, pagesize=A4)
    x = 20 * mm
    y = page_h - 25 * mm

    # Шапка: бизнес-отправитель.
    c.setFillColorRGB(*_INK)
    c.setFont(font_bold, 14)
    c.drawString(x, y, tenant.name)
    c.setFont(font, 9)
    c.setFillColorRGB(*_MUTED)
    for bit in [b for b in [tenant.address, tenant.city] if b]:
        y -= 5 * mm
        c.drawString(x, y, bit.replace("\n", ", "))
    if tenant.vat_id:
        y -= 5 * mm
        c.drawString(x, y, f"USt-IdNr.: {tenant.vat_id}")
    elif tenant.tax_number:
        y -= 5 * mm
        c.drawString(x, y, f"Steuernummer: {tenant.tax_number}")

    # Получатель.
    y -= 15 * mm
    c.setFillColorRGB(*_INK)
    c.setFont(font, 10)
    recipient = str(job.customer)
    if job.site_address:
        recipient = f"{recipient}\n{job.site_address}"
    for line in recipient.splitlines()[:5]:
        c.drawString(x, y, line)
        y -= 5 * mm

    # Заголовок документа.
    y -= 10 * mm
    c.setFont(font_bold, 16)
    title = _("Quote")
    c.drawString(x, y, f"{title} {job.reference_code}")
    c.setFont(font, 9)
    c.setFillColorRGB(*_MUTED)
    label_date = _("Date")
    c.drawRightString(page_w - x, y, f"{label_date}: {doc_date(job.created_at)}")
    if job.valid_until:
        y -= 5 * mm
        label_valid = _("Valid until")
        c.drawRightString(page_w - x, y, f"{label_valid}: {doc_date(job.valid_until)}")

    # Заголовок/описание работ.
    y -= 10 * mm
    c.setFillColorRGB(*_INK)
    c.setFont(font_bold, 11)
    c.drawString(x, y, job.title[:80])
    # FB-33 M2i-2: ответы клиента на свои вопросы формы — под темой (пусто — как раньше)
    from apps.core import form_answers

    answers = form_answers.rows(getattr(job, "custom_answers", None), inside=False)
    if answers:
        from reportlab.lib.utils import simpleSplit

        c.setFont(font, 9)
        c.setFillColorRGB(*_MUTED)
        for label, value in answers[: form_answers.MAX_QUESTIONS]:
            # длинный ответ переносится по ширине (не обрезается молча); больше
            # _ANSWER_LINES строк — с «…»; у нижнего поля — новая страница
            lines = simpleSplit(f"{label}: {' '.join(value.split())}", font, 9, page_w - 2 * x)
            if len(lines) > _ANSWER_LINES:
                lines = lines[:_ANSWER_LINES]
                lines[-1] = lines[-1].rstrip()[:-1] + "…"
            for text in lines:
                y -= 4.5 * mm
                if y < _BOTTOM:
                    c.showPage()
                    y = page_h - 25 * mm
                    c.setFont(font, 9)
                    c.setFillColorRGB(*_MUTED)
                c.drawString(x, y, text)
        c.setFillColorRGB(*_INK)

    # Таблица позиций.
    y -= 10 * mm
    c.setFont(font_bold, 9)
    c.drawString(x, y, _("Description"))
    c.drawRightString(page_w - x - 60 * mm, y, _("Quantity"))
    c.drawRightString(page_w - x - 30 * mm, y, _("Unit price"))
    c.drawRightString(page_w - x, y, _("Amount"))
    y -= 2 * mm
    c.line(x, y, page_w - x, y)
    c.setFont(font, 9)
    for line in job.lines.all():
        y -= 6 * mm
        if y < _BOTTOM:  # FB-33 M2i-2 (ревью): длинная смета — позиции на следующей странице
            c.showPage()
            y = page_h - 25 * mm
            c.setFont(font, 9)
            c.setFillColorRGB(*_INK)
        text = str(line.text)
        if line.sku:  # SH-20: Art.-Nr. рядом с позицией
            text = f"{text} · {_('Art.-Nr.')} {line.sku}"
        c.drawString(x, y, text[:70])
        c.drawRightString(page_w - x - 60 * mm, y, qty(line.qty))
        c.drawRightString(page_w - x - 30 * mm, y, money(line.unit_price))
        c.drawRightString(page_w - x, y, money(line.line_total))

    # Итоги.
    if y - _TOTALS_ROOM < _MARGIN:  # итоги и Hinweise целиком на одной странице
        c.showPage()
        y = page_h - 25 * mm
        c.setFont(font, 9)
        c.setFillColorRGB(*_INK)
    y -= 4 * mm
    c.line(page_w / 2, y, page_w - x, y)
    y -= 6 * mm
    label_net = _("Net")
    c.drawRightString(page_w - x - 30 * mm, y, f"{label_net}:")
    c.drawRightString(page_w - x, y, money(job.net))
    if not tenant.small_business:
        # VAT-1: § 14 Abs. 4 Nr. 8 UStG требует разбивку сумм ПО СТАВКАМ, поэтому
        # при смешанной смете печатаем строку на каждую ставку. Цифры даёт тот же
        # quote_totals, что считает карточку и итог документа.
        from apps.jobs.totals import quote_totals

        label_vat = _("VAT")
        totals = quote_totals(list(job.lines.all()), job.vat_rate)
        rows = totals["rows"] or [{"rate": job.vat_rate, "vat": job.vat_amount}]
        for row in rows:
            y -= 6 * mm
            c.drawRightString(page_w - x - 30 * mm, y, f"{label_vat} {row['rate']:.0f} %:")
            c.drawRightString(page_w - x, y, money(row["vat"]))
    y -= 7 * mm
    c.setFont(font_bold, 11)
    label_total = _("Total")
    c.drawRightString(page_w - x - 30 * mm, y, f"{label_total}:")
    c.drawRightString(page_w - x, y, money(job.gross))

    # Hinweise.
    y -= 14 * mm
    c.setFont(font, 8)
    c.setFillColorRGB(*_MUTED)
    if tenant.small_business:
        c.drawString(x, y, _("No VAT is charged in accordance with § 19 UStG."))
        y -= 5 * mm
    c.drawString(x, y, _("This is a non-binding quote / cost estimate."))

    c.showPage()
    c.save()
    return buffer.getvalue()


def build_protocol_pdf(job, protocol, tenant) -> bytes:
    """KA-12 A-5: акт сдачи-приёмки (Abnahmeprotokoll) или приёмки (Annahmeprotokoll).

    Пункты проверки (✓/✗ Mangel), пробег, заметки, подпись на месте и отметка об
    онлайн-подтверждении клиента. Длинный список переносится на новую страницу."""
    font, font_bold = fonts()
    buffer = io.BytesIO()
    page_w, page_h = A4
    c = canvas.Canvas(buffer, pagesize=A4)
    x = 20 * mm
    bottom = 25 * mm
    y = page_h - 25 * mm

    def room(need):
        nonlocal y
        if y - need < bottom:
            c.showPage()
            y = page_h - 25 * mm
            c.setFillColorRGB(*_INK)
            c.setFont(font, 9)

    c.setFillColorRGB(*_INK)
    c.setFont(font_bold, 14)
    c.drawString(x, y, tenant.name)
    c.setFont(font, 9)
    c.setFillColorRGB(*_MUTED)
    for bit in [b for b in [tenant.address, tenant.city] if b]:
        y -= 5 * mm
        c.drawString(x, y, bit.replace("\n", ", "))

    y -= 15 * mm
    c.setFillColorRGB(*_INK)
    c.setFont(font_bold, 16)
    if protocol.kind == "handover":
        title = _("Abnahmeprotokoll")
    elif job.vehicle_plate:
        title = _("Fahrzeugannahme")  # KA-12 A-6b: приёмка машины в мастерской
    else:
        title = _("Annahmeprotokoll")
    c.drawString(x, y, f"{title} {job.reference_code}")
    c.setFont(font, 9)
    c.setFillColorRGB(*_MUTED)
    label_date = _("Date")
    c.drawRightString(page_w - x, y, f"{label_date}: {doc_date(protocol.date)}")

    y -= 10 * mm
    c.setFillColorRGB(*_INK)
    c.setFont(font, 10)
    label_customer = _("Kunde")
    c.drawString(x, y, f"{label_customer}: {job.customer}"[:95])
    y -= 6 * mm
    c.setFont(font_bold, 11)
    c.drawString(x, y, job.title[:80])
    if job.site_address:
        y -= 5 * mm
        c.setFont(font, 9)
        c.drawString(x, y, job.site_address.replace("\n", ", ")[:95])
    if job.vehicle_plate:
        # KA-12 A-6b: в акте с машиной — Kennzeichen, FIN, марка из карточки машины.
        vehicle = job.vehicle_ref if job.vehicle_ref_id else None
        label_plate = _("Kennzeichen")
        label_vin = _("FIN")
        bits = [f"{label_plate}: {job.vehicle_plate}"]
        if vehicle is not None and vehicle.vin:
            bits.append(f"{label_vin}: {vehicle.vin}")
        make = (vehicle.make_model if vehicle is not None else "") or job.vehicle
        if make:
            bits.append(make)
        y -= 5 * mm
        c.setFont(font, 9)
        c.drawString(x, y, " · ".join(bits)[:110])
    if protocol.mileage_km is not None:
        y -= 5 * mm
        c.setFont(font, 9)
        label_km = _("Kilometerstand")
        c.drawString(x, y, f"{label_km}: {protocol.mileage_km} km")

    if protocol.items:
        y -= 10 * mm
        c.setFont(font_bold, 10)
        c.drawString(x, y, _("Prüfpunkte"))
        c.setFont(font, 9)
        for item in protocol.items:
            room(6 * mm)
            y -= 6 * mm
            # Helvetica (WinAnsi) не знает ✓/✗ — без DejaVu печатаем [x]/[ ].
            ok = item.get("ok", True)
            if font == "Helvetica":
                mark = "[x]" if ok else "[ ]"
            else:
                mark = "✓" if ok else "✗"
            suffix = "" if item.get("ok", True) else f" — {_('Mangel')}"
            c.drawString(x, y, f"{mark}  {item.get('label', '')}"[:90] + suffix)

    if protocol.notes:
        y -= 8 * mm
        room(10 * mm)
        c.setFont(font_bold, 10)
        c.drawString(x, y, _("Bemerkungen"))
        c.setFont(font, 9)
        for raw in protocol.notes.splitlines():
            for start in range(0, max(len(raw), 1), 95):
                room(5 * mm)
                y -= 5 * mm
                c.drawString(x, y, raw[start : start + 95])

    room(40 * mm)
    y -= 20 * mm
    c.setFont(font, 9)
    c.line(x, y, x + 70 * mm, y)
    c.line(page_w - x - 70 * mm, y, page_w - x, y)
    y -= 4 * mm
    c.setFillColorRGB(*_MUTED)
    c.drawString(x, y, _("Auftragnehmer"))
    signed = protocol.signed_name or ""
    label_client = _("Auftraggeber")
    c.drawString(page_w - x - 70 * mm, y, f"{label_client}{': ' + signed if signed else ''}"[:50])
    if protocol.confirmed_online_at:
        y -= 10 * mm
        c.setFillColorRGB(*_INK)
        stamp = _("Online bestätigt von %(name)s am %(date)s") % {
            "name": protocol.confirmed_name,
            "date": doc_datetime(protocol.confirmed_online_at),
        }
        c.drawString(x, y, stamp[:110])

    c.showPage()
    c.save()
    return buffer.getvalue()
