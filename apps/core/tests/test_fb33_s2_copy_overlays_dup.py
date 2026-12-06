"""FB-33 стопка 20, срез S2 (ревью): `page_axes_objects._copy_overlays` — два общих блока с
одним id (старая копия) уносят в копию группы каждый свой перевод: k-й дубль ↔ k-й дубль
(`siteconfig._match_items`, то же правило, что у `realign_block_overlays`)."""

import copy

from apps.core import page_axes_objects
from apps.tenants import siteconfig


def test_copy_overlays_duplicate_ids_keep_own_translation():
    blocks = [
        {"key": "text", "id": "dup", "data": {"title": "Eins"}},
        {"key": "text", "id": "dup", "data": {"title": "Zwei"}},
    ]
    norm = siteconfig.normalize({"page_blocks": {"promos": copy.deepcopy(blocks)}})
    src = norm["page_blocks"]["promos"]
    assert [b.get("id") for b in src][-2:] == ["dup", "dup"]
    tr = [{} for _ in src]
    tr[-2], tr[-1] = {"data": {"title": "One"}}, {"data": {"title": "Two"}}
    norm["i18n"] = {"en": {"page_blocks": {"promos": tr}}}
    host = siteconfig.promo_group_host("Sale")
    out = copy.deepcopy(norm)
    out["page_blocks"][host] = siteconfig.page_rows(norm, host)

    got = page_axes_objects._copy_overlays(out, norm, host)["i18n"]["en"]["page_blocks"][host]
    titles = [r.get("data", {}).get("title") for r in got if r]
    assert titles == ["One", "Two"]
