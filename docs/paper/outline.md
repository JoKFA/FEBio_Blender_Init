# 系统论文大纲

这篇论文讲**原型机是如何用软件实现的**（上次讨论定下的方向，不写形式化），全文按 SAR 的三步来组织：现状（Situation）、方案（Action）、结果（Result）。论文类型是软件实现论文：算法本身不是新的，新的是一套能真正用起来的开源实现，以及证明它可以替换原系统的做法。

论文本身（英文正文 `paper.md`、参考文献 `references.bib`、图）和这份大纲放在同一个文件夹里，怎么写、怎么生成 PDF 见 [README](README.md)；本文是论文的大纲和写作计划。

本文分三块：第 1 节是论文的摘要；第 2 节按论文自己的章节逐节写"写什么、证据在哪、配什么图表"，每节标着它属于 SAR 的哪一步；第 3 节是写作前要和项目负责人、实验室定下来的事；第 4 节是候选参考文献。

## 1. 摘要（Summary）

**现状**：实验室的面部表情研究建立在一个控制器上：给定目标表情，控制器算出嘴唇周围 300 个控制点和下颌该怎么动，再交给 Maya 里的商业插件 Ziva 计算软组织的变形。2024 年 4 月，Ziva 停止销售和支持，许可到期以后实验室的研究流程就没有了物理计算；而且 Ziva 是闭源的，内部怎么算看不到，也写不进论文的方法部分。

**方案**：我们用开源的生物力学有限元软件 FEBio 计算模拟结果，用开源的 Blender 做界面和播放，中间由我们写的核心程序把两者接起来：读入实验室从 Maya 导出的资产，生成四面体网格和场景描述，转换实验室的运动文件，生成 FEBio 的输入，读回结果，再按实验室原来的顺序叠加控制点的蒙皮层，最后打包给 Blender 播放。实验室的控制器和运动文件不用改；研究员在 Blender 里三步（打开资产、选运动、运行）就能跑实验室的运动。

**结果**：我们把计算结果和原 Ziva 的计算结果进行交叉验证。除被替换的物理层以外，每一层都在严格验收容差内复现原系统（下颌运动在 0.01° 以内、实测 6.5×10⁻¹⁴°，控制点层在 0.01 mm 以内、实测 0.000016 mm，训练接口复现实验室存下的 145 份结果、最坏差 0.000007 mm），所以剩下的差别只能来自物理层；粗格子的物理结果通过适用的合理性检查，细网格在嘴角有 7 个四面体体积比越界（[E-25](../explanations/E-25.md)）。在实验室真实的"中性到 AA"运动上，我们的嘴唇（粗格子）和 Ziva 整张脸的结果平均相差 1.88 mm、最大 5.12 mm（物理层，第 36 帧），这个差别只作参照。实测还发现，网格是否把上下唇之间的嘴缝连在一起，决定上唇会不会被下颌带走：上唇中部被带动的距离，嘴缝分开的细网格为 0.15 mm（基线）/ 0.22 mm（全软弹簧对照），嘴缝连在一起的粗格子是 5.51 mm，Ziva 是 4.80 mm。

**关键词**（草稿）：面部仿真；软组织有限元；FEBio；Blender；求解器替换；交叉验证；可复现

## 2. 正文大纲（按论文章节）

| 论文的节 | SAR | 一句话 |
|---|---|---|
| 2.1 引言 | 现状 | Ziva 停售了，实验室怎么办；我们做了什么；贡献 |
| 2.2 背景和相关工作 | 现状 | Ziva 是什么、实验室怎么用它、替代品要满足什么；相关工作 |
| 2.3 系统设计 | 方案 | 软件怎么分块、和实验室代码在哪里分界、数据怎么流动 |
| 2.4 实现 | 方案 | 每一块遇到了什么问题、怎么解决 |
| 2.5 验证和结果 | 结果 | 交叉验证的三层，和 Ziva 差多少，速度 |
| 2.6 讨论 | 结果 | 实测中的发现、局限、结果怎么表述 |
| 2.7 结论 | 结果 | 开放代码，下一步 |

图 1 到图 7、表 1 到表 3 放在用到它们的那一节里，编号按出现的顺序。

### 2.1 引言 【现状】

**写什么**：实验室的研究被绑在 Ziva 上，Ziva 停售了，研究流程没有了物理计算；Ziva 闭源，写不进方法部分。我们的目标：不改实验室的控制器和运动文件，用开源软件替代 Ziva 和 Maya，并证明替换是对的。最后列出贡献。

**图 1**：替换前后对照：控制器不变，Maya + Ziva 换成 Blender + FEBio。要画。

**贡献点**（候选，按软件实现论文的角度排序；证据的数字在后面各节）：

| # | 贡献 | 证据（已有） | 还缺 |
|---|---|---|---|
| C1 | **一套能用的开源实现**：在不改实验室控制器和运动文件的前提下，用 FEBio + Blender 替代 Maya + Ziva，研究员在 Blender 里三步就能跑实验室的运动 | 原型机一、二交付（[15](../15-prototype.md)）；Blender 面板从新开的 Blender 用鼠标走过四遍（2.4 节） | 实验室研究员亲自用一次；安装包（T-40） |
| C2 | **交叉验证的做法**：先证明物理层以外的每一层都在严格容差内复现原系统（实测 10⁻¹³° / 10⁻⁵ mm 级），把差别严格隔离到物理层；再用 Ziva 作参照、不设合格线（ADR-17）；加上参照线（ADR-43）和反例对照 | 2.5 节第 1、2 层的数字（T-34、T-31） | 整理成一套别的"换求解器"项目也能照着做的步骤 |
| C3 | **网格的拓扑本身就是建模选择**：网格是否把嘴缝焊住，决定上唇会不会被下颌带走 | 2.6 节的上唇数字（ADR-44） | 网格加密的系统对照；"这个效应在 Ziva 里来自它的粗网格"的直接证据 |
| C4 | **训练线和回放线的分离**，以及不经过 Maya 的训练接口 | 2.6 节的下唇数字（E-13），`final_shape`（T-31） | 实验室确认这个描述符合他们的流程 |
| C5 | **可复现的工程做法**和踩过的坑 | 运行文件夹加溯源；提交并校验哈希的四面体网格；1 线程逐位相同、多线程误差在 1×10⁻⁹ mm 以内（ADR-38）；[05 踩坑记录](../05-febio-pits.md) | 作为支撑写在实现和附录里 |
| C6 | **在停售前取回参照数据**：许可有效期内上机一次，不改实验室文件，取回 Ziva 的全部设置、两层嘴唇的逐帧参照结果和实验室的运动文件；没有这一步，交叉验证无从谈起 | 取回的内容和核对方法（[E-11](../explanations/E-11.md)，[12](../12-lab-export-checklist.md)）；采集工具 `tools/ziva_machine_export.py`；不依赖 Maya 读取 `.mb` 的盘点工具 | 写清楚采集流程和回读核对，作为其他依赖商业软件的研究组可参考的做法 |
| C7 | **FEBio 能承担整张脸所需的能力**：组织粘组织、皮肤壳、主动肌纤维、存档后接着算逐项可行，组合放大到 8 块组织加皮肤仍逐帧一致 | 四个方块试验（[E-21 归档](../archive/explanations/E-21.md)）和组合门槛（[E-22](../explanations/E-22.md)），都在合成模型上，不用实验室数据 | 41 块组织和整张脸的时间、内存只是推算；写进讨论，作为对"只有嘴唇"的回应，不当作主结果 |

**材料**：[01](../01-overview.md)、ADR-17、ADR-45。

### 2.2 背景和相关工作 【现状】

**Ziva 是什么、从哪来**（文献 R2、R37–R39，写作前再核对一遍）：

- 2015 年在温哥华成立的 Ziva Dynamics 开发，核心是基于有限元的肌肉和软组织仿真；主要产品 Ziva VFX 是 Maya 的插件，2017 年公开发布，用在影视和游戏的角色制作里；
- 2022 年 1 月被 Unity 收购；
- 2024 年 4 月 2 日 Unity 宣布停止销售和支持 Ziva 系列产品，许可到期以后就不能再用。

**实验室怎么用它**：

- 实验室的研究成果是一个控制器：给定目标表情，算出嘴唇周围 300 个 landmark 和下颌该怎么动；控制器下面的物理计算交给 Maya 里的 Ziva（[01](../01-overview.md)，[14](../14-ziva-demo-walkthrough.md)）；
- 实验室的场景里，Ziva 的物理层有 41 块软组织、43 个材料、140 个粘连、10 块骨头、18 个肌肉纤维、2 层皮肤、1 个嵌入器，在时间轴上逐帧推进（[13](../13-explanations.md) E-21）；
- Ziva 是闭源的，内部怎么算看不到，也写不进论文的方法部分。

**替代品要满足什么**（[02](../02-requirements.md)）：实验室的控制器和运动文件不用改；在实验室原本的用法下替代 Ziva 的物理层（ADR-45）；开源、可以复现；能在不装 Maya 的电脑上跑。

**相关工作**：基于解剖的面部仿真（文献 4.2 组）；生物力学有限元平台 FEBio、ArtiSynth、SOFA、Vega（4.3 组和 R39）；四面体网格和嵌入（4.4 组）；线性蒙皮控制层（4.5 组）；计算生物力学的验证和报告规范（4.7 组）。

### 2.3 系统设计 【方案】

**写什么**：软件怎么分块、和实验室的代码在哪里分界、数据怎么流动。论文写的是已经交付的原型机，所以以原型机的系统设计为准：[04 归档](../archive/prototype/04-v1-architecture.md)（原 04 第 1–12 节，原样保存）。地基阶段的新架构（[architecture](../architecture/README.md)，多块组织、皮肤、逐帧接着算）还在做，只在结论里作为下一步提一句。

**三层结构**（[04 归档](../archive/prototype/04-v1-architecture.md) 第 1 节）：

```
Blender 插件（只管界面：打开资产、选运动、运行、回放、和 Ziva 对比）
      │ 调用命令行，传文件夹路径            ▲ 读结果文件
      ▼                                    │
核心程序 asrp_core（独立运行的 Python 程序，命令 asrp）
  资产导入 → 场景描述 → 四面体网格 → 生成 FEBio 输入 → 调用 FEBio
  → 读结果 → landmark 层 → 回放包、对比报告、溯源记录
      │ .feb 输入文件                       ▲ 日志和结果
      ▼                                    │
FEBio（有限元求解，不改它的代码）
```

**三条设计原则**（同上第 1 节，ADR-03）：

1. **Blender 只管界面**：插件里不写任何计算，插件崩了或以后换界面，计算部分不受影响；
2. **核心程序不依赖 Blender**：可以单独在命令行里运行，以后实验室的控制器也能直接调用它；
3. **模块之间只通过文件交换数据**：每一步的输入、输出都能单独打开检查，出了问题能定位到哪一步。

**和实验室代码的分界**（同上第 12.1 节）：我们只顶替两样软件，Ziva（物理）和 Maya（摆关节、蒙皮、读网格、播放）。实验室的控制器、landmark 和权重、目标姿态、运动文件都是实验室的，不变。

| 事情 | 原来谁做 | 换掉以后谁做 |
|---|---|---|
| 决定下颌转多少、每个 landmark 走到哪 | 实验室的控制器 | 实验室，不变 |
| 物理：重力沉降、下颌带动嘴唇、粘连、惯性 | Ziva | FEBio 加我们的物理段 |
| 按权重把 landmark 的位移加到嘴唇上 | Maya（`skinCluster`） | 我们的 landmark 层 |
| 把嘴唇形状交给控制器训练 | Maya（读网格） | 我们的训练接口 |
| 打开场景、播放 | Maya 的时间轴 | Blender 插件 |

**两段计算**（同上第 2 节）：最终的嘴唇形状 = **物理段**（FEBio：下颌带动、重力、惯性、粘连）+ **landmark 段**（300 个 landmark 按蒙皮权重叠加，纯几何）。先物理、后蒙皮的顺序来自实验室的场景和源码（ADR-29），并在 Ziva 里实测过：Ziva 的蒙皮前形状加上"权重 × landmark 平移"，还原出 Ziva 的蒙皮后形状，47 帧、10,240 个顶点里最大误差 0.000016 mm（[13](../13-explanations.md) E-11）。分成两段，和 Ziva 比较时差别出在哪一段一眼就能看出来，这也是 2.5 节交叉验证的基础。

**物理后端接口**（同上第 6 节）：物理计算抽象成"准备、运行、交结果"三件事。FEBio 是第一个实现；Ziva 不在我们的软件里运行，它在实验室机器上导出的结果按同样的"交结果"格式读入，作为参照后端。以后换求解器，只需要重写这一层。

**两个对接接口**（同上第 12.3、12.4 节）：

| 接口 | 实验室给什么 | 我们交回什么 |
|---|---|---|
| 回放：一整段运动 | 控制器算好的运动文件 | 运行文件夹：只有物理的形状、最终形状、回放包、五项检查 |
| 训练：一步一问 | 下颌转动和 300 个 landmark 的位置 | 嘴唇全部顶点的位置（静止形状 + landmark 层，不跑物理） |

**运行文件夹和出错处理**（同上第 4、9 节）：每次运行一个文件夹，里面的输入、中间文件、结果和溯源记录足以独立重现这次运行。FEBio 不收敛、事后处理出错、被取消时，都不留任何结果；**绝不在失败时显示上一次的旧结果**，这是最容易误导研究的情况。

**完整流程**：从 Maya 导出到 Blender 播放、和 Ziva 对比一共 12 步，每一步的命令和 `.py` 文件见 [16](../16-pipeline.md)。

**图 2**：系统结构和 12 步流程：核心程序、FEBio、Blender 插件，哪一步由谁做，和实验室代码的分界。要画，结构按 [04 归档](../archive/prototype/04-v1-architecture.md) 第 1 节，流程按 [16](../16-pipeline.md)。

**材料**：[04 归档](../archive/prototype/04-v1-architecture.md) 第 1、2、4、6、9、12 节，[16](../16-pipeline.md)，ADR-03。

### 2.4 实现 【方案】

**写什么**：每一块遇到了什么问题、怎么解决、怎么证明解决了。建议的小节：资产导入和坐标换算；四面体网格（细网格和规则格子，嵌入）；粘连的实现；生成 FEBio 模型和踩过的坑；运动转换和 landmark 层；训练接口；Blender 插件（三步面板、回放、和 Ziva 并排）；可复现（运行文件夹、溯源、确定性）。

| 问题 | 做法 | 出处 |
|---|---|---|
| 单位和坐标轴：Maya 场景是 Y 轴朝上的场景单位，FEBio 用 mm、Z 轴朝上 | 全流程只在导入时换算一次（× 0.962，Y → Z）；物理尺度 k 单独处理 | ADR-36，[16](../16-pipeline.md) 第 4 节 |
| 嘴唇只有表面网格，有限元要体积网格；而且嘴唇网格自己穿过自己，TetGen 拒绝切 | 两种四面体网格并存：fTetWild 的细网格（上下唇分开）和规则格子（上下唇连成一块，和 Ziva 一样）；显示网格嵌在四面体里 | ADR-20、ADR-44，[05 踩坑记录](../05-febio-pits.md) |
| Ziva 的粘连在 FEBio 里没有同名的东西 | 硬绑定、弹簧、锚点三种做法；Ziva 的软约束换算成弹簧刚度 | [05](../05-ziva-to-febio.md) 第 3 节 |
| FEBio 的坑：重力方向和手册相反、个人配置文件影响结果、中文路径 | 写入时反号并用检查守住；一律 `-noconfig`；路径只用 ASCII | [05 踩坑记录](../05-febio-pits.md) |
| landmark 层：先物理还是先蒙皮 | 照实验室的场景和源码：先物理、后蒙皮，landmark 不进 FEBio | ADR-29 |
| 实验室的运动文件是 Python pickle，普通的读法会执行文件里的代码 | 只接受基本容器和数组的安全读取器，转换成我们的 JSON | T-34 |
| 训练时不跑物理 | 不经过 Maya 的训练接口 `final_shape`：静止形状 + landmark 位移 | ADR-30，T-31 |
| 研究员不想用命令行 | Blender 面板三步：打开资产、选运动、Run，结果在同一组物体上播放；从新开的 Blender 用鼠标走过四遍 | [16](../16-pipeline.md) 第 7 节，[06](../06-ui.md) |
| 结果要能复现 | 运行文件夹加溯源记录；四面体网格只生成一次、提交、校验哈希；1 线程逐位相同 | ADR-20、ADR-38 |
| 参照只能从还能运行的 Ziva 里取，许可总有到期的一天 | 许可有效期内上机一次：单文件采集工具在 Maya 里依次预检、抢救静态数据、试采、正式导出，不打开、不保存、不覆盖实验室文件；导出后从缓存逐顶点回读核对；带回的文件建清单，检查工具防止误提交（C6） | [E-11](../explanations/E-11.md)，[12](../12-lab-export-checklist.md) |

**图 3**：Blender 面板的三步截图。有（[15](../15-prototype.md) 第 2.2 节的走查截图）。

**材料**：[16](../16-pipeline.md)、[05 踩坑记录](../05-febio-pits.md)、[05](../05-ziva-to-febio.md)。

### 2.5 验证和结果 【结果】

**"交叉验证通过"指什么**：项目的规矩是和 Ziva 差多少**只作参照、不设合格线**（ADR-17）：两边的算法和网格不同，不可能逐点一样，硬定一个毫米数也没有依据。所以"通过"分成三层来写：

| 层次 | 怎样算通过 | 现状 |
|---|---|---|
| 1 实现没有错 | 除物理层以外的每一层（运动转换、landmark 层、训练接口）在各自容差内复现原系统，三项核对均有故意做错的对照组 | 已通过 |
| 2 物理结果合理 | 五项合理性检查通过；表面质量不比 Ziva 自己差（参照线，ADR-43） | 粗格子通过；细网格的四面体检查 (d) 不通过（T-42 加了体积比 [0.5, 2.0]，嘴角 7 个四面体越界，[E-25](../explanations/E-25.md)）；翻转面只报告 |
| 3 实验室能接着用 | 和 Ziva 的差别（mm）摆在研究员面前，研究员评审认为可以用于后续研究 | **评审还没做**（第 3 节） |

**图 4**：三层交叉验证的示意：哪几层逐位一致、差别落在哪一层。要画。

**按三层报告**：

1. **实现没有错**：
   - 运动转换：交给 FEBio 的下颌转角逐帧和 Ziva 记录的 `jaw01` 一致（验收线 0.01°）；
   - landmark 层：Ziva 的蒙皮前 + 权重 × 我们转换出的位移 = Ziva 的蒙皮后（验收线 0.01 mm），整张脸和只留嘴唇两次都过（T-34）；
   - 训练接口：复现实验室存下的 145 份训练结果，最坏差 0.000007 mm（ADR-42 的补充，T-31）；
   - 每项检查都有故意做错的对照组（列错一位、错开一帧等），证明检查能抓到错误。

   这一层通过以后，我们和 Ziva 的全部差别就只能来自被替换的物理层。

2. **物理结果合理**：粗格子通过适用的合理性检查，细网格的四面体检查 (d) 不通过，要如实写出原因和"影响尚未量化"（[E-25](../explanations/E-25.md)）；翻转面和短边和 Ziva 自己的数并排报告（Ziva 的最终形状自己也有 3–4 个翻转面，ADR-43）。

3. **和 Ziva 差多少**（只作参照）：实验室真实的中性到 AA，第 36 帧物理层对 Ziva 整张脸，粗格子平均 1.88 mm、最大 5.12 mm；细网格平均 2.21 mm、最大 7.64 mm（[01](../01-overview.md)，[13](../13-explanations.md) E-19，[15](../15-prototype.md)）。

**实验**：中性到 AA、张嘴 12°、甩头、重力下垂；细网格对粗格子；对 Ziva 两次运行（整张脸、只留嘴唇）。

**速度**：写明两边的机器和线程数；粗格子 47 帧总计 1.14 s（约 0.025 s/帧），细网格总计 26.53 s（约 0.577 s/帧）（[15](../15-prototype.md)，测时机器有别的任务，只作量级参考）。

**图表**：

| 图表 | 说明 | 现在有没有 |
|---|---|---|
| 图 5 | 中性到 AA 的正面截帧：粗格子、细网格、Ziva 整张脸 | 有（[15](../15-prototype.md) 的动图），要确认资产授权（第 3 节） |
| 图 6 | 逐帧差别曲线：物理层均值和最大值，对 Ziva 两次运行（最终形状与之重合） | 有（`figures/fig6_distances.svg`，数字来自 `data/preview/`） |
| 表 1 | Ziva 的设置和我们的设置，能对齐的和对不上的 | T-34 卡里的清单 |
| 表 2 | 每项验证：检查什么、验收线、实测结果、反例对照 | T-34 卡、[07](../07-validation.md) |
| 表 3 | 速度：两边的机器、线程数、每帧耗时 | E-19、ADR-44 |

**材料**：[07](../07-validation.md)、[13](../13-explanations.md) E-19、E-20，[15](../15-prototype.md)，T-34 卡。

### 2.6 讨论 【结果】

**实测中的发现**：

- 网格是否把嘴缝"焊住"，决定上唇会不会被下颌带走：上唇中部被带动，细网格基线（硬绑定）0.15 mm、细网格软约束对照 0.22 mm、粗格子 5.51 mm、Ziva 4.80 mm（ADR-44，[13](../13-explanations.md) E-20）。**图 7** 画这几个数（`figures/fig7_upper_lip.svg`）；
- 训练和回放是两条线：对于下唇接下颌的 76 个顶点，目标形状相对静止形状仅走 1.24 mm，Ziva 全脸回放的最终形状第 36 帧走 12.79 mm（ADR-42，[13](../13-explanations.md) E-13）；
- 第 14 帧的平均重力下垂比 Ziva 全脸参照小 2.4–5 倍（和只留嘴唇的 Ziva 运行比差距更大），候选原因是求解尺度和建模范围，**还没查清**（T-41），只能写进局限；
- **向整脸扩展的可行性**（C7）：四项能力在合成方块上逐项可行，组合后从 2 块放大到 8 块组织加皮肤（最多 9,814 个节点、41,472 个四面体），33 个算例整段算和存档后接着算逐帧一致；两个必须失败的对照如期失败。整脸的时间和内存只是推算（[E-22](../explanations/E-22.md)）。

**局限**：只有嘴唇一块组织（扩展能力见上面一条）；没有接触；下垂差距（T-41）；细网格嘴角的体积比越界（E-25，待实验室答复 Q11、取回 D12）；甩头的时间步收敛（T-33）；本构不同（Ziva 的 StVK 对我们的 neo-Hookean）。

**结果怎么表述**（照 [07 归档](../archive/prototype/07-v1-validation-history.md) 第 7 节，论文的主张不能越过这条线）：

| 能说 | 不能说 |
|---|---|
| 用开源的 FEBio 替代 Ziva 做物理计算，实验室的控制器照常工作 | 重现了 Ziva 的结果 |
| 和 Ziva 的差别是多少 mm（写明口径：哪一次 Ziva 运行、物理层还是最终形状、哪些帧、哪些顶点） | 生物力学上是准确的 |
| 除物理层以外的每一层都在严格验收容差内与原系统一致（有证据） | 比 Ziva 更准确 |

"经实验室研究员评审可用于后续研究"这一句，要等评审做过才能写（第 3 节）。

**材料**：ADR-44、[13](../13-explanations.md) E-13、E-20、E-21。

### 2.7 结论 【结果】

**写什么**：开源的 FEBio + Blender 能在实验室原本的用法下替代 Ziva + Maya；交叉验证的三层做到了哪一层。代码开放（受授权限制的部分除外，第 3 节）。下一步是地基阶段：多块组织、皮肤、逐帧接着算（[09](../09-roadmap-and-tasks.md)）。新架构已经定下并在实施：场景、建造、段、结果四处固定边界，从指定状态续算和分支，可在训练环境里直接调用的查询包（[architecture](../architecture/README.md)，ADR-46 到 ADR-54）；只作为后续工作提一句，不当结果写。

## 3. 写作前要定的事

### 3.1 投稿前要先解决的问题

有几条可能直接决定能不能投，要先和项目负责人、实验室商量。

| 问题 | 为什么关键 | 谁来定 |
|---|---|---|
| **实验室的论文还在审稿中** | 我们的工作建立在他们的控制器上，动机和背景都要引用它。投稿时间、作者署名、怎么引用，要和实验室商量；在那之前，论文里不能引用实验室论文的内容 | 项目负责人和实验室 |
| **资产可能是商业授权的模型**（11 的 Q6，还没答复） | 论文里的图和数据都来自这个头模。授权不允许的话，要么取得许可，要么换一个开放的头部模型重跑 | 实验室 |
| **和 Ziva 的对比能不能公开发表** | 要查 Ziva 的许可条款里有没有限制公开基准测试（还没查） | 项目负责人 |
| **实验室研究员的评审还没做** | 是交叉验证的第 3 层；没有它，"可用于研究"不能写 | 实验室 |
| **下垂差距还没查清**（T-41） | 是最大的一项已知差距，审稿人一定会问 | 我们 |
| **甩头的时间步还没收敛**（T-33） | 影响甩头实验能不能进论文 | 我们 |
| **只有嘴唇一块组织** | 审稿人很可能会问"整张脸呢"。地基阶段（ADR-45，多块组织、皮肤、逐帧接着算）做完以后，论文会扎实得多。在那之前，用 C7 的合成模型结果回应扩展性 | 项目负责人定顺序 |

### 3.2 要和项目负责人讨论的问题

1. 贡献点里 C1（开源实现）、C2（交叉验证）、C3（网格拓扑）作为主线，合适吗？
2. "交叉验证通过"按 2.5 节的三层来写，可以吗？第 3 层（研究员评审）要不要等做完再投？
3. 作者署名和投稿时间，怎么和实验室商量？
4. 资产授权（Q6）和 Ziva 对比能否发表，谁去确认？
5. 论文写原型机（单嘴唇）就投，还是等地基阶段、至少加上第二块组织以后再投？

## 4. 参考文献（候选）

按论文的章节分组，编号只在本文里用。**这是候选清单，不是定稿**：写作时再按目标期刊的格式整理，没用上的删掉，缺的补上。

标记：**✔** 表示已在网上核对过作者、出处（核对用的页面附在条目后）；**○** 表示按记忆列出，作者和题目应该没错，但卷期、页码还要在写作前核对。

### 4.1 背景：实验室的工作、Ziva 的来历和停售（2.1、2.2 节）

- [R1] **实验室的论文**（审稿中）。题目、作者、引用方式要等实验室同意后再定（第 3.1 节第 1 条）；在那之前不写进任何对外的稿子。
- [R2] ✔ Unity. *An update about Ziva*. 2024-04-02（宣布停止销售和支持 Ziva 系列产品）. [unity.com/blog/news/update-about-ziva](https://unity.com/blog/news/update-about-ziva)
- [R37] ✔ Ziva Dynamics 被 Unity 收购的报道，2022-01（同时提到公司 2015 年在温哥华成立、Ziva VFX 2017 年公开发布）. [BetaKit](https://betakit.com/ziva-dynamics-acquired-by-silicon-valleys-unity-technologies/)、[CG Channel](https://www.cgchannel.com/?p=133365)。写作时优先引 Unity 或 Ziva 的官方公告
- [R38] ○ Ziva VFX 的产品文档（厂商文档，没有公开论文）。能不能引、怎么引，见第 3.1 节第 3 条
- [R39] ○ Sin F. S., Schroeder D., Barbič J. Vega: Non-linear FEM deformable object simulator. *Computer Graphics Forum* 32(1), 2013, 36–48.（Ziva 的联合创始人之一的开源有限元库，适合在介绍 Ziva 的技术背景和开源替代时引用）

### 4.2 基于解剖的面部仿真（2.2 节相关工作）

- [R3] ○ Lee Y., Terzopoulos D., Waters K. Realistic modeling for facial animation. *SIGGRAPH 1995*, 55–62.
- [R4] ○ Sifakis E., Neverov I., Fedkiw R. Automatic determination of facial muscle activations from sparse motion capture marker data. *ACM Transactions on Graphics* 24(3), 2005, 417–425.
- [R5] ○ Teran J., Sifakis E., Irving G., Fedkiw R. Robust quasistatic finite elements and flesh simulation. *SCA 2005*, 181–190.
- [R6] ✔ Cong M., Bao M., E J. L., Bhat K. S., Fedkiw R. Fully automatic generation of anatomical face simulation models. *SCA 2015*, 175–183. doi:10.1145/2786784.2786786（[researchr](https://researchr.org/publication/CongBEBF15/bibtex)）
- [R7] ○ Ichim A.-E., Kadleček P., Kavan L., Pauly M. Phace: Physics-based face modeling and animation. *ACM Transactions on Graphics* 36(4), 2017.
- [R8] ○ Bao M., Cong M., Grabli S., Fedkiw R. High-quality face capture using anatomical muscles. *CVPR 2019*, 10802–10811.
- [R9] ✔ Yang L., Zoss G., Chandran P., Gotardo P., Gross M., Solenthaler B., Sifakis E., Bradley D. An implicit physical face model driven by expression and style. *SIGGRAPH Asia 2023*. doi:10.1145/3610548.3618156（[arXiv:2401.15414](https://arxiv.org/abs/2401.15414v1)）
- [R10] ○ Park H., Grama Srinivasan S., Cong M., Kim D., Kim B., Swartz J., Museth K., Sifakis E. Near-realtime facial animation by deep 3D simulation super-resolution. *ACM Transactions on Graphics* 43(4), 2024.
- [R11] ○ Kim T., Eberle D. Dynamic deformables: Implementation and production practicalities. *SIGGRAPH 2020 Courses*.（生产环境里的软组织仿真，可用来说明 Ziva 这一类工具的做法）

### 4.3 生物力学的有限元平台和面部、口腔模型（2.2 节）

- [R12] ○ Maas S. A., Ellis B. J., Ateshian G. A., Weiss J. A. FEBio: Finite elements for biomechanics. *Journal of Biomechanical Engineering* 134(1), 2012, 011005.
- [R13] ✔ Maas S. A., Ateshian G. A., Weiss J. A. FEBio: History and advances. *Annual Review of Biomedical Engineering* 19, 2017, 279–299. doi:10.1146/annurev-bioeng-071516-044738（[PMC6141040](https://pmc.ncbi.nlm.nih.gov/articles/PMC6141040)）
- [R14] ○ Lloyd J. E., Stavness I., Fels S. ArtiSynth: A fast interactive biomechanical modeling toolkit combining multibody and finite element simulation. In Payan Y. (ed.), *Soft Tissue Biomechanical Modeling for Computer Assisted Surgery*, Springer, 2012, 355–394.
- [R15] ○ Faure F., Duriez C., Delingette H., et al. SOFA: A multi-model framework for interactive physical simulation. 同上书, 2012, 283–321.
- [R16] ✔ Stavness I., Lloyd J. E., Payan Y., Fels S. Coupled hard–soft tissue simulation with contact and constraints applied to jaw–tongue–hyoid dynamics. *International Journal for Numerical Methods in Biomedical Engineering* 27(3), 2011, 367–390. doi:10.1002/cnm.1423（[HAL](https://hal.archives-ouvertes.fr/hal-00599050)）
- [R17] ✔ Barbarino G. G., Jabareen M., Trzewik J., Nkengne A., Stamatas G., Mazza E. Development and validation of a three-dimensional finite element model of the face. *Journal of Biomechanical Engineering* 131(4), 2009. doi:10.1115/1.3049857（[sciencegate](https://next.sciencegate.app/document/10.1115/1.3049857)；作者列表的后三位按记忆补，写作前再核对）

### 4.4 四面体网格、规则格子、嵌入（2.4 节，C3）

- [R18] ○ Si H. TetGen, a Delaunay-based quality tetrahedral mesh generator. *ACM Transactions on Mathematical Software* 41(2), 2015, Article 11.（FEBio Studio 用它，遇到自相交的嘴唇网格会停下，[05 踩坑记录](../05-febio-pits.md)）
- [R19] ○ Hu Y., Zhou Q., Gao X., Jacobson A., Zorin D., Panozzo D. Tetrahedral meshing in the wild. *ACM Transactions on Graphics* 37(4), 2018.
- [R20] ○ Hu Y., Schneider T., Wang B., Zorin D., Panozzo D. Fast tetrahedral meshing in the wild. *ACM Transactions on Graphics* 39(4), 2020.（fTetWild，细网格用它，ADR-20）
- [R21] ○ Molino N., Bridson R., Teran J., Fedkiw R. A crystalline, red green strategy for meshing highly deformable objects with tetrahedra. *12th International Meshing Roundtable*, 2003, 103–114.
- [R22] ○ Labelle F., Shewchuk J. R. Isosurface stuffing: Fast tetrahedral meshes with good dihedral angles. *ACM Transactions on Graphics* 26(3), 2007.
- [R23] ○ Kuhn H. W. Some combinatorial lemmas in topology. *IBM Journal of Research and Development* 4(5), 1960, 518–524.（每个立方格切成 6 个四面体的切法，粗格子用它）
- [R24] ✔ Nesme M., Kry P. G., Jeřábková L., Faure F. Preserving topology and elasticity for embedded deformable models. *ACM Transactions on Graphics* 28(3), 2009（SIGGRAPH 2009）. doi:10.1145/1531326.1531358（[项目页](https://www.cs.mcgill.ca/~cg/projects/composite)）。**和 C3 最相关**：粗的嵌入网格会把"靠得很近但力学上分开"的部分连在一起，这正是上下唇在粗格子里被焊住的现象

### 4.5 蒙皮控制层（2.3、2.4 节）

- [R25] ○ Magnenat-Thalmann N., Laperrière R., Thalmann D. Joint-dependent local deformations for hand animation and object grasping. *Graphics Interface 1988*, 26–33.（线性蒙皮）
- [R26] ○ Lewis J. P., Cordner M., Fong N. Pose space deformation: A unified approach to shape interpolation and skeleton-driven deformation. *SIGGRAPH 2000*, 165–172.
- [R27] ○ Lewis J. P., Anjyo K., Rhee T., Zhang M., Pighin F., Deng Z. Practice and theory of blendshape facial models. *Eurographics 2014 State of the Art Reports*.

### 4.6 材料模型（2.4、2.6 节：neo-Hookean 对 StVK）

- [R28] ○ Bonet J., Wood R. D. *Nonlinear Continuum Mechanics for Finite Element Analysis*. 2nd ed., Cambridge University Press, 2008.

### 4.7 验证、确认和报告规范（2.5 节，C2）

- [R29] ○ Anderson A. E., Ellis B. J., Weiss J. A. Verification, validation and sensitivity studies in computational biomechanics. *Computer Methods in Biomechanics and Biomedical Engineering* 10(3), 2007, 171–184.
- [R30] ✔ Henninger H. B., Reese S. P., Anderson A. E., Weiss J. A. Validation of computational models in biomechanics. *Proceedings of the IMechE, Part H: Journal of Engineering in Medicine* 224(7), 2010, 801–812.（[PMC2941217](https://pmc.ncbi.nlm.nih.gov/articles/PMC2941217)）
- [R31] ✔ Erdemir A., Guess T. M., Halloran J., Tadepalli S. C., Morrison T. M. Considerations for reporting finite element analysis studies in biomechanics. *Journal of Biomechanics* 45(4), 2012, 625–633. doi:10.1016/j.jbiomech.2011.11.038（[PMC3278509](https://pmc.ncbi.nlm.nih.gov/articles/PMC3278509)）。论文的实现和附录可以按它的报告条目逐项写
- [R32] ○ ASME V&V 40-2018. *Assessing Credibility of Computational Modeling through Verification and Validation: Application to Medical Devices*. ASME, 2018.（是否引用要看投稿方向；我们不做医疗器械，只借它"可信度要和用途相称"的思路）

### 4.8 可复现性（2.4 节，C5）

- [R33] ○ Peng R. D. Reproducible research in computational science. *Science* 334(6060), 2011, 1226–1227.

### 4.9 软件（按各自要求的方式引用）

- [R34] FEBio 4 和 FEBio Studio：按官网要求引用 R12、R13，并写明版本（本项目用 4.13）。
- [R35] Blender：按官方建议的软件引用方式，写明版本（本项目用 5.2）。
- [R36] fTetWild 的 Python 包 `pytetwild`：引用 R20，并写明包的版本（本项目用 0.2.x，ADR-20）。

### 4.10 还要找的

- 软件或流程里"替换求解器后怎么证明结果对"的先例：比如游戏、影视流程里换物理引擎的报告，或者"差分测试"一类方法。现在手上没有，C2 的相关工作要靠它撑；
- 嘴唇或口周区域的生物力学模型（比如 ArtiSynth 的面部和口腔模型）；
- 介绍 Ziva 来历的一手资料（官方公告、技术说明），代替第 4.1 节里的新闻报道。
