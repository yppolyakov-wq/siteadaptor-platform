"""Подставной `gh` для перехватчиков, которые запускаются отдельным процессом (FB-33 34a).

`fake_gh(tmp_path, runs)` кладёт в каталог программу `gh`, которая отвечает списком прогонов и пишет
свои аргументы в `calls`; каталог ставят первым в `PATH`. Обхода проверки в самом перехватчике нет."""

import json

GREEN = [{"status": "completed", "conclusion": "success"}]


def fake_gh(tmp_path, runs=GREEN, code=0):
    folder = tmp_path / "fake-gh"
    folder.mkdir(exist_ok=True)
    (folder / "body.json").write_text(json.dumps({"workflow_runs": runs}), encoding="utf-8")
    script = folder / "gh"
    script.write_text(
        f'#!/bin/sh\necho "$@" >> "{folder}/calls"\n[ {code} = 0 ] && cat "{folder}/body.json"\n'
        f"exit {code}\n",
        encoding="utf-8",
    )
    script.chmod(0o755)
    return folder


def calls(folder):
    path = folder / "calls"
    return path.read_text(encoding="utf-8").splitlines() if path.exists() else []
