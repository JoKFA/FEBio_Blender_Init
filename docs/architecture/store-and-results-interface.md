# 场景版本库与结果接口

> 返回总览：[系统架构总览](README.md) ｜ 同级规范：[场景与数据](scene-and-data.md) ｜ [会话与结果](sessions-and-results.md)
> 关联决策：[ADR-46](../decisions/ADR-46.md)、[ADR-47](../decisions/ADR-47.md)、[ADR-49](../decisions/ADR-49.md)、[ADR-50](../decisions/ADR-50.md)、[ADR-52](../decisions/ADR-52.md)、[ADR-54](../decisions/ADR-54.md)、[ADR-55](../decisions/ADR-55.md)–[ADR-60](../decisions/ADR-60.md)、[ADR-62](../decisions/ADR-62.md)、[ADR-63](../decisions/ADR-63.md)
> 给谁看：调用命令行、读写版本库、结果或回放文件或接入宿主扩展的工程师。

## 1. 适用范围

本页约定场景库、会话、结果与回放的命令和文件。v1 场景、旧运行和原型面板可在标签 `prototype-2026-12-02` 重现。已有旧运行如需新结果，使用新场景和运动段重跑。

## 2. 命令行接口与示例

JSON 命令成功输出一行 JSON。失败输出含 `code`、`at` 与 `message` 的错误对象，退出非零，stdout 无成功回执。CLI 语法错误或取消退出 2，其他拒绝退出 1。长命令的进度写 stderr。

### 2.1 运动转换与管理

```text
asrp convert-motion MOTION REVISION OUT --store STORE --transitions TABLE --starts-at-rest
asrp list-motions DIRECTORY
asrp set-motion-title SEGMENT TITLE
```

`convert-motion` 读取版本与研究员持有的实验室原始过渡表，两者都须与运动原件匹配。可选 `--expect-store-id`、`--driver CHANNEL`（运动的下颌列对哪个驱动；省略时取场景里唯一的铰链驱动，即 `hinge` 非空的那一个；没有或不止一个时报 `usage`，提示给出 `--driver`）、`--hold-frames N`（默认 10）与 `--title TITLE`。阶段从中性开始须由声明和原表共同支持。多别名的起点矛盾、来源歧义、未知起姿、文件损坏、单位或列身份无法确认、需要非 pitch 转动、只动未绑定通道，都拒绝并指出来源。过渡表是实验室自己的 JSON：`deformation_paths` 把过渡名（`<起姿> to <终姿>` 或 `<起姿>_to_<终姿>`）对到运动原件所在目录的路径字符串，`state_map` 把昵称对到姿态名；运动原件按所在的作业、运行两级目录名配对过渡（[ADR-66](../decisions/ADR-66.md)）。运动读为数据。

按场景内所有绑定的原始列身份配对：先取原件声明的组与列，再对场景所用蒙皮的 `names`。只用一次源单位和坐标换算。沉降窗为 0–14，运动原件第 i 项写到 15+i，尾部按指定帧数保持。输出是 3.1 的正式段，含原件摘要与未用通道来源。失败不发布输出。成功回执给输出路径、来源摘要、帧范围、实际使用与未用通道。

`list-motions` 在给定目录核验并列出正式段的文件名、标题和帧范围。格式、目录或文件损坏按相应位置拒绝。标题是一行，至多 34 字符，`set-motion-title` 仅修改用户的段输入文件并原子替换。标题不进入会话状态身份，已发布证据文件不可编辑。

三条命令的输出键名：

- `convert-motion` 回执：`segment`（输出的绝对路径）、`store_id`、`revision`、`motion_sha256`、`table_sha256`、`transitions`、`start_frame`、`end_frame`、`drivers`（用到的驱动通道）、`landmarks`（写入的 landmark 通道数）、`unused_columns`（同 3.1）。
- `list-motions`：`folder` 与 `motions`，每项 `file`、`title`（无标题为 `null`）、`start_frame`、`end_frame`，按文件名排序；第一份不是正式段的文件就拒绝整个列表。
- `set-motion-title`：`file`（绝对路径）与 `title`。

拒绝码：缺 `--starts-at-rest` 或 `--transitions`、表不是实验室形状、表里没有该原件、起点不是中性、场景缺源坐标换算、绑定与原件列组对不上、只动未绑定列都是 `invalid`；给定驱动不存在或不是铰链为 `invalid`；铰链轴不是世界 X 或下颌有非 pitch 转动为 `unsupported`；输出已存在为 `conflict`；库、修订、原件或表缺失为 `missing`，库身份不符为 `store_mismatch`。`set-motion-title` 的标题不合规为 `invalid`（`at` 为 `TITLE`），目录里有 `state.json` 或 `results.json` 的段文件是已发布证据，报 `invalid`；不是 `asrp-segment/1` 的文件报 `unsupported_format`。

### 2.2 `asrp scene inspect`

校验场景库标识、版本清单与全部引用 blob，按需在内存中生成只读运行前场景视图（不写库）。输出见 [v2 场景视图](examples/t45/scene-view-2.json)。

```text
asrp scene inspect REVISION --store STORE
```

可能遇到的拒绝：
- `usage`：缺少版本哈希或 `--store`，或参数非法（退出 `2`）。
- `missing`：场景库、版本清单或任一引用 blob 缺失。
- `store_mismatch`：`--expect-store-id` 与库的 `store_id` 不符。
- `digest_mismatch`：清单、blob 或四面体网格内容摘要与记录不符。
- `unsupported_format`：场景声明格式不是 `asrp-scene/2`（v2 摘要见 2.8）。
- `invalid`：版本号非法、非规范 JSON、版本目录含多余文件、实体表/闭包与声明不符，或 OBJ/四面体几何与引用非法。
- `io`：读取文件系统错误。

### 2.3 `asrp scene edit`

基于已发布父版本与补丁文件（`--patch -` 从 stdin 读取）整批校验并发布子版本。

```text
asrp scene edit REVISION --store STORE --patch PATCH
```

可能遇到的拒绝：
- `usage`：缺少父版本、`--store` 或 `--patch`，或参数非法（退出 `2`）。
- `missing`：补丁文件、场景库、父版本或父版 blob 缺失。
- `store_mismatch`：`--expect-store-id` 与库的 `store_id` 不符。
- `unsupported_format`：补丁 `format` 不是 `asrp-scene-patch/1`，或场景/四面体网格格式不受支持。
- `digest_mismatch`：父版本、父版 blob 或已有目标文件字节摘要不符。
- `invalid`：补丁结构/键/操作非法、重复改同一目标、未知实体 ID、改不可编辑字段、数值越界、显示名不合法或编辑后未过场景校验。
- `conflict`：历史事件 ID 冲突。
- `io`：读写或安装文件时发生文件系统错误。

`asrp-scene/2` 支持对物体、粘连和驱动批量执行 `rename`。ID、`source_to_id` 和 blob 保持原值。重复提交相同名称得到同一版本及新事件。v2 可在同一批补丁中混合改名和下面两种数值编辑。场景发布占锁时，编辑返回 `store_busy`。

v2 `set_material` 的 `id` 取组织对象 UUID。组织须引用一个独享的 neo-Hookean 材料。可改 `E_mpa`（大于 0）、`nu`（含 0、小于 0.5）、`density_t_per_mm3`（大于 0）。`[地基]` [T-50](../tasks/T-50.md) 起，组织引用独享的 `neo-Hookean` 或 `StVK` 材料都能改上面三项，`field` 还可以是 `model`（值为这两种之一，切换不改三项数值，[ADR-65](../decisions/ADR-65.md)）；新拒绝在 T-50 开工时补进本节。`set_mass_damping` 更新已有的 `solver.damping`，单位 s⁻¹，值须大于或等于 0。两种操作均接受有限 JSON 数字。整批通过创建期校验后才写版本和历史事件。相同的规范数值产生新事件，粘连沿用迁入的 N/mm。

~~~json
{"format":"asrp-scene-patch/1","ops":[{"op":"set_material","id":"<tissue-object-uuid>","field":"E_mpa","value":0.018},{"op":"set_mass_damping","value":0.5}]}
~~~

`[地基]` [T-57](../tasks/T-57.md) 起，`set_tet_mesh` 的 `id` 取组织对象 UUID，`split_openings` 取 `true` 或 `false`（只收 JSON 布尔）：按该组织的 `tet_size_mm` 和新开关重新生成网格（或取库内缓存），连同开关一起发布子版本，开关的处理加 `asrp_setting`。开关改了就是换网格，要重新建造、新开会话（[ADR-64](../decisions/ADR-64.md) 第 3 条）。关、开、再关得到与原来同一份网格。开关已是要设的值时与相同数值的编辑一样：不重新生成，对象不变，照常记新事件。补丁里有 `set_tet_mesh` 时回执多一项 `tet_meshes`（条目同 2.8 的导入回执，只列这次换上的网格）。生成期间有进度（格式同 2.8，`n` 是这次要换的网格块数），Ctrl+C 取消退出 `2`、不发布。新拒绝（`invalid`）：对象不存在、不是组织、没有 `tet_size_mm` 或没有表面（位置 `patch.ops[<i>].id`）；值不是布尔（`patch.ops[<i>].split_openings`）；网格没过检查（`patch.ops[<i>].id`，`actual` 带 `object_id`、`check`、`details`）。每次编辑都做 2.8 的组织网格创建期核对。

~~~json
{"format":"asrp-scene-patch/1","ops":[{"op":"set_tet_mesh","id":"<tissue-object-uuid>","split_openings":true}]}
~~~

### 2.4 建造、普通运行与直调 FEBio

```text
asrp build REVISION --store STORE --profile PROFILE --out BUILD
asrp run REVISION SEGMENT --store STORE --profile PROFILE --runs-dir RUNS --threads 1
asrp run --feb MODEL.feb --runs-dir NATIVE --threads 1
```

`build` 输出 `build_id`、`manifest`、`revision`、`store_id`、`warnings`。建造目录须在库外且尚未存在。配置可为具名配置或文件，按对象核网格与摘要，缺或坏不回退。`asrp-build/2` 的 `physical` 只有重力、质量阻尼、帧率及各自来源。建造目录格式不受支持时从原场景重建。构造中选了不同场景库、版本或旧格式，分别报 `store_mismatch`、`missing` 或 `unsupported_format`。

普通 `run` 等价于 `session create`、`session advance --parent root`、`results export-state`。必填库、版本、配置和 3.1 根段。`--runs-dir` 默认 `runs`。实际会话目录采用 6 个 ASCII 字符，解析后全路径最多 100 字符。库内路径、过长、非 ASCII 或覆写输入在运行前拒绝。位置不足时换短根。目录名与会话 ID 各自独立。创建冲突只重选叶名。支持 `--expect-store-id`、`--threads`、`--settings`、`--timeout`、`--keep-xplt`。默认线程与超时同 2.9。段格式、库与根段条件不符，或者线程、超时、设置、锚点与单位非法时不输出结果包。底层 `--feb` 只调执行器，单独可用 `--name`，场景参数与它互斥，输出底层运行诊断。

普通运行成功 JSON 返回 `session`、`session_id`、`state_id`、活状态的 `results`、`results_sha256`、可搬移状态包清单的 `export`、`export_sha256` 和 `warnings`。活状态路径取自发布回执，包在会话的 `export/` 下。若提交后导出失败，错误指出已发布状态，按 2.10 重试导出。`--keep-xplt` 在普通运行回执多给一个键 `xplt`（成功活状态缓存中原生图档的绝对路径）。续算须保留成对缓存，状态包不带图档，缓存按 2.9 清理。

**会话设置**。解析后封存 `values`、`sources` 和 `environment`。求解器只收 `dynamic`。子步数取 `--settings` 或 `session_defaults`，二者都没有时报错。`rhoi` 按设置、场景默认值、0.0 取，取值为 0 至 1 或 -2。其他生效默认量由求解设置记录给出（重试次数 8、目标迭代数 10、最小步长占比 1/256、BFGS）。插值归段。设置文件为 `asrp-session-settings/1`，可含正整数 `substeps_per_frame` 与 `numerical_damping_rhoi`。非法 JSON、未知键、类型/范围错误、把插值放到设置或把这些项放回场景求解声明都拒绝。即使设置覆盖，场景声明子步数为 `2.0` 仍无效。文件用到时原样封存，来源指出文件、场景或默认；环境锁定程序名、摘要、请求与实际线程、线程环境。

### 2.5 `asrp results inspect`

```text
asrp results inspect RESULTS
asrp results inspect RESULTS --deep
```

只接受会话活状态、单状态包的 `results.json` 或其目录。返回经核验的 `asrp-results/1` 清单，可传 `--expect-sha256` 锁定摘要。

读取会话状态或状态包时，不需要场景库，也不需要本状态或任何祖先状态的续算缓存。

会话状态的静止参考面若标 `base: "session_build"`，指向会话 `build/` 内的文件；只有当 `results.json` 位于经核验的 `SESSION/states/<state_id>/` 目录，且会话、状态、建造身份一致时才放行，任何 `..` 路径都拒绝。

会话状态与状态包走严格核验路径：清单缺失或损坏时直接拒绝。

根据 `state.json`、`segment.json` 和 `samples.json` 等证据判定载体，再与清单的 `subject.kind` 对照。载体与声明矛盾时报 `invalid`。

结果按 `(object, surface)` 身份和顶点原序核对，交换两张顶点数相同的表面会被拒绝。

核验以证据推出清单的非引用字段，并对每个引用按字节数和 SHA-256 检查。
任一字段不符报 `invalid`，并指向首个差异。各组字段的来源如下。

- 归属、场景、坐标与生产者由状态身份和证据决定。`status.execution` 必须是 `complete`，警告取 `checks.json`。
- 帧和数组层由 `input.json`、`samples.json`、`attempt.json`、`checks.json` 以及数组头推导。活状态的输入可直接核对，包从其自带证据推导。
- 表面全集从建造推出；状态包根据自带证据推导。重复表面、缺表面或缺流都拒绝。层的 `base` 同时核对流记录与数组头。
- 状态包的静止面引用固定为 `asrp-rest-mesh/1`、`surfaces/<surface_id>/rest.json`。核文件摘要和原序几何指纹 `reference_sha256`。
- `checks.json` 记载存在 `final` 时，`streams/<surface_id>/final.json` 必须存在，且 `base` 是已声明基底，否则报 `missing` 或 `invalid`。

`scene`（`format`、`store_id`、`revision`）不取自被核验的清单，而取自状态身份（`state.json#/identity/scene`，已被 `state_id` 覆盖），所以状态包能自证它所属的场景版本：改了包里清单的 `scene.revision` 或 `scene.store_id`（每个被引用的字节都不动）是 `invalid`，位置 `results.json#/scene/<键>`，`results inspect`、`export-playback` 与再次 `export-state` 一律拒绝。

会话状态的刚体轨道按封存的有效输入比较。

状态包推不出有效位姿：包里的五个证据文件都不带转轴点和通道到对象的映射（这两样在建造里，`input.json` 不进包），所以包的每条刚体轨道，清单里的每个变换须是严格的刚体矩阵（旋转块正交、行列式 `+1`、最后一行恰为 `0 0 0 1`，每个发布帧一个），并须与刚体 `physics` 数组一致。

状态包的读者只从清单取三样东西，其余一律由证据推出：表面次序、帧率（由每个数组头的时间线摘要绑定）、刚体变换（按严格刚体矩阵检查）；这是一条类规则，不是逐字段的补丁。

这个缺口在此如实写明：状态包对刚体轨道只证明“是与数组一致的刚体运动”，不证明就是会话里封存的那一条（表面的顶点数不足以定出整个矩阵时，一个非刚体矩阵也可能对这些顶点作用相同，所以必须有这条刚体矩阵检查）。

读法是把清单与证据推出的清单整体比较一次，不逐字段打补丁；任何不符是 `invalid`，位置指向第一个不符的成员（如 `results.json#/status/execution`、`results.json#/rigid_tracks`）。

读回、状态复用和两个导出共用同一核验。

日常核验按上述闭包和清单推导验证。`--deep` 仅用于活状态。
从会话设置、经核验的完整建造、原始段和父输入重解有效输入与曲线。重读 `model.log`，检查实际收敛时刻、正常终止、最终写档。
按封存输出计划重读节点与帧文本，重算物理和显示数组，复核各层及刚体轨道，按会话锁定的检查策略（锁 `asrp-session-checks/1` 的会话按 /1，不用当前的规则）重算检查报告并与 `checks.json` 比较，再重写 FEBio 输入与 `model.feb` 逐字节比较。
深审计在临时目录重写输入。取证和重算过程中可查看进度并取消。

路径或证据缺失报 `missing`。旧运行、无清单的回放、未知格式拒绝读取。
活状态的 `session.json#/policy` 不是本程序能读的检查策略（`asrp-session-checks/1`、`/2`）报 `unsupported`（`session.json#/policy`），与状态身份的 `policy` 不同报 `invalid`（`state.json#/identity/policy`）；状态身份的 `policy` 本程序不认识报 `unsupported`（`state.json#/identity/policy`），状态包也一样。
文件或调用方期望摘要不符报 `digest_mismatch`。身份、原序、结构、推导值或深审计不符报 `invalid`，指出首个差异；
日志不满足求解终止或末时规则报 `solver_failed`。深审计读取状态包报 `unsupported`，提示活状态路径；
状态由另一版 FEBio 写入器建造（建造记录的 `writer_version` 与当前不同），或发布时记下的 numpy 版本与当前不同，深审计报 `unsupported` 并写明哪一项不同，不报 `invalid`：这时重写或重算不一致不能说明证据被改。numpy 版本在状态发布时记进尝试记录，不进状态身份；
子段缺父输入时报 `missing` 并指到父，缓存缺失不妨碍深审计。

### 2.6 `asrp results export-playback`

```text
asrp results export-playback RESULTS --object OBJECT --surface SURFACE --layer physics --out OUT
asrp results export-playback RESULTS --object OBJECT --surface SURFACE --layer final --out OUT --with-ancestors
```

按对象 ID、表面 ID 和层从核验的清单导出。允许 `--expect-sha256` 固定源清单。按需把原序 float64 数组转为 PC2 的 float32，输出 `playback.json`（`asrp-playback/2`）与 `playback.pc2`。回执记录选择、参考静止面、实际 FPS、绝对帧、源清单和缓存摘要。输出 JSON 给 `manifest`、`receipt_sha256` 与 `results_sha256`。PC2 从本地第 0 帧起，步距 1.0；子段真实绝对帧在回执中。

`--with-ancestors` 要求输入为活状态。沿父 ID 校验会话、建造、引用表面、各层、帧范围和采样，根到叶连续拼接。父末帧只归父，回执增加 `lineage`（从根到叶的状态 ID、清单摘要和子范围），顶点行保持原序。缺父时报 `missing`，包或分属其他会话、接头不连续以及身份冲突均拒绝。普通单状态导出无需父状态、缓存或库。
`lineage` 每项 `state_id`、`results_sha256`、`source_array_sha256`、`start_frame`、`end_frame`；带此项时回执的 `absolute_frames`、`seconds`、`shape` 是拼接后的，`results_sha256`、`subject_id`、`source_array_sha256` 仍是叶状态的。拒绝码：输入不是活状态（如导出的状态包）为 `unsupported`；父链成环、父属其他会话、父的参考表面或 FPS 不同、帧不连续为 `invalid`。

选错对象或表面报 `selection_mismatch`，选不可用层报 `layer_unavailable` 并给原因。点序、帧和形状并联校验，损坏报摘要或结构错误，float32 溢出拒绝。
输出用同卷暂存，已存在的有效同请求包幂等；损坏、另一请求或不安全目录拒绝。

### 2.7 `asrp compare`

```text
asrp compare RESULTS ZIVA --object OBJECT --surface SURFACE --ziva-physics STREAM --out OUT
```

读同一结果清单的原序参考、所选层、实际绝对帧及刚体轨道。至少指定 `--ziva-physics STREAM` 或 `--ziva-final STREAM` 的一个，所选流来自同一表面。
每个流按导出器写在 `session_report.json` 里的 `role` 认层：`--ziva-physics` 只收 `physics` 或 `body_physics`，`--ziva-final` 只收 `final`。物理层和最终层在第 0 帧重合，点数、帧数、驱动也都一样，配对门分不出来，选反了会把 landmark 位移算成物理差，所以角色不符或流没写 `role` 一律拒绝。同一个流也就不能同时给两个选项。
可传 `--ziva-driver SOURCE_NAME` 和 `--target FILE`。只提供最终层的参考显示面，可选最终流单独比较。
按封存身份、参考坐标与有序行、真实采样时刻和实际驱动配对，单位从参考来源核对后换一次。驱动或拓扑模型的差别在报告中说明。
配对的门：顶点数相同（Ziva 包带面表时面表也相同），第 0 帧原序静止坐标逐点差不超过 `1e-4 mm`（Ziva 包 float32 读回的容差；真实嘴唇对实测 `8e-6 mm`），帧数相同，驱动逐帧一致；不符就拒绝并指出第一处。
驱动逐帧一致两边都要核。给了 `--ziva-driver` 就拿该关节对我方的驱动。没给时我方必须没有刚体在动，Ziva 一侧也要证明没动：`motion.json` 里每一项相对第 0 帧的 4×4 变换（毫米）逐元素差都不超过 `1e-9` 才算两边同为静止；有任何一项在动（包括 landmark 定位器）就要求用 `--ziva-driver` 指明哪一个关节对我方，`motion.json` 一项都没有就无从证明。
可比才写每层逐帧距离及热图。报告另给两项不依赖 Ziva 的参考指标（ADR-25）：一是每个附着的跟随比例，附着把所选表面的顶点绑到一个有刚体轨道的物体时，取附着权重大于 0 的顶点，`Σ(u·r) ÷ Σ(r·r)`（`u` 为物理层实际位移，`r` 为该物体刚体运动带来的位移），以第 0 帧和沉降末帧各作参照，我方与 Ziva 各报一个数，按附着 id 列出（显示名可改，不作键）。导出状态不带建造，也就没有附着表：这一项整体报 `available: false` 和原因（要跟随比例就比活状态），不写成空表；活状态里所选表面没有接到刚体的附着时才是空表。二是给了 `--target` 时训练态（静止形状加 landmark 蒙皮位移、不含物理）、我方最终层、Ziva 最终层到目标的距离及最终 ÷ 初始。没有同一表面的最终流就报告不可用。点数相同不能证明对应；身份或原序错配、缺单位、坏封存、截断、错帧或错运动时拒绝。结果报告无物理通过线。

`compare` 的输出键名：`out`（输出文件夹的绝对路径）、`report`（`compare_report.json`）、`pairing`（`vertices`、`faces`、`rest_max_mm`、`rest_gate_mm`、`frames`、`driver`；`driver` 含 `ziva_source`（没给时为 `null`）、`channel`、`largest_element_difference`、`tolerance`，没给关节时 `channel` 写两边同为静止是怎么核的）、`layers`（每层 `max_mm`、`mean_mm` 取逐帧最大，或 `available: false` 与 `reason`）。输出文件夹含 `compare_report.json`、`heatmap.json`、`heatmap_<layer>.f32` 和 `ziva_playback/`。

拒绝码：两个 Ziva 流都没给、结果移动刚体或 Ziva 的 `motion.json` 有项在动却没给 `--ziva-driver` 为 `usage`；流的 `role` 不符或缺失、没给关节时 `motion.json` 一项都没有为 `invalid`，`at` 指向该选项；输出已存在为 `conflict`；对象或表面不在清单中为 `selection_mismatch`，所选层不可用为 `layer_unavailable`；Ziva 导出声明的长度单位没有已知换算、所选状态是续算状态（不含第 0 帧，第 0 帧静止门无从配对）为 `unsupported`；配对门任一条不符（顶点数、面表、第 0 帧原序静止、帧数与 fps、驱动逐帧）、导出不完整或封存不符、驱动对不上或有歧义都是 `invalid`，`at` 指出第一处；清单所列文件被改为 `digest_mismatch`。

### 2.8 v2 导入、迁移、查询

```text
asrp import-bundle BUNDLE --store STORE [--expect-store-id U]
asrp scene inspect R --store STORE [--expect-store-id U] [--edge ID --bundle DIR]
```

`BUNDLE` 是含 `seal.json` 的静态导出目录。导入返回 `revision`、`store_id`、`event_id`、`warnings`，历史事件的 `source_hint` 记下来源目录的绝对路径。每次导入分配新 ID，可共享字节相同的 blob。

**导入时生成组织网格 `[地基]`**：[T-57](../tasks/T-57.md) 起，`import-bundle` 给每块软组织（`role: tissue`）生成一份格子网格，写进对象的 `preferred_tet`，格式 `asrp-tetmesh/2`（[ADR-64](../decisions/ADR-64.md)）。格边取该组织的 `tet_size_mm`（Ziva `tetSize` × `0.962`）；每块组织写上开关 `split_openings`，导入时为 `false`（焊接），处理标 `asrp_setting`。网格按“源表面摘要、生成器版本、格边、开关”在库内缓存（`cache/tetmesh/<key_sha256>.json`，只在发布时写，从不删）；再导入同一表面直接取缓存，不再生成。缓存条目读不出或形状不对时重新生成并重写；条目指向的网格 blob 不见了就重新生成，摘要与条目相符才补回。

生成在占写锁之前、按清单里组织的顺序逐块完成。stderr 每块组织每一步一行进度，每块以 `done, <单元数> tets` 结束，取自缓存的只有这一行并带 ` (cache)`；成功时 stderr 没有别的内容。真实演示静态包 41 块组织：默认焊接导入约 200 s，一次打开全部开关约 230 s，峰值内存约 1.5 GB（16 核开发机，T-57 实测）。Ctrl+C 取消：退出 `2`，错误码 `cancelled`，库里什么也不写（新路径不建库），已生成的不进缓存；进入发布后 Ctrl+C 推迟到发布结束。

T-49 样例捕获（两块组织）的真实输出，先导入新库，再把同一捕获导入同一库（摘要截短）：

```text
$ asrp import-bundle <capture> --store <store>
progress   tet mesh 1/2 object/zGeoFold: fine layer 24
progress   tet mesh 1/2 object/zGeoFold: winding numbers
progress   tet mesh 1/2 object/zGeoFold: elements
progress   tet mesh 1/2 object/zGeoFold: tips
progress   tet mesh 1/2 object/zGeoFold: ownership
progress   tet mesh 1/2 object/zGeoFold: split neighbours
progress   tet mesh 1/2 object/zGeoFold: checks
progress   tet mesh 1/2 object/zGeoFold: done, 137 tets
progress   tet mesh 2/2 object/zGeoMouth: fine layer 24
...
progress   tet mesh 2/2 object/zGeoMouth: done, 127 tets
{"event_id":"d60e29ce-…","revision":"955ca5a7…","store_id":"64344d7a-…","tet_meshes":[{"content_sha256":"38795072…","from_cache":false,"object_id":"a733d30a-…","source":"object/zGeoFold","split_openings":false,"tets":137},{"content_sha256":"25facd19…","from_cache":false,"object_id":"2996b952-…","source":"object/zGeoMouth","split_openings":false,"tets":127}],"warnings":[]}
$ asrp import-bundle <capture> --store <store>
progress   tet mesh 1/2 object/zGeoFold: done, 137 tets (cache)
progress   tet mesh 2/2 object/zGeoMouth: done, 127 tets (cache)
{"event_id":"37209f36-…","revision":"d9d0ee17…","store_id":"64344d7a-…","tet_meshes":[{"content_sha256":"38795072…","from_cache":true,…},{"content_sha256":"25facd19…","from_cache":true,…}],"warnings":[]}
```

回执多一项 `tet_meshes`：每块组织一条 `{object_id, source, content_sha256, tets, split_openings, from_cache}`（`source` 是来源键），没有组织时为 `[]`。发布后写缓存失败不撤销发布：照常返回版本身份，`warnings` 多一条以 `tet mesh cache not written` 开头的说明，下次导入补上。`scene inspect` 摘要里每个组织对象多一项 `tet_mesh: {split_openings, cell_mm}`（对象没有该字段时为 `null`），其他对象没有这一项。

新拒绝（都不发布版本、不写库）：
- `missing`：一块或多块组织没有 `tetSize`；一个错误列出全部，`actual` 为 `[{source, mesh}]`（来源键和网格名），这时一块也不生成。没有 body 的几何体导入为 `reference_only`，不需要 `tetSize`。
- `invalid`：网格没过生成器的检查或被生成器拒绝，`actual` 为 `{source, mesh, check, details}`：`check` 是生成器的检查名（如 `positive_volume`、`min_dihedral`、`material_volume`、`size_limit`），`details` 是它的数值（块数、材料体积、被分开的表面邻点、最小体积、最小二面角等）。
- `digest_mismatch`：缓存条目能读，但它指向的 blob 字节与名字不符，或文档的 `key_sha256` 与条目的键不符；坏 blob 不被覆盖，位置给出要修的文件。
- `cancelled`（退出 `2`）：生成期间 Ctrl+C。
- `store_busy`：生成完后发布时库被占用，本次生成作废。

导入时的对象 ID 还没有发布，所以拒绝以来源键和网格名为准。

**组织网格的创建期核对 `[地基]`**：生成新版本（导入、每次 `scene edit`，包括只改名）时，带 `split_openings` 的组织的 `preferred_tet` 必须是 `asrp-tetmesh/2`，且文档的 `source.surface_reference_sha256`、`params.cell_mm`、`params.split_openings` 与该版的表面摘要、`tet_size_mm`、`split_openings` 相同，否则 `invalid`，位置 `scene.json#/objects/<i>/preferred_tet`。`preferred_tet` 是 `asrp-tetmesh/2` 而对象缺 `split_openings` 或 `tet_size_mm` 时，位置指向缺的那个字段；非组织对象带 `split_openings` 时指向 `scene.json#/objects/<i>/fields/split_openings`。读已发布的版本不做这项核对（见下文完整性一段），建造另行核对它用的网格。

v2 摘要返回 `asrp-scene-view/2`（[例子](examples/t45/scene-view-2.json)），列出物体、表面、材料（`id` 与 `model`）、粘连、纤维、驱动、坐标约定与计数。客户端按 ID 关联各表，物体的 `material_ids` 在 `materials` 里查模型名。每个驱动带 `channel`，即运动文件里这个驱动用的键；运动按它对到驱动 ID，`rename` 不改它（[ADR-63](../decisions/ADR-63.md)）。摘要校验清单与全部 blob 的 SHA-256，输出只含引用与计数。查边只接受静态导入来源，同时提供 `--edge` 和 `--bundle`。封存回归场景的原始 v1 路径不受支持，报 `unsupported_format`。目录可以搬移，内容须匹配该版的来源摘要。查边返回原始属性、连接、原始权重、采用权重及参与行。

权重表未列的行取表的 `default`。一行都没列的空表 `status` 为 `empty_sparse`，同样按 `default` 整面填充入库并给出 blob，`handling` 为 `["filled_default","empty_sparse"]`。静态包的 `default` 是导出器读到的属性默认值（`tools/ziva_machine_export.py` 的 `weight_maps`），演示包的 23 张空表都是 `1.0`，即整面参与；封存回归场景的原来源默认值为 `0.0`。`not_exported`、`unreadable` 没有 blob。

读取已发布的 v2 版本只核完整性（[ADR-56](../decisions/ADR-56.md)）：清单字节与 `R`、结构、引用、来源键、blob 摘要，以及视图要显示的阻断原因。参数取值范围只在生成新版本（导入、编辑）时检查，所以以后收紧的范围不会让旧版本读不出；对这样的旧版本做 `scene edit` 会在该参数处报 `invalid`。

常见拒绝见 2.1–2.3。v2 内容错误通过 `相对路径#/JSON指针` 指出字段，文件系统错误给出路径。

| 代码 | v2 情形与位置 |
| --- | --- |
| `usage` | 查边参数只给一个，或 CLI 参数错误 |
| `store_busy` | 场景导入或编辑占用 `STORE/.writer.lock`，读取仍可进行 |
| `missing` | 缺依赖、blob、密封条目，或边 ID 在 `scene.json#/attachments` 中不存在 |
| `digest_mismatch` | 文件字节损坏时给出文件路径。另一个有效来源目录在 `seal.json#/files` 或 `scene.json#` 拒绝 |
| `unsupported_format` | 格式或阶段不受支持，导出包长度单位不是 `cm`（`session_report.json#/linear_unit`） |
| `invalid` | 非法 JSON、不安全路径、未知可执行字段或权重域；导出包未写长度单位时指向 `session_report.json#/linear_unit`。v2 清单的来源键与行内来源指针不符时指向 `scene.json#/source_to_id/<key>`（键按 JSON Pointer 转义）。缺少必要处理原因时指向对应 `handling`，权重 blob 与边的有序表面不符时指向 `scene.json#/attachments/<i>/source_weights/blob`。旧 `asrp-scene/2` 清单仍含已改名的 `display_binding` 键时指向 `scene.json#/display_binding`，消息提示重新导入场景（见 [场景与数据](scene-and-data.md)）。库位于来源内时指向 `--store` |

v2 已知限制（调用方可见）：

- **重导入换身份**：同一导出包再导入一次得到新 ID 和新 `R`，绑在旧版本上的结果和 `.blend` 引用不跟过去。想保留身份就在原版本上 `scene edit`，不要重导。重导还会多记一条历史事件，并从来源补回库里被删掉的同摘要 blob。
- **v2 编辑范围**：可改名、编辑独享 neo-Hookean 材料的数值，以及场景已声明的质量阻尼。`[地基]` [T-50](../tasks/T-50.md) 起还可在 `neo-Hookean` 与 `StVK` 之间切换组织本构（[ADR-65](../decisions/ADR-65.md)）。`[地基]` [T-57](../tasks/T-57.md) 起还可用 `set_tet_mesh` 切换组织网格的开口开关（2.3）。
- **运行范围**：按具名建造配置支持的场景和绑定运行。普通运行和显式会话用同一建造配置入口。
- **Blender**：地基内部加载只读结果清单，见 [宿主约定](../06-ui.md)。
- **写锁只管场景发布**：场景导入与编辑占用库写锁，会话写锁独立。
- **单用户 Windows 本机**：写锁用 Windows 文件锁；库路径不再拒绝 8.3 短名，短名和长名视为同一个文件。
- **首选四面体网格原样入库**：封存场景保存原始字节和摘要；建造在 `tetmesh.load` 转换之前检查索引原始行。
- **纤维只列来源**：纤维不参与求解；材料连线认不出的纤维标 `missing_body`，不报错。

### 2.9 `asrp session`（会话创建、推进与清档）

会话围绕一份不可变建造维护一棵状态树。长度单位 `mm`、力 `N`、应力 `MPa`、时间 `s`；所有帧号都是绝对整数帧。下文 `REVISION`、`STATE` 为 64 位小写十六进制，`UUID` 为 UUIDv4。会话目录与状态目录的内容见 3.2，段文件见 3.1。

本节和 2.10 的实录输出（`examples/t47/`）是会话检查策略还是 `asrp-session-checks/1` 时录的，本程序仍能读这个会话；新会话锁 `asrp-session-checks/2`，状态身份和摘要随之不同。

#### `asrp session create`

```console
asrp session create REVISION --store STORE --profile PROFILE --out SESSION [--expect-store-id UUID] [--threads N] [--settings FILE] [--comparison]
```

从 `STORE` 中指定的 `asrp-scene/2` 版本只读建造一次，把唯一一份 `build/`（`asrp-build/2` 与静止参考面）和锁定的会话求解设置写入 `SESSION`，并初始化 `SESSION/current.json`（`state_id` 为 `null`）。会话求解设置由 2.4 的同一个函数解析（`--settings` 的规则也见 2.4）：`values`、`sources`、`environment` 三部分，写进 `SESSION/session.json#/solver_settings`，并在创建时把它与输出计划、提交规则、建造身份一起封存（`session.json#/seal`，见 3.2）：之后 `advance` 与 `clear-archive` 动手前核对封存，创建之后手工改过或删去这些成员的会话被拒绝。锁定的环境是 FEBio 程序名与 SHA-256、请求线程数、实际线程数和传给子进程的线程环境变量；命令行固定项（如 `-noconfig`）不属于锁定环境，按次记在尝试记录的 `febio_args` 里。`SESSION` 须在 `STORE` 之外、尚未存在，且求解工作子目录的全路径为纯 ASCII。`PROFILE` 为 `legacy-v1` 或配置 JSON 文件；`--threads` 为正整数，默认 `4` 并按本机 CPU 数截顶。创建成功后，推进、清档、核验与导出都不再需要 `STORE`。

```text
# real output: the synthetic scene of tests/t47_session.py and FEBio 4.13; files in examples/t47/
asrp session create cffbde0a8e8c1c4e5177fed4ce30860b31973dca481064d494e94162f4575629 --store store --expect-store-id ea0ba2b9-f9e2-4c09-bf0a-a306b010068b --profile profile.json --out session_01 --threads 1
# exit 0, stdout:
{"build_id":"29cc0323da8509688542231fe9bb726d0a344fa6f97b5fb65f6cf4f7b08aa9e5","manifest":"session.json","revision":"cffbde0a8e8c1c4e5177fed4ce30860b31973dca481064d494e94162f4575629","session_id":"5ea73a05-9a3e-4368-bef1-5487e02527cd","store_id":"ea0ba2b9-f9e2-4c09-bf0a-a306b010068b","warnings":[]}
```

可能遇到的拒绝：
- `usage`：缺少必填参数或选项语法错误（退出 `2`）。
- `missing`：`STORE`、`store.json`、版本清单、被引用的 blob、`--profile` 文件或 FEBio 可执行文件缺失。
- `store_mismatch`：`--expect-store-id` 与 `store.json#/store_id` 不符。
- `unsupported_format`：场景格式不是 `asrp-scene/2`（`scene.json#/format_version`），或配置、四面体网格格式不受支持。
- `digest_mismatch`：场景版本或被引用的 blob 摘要不符。
- `conflict`：`--out` 已存在。并发创建同一目录只有一个成功，其余报 `conflict`。
- `unsupported`：建造配置选中的几何、拓扑或材料不受当前建造支持。
- `invalid`：`REVISION` 不是 64 位小写十六进制、`--threads` 不是正整数、`--out` 在库内、路径含非 ASCII 或太长（会话里最深的文件路径会超过 Windows 的 259 个字符；`--out` 本身的全路径须不超过 100 个字符）、`--profile` 字段非法、`--settings` 和版本的 `session_defaults` 都没有 `substeps_per_frame`（位置 `--settings`），`--settings` 文件写了 `motion_between_frames` （位置 `<文件>#/motion_between_frames`）或按 2.4 非法，版本的 `solver` 下仍带这三项（位置 `scene.json#/solver/<键>`），或其他必填声明、绑定非法，或清单仍含旧键 `display_binding`。
- `io`：读写或安装会话目录发生文件系统错误。

#### `asrp session advance`

```console
asrp session advance SESSION --parent {root|STATE} --segment FILE [--timeout SECONDS]
```

从显式指定的父状态推进一个运动段（`asrp-segment/1`，见 3.1）。`--parent` 必填，绝不默认取 `current.json`：传 `root` 从中性初态开始一棵新的根状态（回中性重走也传 `--parent root`）；传已发布的状态 ID 则从该状态续算，同一父状态可分叉出多个子状态。`--timeout` 是单次尝试的超时秒数（正有限数，默认 `3600`）。本命令没有 `--keep-xplt`。

显式推进期间进度写在 `SESSION/work/active.json`（见 3.2）。按 Ctrl+C 取消时终止求解子进程树并返回 `cancelled`（退出 `2`）。

成功规则：
- **先复用**：命令先算出状态身份（3.2）。同一父状态、同一有效输入的子状态若已发布且全部已发布文件校验完整，直接复用并更新 `current.json`，返回 `reused: true`，不重新求解，也不看父状态的续算缓存；所以父缓存被 `clear-archive` 清掉以后，重发已完成的请求仍然成功。同身份状态已存在但损坏则拒绝，绝不覆盖。
- 没有这样的子状态时才需要父状态的续算缓存：存档与 plot 文件须同时存在且与 `state.json#/cache` 的记录一致，否则见下表。
- 根段发布绝对帧 `0..end_frame`；子段发布 `parent_end_frame + 1 .. end_frame`，父末帧仍归父状态。
- 动手前按顺序核对：`SESSION` 的全路径只含 ASCII 且不超过 100 个字符（与 `session create` 的 `--out` 同一条规则，会话目录搬走后可能不再满足，要在求解之前拒绝，不能算完才在发布时撞上 Windows 路径上限）；`session.json` 的格式；提交规则 `policy`；读取并核验建造；封存摘要（见 3.2 的“会话封存”）；建造 ID；锁定的求解环境；父状态。`advance` 与 `clear-archive` 在这几步上顺序相同：格式、`policy`、读建造、封存、建造 ID，`clear-archive` 再核目标状态。两者对 `policy` 的要求不同：`advance` 只推进锁 `asrp-session-checks/2` 的会话，`clear-archive` 收本程序能读的 `/1` 和 `/2`。
- 求解器输入在启动前按计划回核；结束后对全部原始文本记录（取整、去重与挑帧之前）做硬门核对。新续算档只在满足下面四条时才接受：FEBio 正常结束；日志里的“converged at”时刻都是有限数（`nan`、`inf` 是 `solver_failed`，位置 `model.log`，与读不出来的时刻同样处理）且不递减（相等允许，往回走才拒绝：FEBio 只打印 6 位有效数字，大的绝对时间上健康的相邻步会打印出同一个时刻，实测三个相邻步都打印 `10000`）；最后收敛时刻等于计划末时，按日志的打印精度判（6 位有效数字：记录文本等于计划末时按 6 位有效数字写出的文本，或与之相差不超过该文本末位的半个单位）；日志在最后收敛步之后确有最终写档记录，且写出的存档文件通过对 FEBio 存档的结构核对（见 3.2 的“续算缓存”）。
- 求解失败时 `solver_failed` 的消息是日志里 FEBio 自己报的原因（如“负雅可比”；没有具体错误框则报停止原因不可用），不是一句笼统的“没有正常结束”；日志读法认得的其他具体失败也一样把原因写进消息，例如正常结束却写着 `No contact pairs found` 时，消息说 “No contact pairs found”（接触对为空）；位置仍是 `model.log`。
- 全部适用的硬检查通过后，整目录原子发布到 `SESSION/states/<state_id>/`，再原子更新 `SESSION/current.json`。若唯一异常是只需报告的体积比，或重力下垂偏离估计（`sag_outside_estimate`，见 3.1），仍发布状态，并在 `checks.json` 记录明细，在 stdout 的 `warnings`（警告代码字符串的数组）里给出警告代码。
- 检查策略 `asrp-session-checks/2`（[07 检查 (d)](../07-validation.md)，逐单元判）下只需报告的体积比是高于 `2.0` 的两种：生成网格的开口尖端单元（`volume_ratio_at_tip`）和没有尖端标记的网格（T-57 以前的细网格与格子）上的单元（`volume_ratio_unmarked_mesh`）。低于 `0.5`、生成网格尖端以外高于 `2.0` 拒绝提交（下表 `invalid`）；`0.5` 和 `2.0` 本身通过。
- 每个对象每种体积比警告一条，字段：`code`、`object_id`、`count`（越界的单元×帧数）、`tets`（越界的单元数）、`worst`（体积比最大的那个，并列取帧最小、再取序号最小：`object_id`、`tet` 网格内从 0 起的四面体序号、`element` 单元编号、`frame` 绝对帧、`ratio`）、`examples`（按帧、序号升序的前 100 个，字段同 `worst`）、`over_limit_rest_volume_mm3`（越界单元的静止体积之和，`mm³`）、`volume_basis`（`"rest"`）、`expected`（`[0.5, 2.0]`）。锁 `/1` 的旧会话（只读，见 3.2）越出 `[0.5, 2.0]` 记的是 `volume_ratio_out_of_range`。

```text
# real output: the synthetic scene of tests/t47_session.py and FEBio 4.13; files in examples/t47/
# 1. root segment (gravity settle, examples/t47/root_gravity.json)
asrp session advance session_01 --parent root --segment root_gravity.json
# exit 0, stdout:
{"parent_state_id":null,"results":"states/b9b0fc525a518cafa8d0b8f93781bfe731bc5fc4292cd281ed7a8f5f7f52d7e6/results.json","results_sha256":"da6ddba32ae036b89a474f0125fbe2edb76b9029d3733b9cef87fb8869865be7","reused":false,"session_id":"5ea73a05-9a3e-4368-bef1-5487e02527cd","state_id":"b9b0fc525a518cafa8d0b8f93781bfe731bc5fc4292cd281ed7a8f5f7f52d7e6","warnings":[]}

# 2. child segment from the root state (examples/t47/child_move.json)
asrp session advance session_01 --parent b9b0fc525a518cafa8d0b8f93781bfe731bc5fc4292cd281ed7a8f5f7f52d7e6 --segment child_move.json --timeout 600
# exit 0, stdout:
{"parent_state_id":"b9b0fc525a518cafa8d0b8f93781bfe731bc5fc4292cd281ed7a8f5f7f52d7e6","results":"states/5069c649ad12f744bdb64cebe9cc268236ed7fa96c74924cedc7482cd5ecd5d6/results.json","results_sha256":"f0fb62689cccede495e22f3e3f5645ac5497e2d1a5f334ee30443684310e499d","reused":false,"session_id":"5ea73a05-9a3e-4368-bef1-5487e02527cd","state_id":"5069c649ad12f744bdb64cebe9cc268236ed7fa96c74924cedc7482cd5ecd5d6","warnings":[]}

# refusal: the child's landmark channel pulled back to zero at the seam (examples/t47/child_bad.json)
asrp session advance session_01 --parent 5069c649ad12f744bdb64cebe9cc268236ed7fa96c74924cedc7482cd5ecd5d6 --segment child_bad.json
# exit 1, stderr:
{"actual":[0.0,0.0,0.0],"at":"child_bad.json#/landmarks/lm_a/0","code":"invalid","expected":[0.0,0.3,0.0],"message":"Seam mismatch for 'lm_a'"}
```

可能遇到的拒绝：

| 代码 | 退出码 | 情形与 `at` 位置 |
|---|---|---|
| `usage` | `2` | 缺少必填参数或选项语法错误（`at` 为 `null` 或选项名） |
| `cancelled` | `2` | 状态发布前收到取消信号（`at` 为 `null`）；父状态与 `current.json` 不变，诊断留在 `work/` |
| `session_busy` | `1` | 另一写入者持有会话写锁（`at` 为 `.writer.lock`） |
| `missing` | `1` | `SESSION`、`session.json`、`--segment` 文件、锁定的 FEBio 程序缺失；合法的 64 位十六进制 `--parent` 在会话中未发布（`--parent`）；父状态或建造缺少必需文件 |
| `unsupported_format` | `1` | `session.json#/format`、`state.json#/format`、`build.json#/format` 或 `<segment>#/format` 不受支持 |
| `unsupported` | `1` | 会话锁定的提交规则本程序不认识（`session.json#/policy`，`advance` 与 `clear-archive` 都在求解或移除之前拒绝，不按本程序自己的规则代判），或是只读不推进的 `asrp-session-checks/1`（`session.json#/policy`，`actual` 为锁定的策略，消息提示重建会话（re-create the session），求解之前拒绝，什么都不写）；本段相邻两帧的计划时刻按 9 位有效数字写出后相同，记录无法区分（`<segment>#/end_frame`，求解前拒绝；只看写出的文本是否相同，文本不同就不拒绝，例如 1 fps 下第 100000000 帧与第 100000001 帧写作 `100000000` 与 `100000001`） |
| `digest_mismatch` | `1` | `session.json`、`build.json#/build_id`、建造成员、父状态或已存在的同身份状态的 `state_id` 与已封存成员摘要不符；`session.json` 的封存摘要与它所封存的成员（锁定的求解设置、输出计划、提交规则、建造身份）不符，或缺了其中任一成员，即创建之后有人改过或删去这些成员（`session.json#/solver_settings`，求解之前拒绝，不运行、不发布）；或父状态续算缓存的文件存在但大小或 SHA-256 与记录不符（`state.json#/cache/archive` 或 `state.json#/cache/plot`） |
| `environment_mismatch` | `1` | 本机 FEBio 程序名或 SHA-256、实际线程数、线程环境变量与创建会话时锁定的不符（`session.json#/solver_settings/environment/<key>`） |
| `recompute_required` | `1` | 需要续算缓存而存档或 plot 文件缺失（`state.json#/cache/archive` 或 `state.json#/cache/plot`）；需从仍有缓存的祖先或根重新计算 |
| `solver_failed` | `1` | 求解超时（`--timeout`）；FEBio 无法载入父档；异常退出、日志出现错误终止（消息是日志里 FEBio 报的原因）或 `No contact pairs found`（消息写明这一原因）；日志的收敛时刻不是有限数（`nan`、`inf`）或往回走（后一个小于前一个）；最后收敛时刻未达计划末时（按 6 位有效数字的打印精度判，容差为末位半个单位）；最后收敛步之后缺少最终写档记录；或写出的存档文件不是 FEBio 存档（结构核对不过，不发布，位置 `model.log`） |
| `invalid` | `1` | `--parent`、`--timeout` 非法；`SESSION` 的全路径含非 ASCII 字符或超过 100 个字符（`SESSION`，求解之前拒绝）；会话或父状态身份结构矛盾；段输入未过校验（见 3.1 的表，接头不符填 `actual` 和 `expected`）；启动前读回的求解输入与计划不符（`model.feb`，消息指出元素）；原始记录未过硬门（数量、时间不严格递增、时刻不等于计划的绝对帧时间（按打印精度判：记录里的时间文本必须等于计划时刻按 9 位有效数字写出的文本，或与之相差不超过该文本末位的半个单位）、末时不对、节点 ID 缺重错、行截断或有多余尾行、非有限值，位置 `<文件>#/records/<i>/time` 或 `<文件>#/records/<i>/rows`（`<文件>` 是出错的那份文本：`positions.txt`，对照谱系还有 `velocities.txt`、`stresses.txt`））；物理必做检查失败（硬粘连 `b` 或有效弹簧锚 `b2` 误差 `>= 0.001 mm`，`gravity` 根段的重力下垂不超过估计的 `1e-6` 倍的检查 `c`（偏离估计但不为零只是警告，见 3.1），检查 `d`：四面体倒置、零体积或非有限，体积比低于 `0.5`，或生成网格上开口尖端以外的单元高于 `2.0`（后两种的 `actual` 为 `{tet, element, frame, ratio}`，指出最差的那个越界单元：网格内从 0 起的四面体序号、单元编号、绝对帧、体积比；规则见 [07 检查 (d)](../07-validation.md)），位置 `checks.json#/objects/<object_id>/checks/<b,b2,c,d>`）；受驱的绑定表面无流、空流或控制未生效（`checks.json#/surfaces/<surface_id>/layers/final`；受驱指控制值加到基底后至少改变一个 float64 坐标，加上去任何坐标都不变的残差不算，见 [会话与结果](sessions-and-results.md) 第 3 节“分层边界”） |
| `io` | `1` | 文件系统错误（指向出错路径）。状态目录已发布而更新 `current.json` 失败时，`at` 为 `current.json`，`actual` 为已发布的 `state_id`；重发同一请求即复用该状态并推进指针 |

#### `asrp session clear-archive`

```console
asrp session clear-archive SESSION --state STATE
```

在会话写锁下核验会话与目标状态身份，移除该状态的续算缓存（`cache/` 内的存档与配对 plot 文件）。移除任何东西之前，按与 `advance` 相同的顺序核对：`session.json` 的格式、`policy`（本程序能读的 `asrp-session-checks/1` 与 `/2` 都可清档，另一个值是 `unsupported`，位置 `session.json#/policy`；缺失按封存不符算）、读建造、`session.json` 的封存、建造 ID，再核 `state.json` 的格式和状态身份（身份结构、摘要等于 `--state`、`session_id` 一致）；任何一项不过就拒绝，`cache/` 原样保留。清除不核对缓存文件的摘要：缓存损坏时，清除就是补救办法。目录里有任何东西被移除时返回 `removed: true`，缓存已空或已清过再次调用仍成功并返回 `removed: false`。操作不改 `results.json` 的任何字节、不改 `state_id`、不改 `state.json`，也不动 `current.json`。清理后该状态仍可 `results inspect`、`results export-playback` 与 `results export-state`；以它为 `--parent` 且没有已发布的同输入子状态时，`advance` 报 `recompute_required`。

```text
# real output: the synthetic scene of tests/t47_session.py and FEBio 4.13; files in examples/t47/
asrp session clear-archive session_01 --state b9b0fc525a518cafa8d0b8f93781bfe731bc5fc4292cd281ed7a8f5f7f52d7e6
# exit 0, stdout:
{"removed":true,"session_id":"5ea73a05-9a3e-4368-bef1-5487e02527cd","state_id":"b9b0fc525a518cafa8d0b8f93781bfe731bc5fc4292cd281ed7a8f5f7f52d7e6"}
```

可能遇到的拒绝：
- `usage`：缺少必填参数或选项语法错误（退出 `2`）。
- `session_busy`：另一写入者持有 `.writer.lock`。
- `missing`：`SESSION`、`session.json` 缺失，或合法的 64 位十六进制 `--state` 在会话中未发布（`--state`）。
- `unsupported_format`：`session.json#/format`、`state.json#/format` 或 `build.json#/format` 不受支持。
- `unsupported`：会话锁定的提交规则本程序不认识（`session.json#/policy`，什么都不删）；锁 `asrp-session-checks/1` 的会话照常清档。
- `digest_mismatch`：会话、建造或目标状态的记录摘要不符（不含缓存文件内容）；`session.json` 的封存与它封存的成员不符，或缺了其中任一成员（`session.json#/solver_settings`，什么都不删）。
- `invalid`：`--state` 不是 64 位小写十六进制，或状态记录的 `session_id`、身份结构非法。
- `io`：删除缓存发生文件系统错误（如文件被占用）。

#### `asrp session list-states`

```text
asrp session list-states SESSION
```

核对会话、当前指针和目录对应的状态身份。返回 `session_id`、`current_state_id`、
按状态 ID 排序的 `states`，每项有 `state_id`、`parent_state_id`、实际发布的 `start_frame` 与 `end_frame`。
缺父时列出原父 ID 与 `missing_parent_ids`，允许多根和空树。
状态身份、指针、会话归属或树结构矛盾报错；发布竞态无法读取一致快照时提示重试。
拒绝码：会话、其 `session.json` 或 `states/` 不存在为 `missing`；`session.json` 的封存摘要不符为 `digest_mismatch`（同 2.9）；`session.json` 不是 `asrp-session/1` 为 `unsupported_format`；`states/` 本身或其中有文件或链接、目录名不是其状态身份的摘要、`parent_state_id` 既非 `null` 也非 64 位十六进制、状态属于别的会话或别的建造、`input.json` 不是 JSON 对象、父链成环、当前指针不指向本会话的状态都是 `invalid`；帧范围取自身份绑定的 `input.json`，它与 `state.json#/identity/input_sha256` 不符为 `digest_mismatch`（`at` 为 `states/<state_id>/input.json`）；缺 `SESSION` 为 `usage`（退出码 2）。
尝试目录不算状态，无缓存也可列出。推进和清档都在会话锁内收拾上一次失败或中断的私有尝试，见 [会话与结果](sessions-and-results.md) 第 1 节。

### 2.10 `asrp results export-state`

```console
asrp results export-state RESULTS --out OUT [--expect-sha256 SHA]
```

把单个会话状态（或已导出的状态包）打包成自包含的只读目录 `OUT`（相对路径按当前目录解析）。`RESULTS` 是 `results.json` 或其所在目录，只接受 `subject.kind` 为 `session_state` 或 `session_state_export` 的清单；`--expect-sha256` 核对输入清单的规范摘要。

包内有：包内相对路径的 `results.json`（`subject.kind` 为 `session_state_export`，`continuable` 为 `false`，`absent_reason` 为 `exported_state`）、该状态全部可用层的 float64 `.npy` 数组（字节不变）、实际引用的原序静止参考面，以及清单 `evidence` 列出的文件（`segment.json`、`samples.json`、`checks.json`、`attempt.json`、`state.json`；`state.json` 已含状态身份）。包内没有父状态目录、整份 `build/`、写锁、续算缓存和派生 `.pc2`，也没有 `source-results.json` 与 `state-identity.json`。导出不需要场景库、写锁或任何续算缓存；导出后可脱离原会话搬移，直接用于 `results inspect` 与 `results export-playback`。`--out` 已存在且是同一状态、通过全闭包校验的同一个包时，幂等成功。

stdout 的 `results_sha256` 是新包自己的清单摘要，可直接交给 `results inspect OUT --expect-sha256`；`source_results_sha256` 是该状态的原清单摘要。导出一个状态包得到同样的包摘要，并原样重复最初的 `source_results_sha256`。

```text
# real output: the synthetic scene of tests/t47_session.py and FEBio 4.13; files in examples/t47/
asrp results export-state session_01/states/5069c649ad12f744bdb64cebe9cc268236ed7fa96c74924cedc7482cd5ecd5d6/results.json --out %CD%/exported_child --expect-sha256 f0fb62689cccede495e22f3e3f5645ac5497e2d1a5f334ee30443684310e499d
# exit 0, stdout:
{"manifest":"results.json","results_sha256":"c8d0e1818ff515ae05f48996848029019a374ff473676d73e61731566b0e3a83","source_results_sha256":"f0fb62689cccede495e22f3e3f5645ac5497e2d1a5f334ee30443684310e499d","state_id":"5069c649ad12f744bdb64cebe9cc268236ed7fa96c74924cedc7482cd5ecd5d6"}
```

可能遇到的拒绝：
- `usage`：缺少必填参数或 `--expect-sha256` 不是 64 位小写十六进制（退出 `2`）。
- `missing`：`RESULTS` 或任一被引用的静止面、数组或证据文件缺失。
- `unsupported_format`：输入清单格式不是 `asrp-results/1`（`results.json#/format`），或 `subject.kind` 不是 `session_state` / `session_state_export`（`results.json#/subject/kind`）。
- `digest_mismatch`：输入清单与 `--expect-sha256` 不符、源文件、静止面或数组摘要不符，或已存在的 `--out` 内文件损坏。
- `conflict`：`--out` 已存在但非普通目录、文件集合不符、含符号链接/联接点，或属于另一个状态的包。
- `invalid`：源清单校验失败、路径越界、表面原序身份不符，或 `--out` 路径非法。
- `io`：读写或安装导出目录发生文件系统错误。

## 3. 文件格式与示例

结果数组的身份、字段来源、时间与几何约定见 2.5 和 3.2。回放收据是按 2.6 生成的派生记录。

### 3.1 段输入文件 `asrp-segment/1`

段文件是严格 UTF-8 JSON：禁止重复键，禁止 `NaN` / `Infinity` / `-Infinity`，每层对象的键集都是严格的（未知键一律拒绝，包括尚未开放的步长覆盖键 `step`）。数据按逐帧稠密数组给出，帧号为绝对整数帧，单位固定为 `mm`、`N`、`MPa`、`s`。

| 字段 | 必填 | 类型与约束 |
|---|---|---|
| `format` | 是 | 固定字符串 `"asrp-segment/1"` |
| `fps` | 是 | 有限正数（拒绝布尔值），与会话建造的 `fps` 相差不超过 `1e-9` |
| `start_frame` | 是 | 非负整数（拒绝布尔值）。根段必须为 `0`；子段必须等于父状态最后发布的绝对帧 |
| `end_frame` | 是 | 非负整数（拒绝布尔值），严格大于 `start_frame`。根段可以少于 14 帧 |
| `initialization` | 根段必填；子段禁止出现 | 严格键集对象，只有两种写法：`{"kind":"gravity","settle_until_frame":N}`（`N` 为整数，`1 <= N <= end_frame`，拒绝布尔值）或 `{"kind":"non_neutral"}`（不得带 `settle_until_frame`） |
| `interpolation` | 否 | `"linear"`（默认）或 `"smooth"`。只影响本段，不改写历史；不读场景旧的插值声明 |
| `drivers` | 是（没有驱动时写 `{}`） | 对象：驱动的 `channel`（ASCII 字符串）→ 长度为 `end_frame - start_frame + 1` 的数组；每行 16 个有限数字，表示行优先的 4×4 刚体齐次变换 `[r00,r01,r02,tx, r10,r11,r12,ty, r20,r21,r22,tz, 0,0,0,1]`，世界坐标，几何 `mm`，Z 向上。行的合法性由共享的刚体矩阵规则判定（各元素允许 `1e-6` 的舍入）。通过校验的行只换算一次成**有效位姿**：3×3 部分换成最近的真旋转，末行置为精确的 `0,0,0,1`，平动不变；初始化判定、接头比较、状态身份、取样、求解器和刚体表面的 `physics` 都用这同一个有效位姿。旋转交给 FEBio 时取有效旋转的轴角（转角 `0..180°`，半圈附近也精确），所以六位小数舍入的 179.9° 输入发出的仍是 179.9°；转角限制见下方“刚体转动” |
| `landmarks` | 是（没有控制时写 `{}`） | 扁平对象：landmark 通道键（ASCII 字符串，即各显示绑定蒙皮文件 `names` 里的名字，全场景不重名，不按表面分组）→ 长度为 `end_frame - start_frame + 1` 的数组；每行 `[dx, dy, dz]` 三个有限数字，表示相对静止面的世界位移，几何 `mm` |

可省元数据有 `title` 和 `source`。标题为单行且最多 34 字符。
转换器的来源对象含 `motion_sha256`、`table_sha256`、`motion_hint`（原件末三级相对路径）、`transitions`（匹配的过渡名）、`source_unit`、`bound_columns` 和 `unused_columns`。
列号从 0 开始，绑定项记通道和实际列，未用项记原组和列区间。未声明的来源键、坏摘要或坏列结构报 `invalid`。
键名：`source_unit` 为 `{"mm_per_scene_unit": 正数, "axes_from_source": 字符串}`；`bound_columns` 每项 `{"channel": 通道, "columns": [列, ...]}`；`unused_columns` 每项 `{"group": 组前缀, "columns": [首列, 末列]}`（闭区间）；同一列在两项里出现即坏列结构。实验室原件的组前缀是 `oor`、`ooc_l`、`ooc_r`、`frontalis`。
它们留在原始段证据中，不进入有效输入、曲线或状态 ID。
格式标识声明本段采用上述固定单位，源单位不明的输入应在转换时拒绝。

数组第 `0` 行对应 `start_frame`（接头帧，根段即第 `0` 帧），第 `i` 行对应绝对帧 `start_frame + i`，时刻 `t = (start_frame + i) / fps`。`interpolation` 只决定交给求解器的刚体曲线在整数帧之间怎样取值；landmark 值只在整数帧上按给定值使用。

**根段规则（`--parent root`）**：
- 第 `0` 帧每个声明的直接刚体通道都必须是单位矩阵 `[1,0,0,0, 0,1,0,0, 0,0,1,0, 0,0,0,1]`（省略的直接刚体通道整段取单位矩阵）。landmark 通道在第 `0` 帧和沉降窗内都可取任意值，可非零。
- `kind: "gravity"`：从第 `0` 帧到第 `settle_until_frame` 帧（含两端），所有声明的刚体通道每帧都必须是单位矩阵；第 `settle_until_frame + 1` 帧起可以继续运动，所以一条根段可以走完沉降再走完整条轨迹。重力合理性检查 `c` 在 `settle_until_frame` 求值，对每个组织的每张显示面各判一次。估计值 `expected_sag`（`ρ|g|kL²/2E`）是**一端固定的悬臂**估计，用实测下垂 `s`（沿重力方向的平均下移）与估计 `e` 之比 `s/e` 判定：
  - `s <= 1e-6 × e`（含逆着重力移动）：重力没有可见作用，拒绝，`invalid`，位置 `checks.json#/objects/<object_id>/checks/c`，消息说明并提示加长窗口。
  - `1e-6 × e < s` 且 `s/e` 在 `[0.1, 10]` 之外：状态**照常发布**，在 `checks.json#/warnings` 记警告 `sag_outside_estimate`（元素带 `code`、`object_id`、`surface_id`、`actual`（实测 `s`，mm）、`expected`（估计 `e`，mm）、`ratio`（`s/e`）、`band`（`[0.1, 10.0]`）和一句说明：估计假定一端固定，被多处支承的组织下垂小于估计是正常的），stdout 的 `warnings` 与清单 `status.warnings` 同样列出该代码。
  - `s/e` 在 `[0.1, 10]` 之内：通过，无警告。

  这样改的原因：真实 FEBio 上四面被托住的立方体只下垂估计的 `0.026` 倍，箱形夹具 `0.018` 倍；按悬臂估计硬拒绝，整脸里被骨骼或相邻组织承托的组织会被误拒。估计之外的部分不变：沉降窗不足以取样（帧数不够）、重力为零、没有不受粘连约束的顶点、算不出自由长度时 `c` 记为不适用并写明原因，不拒绝。“已沉稳”（组织逐帧位移已经很小）只记录，不拒绝。根段可以少于 14 帧，但每个 `gravity` 根段都要评 `c`：下垂为零的根段进不了会话。“已沉稳”只是写进状态记录的一个标志，由真实静止检查决定，不是门槛。
- `kind: "non_neutral"`：没有纯重力沉降窗，段内至少要有一个声明的刚体通道的**有效位姿**离开单位姿态，否则拒绝（`invalid`，位置 `<segment>#/initialization`，消息说静止的根段要用 `gravity`）。判定看有效位姿，所以只有末行偏离 `0,0,0,1` 的行不算运动。检查 `c` 记为不适用并写明原因，状态永不标“已沉稳”。

**子段规则（`--parent STATE`）**：
- **显式通道的接头**：`drivers` 或 `landmarks` 里显式给出的通道，第 `0` 行必须与父状态封存的末值一致：平动与 landmark 各分量相差 `<= 1e-9 mm`，3×3 旋转各元素相差 `<= 1e-9`。不符以 `invalid` 拒绝，指向该通道第 `0` 行，并填 `actual` 与 `expected`。通过检查的第 `0` 行在计入状态身份和取样之前，先换成父状态封存的末值，所以只在容差内不同的两个请求是同一个状态。
- **省略的通道保持**：建造已声明而本段没有列出的通道，整段保持父状态末值。
- **回零**：合法回零要显式给出该通道，第 `0` 行等于父状态末值，从第 `1` 行起回到单位姿态或 `[0,0,0]`。父状态末值非零时把显式通道第 `0` 行写成单位姿态或 `[0,0,0]`，是接头不符，直接拒绝。
- **派生（blend）刚体通道**：不得在 `drivers` 中显式给出（一律拒绝）。它们按继承后的有效直接轨道计算；父段移动过某个参考驱动而子段省略它时，派生通道仍按父段保持的有效位姿算。
- **未知通道**：键名不在当前建造声明中的通道，仍须满足数组长度和格式。每一行都精确为单位矩阵（`drivers`）或精确为 `[0,0,0]`（`landmarks`）的忽略，列在 `attempt.json#/ignored_channels`（`{"drivers": […], "landmarks": […]}`），不进入 `state_id`；任何一行非单位或非零就拒绝，指向首个非法行并写出通道名。
- **未求解对象上的绑定通道**：属于 `base: "physics"` 绑定、而所属对象未在本建造中求解的 landmark 通道，任何一行非零就在求解前拒绝（`invalid`，位置 `<段文件>#/landmarks/<键>/<行>`，消息写 `object_not_solved`）；全零或省略照常，这张表面的 `final` 与 `physics` 都不可用，原因 `object_not_solved`。
- **没有权重的绑定通道**：某个 landmark 通道在自己绑定的蒙皮文件里整列权重为零（推不动任何顶点），段里给了非零行，就在求解前拒绝（`invalid`，位置 `<段文件>#/landmarks/<键>/<行>`，消息写该通道在表面上没有权重）；这是“驱动了通道却没有生效”的一种，提前到求解前发现。

**插值**：
- `linear`（默认）：相邻整数帧之间按时间线性插值。
- `smooth`：只用本段 `start_frame..end_frame` 的帧做单调三次 Hermite 插值，两端用单侧斜率，不重新拟合父段历史，也不承诺接头处控制速度连续；写给 FEBio 的曲线在每个生效子步取 `4` 个采样点。

**刚体转动**：FEBio 收到的转动是每个刚体三条转动向量分量曲线（轴 × 转角，`rad`，相对静止位姿），帧间按上面的插值方式逐分量取值。所以：
- 每帧的转动向量取有效旋转的主值：转角 `0..180°`，轴取右手方向。转角与 `180°` 相差不到 `1e-9 rad` 时视作正好半圈，轴的正负取与上一帧转动向量夹角较小的一侧（上一帧在子段第 `0` 行是父状态的末值）。
- 相邻两帧的转动向量之差的模必须小于 `180°`（`π rad`），否则以 `invalid` 拒绝，指向后一帧那一行。原因：转动越过半圈时主值转动向量会翻到反方向，逐分量插值会让刚体在两帧之间往回甩近一整圈，而不是走过越界的那一小段。一帧之内从静止转到正好半圈（两侧一样近，方向不定）也落在这条之内被拒绝；要到半圈，分几帧转过去。
- 派生（blend）刚体通道按比例缩放参考驱动（相对其基准）的转动；这个转动到了半圈时缩放方向不定，同样以 `invalid` 拒绝，指向参考驱动在段文件里的那一行；参考驱动省略时指向基准驱动那一行，两者都省略时指向派生通道自己的行（派生通道本身不能写进段文件）。
- 这条规则取代旧的“相对静止转角接近 `180°`（超过 `180° − 0.057°`）一律拒绝”：旧限制来自旧换算公式用转角的正弦去除反对称部分，在半圈附近数值不稳，不是 FEBio 的限制。普通运行与显式会话共用同一换算。

下面四个例子说明格式，帧数取得很短；真实的 `gravity` 根段窗口要长到重力在组织上看得出作用，否则被检查 `c` 拒绝（下垂为零）或带 `sag_outside_estimate` 警告发布。通道名 `jaw01`、`oor_01` 取自场景。

例 1，重力沉降根段 `root_gravity.json`（省略刚体通道，取单位姿态；landmark 在第 2 帧非零；发布绝对帧 `0, 1, 2`）：

```json
{
  "format": "asrp-segment/1",
  "fps": 30.0,
  "start_frame": 0,
  "end_frame": 2,
  "initialization": {
    "kind": "gravity",
    "settle_until_frame": 2
  },
  "interpolation": "linear",
  "drivers": {},
  "landmarks": {
    "oor_01": [
      [0.0, 0.0, 0.0],
      [0.0, 0.0, 0.0],
      [0.0, 0.0, 0.5]
    ]
  }
}
```

例 2，承接例 1 的子段 `child_move.json`（第 `0` 行与例 1 末帧 `2` 衔接；发布绝对帧 `3, 4`）：

```json
{
  "format": "asrp-segment/1",
  "fps": 30.0,
  "start_frame": 2,
  "end_frame": 4,
  "interpolation": "linear",
  "drivers": {
    "jaw01": [
      [1.0, 0.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0, 1.0],
      [1.0, 0.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0, 1.0, -1.0, 0.0, 0.0, 0.0, 1.0],
      [1.0, 0.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0, 1.0, -2.0, 0.0, 0.0, 0.0, 1.0]
    ]
  },
  "landmarks": {
    "oor_01": [
      [0.0, 0.0, 0.5],
      [0.0, 0.0, 1.0],
      [0.0, 0.0, 1.5]
    ]
  }
}
```

例 3，承接例 2 的子段 `grandchild_hold_and_return.json`（省略 `jaw01`，保持 `tz = -2.0 mm`；`oor_01` 从接头值合法回零；省略 `interpolation`，取默认 `linear`；发布绝对帧 `5, 6`）：

```json
{
  "format": "asrp-segment/1",
  "fps": 30.0,
  "start_frame": 4,
  "end_frame": 6,
  "drivers": {},
  "landmarks": {
    "oor_01": [
      [0.0, 0.0, 1.5],
      [0.0, 0.0, 0.75],
      [0.0, 0.0, 0.0]
    ]
  }
}
```

例 4，非中性初始化的根段 `root_non_neutral.json`（第 `0` 帧刚体为单位姿态，段内离开中性；发布绝对帧 `0, 1, 2`）：

```json
{
  "format": "asrp-segment/1",
  "fps": 30.0,
  "start_frame": 0,
  "end_frame": 2,
  "initialization": {
    "kind": "non_neutral"
  },
  "drivers": {
    "jaw01": [
      [1.0, 0.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0, 1.0],
      [1.0, 0.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0, 1.0, -0.5, 0.0, 0.0, 0.0, 1.0],
      [1.0, 0.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0, 1.0, -1.0, 0.0, 0.0, 0.0, 1.0]
    ]
  },
  "landmarks": {}
}
```

**段输入的拒绝位置**（格式不符用 `unsupported_format`，其余都是 `invalid`；通道名含 `/` 或 `~` 时按 JSON Pointer 转义；`<segment>` 是输入文件名）：

| 坏输入 | 错误码 | `at` |
|---|---|---|
| 非 UTF-8、语法非法、重复键或含 `NaN`/`Infinity` | `invalid` | `<segment>` |
| `format` 不是 `"asrp-segment/1"` | `unsupported_format` | `<segment>#/format` |
| 顶层未知键（含 `step`） | `invalid` | `<segment>#/<key>` |
| `fps` 非有限正数、是布尔值，或与建造 `fps` 相差超过 `1e-9` | `invalid` | `<segment>#/fps` |
| `start_frame` / `end_frame` 非整数、是布尔值、`end <= start`，根段起点非 `0`，或子段起点不等于父末帧 | `invalid` | `<segment>#/start_frame` 或 `<segment>#/end_frame` |
| `interpolation` 不是 `"linear"` / `"smooth"` | `invalid` | `<segment>#/interpolation` |
| 根段缺 `initialization`、子段带 `initialization`、`kind` 未知、子键非法、`settle_until_frame` 越界，或 `non_neutral` 根段所有刚体的有效位姿都保持单位姿态 | `invalid` | `<segment>#/initialization` 或 `<segment>#/initialization/<key>` |
| `gravity` 根段在 `0..settle_until_frame` 内某个刚体非单位姿态，或任一根段第 `0` 帧刚体非单位姿态 | `invalid` | `<segment>#/drivers/<channel>/<i>` |
| `drivers` 或 `landmarks` 缺失或不是对象 | `invalid` | `<segment>#/drivers` 或 `<segment>#/landmarks` |
| 通道数组行数不等于 `end_frame - start_frame + 1`，或显式给出派生（blend）刚体通道 | `invalid` | `<segment>#/drivers/<channel>` 或 `<segment>#/landmarks/<channel>` |
| 第 `i` 行不是合法的 4×4 刚体变换或三向量，或未知通道第 `i` 行非单位或非零 | `invalid` | `<segment>#/drivers/<channel>/<i>` 或 `<segment>#/landmarks/<channel>/<i>` |
| 子段显式通道第 `0` 行与父末值相差超过 `1e-9`（含误拉回零） | `invalid` | `<segment>#/drivers/<channel>/0` 或 `<segment>#/landmarks/<channel>/0`（填 `actual` 与 `expected`） |

### 3.2 会话文件、状态身份与会话结果清单

会话目录：
- `session.json`（`asrp-session/1`）：`session_id`、来源场景三元组（`store_id`、`revision`、`format`）、唯一一份 `build/build.json` 的路径与 `build_id`、锁定的 `solver_settings`（`values`、`sources`、`environment`，与 2.4 相同）、提交规则标识 `policy`（会话检查策略：新会话为 `asrp-session-checks/2`；本程序能读 `/1` 与 `/2`，只推进 `/2`，见 [会话与结果](sessions-and-results.md) 第 1 节“格式升级”）、输出计划 `output_plan`，以及创建时写下的封存摘要 `seal`。
  - **会话封存**：`seal` 是 `canonical({"build_id":…, "output_plan":…, "policy":…, "solver_settings":…})` 的 SHA-256，四个成员取 `session.json` 里的值，浮点数按仓库的规范 JSON 写法。`advance` 与 `clear-archive` 在动手之前（求解、复用、移除缓存之前）重算它：不等于 `seal` 就是 `digest_mismatch`，位置 `session.json#/solver_settings`，没有任何东西被写或被删。缺了任何一个被封存的成员（`build_id`、`output_plan`、`policy`、`solver_settings`）与改过一样，同样是 `digest_mismatch`、同一位置，不是没有位置的 `invalid`。顺序（`advance` 与 `clear-archive` 相同）：先判格式，再判 `policy`（`advance` 要 `asrp-session-checks/2`，`clear-archive` 要 `/1` 或 `/2`；不合是 `unsupported`，位置 `session.json#/policy`；`policy` 缺失按缺成员算封存不符），再读建造，再核封存，最后核建造 ID。原因：锁定的子步数等在创建后被手工改动，会让之后每个状态在“锁定设置”的名义下用另一套设置求解，而状态身份里记的还是原来那套。
- `build/`：会话内唯一一份 `asrp-build/2` 建造目录，含封存的静止参考面、显示绑定、粘连与编号表。
- `current.json`（`asrp-session-current/1`）：`session_id` 与当前状态 ID `state_id`（新建时为 `null`）。
- `.writer.lock`：单写者锁文件，只在 `advance` 与 `clear-archive` 期间持有操作系统字节锁。
- `states/<state_id>/`：已发布、不可变的状态目录：
  - `state.json`（`asrp-session-state/1`）：身份记录 `identity`（九个字段，见下）和 `cache`，不含 `results.json` 的摘要（摘要只单向引用：`results.json#/evidence` 按摘要列出 `state.json`，反过来没有；结果清单的摘要由 `session advance` 的输出报告，读者对文件本身计算）；`cache` 为 `{"archive":{"path","bytes","sha256"},"plot":{"path","bytes","sha256"}}`，在发布时写一次，之后不再改写（清档也不改），两个路径固定为 `cache/state.dmp` 与 `cache/state.xplt`。
  - `input.json`、`output_plan.json`：规范 JSON，分别是下面 `input_sha256`、`output_plan_sha256` 的原文。
  - `results.json`（`asrp-results/1`）、`checks.json`（逐对象 `b/b2/c/d` 与逐表面显示检查的报告，含 `applicable`、`passed`、`threshold`、`measurement`、`reason` 与警告明细）、`attempt.json`（含 `febio_args`）。
  - `segment.json`：首次被接受的原始段文件；`samples.json`（`asrp-segment-samples/1`）：封存的实际驱动样本，平动为 FEBio 长度（记 `febio_length`，除以 `physics_length_scale` 得几何 `mm`），转动为 `rad`，landmark 为几何 `mm`。
  - 求解输入 `model.feb`、日志 `model.log`、原始位置文本 `positions.txt`、结果数组目录 `streams/`。对照谱系的状态另有 `velocities.txt` 和 `stresses.txt`：根段输入用这三个名字请求输出，续算段继承。“全部节点”是根段输入 `Mesh/Nodes` 的全部编号（含刚体桩和弹簧端点），“全部单元”是全部可变形单元和弹簧单元（编号按 FEBio：`Mesh/Elements` 按文件顺序在前，弹簧单元接着编号），不含刚体桩单元：桩单元属于刚体，应力恒为零，而 FEBio 4.13 续算时请求它们的单元数据会崩溃（实测：只请求桩单元的续算段在第一个输出点访问冲突，去掉桩单元后正常）；应力每行六个分量，单位 MPa，第 `0` 帧不写。
  - `cache/`：续算缓存，存档 `state.dmp` 与配对的 plot 文件 `state.xplt`，成对生效，可清理。
- `work/`：活动或失败尝试的私有目录和进度文件 `work/active.json`。失败的尝试不进入 `states/`，也不会被当作已发布状态读取。

**进度文件 `work/active.json`**：`{"attempt_id", "phase", "last_frame", "end_frame"}`。`phase` 取 `preparing`、`solving`、`checking`、`publishing`；`last_frame` 在第一帧完成前为 `null`。成功发布后删除；复用已发布的同身份状态（含被杀在发布与指针之间后的恢复）成功时，也在写锁下删除上一个写入者留下的进度文件；失败或取消后保留，`phase` 为 `failed` 或 `cancelled`。

**续算缓存**：存档与 plot 文件是一对，两个文件都在且与 `state.json#/cache` 记录的大小、SHA-256 一致才可用于续算；写入缓存之前，存档先过一次对 FEBio 存档的结构核对（任何非空文件都算存档不行；核对的不变量，如文件头或长度关系，以真实 FEBio 4.13 写出的存档实测为准，由实现记在 [坑 24](../05-febio-pits.md#坑-24续算覆写父档路径会在中断重试后静默得到错帧结果)，实测没有稳定的不变量就如实写明），不过则 `solver_failed`、不发布；缺任何一个是 `recompute_required`，在但内容不同是 `digest_mismatch`，二者的位置都是 `state.json#/cache/archive` 或 `state.json#/cache/plot`。缓存不进状态身份，也不被 `results.json` 引用。

**状态身份 `state_id`** 是 64 位小写十六进制，等于下面九个字段的规范 JSON 的 SHA-256：

```text
state_id = sha256(canonical({
  version,             // 1
  scene,               // {format, store_id, revision} of the session's build
  session_id,
  parent_state_id,     // null for a root state
  build_id,
  input_sha256,
  settings_sha256,
  output_plan_sha256,
  policy               // "asrp-session-checks/2"
}))
```

- `scene` 是会话建造所基于的场景版本 `{format, store_id, revision}`，与 `session.json#/scene` 相同。身份因此覆盖场景版本：两个读者都从这里（不从被核验的清单）取 `results.json#/scene`，状态包由此自证场景。
- `session_id` 在 `session create` 时随机生成，所以 `state_id` 只在一个会话内是键：两个会话做同样的计算得到不同的 `state_id`，跨会话比较等价性要比结果摘要。
- `input_sha256` 是 `input.json` 字节的 SHA-256。`input.json` 记录有效输入：帧区间（`start_frame`、`end_frame`）；完整的 `initialization` 对象（含 `settle_until_frame`）；`interpolation`；每帧全部直接与派生刚体变换（无损，不论该刚体是否产生求解器曲线）；每帧全部已绑定的 landmark 控制值；实际送入 FEBio 的驱动曲线采样点和必达时间表。原始段文件及标题和来源只留作证据，不进入 `state_id`：调整 JSON 空白或键序、显式保持父末值还是省略通道、增删全零或全单位的未知通道，都不改变 `state_id`；改变 `settle_until_frame`，或移动一个没有求解器曲线的刚体面，则产生新的 `state_id`。有效输入里的数在计入身份和生成样本之前先把负零换成零（`-0.0` → `0.0`），所以把一个省略的中性通道显式写成 `[-0.0, 0, 0]` 也是同一个状态；原始段文件的字节照样留作证据。
- `settings_sha256` 是 `canonical({"solver_settings":…, "segment_settings":…})` 的 SHA-256，其中 `solver_settings` 是 `session.json#/solver_settings` 的整体（`values`、`sources` 与 `environment`，两个线程数都在内），`segment_settings` 是本段的插值方式与 `smooth_samples_per_substep`。
- `output_plan_sha256` 是 `output_plan.json` 字节的 SHA-256，记录根段确定的输出节点和数据通道。普通会话只写显示和必做检查所需节点的位置，不写速度、应力和没人读的刚体桩；对照谱系由 `session create --comparison` 建的会话产生：根段起写全部节点的位置与速度和全部单元的应力，这个选择锁在 `session.json#/output_plan`（`ordinary` 或 `comparison`），所以两种谱系永不共享状态。
- `policy` 是会话锁定的检查策略（新会话 `asrp-session-checks/2`）。状态的检查报告 `checks.json` 在清单 `evidence` 里以它为 `format` 列出，深审按它重算检查。锁 `/1` 的旧状态照样读回与导出，身份和清单里仍是 `/1`。
- 浮点数按仓库的规范 JSON 写法写出。读者只用状态目录里的文件就能重算 `state_id`：`attempt.json#/settings` 原样保存整个 `{"solver_settings":…,"segment_settings":…}`，`settings_sha256` 就是它的规范 JSON 摘要。
- 不进入 `state_id`：原始段文件字节、目录路径、尝试 UUID、时间戳、超时、当前指针、输出数组、日志，以及 `cache/`。

**会话结果清单（`asrp-results/1`）**：键集不变：顶层仍是原来的 11 个键，`subject` 仍是 9 个键：`kind`、`id`（`session-state.<state_id>`）、`session_id`、`state_id`、`parent_state_id`、`build_id`、`continuable`、`absent_reason`、`recorded_run_id`（`null`）。段文件、锁定设置、样本和检查报告是 `evidence` 里按摘要列出的文件（`segment.json`、`samples.json`、`checks.json`、`attempt.json`、`state.json`）；`checks.json` 的 `format` 是状态身份里的 `policy`，状态包按它自带的 `state.json` 判。数组流沿用 `array` 加 `header`（`asrp-display/2`）的写法。
- 会话状态：`subject.kind` 为 `"session_state"`，`continuable` 为 `true`，`absent_reason` 为 `null`。`continuable` 只表示这是一个可以被指定为 `--parent` 的会话状态，不说明续算缓存此刻在不在，清档也绝不改这个文件的字节。`surfaces[].rest` 多一个可选成员 `base`：会话状态里是 `"session_build"`，指向会话 `build/` 内的路径；导出包和其他产生者的清单都不写这个成员。
- 状态包：`subject.kind` 为 `"session_state_export"`，`continuable` 为 `false`，`absent_reason` 为 `"exported_state"`。静止参考面复制进包，路径改为包内相对路径。包的 `scene` 取自它自带的 `state.json` 身份；包的刚体轨道只证明是与数组一致的刚体运动，缺口见 2.5。
- 数组：每个 `(object, surface, layer)` 一个小端 float64 `.npy`，形状 `[frames, vertices, 3]`，几何 `mm`、世界坐标、Z 向上、顶点按原始行序。不写也不引用派生 `.pc2`。
- 绝对帧归属：根状态发布 `0..end_frame`；子状态发布 `parent_end_frame + 1 .. end_frame`。向子状态要父末帧 `parent_end_frame` 属于越界。
- 层与基底：公开层名只有 `physics` 与 `final`。带显示绑定的表面在场景 `display_bindings` 里显式声明 `base: "physics"` 或 `"rest"`。`base: "physics"`：`final = physics + W @ T`；所属对象未在本建造中求解时 `final` 不可用，原因 `object_not_solved`，绝不改用静止面。`base: "rest"`：纯参考面，`final = rest + W @ T`，没有 `physics` 层（`display_only_surface`）。刚体表面不论是否参与有限元求解，都由封存的驱动变换产生 `physics`，没有 `final`（`no_display_processing`）。每个已发布的 `final` 流都注明所用基底（流记录的成员 `base`，值为 `"physics"` 或 `"rest"`）。

## 4. 调用方可依赖的保证

- 中断的导入、编辑或回放导出只留在临时目录，绝不在正式路径留下半个版本、半个 blob 或半份导出目录。
- 场景库中已发布的 `store.json`、`blobs/`、`scenes/<R>/` 与 `history/` 永不覆写，也不随关闭文件、另存为或后续编辑自动删除。
- 每次读取版本、视图、结果清单或导出回放都会按字节核对每个引用文件的长度与 SHA-256，单字节损坏即拒绝，绝不静默改用其他文件。
- `import-bundle` 和 `scene edit` 的组织网格在占写锁之前生成完：生成失败、被拒绝或取消时库的字节不变，新路径不建库。网格缓存只在发布时写，写失败不撤销已发布的版本；缓存条目坏了就重新生成，指向坏 blob 的条目报 `digest_mismatch`，坏 blob 不被覆盖。
- `scene edit` 在整批补丁全部合法前不落盘任何文件；任一操作非法都会整批拒绝，不产历史事件也不改宿主引用。
- 同一规范化清单始终得到同一版本哈希并共享已有 blob，历史事件各自独立保存；修改清单内的显示名会得到新版本，通道键保持。
- 请求不可用的结果层直接以 `layer_unavailable` 拒绝，绝不用 `physics` 冒充缺失的 `final`。
- 宿主附着缓存前必须同时核对库与版本身份、逐点原始行号（`asrp_source_row`）、静止坐标与面连接，任一检查失败整体回滚并保持原画面不变。
- `.blend` 只存绑定 Scene 的相对路径引用和文档/绑定标识，不存权威场景、数组或本机绝对路径；保存时缓存默认禁用，重开重新核验后才恢复。
- 所有 JSON 命令失败时 stdout 为空、stderr 最后一行是一条结构化错误对象且无未捕获回溯（生成组织网格的 `import-bundle` 和 `scene edit` 在它之前只会有 `progress   ` 开头的进度行）；`export-playback` 与 `export-state` 拒绝时不遗留本次新建的目录。
- 每个会话同一时刻只有一个写入者（`advance` 或 `clear-archive`）；另一个写入者立刻收到 `session_busy`，只读核验与导出不被写锁阻塞。进程退出或被强杀时操作系统释放锁，残留的 `.writer.lock` 不会卡住后续写入。
- 会话创建时锁定的求解设置、输出计划、提交规则和建造身份被封存：创建之后手工改过其中任何一项，`advance` 与 `clear-archive` 都在动手前拒绝（`digest_mismatch`），不会用另一套设置算出一个仍记着原设置的状态；`advance` 对 `SESSION` 路径的 ASCII 与 100 个字符限制和 `create` 一致。
- 父状态的目录、历史样本、结果数组与续算缓存永不被子段改写。续算总是在全新的私有尝试目录里用父缓存的已校验副本和相对文件名运行；把整个会话目录搬到另一条 ASCII 路径后仍可继续续算。
- 中断或失败的 `advance`（求解被强杀、续算首次写档后被杀、超时、检查未过）不发布半成品状态，不改父状态和 `current.json`，诊断留在 `work/`。
- 发布分两步：整目录原子改名进 `states/<state_id>/`，再原子替换 `current.json`。进程恰在两步之间被强杀时，新状态已完整可读（可按 `state_id` 访问），`current.json` 仍指向旧状态；重发同一请求会校验并复用该状态，同时把 `current.json` 推进过去。
- 同一父状态、同一有效输入的重试复用已校验的现存状态（`reused: true`，不重新求解），即使父状态的续算缓存已被清掉；同一父状态配不同的有效输入分叉出互不覆盖的子状态。同身份状态已损坏时重试直接拒绝，不重算覆写。
- 会话状态与状态包不依赖场景库，也不依赖任何续算缓存，就能完成核验、读数组、回放导出和再导出；状态包的场景版本由状态身份证明，不取自被核验的清单本身；清单缺失或损坏时按严格路径拒绝。
- 续算缓存的存档与 plot 文件成对生效（缺任何一个 `recompute_required`，内容不符 `digest_mismatch`）。`clear-archive` 被中断时不会留下半份缓存，重复清理同一状态仍成功，不改变 `results.json` 的字节、`state.json` 和 `state_id`。
- 原始求解输出在取整、去重或挑帧之前先过硬门：帧数不对、时刻错位（时间文本既不等于计划时刻的 9 位有效数字写法，也不在其末位半个单位之内）、行截断、节点不符、非有限值、倒置或零体积四面体、硬粘连或有效弹簧锚漂移超限，以及受驱的绑定表面产生空结果或控制未到达，都阻止状态发布。
- 结果按 `(object, surface)` 身份与顶点原序严格核对：交换两张顶点数相同的表面，在会话读取和状态包读取中都被拒绝；声明 `base: "physics"` 的绑定面，所属对象未求解时绝不用静止面算 `final`。
- 从子状态导出的 `playback.pc2` 头保持起始 `0.0`、步距 `1.0`，实际绝对帧记在 `playback.json`。
