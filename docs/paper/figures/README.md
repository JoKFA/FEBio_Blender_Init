# docs/paper/figures：论文的图

图做好以后放在这个文件夹里，在 [paper.md](../paper.md) 里插入。每张图要画什么、数字从哪来，以 [大纲](../outline.md) 第 2 节为准；这里只记每张图的文件名和进度。

**插图前先把图放进来**：文档检查会检查每个链接指向的文件是否存在，图还没做好时，`paper.md` 里只写占位文字。

| 图表 | 内容 | 在论文的哪一节 | 素材 | 进度 |
|---|---|---|---|---|
| 图 1 | 替换前后对照：控制器不变，Maya + Ziva 换成 Blender + FEBio | 引言 | `fig1_workflow.svg` | 初版 SVG 已生成 |
| 图 2 | 系统结构和 12 步流程，以及和实验室代码的分界 | 系统设计 | `fig2_pipeline.svg` | 初版 SVG 已生成 |
| 图 3 | Blender 面板的三步截图 | 实现 | [15](../../15-prototype.md) 第 2.2 节的走查截图（`data/preview/walk_3_aa_result.png`） | 已嵌入工作稿，公开需授权 |
| 图 4 | 基于误差隔离的三层验证示意 | 验证和结果 | `fig4_validation.svg` | 初版 SVG 已生成 |
| 图 5 | 中性到 AA 的正面截帧：粗格子、细网格、Ziva 整张脸 | 验证和结果 | [15](../../15-prototype.md) 的截帧（`data/preview/prototype_aa36_front_physics.png`）；**资产授权确认以前不放进投稿稿** | 已嵌入工作稿，公开需授权 |
| 图 6 | 逐帧差别曲线：物理层均值与最大值，对 Ziva 两次运行 | 验证和结果 | `fig6_distances.svg`（数字来自 `data/preview/prototype_compare_*.json`） | SVG 已生成 |
| 图 7 | 上唇被带动的距离：细网格基线/软约束对照、粗格子、Ziva | 讨论 | `fig7_upper_lip.svg`（数字来自 ADR-44、E-20） | SVG 已生成 |
| 表 1 | Ziva 的设置和我们的设置 | 验证和结果 | T-34 卡 | 未开始 |
| 表 2 | 每项检查：检查什么、验收线、实测结果、反例对照 | 验证和结果 | T-34 卡、[07](../../07-validation.md) | 未开始 |
| 表 3 | 速度：两边的机器、线程数、每帧耗时 | 验证和结果 | E-19、ADR-44 | 未开始 |

表格直接写在 `paper.md` 里，不放图片。

**约定**：

- 文件名用英文，比如 `fig2_system.png`、`fig6_difference_per_frame.pdf`；矢量图优先用 PDF 或 SVG；
- 画图用的脚本如果要进仓库，放在 `tools/` 并在这里写明是哪一个；含实验室网格的中间数据不进仓库。
