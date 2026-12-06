"""Keep active task cards short and actionable."""

import re
from pathlib import Path

TASKS = Path(__file__).resolve().parents[1] / "docs" / "tasks"
FIELDS = ("结果", "不做", "依赖", "寿命", "重量档", "预算和停手条件", "先试假设",
          "必读", "调用者看得见的变化")
LIMIT = 2500
LINK = re.compile(r"!?\[[^\]\n]*\]\(([^\n)]*)\)")
ADR_TARGET = re.compile(r"(?:[^\s()]*/)?ADR-\d+\.md(?:#[^\s()]+)?")


def card_length(text: str) -> int:
    return len(LINK.sub("", text).strip())


def card_errors(text: str) -> list[str]:
    status = re.search(r"^(?:- \*\*状态\*\*：|\| \*\*状态\*\* \|)[ \t]*(.*)$", text, re.M)
    if status and status[1].startswith(("✅", "已完成")):
        return []

    text = text.split("\n## 收卡记录", 1)[0]  # the close record is checked by tools/close_card.py, not counted here
    errors = []
    if not status or not status[1].strip("| "):
        errors.append("缺状态")
    for field in FIELDS:
        matches = re.findall(rf"^- \*\*{field}\*\*：[ \t]*(\S[^\n]*)$", text, re.M)
        if len(matches) != 1:
            errors.append(f"{field}须填写一次")
        elif field == "重量档" and not re.match(r"[ABC](?:[。 （(]|$)", matches[0]):
            errors.append("重量档须为 A、B 或 C")
        elif field in ("必读", "调用者看得见的变化"):
            value = matches[0]
            targets = [link[1].strip() for link in LINK.finditer(value) if not link[0].startswith("!")]
            if field == "必读" and not any(targets):
                errors.append("必读须包含链接")
            if field == "调用者看得见的变化" and "新边界" in value and not any(map(ADR_TARGET.fullmatch, targets)):
                errors.append("新边界须链接到 ADR")
    acceptance = re.search(r"^## 验收[ \t]*\n(.*?)(?=^#{1,2} |\Z)", text, re.M | re.S)
    items = re.findall(r"^\d+\. [ \t]*\S", acceptance[1], re.M) if acceptance else []
    if not 3 <= len(items) <= 7:
        errors.append(f"验收须有 3–7 条，实际 {len(items)} 条")
    if "冻结" in text:
        errors.append("出现冻结承诺")
    length = card_length(text)
    if length > LIMIT:
        errors.append(f"正文 {length} 字符，超过 {LIMIT}")
    return errors


def test_all_active_task_cards_follow_the_template():
    cards = sorted(TASKS.glob("*.md"))
    assert cards
    failures = [f"{card.name}: {error}" for card in cards
                for error in card_errors(card.read_text(encoding="utf-8"))]
    assert failures == []


def test_the_check_can_fail():
    good = (
        "# T-00：合成卡\n- **状态**：🟡（依赖 ✅）\n"
        "- **结果**：查结果\n- **不做**：无\n- **依赖**：[样本](sample.md)\n"
        "- **寿命**：持续\n- **重量档**：B。\n- **预算和停手条件**：最多 2 片\n- **先试假设**：无\n"
        "- **必读**：[样本](sample.md)\n- **调用者看得见的变化**：无\n"
        "\n## 验收\n\n1. 参考原值。\n2. 查看摘要。\n3. 拒绝损坏副本。\n"
    )
    assert card_errors(good) == []
    assert card_errors(good.replace("：持续", "：")) == ["寿命须填写一次"]
    assert card_errors(good.replace("\n3. 拒绝损坏副本。", "")) == ["验收须有 3–7 条，实际 2 条"]
    for promise in ("完成后冻结", "本卡通过验收后，冻结会话契约。"):
        assert card_errors(good + promise + "\n") == ["出现冻结承诺"]
    reading = "- **必读**：[样本](sample.md)"
    assert card_errors(good.replace(reading + "\n", "")) == ["必读须填写一次"]
    assert card_errors(good.replace(reading, "- **必读**：样本")) == ["必读须包含链接"]
    change = "- **调用者看得见的变化**："
    assert card_errors(good.replace(change + "无\n", "")) == ["调用者看得见的变化须填写一次"]
    assert card_errors(good.replace(change + "无", change + "  ")) == ["调用者看得见的变化须填写一次"]
    for value in ("新边界", "新边界 [ADR-01](sample.md)"):
        assert card_errors(good.replace(change + "无", change + value)) == ["新边界须链接到 ADR"]
    assert card_errors(good.replace(change + "无", change + "新边界 [ADR-01](../decisions/ADR-01.md)")) == []
    assert card_errors(good + "长" * LIMIT)[0].endswith("超过 2500")
    assert card_length("[样本](" + "x" * LIMIT + ")") == 0
    assert card_errors("| **状态** | ✅ 已完成（存档） |\n完成后冻结\n") == []
    record = "\n## 收卡记录\n- **审查处置**：\n  - 推迟（T-47）：流程冻结期间记入待改清单" + "长" * LIMIT + "\n"
    assert card_errors(good + record) == []
    assert card_errors(good + "冻结\n" + record) == ["出现冻结承诺"]
