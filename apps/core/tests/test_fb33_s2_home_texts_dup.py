"""FB-33 стопка 20, срез S2 (ревью): `home_texts.put` без правок не снимает перевод второго
дубля — пункт-источник берётся тем же сопоставлением, что и выравнивание переводов
(`siteconfig._match_items`: k-й дубль ↔ k-й дубль), а не первым вхождением ключа.

FAQ идёт своим писателем (`faq_content.put`), у `home_texts` списки с ключом — отзывы и
команда."""

import copy

import pytest

from apps.core import home_texts

CASES = {
    "testimonials": (
        [{"name": "Anna", "text": "Eins"}, {"name": "Anna", "text": "Zwei"}],
        [{"text": "One"}, {"text": "Two"}],
    ),
    "team": (
        [{"name": "Anna", "role": "Bäckerin"}, {"name": "Anna", "role": "Kassiererin"}],
        [{"role": "Baker"}, {"role": "Cashier"}],
    ),
}


@pytest.mark.parametrize("key", sorted(CASES))
def test_put_faq_duplicate_questions_unchanged_save_keeps_second_translation(key):
    base, tr = CASES[key]
    config = {key: copy.deepcopy(base), "i18n": {"en": {key: copy.deepcopy(tr)}}}
    form = home_texts.values(config, key)

    assert home_texts.put(config, key, lambda n, d=None: form.get(n, d)) == home_texts.WRITTEN
    assert config["i18n"]["en"][key] == tr
