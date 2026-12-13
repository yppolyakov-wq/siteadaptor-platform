"""FB-33 стопка 21, срез 21c1: приёмник «Rückruf» и партиал `_block_rueckruf.html`.

Замки краевых случаев среза (план §5 «21c», бриф 21-2):
длина ввода — ошибка формы, не 500; пустые поля; `next` — только свой чистый путь;
возврат на исходную страницу с якорем блока; лимит — страница, а не голый 429;
модуль выключен — 404; GET; повторная отправка; id полей от id блока; сообщения —
внутри блока; состояние возврата — подписанная одноразовая кука без записи в сессию;
ответ с формой не попадает в кэш страниц.
"""

import re
import uuid
from pathlib import Path

import pytest
from django.contrib.messages import get_messages
from django.contrib.messages.middleware import MessageMiddleware
from django.contrib.sessions.middleware import SessionMiddleware
from django.core import signing
from django.core.cache import cache
from django.http import Http404
from django.template.loader import render_to_string
from django.test import RequestFactory

from apps.jobs import public_views
from apps.jobs.models import Job
from apps.tenants.tests.factories import TenantFactory

pytestmark = pytest.mark.django_db

Customer = Job._meta.get_field("customer").related_model

ROOT = Path(__file__).resolve().parents[3]
PARTIAL = "storefront/sections/_block_rueckruf.html"
PARTIAL_PATH = ROOT / "templates" / PARTIAL
ANFRAGE_PATH = ROOT / "templates/storefront/anfrage.html"
HOST = "testserver"


def _tenant(**kwargs):
    kwargs.setdefault("disabled_modules", [])  # jobs активен
    return TenantFactory.build(**kwargs)


def _ip() -> str:
    """Свой IP на запрос или тест: счётчик лимита живёт в общем кэше дольше прогона."""
    return f"10.{uuid.uuid4().int % 250}.{uuid.uuid4().int % 250}.{uuid.uuid4().int % 250}"


def _req(method="post", path="/rueckruf/", data=None, tenant=None, cookies=None, ip=None):
    request = getattr(RequestFactory(), method)(path, dict(data or {}))
    request.META["REMOTE_ADDR"] = ip or _ip()
    request.COOKIES.update(cookies or {})
    SessionMiddleware(lambda r: None).process_request(request)
    MessageMiddleware(lambda r: None).process_request(request)
    request.tenant = tenant if tenant is not None else _tenant()
    return request


def _flash(resp) -> dict:
    """Кука возврата из ответа приёмника — как куки следующего запроса."""
    name = public_views.RUECKRUF_COOKIE
    morsel = resp.cookies.get(name)
    return {name: morsel.value} if morsel is not None and morsel.value else {}


def _state(resp, block_id="", path="/anfrage/") -> dict:
    """Состояние блока на странице, куда вернул приёмник."""
    return public_views.rueckruf_state(_req("get", path, cookies=_flash(resp)), block_id)


def _render(block_id="", cookies=None, path="/anfrage/", **ctx) -> str:
    request = _req("get", path, cookies=cookies)
    return render_to_string(PARTIAL, {"block_id": block_id, **ctx}, request=request)


GOOD = {"name": "Herr B", "phone": "0151 222"}


@pytest.fixture(autouse=True)
def _forget_repeat_marks(monkeypatch):
    """Отметки повтора живут в общем кэше (настоящий Redis) 30 с и пережили бы тест: повторный
    прогон за это время падал бы. Ключи, которые тест строил, — снимаются по его концу."""
    keys: list[str] = []
    real = public_views._rueckruf_repeat_key

    def spy(*args, **kwargs):
        key = real(*args, **kwargs)
        keys.append(key)
        return key

    monkeypatch.setattr(public_views, "_rueckruf_repeat_key", spy)
    yield
    cache.delete_many(keys)


# ───────── потолки длины = max_length модели ─────────


def test_ceilings_equal_model_max_length():
    assert public_views.RUECKRUF_NAME_MAX == Customer._meta.get_field("name").max_length
    assert public_views.RUECKRUF_PHONE_MAX == Customer._meta.get_field("phone").max_length
    assert public_views.RUECKRUF_TIME_MAX == 100


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("name", "N" * 201),
        ("phone", "0" * 41),
        ("best_time", "t" * 101),
    ],
)
def test_too_long_input_is_form_error_not_500(field, value):
    data = {**GOOD, "best_time": "abends", field: value}
    resp = public_views.rueckruf(_req(data=data))
    assert resp.status_code == 302
    assert not Job.objects.exists() and not Customer.objects.exists()
    state = _state(resp)
    assert field in state["errors"] and not state["ok"]
    # введённое возвращается (в пределах потолка), остальные поля — как ввели
    other = "phone" if field == "name" else "name"
    assert state["values"][other] == data[other]
    assert state["values"][field] and len(state["values"][field]) <= len(value)
    # текст ошибки называет потолок
    limit = {"name": 200, "phone": 40, "best_time": 100}[field]
    assert str(limit) in state["errors"][field]


def test_null_character_is_form_error_not_500():
    resp = public_views.rueckruf(_req(data={"name": "A\x00B", "phone": "0151"}))
    assert resp.status_code == 302 and not Job.objects.exists()
    assert "name" in _state(resp)["errors"]


def test_email_is_not_a_form_field_and_never_links_foreign_customer():
    """Поля e-mail в партиале нет: подделанный POST не привязывает лид к чужому клиенту CRM."""
    assert "email" not in public_views.RueckrufForm.base_fields
    victim = Customer.objects.create(name="Opfer", email="opfer@test.de", phone="0")
    resp = public_views.rueckruf(_req(data={**GOOD, "email": "opfer@test.de"}))
    assert resp.status_code == 302
    job = Job.objects.get()
    assert job.customer_id != victim.pk
    assert job.customer.email == ""
    assert Customer.objects.get(pk=victim.pk).phone == "0"


# ───────── пустые поля ─────────


@pytest.mark.parametrize(
    "data", [{}, {"name": "Nur Name"}, {"phone": "0151"}, {"name": " ", "phone": " "}]
)
def test_empty_fields_make_no_lead(data):
    resp = public_views.rueckruf(_req(data=data))
    assert resp.status_code == 302 and not Job.objects.exists()


def test_empty_phone_returns_entered_name_and_phone_message():
    resp = public_views.rueckruf(_req(data={"name": "Nur Name"}))
    state = _state(resp)
    assert state["values"]["name"] == "Nur Name"
    assert set(state["errors"]) == {"phone"}
    assert state["errors"]["phone"] == "Bitte geben Sie Ihre Telefonnummer an."


# ───────── next: только свой чистый путь ─────────

BAD_NEXT = [
    "",
    "//evil.example",
    "\\\\evil.example",
    "/\\evil.example",
    "https://evil.example/",
    "http://testserver.evil.example/",
    "javascript:alert(1)",
    "evil",
    "/kontakt/?x=1",
    "/kontakt/#top",
    "/kontakt/\r\nSet-Cookie: a=b",
    " /kontakt/ x",
    "/" + "a" * 300 + "/",
    "/%2f%2fevil.example",
    "/%5cevil",
]


@pytest.mark.parametrize("nxt", BAD_NEXT)
@pytest.mark.parametrize("data", [GOOD, {"name": "ohne Telefon"}])
def test_bad_next_falls_back_to_anfrage(nxt, data):
    resp = public_views.rueckruf(_req(data={**data, "next": nxt}))
    assert resp.status_code == 302
    assert resp["Location"].split("#")[0] == "/anfrage/"


@pytest.mark.parametrize("data", [GOOD, {"name": "ohne Telefon"}])
def test_post_from_other_page_returns_to_it_with_block_anchor(data):
    resp = public_views.rueckruf(_req(data={**data, "next": "/kontakt/", "block": "b7"}))
    assert resp["Location"] == "/kontakt/#rueckruf-b7"


def test_default_return_carries_block_anchor():
    resp = public_views.rueckruf(_req(data=GOOD))
    assert resp["Location"] == "/anfrage/#rueckruf"


@pytest.mark.parametrize("bid", ["a b", "x" * 41, "<script>", "b7#x", "../x"])
def test_garbage_block_id_is_dropped(bid):
    resp = public_views.rueckruf(_req(data={**GOOD, "block": bid}))
    assert resp["Location"] == "/anfrage/#rueckruf"
    assert _state(resp)["ok"]


# ───────── лимит ─────────


def test_rate_limit_is_page_with_message_and_keeps_input():
    ip, t = _ip(), _tenant()
    for _ in range(public_views.RL_LIMIT):
        public_views.rueckruf(_req(data=GOOD, ip=ip, tenant=t))
    made = Job.objects.count()
    data = {"name": "Frau Sechs", "phone": "0170 6", "best_time": "morgens", "next": "/kontakt/"}
    resp = public_views.rueckruf(_req(data=data, ip=ip, tenant=t))
    assert resp.status_code == 302 and resp["Location"] == "/kontakt/#rueckruf"
    assert Job.objects.count() == made
    state = _state(resp, path="/kontakt/")
    assert state["limited"] and not state["ok"]
    assert state["values"] == {"name": "Frau Sechs", "phone": "0170 6", "best_time": "morgens"}
    # кука одноразовая — страницу рисуем по ответу на следующую отправку
    resp = public_views.rueckruf(_req(data=data, ip=ip, tenant=t))
    html = _render(cookies=_flash(resp), path="/kontakt/")
    assert (
        'role="alert"' in html
        and "Zu viele Anfragen. Bitte versuchen Sie es später noch einmal." in html
    )
    assert 'value="Frau Sechs"' in html and 'value="0170 6"' in html


# ───────── модуль, GET, приманка ─────────


@pytest.mark.parametrize("method", ["get", "post"])
def test_module_off_is_404(method):
    request = _req(method, data=GOOD, tenant=_tenant(disabled_modules=["jobs"]))
    with pytest.raises(Http404):
        public_views.rueckruf(request)
    assert not Job.objects.exists()


def test_get_redirects_to_anfrage_without_lead():
    resp = public_views.rueckruf(_req("get", data=GOOD))
    assert resp.status_code == 302 and resp["Location"] == "/anfrage/#rueckruf"
    assert not Job.objects.exists() and not resp.cookies


def test_honeypot_makes_no_lead_and_no_state():
    resp = public_views.rueckruf(_req(data={**GOOD, "website": "http://spam"}))
    assert resp.status_code == 302 and not Job.objects.exists() and not resp.cookies


# ───────── успех ─────────


def test_success_makes_one_lead_and_state_without_personal_data():
    data = {**GOOD, "best_time": "nach 17 Uhr", "next": "/kontakt/", "block": "b7"}
    resp = public_views.rueckruf(_req(data=data))
    job = Job.objects.get()
    assert job.customer.phone == "0151 222" and "nach 17 Uhr" in job.description
    payload = signing.loads(
        resp.cookies[public_views.RUECKRUF_COOKIE].value, salt=public_views.RUECKRUF_SALT
    )
    assert "Herr B" not in repr(payload) and "0151" not in repr(payload)
    assert "values" not in payload and "errors" not in payload
    state = _state(resp, "b7", "/kontakt/")
    assert state["ok"] and not state["values"] and not state["errors"]


def test_result_is_not_a_django_message():
    """Сообщение живёт в блоке: общий список сообщений страницы его не дублирует."""
    for data in (GOOD, {"name": "ohne Telefon"}):
        request = _req(data=data)
        public_views.rueckruf(request)
        assert not list(get_messages(request))


def test_double_submit_makes_one_lead():
    """Ответ 25: то же имя и телефон на том же бизнесе в течение 30 с — один лид, второй
    POST получает тот же «Danke». (21c2: бизнес у обоих запросов один — как у двойного клика;
    прежний текст замка брал по новому бизнесу на запрос.)"""
    ip, t = _ip(), _tenant()
    public_views.rueckruf(_req(data=GOOD, ip=ip, tenant=t))
    resp = public_views.rueckruf(_req(data=GOOD, ip=ip, tenant=t))
    assert Job.objects.count() == 1
    assert _state(resp)["ok"] is True


def test_double_submit_ignores_case_and_spaces_but_not_other_people():
    t = _tenant()
    public_views.rueckruf(_req(data=GOOD, tenant=t))
    public_views.rueckruf(_req(data={"name": " herr b ", "phone": "0151222"}, tenant=t))
    assert Job.objects.count() == 1
    public_views.rueckruf(_req(data={**GOOD, "phone": "0151 333"}, tenant=t))
    public_views.rueckruf(_req(data={**GOOD, "name": "Frau C"}, tenant=t))
    public_views.rueckruf(_req(data=GOOD))  # другой бизнес
    assert Job.objects.count() == 4


def test_double_submit_window_is_30_seconds_and_ends(monkeypatch):
    """Окно — то, что реально передано кэшу (таймаут `cache.add`), а не константа в тесте."""
    t = _tenant()
    key = public_views._rueckruf_repeat_key(t, GOOD["name"], GOOD["phone"])
    timeouts = []
    real = public_views.cache.add

    def spy(k, value, timeout=None, *a, **kw):
        if k == key:
            timeouts.append(timeout)
        return real(k, value, timeout, *a, **kw)

    monkeypatch.setattr(public_views.cache, "add", spy)
    public_views.rueckruf(_req(data=GOOD, tenant=t))
    assert timeouts == [30]
    cache.delete(key)  # окно вышло
    public_views.rueckruf(_req(data=GOOD, tenant=t))
    assert Job.objects.count() == 2


def test_double_submit_mark_keeps_no_personal_data():
    t = _tenant()
    key = public_views._rueckruf_repeat_key(t, GOOD["name"], GOOD["phone"])
    assert GOOD["name"] not in key and "0151" not in key and len(key) < 120


def test_failed_lead_frees_the_repeat_mark(monkeypatch):
    """Сбой записи лида: отметка повтора снята — повторная отправка создаёт лид."""
    t = _tenant()
    real = public_views.services.create_job

    def boom(**k):
        raise RuntimeError("db down")

    monkeypatch.setattr(public_views.services, "create_job", boom)
    with pytest.raises(RuntimeError):
        public_views.rueckruf(_req(data=GOOD, tenant=t))
    monkeypatch.setattr(public_views.services, "create_job", real)
    public_views.rueckruf(_req(data=GOOD, tenant=t))
    assert Job.objects.count() == 1


def _own_good() -> dict:
    """Свой телефон на тест: отметка повтора живёт в общем кэше дольше прогона, а имена
    схем `TenantFactory` в новом прогоне повторяются."""
    return {"name": "Herr B", "phone": f"0151 {uuid.uuid4().int % 10**8}"}


def test_second_click_during_a_failing_write_is_not_thanked(monkeypatch):
    """Ревью 21c2 (HIGH): двойной клик — второй POST приходит, пока первый ещё внутри
    `create_job`; первый падает. Второй не отвечает «Danke» (лид потерян бы молча): честная
    ошибка формы с введённым."""
    monkeypatch.setattr(public_views, "RUECKRUF_PENDING_WAIT", 0.2)
    ip, t, data = _ip(), _tenant(), _own_good()
    seen = {}

    def boom(**k):
        seen["resp"] = public_views.rueckruf(_req(data=data, ip=ip, tenant=t))
        raise RuntimeError("db down")

    monkeypatch.setattr(public_views.services, "create_job", boom)
    with pytest.raises(RuntimeError):
        public_views.rueckruf(_req(data=data, ip=ip, tenant=t))
    state = _state(seen["resp"])
    assert state["ok"] is False and state["failed"] is True
    assert state["values"] == data
    assert not Job.objects.exists()


def test_second_click_waits_for_the_first_and_thanks_once_it_is_done(monkeypatch):
    """Первый запрос дописал лид, пока второй ждал: второй — «Danke», второго лида нет."""
    t, data = _tenant(), _own_good()
    key = public_views._rueckruf_repeat_key(t, data["name"], data["phone"])
    cache.set(key, "pending", 30)
    monkeypatch.setattr(public_views.time, "sleep", lambda s: cache.set(key, "done", 30))
    resp = public_views.rueckruf(_req(data=data, tenant=t))
    assert _state(resp)["ok"] is True
    assert not Job.objects.exists()
    cache.delete(key)  # отметка живёт в общем кэше дольше прогона


def test_second_click_sees_the_mark_dropped_and_gets_an_honest_error(monkeypatch):
    t, data = _tenant(), _own_good()
    key = public_views._rueckruf_repeat_key(t, data["name"], data["phone"])
    cache.set(key, "pending", 30)
    monkeypatch.setattr(public_views.time, "sleep", lambda s: cache.delete(key))
    resp = public_views.rueckruf(_req(data=data, tenant=t))
    html = _render(cookies=_flash(resp))  # кука итога одноразовая: читает её только показ
    assert "Etwas ist schiefgelaufen" in html or "Something went wrong" in html
    assert 'value="Herr B"' in html and f'value="{data["phone"]}"' in html
    assert 'role="alert"' in html and "Thank you" not in html and "Danke" not in html


def test_pending_wait_is_short():
    assert 0 < public_views.RUECKRUF_PENDING_WAIT <= 2


def test_repeat_mark_failure_still_makes_the_lead(monkeypatch, caplog):
    """Кэш недоступен: лид важнее защиты от повтора."""

    class Down:
        def __getattr__(self, name):
            raise ConnectionError("redis down")

    monkeypatch.setattr(public_views, "cache", Down())
    with caplog.at_level("WARNING"):
        resp = public_views.rueckruf(_req(data=GOOD))
    assert Job.objects.count() == 1 and resp.status_code == 302
    assert "rueckruf" in caplog.text


def test_repeat_with_another_best_time_is_a_correction_and_makes_a_second_lead():
    """Ревью 21c2 (MEDIUM): тот же человек поправил «удобное время» в 30 с — это уже другая
    форма: второй лид, а не молчаливое «Danke» с потерянным исправлением."""
    ip, t, data = _ip(), _tenant(), _own_good()
    public_views.rueckruf(_req(data={**data, "best_time": "Mo 9 Uhr"}, ip=ip, tenant=t))
    public_views.rueckruf(_req(data={**data, "best_time": "Di 14 Uhr"}, ip=ip, tenant=t))
    assert Job.objects.count() == 2


def test_repeat_with_the_same_best_time_makes_one_lead():
    ip, t, data = _ip(), _tenant(), _own_good()
    public_views.rueckruf(_req(data={**data, "best_time": "Mo 9 Uhr"}, ip=ip, tenant=t))
    resp = public_views.rueckruf(_req(data={**data, "best_time": " mo  9 UHR "}, ip=ip, tenant=t))
    assert Job.objects.count() == 1 and _state(resp)["ok"] is True


def test_absorbed_repeat_is_logged_without_personal_data(caplog):
    ip, t, data = _ip(), _tenant(), _own_good()
    public_views.rueckruf(_req(data=data, ip=ip, tenant=t))
    with caplog.at_level("INFO", logger=public_views.logger.name):
        public_views.rueckruf(_req(data=data, ip=ip, tenant=t))
    records = [r for r in caplog.records if "поглощён" in r.getMessage()]
    assert len(records) == 1
    text = records[0].getMessage()
    assert data["name"] not in text and data["phone"] not in text


def test_same_block_twice_in_one_request_draws_one_form():
    """Хвост 1: блок без id (и любой повтор id) второй раз форму не рисует — id полей на
    странице не повторяются."""
    for bid in ("", "b1"):
        request = _req("get", "/kontakt/")
        first = render_to_string(PARTIAL, {"block_id": bid}, request=request)
        second = render_to_string(PARTIAL, {"block_id": bid}, request=request)
        assert "data-callback" in first and second.strip() == ""
    request = _req("get", "/kontakt/")
    html = "".join(
        render_to_string(PARTIAL, {"block_id": bid}, request=request) for bid in ("", "b1", "b2")
    )
    ids = re.findall(r'\bid="([^"]+)"', html)
    assert html.count("data-callback") == 3 and len(ids) == len(set(ids))


def test_title_and_message_ids_never_meet_a_block_anchor():
    """Хвост 2: id заголовка и сообщения не совпадают с якорем другого блока (блок с id
    `title` или `msg` рядом с блоком страницы «Anfrage»)."""
    anchor = re.compile(r"rueckruf(-[A-Za-z0-9_-]{1,40})?")
    for bid in ("", "title", "msg", "b1-title"):
        state = public_views.rueckruf_state(_req("get", "/kontakt/"), bid)
        for sub in (state["title_id"], state["msg_id"]):
            assert sub.startswith(state["anchor"]) and not anchor.fullmatch(sub), sub
    request = _req("get", "/kontakt/")
    html = "".join(
        render_to_string(PARTIAL, {"block_id": bid}, request=request)
        for bid in ("", "title", "msg")
    )
    ids = re.findall(r'\bid="([^"]+)"', html)
    assert len(ids) == len(set(ids))
    for labelled in re.findall(r'aria-labelledby="([^"]+)"', html):
        assert ids.count(labelled) == 1


@pytest.mark.parametrize("how", ["query", "context"])
def test_preview_neither_shows_nor_consumes_the_outcome(how):
    """Хвост 3: предпросмотр Студии и «Vorschau» окна итог не показывает и куку не тратит —
    посетитель (или владелец на настоящей витрине) увидит его после."""
    resp = public_views.rueckruf(_req(data={**GOOD, "block": "b1", "next": "/kontakt/"}))
    cookies = _flash(resp)
    if how == "query":
        request = _req("get", "/kontakt/", data={"preview": "1"}, cookies=cookies)
        html = render_to_string(PARTIAL, {"block_id": "b1"}, request=request)
    else:
        request = _req("get", "/kontakt/", cookies=cookies)
        html = render_to_string(PARTIAL, {"block_id": "b1", "is_preview": True}, request=request)
    assert "data-callback" in html and 'role="status"' not in html
    assert _state(resp, "b1", "/kontakt/")["ok"] is True  # настоящая витрина — итог на месте


# ───────── кука возврата ─────────


def test_state_cookie_attributes(settings):
    settings.SESSION_COOKIE_SECURE = True
    resp = public_views.rueckruf(_req(data={"name": "ohne Telefon"}))
    morsel = resp.cookies[public_views.RUECKRUF_COOKIE]
    assert morsel["httponly"] and morsel["secure"]
    assert morsel["samesite"] == "Lax" and morsel["path"] == "/"
    assert morsel["max-age"] == public_views.RUECKRUF_COOKIE_AGE == 120
    settings.SESSION_COOKIE_SECURE = False
    resp = public_views.rueckruf(_req(data={"name": "ohne Telefon"}))
    assert not resp.cookies[public_views.RUECKRUF_COOKIE]["secure"]


def test_state_cookie_holds_only_fields_and_codes_under_ceiling():
    data = {"name": "Ж" * 500, "phone": "1" * 500, "email": "ж" * 500, "best_time": "ч" * 500}
    resp = public_views.rueckruf(_req(data=data))
    raw = resp.cookies[public_views.RUECKRUF_COOKIE].value
    assert len(raw) < 3800  # влезает в одну куку браузера
    payload = signing.loads(raw, salt=public_views.RUECKRUF_SALT)
    assert set(payload) <= {"bid", "nonce", "code", "values", "errors"}
    assert set(payload["values"]) <= {"name", "phone", "best_time"}
    assert len(payload["values"]["name"]) <= public_views.RUECKRUF_NAME_MAX
    assert len(payload["values"]["phone"]) <= public_views.RUECKRUF_PHONE_MAX
    assert "email" not in payload["values"]
    assert len(payload["values"]["best_time"]) <= public_views.RUECKRUF_TIME_MAX
    # ошибки — коды и числа, текста сообщений в куке нет
    for err in payload["errors"].values():
        code, shown = err
        assert re.fullmatch(r"[a-z_]+", code) and isinstance(shown, int)


@pytest.mark.parametrize("kind", ["garbage", "tampered", "foreign_salt", "expired", "wrong_shape"])
def test_broken_cookie_is_silently_empty(kind, monkeypatch):
    resp = public_views.rueckruf(_req(data={"name": "ohne Telefon"}))
    good = resp.cookies[public_views.RUECKRUF_COOKIE].value
    if kind == "garbage":
        value = "%%% не кука"
    elif kind == "tampered":
        value = good[:-2] + ("AA" if not good.endswith("AA") else "BB")
    elif kind == "foreign_salt":
        value = signing.dumps({"bid": "", "code": "ok", "nonce": "n"}, salt="чужая-соль")
    elif kind == "wrong_shape":
        value = signing.dumps(["список", 1], salt=public_views.RUECKRUF_SALT)
    else:
        value = good
        monkeypatch.setattr(public_views, "RUECKRUF_COOKIE_AGE", -1)
    state = public_views.rueckruf_state(
        _req("get", "/anfrage/", cookies={public_views.RUECKRUF_COOKIE: value}), ""
    )
    assert not state["ok"] and not state["limited"]
    assert not state["errors"] and not state["values"]
    # и страница рисуется
    assert "data-callback" in _render(cookies={public_views.RUECKRUF_COOKIE: value})


def test_state_is_one_time():
    resp = public_views.rueckruf(_req(data={"name": "Einmal"}))
    assert _state(resp)["values"]["name"] == "Einmal"
    again = _state(resp)
    assert not again["values"] and not again["errors"]


def test_one_time_mark_is_written_only_for_valid_cookie(monkeypatch):
    """Отметка «прочитано» в кэше — только по действительной куке своего блока,
    а не на каждого посетителя и не на битую или чужую подпись."""
    from django.core.cache import cache

    added = []
    real = cache.add
    monkeypatch.setattr(
        cache, "add", lambda key, *a, **kw: added.append(key) or real(key, *a, **kw)
    )
    name = public_views.RUECKRUF_COOKIE
    public_views.rueckruf_state(_req("get", "/anfrage/"), "")
    public_views.rueckruf_state(_req("get", "/anfrage/", cookies={name: "мусор"}), "")
    foreign = signing.dumps({"bid": "", "code": "ok", "nonce": "n"}, salt="чужая-соль")
    public_views.rueckruf_state(_req("get", "/anfrage/", cookies={name: foreign}), "")
    resp = public_views.rueckruf(
        _req(data={"name": "ohne Telefon", "block": "b2", "next": "/kontakt/"})
    )
    added.clear()  # лимит приёмника тоже зовёт cache.add
    _state(resp, "b1")  # чужой блок
    assert not added
    assert _state(resp, "b2")["errors"]
    assert len(added) == 1


def test_state_goes_only_to_its_block():
    resp = public_views.rueckruf(_req(data={"name": "Für b2", "block": "b2", "next": "/kontakt/"}))
    assert not _state(resp, "b1")["errors"]  # чужой блок не видит и не гасит
    assert not _state(resp, "")["errors"]
    assert _state(resp, "b2")["values"]["name"] == "Für b2"


def test_state_reader_does_not_touch_session():
    request = _req("get", "/anfrage/")
    public_views.rueckruf_state(request, "")
    assert not request.session.accessed
    resp = public_views.rueckruf(post := _req(data={"name": "ohne Telefon"}))
    assert not post.session.modified  # аноним не получает сессию ради сообщения
    request = _req("get", "/anfrage/", cookies=_flash(resp))
    public_views.rueckruf_state(request, "")
    assert not request.session.accessed and not request.session.modified


# ───────── партиал: id, сообщения, доступность ─────────


def test_partial_ids_come_from_block_id():
    one, two = _render("b1"), _render("b2")
    ids1, ids2 = set(re.findall(r'\bid="([^"]+)"', one)), set(re.findall(r'\bid="([^"]+)"', two))
    assert ids1 and ids2 and not ids1 & ids2
    assert "rueckruf-b1" in ids1 and "id_rc_b1_name" in ids1
    for html, ids in ((one, ids1), (two, ids2)):
        fors = set(re.findall(r'\bfor="([^"]+)"', html))
        assert fors and fors <= ids
        assert len(re.findall(r'\bid="', html)) == len(ids)  # без дублей внутри блока


def test_partial_without_block_keeps_legacy_ids_and_posts_back_to_page():
    html = _render(path="/anfrage/")
    for legacy in ('id="id_rc_name"', 'id="id_rc_phone"', 'id="id_rc_time"', 'id="rueckruf"'):
        assert legacy in html
    assert 'action="/rueckruf/"' in html and 'method="post"' in html
    assert '<input type="hidden" name="next" value="/anfrage/">' in html
    assert '<input type="hidden" name="block" value="">' in html
    assert "csrfmiddlewaretoken" in html
    html = _render("b7", path="/kontakt/")
    assert '<input type="hidden" name="next" value="/kontakt/">' in html
    assert '<input type="hidden" name="block" value="b7">' in html


def test_partial_maxlength_equals_ceilings():
    html = _render()
    assert f'name="name" type="text" required maxlength="{public_views.RUECKRUF_NAME_MAX}"' in html
    assert f'type="tel" required maxlength="{public_views.RUECKRUF_PHONE_MAX}"' in html
    assert f'name="best_time" type="text" maxlength="{public_views.RUECKRUF_TIME_MAX}"' in html


def test_error_is_inside_block_as_alert_and_tied_to_field():
    resp = public_views.rueckruf(
        _req(data={"name": 'Nur "Name" <b>', "block": "b7", "next": "/kontakt/"})
    )
    html = _render("b7", cookies=_flash(resp))
    block = html[html.index('id="rueckruf-b7"') :]
    assert 'role="alert"' in block and 'role="status"' not in block
    assert "Bitte geben Sie Ihre Telefonnummer an." in block
    # ошибка привязана к полю, поле помечено; поле без ошибки — нет
    err_id = re.search(r'<[^>]*\bid="(id_rc_b7_phone_err)"', block).group(1)
    phone = re.search(r'<input[^>]*name="phone"[^>]*>', block).group(0)
    assert 'aria-invalid="true"' in phone and f'aria-describedby="{err_id}"' in phone
    name = re.search(r'<input[^>]*name="name"[^>]*>', block).group(0)
    assert "aria-invalid" not in name
    # введённое возвращено и экранировано
    assert 'value="Nur &quot;Name&quot; &lt;b&gt;"' in name and "<b>" not in name


def test_success_is_inside_block_as_status():
    resp = public_views.rueckruf(_req(data={**GOOD, "block": "b7", "next": "/kontakt/"}))
    html = _render("b7", cookies=_flash(resp))
    assert 'role="status"' in html and 'role="alert"' not in html
    assert "Vielen Dank! Wir rufen Sie in Kürze zurück." in html
    assert "aria-invalid" not in html and 'value="Herr B"' not in html


def test_plain_partial_has_no_message_and_no_state_markup():
    html = _render()
    assert 'role="alert"' not in html and 'role="status"' not in html
    assert "aria-invalid" not in html and "aria-describedby" not in html


def _outcome_html(kind: str, block_id: str) -> str:
    """Блок после возврата приёмника с итогом `ok` / `invalid` / `limited`."""
    data = {**GOOD, "block": block_id, "next": "/kontakt/"}
    if kind == "invalid":
        data = {"name": "ohne Telefon", "block": block_id, "next": "/kontakt/"}
    ip, t = _ip(), _tenant()
    if kind == "limited":
        for _ in range(public_views.RL_LIMIT):
            public_views.rueckruf(_req(data=GOOD, ip=ip, tenant=t))
    resp = public_views.rueckruf(_req(data=data, ip=ip, tenant=t))
    return _render(block_id, cookies=_flash(resp))


@pytest.mark.parametrize("kind", ["ok", "invalid", "limited"])
def test_outcome_is_described_by_section_in_focus(kind):
    """WCAG 4.1.3/3.3.1: после возврата к якорю фокус на секции — итог озвучивается её
    описанием (`aria-describedby` на сообщение итога, id ровно один); два блока — id разные."""
    msg_ids = []
    for bid in ("b1", "b2"):
        html = _outcome_html(kind, bid)
        assert ('role="status"' if kind == "ok" else 'role="alert"') in html
        section = re.search(rf'<section[^>]*\bid="rueckruf-{bid}"[^>]*>', html).group(0)
        described = re.search(r'aria-describedby="([^"]+)"', section)
        assert described, section
        msg_id = described.group(1)
        assert len(re.findall(rf'\bid="{re.escape(msg_id)}"', html)) == 1
        msg = re.search(rf'<[^>]*\bid="{re.escape(msg_id)}"[^>]*>', html).group(0)
        assert ('role="status"' if kind == "ok" else 'role="alert"') in msg
        msg_ids.append(msg_id)
    assert msg_ids[0] != msg_ids[1]


@pytest.mark.parametrize("bid", ["", "b1"])
def test_section_without_outcome_has_no_describedby(bid):
    html = _render(bid)
    section = re.search(r"<section[^>]*>", html).group(0)
    assert "aria-describedby" not in section
    assert "-msg" not in html and ".msg" not in html


def test_partial_accessibility_contract():
    html = _render("b1")
    form = html[html.index("<form") : html.index("</form>")]
    # цель нажатия ≥ 44 px у полей и кнопки
    visible = [
        i
        for i in re.findall(r"<input[^>]*>", form)
        if 'type="hidden"' not in i and 'name="website"' not in i
    ]
    assert len(visible) == 3
    for tag in [*visible, re.search(r"<button[^>]*>", form).group(0)]:
        assert "min-h-[44px]" in tag, tag
    # у каждого видимого поля — подпись; автозаполнение имени и телефона
    for inp in visible:
        fid = re.search(r'\bid="([^"]+)"', inp).group(1)
        assert f'for="{fid}"' in form
    assert 'autocomplete="name"' in form and 'autocomplete="tel"' in form
    # приманка не в порядке Tab и не видна технике; подсказок-дублей title нет
    trap = re.search(r'<input[^>]*name="website"[^>]*>', form).group(0)
    assert 'tabindex="-1"' in trap and 'aria-hidden="true"' in trap and "hidden" in trap
    assert "title=" not in html
    # белый текст кнопки — на тёмном тоне (контраст ≥ 4,5:1)
    button = re.search(r"<button[^>]*>", form).group(0)
    assert "bg-gray-900" in button and "text-white" in button
    # заголовок блока — h2, блок — именованная область
    assert re.search(r'<h2[^>]*id="rueckruf-b1\.title"', html)
    assert 'aria-labelledby="rueckruf-b1.title"' in html


def test_partial_works_without_js():
    """Форма — обычный POST: ни скрипта, ни обработчиков, кнопка `submit`."""
    src = PARTIAL_PATH.read_text(encoding="utf-8")
    assert "<script" not in src and "x-data" not in src and "hx-" not in src
    assert not re.search(r"\son[a-z]+=", src)
    assert '<button type="submit"' in src


# ───────── «Anfrage» рисует партиал ─────────


def test_anfrage_template_has_no_own_form():
    """21c2: блок — строка страницы (`page_blocks`), шаблон сам его не вставляет."""
    src = ANFRAGE_PATH.read_text(encoding="utf-8")
    assert "storefront-rueckruf" not in src and "id_rc_" not in src


def test_anfrage_page_draws_the_block_once_with_state():
    resp = public_views.rueckruf(_req(data={"name": "Auf Anfrage"}))
    assert resp["Location"] == "/anfrage/#rueckruf"
    body = public_views.anfrage(_req("get", "/anfrage/", cookies=_flash(resp))).content.decode()
    assert body.count("data-callback") == 1 and body.count('id="rueckruf"') == 1
    assert 'value="Auf Anfrage"' in body and 'role="alert"' in body
    # сообщение блока не дублируется общим списком сообщений страницы
    assert body.count("Bitte geben Sie Ihre Telefonnummer an.") == 1


# ───────── кэш страниц ─────────


def test_page_with_block_is_never_cached(settings):
    """Страницы с ПДн из куки `rueckruf` в кэше быть не может. SE-5a.1: держит это уже не токен
    формы (он теперь метка и кэшу не мешает), а белый список кук `pagecache`: запрос с любой
    кукой, кроме CSRF и языка, кэш не читает и не пишет. Страница с блоком без куки —
    общая, она кэшируется (на главной блок запрещён, `HOME_BANNED_BLOCKS`)."""
    from django.core.cache import cache
    from django.http import HttpResponse

    from apps.core import pagecache

    settings.PUBLIC_PAGE_CACHE_TTL = 120
    tenant = _tenant()
    tenant.schema_name = "s21c1cache"
    calls = []

    @pagecache.cache_storefront_page
    def page(request):
        calls.append(1)
        return HttpResponse(render_to_string(PARTIAL, {"block_id": ""}, request=request))

    def get(cookies=None):
        request = _req("get", "/s21c1-cache/", tenant=tenant, cookies=cookies)
        request.META["HTTP_HOST"] = HOST
        return request

    cache.delete(pagecache._sf_key(get(), tenant.schema_name, "de", pagecache._cache_host(get())))
    resp = public_views.rueckruf(_req(data={"name": "Geheim Name"}, tenant=tenant))
    first = page(get(_flash(resp))).content.decode()
    assert 'value="Geheim Name"' in first
    second = page(get()).content.decode()
    assert len(calls) == 2  # второй запрос не взят из кэша
    assert "Geheim Name" not in second
    # SE-5a.1, прямая проверка: общая страница (без куки) в кэше есть, запрос с кукой её не
    # читает и своим телом не затирает
    third = page(get()).content.decode()
    assert len(calls) == 2 and "Geheim Name" not in third and "sfslot-" not in third
    page(get(_flash(resp)))
    assert len(calls) == 3, "запрос с кукой взят из кэша"
    assert "Geheim Name" not in page(get()).content.decode() and len(calls) == 3


# ───────── ревью MEDIUM/LOW: сбой уведомления, лимит, next, кука ─────────


def test_owner_notify_failure_keeps_lead_and_returns_ok(monkeypatch, caplog):
    def boom(*a, **k):
        raise RuntimeError("mail down")

    monkeypatch.setattr(public_views, "enqueue_job_email", boom)
    resp = public_views.rueckruf(_req(data=GOOD))
    assert resp.status_code == 302
    assert Job.objects.count() == 1
    assert _state(resp)["ok"]
    assert "owner notify failed for job" in caplog.text
    # 23st: id заявки (UUID) в логе случайно содержал «0151» — флак; UUID вырезаем до проверки
    log = re.sub(
        r"[0-9a-f]{8}-?[0-9a-f]{4}-?[0-9a-f]{4}-?[0-9a-f]{4}-?[0-9a-f]{12}", "<id>", caplog.text
    )
    assert "Herr B" not in log and "0151" not in log


def test_create_job_failure_propagates_without_cookie(monkeypatch):
    def boom(**k):
        raise RuntimeError("db down")

    monkeypatch.setattr(public_views.services, "create_job", boom)
    with pytest.raises(RuntimeError):
        public_views.rueckruf(_req(data=GOOD))
    assert not Job.objects.exists()


def _v6(n: int) -> str:
    return f"2001:db8:{uuid.uuid4().hex[:4]}:{uuid.uuid4().hex[:4]}::{n}"


def test_rate_limit_shared_inside_ipv6_64():
    base = _v6(1).rsplit("::", 1)[0]
    t = _tenant()
    for i in range(public_views.RL_LIMIT):
        public_views.rueckruf(_req(data=GOOD, ip=f"{base}::{i + 1}", tenant=t))
    made = Job.objects.count()
    resp = public_views.rueckruf(_req(data=GOOD, ip=f"{base}::ffff", tenant=t))
    assert Job.objects.count() == made
    assert _state(resp)["limited"]


def test_rate_limit_is_per_business():
    ip = _ip()
    t1, t2 = _tenant(), _tenant()
    t2.schema_name = t1.schema_name + "_other"
    for _ in range(public_views.RL_LIMIT):
        public_views.rueckruf(_req(data=GOOD, ip=ip, tenant=t1))
    resp = public_views.rueckruf(_req(data=GOOD, ip=ip, tenant=t2))
    assert _state(resp)["ok"]


def test_fallback_next_resets_block_id_so_outcome_is_shown():
    resp = public_views.rueckruf(_req(data={**GOOD, "next": "/x+y/", "block": "b7"}))
    assert resp["Location"] == "/anfrage/#rueckruf"
    assert _state(resp, "")["ok"]


def test_cookie_loads_catches_only_expected_errors(monkeypatch):
    def boom(*a, **k):
        raise KeyError("bug")

    monkeypatch.setattr(public_views.signing, "loads", boom)
    with pytest.raises(KeyError):
        public_views.rueckruf_state(
            _req("get", "/anfrage/", cookies={public_views.RUECKRUF_COOKIE: "x"}), ""
        )
