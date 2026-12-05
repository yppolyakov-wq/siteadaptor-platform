"""Провижининг отдельных showcase-демо-тенантов по китам (M20 demo).

Каждый кит (apps.tenants.demo_kits) → отдельный демо-сайт на субдомене
``<kit>-demo.<base>`` с полным наполнением (apply_kit). Запуск на сервере:

    python manage.py seed_demo_tenants                 # все киты
    python manage.py seed_demo_tenants --kit restaurant
    python manage.py seed_demo_tenants --kit pranasy    # → pranasy.<base>
    python manage.py seed_demo_tenants --kit hotel      # → hotel.<base> (stays)
    python manage.py seed_demo_tenants --kit aktionsmarkt  # все типы акций
    python manage.py seed_demo_tenants --kit friseur    # → friseur.<base> (booking-услуги)
    python manage.py seed_demo_tenants --kit werkstatt  # → werkstatt.<base> (booking+jobs)
    python manage.py seed_demo_tenants --kit handwerker · catering # → handwerker.<base> (A7: Angebot/Festpreis)
    python manage.py seed_demo_tenants --kit retreat    # → retreat.<base> (events/Tickets)
    python manage.py seed_demo_tenants --kit shop       # → shop.<base> (Retail: варианты/Grundpreis/остаток/Versand)
    python manage.py seed_demo_tenants --kit klingenbrot  # T-8.1 «Nur Aktionen» (Solingen;
                                                          # + ohligser_eck walder_faden wupperhof brueckenblick
                                                          # graefrather_markt; портал → solingen.<base>)
    python manage.py seed_demo_tenants --recreate      # пересоздать
    python manage.py seed_demo_tenants --delete        # удалить демо-тенанты

Несколько китов и группы (2026-10-11) — одной командой:

    python manage.py seed_demo_tenants --list                       # киты и группы
    python manage.py seed_demo_tenants --kit hotel friseur cafe     # или через запятую
    python manage.py seed_demo_tenants --group solingen --recreate  # все демо Золингена
    python manage.py seed_demo_tenants --group solingen-dcc --jobs 3   # волна DCC, 3 параллельно
    python manage.py seed_demo_tenants --group all --recreate       # пересоздать всё

Группы — KIT_GROUPS ниже (solingen, lite, solingen-shops, showcase, food, shop, services,
travel, all). Без ``--recreate`` существующие демо пропускаются (создаются недостающие).
Ошибка одного кита не останавливает остальные — в конце сводка.

Поддомен = kit.subdomain или «<kit>-demo». Долго (миграции схемы на тенант
~1 мин). Демо одноразовы — удаляются дропом схемы.
"""

from django.core.management.base import BaseCommand, CommandError
from django_tenants.utils import schema_context

from apps.tenants import demo_kits, services
from apps.tenants.models import Domain, Tenant

DEMO_PASSWORD = "demo-12345678"

_FOOD = {"bakery", "butcher", "cafe", "catering", "restaurant", "grocery"}
_SHOP = {"retail", "clothing", "online_shop"}
_SERVICES = {"friseur", "handwerker", "werkstatt", "other"}
_TRAVEL = {"hotel", "events", "tour_operator"}

# Группы китов: имя → (описание, условие). Состав считается по полям кита, поэтому
# новый кит сам попадает в свои группы.
KIT_GROUPS = {
    "all": ("все киты", lambda k: True),
    "solingen": ("все демо Золингена (портал города)", lambda k: k.city == "Solingen"),
    "lite": ("демо «Nur Aktionen»", lambda k: k.profile == "aktionen"),
    "solingen-shops": (
        "Золинген с товарами/услугами (T-8.22)",
        lambda k: k.city == "Solingen" and k.profile != "aktionen",
    ),
    "showcase": ("отраслевые демо (кроме Золингена)", lambda k: k.city != "Solingen"),
    "food": ("еда и гастрономия", lambda k: k.business_type in _FOOD),
    "shop": ("торговля и мода", lambda k: k.business_type in _SHOP),
    "services": ("услуги и ремесло", lambda k: k.business_type in _SERVICES),
    "travel": ("отель, события и туры", lambda k: k.business_type in _TRAVEL),
    # DCC (2026-10-15): киты, собранные генератором demo_city, и по разделам справочника.
    "solingen-dcc": ("Золинген, волна DCC (demo_city)", lambda k: k.origin == "city:solingen"),
}


def _dcc_section_groups() -> dict:
    """`sg:<раздел>` → киты DCC этого раздела (ленивая сборка — реестр разделов из demo_city)."""
    from apps.tenants.demo_city.solingen import SECTIONS

    out = {}
    for mod in SECTIONS:
        keys = {b.key for b in mod.BUSINESSES}
        out[f"sg:{mod.SECTION}"] = (
            f"DCC: раздел {mod.SECTION}",
            lambda k, keys=keys: k.key in keys,
        )
    return out


KIT_GROUPS.update(_dcc_section_groups())


def kits_for_group(name: str) -> list[str]:
    _label, cond = KIT_GROUPS[name]
    return [key for key, kit in demo_kits.KITS.items() if cond(kit)]


def _split(values) -> list[str]:
    """«a b», «a,b», «a, b» — одинаково."""
    if isinstance(values, str):  # call_command(kit="hotel") — строка, не список
        values = [values]
    out: list[str] = []
    for v in values or []:
        out += [x for x in str(v).replace(",", " ").split() if x]
    return out  # витрина публична; логин владельца — для показа кабинета


# T-8.14: демо тематического портала (город и признаки темы).
THEME_PORTAL_CITY_KEY = "solingen"
THEME_PORTAL_TAGS = ("vegan", "vegetarisch", "bio", "regional")


# T-10 D-2: advisory-блокировка «идёт пересев --changed» (снимается с концом процесса).
SEED_CHANGED_LOCK = 7_310_202_610_200_002


class SeedIncomplete(Exception):
    """Кит засеян не полностью (ревью O2 №2, круг 2 №1: структура хоста не записана — строка
    занята, параллельный писатель или ошибка данных кита)."""


SEED_INCOMPLETE_NAMED = 5  # сколько хостов без структуры назвать в «✗»


class Command(BaseCommand):
    help = "Создать/обновить отдельные демо-тенанты по китам (apps.tenants.demo_kits)."

    def add_arguments(self, parser):
        parser.add_argument(
            "--kit", nargs="+", help="один или несколько китов (пробел или запятая)"
        )
        parser.add_argument(
            "--group",
            nargs="+",
            help=f"группы китов: {', '.join(KIT_GROUPS)}",
        )
        parser.add_argument("--list", action="store_true", help="показать киты и группы")
        parser.add_argument("--recreate", action="store_true", help="пересоздать существующие")
        parser.add_argument("--delete", action="store_true", help="удалить демо-тенанты китов")
        parser.add_argument(
            "--changed",
            action="store_true",
            help="T-10: только изменённые киты — нет демо → создать, спека/переводы кита "
            "изменились → пересоздать, иначе пропустить.",
        )
        parser.add_argument(
            "--stamp",
            action="store_true",
            help="T-10: записать отпечатки уже засеянным демо, ничего не пересевая "
            "(разово перед первым --changed).",
        )
        parser.add_argument(
            "--jobs",
            type=int,
            default=1,
            help="DCC: параллельно N китов (каждый — отдельный подпроцесс manage.py; "
            "свои соединения с БД). 1 = последовательно, как раньше.",
        )
        parser.add_argument(
            "--lock-timeout",
            type=int,
            default=None,
            help="M3-9b: сколько секунд ждать блокировку операций над схемами (её держит "
            "деплой на время миграций); по умолчанию $OPS_LOCK_TIMEOUT или 900.",
        )

    def _keys(self, options) -> list[str]:
        keys = _split(options.get("kit"))
        # ревью O1: неизвестная группа — сбой пересева (код ≠ 0), а не тихий пропуск
        self._unknown_groups = []
        for group in _split(options.get("group")):
            if group not in KIT_GROUPS:
                self.stderr.write(
                    self.style.ERROR(
                        f"  ✗ неизвестная группа: «{group}». Есть: {', '.join(KIT_GROUPS)}"
                    )
                )
                self._unknown_groups.append(group)
                continue
            keys += kits_for_group(group)
        if not options.get("kit") and not options.get("group"):
            keys = list(demo_kits.KITS)
        return list(dict.fromkeys(keys))  # порядок первого упоминания, без повторов

    def _print_list(self):
        for name, (label, _cond) in KIT_GROUPS.items():
            keys = kits_for_group(name)
            self.stdout.write(f"{name:15} {len(keys):3}  {label}")
            if name != "all":
                self.stdout.write(f"{'':20}{' '.join(keys)}")

    def handle(self, *args, **options):
        if options.get("list"):
            self._print_list()
            return
        keys = self._keys(options)
        if options.get("stamp"):
            self._stamp(keys)
            return
        if options.get("changed"):
            # Фоновый пересев после деплоя: два одновременных прогона дрались бы за
            # одни и те же демо — второй тихо выходит.
            from django.db import connection

            with connection.cursor() as cursor:
                cursor.execute("SELECT pg_try_advisory_lock(%s)", [SEED_CHANGED_LOCK])
                if not cursor.fetchone()[0]:
                    self.stdout.write("Пересев уже идёт — выход.")
                    return
            keys = self._changed(keys)
            options = {**options, "recreate": True}
            if not keys:
                self._fail_if(self._unknown_groups, len(self._unknown_groups))
                self.stdout.write(self.style.SUCCESS("Изменённых китов нет — пересев не нужен."))
                return
        # FB-33 M3-9b: пересев удаляет и создаёт схемы — не одновременно с миграциями
        # деплоя (иначе `MigrationSchemaMissing`). Блокировка — на отдельном соединении
        # родителя; подпроцессы `--jobs` её наследуют через окружение и свою не берут.
        from apps.core import ops_lock

        try:
            with ops_lock.hold(
                timeout=options.get("lock_timeout"),
                what="seed_demo_tenants",
                log=self.stdout.write,
            ):
                self._seed(keys, options)
        except ops_lock.Busy as exc:
            raise CommandError(str(exc)) from exc

    def _seed(self, keys, options):
        # ревью O1: неизвестный кит или группа — в сбои (код ≠ 0) в обоих режимах; известные
        # киты при этом сеются
        groups = list(getattr(self, "_unknown_groups", []))
        bad_kits = [k for k in keys if k not in demo_kits.KITS]
        for key in bad_kits:
            self._report_unknown_kit(key)
        total = len(keys) + len(groups)
        keys = [k for k in keys if k in demo_kits.KITS]
        done, failed = [], [*groups, *bad_kits]
        jobs = max(1, int(options.get("jobs") or 1))
        if jobs > 1 and len(keys) > 1:
            done, parallel_failed = self._seed_parallel(keys, options, jobs)
            failed += parallel_failed
            self.stdout.write(
                self.style.SUCCESS(f"Готово: {len(done)} из {total}")
                + (self.style.ERROR(f" · ошибки: {', '.join(failed)}") if failed else "")
            )
            self._fail_if(failed, total)
            return
        for n, key in enumerate(keys, 1):
            if total > 1:
                self.stdout.write(f"[{n}/{total}] {key}")
            try:
                if self._seed_one(key, options):
                    done.append(key)
            except Exception as exc:  # noqa: BLE001 — один кит не останавливает пачку
                failed.append(key)
                self.stderr.write(self.style.ERROR(f"  ✗ {key}: {exc}"))
        if total > 1:
            self.stdout.write(
                self.style.SUCCESS(f"Готово: {len(done)} из {total}")
                + (self.style.ERROR(f" · ошибки: {', '.join(failed)}") if failed else "")
            )
        self._fail_if(failed, total)

    @staticmethod
    def _fail_if(failed: list[str], total: int) -> None:
        """FB-33 O1 (7.5): упал хоть один кит — код выхода ≠ 0 (cron и оператор видят сбой,
        а не «Готово»). Остальные киты к этому моменту уже досеяны."""
        if failed:
            raise CommandError(
                f"Пересев с ошибками ({len(failed)} из {total}): {', '.join(failed)}"
            )

    def _slug(self, key: str) -> str:
        return demo_kits.KITS[key].subdomain or f"{key}-demo"

    def _changed(self, keys: list[str]) -> list[str]:
        """Киты, которые надо (пере)сеять: демо нет или отпечаток разошёлся."""
        from apps.tenants import demo_fingerprint

        out = []
        for key in keys:
            if key not in demo_kits.KITS:
                out.append(key)  # _seed_one сообщит об опечатке
                continue
            tenant = Tenant.objects.filter(slug=self._slug(key)).first()
            fingerprint = demo_fingerprint.kit_fingerprint(demo_kits.KITS[key])
            if tenant is None:
                reason = "нет демо"
            elif demo_fingerprint.stored(tenant) != fingerprint:
                reason = "изменён"
            else:
                continue
            self.stdout.write(f"  {key}: {reason}")
            out.append(key)
        self.stdout.write(f"К пересеву: {len(out)} из {len(keys)}")
        return out

    def _stamp(self, keys: list[str]) -> None:
        from apps.tenants import demo_fingerprint

        n = 0
        for key in keys:
            if key not in demo_kits.KITS:
                continue
            tenant = Tenant.objects.filter(slug=self._slug(key)).first()
            if tenant is None or not tenant.is_demo:
                continue
            demo_fingerprint.stamp(
                tenant, key, demo_fingerprint.kit_fingerprint(demo_kits.KITS[key])
            )
            n += 1
        self.stdout.write(self.style.SUCCESS(f"Отпечатки записаны: {n}"))

    def _seed_parallel(self, keys, options, jobs):
        """DCC §5.2: по подпроцессу `manage.py seed_demo_tenants --kit X` на кит (не fork —
        у Django/psycopg свои соединения в каждом процессе); вывод с префиксом кита по
        завершении подпроцесса, общая сводка — в родителе. Порталы городов заводит
        каждый подпроцесс сам (идемпотентно, get_or_create)."""
        import subprocess
        import sys
        from concurrent.futures import ThreadPoolExecutor, as_completed

        flags = [f for f in ("--recreate", "--delete") if options.get(f.lstrip("-"))]
        self.stdout.write(
            f"Параллельно (--jobs {jobs}): {len(keys)} китов. Каждый кит — миграция своей "
            f"схемы (1–3 мин), вывод кита печатается по его завершении."
        )
        self.stdout.flush()

        def run(key):
            self.stdout.write(f"[{key}] старт…")
            self.stdout.flush()
            proc = subprocess.run(  # noqa: S603 — argv фиксирован, без shell
                [sys.executable, sys.argv[0], "seed_demo_tenants", "--kit", key, *flags],
                capture_output=True,
                text=True,
                check=False,
            )
            return key, proc.returncode, proc.stdout, proc.stderr

        done, failed = [], []
        with ThreadPoolExecutor(max_workers=jobs) as pool:
            futures = [pool.submit(run, key) for key in keys]
            for n, fut in enumerate(as_completed(futures), 1):
                key, code, out, err = fut.result()
                for line in (out or "").splitlines():
                    self.stdout.write(f"[{key}] {line}")
                for line in (err or "").splitlines():
                    self.stderr.write(f"[{key}] {line}")
                ok = code == 0 and "✗" not in (out or "") + (err or "")
                (done if ok else failed).append(key)
                self.stdout.write(f"[{n}/{len(keys)}] {key}: {'ok' if ok else 'ошибка'}")
                self.stdout.flush()
        return done, failed

    def _seed_one(self, key, options) -> bool:
        """Один кит. True — что-то сделано (создан/удалён), False — пропущен."""
        if key not in demo_kits.KITS:
            self._report_unknown_kit(key)
            return False
        return self._seed_known(key, options)

    def _report_unknown_kit(self, key) -> None:
        # Заметное предупреждение: при запуске в Docker частая причина —
        # контейнер на старом образе (нужен ./scripts/deploy.sh single
        # для пересборки) ИЛИ опечатка в ключе. Не теряем среди логов.
        available = ", ".join(demo_kits.KITS)
        self.stderr.write(
            self.style.ERROR(
                f"\n  ✗ Unbekannter Kit: «{key}» — wird übersprungen.\n"
                f"    Verfügbare Kits: {available}\n"
                f"    Fehlt Ihr Kit? Der Container läuft evtl. auf einem alten "
                f"Image — erst neu bauen:\n"
                f"      ./scripts/deploy.sh single   "
                f"(git pull + docker compose build + up -d)\n"
            )
        )

    def _seed_known(self, key, options) -> bool:
        slug = self._slug(key)
        existing = Tenant.objects.filter(slug=slug).first()

        if options["delete"]:
            self._drop(existing, slug)
            return True
        if existing and options["recreate"]:
            self._drop(existing, slug)
            existing = None
        if existing:
            self.stdout.write(f"{slug}: уже есть — пропуск (--recreate для пересоздания)")
            return False

        kit = demo_kits.KITS[key]
        tenant, login_url = services.create_business(
            business_name=kit.label,
            slug=slug,
            business_type=kit.business_type,
            city="Hilden",
            email=f"{slug}@example.com",
            password=DEMO_PASSWORD,
        )
        busy: list = []
        with schema_context(tenant.schema_name):
            demo_kits.apply_kit(tenant, key, busy=busy)
        # T-10 D-2: отпечаток — после успешного засева (сбой выше = отпечатка нет →
        # следующий --changed пересеет кит). Ревью O2 №2: структура не записана (занятая
        # строка, параллельный писатель, ошибка данных) — засев неполный: без отпечатка,
        # кит — в сбоях (ниже, после порталов).
        from apps.tenants import demo_fingerprint

        if not busy:
            demo_fingerprint.stamp(tenant, key, demo_fingerprint.kit_fingerprint(kit))
        # Материализовать листинги в общий пул агрегатора (акции/номера/события).
        from apps.aggregator.tasks import reconcile_schema

        reconcile_schema(tenant.schema_name)
        # H8a: для отеля — вертикальный портал-поиск «Hotelsuche» (свой агрегатор
        # на архетип) поверх KIND_STAY + kind=vertical.
        if key == "hotel":
            self._ensure_hotel_portal()
        # T-8.18: лёгкие демо «Nur Aktionen» — городской портал на нашем субдомене
        # (превью для партнёров: show_demo=True, полоса «Vorschau» на портале).
        kit = demo_kits.KITS[key]
        # DCC: портал города — для ЛЮБОГО кита города из реестра районов (раньше только
        # лёгкие: `--group solingen-dcc` на чистом сервере остался бы без портала).
        from apps.core import districts

        if kit.city and districts.city_key(kit.city):
            self._ensure_city_portal(kit.city)
            if districts.city_key(kit.city) == THEME_PORTAL_CITY_KEY:
                self._ensure_theme_portal(kit.city)
        host = (
            Domain.objects.filter(tenant=tenant, is_primary=True)
            .values_list("domain", flat=True)
            .first()
        )
        self.stdout.write(
            self.style.SUCCESS(f"{slug}: создан → https://{host}/  (login: {login_url})")
        )
        if busy:
            # `_seed` выводит «✗ <кит>: …» и считает кит сбойным (код 1, и в `--jobs`)
            named = ", ".join(busy[:SEED_INCOMPLETE_NAMED])
            more = (
                f" и ещё {len(busy) - SEED_INCOMPLETE_NAMED}"
                if len(busy) > SEED_INCOMPLETE_NAMED
                else ""
            )
            raise SeedIncomplete(
                f"структура не записана ({len(busy)}: {named}{more}) — строка занята, изменена "
                "параллельно или ошибка данных кита; отпечаток не записан; "
                "повторите с --recreate или --changed"
            )
        return True

    def _ensure_hotel_portal(self):
        """H8a: вертикальный hotel-портал на ``hotels.<base>`` (идемпотентно).

        Создаёт И `AggregatorPortal`, И строку `Domain(host → public)` — без последней
        django-tenants не знает хост и отдаёт 404 ещё до портального middleware
        (как в `create_portal`; раньше Domain не заводился — отсюда «Not Found»).
        """
        from django.conf import settings
        from django_tenants.utils import get_public_schema_name

        from apps.aggregator.models import AggregatorPortal
        from apps.tenants.models import Domain, Tenant

        base = getattr(settings, "TENANT_DOMAIN_BASE", "siteadaptor.de").split(":")[0]
        host = f"hotels.{base}"
        _portal, created = AggregatorPortal.objects.get_or_create(
            host=host,
            defaults={
                "kind": AggregatorPortal.KIND_VERTICAL,
                "business_type": "hotel",
                "title": {"de": "Hotels & Pensionen", "en": "Hotels & guesthouses"},
                "tagline": {"de": "Direkt buchen — ohne Provision."},
            },
        )
        # Domain(host → public): нужен django-tenants для роутинга хоста на public-схему.
        public = Tenant.objects.filter(schema_name=get_public_schema_name()).first()
        dom = Domain.objects.filter(domain=host).select_related("tenant").first()
        if public is not None and dom is None:
            Domain.objects.create(domain=host, tenant=public, is_primary=False)
            dom_note = "Domain → public erstellt"
        elif dom is not None and public is not None and dom.tenant_id != public.id:
            dom_note = f"⚠ Domain {host} gehört Tenant {dom.tenant.schema_name} — übersprungen"
        else:
            dom_note = "Domain vorhanden"
        self.stdout.write(
            self.style.SUCCESS(
                f"  hotel-Portal: {'erstellt' if created else 'vorhanden'} · {dom_note} → https://{host}/"
            )
        )

    def _ensure_theme_portal(self, city: str):
        """T-8.14: тематический портал «gesund-<город>.<base>» — vegan/bio/regional.

        Тот же пул, что у портала города, но только предложения с признаками темы
        (`portal_scope`). Превью с демо (show_demo=True), как портал города.
        """
        from django.conf import settings
        from django_tenants.utils import get_public_schema_name

        from apps.aggregator.models import AggregatorPortal
        from apps.core import districts
        from apps.tenants.models import Domain, Tenant

        base = getattr(settings, "TENANT_DOMAIN_BASE", "siteadaptor.de").split(":")[0]
        key = districts.city_key(city) or city.strip().lower()
        host = f"gesund-{key}.{base}"
        dom = Domain.objects.filter(domain=host).select_related("tenant").first()
        public = Tenant.objects.filter(schema_name=get_public_schema_name()).first()
        if public is None or (dom is not None and dom.tenant_id != public.id):
            self.stdout.write(self.style.WARNING(f"  ⚠ {host}: kein Themenportal"))
            return
        _portal, created = AggregatorPortal.objects.get_or_create(
            host=host,
            defaults={
                "kind": AggregatorPortal.KIND_THEME,
                "city": city,
                "show_demo": True,
                "theme_tags": list(THEME_PORTAL_TAGS),
                "title": {
                    "de": f"Gesund in {city}",
                    "en": f"Healthy in {city}",
                    "ru": f"Здоровое в {city}",
                    "uk": f"Здорове в {city}",
                    "tr": f"{city}'de sağlıklı",
                },
                "tagline": {
                    "de": "Vegan, vegetarisch, bio und regional — aus allen Stadtteilen.",
                    "en": "Vegan, vegetarian, organic and local — from every district.",
                    "ru": "Веганское, вегетарианское, био и местное — из всех районов.",
                    "uk": "Веганське, вегетаріанське, біо та місцеве — з усіх районів.",
                    "tr": "Vegan, vejetaryen, organik ve yerel — tüm semtlerden.",
                },
            },
        )
        if dom is None:
            Domain.objects.create(domain=host, tenant=public, is_primary=False)
        self.stdout.write(
            self.style.SUCCESS(
                f"  Themenportal: {'erstellt' if created else 'vorhanden'} → https://{host}/"
            )
        )

    def _ensure_city_portal(self, city: str):
        """T-8.18: городской портал ``<город>.<base>`` (идемпотентно, + Domain → public).

        До запуска показывает демо-бизнесы (show_demo=True) с полосой «Vorschau»;
        к запуску — снять «show_demo» в админке портала. Свой домен владельца — позже
        тем же порталом (create_portal / второй хост).
        """
        from django.conf import settings
        from django_tenants.utils import get_public_schema_name

        from apps.aggregator import branding
        from apps.aggregator.models import AggregatorPortal
        from apps.core import districts
        from apps.tenants.models import Domain, Tenant

        base = getattr(settings, "TENANT_DOMAIN_BASE", "siteadaptor.de").split(":")[0]
        key = districts.city_key(city) or city.strip().lower()
        host = f"{key}.{base}"
        dom = Domain.objects.filter(domain=host).select_related("tenant").first()
        public = Tenant.objects.filter(schema_name=get_public_schema_name()).first()
        if dom is not None and public is not None and dom.tenant_id != public.id:
            self.stdout.write(
                self.style.WARNING(
                    f"  ⚠ {host} gehört Tenant {dom.tenant.schema_name} — kein Portal"
                )
            )
            return
        brand = branding.city_brand(city)
        _portal, created = AggregatorPortal.objects.get_or_create(
            host=host,
            defaults={
                "kind": AggregatorPortal.KIND_CITY,
                "city": city,
                "show_demo": True,
                # PH-1 (2026-11-05): бренд «<Город>Markt» (apps.aggregator.branding).
                "title": brand["title"],
                "tagline": brand["tagline"],
                "primary_color": brand["color"],
                "intro": {
                    "de": f"Was Geschäfte in {city} heute anbieten — vor Ort abholen, "
                    "reservieren oder anfragen.",
                    "en": f"What shops in {city} offer today — pick up, reserve or ask.",
                    "ru": f"Что сегодня предлагают магазины {city} — забрать, отложить "
                    "или спросить.",
                    "uk": f"Що сьогодні пропонують магазини {city} — забрати, відкласти "
                    "або запитати.",
                    "tr": f"{city} işletmelerinin bugünkü teklifleri — gelip alın, ayırtın "
                    "ya da sorun.",
                },
            },
        )
        if not created and branding.refresh_city_brand(_portal):
            self.stdout.write(f"  Portal-Marke → {_portal.title_text}")
        if public is None:
            # Без public-тенанта хост некуда привязать — портал есть, но отдаёт 404.
            self.stdout.write(
                self.style.WARNING(f"  ⚠ Public-Tenant fehlt — {host} ohne Domain (404)")
            )
            return
        if dom is None:
            Domain.objects.create(domain=host, tenant=public, is_primary=False)
        self.stdout.write(
            self.style.SUCCESS(
                f"  Stadtportal: {'erstellt' if created else 'vorhanden'} → https://{host}/"
            )
        )

    def _drop(self, tenant, slug):
        if tenant is None:
            self.stdout.write(f"{slug}: нет — нечего удалять")
            return
        tenant.delete(force_drop=True)  # django-tenants: дроп схемы + каскад Domain
        self.stdout.write(self.style.WARNING(f"{slug}: удалён (схема сброшена)"))
