"""T-30: сколько исполнитель искал и читал до первой правки и читал ли карту области.

Карты областей (T-24) должны заменять серию поисков. Проверить это можно только числом: по журналу
агента — вызовов чтения и поиска до первой правки, прочитана ли карта, сколько шагов и какой контекст
в конце, на какой модели (проба T-29). Скрипт `scripts/agent_reads.py` читает журналы субагентов
сессии и печатает строки для передачи.
"""

import importlib.util
import json
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parents[3]


def _load():
    spec = importlib.util.spec_from_file_location(
        "agent_reads", ROOT / "scripts" / "agent_reads.py"
    )
    mod = importlib.util.module_from_spec(spec)
    sys.modules["agent_reads"] = mod  # dataclass ищет свой модуль
    spec.loader.exec_module(mod)
    return mod


def _tool(name, **inp):
    return {"type": "tool_use", "name": name, "input": inp}


def _turn(*tools, ctx=40_000):
    usage = {
        "input_tokens": 10,
        "cache_read_input_tokens": ctx - 10,
        "cache_creation_input_tokens": 0,
    }
    return {"type": "assistant", "message": {"content": list(tools), "usage": usage}}


def _write(tmp_path, name, turns, meta):
    f = tmp_path / f"agent-{name}.jsonl"
    f.write_text("\n".join(json.dumps(t) for t in turns), encoding="utf-8")
    (tmp_path / f"agent-{name}.meta.json").write_text(json.dumps(meta), encoding="utf-8")
    return f


def test_reads_before_first_edit_and_map(tmp_path):
    ar = _load()
    f = _write(
        tmp_path,
        "a1",
        [
            _turn(_tool("Read", file_path="/r/docs/codemap-storefront.md")),
            _turn(
                _tool("Grep", pattern="x"), _tool("Bash", command="sed -n 1,80p apps/core/seo.py")
            ),
            _turn(_tool("Edit", file_path="/r/apps/core/seo.py")),
            _turn(_tool("Grep", pattern="y"), ctx=90_000),
        ],
        {"description": "срез E1", "model": "sonnet"},
    )
    got = ar.stats(f)
    assert got.name == "срез E1" and got.model == "sonnet"
    assert got.reads_before_edit == 3  # Read карты, Grep, sed -n
    assert got.map_read and got.steps == 4 and got.context_end == 90_000


def test_writing_a_map_is_not_reading_it(tmp_path):
    ar = _load()
    f = _write(
        tmp_path,
        "a3",
        [_turn(_tool("Write", file_path="/r/docs/codemap-portal.md", content="…"))],
        {"description": "map:portal"},
    )
    assert not ar.stats(f).map_read


def test_agent_without_edit_counts_all_reads_and_no_map(tmp_path):
    ar = _load()
    f = _write(
        tmp_path,
        "a2",
        [
            _turn(_tool("Bash", command="git status && cat apps/x.py")),
            _turn(_tool("Glob", pattern="*")),
        ],
        {"description": "разведка"},
    )
    got = ar.stats(f)
    assert got.reads_before_edit == 2 and got.first_edit is None and not got.map_read
    assert got.model == ""


def test_table_lists_every_agent(tmp_path):
    ar = _load()
    _write(tmp_path, "a1", [_turn(_tool("Edit", file_path="a"))], {"description": "один"})
    _write(tmp_path, "a2", [_turn(_tool("Read", file_path="b"))], {"description": "два"})
    text = ar.table(ar.collect(tmp_path))
    assert "| агент | модель | шагов | чтений до правки | карта | контекст в конце |" in text
    assert "один" in text and "два" in text


# --- T-40 (2026-12-06): оценка расхода агента — чтобы следующая стопка показала цену каждого -------


def test_cost_is_estimated_from_usage_once_per_message(tmp_path):
    ar = _load()

    def turn(mid, out):
        usage = {
            "input_tokens": 1_000,
            "output_tokens": out,
            "cache_read_input_tokens": 1_000_000,
            "cache_creation_input_tokens": 0,
        }
        return {
            "type": "assistant",
            "message": {"id": mid, "content": [_tool("Grep")], "usage": usage},
        }

    turns = [turn("m1", 10_000), turn("m1", 10_000), turn("m2", 10_000)]  # m1 записан дважды
    cheap = ar.stats(_write(tmp_path, "s", turns, {"description": "срез", "model": "sonnet"}))
    dear = ar.stats(_write(tmp_path, "o", turns, {"description": "ревью", "model": "opus"}))
    # sonnet: 2 × (1 млн × 0,10 + 1 тыс × 2 + 10 тыс × 10) / 1e6
    assert round(cheap.cost, 3) == round(2 * (0.10 + 0.002 + 0.10), 3)
    assert dear.cost > cheap.cost
    unknown = ar.stats(_write(tmp_path, "u", turns, {"description": "x", "model": ""}))
    assert unknown.cost is None
    text = ar.table([cheap, dear, unknown])
    assert "расход, $" in text and "0.40" in text and "итого" in text.lower()
