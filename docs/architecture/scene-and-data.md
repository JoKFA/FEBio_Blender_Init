# 场景版本与数据

> [系统架构总览](README.md) · [场景库命令与示例](store-and-results-interface.md) · [会话与结果](sessions-and-results.md)

## 1. 场景、建造与运动数据

固定模型与一段运动分开。每种 ASRP 文件只用一个整数标识读取格式（如 `asrp-scene/2` 的 `2`）。生成器版本只记来源，内容摘要用于身份和校验。格式更改后重新导入、重新运行，外部契约按 [ADR-62](../decisions/ADR-62.md) 登记。

| 数据 | 读取者看到什么 |
|---|---|
| 静态导出包 | 原始对象、关系、属性、单位、有序网格与权重索引域，附文件摘要及缺项。未知厂商属性留在只读原包 |
| 场景版本 | 静止参考面、物体、材料、物理尺度、粘连、驱动与显示绑定声明。导入时生成对象 ID，保存来源对象到 ID 的对照。改名保持 ID，独立导入的同名同形对象各有身份。驱动另带运动通道键 `channel`，运动文件按它对驱动（[ADR-63](../decisions/ADR-63.md)） |
| 建造 | 不可变的有效配置、计算网格、逐点对应、绑定、通道、有效参数及求解器映射。读者能找到实际数组并核摘要 |
| 运动段与结果 | 状态记录保存该段输入、有效设置与实际采样。结果清单和原序数组按 [会话与结果](sessions-and-results.md) 读取 |

给定场景版本和边 ID，可在该版内唯一定位来源和处理。每条边和参数记录 `source`、`handling`。采用的有序参考面、权重和选定四面体网格存入库中。`[地基]` 软组织的网格在发布场景版本时生成一次（导入时自动，按表面判材料的格子；分不分开开口按组织开关，默认焊接；[ADR-64](../decisions/ADR-64.md)，[T-57](../tasks/T-57.md) 起），写进对象的 `preferred_tet`；建造和之后只按摘要读。格边来自 Ziva zTet 的 `tetSize`（× `0.962` 记为 `tet_size_mm`）；开关是对象字段 `split_openings`（布尔，只用于组织）。生成的网格是 `asrp-tetmesh/2`：网格、按原面点序的显示顶点归属（单元和重心坐标）、尖端单元、参数和源表面摘要，不含对象 ID 和时间，同一输入在任何库里字节相同。旧的 `asrp-tetmesh/1` 照常可读。`[地基]` 组织材料的本构可选 `neo-Hookean`（默认）或 `StVK`，导入 Ziva 的 `StVK` 时写 `neo-Hookean`、处理标 `asrp_setting`、来源指向原值（[ADR-65](../decisions/ADR-65.md)，[T-50](../tasks/T-50.md) 起；现在导入照抄 `StVK`，建造报 `unsupported`）。摘要读取可独立校验全部 blob。原始数组留在来源目录，查边使用该目录的当前位置并核对摘要。权重表未列的元素取表的默认值，一行都没列的空表也一样：空表记为 `empty_sparse`，按默认值整面填充入库（静态包默认值取导出器读到的属性默认值，演示包为 `1.0`，即全部参与；v1 只列非零行，默认 `0.0`）。缺目标图和不可读的 envelope 图分别记为 `not_exported` 和 `unreadable`，没有采用值。

**生成网格文档（`asrp-tetmesh/2`）**：`[地基]` 发布场景版本时生成的组织网格存成 `asrp-tetmesh/2`，`kind` 为 `"generated"`（[T-57](../tasks/T-57.md) 起）。离线做的网格仍是 `asrp-tetmesh/1`（`fine`、`lattice`）。
- v1 读取器（`tetmesh.load`、建造的 `build_mesh._archive_mesh`）拒绝 v2 文档：`unsupported_format`，位置 `#/format_version`。v2 读取器（`tetmesh.loads_generated`）同样拒绝 v1 和其他版本。
- 顶层键恰好下面这些，缺一个或多一个都拒绝：
  - `format`、`format_version`、`kind`：`"asrp-tetmesh"`、`2`、`"generated"`。
  - `units`、`up_axis`、`mm_per_scene_unit`：节点坐标一律是毫米、Z 向上；生成文档里 `mm_per_scene_unit` 记生成器输入的单位：场景表面行已是毫米，所以恒为 `1.0`；场景源单位到毫米的换算系数在 `scene.json` 的坐标里。读者不拿它乘节点。
  - `generator`：`"asrp-tetgen/1"`，生成规则和常数的版本。
  - `params`：`cell_mm`（即对象的 `tet_size_mm`）、`split_openings`、`midline_x_mm`（`0.0`）、`origin_mm`（`[0.0, y 最小值, z 最小值]`）、`fine_dx_mm`、`fine_halvings`（`0`–`2`）、`tip_mm`、`tip_divisor`。
  - `source`：`surface_reference_sha256`（输入表面按原行序、原多边形算的 `reference_sha256`，三角化和翻面都在生成器内部）、`vertex_count`、`face_count`。
  - `key_sha256`、`content_sha256`、`ownership_sha256`：见下表。
  - `openings`：开口打开时每个切开过的缝区（至少一对点已分开）一项 `{pairs, welded_pairs, split_length_mm, welded_tets}`：缝两侧配上的表面点对数、其中两侧单元仍共用节点（还焊着）的对数、已分开点对的中点之间的最大距离（mm，少于两对时为 `0.0`）、还焊着的点对所属的不同单元数。
  - `checks`：生成时的检查值 `pieces`、`surface_pieces`、`material_mm3`、`surface_mm3`、`split_neighbours`、`extrapolated_rows`（有负重心坐标的行数）、`fallback_rows`（要靠后备搜索定归属的行数）、`min_bary`、`min_volume_mm3`、`min_dihedral_deg`。生成器在材料体积偏离表面体积超过 1 %、有被分开的表面邻点、最小体积不大于 `0.001 mm³` 或最小二面角不大于 `5°` 时不出文档。
  - `nodes`、`tets`：同 v1，四面体正向。
  - `ownership`：`{tet, bary}`，表面每一行一项，按原行序，没有面用到的行也有。
  - `tip_tets`：开口尖端的单元，即切开过的缝区里还焊着的点对所属的单元；一处没切开的缝区不标。
- 各摘要管什么：

| 摘要 | 覆盖 |
|---|---|
| blob `sha256` | 整份文档的字节。文档里没有对象 ID、时间、路径和库版本，同输入在任何库里字节相同 |
| `content_sha256` | 网格：`nodes` 按 `<f8`，再 `tets` 按 `<i8`（同 v1） |
| `ownership_sha256` | 行归属：`ownership.tet` 按 `<i8`，再 `ownership.bary` 按 `<f8` |
| `key_sha256` | 生成的输入：`{cell_mm, generator, split_openings, surface_reference_sha256}` 的规范 JSON，即缓存键 |
| `source.surface_reference_sha256` | 这些行对应的表面；换了行序或面就对不上 |

- 读取时三个存下的摘要都重算，不符报 `digest_mismatch`；其余违规报 `invalid` 并指出字段。
- 不变量：
  - `ownership.tet` 和 `tip_tets` 是本文档最终四面体数组里从 0 起的行号，只收整数（布尔和浮点拒绝）；`tip_tets` 严格递增。
  - `ownership.bary` 是按那个四面体存下的节点顺序的重心坐标，和为 1（误差 `1e-9`），可以为负（外推，不截断）。行用哪一份节点副本由四面体隐含：开口打开时节点按材料复制，一个四面体只连它那一侧的副本。
  - `len(ownership.tet) = len(ownership.bary) = source.vertex_count`。
  - `split_openings` 为 false 时，`tip_tets` 和 `openings` 为 `[]`，`tip_mm`、`tip_divisor` 为 `null`；开口打开但格边不大于 `3.2 mm`（容差 0.1 %）时后两项也是 `null`。
  - 场景里一个对象的 `preferred_tet` 是 `asrp-tetmesh/2` 时，对象必须带 `split_openings` 和 `tet_size_mm`，反过来也一样；blob 格式 `asrp-tetmesh/2` 只配 `kind: "generated"`。生成新版本时（导入、编辑）还核对文档的源表面摘要、`params.cell_mm`、`params.split_openings` 与该版的表面和字段相同；读已发布的版本只核完整性（规则和位置见 [结果接口 2.8](store-and-results-interface.md)）。

**显示绑定列表（`display_bindings`）**：`asrp-scene/2` 清单用列表键 `display_bindings`（可为空）取代原来的单对象键 `display_binding`。作为首次交付前的记录例外（[ADR-62](../decisions/ADR-62.md)），格式标识仍是 `asrp-scene/2`，不升版本号：仍含旧键 `display_binding` 的已有清单被拒绝，错误码 `invalid`、位置 `scene.json#/display_binding`，消息提示重新导入场景。`import-bundle`、`scene inspect` 与 `scene edit` 都按 `display_bindings` 读写。

每条记录绑定一个对象的一张表面（一张表面最多一条绑定），键是原 `display_binding` 对象的键（`surface_id`、`blob`、`rest_positions_mm`，以及每个声明都带的 `source`、`handling`）加上 `base`。landmark 通道键就是该绑定蒙皮文件（`asrp-skin/1`）`names` 里的名字，在一个场景的全部绑定之间不得重名，段文件的 `landmarks` 按这些键给值（见 [结果接口 3.1](store-and-results-interface.md#31-段输入文件-asrp-segment1)）。`base` 显式声明 `final` 叠在哪一层：
- `base: "physics"`：`final = physics + W @ T`。所属对象未在当前建造中求解时，`final` 不可用，原因 `object_not_solved`，绝不改用静止面计算。
- `base: "rest"`：纯参考显示面，`final = rest + W @ T`，不提供 `physics` 层。

封存回归库中的嘴唇场景有一条参与求解组织的绑定，`base: "physics"`。
`import-bundle` 暂不写绑定，`display_bindings` 为空列表；眼、额头等参考面的多条绑定由 [T-54](../tasks/T-54.md) 写入。
`convert-motion` 按场景显式绑定和经核实的源列读四组控制量，未绑定通道在来源里登记。中性起步与文件格式见 [结果接口](store-and-results-interface.md) 2.1、3.1。

建造拒绝两种组合（`unsupported`，位置指向那条绑定）：参与求解的组织表面声明 `base: "rest"`（它有 `physics`，叠在静止面上会让两层各说各话），以及绑定挂在刚体表面上（刚体表面没有 `final`）。landmark 通道在全部绑定之间重名，在建造时拒绝（`invalid`），因为通道名在蒙皮文件里。

**会话默认值（`session_defaults`）**：子步数、`rhoi`、帧间插值不在 `solver` 里，只作为会话的默认值放在 `scene.json#/session_defaults`。`substeps_per_frame` 必须是整数类型的正数：`2.0` 与 `--settings` 文件一样被拒绝（`invalid`，位置 `scene.json#/session_defaults/substeps_per_frame`，在创建会话解析设置时），写给求解器的子步数和步数永远是整数。

当前场景校验仍要求每个对象只声明一张主表面，等后续引入多表面对象时再放开。

场景校验代码统一拒绝未知可执行字段并报字段路径，同时校验引用、索引域和摘要。已识别的 `sliding`、`vertexID`、`maintainOffset=false` 和多层材料可读，在视图列出原因。建造选中它们时在写 FEBio 输入前按 ID 和字段拒绝。视图还可显示原包中的纤维来源、所属组织和缺项，标明未参与求解。

## 2. 场景版本的落盘、引用与保留

- 场景库有持久的 `store_id`。版本是规范清单的 SHA-256，涵盖物理与显示声明、来源和内容摘要。时间、路径和编辑说明留在历史，读 JSON 拒绝重复键和非有限数。
- 文件解析后须仍位于场景根内。先在同卷暂存并校验，再依次改名发布 blob、版本目录和历史事件。读取时核验摘要。每个库同时允许一个场景发布，第二个场景写入者收到 `store_busy`。进程退出或被杀时，Windows 释放锁。已发布版本可独立于历史事件读取。
- `.blend` 只存引用。定位和搬移核对 `store_id` 与场景版本，挂缓存前按**对象＋表面**核对身份、逐点原始行号、有序静止坐标和连接。具体调用见 [场景库命令与示例](store-and-results-interface.md)。
- 程序永不自动删除已提交内容。续算档的清理承诺见 [会话与结果](sessions-and-results.md) 第 1 节。
