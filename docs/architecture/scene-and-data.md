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

给定场景版本和边 ID，可在该版内唯一定位来源和处理。每条边和参数记录 `source`、`handling`。采用的有序参考面、权重和选定四面体网格存入库中。`[地基]` 软组织的网格在发布场景版本时生成一次（导入时自动，按表面复制节点的格子；分不分开开口按组织开关，默认焊接；[ADR-64](../decisions/ADR-64.md)，[T-57](../tasks/T-57.md) 起），写进对象的 `preferred_tet`；建造和之后只按摘要读。`[地基]` 组织材料的本构可选 `neo-Hookean`（默认）或 `StVK`，导入 Ziva 的 `StVK` 时写 `neo-Hookean`、处理标 `asrp_setting`、来源指向原值（[ADR-65](../decisions/ADR-65.md)，[T-50](../tasks/T-50.md) 起；现在导入照抄 `StVK`，建造报 `unsupported`）。摘要读取可独立校验全部 blob。原始数组留在来源目录，查边使用该目录的当前位置并核对摘要。权重表未列的元素取表的默认值，一行都没列的空表也一样：空表记为 `empty_sparse`，按默认值整面填充入库（静态包默认值取导出器读到的属性默认值，演示包为 `1.0`，即全部参与；v1 只列非零行，默认 `0.0`）。缺目标图和不可读的 envelope 图分别记为 `not_exported` 和 `unreadable`，没有采用值。

**显示绑定列表（`display_bindings`）**：`asrp-scene/2` 清单用列表键 `display_bindings`（可为空）取代原来的单对象键 `display_binding`。作为首次交付前的记录例外（[ADR-62](../decisions/ADR-62.md)），格式标识仍是 `asrp-scene/2`，不升版本号：仍含旧键 `display_binding` 的已有清单被拒绝，错误码 `invalid`、位置 `scene.json#/display_binding`，消息提示重新导入场景。两个导入器、`scene inspect` 与 `scene edit` 都按 `display_bindings` 读写。

每条记录绑定一个对象的一张表面（一张表面最多一条绑定），键是原 `display_binding` 对象的键（`surface_id`、`blob`、`rest_positions_mm`，以及每个声明都带的 `source`、`handling`）加上 `base`。landmark 通道键就是该绑定蒙皮文件（`asrp-skin/1`）`names` 里的名字，在一个场景的全部绑定之间不得重名，段文件的 `landmarks` 按这些键给值（见 [结果接口 3.1](store-and-results-interface.md#31-段输入文件-asrp-segment1)）。`base` 显式声明 `final` 叠在哪一层：
- `base: "physics"`：`final = physics + W @ T`。所属对象未在当前建造中求解时，`final` 不可用，原因 `object_not_solved`，绝不改用静止面计算。
- `base: "rest"`：纯参考显示面，`final = rest + W @ T`，不提供 `physics` 层。

写进场景的绑定按输入路径不同：`scene migrate-v1`（迁移）只写一条，参与求解的组织的那张表面，`base: "physics"`；`asrp import-bundle`（静态 Ziva 导出的导入）一条也不写，`display_bindings` 为空列表；`scene import-v1` 产生的是 `asrp-scene/1` 旧版本，没有这个键。眼、额头等参考面的多条绑定随整脸导入（[T-54](../tasks/T-54.md)）进入场景；在那之前，多条绑定只按本节的清单格式校验和使用。

建造拒绝两种组合（`unsupported`，位置指向那条绑定）：参与求解的组织表面声明 `base: "rest"`（它有 `physics`，叠在静止面上会让两层各说各话），以及绑定挂在刚体表面上（刚体表面没有 `final`）。landmark 通道在全部绑定之间重名，在建造时拒绝（`invalid`），因为通道名在蒙皮文件里。

**会话默认值（`session_defaults`）**：子步数、`rhoi`、帧间插值不在 `solver` 里，只作为会话的默认值放在 `scene.json#/session_defaults`。`substeps_per_frame` 必须是整数类型的正数：`2.0` 与 `--settings` 文件一样被拒绝（`invalid`，位置 `scene.json#/session_defaults/substeps_per_frame`，在 `session create` 和候选运行解析设置时），写给求解器的子步数和步数永远是整数。

当前场景校验仍要求每个对象只声明一张主表面，等后续引入多表面对象时再放开。

场景校验代码统一拒绝未知可执行字段并报字段路径，同时校验引用、索引域和摘要。已识别的 `sliding`、`vertexID`、`maintainOffset=false` 和多层材料可读，在视图列出原因。建造选中它们时在写 FEBio 输入前按 ID 和字段拒绝。视图还可显示原包中的纤维来源、所属组织和缺项，标明未参与求解。

## 2. 场景版本的落盘、引用与保留

- 场景库有持久的 `store_id`。版本是规范清单的 SHA-256，涵盖物理与显示声明、来源和内容摘要。时间、路径和编辑说明留在历史，读 JSON 拒绝重复键和非有限数。
- 文件解析后须仍位于场景根内。先在同卷暂存并校验，再依次改名发布 blob、版本目录和历史事件。读取时核验摘要。每个库同时允许一个场景发布，第二个场景写入者收到 `store_busy`。进程退出或被杀时，Windows 释放锁。已发布版本可独立于历史事件读取。
- `.blend` 只存引用。定位和搬移核对 `store_id` 与场景版本，挂缓存前按**对象＋表面**核对身份、逐点原始行号、有序静止坐标和连接。具体调用见 [场景库命令与示例](store-and-results-interface.md)。
- 程序永不自动删除已提交内容。续算档的清理承诺见 [会话与结果](sessions-and-results.md) 第 1 节。
