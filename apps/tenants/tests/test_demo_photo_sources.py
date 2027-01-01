"""Происхождение демо-фото: у каждого файла фонда есть запись в `SOURCES.md`.

Сверка 2027-01-01: партии 2026-09 легли в фонд, а ссылки на источник — не все. Четырём кадрам
источник найден, остальные названы поимённо в `UNKNOWN`. Перечень только сокращается: новый файл
приходит сразу со ссылкой."""

import importlib.util
import pathlib
import re

PHOTOS = pathlib.Path(__file__).resolve().parents[3] / "static/demo/photos"
#: рисует каталог одежды; в `SOURCES.md` — одной записью на набор
GENERATOR = PHOTOS.parents[2] / "scripts/gen_demo_garments.py"
#: строка-запись: «- `имя.webp` — откуда» (или строка таблицы набора)
RECORD = re.compile(r"^(?:- |\| )`([\w-]+)\.webp` (?:—|\|) *(\S.*)", re.M)
#: строка раздела «Ссылка на источник не сохранилась»
LOST = re.compile(r"^\| `([\w-]+)` \|", re.M)
LOST_HEADING = "### Ссылка на источник не сохранилась"

UNKNOWN = set(
    """
    armband-gischt armband-ufer armreif-moos backpack-office bademantel-morgen-waffel
    bartoel-kiefer-flakon besteck-gerade-edelstahl bettwaesche-halm-leinen
    blog-ersatzteile-werkbank braeter-sonntag-emaille brille-licht campingbesteck-falt-titan
    campinglampe-docht-laterne cardigan-moor-grobstrick chukka-heide creolen-ebbe
    derby-kanzlei duft-nordwind-flakon espressotasse-klein-paar fineliner-linie-set food-box
    fueller-halm-kolben geschirrtuch-streifen-set guertel-tau handfilter-kegel-keramik
    handtuch-frottee-hand haus-shoes-derby heftchen-dreier-a6 hose-anker-chino
    kaffee-abendrot-entkoffeiniert kaffee-coldbrew-flasche kaffee-werkbank-espresso
    kakao-winter-raspel kette-kiesel keycase-leather koerperbuerste-trocken-sisal
    koerperlotion-leinen-flasche lippenbalsam-winter-dose messer-kante-koch muetze-birke
    ohrhaenger-farn ol-cat-schuhe ol-keychain ol-m-chinos ol-mini-pc ol-screen-glass
    ol-shoes-derby ol-sub-sportbekleidung ol-ultrabook ol-w-skirt ordner-ruecken-paar
    packsack-ordnung-set picknickdecke-wiese-rolle postkarten-kueste-set radierer-spitzer-paar
    raumduft-nordhang-diffusor ring-firn rucksack-grat-wandern schal-zeder schale-mulde-set
    schlafsack-nacht-mumie schokolade-weide-milch seife-kohle-minze shampoo-regen-fest
    suitcase-cabin tee-feldrand-kraeuter tee-nebel-sencha tee-ofenwaerme-rooibos
    tee-zweite-ernte-darjeeling teekanne-bauch-steinzeug teller-tief-suppe
    tischleuchte-knick-stahl trailschuh-geroell vase-halm-glas wanderstoecke-schritt-paar
    wandkalender-jahr-bogen weinglas-stiel-paar winterstiefel-firn wochenplaner-kante-a5
    zelt-zwei-kuppel
    """.split()
)
UNKNOWN_MAX = 80


def _sources() -> str:
    return (PHOTOS / "SOURCES.md").read_text(encoding="utf-8")


def _records() -> dict[str, str]:
    return dict(RECORD.findall(_sources()))


def _files() -> set[str]:
    return {f.stem for f in PHOTOS.glob("*.webp")}


def _generated() -> set[str]:
    """Имена, которые рисует программа, — из её же списков, а не по приставке файла."""
    spec = importlib.util.spec_from_file_location("gen_demo_garments", GENERATOR)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    names = {key for key, _items in module.GROUPS}
    for key, _shape, _texture, colors in module.GARMENTS:
        names |= {key, *(f"{key}-{color}" for color in colors[1:])}
    return names


def test_every_photo_has_a_source():
    missing = _files() - set(_records()) - UNKNOWN - _generated()
    assert not missing, f"фото без записи в SOURCES.md: {sorted(missing)}"


def test_crop_points_to_a_recorded_photo():
    """«Обрезка другого кадра» — не источник, если у того кадра записи нет."""
    records = _records()
    orphans = {}
    for name, text in records.items():
        parents = re.findall(r"`([\w-]+)\.webp`", text)
        if "http" not in text and any(parent not in records for parent in parents):
            orphans[name] = parents
    assert not orphans


def test_unknown_list_only_shrinks():
    recorded = set(_records())
    assert not UNKNOWN & recorded, f"источник записан — снять: {sorted(UNKNOWN & recorded)}"
    assert UNKNOWN <= _files(), f"файла нет — снять: {sorted(UNKNOWN - _files())}"
    lost = set(LOST.findall(_sources().split(LOST_HEADING)[1]))
    assert lost == UNKNOWN, f"раздел SOURCES.md и перечень разошлись: {sorted(lost ^ UNKNOWN)}"
    assert len(UNKNOWN) <= UNKNOWN_MAX


def test_generated_set_is_recorded():
    generated = _generated()
    assert generated <= _files(), sorted(generated - _files())
    assert f"Файлы `mode-*.webp` ({len(generated)} шт.)" in _sources()
