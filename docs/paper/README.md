# docs/paper：论文的源文件

这里放论文的大纲和论文本身：用 Markdown 写正文，参考文献放在 BibTeX 文件里，最后用 Pandoc 生成 PDF。**大纲和写作计划在 [outline.md](outline.md)**：每一节写什么、证据在哪、配什么图，以那里为准；`paper.md` 里只放论文的文字。

**状态**：中文工作稿（`paper.cn.md`）和向量图（`figures/fig1, 2, 4, 6, 7`）已成稿（2026-12-01）；英文投稿稿 `paper.md` 已按中文稿译成全文（2026-12-01），两份稿子内容一致。

## 文件

| 文件 | 是什么 |
|---|---|
| `outline.md` | 大纲和写作计划（中文）：每一节写什么、证据在哪、配什么图，投稿前要解决的问题，候选参考文献 |
| `paper.cn.md` | 论文的**中文工作稿**，给项目内部讨论用：结构和 `paper.md` 相同，已经按大纲写成了文字，缺的地方标着 `TODO`。改数字时两份稿子一起改 |
| `paper.md` | 论文正文，**用英文写**，投稿用这一份。开头的 YAML 写标题、作者、摘要、参考文献文件；正文按 [大纲](outline.md) 第 2 节的章节排 |
| `references.bib` | 参考文献，BibTeX 格式。条目来自 [大纲](outline.md) 第 4 节。`keywords` 字段写 `verified` 的已在网上核对过，写 `unverified` 的是按记忆列出的，卷期页码在投稿前要逐条核对 |
| `figures/` | 论文的图。现在只有一个清单（`figures/README.md`），图做好以后放在这里 |

## 怎么写

- **引用文献**：正文里写 `[@nesme2009preserving]`，几条一起写 `[@hu2018tetwild; @hu2020ftetwild]`。键名就是 `references.bib` 里每条的第一个字段；
- **插图**：图做好以后，用 Markdown 的图片语法插入（感叹号，方括号里写图注，圆括号里写 `figures/` 下的文件名），后面紧跟 `{#fig:名字}` 给它起名，引用时写 `@fig:名字`（要用下面的 `pandoc-crossref`）。图还没做好之前，正文里只写占位的文字，不写图片链接：文档检查会检查每个链接指向的文件是否存在，写在代码格式里的链接也算；
- **公式**：直接写 LaTeX，比如 `$X = P + W \Delta L$`；
- **数字**：每个数字都要能在项目文档里找到出处，写作时照 [大纲](outline.md) 每一节末尾的"材料"去查，不凭记忆写；
- **能说和不能说**：照 [大纲](outline.md) 第 2.6 节的"结果怎么表述"。

## 怎么生成 PDF

需要先装两样东西（本仓库没有，也不需要放进仓库）：

1. [Pandoc](https://pandoc.org)；要图表自动编号的话，再装 [pandoc-crossref](https://github.com/lierdakil/pandoc-crossref)；
2. 一个 LaTeX 发行版，Windows 上常用 MiKTeX 或 TeX Live。

装好以后，在本文件夹里运行：

```bash
pandoc paper.md --citeproc -o paper.pdf
```

中文稿要用支持中文的 LaTeX 引擎 XeLaTeX（字体在 `paper.cn.md` 开头的 `CJKmainfont` 里设，默认是 Windows 自带的微软雅黑）：

```bash
pandoc paper.cn.md --citeproc --pdf-engine=xelatex -o paper.cn.pdf
```

用 `pandoc-crossref` 时：

```bash
pandoc paper.md --filter pandoc-crossref --citeproc -o paper.pdf
```

两份稿子里的"第 [@sec:…] 节"这类章节引用要用 `pandoc-crossref` 才会变成编号。生成的 `paper.pdf`、`paper.cn.pdf` 不提交（它是可以随时重新生成的文件）。**投稿时**多半要套期刊的 LaTeX 模板：先用 `pandoc paper.md -o paper.tex` 转成 LaTeX，再放进模板里做最后的排版。投哪个期刊还没定（[大纲](outline.md) 第 3.2 节）。

## 保密

- 论文里会有实验室资产的图和 Ziva 的对比数据，所以这个文件夹和生成的 PDF 都只在私有仓库里，不发到仓库以外的地方；
- 实验室的论文还在审稿中。在实验室同意之前，这里不写它的题目和作者，也不引用它的内容（[大纲](outline.md) 第 3.1 节第 1 条）；`paper.md` 里引用它的地方只留 `TODO` 占位；
- 投稿前要解决的问题（署名、资产授权、Ziva 对比能否发表、研究员评审）都在 [大纲](outline.md) 第 3.1 节。
