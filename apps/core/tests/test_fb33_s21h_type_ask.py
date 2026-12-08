"""FB-33 стопка 21, срез 21h — предупреждение при смене «Art der Antwort» своего вопроса («Felder»).

План — `docs/fb33-stack21-plan-2026-12-07.md` §5 «21h», Л29, Л30, ответ 16, ревью №16. Смена типа
своего вопроса (не FAQ) — ДО записи: без JS второй POST-подтверждение через `aufbau_draft.op`
(`f_type_ok` / `f_type_no`), с JS — диалог в `aufbau.js` (фокус в диалог и обратно на поле).
Ответы в сделках НЕ проверяются: запросов к сделкам нет. Тексты — дословно из `S21_MSGIDS`.
"""

import copy
import re
from pathlib import Path

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext

from apps.core import aufbau_draft, form_spec
from apps.core.tests.test_fb27_r2_draft import Browser
from apps.core.tests.test_fb33_m2i5_before import CUSTOM
from apps.core.tests.test_fb33_s21_p0 import S21_MSGIDS
from apps.tenants.models import Tenant
from apps.tenants.tests.factories import TenantFactory

pytestmark = pytest.mark.django_db

XF = pytest.mark.xfail(strict=True, reason="21h: поведения ещё нет")
ROOT = Path(__file__).resolve().parents[3]
WOPEN = "openF1"
TITLE = "Art der Antwort ändern?"
BODY = "Bisherige Antworten auf diese Frage passen dann nicht mehr zur neuen Art der Antwort."
GO = "Trotzdem ändern"
TEMPLATE = ROOT / "templates/tenant/_bw_formfields.html"
JS = ROOT / "static/js/aufbau.js"


def _browser():
    tenant = TenantFactory(
        business_type="catering", disabled_modules=[], site_config=copy.deepcopy(CUSTOM)
    )
    return Browser(tenant)


def _edit(b, **fields):
    data = {"seite": "anfrage", "ref": "form", "op": "update", "panel_present": "1"}
    data["wopen"] = WOPEN
    data.update({f"f_{k}": v for k, v in fields.items()})
    return b.post(**data)


def _draft(b):
    return (b.session or {}).get(aufbau_draft.SESSION_KEY, {}).get("anfrage") or {}


def _types(b):
    state = _draft(b).get("form")
    custom = state["custom"] if state else CUSTOM["form_fields"]["anfrage"]["custom"]
    return {q["id"]: q["type"] for q in custom}


def _window(b):
    return b.get("?seite=anfrage&block=form&tab=felder")


def test_msgids_are_the_planned_ones():
    assert {TITLE, BODY, GO} <= set(S21_MSGIDS)


def test_unconfirmed_change_is_not_written_and_asks():
    b = _browser()
    _edit(b, q_q1_label="Budget", q_q1_type="textarea")
    assert _types(b)["q1"] == "text"
    assert _draft(b)["form_ask"] == {"q1": "textarea"}
    html = _window(b)
    assert "data-form-type-ask" in html
    assert TITLE in html and BODY in html and GO in html
    assert Tenant.objects.get(pk=b.tenant.pk).site_config == CUSTOM  # на сайте ничего


def test_other_edits_of_the_same_post_are_kept():
    b = _browser()
    _edit(b, q_q1_label="Budget", q_q1_type="textarea", mode_description="req")
    assert _draft(b)["form"]["mode"]["description"] == "req"
    assert _types(b)["q1"] == "text"
    assert _draft(b)["form_ask"] == {"q1": "textarea"}


def test_confirm_writes_the_type_and_clears_the_ask():
    b = _browser()
    _edit(b, q_q1_label="Budget", q_q1_type="textarea")
    _edit(b, q_q1_label="Budget", q_q1_type="textarea", type_ok="q1")
    assert _types(b)["q1"] == "textarea"
    assert "form_ask" not in _draft(b)
    assert "data-form-type-ask" not in _window(b)


def test_cancel_keeps_the_type_and_clears_the_ask():
    b = _browser()
    _edit(b, q_q1_label="Budget", q_q1_type="textarea")
    _edit(b, q_q1_label="Budget", q_q1_type="textarea", type_no="q1")
    assert _types(b)["q1"] == "text"
    assert "form_ask" not in _draft(b)


def test_confirm_of_one_question_does_not_confirm_another():
    b = _browser()
    _edit(
        b,
        q_q1_label="Budget",
        q_q1_type="textarea",
        q_q4_label="Vegan?",
        q_q4_type="text",
        type_ok="q1",
    )
    assert _draft(b)["form_ask"] == {"q4": "text"}
    assert _types(b)["q1"] == "textarea" and _types(b)["q4"] == "bool"


def test_same_type_and_new_question_do_not_ask():
    b = _browser()
    _edit(b, q_q1_type="text", mode_description="req")
    assert "form_ask" not in _draft(b)
    _edit(b, do="add", new_label="Allergien", new_type="textarea")
    assert "form_ask" not in _draft(b)
    temp = next(q["id"] for q in _draft(b)["form"]["custom"] if q["label"] == "Allergien")
    _edit(b, **{f"q_{temp}_label": "Allergien", f"q_{temp}_type": "text"})
    assert "form_ask" not in _draft(b)  # ещё не сохранён — ответов нет
    assert _types(b)[temp] == "text"


def test_next_post_without_the_type_drops_the_old_ask():
    b = _browser()
    _edit(b, q_q1_type="textarea")
    assert "form_ask" in _draft(b)
    _edit(b, mode_description="req")
    assert "form_ask" not in _draft(b)


def test_done_and_cancel_of_the_window_drop_the_ask():
    b = _browser()
    _edit(b, q_q1_type="textarea")
    assert "form_ask" in _draft(b)
    b.post(seite="anfrage", ref="form", op="window_done", wopen=WOPEN)
    assert _draft(b) == {}
    b = _browser()
    b.get("?seite=anfrage&block=form&tab=felder")
    _edit(b, q_q1_type="textarea")
    assert "form_ask" in _draft(b)
    b.post(seite="anfrage", ref="form", op="revert", wopen=WOPEN)
    assert "form_ask" not in _draft(b)


def test_save_does_not_write_the_ask():
    b = _browser()
    _edit(b, q_q1_type="textarea", mode_description="req")
    assert "form_ask" in _draft(b)
    b.post(seite="anfrage", op="save")
    stored = Tenant.objects.get(pk=b.tenant.pk).site_config
    assert "_form_ask" not in str(stored) and "form_ask" not in str(stored)
    assert stored["form_fields"]["anfrage"]["custom"][0]["type"] == "text"


def test_no_queries_to_deals():
    b = _browser()
    with CaptureQueriesContext(connection) as ctx:
        _edit(b, q_q1_type="textarea")
    sql = " ".join(q["sql"] for q in ctx.captured_queries)
    assert not re.search(r'(FROM|JOIN|INTO|UPDATE) "(orders|booking|stays|events|jobs)_\w+"', sql)
    src = (ROOT / "apps/core/form_spec.py").read_text()
    at = src.index("def split_type_changes")
    assert "objects." not in src[at : src.index("\ndef ", at + 10)]


def test_template_has_dialog_and_ask_markup_accessible():
    html = TEMPLATE.read_text()
    assert "data-form-type-dialog" in html and "data-form-type-ask" in html
    for text in (TITLE, BODY, GO):
        assert html.count(text) >= 2  # диалог (JS) и блок без JS
    dlg = html[html.index("<template data-form-type-dialog") :]
    dlg = dlg[: dlg.index("</template>")]
    assert "<dialog" not in html  # сервер диалога не рисует: без JS страница прежняя
    assert 'id="ff-type-dlg-title"' in dlg and 'id="ff-type-dlg-body"' in dlg
    assert "aria-labelledby" in JS.read_text() and "min-h-[44px]" in dlg and "title=" not in dlg
    at = html.index("data-form-type-ask")
    assert 'role="alert"' in html[at - 200 : at + 200]
    ask = html[at:]
    assert "f_type_ok" in ask and "f_type_no" in ask


def test_js_handles_the_dialog_and_returns_focus():
    js = JS.read_text()
    part = js[js.index("21h (Л30") :]  # блок 21h целиком (вырос с правками ревью)
    assert "data-form-type-dialog" in part
    assert "showModal" in part and "focus(" in part and "stopImmediatePropagation" in part
    assert "type_ok" in js


def test_form_spec_helper_is_pure():
    current = form_spec.edit_state(copy.deepcopy(CUSTOM), "anfrage")
    clean, asks = form_spec.split_type_changes({"q_q1_type": "textarea", "x": "1"}, current)
    assert asks == {"q1": "textarea"} and "q_q1_type" not in clean and clean["x"] == "1"
    clean, asks = form_spec.split_type_changes({"q_q1_type": "textarea", "type_ok": "q1"}, current)
    assert asks == {} and clean["q_q1_type"] == "textarea"
    clean, asks = form_spec.split_type_changes({"q_q1_type": "bogus"}, current)
    assert asks == {}


def test_js_dialog_outside_the_panel_and_asks_on_apply():
    """Ревью 21h H1: диалог — вне подменяемой панели (в `document.body`, как сброс), иначе
    подмена панели оставляет вопрос висеть; H2: с клавиатуры спрашивает применение (Enter,
    уход фокуса), а не каждая стрелка. Поведение — стенд `scripts/fb33_s21h_stand.py`."""
    js = JS.read_text()
    part = js[js.index("21h (Л30") :]
    assert "document.body.appendChild(dlg)" in part
    assert '(sel.closest("[data-schema-panel]") || document.body).appendChild' not in part
    assert '"focusout"' in part and '"keydown"' in part and '"pointerdown"' in part


def test_nojs_return_anchor_is_the_ask_block():
    """Ревью 21h (a11y H3): без JS после POST, создавшего вопрос о типе, фокус — на блок вопроса
    (`#ff-q-<id>-ask`, `tabindex="-1"`): `role="alert"` при загрузке диктор не читает."""
    from apps.core import block_window

    b = _browser()
    resp, _ = _edit(b, q_q1_label="Budget", q_q1_type="textarea")
    assert resp["Location"].endswith("#ff-q-q1-ask")
    resp, _ = _edit(b, q_q1_label="Budget", q_q1_type="textarea", type_ok="q1")
    assert not resp["Location"].endswith("-ask")
    assert block_window.felder_ask_anchor({"q4": "text", "q1": "x"}) == "ff-q-q4-ask"
    assert block_window.felder_ask_anchor({"q1;x": "text"}) == ""
    assert block_window.felder_ask_anchor(None) == ""


# ───────────── ревью 21h (MEDIUM): M1, M2, M3 (django), M1 (a11y) ─────────────
NOT_CONFIRMED = "Die neue Antwortart wurde nicht bestätigt und nicht gespeichert."


def test_review_m1_ask_only_draft_is_not_an_empty_dirty_draft():
    """django M1: черновик с одним `form_ask` — не «грязный с 0 изменений»: если экран его
    показывает (кнопки Speichern/Verwerfen), в нём честно ≥ 1 изменение."""
    from apps.tenants import siteconfig

    b = _browser()
    _edit(b, q_q1_type="textarea")
    req = b._request("get")
    cfg = siteconfig.normalize(b.tenant.site_config)
    if aufbau_draft.get(req, "anfrage") is not None:
        assert aufbau_draft.info(req, cfg, "anfrage")["count"] >= 1


def test_review_m2_save_with_unanswered_type_question_says_so():
    """django M2: «Speichern» при неотвеченном вопросе о типе не глотает смену молча."""
    b = _browser()
    _edit(b, q_q1_type="textarea", mode_description="req")
    _resp, msgs = b.post(seite="anfrage", op="save")
    assert any("Gespeichert" in m for m in msgs)
    assert NOT_CONFIRMED in msgs


def test_review_m2_save_without_ask_has_no_such_note():
    b = _browser()
    _edit(b, mode_description="req")
    _resp, msgs = b.post(seite="anfrage", op="save")
    assert NOT_CONFIRMED not in msgs


def test_review_m3_deleting_the_asked_question_drops_the_ask():
    """django M3: смена типа и удаление этого вопроса в одном POST — вопроса о типе нет."""
    b = _browser()
    _edit(b, q_q1_type="textarea", do="del:q1")
    assert "form_ask" not in _draft(b)


def test_review_m3_ask_keeps_only_existing_ids():
    """django M3: у вопроса, что остался, ask сохраняется; у удалённого — нет."""
    b = _browser()
    _edit(b, q_q1_type="textarea", q_q4_type="text", do="del:q1")
    assert _draft(b).get("form_ask") == {"q4": "text"}


def test_review_a11y_m1_nojs_return_anchor_after_answer_is_the_type_select():
    """a11y M1: без JS после «Trotzdem ändern»/«Abbrechen» фокус — на select типа вопроса."""
    from apps.core import block_window

    b = _browser()
    _edit(b, q_q1_label="Budget", q_q1_type="textarea")
    resp, _ = _edit(b, q_q1_label="Budget", q_q1_type="textarea", type_ok="q1")
    assert resp["Location"].endswith("#ff-q-q1-type")
    _edit(b, q_q1_label="Budget", q_q1_type="bool")
    resp, _ = _edit(b, q_q1_label="Budget", q_q1_type="bool", type_no="q1")
    assert resp["Location"].endswith("#ff-q-q1-type")
    assert block_window.felder_type_anchor({"f_type_ok": "q4"}) == "ff-q-q4-type"
    assert block_window.felder_type_anchor({"f_type_no": "q1"}) == "ff-q-q1-type"
    assert block_window.felder_type_anchor({"f_type_ok": "q1;x"}) == ""
    assert block_window.felder_type_anchor({}) == ""


@XF
def test_review_v2_ask_anchor_only_for_felder_posts_without_notes():
    """Проверочный круг M-2: пока `form_ask` висит, POST другого блока (без полей типа вопросов)
    якорь вопроса не получает — блока на странице может не быть."""
    b = _browser()
    _edit(b, q_q1_type="textarea")
    other = next(it["id"] for it in _draft(b)["items"] if it.get("id") and it["id"] != "form")
    resp, msgs = b.post(
        seite="anfrage",
        ref=other,
        op="toggle",
        panel_present="1",
        wopen="openOther",
    )
    assert "form_ask" in _draft(b), msgs
    assert not resp["Location"].endswith("-ask")
    # а сам POST «Felder» с вопросом — по-прежнему на блок
    resp, _ = _edit(b, q_q1_type="textarea", mode_description="req")
    assert resp["Location"].endswith("#ff-q-q1-ask")
