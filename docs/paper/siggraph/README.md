# SIGGRAPH 双栏排版 · 中文内部工作稿

[main.tex](main.tex) 是编译入口，[body.tex](body.tex) 是从 [中文 Markdown 稿](../paper.cn.md) 转换的正文。本目录包含编译所需的插图、参考文献和 ACM 模板。图 1 位于首页标题下方。

在 Windows 上安装 MiKTeX 和 Strawberry Perl。中文排版使用 ctex 的 Windows 字体配置。在本目录运行以下命令生成 PDF。

```powershell
latexmk -xelatex -interaction=nonstopmode -halt-on-error main.tex
```

在 VS Code 中也可以打开主文件，通过 LaTeX Workshop 选择 latexmk 的 XeLaTeX 配方。

修改稿件时同步正文与 Markdown。更新参考文献时同步 [Markdown 稿的文献库](../references.bib) 与本目录的副本。五张矢量原图见 [插图目录](../figures/README.md)。

本稿和插图仅供团队在私有仓库中使用。
