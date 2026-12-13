# Проектные правила поверх ECC

Агенты и скиллы ECC (`.claude/agents/`, `.claude/skills/`) — общие советы; копия общих
ПРАВИЛ ECC снята (T-13.0, состав и причины — `docs/ecc/README.md`). Где советы ECC расходятся
с проектом, действуют `CLAUDE.md` и пункты ниже:

- **Форматирование/линт:** только `ruff check` + `ruff format` (black/isort НЕ используем).
- **Коммиты:** стиль истории репозитория (`<ID задачи>: …` на русском), не conventional commits.
- **GitHub:** `gh` CLI в облачных сессиях недоступен — только MCP-инструменты `mcp__github__*`;
  PR не создавать без явной просьбы владельца.
- **Тесты:** pytest на Postgres (`--reuse-db` локально), CI на git — финальный гейт.
  Порог покрытия 80 % и обязательные E2E — не требование проекта; JS-фичи гейтим Playwright-стендом.
- **Размеры файлов/функций, иммутабельность, Repository-паттерн, API-конверты:** не переписываем
  существующий код ради этих правил — пишем как окружающий код (Django-идиомы).
- **Модели/эффорт:** не менять настройки модели без просьбы владельца.
- **Имена агентов ECC:** без префикса `ecc:` (`planner`, `code-reviewer`, …) — они лежат в
  `.claude/agents/` копией, плагина нет.
- **Когда звать агентов ECC:** по просьбе владельца или для нетривиальной работы (план, ревью
  ветки перед мержем, разбор миграций). Пометки «MUST BE USED / PROACTIVELY» в их описаниях
  не означают «на каждую правку» — рабочий цикл задаёт `CLAUDE.md` §5 и скилл `sa-increment`.
- **Зависимости:** только `uv` и `uv.lock` (`uv add`/`uv lock` осознанно, в коммите) —
  не `pip install`, не `requirements.txt`, не Poetry.
- **Миграции (django-tenants):** `migrate_schemas`/`./scripts/deploy.sh`; без согласия владельца
  НЕ делать `migrate <app> zero`, `--fake`, `makemigrations --merge`, удаление миграций.
- **Процессы:** не убивать чужие процессы (`kill -9`) и не чистить кэши/окружение «на всякий случай».
- **Инструменты из новых скиллов/агентов ECC (2026-10-16):** `django-verification` упоминает
  black/isort/mypy/pip-audit/bandit — у нас гейт = `ruff check` + `ruff format --check` + pytest
  + `scripts/i18n_quickcheck.py` + `template_comments`; mypy/black не вводим. `e2e-runner`/
  `e2e-testing` — Playwright, но у нас Python-Playwright стендами (Chromium в `/opt/pw-browsers`,
  `playwright install` НЕ запускать, `agent-browser`/npm-пакеты не ставить). `doc-updater` —
  без npx-codemap-утилит: обновляет `docs/build-log.md`, `docs/task-catalog.md` и §3 `CLAUDE.md`
  по конвенции памяти. `deployment-patterns` — справка; деплой только
  `./scripts/deploy.sh`. `database-migrations` — поверх правила миграций django-tenants выше.
  `api-design` — для открытых API (фид T-8.8, будущий MCP/JSON-слой); существующие эндпоинты
  под «конверты» не переписываем.
- **Маркетинг/рынок:** скиллы рынка, конкурентов, продукта, SEO, MCP и Docker сняты (T-63, причина —
  `docs/ecc/README.md`). Агент `marketing-agent` — копирайт, планы и рыночные выводы в `docs/` с источниками (рынок DACH, тексты витрин —
  на немецком с учётом UWG/PAngV), без отправки писем/постов наружу.
