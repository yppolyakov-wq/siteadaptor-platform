# 32b3 — работа сессии 32-C (не прогонялась), сохранена №17.1
Патчи по порядку 1 → 5, база eafd47e8, `git apply --3way`. Хэши 14 файлов на базе сверены с хэшами 32-C — совпали.
1 — ed4a748 (сканер put, no_key) · 2 — d69687e (замки) · 3, 4 — c2611a2 (код) · 5 — незакоммиченное (onboarding.py, ALLOWED).

Осталось:
1. `apps/tenants/onboarding.py`: после `from django.utils.translation import gettext_lazy as _` добавить `from apps.core.config_write import SKIP, update_config` (без него NameError).
2. `test_fb33_s32b2_studio_write.py`, `test_s32b2_studio_write_keeps_a_parallel_write`, вместо строки `locks = …`:
   `kind = "FOR UPDATE" if name == "main_save" else "FOR NO KEY UPDATE"` и `locks = [i for i, s in enumerate(sqls) if '"tenants_tenant"' in s and kind in s]` (главный Save берёт строку сам).
3. `apply_business_type`: комментарий вынести над `return SKIP`.
4. `telegram/notify.py::_save_notify_node`: причина исключения. 5. Прогон, `preflight --slice`, пуш.

Тесты (4 части, у каждой своя БД):
- apps/core/tests: test_fb33_s32b3_apps, test_fb33_s32b_config_write, test_fb33_s32b2_studio_write, test_fb33_s31d_config_writers
- apps/core/tests: test_fb33_m2i6_checkout_preset, test_s15_m5e1a_home_texts, test_media_registry, test_w7_data_safety, test_ka_h2_bank_details, test_codemap, test_fb29_banners
- apps/tenants/tests: test_onboarding_wizard, test_onboarding_metric, test_wizard_v4_pruefen, test_ais2_quelle_sentence; apps/jobs/tests/test_a3_catering
- apps/orders/tests/test_pickup_slots, apps/stays/tests/test_stay_flow_b, promotions про типы акций, apps/tenants/tests/test_looks, apps/core/tests/test_fb33_s32abr_race
Из-за no_key: test_fb33_m6c1_review, test_fb33_s23b, test_fb33_m7e_drop_legacy, test_fb33_m6a2_registry, test_fb33_s30d_photo_writers.
Замки 32b3 на новом коде зелёными никто не видел — ошибка может быть и в самом тесте.
