"""FB-33 31-CR: «Seitenaufbau» вставляет блок из шаблона — адрес фото по тому же правилу, что в
Студии (`use_block_template`): внешний не переносится, свой остаётся, причина — в заметках."""

import pytest

from apps.core import site_schema


@pytest.mark.parametrize(
    "url, kept", [("https://fremd.example/p.jpg", ""), ("/media/cblock/a.jpg", None)]
)
def test_block_template_photo_follows_the_rule(url, kept):
    templates = {"a": {"key": "image", "data": {"url": url}}}
    items, notes = [], []
    site_schema.mutate(items, "text", "add", block_type="tpl:a", templates=templates, notes=notes)
    assert items[0]["data"]["url"] == (url if kept is None else kept)
    assert len(notes) == (0 if kept is None else 1)


def test_window_fields_hold_no_photo_url():
    """Причина в белом списке писателей (31d) верна, пока окно блока не даёт поля адреса фото."""
    from apps.tenants import siteconfig

    for kind in siteconfig.PHOTO_URL_BLOCKS:
        assert "url" not in {str(f) for f in site_schema.PANEL_FIELDS.get(kind, ())}
