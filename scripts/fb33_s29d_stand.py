"""FB-33 стопка 29, волна D (ревью 29-DR): отсчёт акций 29e, корзина с ошибками и контраст тёмных карточек 29f.

Обход `standlib.matrix()` (1440/390 × de/ru × без JS/с JS); на каждой странице — горизонтальный скролл,
`a11y_check` (витрина — 24 px) и ошибки JS.

Стенд-БД — та же, что у `scripts/fb33_s24a_stand.py` (киты tours catering shop) плюс тенант `ptx`:

    DB_NAME=<стенд-БД> uv run python scripts/text_pages_stand.py --setup
    DB_NAME=<стенд-БД> uv run python scripts/fb33_s28b_countdown_stand.py --setup   # акции S28B ptx + ru
    DB_NAME=<стенд-БД> uv run python scripts/fb33_s29d_stand.py --setup  # вопросы корзины shop, тёмные карточки
    DB_NAME=<стенд-БД> DB_CONN_MAX_AGE=0 python manage.py runserver 0.0.0.0:8000 \\
        --settings=config.settings.stand --noreload
    uv run --no-project --with playwright python scripts/fb33_s29d_stand.py <папка>

`--setup` меняет фон карточек `catering` на тёмный — стенд 24a (полоса «Anfrage») гонять ДО него.

Проверки:
* 29e (ptx `/`, `/aktionen/`, деталь акции): без JS — срок «дд.мм. ЧЧ:ММ» без года (текущий год), кнопки нет;
  с JS — подпись «Countdowns der Angebote …» (ru — кириллица); пауза переживает перезагрузку (sessionStorage) и
  на паузе текст стоит; печать — кнопка не видна; reduced-motion — единицы с множественным числом (de «Tage/
  Stunden», ru «дня/часа»), колонка «sec» сегментов скрыта; reduced-motion включён на лету — то же без
  перезагрузки; отсчёты удалены со страницы — кнопка прячется;
* 29f корзина (shop `/warenkorb/`): отправка без имени и обязательных ответов в обход `required` — у полей с
  ошибкой `aria-invalid`, `aria-describedby` на видимый текст ошибки, рамка `border-red-600`, ровно одно
  `autofocus`; пустой обязательный e-mail — не «gültige E-Mail-Adresse»; ответы вопросов в ветке «нет имени»
  сохраняются;
* 29f контраст (catering с тёмным `card_bg`): `<body data-sf-bg-dark>`, приглушённый текст карточек ≥ 4,5:1.
"""

from __future__ import annotations

import re
import subprocess
import sys

import standlib as sl

PORT = re.search(r":(\d+)$", sl.BASE_URL)
PORT = f":{PORT.group(1)}" if PORT else ""
HOST = "http://{}." + sl.BASE_DOMAIN + PORT
DARK_BG = "#1f2937"
#: цвета слоёв 28d/29f — их контраст судит стенд; прочее на тёмной карточке — наблюдение (до 29f)
RL_KEY = ":1:rl:order:127.0.0.1"  # кэш стенда — Redis /2 (`config/settings/stand.py`)
MUTED_INKS = ("#5b6472", "#d1d5db", "#065f46", "#6ee7b7")

SETUP = f"""
from django_tenants.utils import schema_context
from apps.core import form_spec
from apps.tenants import siteconfig
from apps.tenants.models import Tenant
shop = Tenant.objects.get(schema_name="shop")
cfg = siteconfig.normalize(shop.site_config or {{}})
state = form_spec.edit_state(cfg, "checkout")
state["mode"].update({{"email": "req", "phone": "req"}})
state["custom"] = [
    {{"id": "n1", "type": "text", "label": "Allergien", "mode": "req", "label_i18n": {{"ru": "Аллергии"}}}},
    {{"id": "n2", "type": "choice", "label": "Besteck", "mode": "req", "options": ["Ja", "Nein"]}},
    {{"id": "n3", "type": "bool", "label": "Geschenkpapier", "mode": "req"}},
]
form_spec.put(cfg, "checkout", state)
shop.site_config = cfg
if "ru" not in (shop.enabled_locales or []):
    shop.enabled_locales = [*(shop.enabled_locales or ["de"]), "ru"]
shop.save(update_fields=["site_config", "enabled_locales"])
cat = Tenant.objects.get(schema_name="catering")
ccfg = dict(cat.site_config or {{}})
ccfg["site_defaults"] = {{**(ccfg.get("site_defaults") or {{}}), "card_bg": {DARK_BG!r}}}
cat.site_config = ccfg
if "ru" not in (cat.enabled_locales or []):
    cat.enabled_locales = [*(cat.enabled_locales or ["de"]), "ru"]
cat.save(update_fields=["site_config", "enabled_locales"])
print("READY", siteconfig.normalize(cat.site_config)["site_defaults"]["card_bg"])
"""

CYR = re.compile(r"[а-яёіїє]", re.I)
DATE_RE = re.compile(r"\d\d\.\d\d\. \d\d:\d\d")
YEAR_RE = re.compile(r"\d\d\.\d\d\.\d{4}")
FORMS = {
    "de": {
        "d": ("Tag", "Tage", "Tage"),
        "h": ("Stunde", "Stunden", "Stunden"),
        "m": ("Minute", "Minuten", "Minuten"),
    },
    "ru": {
        "d": ("день", "дня", "дней"),
        "h": ("час", "часа", "часов"),
        "m": ("минута", "минуты", "минут"),
    },
}


def _cat(n: int, lang: str) -> int:
    """Индекс формы: 0 — one, 1 — few, 2 — many/other (CLDR для целых)."""
    if lang == "de":
        return 0 if n == 1 else 2
    if n % 10 == 1 and n % 100 != 11:
        return 0
    if 2 <= n % 10 <= 4 and not 12 <= n % 100 <= 14:
        return 1
    return 2


def units_ok(text: str, lang: str) -> bool:
    """«1 Tag 11 Stunden 19 Minuten» / «1 день 11 часов 18 минут»: форма слова — по числу."""
    pairs = re.findall(r"(\d+) (\S+)", text)
    if len(pairs) not in (2, 3) or len(re.findall(r"\S+", text)) != 2 * len(pairs):
        return False
    keys = ("d", "h", "m")[3 - len(pairs) :]
    return all(
        word == FORMS[lang][k][_cat(int(n), lang)] for (n, word), k in zip(pairs, keys, strict=True)
    )


TEXTS = "() => [...document.querySelectorAll('[data-countdown],[data-cd-s]')].map(e => e.textContent).join('|')"


def _setup() -> int:
    run = subprocess.run(
        [sys.executable, "manage.py", "shell", "--settings=config.settings.stand", "-c", SETUP],
        capture_output=True,
        text=True,
        check=False,
    )
    print(run.stdout[-300:], run.stderr[-600:])
    return 0 if "READY" in run.stdout else 1


def _common(rep, page, tag, out, name):
    rep.check(sl.overflow(page) <= 0, f"{tag} {name}: без гор. скролла", code="overflow")
    sl.a11y_check(rep, page, f"{tag} {name}", scope="main", minimum=24)
    sl.shot(page, out, f"{name}_{tag.replace(' ', '_')}")


def _btn_label(page):
    return page.evaluate(
        "() => { const b = document.querySelector('[data-cd-pause]'); return b ? b.textContent.trim() : null; }"
    )


def _label_ok(label, lang, paused):
    if not label:
        return False
    if lang == "de":
        word = "fortsetzen" if paused else "anhalten"
        return label.startswith("Countdowns der Angebote") and label.endswith(word)
    return bool(CYR.search(label))


def countdown(rep, browser, w, h, lang, js, out, paths):
    for name, path in paths:
        tag = f"{w} {lang} {'js' if js else 'nojs'}"
        page = sl.open_page(browser, w, h, js=js, lang=lang)
        resp = page.goto(sl.BASE_URL + path)
        sl.settle(page, js, rep)
        if not rep.check(
            resp is not None and resp.status < 400, f"{tag} {name}: ответ", code="status"
        ):
            page.context.close()
            continue
        if not js:
            rep.check(
                page.locator("[data-cd-pause]").count() == 0,
                f"{tag} {name}: без JS кнопки нет",
                code="29e",
            )
            texts = page.evaluate(
                "() => [...document.querySelectorAll('[data-countdown],[data-cd-nojs]')].map(e => e.textContent.trim())"
            )
            rep.check(
                bool(texts) and all(DATE_RE.search(t) and not YEAR_RE.search(t) for t in texts),
                f"{tag} {name}: срок без JS без года {texts[:2]}",
                code="29e-nojs",
            )
            _common(rep, page, tag, out, f"cd_{name}")
            page.context.close()
            continue
        page.wait_for_timeout(1200)
        label0 = _btn_label(page)
        rep.check(
            _label_ok(label0, lang, False), f"{tag} {name}: подпись «{label0}»", code="29e-label"
        )
        page.locator("[data-cd-pause]").click()
        page.reload()
        page.wait_for_timeout(1200)
        label1 = _btn_label(page)
        rep.check(
            _label_ok(label1, lang, True) and label1 != label0,
            f"{tag} {name}: после перезагрузки на паузе «{label1}»",
            code="29e-session",
        )
        frozen = page.evaluate(TEXTS)
        page.wait_for_timeout(2300)
        rep.check(
            page.evaluate(TEXTS) == frozen,
            f"{tag} {name}: на паузе текст стоит",
            code="29e-session",
        )
        page.locator("[data-cd-pause]").click()  # снять паузу — следующей странице не мешать
        page.emulate_media(media="print")
        rep.check(
            not page.locator("[data-cd-pause]").is_visible(),
            f"{tag} {name}: печать без кнопки",
            code="29e-print",
        )
        page.emulate_media(media="screen")
        # reduced-motion на лету
        page.emulate_media(reduced_motion="reduce")
        page.wait_for_timeout(1300)
        state = page.evaluate(
            """() => ({sec: [...document.querySelectorAll('[data-cd-s]')].map(e => e.offsetParent !== null),
                       other: [...document.querySelectorAll('[data-cd-m]')].map(e => e.offsetParent !== null),
                       texts: [...document.querySelectorAll('[data-countdown]')].map(e => e.textContent.trim())})"""
        )
        if state["sec"]:
            rep.check(
                not any(state["sec"]) and all(state["other"]),
                f"{tag} {name}: reduce — «sec» скрыта, мин. видны",
                code="29e-reduce",
            )
        if state["texts"]:
            ok = all(units_ok(t, lang) for t in state["texts"])
            rep.check(ok, f"{tag} {name}: reduce — единицы {state['texts'][:2]}", code="29e-plural")
        _common(rep, page, tag, out, f"cd_{name}_reduce")
        page.emulate_media(reduced_motion="no-preference")
        # отсчёты ушли со страницы (своп листинга) — кнопка прячется
        page.evaluate(
            "() => document.querySelectorAll('[data-cd],[data-countdown]').forEach(e => e.remove())"
        )
        page.wait_for_timeout(1300)
        rep.check(
            not page.locator("[data-cd-pause]").is_visible(),
            f"{tag} {name}: без отсчётов кнопка скрыта",
            code="29e-hide",
        )
        rep.check(
            not page.js_errors, f"{tag} {name}: без ошибок JS {page.js_errors[:2]}", code="js"
        )
        page.context.close()


def _submit(page, js, rep, qs):
    with page.expect_navigation():
        page.evaluate(
            "() => { const f = document.getElementById('checkout-form'); f.noValidate = true; f.submit(); }"
        )
    sl.settle(page, js, rep)
    return page.evaluate(
        """qs => { const f = document.getElementById('checkout-form'); if (!f) return null;
          const field = n => { const e = f.querySelector(`[name="${n}"]`); if (!e) return null;
            const id = e.getAttribute('aria-describedby'); const m = id && document.getElementById(id);
            return {inv: e.getAttribute('aria-invalid'), msg: m ? m.textContent.trim() : null,
                    vis: !!(m && m.offsetParent !== null), red: e.classList.contains('border-red-600'),
                    val: e.type === 'checkbox' ? e.checked : e.value}; };
          const [a, b, c] = qs;
          return {name: field('name'), email: field('email'), n1: field(a), n2: field(b), n3: field(c),
                  auto: [...f.querySelectorAll('[autofocus]')].map(e => e.name)}; }""",
        qs,
    )


def _err_ok(rep, tag, key, f):
    # рамка — у полей; у чекбокса её нет (признак — aria-invalid и текст ошибки)
    rep.check(
        bool(f)
        and f["inv"] == "true"
        and f["msg"]
        and f["vis"]
        and (f["red"] or isinstance(f["val"], bool)),
        f"{tag} корзина: {key} — aria-invalid, текст ошибки, рамка {f}",
        code="29f-cart",
    )


def cart(rep, browser, w, h, lang, js, out):
    # лимит оформлений — 5 на IP (`orders.public_views.RL_LIMIT`), стенд шлёт 2 на сочетание: снять счётчик стенда
    subprocess.run(["redis-cli", "-n", "2", "del", RL_KEY], capture_output=True, check=False)
    tag = f"{w} {lang} {'js' if js else 'nojs'}"
    page = sl.open_page(browser, w, h, js=js, lang=lang, url=HOST.format("shop"))
    base = HOST.format("shop")
    page.goto(base + "/")
    form = page.query_selector("form[action$='/warenkorb/add/']")
    if not rep.check(form is not None, f"{tag} shop: форма «в корзину»", code="setup"):
        page.context.close()
        return
    with page.expect_navigation():
        page.evaluate("f => f.submit()", form)
    page.goto(base + "/warenkorb/")
    sl.settle(page, js, rep)
    if not rep.check(
        page.query_selector("#checkout-form") is not None,
        f"{tag} корзина: форма заказа",
        code="setup",
    ):
        page.context.close()
        return
    # без имени, e-mail пуст, n1 заполнен (не должен потеряться), n2/n3 пусты — в обход required
    page.evaluate(
        """() => { const f = document.getElementById('checkout-form');
          f.querySelectorAll('[required]').forEach(e => e.removeAttribute('required'));
          f.noValidate = true;
          const set = (n, v) => { const e = f.querySelector(`[name="${n}"]`); if (e) e.value = v; };
          const qs = [...new Set([...f.querySelectorAll('[name^="q"]')].map(e => e.name)
                      .filter(n => /^q\\d+$/.test(n)))];
          set('name', ''); set('email', ''); set('phone', '0212 123'); set(qs[0], 'Nüsse');
          if (f.querySelector(`[name="${qs[1]}"]`)) f.querySelector(`[name="${qs[1]}"]`).value = '';
          window.name = qs.join(','); }"""
    )
    qs = page.evaluate("() => window.name").split(",")
    if not rep.check(len(qs) == 3, f"{tag} корзина: три вопроса {qs}", code="setup"):
        page.context.close()
        return
    info = _submit(page, js, rep, qs)
    if not rep.check(
        info is not None, f"{tag} корзина: после отказа форма на месте", code="29f-cart"
    ):
        page.context.close()
        return
    # круг 1 — «нет имени»: ошибка только у имени, ответы вопросов не теряются
    _err_ok(rep, tag, "name", info["name"])
    rep.check(
        info["n1"] and info["n1"]["val"] == "Nüsse",
        f"{tag} корзина: ответ {qs[0]} сохранён",
        code="29f-cart",
    )
    rep.check(info["auto"] == ["name"], f"{tag} корзина: autofocus {info['auto']}", code="29f-cart")
    # круг 2 — имя есть: e-mail пуст и вопросы 2–3 не отвечены
    page.evaluate(
        "() => { const f = document.getElementById('checkout-form');"
        " f.querySelectorAll('[required]').forEach(e => e.removeAttribute('required'));"
        " f.querySelector('[name=name]').value = 'Stand Gast'; }"
    )
    info = _submit(page, js, rep, qs)
    if not rep.check(info is not None, f"{tag} корзина: круг 2 — форма на месте", code="29f-cart"):
        page.context.close()
        return
    for key in ("email", "n2", "n3"):
        _err_ok(rep, tag, key, info[key])
    em = (info["email"] or {}).get("msg") or ""
    rep.check(
        "gültige" not in em and "корректн" not in em,
        f"{tag} корзина: пустой e-mail — «{em}»",
        code="29f-cart",
    )
    rep.check(
        info["n1"] and info["n1"]["val"] == "Nüsse" and info["n1"]["inv"] is None,
        f"{tag} корзина: {qs[0]} сохранён и без ошибки",
        code="29f-cart",
    )
    rep.check(
        info["auto"] == ["email"],
        f"{tag} корзина: круг 2 autofocus {info['auto']}",
        code="29f-cart",
    )
    if lang == "ru":
        msgs = " ".join((info[k] or {}).get("msg") or "" for k in ("email", "n2", "n3"))
        rep.check(
            bool(CYR.search(msgs)) and "Please" not in msgs,
            f"{tag} корзина: ошибки по-русски «{msgs[:90]}»",
            code="i18n",
        )
    _common(rep, page, tag, out, "cart_err")
    rep.check(not page.js_errors, f"{tag} корзина: без ошибок JS {page.js_errors[:2]}", code="js")
    page.context.close()


def contrast(rep, browser, w, h, lang, js, out):
    tag = f"{w} {lang} {'js' if js else 'nojs'}"
    page = sl.open_page(browser, w, h, js=js, lang=lang, url=HOST.format("catering"))
    for path in ("/", "/sortiment/", "/aktionen/"):
        resp = page.goto(HOST.format("catering") + path)
        sl.settle(page, js, rep)
        if resp is None or resp.status >= 400:
            rep.note(f"{tag} catering{path}: ответ {resp.status if resp else None}")
            continue
        dark = page.evaluate("() => document.body.hasAttribute('data-sf-bg-dark')")
        rep.check(dark, f"{tag} catering{path}: data-sf-bg-dark", code="29f-contrast")
        found, _ = sl.low_contrast(page, "main")
        muted = [x for x in found if any(c in x for c in MUTED_INKS)]
        rest = [x for x in found if x not in muted]
        rep.check(
            not muted,
            f"{tag} catering{path}: приглушённый/зелёный ≥ 4,5:1 {muted[:3]}",
            code="29f-contrast",
        )
        if rest:
            rep.note(
                f"{tag} catering{path}: прочий текст на тёмной карточке < 4,5:1 (до 29f) {rest[:2]}"
            )
        rep.check(
            sl.overflow(page) <= 0, f"{tag} catering{path}: без гор. скролла", code="overflow"
        )
    sl.shot(page, out, f"dark_{tag.replace(' ', '_')}")
    page.context.close()


def main(out):
    rep = sl.Report()
    with sl.launch() as browser:
        probe = sl.open_page(browser, 1440, 900, js=False, lang="de")
        probe.goto(sl.BASE_URL + "/aktionen/")
        detail = probe.evaluate(
            "() => { const a = document.querySelector('a[href*=\"/p/\"]'); return a ? a.getAttribute('href') : ''; }"
        )
        probe.context.close()
        rep.check(bool(detail), f"деталь акции ptx ({detail})", code="setup")
        paths = [("home", "/"), ("aktionen", "/aktionen/")] + (
            [("detail", detail)] if detail else []
        )
        for w, h, lang, js in sl.matrix():
            countdown(rep, browser, w, h, lang, js, out, paths)
            cart(rep, browser, w, h, lang, js, out)
            contrast(rep, browser, w, h, lang, js, out)
    rep.finish("FB-33 29-DR")


if __name__ == "__main__":
    if sys.argv[1:] == ["--setup"]:
        sys.exit(_setup())
    main(sys.argv[1] if len(sys.argv) > 1 else "stand_s29d")
