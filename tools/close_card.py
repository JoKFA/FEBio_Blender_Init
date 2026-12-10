"""The card-close check: did the process run, as opposed to does the product work (docs/08, section 6).

    uv run python tools/close_card.py T-46        # once, at card close, before the last `verify.py --level release`
    uv run python tools/close_card.py --self-test # shows each check failing on a bad sample

Product tests say whether the product is right; this script only says whether the card was closed by the rules,
so none of it belongs in the test suite. It checks:
- the card's `## 收卡记录` section: where the expected values came from, the upstream/downstream lines
  (product -> consumer -> evidence, one per consumer), one disposition per review item (已修 naming who re-read the
  fix / 推迟 naming an active card that takes it over and already names this card / 不采纳 with a reason, or
  无审查意见 naming the reviewer), the problems that earlier cards let through to this one (the count, then one
  sub-item per problem naming the card it came from), and this card's own known limits (`已知限制`: `无`, or each
  推迟 to a card as above or 保留 with why it leaves the decided endpoints alone);
- on an A- or B-tier card: the decided endpoints it touches, listed before work started (`已定终点`, each
  `终点：出处`, or `无：理由`), and `终点矛盾` naming the design reviewer and the two code reviewers (attack and
  downstream), with their answers to the three cross-card questions (dependency direction, assumptions written in
  as fixed, whether later cards can build on it) and each contradiction they found fixed and re-read, or not adopted
  with a reason; a contradiction cannot be deferred (docs/08, section 5);
- a review item is never set aside with "not in this card" alone: defer it to the card that takes it, or say why not;
- no commit on the branch carries an AI attribution line or an AI author or committer.
Writes nothing. Exits 1 with every problem listed.
"""

import re
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
AI = r"\b(claude|anthropic|openai|codex|gemini|copilot|chatgpt)\b"
ATTRIBUTION = re.compile(rf"^\s*(co-authored-by:.*{AI}|.*generated (with|by) .*{AI})", re.I | re.M)
DISPOSITION = re.compile(r"^(已修|不采纳|推迟)(?:[（(]([^）)]*)[）)])?[：:]\s*(\S.*)$")
STATUS = re.compile(r"^(?:- \*\*状态\*\*：|\| \*\*状态\*\* \|)[ \t]*(.*)$", re.M)  # as in tests/test_task_cards.py
REREAD = re.compile(r"(?<!未)复看[：:]\s*\S")
NO_FINDINGS = re.compile(r"^无审查意见[（(]审查[：:]\s*\S[^）)]*[）)]$")
TIER_AB = re.compile(r"^- \*\*重量档\*\*：[ \t]*[AB]", re.M)
REVIEWER = r"[：:]\s*([^；;）)]*?)\s*"
CONTRADICTIONS = re.compile(rf"^- \*\*终点矛盾\*\*[（(]设计审查{REVIEWER}[；;]\s*攻击审查{REVIEWER}[；;]\s*下游审查{REVIEWER}[）)]"
                            r"：[ \t]*(.*)\n?((?:[ \t]+- .*\n?)*)", re.M)
CARD = re.compile(r"T-\d+[A-Za-z]?")
KEPT = re.compile(r"^保留[：:]\s*\S")
# What both reviews answer across cards: calls to modules a later card deletes, endpoint needs written in as fixed,
# and whether the later cards can build on this one (docs/08, section 5, step 3).
QUESTIONS = ("依赖方向", "写死的假设", "后续卡")
NOT_HERE = re.compile(r"不在本卡")  # "out of this card's scope" names no card and gives no reason


def field(section: str, name: str) -> list[str] | None:
    """The field's value and its indented sub-items, without blanks; None when the field is not there."""
    found = re.search(rf"^- \*\*{name}\*\*：[ \t]*(.*)\n?((?:[ \t]+- .*\n?)*)", section, re.M)
    if not found:
        return None
    values = [found.group(1).strip()] + [line.strip()[2:].strip() for line in found.group(2).splitlines()]
    return [v for v in values if v]


def is_done(card_text: str) -> bool:
    status = STATUS.search(card_text)
    return bool(status) and status[1].strip("| ").startswith(("✅", "已完成"))


def active_cards() -> dict[str, str]:
    """The text of each card in docs/tasks/ that is not done (done cards may stay there until they are archived)."""
    texts = {card.stem: card.read_text(encoding="utf-8") for card in (REPO / "docs" / "tasks").glob("T-*.md")}
    return {name: text for name, text in texts.items() if not is_done(text)}


def record_problems(card_text: str, active: dict[str, str] | None = None) -> list[str]:
    """`active`: the text of each card a deferral may go to."""
    active = active_cards() if active is None else active
    own = (CARD.match(card_text.lstrip("# ")) or [""])[0]
    parts = re.split(r"^## 收卡记录[ \t]*$", card_text, maxsplit=1, flags=re.M)
    if len(parts) < 2:
        return ["the card has no `## 收卡记录` section"]
    section = re.split(r"^## ", parts[1], maxsplit=1, flags=re.M)[0]
    problems = []
    if not field(section, "期望值出处"):
        problems.append("期望值出处 is missing or empty")
    flows = field(section, "上下游") or []
    if not flows or any(flow.count("→") < 2 for flow in flows):
        problems.append("上下游 must read: product → consumer → evidence (one line or sub-item per consumer)")
    leaked = field(section, "漏下来的问题") or [""]
    count = re.fullmatch(r"(\d+)(?:[（(].*[）)])?", leaked[0])  # a note in brackets may follow the number
    if not count:
        problems.append("漏下来的问题 is a whole number, then one sub-item per problem")
    elif int(count[1]) != len(leaked) - 1:
        problems.append(f"漏下来的问题 says {count[1]} but lists {len(leaked) - 1}: one sub-item per problem")
    for item in leaked[1:]:
        source = re.match(r"(T-\d+[A-Za-z]?)[：:]", item)
        if not source or source[1] == own:
            problems.append(f"a 漏下来的问题 sub-item starts with the earlier card it came from, e.g. T-45：…: {item}")
    limits = re.search(r"^- \*\*已知限制\*\*：[ \t]*(.*)\n?((?:[ \t]+- .*\n?)*)", section, re.M)
    value, kept = (limits[1].strip(), sub_items(limits[2])) if limits else ("", [])
    if not limits or (value, bool(kept)) not in (("无", False), ("", True)):
        problems.append("已知限制 is `无`, or one sub-item per limit this card leaves: 推迟（T-xx）：… or 保留：…")
    for item in kept:
        if KEPT.match(item):
            continue
        problems += (disposition_problems("已知限制", item, active, own=own) if item.startswith("推迟") else
                     [f"已知限制 item is 推迟（T-xx）：… or 保留：<why it leaves the decided endpoints alone>: {item}"])
    review = re.search(r"^- \*\*审查处置\*\*：[ \t]*\n((?:[ \t]+- .*\n?)*)", section, re.M)
    items = sub_items(review.group(1)) if review else []
    if not items:
        problems.append("审查处置 needs one sub-item per review finding (`  - 无审查意见（审查：谁）` if there were none)")
    if not (len(items) == 1 and NO_FINDINGS.match(items[0])):
        problems += [p for item in items for p in disposition_problems("审查处置", item, active, own=own)]
    if TIER_AB.search(parts[0]):
        problems += endpoint_problems(parts[0], section, active, own)
    return problems


def sub_items(block: str) -> list[str]:
    return [line.strip()[2:].strip() for line in block.splitlines()]


def disposition_problems(where: str, item: str, active: dict[str, str], deferrable: bool = True,
                         own: str = "") -> list[str]:
    match = DISPOSITION.match(item)
    if not match:
        return [f"{where} item without 已修 / 推迟 / 不采纳 (or 无审查意见 without the reviewer): {item}"]
    kind, brackets, text = match.group(1), match.group(2) or "", match.group(3)
    if kind == "已修" and not REREAD.search(brackets):
        return [f"已修 must say who re-read the fix, e.g. 已修（复看：原审查者）：…: {item}"]
    if kind == "不采纳" and NOT_HERE.search(text):
        return [f"不在本卡 is not a reason: defer it to the card that takes it, or say why it is not adopted: {item}"]
    if kind == "推迟" and not deferrable:
        return [f"a contradiction with a decided endpoint is fixed now, never deferred (docs/08, section 5): {item}"]
    if kind == "推迟":
        cards = re.findall(r"T-\d+[A-Za-z]?", brackets)
        if not cards:
            return [f"推迟 must name the card that takes it over, e.g. 推迟（T-47）：…: {item}"]
        if not all(card in active for card in cards):
            return [f"推迟 names a card that is done or not in docs/tasks/: {item}"]
        silent = [card for card in cards if own and not re.search(rf"{own}(?![0-9])", active[card])]
        if silent:
            return [f"推迟 to {'、'.join(silent)}, which does not name {own} yet: write it into that card: {item}"]
    return []


def endpoint_problems(body: str, section: str, active: dict[str, str], own: str = "") -> list[str]:
    """An A- or B-tier card lists the decided endpoints it touches before work starts, and records what the design
    review and the code review found against them."""
    problems = []
    listed = re.search(r"^- \*\*已定终点\*\*：[ \t]*(.*)\n?((?:[ \t]+- .*\n?)*)", body, re.M)
    value, endpoints = (listed.group(1).strip(), sub_items(listed.group(2))) if listed else ("", [])
    if endpoints and (value or not all(re.fullmatch(r"[^：:]+[：:]\s*\S.*", e) for e in endpoints)):
        problems.append("each 已定终点 sub-item reads `终点：出处`, with nothing after the field name")
    elif not endpoints and not re.fullmatch(r"无[：:]\s*\S.*", value):
        problems.append("an A- or B-tier card needs `已定终点` before work starts: one sub-item `终点：出处` each, "
                        "or `无：理由`")
    found = CONTRADICTIONS.search(section)
    if not found or not all(found.group(1, 2, 3)):
        return problems + ["an A- or B-tier card needs `终点矛盾（设计审查：谁；攻击审查：谁；下游审查：谁）：`, then "
                           "the three answers and one sub-item per contradiction"]
    if found.group(4).strip():
        problems.append("终点矛盾 has nothing after its colon: the answers and contradictions are sub-items")
    items = sub_items(found.group(5))
    answers = [item for item in items if item.startswith(QUESTIONS)]
    for question in QUESTIONS:
        if not any(re.match(rf"{question}[：:]\s*\S", answer) for answer in answers):
            problems.append(f"终点矛盾 needs the reviewers' answer `{question}：<conclusion>`")
    return problems + [p for item in items if item not in answers
                       for p in disposition_problems("终点矛盾", item, active, deferrable=False, own=own)]


def attributed(messages: list[str]) -> list[str]:
    return [m.splitlines()[0] for m in messages if ATTRIBUTION.search(m)]


def branch_commits() -> list[tuple[str, str]]:
    """(author and committer, message) of each commit on this branch since it left main."""
    for ref in ("origin/main", "main"):
        base = subprocess.run(["git", "merge-base", "HEAD", ref], cwd=REPO, capture_output=True, text=True)
        if base.returncode == 0:
            break
    else:
        sys.exit("close_card: no origin/main or main to compare with; fetch it first")
    out = subprocess.run(["git", "log", "--format=%an <%ae> %cn <%ce>%x01%B%x00", f"{base.stdout.strip()}..HEAD"],
                         cwd=REPO, capture_output=True, text=True, encoding="utf-8", check=True).stdout
    return [(who, message) for who, _, message in (c.strip().partition("\x01") for c in out.split("\0") if c.strip())]


def commit_problems(commits: list[tuple[str, str]]) -> list[str]:
    problems = [f"commit carries an AI attribution: {line}" for line in attributed([m for _, m in commits])]
    problems += [f"commit has an AI author or committer ({who}): {m.splitlines()[0] if m else ''}"
                 for who, m in commits if re.search(AI, who, re.I)]
    return problems


GOOD = """# T-00：样本
## 验收
1. x
## 收卡记录
- **期望值出处**：T-43 封存基线
- **上下游**：
  - 建造记录 → T-47 续算 → `asrp run` 实跑输出
  - 建造记录 → T-55 迁移 → 拒绝旧格式的输出
- **审查处置**：
  - 已修（复看：原审查者）：空表取默认值
  - 推迟（T-47）：续算时再核对通道，已写进 T-47
  - 不采纳：字段名改英文，理由是插件界面已是英文
- **漏下来的问题**：1
  - T-45：空表默认值
- **已知限制**：无
"""


def self_test() -> None:
    active = {"T-47": "## 起步约束（T-00 收卡转来）\n", "T-48": "## 起步约束\n"}
    assert record_problems(GOOD, active) == [], record_problems(GOOD, active)
    limits = GOOD.replace("- **已知限制**：无", "- **已知限制**：\n  - 推迟（T-47）：整脸再核对，已写进 T-47\n"
                          "  - 保留：正好 180° 时丢符号，只在这个角度出现，不碰已定终点")
    assert record_problems(limits, active) == [], record_problems(limits, active)
    one_line = GOOD.replace("：\n  - 建造记录 → T-47 续算 → `asrp run` 实跑输出\n  - 建造记录 → T-55 迁移 → 拒绝旧格式的输出",
                            "：建造记录 → T-47 续算 → `asrp run` 实跑输出")
    assert record_problems(one_line, active) == [], record_problems(one_line, active)
    bad = {
        "no section": GOOD.split("## 收卡记录")[0],
        "empty source": GOOD.replace("T-43 封存基线", ""),
        "flow": GOOD.replace("建造记录 → T-55 迁移 → 拒绝旧格式的输出", "建造记录给迁移"),
        "leak count": GOOD.replace("问题**：1", "问题**：若干"),
        "leak count off": GOOD.replace("问题**：1", "问题**：2"),
        "leak without its card": GOOD.replace("  - T-45：空表默认值", "  - 空表默认值"),
        "own problem counted as leaked": GOOD.replace("  - T-45：空表默认值", "  - T-00：空表默认值"),
        "no known limits": GOOD.replace("- **已知限制**：无\n", ""),
        "a known limit without disposition": limits.replace("保留：正好", "正好"),
        "a known limit deferred into a card that does not name it": limits.replace("推迟（T-47）", "推迟（T-48）"),
        "a known limit text and items both": limits.replace("已知限制**：", "已知限制**：无"),
        "deferred into a card that does not name it": GOOD.replace("推迟（T-47）", "推迟（T-48）"),
        "no review items": re.sub(r"(?m)^  - (已修|推迟|不采纳).*\n", "", GOOD),
        "blank disposition": GOOD.replace("不采纳：", "看过了："),
        "deferred nowhere": GOOD.replace("推迟（T-47）", "推迟"),
        "deferred to a done card": GOOD.replace("推迟（T-47）", "推迟（T-45）"),
        "fix nobody re-read": GOOD.replace("已修（复看：原审查者）", "已修"),
        "fix marked not re-read": GOOD.replace("已修（复看：原审查者）", "已修（未复看：原审查者）"),
        "re-reader left blank": GOOD.replace("已修（复看：原审查者）", "已修（复看：）"),
        "deferred to one done card of two": GOOD.replace("推迟（T-47）", "推迟（T-47、T-45）"),
        "card in the text, not in brackets": GOOD.replace("推迟（T-47）：", "推迟：在 T-47 之前就有，原因："),
        "re-reader in the text, not in brackets": GOOD.replace("已修（复看：原审查者）：", "已修：原意见要复看：某人，位置："),
        "leak count not whole": GOOD.replace("问题**：1", "问题**：1.5"),
        "leak count with text before the number": GOOD.replace("问题**：1", "问题**：约 1"),
    }
    assert is_done("| **状态** | ✅ 已完成（2026-12-03） |\n") and is_done("- **状态**：✅ 已完成\n")
    assert not is_done("- **状态**：🟢 可以开始\n") and not is_done("# 没有状态行\n")
    review_items = re.compile(r"(?m)^  - (已修|推迟|不采纳).*\n")
    none = review_items.sub("", GOOD).replace("- **审查处置**：\n", "- **审查处置**：\n  - 无审查意见（审查：主会话）\n")
    assert record_problems(none, active) == [], record_problems(none, active)
    bad["no findings, no reviewer"] = none.replace("无审查意见（审查：主会话）", "无审查意见")
    endpoints = "- **重量档**：A\n- **已定终点**：\n  - 整脸多组织：09 M-4\n  - v1 退役：ADR-61\n"
    answers = ("  - 依赖方向：新模块不导入 T-55 要删的模块\n"
               "  - 写死的假设：组织数、起始编号都按对象读，没有写死\n"
               "  - 后续卡：T-47 直接读建造记录，T-54 加组织不改格式\n")
    header = "- **终点矛盾**（设计审查：设计外审；攻击审查：攻击外审；下游审查：下游外审）：\n"
    found = (header + answers +
             "  - 已修（复看：设计外审）：建造记录改为按对象列表\n"
             "  - 不采纳：建造配置名叫 legacy-v1，它只是配置名，不导入 v1 模块\n")
    tier_a = GOOD.replace("## 验收", endpoints + "## 验收").replace("- **漏下来的问题**", found + "- **漏下来的问题**")
    assert record_problems(tier_a, active) == [], record_problems(tier_a, active)
    clean = tier_a.replace(found, header + answers)
    assert record_problems(clean, active) == [], record_problems(clean, active)
    nothing_touched = tier_a.replace("- **已定终点**：\n  - 整脸多组织：09 M-4\n  - v1 退役：ADR-61\n",
                                     "- **已定终点**：无：只改文案\n")
    assert record_problems(nothing_touched, active) == [], record_problems(nothing_touched, active)
    tier_c = GOOD.replace("## 验收", "- **重量档**：C\n## 验收")
    assert record_problems(tier_c, active) == [], record_problems(tier_c, active)
    # The T-46 close record before the outside review, as it was written: these must fail by the named check.
    t46 = "不采纳：`legacy-v1` 接受 `ziva_static`，理由是它是整张脸，多组织不在本卡"
    endpoint_bad = {
        "an A-tier card with no endpoints listed": (tier_a.replace(endpoints, "- **重量档**：A\n"), "已定终点"),
        "endpoints 无 without a reason": (nothing_touched.replace("无：只改文案", "无"), "已定终点"),
        "an endpoint without its source": (tier_a.replace("v1 退役：ADR-61", "v1 退役"), "终点：出处"),
        "no contradiction record": (tier_a.replace(found, ""), "终点矛盾"),
        "the attack reviewer not named": (tier_a.replace("攻击审查：攻击外审", "攻击审查："), "终点矛盾"),
        "the downstream reviewer not named": (tier_a.replace("下游审查：下游外审", "下游审查："), "终点矛盾"),
        "one code reviewer for both angles": (tier_a.replace("攻击审查：攻击外审；下游审查：下游外审", "代码审查：外审"),
                                              "终点矛盾"),
        "the design reviewer not named": (tier_a.replace("设计审查：设计外审；", "设计审查：；"), "终点矛盾"),
        "text after the contradiction field": (tier_a.replace("下游外审）：\n", "下游外审）：无\n"), "nothing after"),
        "no answer on dependency direction": (clean.replace("  - 依赖方向：新模块不导入 T-55 要删的模块\n", ""),
                                              "依赖方向"),
        "the written-in answer left blank": (clean.replace("组织数、起始编号都按对象读，没有写死", ""), "写死的假设"),
        "no answer on later cards": (clean.replace("  - 后续卡：T-47 直接读建造记录，T-54 加组织不改格式\n", ""), "后续卡"),
        "a stray line among the answers": (clean.replace(answers, answers + "  - 看过了\n"), "without 已修"),
        "a contradiction deferred": (tier_a.replace("已修（复看：设计外审）", "推迟（T-47）"), "never deferred"),
        "a contradiction fixed, not re-read": (tier_a.replace("已修（复看：设计外审）", "已修"), "re-read"),
        "a contradiction set aside as out of scope": (tier_a.replace(
            "  - 不采纳：建造配置名叫 legacy-v1，它只是配置名，不导入 v1 模块", "  - " + t46), "不在本卡"),
        "a review item set aside as out of scope": (GOOD.replace(
            "不采纳：字段名改英文，理由是插件界面已是英文", t46), "不在本卡"),
    }
    for name, (text, expected) in endpoint_bad.items():
        problems = record_problems(text, active)
        assert any(expected in problem for problem in problems), f"self-test: the {name!r} sample gave {problems}"
    bad.update({name: text for name, (text, _) in endpoint_bad.items()})
    for name, text in bad.items():
        assert record_problems(text, active), f"self-test: the {name!r} sample passed"
    commits = [("A <a@example.com> A <a@example.com>", "Fix\n\nCo-Authored-By: Claude <noreply@anthropic.com>"),
               ("A <a@example.com> A <a@example.com>", "Add\n\nGenerated by Anthropic tooling"),
               ("Claude <noreply@anthropic.com> A <a@example.com>", "Tidy")]
    assert len(commit_problems(commits)) == 3, commit_problems(commits)
    assert commit_problems([("Lab Member <a@example.com> Lab Member <a@example.com>",
                             "T-46: build\n\nCo-Authored-By: Lab Member <a@example.com>")]) == []
    print(f"close_card self-test: the good samples pass, all {len(bad) + len(commits)} bad samples fail")


def main(args: list[str]) -> None:
    if args == ["--self-test"]:
        self_test()
        return
    if len(args) != 1 or not re.fullmatch(r"T-\d+[A-Za-z]?", args[0]):
        sys.exit("usage: close_card.py T-xx | --self-test")
    card = REPO / "docs" / "tasks" / f"{args[0]}.md"
    if not card.is_file():
        sys.exit(f"close_card: {card.relative_to(REPO)} not found (close the card before moving it to the archive)")
    active = {name: text for name, text in active_cards().items() if name != args[0]}
    problems = record_problems(card.read_text(encoding="utf-8"), active)
    problems += commit_problems(branch_commits())
    for problem in problems:
        print(f"close_card {args[0]}: {problem}")
    if problems:
        sys.exit(1)
    print(f"close_card {args[0]}: passed")


if __name__ == "__main__":
    main(sys.argv[1:])
