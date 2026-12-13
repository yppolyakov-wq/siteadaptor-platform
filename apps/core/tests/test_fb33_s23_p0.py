"""FB-33 стопка 23, P0 — строки стопки и отметки roadmap.

План — `docs/fb33-stack23-plan-2026-12-09.md` §5a (P0), §7, §11 (ответы владельца сильнее текста плана).
* все новые msgid стопки — во всех пяти `.po`, дублей пар (msgctxt, msgid) нет; подписи устройств —
  НОВЫЕ записи с `msgctxt "device"` («Telefon» без контекста — поле телефона, ревью плана §13, Л75);
* «Darstellung», «Standard», «Übernehmen», «Ansicht» уже есть — срезы берут их, новых не заводят; legend «Karte»
  (23w) — только `pgettext("block window tab", "Karte")`: «Karte» без контекста — меню («Меню»), ревью P0 MEDIUM;
* пункты, сделанные в `main` раньше (§1: 18c-1, 12.1, 12.6, 3.6, 5.3), отмечены ✅ в roadmap (Л1, Л31).

Замки срезов (§7) — первым коммитом каждого среза, а не здесь (порядок задания сессии 23-1).
"""

from __future__ import annotations

import re
from pathlib import Path

import polib

ROOT = Path(__file__).resolve().parents[3]
ANCHOR = "fb33-stack-anchor-s23-p0"
LANGS = ("de", "en", "tr", "ru", "uk")

#: (msgctxt, msgid) срезов стопки 23, которых до стопки не было в `.po`; срез берёт их дословно.
S23_MSGIDS = (
    ("device", "Telefon"),  # 23h, ответ №1
    ("device", "Tablet"),  # 23h
    ("device", "Computer"),  # 23h
    (None, "Zeigen auf"),  # 23h: legend
    (None, "bis 639 px"),  # 23h: диапазоны
    (None, "640–1023 px"),
    (None, "ab 1024 px"),
    (None, "Übernehmen: Zeigen auf"),  # 23h: aria-label кнопки
    (None, "Mindestens ein Gerät muss ausgewählt bleiben – nichts geändert"),  # 23h: отказ
    (None, "Erst mit „Übernehmen“ gespeichert"),  # 23h: подсказка (ревью §13, HIGH)
    (None, "auf %(devices)s ausgeblendet"),  # 23h: метка строки схемы
    ("checkbox", "aktiviert"),  # 23e, ответ №12; контекст — ревью P0 (LOW, омоним)
    ("checkbox", "nicht aktiviert"),  # 23e
    (
        None,
        "Hier steht der Text der Hauptsprache. Felder für Übersetzungen erscheinen nach „Speichern“.",
    ),  # 23e: подсказка `_bw_faq.html` (Л18)
    (None, "Alle %(n)s zeigen"),  # 23l, ответ №5
    (None, "Alle %(n)s+ zeigen"),  # 23l, ответ №16: вид больше потолка
    (None, "Hier nicht alle – vollständig in der Liste:"),  # 23l, ответ №16
    (None, "(nicht alle)"),  # 23l, решение владельца 2026-12-11 (B): sr-only за «Alle N+ zeigen»
    (
        None,
        "erscheint über der Zwischensumme – keine Preis- oder Pflichtangaben",
    ),  # 23k, ответ №6; 23v — новый текст подсказки
    (None, "Fest – nicht änderbar"),  # 23k
    (None, "Pflichtangabe (PAngV)"),  # 23k
    (None, "Versandkosten (Link)"),  # 23k
    ("block window form", "Darstellung"),  # 23w, ревью a11y M1: заголовок формы ≠ legend «Ansicht»
    (
        None,
        "Die Seite konnte gerade nicht gelöscht werden. Bitte später erneut versuchen.",
    ),  # 23b: отказ удаления страницы (`content_page_views.py`)
)
PY_FORMAT = ("auf %(devices)s ausgeblendet", "Alle %(n)s zeigen", "Alle %(n)s+ zeigen")
#: уже в каталогах — срезы переиспользуют (§5a P0: «Darstellung», «Standard», кнопка «Übernehmen»)
REUSED = ("Darstellung", "Standard", "Übernehmen", "Ansicht", "Überschrift", "Hinweis")
#: legend «Karte» 23w — запись вкладки окна, не меню (ревью P0 MEDIUM)
CARD_LEGEND = ("block window tab", "Karte")
#: пункты roadmap, сделанные в `main` до стопки (план §1)
DONE_ROADMAP = ("18c-1", "12.1", "12.6", "3.6", "5.3", "6.17a")


def _po(lang):
    return ROOT / f"locale/{lang}/LC_MESSAGES/django.po"


def test_every_stack_msgid_is_in_all_five_catalogs():
    for lang in LANGS:
        entries = [e for e in polib.pofile(str(_po(lang))) if not e.obsolete]
        pairs = [(e.msgctxt, e.msgid) for e in entries]
        assert len(pairs) == len(set(pairs)), lang
        have = {(e.msgctxt, e.msgid): e for e in entries}
        for pair in S23_MSGIDS:
            assert pair in have, (lang, pair)
            assert have[pair].msgstr, (lang, pair)
        for msgid in PY_FORMAT:
            assert "python-format" in have[(None, msgid)].flags, (lang, msgid)
        for msgid in REUSED:
            assert (None, msgid) in have, (lang, msgid)
        assert have[CARD_LEGEND].msgstr, lang
        text = _po(lang).read_text(encoding="utf-8")
        start = text.index(f'msgid "{ANCHOR}"')
        nxt = text.find('msgid "fb33-stack-anchor-', start + 1)
        block = text[start : nxt if nxt != -1 else len(text)]
        own = set(re.findall(r'^msgid "(.+)"$', block, re.M))
        assert own == {m for _, m in S23_MSGIDS} | {ANCHOR}, lang


def test_device_labels_have_own_entries():
    """Л75: у флажков «Zeigen auf» — свои записи `device` (наличие; что шаблон 23h берёт именно их —
    замок первого коммита 23h). uk «Tablet» без контекста — «Таблетка», у `device` — «Планшет»."""
    ru = {(e.msgctxt, e.msgid): e.msgstr for e in polib.pofile(str(_po("ru")))}
    assert ru[("device", "Telefon")] == "Телефон"
    assert ru[("device", "Tablet")] == "Планшет"
    uk = {(e.msgctxt, e.msgid): e.msgstr for e in polib.pofile(str(_po("uk")))}
    assert uk[("device", "Tablet")] == "Планшет"


def test_done_items_are_ticked_in_roadmap():
    text = (ROOT / "docs/roadmap-next-sprints.md").read_text(encoding="utf-8")
    for item in DONE_ROADMAP:
        lines = [ln for ln in text.splitlines() if re.search(rf"· {re.escape(item)} ", ln)]
        assert lines, item
        assert all(ln.lstrip().startswith("- ✅") for ln in lines), (item, lines)
