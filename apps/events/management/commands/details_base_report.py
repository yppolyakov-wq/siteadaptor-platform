"""FB-33 32a: у скольких событий и туров немецкая база `details` перезаписана переводом.

    python manage.py details_base_report

До 32a форма события и тура заполнялась переводом: «Speichern» на другом языке кабинета писал его в
`details`. Команда только ЧИТАЕТ (флага записи нет) все сайты и сравнивает базу с `details_i18n`
лист к листу, по каждому языку отдельно: в норме перевод отличается от базы, после порчи совпадает.

В выводе — схема, вид, id, язык и числа; ни текстов, ни заголовков, ни имён, у ошибок — только тип.
Непрочитанная схема или запись — отдельная строка и ненулевой код возврата. План —
docs/fb33-stack32-plan-2026-12-22.md §1."""

import re

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django_tenants.utils import schema_context

from apps.core.i18n_json import SKIP_KEYS
from apps.events import details as details_mod
from apps.tenants.models import Tenant

#: «испорчено, вероятно»: совпало не меньше стольких текстов…
MIN_MATCHED = 2
#: …и не меньше такой доли сравнимых; меньше — «под вопросом». На данных пороги не проверены
MIN_SHARE = 0.5
#: свои вопросы форма не перезаписывала (`landing.apply` берёт их из базы)
SKIP_BLOCKS = frozenset({"faq"})
#: имена собственные законно одинаковы на разных языках
NAME_FIELDS = {
    "hosts": frozenset({"name"}),
    "testimonials": frozenset({"name", "city"}),
    "certifications": frozenset({"name", "issuer"}),
}
CYRILLIC_LANGS = ("ru", "uk")
SPOILED, DOUBTFUL = "испорчено, вероятно", "под вопросом"
NOTE = (
    "Это оценка снизу: не видны записи, где после порчи правили базу, переставляли строки или где "
    "текст перевода сдвинул столбцы либо был обрезан."
)

_CYRILLIC = re.compile(r"[\u0400-\u04ff]")
_ADDRESS = re.compile(r"(?:https?:)?/", re.I)


def _text(value) -> str:
    """Текст для сравнения: браузер меняет переводы строк, поэтому пробелы — к одному."""
    return " ".join(value.split()) if isinstance(value, str) else ""


def _comparable(text: str) -> bool:
    """Показной текст: не пусто, не число и не адрес."""
    return any(ch.isalpha() for ch in text) and not _ADDRESS.match(text)


def text_pairs(base, overlay, skip=SKIP_BLOCKS):
    """Пары (база, перевод) по листьям, которые форма могла перезаписать."""
    if isinstance(base, dict) and isinstance(overlay, dict):
        for key, value in base.items():
            if key not in SKIP_KEYS and key not in skip:
                yield from text_pairs(value, overlay.get(key), NAME_FIELDS.get(key, frozenset()))
    elif isinstance(base, list) and isinstance(overlay, (list, tuple)):
        for item, translated in zip(base, overlay, strict=False):
            yield from text_pairs(item, translated, skip)
    elif isinstance(base, str) and _comparable(_text(overlay)):
        yield _text(base), _text(overlay)


def record_findings(details, details_i18n) -> list[tuple]:
    """Языки, на которых база совпала с переводом: (язык, итог, совпало, сравнимых, из них
    кириллицей). Кириллица — подсказка человеку к совпадению с ru/uk, на итог не влияет."""
    if not isinstance(details_i18n, dict):
        return []
    base = details_mod.normalize(details)
    out = []
    for lang, _name in settings.LANGUAGES:
        if lang == settings.LANGUAGE_CODE or not details_i18n.get(lang):
            continue
        pairs = list(text_pairs(base, details_i18n[lang]))
        same = [text for text, translated in pairs if text == translated]
        if not same:
            continue
        spoiled = len(same) >= MIN_MATCHED and len(same) >= MIN_SHARE * len(pairs)
        cyrillic = sum(1 for t in same if _CYRILLIC.search(t)) if lang in CYRILLIC_LANGS else 0
        out.append((lang, SPOILED if spoiled else DOUBTFUL, len(same), len(pairs), cyrillic))
    return out


def schema_report(schema: str) -> dict:
    """{"checked": записей с переводом, "found": [(вид, id, находки)], "errors": [(вид, id, тип)]}."""
    from apps.events.models import Event, Tour

    checked, found, errors = 0, [], []
    with schema_context(schema):
        for kind, model in (("event", Event), ("tour", Tour)):
            rows = model.objects.exclude(details_i18n={}).order_by("pk")
            for pk, details, i18n in rows.values_list("pk", "details", "details_i18n").iterator():
                checked += 1
                try:
                    findings = record_findings(details, i18n)
                except Exception as exc:  # noqa: BLE001 — мусор одной записи не прячет остальные
                    errors.append((kind, pk, type(exc).__name__))
                    continue
                if findings:
                    found.append((kind, pk, findings))
    return {"checked": checked, "found": found, "errors": errors}


class Command(BaseCommand):
    help = "FB-33 32a: немецкая база событий и туров, перезаписанная переводом (только чтение)"

    def handle(self, *args, **options):
        self.stdout.write(
            f"«{SPOILED}» — совпало не меньше {MIN_MATCHED} текстов и {MIN_SHARE:.0%} сравнимых; "
            f"меньше — «{DOUBTFUL}». {NOTE}"
        )
        total, checked, unread_records = 0, 0, 0
        records = {SPOILED: 0, DOUBTFUL: 0}
        schemas, unread = set(), []
        names = Tenant.objects.exclude(schema_name="public").order_by("schema_name")
        for schema in names.values_list("schema_name", flat=True):
            total += 1
            try:
                report = schema_report(schema)
            except Exception as exc:  # noqa: BLE001 — один сайт не останавливает остальные
                # только тип: текст исключения может нести данные сайта
                self.stdout.write(f"{schema}: НЕ ПРОЧИТАНА ({type(exc).__name__})")
                unread.append(schema)
                continue
            checked += report["checked"]
            unread_records += len(report["errors"])
            for kind, pk, error in report["errors"]:
                self.stdout.write(f"{schema} {kind} {pk}: НЕ ПРОЧИТАНА ({error})")
            for kind, pk, findings in report["found"]:
                for lang, verdict, same, pairs, cyrillic in findings:
                    self.stdout.write(
                        f"{schema} {kind} {pk} {lang}: {verdict} — совпало {same} из {pairs}"
                        + (f", кириллицей {cyrillic}" if cyrillic else "")
                    )
                spoiled = any(f[1] == SPOILED for f in findings)
                records[SPOILED if spoiled else DOUBTFUL] += 1
                if spoiled:
                    schemas.add(schema)
        self.stdout.write(
            f"Итог: схем {total}, не прочитано схем {len(unread)}, записей с переводом {checked}, "
            f"не прочитано записей {unread_records}; {SPOILED}: {records[SPOILED]} "
            f"(схем {len(schemas)}), {DOUBTFUL}: {records[DOUBTFUL]}"
        )
        if unread or unread_records:
            raise CommandError(
                f"прочитано не всё: схемы — {', '.join(unread) or 'нет'}; записей — {unread_records}"
            )
