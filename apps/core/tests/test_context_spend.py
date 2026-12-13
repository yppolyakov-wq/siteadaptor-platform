"""Замок счёта контекста по журналу сессии `scripts/context_spend.py` (T-56, 2026-12-12).

Простая рабочая сессия тянет один срез и кончает на 240–270 тыс. токенов. На что уходит контекст,
видно только из её журнала; читать чужую ленту целиком дороже самой сессии. Сессия считает себя сама
и кладёт два десятка строк в передачу.
"""

import importlib.util
import json
import pathlib

ROOT = pathlib.Path(__file__).resolve().parents[3]


def _mod():
    spec = importlib.util.spec_from_file_location(
        "context_spend", ROOT / "scripts" / "context_spend.py"
    )
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _assistant(blocks, *, read=0, write=0):
    usage = {
        "input_tokens": 2,
        "cache_read_input_tokens": read,
        "cache_creation_input_tokens": write,
    }
    return {"type": "assistant", "message": {"content": blocks, "usage": usage}}


def _use(uid, name, **inp):
    return {"type": "tool_use", "id": uid, "name": name, "input": inp}


def _result(uid, text):
    block = {"type": "tool_result", "tool_use_id": uid, "content": text}
    return {"type": "user", "message": {"content": [block]}}


def _journal(tmp_path, rows):
    path = tmp_path / "s.jsonl"
    path.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in rows), encoding="utf-8")
    return path


ROWS = [
    {"type": "user", "message": {"content": "срез 23a, делай"}},
    _assistant(
        [
            _use(
                "t1",
                "Bash",
                command="cd /x && uv run python scripts/preflight.py --slice | tail -5",
            ),
            _use(
                "t2", "Read", file_path="/home/user/siteadaptor-platform/apps/core/site_schema.py"
            ),
        ],
        read=40_000,
        write=1_000,
    ),
    _result("t1", "p" * 3000),
    _result("t2", "r" * 6000),
    _assistant([_use("t3", "Skill", skill="sa-increment")], read=44_000),
    {
        "type": "user",
        "message": {
            "content": [
                {
                    "type": "tool_result",
                    "tool_use_id": "t3",
                    "content": [{"type": "text", "text": "s" * 500}],
                },
                {"type": "text", "text": "k" * 2500},
            ]
        },
    },
    _assistant(
        [
            {"type": "thinking", "thinking": "m" * 400},
            {"type": "text", "text": "готово"},
            _use("t4", "Bash", command="git status -sb; gh api repos/x/y/actions/runs"),
            _use("t5", "mcp__claude-code-remote__list_events", session_id="s"),
        ],
        read=60_000,
        write=2_000,
    ),
    _result("t4", "g" * 100),
    _result("t5", "e" * 9000),
    {"type": "attachment", "x": 1},
]


def test_category_names_the_script_file_skill_or_tool():
    mod = _mod()
    assert mod.category(
        "Bash", {"command": "cd /x && uv run python scripts/preflight.py --slice"}
    ) == ("scripts/preflight.py")
    assert mod.category("Bash", {"command": "uv run pytest apps/core -q"}) == "pytest"
    assert mod.category("Bash", {"command": "git status -sb; gh api x"}) == "git"
    assert mod.category("Read", {"file_path": "/home/user/siteadaptor-platform/docs/plan.md"}) == (
        "чтение docs/plan.md"
    )
    assert mod.category("Skill", {"skill": "sa-increment"}) == "скилл sa-increment"
    assert mod.category("Agent", {"subagent_type": "django-reviewer"}) == "агент django-reviewer"
    assert mod.category("mcp__claude-code-remote__list_events", {}) == "list_events"


def test_summary_counts_steps_base_and_final_context(tmp_path):
    mod = _mod()
    summary = mod.summarize(mod.read(_journal(tmp_path, ROWS)))
    assert summary.steps == 3
    assert summary.base == 41_002  # вход на первом шаге: правила, инструменты, задание
    assert summary.final == 62_002
    spent = dict(summary.spent)
    assert spent["list_events"] == 9000
    assert spent["чтение apps/core/site_schema.py"] == 6000
    assert spent["scripts/preflight.py"] == 3000
    assert spent["скилл sa-increment"] == 3000  # ответ вызова и текст скилла следом
    assert spent["git"] == 100
    assert spent["свои рассуждения и ответы"] == 400 + len("готово")
    assert summary.spent[0][0] == "list_events"  # по убыванию


def test_report_is_short_and_gives_shares(tmp_path):
    mod = _mod()
    text = mod.report(mod.summarize(mod.read(_journal(tmp_path, ROWS))), top=3)
    assert "шагов 3" in text and "41 тыс." in text and "62 тыс." in text
    lines = text.splitlines()
    assert len(lines) <= 3 + 3 + 2  # шапка, три статьи, остаток
    assert "list_events" in lines[3] and "%" in lines[3]
    assert "остальное" in text
    assert "git" not in text  # мелочь свёрнута в остаток


def test_broken_lines_and_empty_journal_do_not_crash(tmp_path):
    mod = _mod()
    path = tmp_path / "s.jsonl"
    path.write_text('{"type": "assistant"}\nне json\n\n', encoding="utf-8")
    assert "шагов 0" in mod.report(mod.summarize(mod.read(path)))
    assert "журнал сессии не найден" in mod.report(mod.summarize(mod.read(tmp_path / "нет.jsonl")))


def test_brief_asks_the_simple_session_to_put_the_count_into_the_handoff():
    """Иначе замер остаётся в сессии, которую никто не читает."""
    brief = (ROOT / "scripts" / "session_brief.py").read_text(encoding="utf-8")
    assert brief.count("scripts/context_spend.py") >= 1


# --- T-58 (2026-12-13): из чего вход первого шага ------------------------------------------------


def _att(kind, **kw):
    return {"type": "attachment", "attachment": {"type": kind, **kw}}


def test_input_parts_split_tools_rules_and_skill_listing(tmp_path):
    mod = _mod()
    root = mod.ROOT
    rows = [
        _att(
            "prompt_snapshot",
            systemPrompt="s" * 100,
            tools=[{"name": "Bash", "d": "x" * 50}, {"name": "mcp__remote__send", "d": "y" * 70}],
        ),
        _att("instructions", files=[{"path": f"{root}/CLAUDE.md", "content": "к" * 300}]),
        _att("skill_listing", content="- sa-increment: цикл\n- anthropic-skills:pdf: PDF files\n"),
        _att("agent_listing_delta", addedLines=["- planner: план"]),
        _assistant([{"type": "text", "text": "ok"}], read=10),
        _att("task_reminder", text="z" * 999),  # после первого ответа — не вход
    ]
    parts = dict(mod.input_parts(rows))
    assert parts["CLAUDE.md"] == 300
    assert parts["системный промпт среды"] > 100
    assert "схемы инструментов: встроенные" in parts and "схемы инструментов: remote" in parts
    assert parts["описания скиллов репозитория (.claude/skills)"] == len("- sa-increment: цикл\n")
    assert parts["описания скиллов среды"] == len("- anthropic-skills:pdf: PDF files\n")
    assert "описания агентов" in parts
    assert not any("task_reminder" in name for name in parts)


def test_input_parts_strip_the_root_even_if_its_name_repeats(tmp_path, monkeypatch):
    mod = _mod()
    root = tmp_path / "siteadaptor-platform" / "siteadaptor-platform"  # как в CI
    monkeypatch.setattr(mod, "ROOT", root)
    rows = [_att("instructions", files=[{"path": f"{root}/CLAUDE.md", "content": "x"}])]
    assert dict(mod.input_parts(rows)) == {"CLAUDE.md": 1}


def test_input_report_is_a_short_table_and_handles_no_journal():
    mod = _mod()
    assert "нет" in mod.input_report(None)
    text = mod.input_report(
        [_att("instructions", files=[{"path": "CLAUDE.md", "content": "x"}])], 100_000
    )
    assert text.startswith("Вход первого шага: 100 тыс.") and "| CLAUDE.md |" in text


def test_input_flag_prints_the_split(tmp_path, capsys):
    path = _journal(tmp_path, [_att("instructions", files=[{"path": "CLAUDE.md", "content": "x"}])])
    _mod().main([str(path), "--input"])
    assert "Вход первого шага" in capsys.readouterr().out


# T-64 (T-58 §4 п. 7): статьи sed/grep/cat — с разбивкой по целевому файлу, чтобы передача показывала,
# ЧТО читали кусками (раньше — одна строка «sed 120 тыс.» без имени файла).
FILE_ROWS = [
    _assistant(
        [
            _use("f1", "Bash", command="sed -n 1,200p docs/handoff.md"),
            _use("f2", "Bash", command="cd /x && sed -n 200,400p docs/handoff.md"),
            _use("f3", "Bash", command="grep -n def apps/core/site_schema.py"),
            _use("f4", "Bash", command="cat a.py b.py"),
            _use("f5", "Bash", command="git log -3"),
            _use("f6", "Bash", command="cat scripts/preflight.py"),
        ],
        read=10_000,
    ),
    _result("f1", "h" * 5000),
    _result("f2", "h" * 4000),
    _result("f3", "s" * 700),
    _result("f4", "c" * 600),
    _result("f5", "g" * 50),
    _result("f6", "p" * 800),
]


def test_reading_commands_are_split_by_target_file(tmp_path):
    mod = _mod()
    summary = mod.summarize(mod.read(_journal(tmp_path, FILE_ROWS)))
    files = dict(summary.files)
    assert files["docs/handoff.md"] == (9000, 2)  # знаков и кусков
    assert files["apps/core/site_schema.py"] == (700, 1)
    assert files["a.py"] == (300, 1) and files["b.py"] == (300, 1)  # вывод делится поровну
    assert files["scripts/preflight.py"] == (800, 1)  # статья — скрипт, но файл читали cat
    assert summary.files[0][0] == "docs/handoff.md"
    assert dict(summary.spent)["sed"] == 9000  # статья по команде осталась


def test_report_lists_top_five_files_read_in_chunks(tmp_path):
    mod = _mod()
    rows = list(FILE_ROWS)
    for i in range(7):
        rows += [_assistant([_use(f"z{i}", "Bash", command=f"cat f{i}.py")]), _result(f"z{i}", "z")]
    text = mod.report(mod.summarize(mod.read(_journal(tmp_path, rows))))
    assert "Читали файлы" in text
    block = text.split("Читали файлы", 1)[1].splitlines()
    assert any("docs/handoff.md" in line and "2" in line for line in block)
    assert len([line for line in block if line.startswith("| ") and "кусков" not in line]) <= 5


def test_command_none_does_not_break_the_report(tmp_path):
    mod = _mod()
    rows = [_assistant([_use("n1", "Bash", command=None)]), _result("n1", "x")]
    assert mod.summarize(mod.read(_journal(tmp_path, rows))).found
