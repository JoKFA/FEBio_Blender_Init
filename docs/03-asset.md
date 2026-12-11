# 03 资产说明

给谁看：处理实验室场景、运动或物理导入的开发者。
读完能知道：实验室的两族全脸 Maya/Ziva 场景结构（41 组织/2 皮肤/10 骨/140 粘连边）、原型嘴唇网格基线、运动传递与 `.pkl` 轨迹格式、单位与坐标轴规则，以及 2026-11-12 实测的 Ziva 参数。
实验室控制器只读源码笔记独立在 **[03-lab-source.md](03-lab-source.md)**；物理映射见 [05](05-ziva-to-febio.md)；取数清单见 [12](12-lab-export-checklist.md)。

> 标注约定：**测试** = `tests/test_lab_facts.py` 自动断言；**实测** = 2026-11-12 Ziva 机数据（[E-11](explanations/E-11.md)）；**读源码** = 只读实验室仓库提交 `506cd69`（未运行）；🔍 = 推断未实测。本机统计脚本位置见 [E-23](archive/explanations/E-23.md)。

---

## 1. 全脸场景家族与粘连拓扑（地基主线依据）

### 1.1 两族场景对比（2026-11-12 取回）

- **带皮肤场景**：演示时打开的场景，我方全部 Ziva 参考结果都在它上面算出；其文件名未出现在实验室源码中。
- **不带皮肤场景**（`g10-10 rest pose 1200 landmarks v9.mb`）：训练驱动脚本与自动化流水线写死它；145 份训练结果未记场景名，最可能出自此族（🔍 推断）。

| 项目 | 带皮肤演示场景（2026-08-26） | 不带皮肤训练场景（2025-06-14） |
|---|---:|---:|
| 软组织 `zTissue` / `zTet` | **41**（表面共 `117,302` 顶点，每块 `254–13,448`） | **26** |
| 布料皮肤 `zCloth` | **2**（`47,142` 与 `15,905` 顶点，边长中位 `1.6 / 2.6 mm`；Ziva 实际求解的规模估算见 [E-22](explanations/E-22.md)） | **0** |
| 骨头 `zBone` | **10**（仅 `3` 块参与粘连；共 `193,257` 顶点） | **4** |
| 粘连 `zAttachment` | **140** | **60** |
| 纤维 `zFiber` / 材料 `zMaterial` | **18** / **43** | **18** / **26** |
| Ziva 节点种类（手册共 23 种，由 `requires -nodeType` 读出） | **11 种**（含 `zSolverTransform`，无 `zLineOfAction` 等 12 种；测试 `test_the_lab_scenes_use_these_ziva_node_types`） | **10 种**（少 `zCloth`） |
| 现有静态数据 | 属性、权重表、54 份 `zGeo` 网格（`zBuilder` 导出失败） | 仅 `.mb`（完整静态导出待 [D20](11-risks-and-questions.md)） |

- **非中性起点场景（`*_as_rest_pose.mb`，读源码 `run_pipeline_update.py` 第 633 到 676 行与 `d2-adhoc-for-b99-part2-generate-mb-use-V3.py`）**：不是另一套静止几何。脚本打开中性场景，仅在第 0 与第 14 帧给下颌和 landmark 关节打关键帧摆到目标姿态即存盘，无烘焙几何或 Ziva 修改；训练打开后仍走第 0–14 帧。
- **脚本与读回规律（读源码）**：
  - 训练驱动（`example_train/j77_V3_estimate_r_limit_newest.py` 第 44 行）与自动化流水线（`automation/run_pipeline_update.py` 第 520 行）写死不带皮肤族；甩头/按压脚本（`automation/passive_dynamics_*.py`）读布料皮肤顶点（🔍 推断跑在带皮肤族）。
  - 钢琴界面（`h99-UI-mayascipt-V1.py` 第 1433 到 1665 行）作用在当前已开场景，按键期间不读仿真网格决定后续帧，不修改 Ziva 节点与属性；非中性时从上段末帧续算，中性时清关键帧重走第 0–14 帧（旧变体 `…_comsciV1.py` 才在沉降时降子步）。
  - 训练每步读 5 网格（嘴唇、下颌、左右眼、额肌）且不推进时间；分析脚本只读世界顶点坐标，不向 Ziva 查力/能量/速度。

### 1.2 140 条粘连边的真实结构（带皮肤场景，测试 `test_ziva_rig_structure` + 实测）

- **四类分布与连通性**：组织→骨头 `42`、组织→组织 `36`、皮肤→骨头 `22`、皮肤→组织 `40`（无骨头作源、无自连，测试）；53 物体中 46 个连成一片，7 块骨头无粘连，3 块组织仅间接连骨。另有 1 个标为骨头的 `zGeo`（42 顶点）无对应 `zBone` 且无粘连。
- **公共属性（26 个属性无距离/静止长度字段，测试）**：140 条全为软约束、刚度 `1×10⁸ N/m³`、阻尼 `0.01`、`attachmentMode = fixed`、`correspondence = worldSpace`、`maintainOffset = true`、`envelope = 1.0`。
- **多边与重叠**：140 条边落在 99 对有向网格上，12 对挂多边（共 53 条，最多 11 条）；其中 **`8` 对**参与顶点重叠（6 对源为外层皮肤，重叠 `11–233` 个顶点全带渐变权重，同顶点最多同时在 3 条边；2 对权重全为 `1`，分别 `1,960` 与 `3` 顶点）。
- **渐变权重与稀疏默认**：小于 `1` 的渐变权重**全以皮肤为源**，共 **`49` 条**（皮肤→骨 `19`、皮肤→组织 `30`）；组织作源只有 `0` 和 `1`（测试）。权重表稀疏存储，未列元素默认 `1.0`（上唇 74 点有直接证据，其余同家族推断，第二家族待 [D20](11-risks-and-questions.md)；21 张只列 0，23 张空表）。
- **现存权重表边界**：每条边现只有一张权重表（58 张按索引排除目标侧，余下 82 张按源侧解释，其中 76 张距离更小、6 张组织→组织距离证据反向 🔍）；**目标侧选区图与逐顶点 envelope 图未导出**（待 [D19](11-risks-and-questions.md)）。
- **绝大多数隔着明显间距**（按指定目标全表面最近点估算，非精确目标选区；`29%` 参与顶点离同源另一粘连目标更近，**绝不能按最近物体猜目标**）：

| 粘连类型 | 条数 | 静止间距（mm）：中位 / 90 分位 / 99 分位 / 最大 | 单边中位 > 1 mm |
|---|---:|---|---:|
| 组织 → 骨头 | 42 | 3.9 / 13.6 / 24.4 / 30.4 | 40 |
| 组织 → 组织 | 36 | 3.2 / 12.3 / 35.9 / 60.7 | 33 |
| 皮肤 → 骨头 | 22 | 0.0 / 28.4 / 70.8 / 170.2 | 20 |
| 皮肤 → 组织 | 40 | 8.1 / 16.6 / 27.6 / 34.7 | 40 |

- **嘴周真实局部切片（[T-50](tasks/T-50.md)）**：嘴唇（`10,240` 点，`tetSize ≈ 25.4 mm`）共连 19 条边（颅骨 1、下颌 1、两侧口角 node 各 1、嘴周 6 肌各 1、皮肤 9）。取嘴唇 + 嘴周 6 肌 + 2 口角 + 2 后续连骨组织 + 颅骨/下颌 = **11 组织、2 骨、22 边、约 3,800 参与顶点**（规则格子包围盒上限约 600 节点）。

### 1.3 每类节点属性与 Ziva 2.2 手册要点

- **材料与本构（带皮肤场景，测试）**：43 个 `zMaterial`（41 组织 + 2 皮肤）公共参数全相同（`12 kPa / 0.4 / 1060 / 体积保持 0`），皮肤另含拉伸刚度 `5.0`、弯曲刚度 `1.0`、面密度 `0.1`；41 组织本构为 `StVK` + `compressionResistance = 20000`，皮肤为 `BaraffWitkinZiva`。
- **四面体与嵌入**：每组织一个 `tetSize`（39 个不同值，`3.3–51.8` 场景单位），加密图全 0、内部填满；一个 `zEmbedder` 嵌全部 43 软物体。
- **纤维**：18 个（嘴唇上无），静态激活全 0，2 个接非 Ziva 上游（全程有效激活待查），无端点图，方向未取到。
- **Ziva 2.2 离线手册要点**（`nodes/zAttachment.html`、`nodes/zMaterial.html`、`nodes/zTissue.html`、`topics.html`、`tutorial.html`、`release_notes.html`、`cache.html`、`limitations_and_workarounds.html`）：`maintainOffset` 默认开，但手册**未说明**可变形目标上偏移随动规律、未说明非 `Anisotropic` 本构下零激活纤维的被动作用、未给 `stiffnessExp` 精确公式；`attachmentMode` 含 `none`/`fixed`/`sliding`；`isHard` 已弃用；权重画在三角表面由求解器传至四面体；从缓存中间续算时粘连阻尼表现不对。

---

## 2. 原型基线资产：代理 `.mb` 与五网格导出

早期代理场景有两个 `.mb` 文件（均存 `assets/`，绝不提交）：
- 完整版 `v36 dev_proxy_jaw_oor V3 more aggressive delete done.mb`（大小 `314 MB`，保存时间 `2026-07-09`，Maya 2023 / Ziva 2.2.0-hotfix2，场景单位厘米 `cm`、时间 `30 帧/秒`，14,368 节点，21,716 连接，41 个 Ziva 未解析块，保留全部 Ziva 节点与权重，但 34 块组织原始网格已删）；
- 非 Ziva 版 `w64 from v36 proxy delete done non ziva.mb`（`294 MB`，14,000 节点，删光 Ziva 节点，0 个没认出的数据块，保留五网格、`skinCluster7` 与 `1,214` 个关节，用于本机普通 Maya 导出）。

五网格自带共同场景变换：**放大 `2.54` 倍**、绕 X 轴转 `-90°`、绕 Z 轴转 `180°`、下移约 `75.4`（变换前物体坐标如下颌 `77.5 / 61.4 / 57.7`）。
**五网格静止形状（`ShapeOrig`）导出实测**（`data/lab_export/`，`tools/check_lab_export.py` 锁定封闭性与顶点数）：

| 物体 | Maya 网格 | 物理角色 | 顶点数 | 面数 | 场景坐标尺寸（x/y/z） | 导出尺寸 mm（Blender x/y/z） | 块数 |
|---|---|---|---:|---:|---|---|---:|
| 嘴唇（OOR） | `middleres_OrbicularisOris` | `zTissue1`（`tetSz 26.37`） | 10,240 | 20,480 三角 | 92.3 / 75.2 / 45.8 | 88.8 / 44.1 / 72.3 | 1（封闭环，有自穿插） |
| 下颌 | `middleres_Jaw` | `zBone1`（`jaw01` 带动） | 7,426 | 14,848 三角 | 196.8 / 146.5 / **155.9**（精确 `155.92`） | 189.3 / **150.0** / 141.0 | 1（封闭） |
| 颅骨 | `middleres_skull` | `zBone2` | 28,414 | 28,416 四边 | 225.2 / 252.7 / 311.0 | 216.6 / 299.1 / 243.1 | 1（封闭） |
| 上牙 | `middleres_TeethUp` | `zBone3`（只用于显示，无碰撞无粘连） | 24,608 | 24,576 四边 | 86.8 / 30.5 / 78.5 | 83.5 / 75.5 / 29.3 | 16（封闭） |
| 下牙 | `middleres_TeethDown` | `zBone4`（随下颌显示） | 24,608 | 24,576 四边 | 80.2 / 23.4 / 70.1 | 77.1 / 67.4 / 22.5 | 16（封闭） |

- **嘴唇四组源粘连（共 `807` 顶点、占 `7.9%`：存下非零 `733` + 默认值 `74`，互不重叠，权重全 `1.0`）**：
  - 上唇→颅骨 `zAttachment1`（74 点，按稀疏默认 1.0；重心 `y = -70.56`，距颅骨中位 `3.28` / 最大 `7.93`，距下颌中位 `29.60` / 最大 `33.83`）；
  - 下唇→下颌 `zAttachment2`（76 点，显式 1.0；重心 `y = -104.59`，距下颌中位 `3.28` / 最大 `7.74`，距颅骨中位 `29.10` / 最大 `33.79`；着色截图 `data/preview/lip_attachments.png`）；
  - 左/右嘴角→口角 node `zAttachment9/10`（348 / 309 点）；口角 node（`zTissue4/5`，各 254 点，皮肤边叫 `zAttachment115_left_node`、`zAttachment121_right_node`）经 `zTissue2/3`（各 1,364 点，挂颅骨 350/394、下颌 512/561）间接连骨。
  - 另粘在嘴唇表面上的：周围 6 块肌肉（每块 `32–52` 点）与皮肤 9 条边（每条 `36–516` 点，合计 `2,185` 皮肤顶点）。
- **复现命令**（不需 Maya，生成不进 git 的 ~40 MB 清单）：
  `uv run python tools/mb_inventory.py "assets/v36 ..." data/asset_inventory.json`；
  `uv run python tools/asset_report.py data/asset_inventory.json`；
  嘴唇四组核对：`uv run python tools/lip_attachments.py --inventory data/asset_inventory.json` 与 `uv run python -m pytest tests/test_lip_attachments.py`。

---

## 3. 运动传递链与运动文件格式（`.pkl`）

```text
① jaw01 转动（经 skinCluster1 带下颌、skinCluster2 带下牙） ─▶ ② 骨头刚体运动 ─▶ ③ Ziva 物理求解（输入 ShapeOrig）
   ─▶ ③' zEmbedder1 → polyTriangulate1（每帧拓扑可变、顶点序不变）
   ─▶ ④ landmark 蒙皮叠加（嘴唇 300 个 oor_NN 挂 joint_oor 经 skinCluster7；两眼各 300、额肌 300；嘴唇共四个 skinCluster）
   ─▶ ⑤ 最终回放形状（训练读静止+④，不含③） ─▶ ⑥ wrap6/7 曲线 → skinCluster13 皮肤显示面
```

- **实测验证**：蒙皮前 + `权重 × landmark 平移` 还原蒙皮后，47 帧 10,240 顶点最大误差 **`0.000016 mm`**（[E-11](explanations/E-11.md)）。
- **`.mb` 动画曲线**：12,134 条曲线均不随时间变化（12,120 条仅第 0/14 帧关键帧），故 `.mb` 不含运动。
- **运动文件 `combined_checkpoints.pkl`**（在仓库外，由训练日志 `final_epoch_action_list*.pkl` 累加并均匀取检查点（`UI:3023-3134`），另伴 `overlap_metadata.pkl`；过渡表 167 条 → 97 条有文件（84 个目录，数法见 3.1 节）→ **84 个文件 / 82 份不同**，全可读通）：
  - 每步 1 个 **`3,603`** 维向量：嘴唇 300 landmark 平移（900）+ `jaw01` 欧拉角（3，度；钢琴只用俯仰）+ 左眼 900 + 右眼 900 + 额肌 900（格式由源码确定：`UI:1453-1459`、`UI:1404-1426`、`UI:1522`，缩写见 [03 实验室源码](03-lab-source.md) 第 13.1 节）。
  - 值为相对**本段参考**的累计偏移（不含起点姿态；仅从中性出发时参考 = 静止）；第 `i` 项对应 `start_frame_offset + 1 + i` 帧（首段从第 15 帧起）。
  - 步长有 3/10/22/25/36/43/46 步；中性到 AA 为 22 步、下颌 `−5.16°`、landmark 最大移 `12.1 mm`（已转存 `data/lab_export/trajectories/neutral_to_AA.json`）；46 份动下颌（最大 `0.37°–6.65°`），12 份只动眼或额头。

### 3.1 过渡表：哪个运动文件是哪两个姿态之间的过渡

实验室自己的表是控制器仓库的 `automation/deformation_path_db.json`：`{"deformation_paths": {过渡名: 路径字符串}, "state_map": {昵称: 姿态名}}`，值都是字符串（读写见实验室源码 `automation/run_pipeline_update.py` 的 `load_deformation_db`、`save_deformation_db`，钢琴界面的 `load_database`）。`convert-motion --transitions` 读的就是这个形状（[ADR-66](decisions/ADR-66.md)）。下面的 `exists`、`files` 是我们的探针取回时加的。

以下数字是 **2026-12-01 从 Ziva 机器取回的那份表（`probes/inventory.json` 的 `transitions` 一节）数出来的**，文件在仓库外。除第 2 点最后一句外没有测试固定，要核对就照每条写的数法重数一遍。

1. **表里有什么**：
   - `deformation_paths` 是一张表，键是实验室起的过渡名（`<起> to <止>` 或 `<起>_to_<止>`），值里的 `path` 指向存运动文件的“作业/运行”两级目录，`exists` 说那个目录在实验室机器上是否还在，`files` 列目录里的文件。
   - `state_map` 是一张昵称表：键是小写短名（`neutral`、`rest`、`smile`、`aa`、`open_mouth` 等），值的 `path` 是姿态名（如 `dataV22_AU0_neutral`、`dataV22_AU12`）。它不含姿态数据，每项 `exists` 都是 False、`files` 都是空。
2. **数量**（数法：目录 = `path` 最后两级；“有运动文件” = 该条的 `files` 里有 `combined_checkpoints.pkl`）：
   - 167 条，指向 152 个不同目录；其中 6 条 `exists` 为 False，都没有运动文件。
   - 97 条有运动文件，指向 84 个目录；取回的运动文件正好是这 84 个，没有一个取回的文件不在表里，也没有一个有文件的目录没取回。其余 70 条（68 个目录）只登记了过渡，没有运动文件。
   - 固定在 `tests/test_lab_facts.py::test_the_names_of_one_motion_file_agree_on_where_it_starts_and_every_fetched_file_is_listed` 的只有两件事：取回的文件都在表里；同一个文件的各个名字对起点的说法一致（因为转换入口按名字判断是否从中性出发，只要有一个名字说不是就拒绝，见 [T-42](tasks/T-42.md) 的转换测试 `tests/test_t42_convert_motion.py`）。
3. **别名**：同一个目录常被几个名字登记，写法不同、说的是同一个过渡。
   - 7 个目录有多个名字：5 个是别名（4、4、4、4、2 个名字），另外 2 个不是别名（见第 5 点）。
   - 例子：`AU2L to dataV22_AU0_neutral`、`AU2L_to_Neutral`、`AU2L_to_dataV22_AU0_neutral`、`dataV22_AU2L to dataV22_AU0_neutral` 指同一个文件。由此 `AU2L` 就是 `dataV22_AU2L`，`Neutral` 就是 `dataV22_AU0_neutral`；`dataV22_` 前缀可有可无，大小写也不统一。
   - 四个别名组里起点互相一致；`Neutral_to_dataV22_AU12L` 和 `dataV22_AU0_neutral to AU12` 这一组，终点说法不同（`AU12L` 对 `AU12`），不知道哪个对。
4. **两种分隔符**：154 条用 ` to `，13 条用 `_to_`，没有同时用两种的。13 条 `_to_` 的全都有取回的运动文件。
5. **名字不是别名而是两段**：两个不存在（`exists` 为 False）的目录各被两个相连的过渡命名：`dataV22_AU0_neutral to dataV22_AU1` 和 `dataV22_AU1 to dataV22_AU2`；`dataV22_AU0_neutral to dataV22_AU6` 和 `dataV22_AU6 to dataV22_AU12`。同一目录的名字起点不同，所以按名字判断起点会前后矛盾；这两个目录没有取回文件。
6. **姿态**（数法：去掉 `dataV22_` 前缀，`Neutral` 与 `AU0_neutral` 算中性，以名字里的起、止统计）：
   - 共 24 个名字：17 个主要姿态（中性；AU1、2、4、6、7、12、22、25；音素 AA、EH、IY、N、T、UW、V、Y），加 `AU2L`、`AU2R`、`AU12L`（只作终点），以及下面第 7 点的 4 个怪名。
   - 16 个非中性主要姿态，每个作起点和作终点基本都是 8 条（AU22 为 9 和 9，V 为 9 和 8，AU25 为 8 和 7）：对 16 个可能的对手大约一半，**不是每对姿态之间都有运动**。
   - 起点是中性的 29 条、终点是中性的 25 条；只数用 ` to ` 的，是 23 和 19。
7. **怪名**（只出现在终点）：`dataV22_phoneme_AA [overlap40]`、`dataV22_phoneme_V [overlap40]`（带后缀）、`dataV22_AU`（像是被截断）、`dataV22_AU6_12_25`（像是几个姿态的组合）。它们是什么意思没有问过实验室。
8. **`state_map`**：48 个昵称，指向 20 个姿态名（数法：值的 `path` 去重）。`au2l` 和 `au2r` 指向不带前缀的 `AU2L`、`AU2R`，其余都带 `dataV22_`。

用到这些数字的卡：转换全部运动见 [T-10](tasks/T-10.md)。

---

## 4. 单位、坐标轴与三种长度尺度

**固定导入顺序**（[ADR-16](decisions/ADR-16.md)、[ADR-18](decisions/ADR-18.md)）：
1. **套用物体世界变换**（已由 `tools/maya_export.py` 完成，导出的 OBJ 即为场景坐标，导入时核对 `obj_coordinates == "scene"` 绝不再套 `world_matrix`；各物体缩放不同：解剖 `2.54`、皮肤约 `1.185`、手约 `6.28`）。
2. **几何单位换算**：`units.mm_per_scene_unit = 0.962`（1 场景单位 = `0.962 mm`，与论文下颌 `155.92 → 150.0 mm` 及控制器 `9.62×10⁻⁴ m/单位` 一致；按此换算颅骨宽约 `217 mm`、前后约 `299 mm`，约为真人 `140–150 mm` 的 1.5 倍）。
3. **转坐标轴**：Maya（Y 上、脸朝 −Z）→ Blender/核心（Z 上、脸朝 +Y）：`(x, y, z) → (x, -z, y)`（纯旋转非镜像）。`jaw01` 场景坐标 `(0, -56.81, 126.52)` 换算为枢轴 `(0.00, -121.71, -54.65) mm`、转轴 `(1, 0, 0)`。

**三种互不相同的尺度**：① 几何换算 `0.962 mm/单位`；② 我方物理长度尺度 `k = 0.67`（真人大小，[ADR-31](decisions/ADR-31.md)）；③ Ziva 求解器缩放三轴 `100`（🔍 推断 100 单位 ≈ 1 m，待 [D18](11-risks-and-questions.md) 校准）。

---

## 5. Ziva 实测参数（2026-11-12）与保密边界

- **Ziva 实测汇总**：43 材料（`43 = 41 + 2`）全为 `12 kPa / 0.4 / 1060 / 体积保持 0`；140 粘连全软、`1×10⁸ N/m³`（`0.1 N/mm³`）、阻尼 `0.01`；求解器 `1` 子步/帧（源码注释写全质量 `2`、实测 `1`；整脸 AA 子步 2 对 1 差 `0.165 / 0.075 mm`）、牛顿最多 `5` 次、`30 帧/秒`、积分器 `BackwardEuler`、线性求解 `Direct`、刚度阻尼 `0.001`、质量阻尼 `0`、重力 `−9.8`（单位未核实 🔍）、碰撞检测关且所有软组织碰撞开关为 `0`（简写属性 `inT=3`、`newt=1`、`unL=319` 以实测为准）。
- **资产使用规则**：原始 `.mb` 只存 `assets/` 绝不提交；`data/lab_export/`、`data/preview/`、`data/tetmesh/` 仅进私有仓库不外传（[ADR-19](decisions/ADR-19.md)）；审稿论文与渲染网格不对外公开。
