"""The card-close check: did the process run, as opposed to does the product work (docs/08, section 6).

    uv run python tools/close_card.py T-46        # once, at card close, beside `verify.py --level release`
    uv run python tools/close_card.py --self-test # shows each check failing on a bad sample

Product tests say whether the product is right; this script only says whether the card was closed by the rules,
so none of it belongs in the test suite. It checks:
- the card's `## 收卡记录` section: where the expected values came from, one upstream/downstream line
  (product -> consumer -> evidence), one disposition per review item (已修 naming who re-read the fix / 推迟 naming the card that takes it over /
  不采纳 with a reason), and the count of problems that earlier cards let through to this one;
- no commit on the branch carries an AI attribution line.
Writes nothing. Exits 1 with every problem listed.
"""

import re
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
ATTRIBUTION = re.compile(r"^\s*(co-authored-by:.*\b(claude|anthropic|openai|codex|gemini|copilot)\b"
                         r"|.*generated (with|by) .*\b(claude|codex|gemini|copilot|chatgpt)\b)", re.I | re.M)
DISPOSITION = re.compile(r"^(已修|不采纳|推迟)[（(]?([^）)：:]*)[）)]?[：:]\s*(\S.*)$")


def field(section: str, name: str) -> str | None:
    found = re.search(rf"^- \*\*{name}\*\*：[ \t]*(.*)$", section, re.M)
    return found.group(1).strip() if found else None


def record_problems(card_text: str) -> list[str]:
    parts = re.split(r"^## 收卡记录[ \t]*$", card_text, maxsplit=1, flags=re.M)
    if len(parts) < 2:
        return ["the card has no `## 收卡记录` section"]
    section = re.split(r"^## ", parts[1], maxsplit=1, flags=re.M)[0]
    problems = []
    if not field(section, "期望值出处"):
        problems.append("期望值出处 is missing or empty")
    flow = field(section, "上下游") or ""
    if flow.count("→") < 2:
        problems.append("上下游 must read: product → consumer → evidence")
    leaked = field(section, "漏下来的问题")
    if leaked is None or not re.fullmatch(r"\d+", leaked.split("（")[0].split(" ")[0]):
        problems.append("漏下来的问题 must start with a whole number")
    review = re.search(r"^- \*\*审查处置\*\*：[ \t]*\n((?:[ \t]+- .*\n?)*)", section, re.M)
    items = [line.strip()[2:] for line in review.group(1).splitlines()] if review else []
    if not items:
        problems.append("审查处置 needs one sub-item per review finding (write `  - 无审查意见` if there were none)")
    for item in items:
        match = DISPOSITION.match(item)
        if item == "无审查意见" and len(items) == 1:
            continue
        if not match:
            problems.append(f"审查处置 item without 已修 / 推迟 / 不采纳: {item}")
        elif match.group(1) == "推迟" and not re.search(r"T-\d+", match.group(2)):
            problems.append(f"推迟 must name the card that takes it over, e.g. 推迟（T-47）：…: {item}")
        elif match.group(1) == "已修" and "复看" not in match.group(2):
            problems.append(f"已修 must say who re-read the fix, e.g. 已修（复看：原审查者）：…: {item}")
    return problems


def attributed(messages: list[str]) -> list[str]:
    return [m.splitlines()[0] for m in messages if ATTRIBUTION.search(m)]


def branch_messages() -> list[str]:
    base = subprocess.run(["git", "merge-base", "HEAD", "origin/main"], cwd=REPO, capture_output=True, text=True)
    if base.returncode:
        sys.exit("close_card: no origin/main to compare with; fetch it first")
    out = subprocess.run(["git", "log", "--format=%B%x00", f"{base.stdout.strip()}..HEAD"], cwd=REPO,
                         capture_output=True, text=True, encoding="utf-8", check=True).stdout
    return [m.strip() for m in out.split("\0") if m.strip()]


GOOD = """# T-00：样本
## 验收
1. x
## 收卡记录
- **期望值出处**：T-43 封存基线
- **上下游**：建造记录 → T-47 续算 → `asrp run` 实跑输出
- **审查处置**：
  - 已修（复看：原审查者）：空表取默认值
  - 推迟（T-47）：续算时再核对通道
  - 不采纳：字段名改英文，理由是插件界面已是英文
- **漏下来的问题**：2（T-45 的空表默认值）
"""


def self_test() -> None:
    assert record_problems(GOOD) == [], record_problems(GOOD)
    bad = {
        "no section": GOOD.split("## 收卡记录")[0],
        "empty source": GOOD.replace("T-43 封存基线", ""),
        "flow": GOOD.replace("建造记录 → T-47 续算 → `asrp run` 实跑输出", "建造记录给续算"),
        "leak count": GOOD.replace("2（T-45 的空表默认值）", "若干"),
        "no review items": re.sub(r"(?m)^  - .*\n", "", GOOD),
        "blank disposition": GOOD.replace("不采纳：", "看过了："),
        "deferred nowhere": GOOD.replace("推迟（T-47）", "推迟"),
        "fix nobody re-read": GOOD.replace("已修（复看：原审查者）", "已修"),
    }
    none = re.sub(r"(?m)^  - .*\n", "", GOOD).replace("- **审查处置**：\n", "- **审查处置**：\n  - 无审查意见\n")
    assert record_problems(none) == [], record_problems(none)
    for name, text in bad.items():
        assert record_problems(text), f"self-test: the {name!r} sample passed"
    assert attributed(["Fix\n\nCo-Authored-By: Claude <noreply@anthropic.com>", "Add\n\nGenerated with Claude Code"]) \
        == ["Fix", "Add"]
    assert attributed(["T-46: build\n\nCo-Authored-By: Lab Member <a@example.com>"]) == []
    print(f"close_card self-test: the good sample passes, all {len(bad) + 2} bad samples fail")


def main(args: list[str]) -> None:
    if args == ["--self-test"]:
        self_test()
        return
    if len(args) != 1 or not re.fullmatch(r"T-\d+[A-Za-z]?", args[0]):
        sys.exit("usage: close_card.py T-xx | --self-test")
    card = REPO / "docs" / "tasks" / f"{args[0]}.md"
    if not card.is_file():
        sys.exit(f"close_card: {card.relative_to(REPO)} not found (close the card before moving it to the archive)")
    problems = record_problems(card.read_text(encoding="utf-8"))
    problems += [f"commit carries an AI attribution: {line}" for line in attributed(branch_messages())]
    for problem in problems:
        print(f"close_card {args[0]}: {problem}")
    if problems:
        sys.exit(1)
    print(f"close_card {args[0]}: passed")


if __name__ == "__main__":
    main(sys.argv[1:])
