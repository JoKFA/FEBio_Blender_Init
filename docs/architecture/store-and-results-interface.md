# 场景版本库、结果与作业接口

> 返回总览：[系统架构总览](README.md) ｜ 同级规范：[场景与数据](scene-and-data.md) ｜ [会话与结果](sessions-and-results.md)
> 关联决策：[ADR-46](../decisions/ADR-46.md)、[ADR-52](../decisions/ADR-52.md)、[ADR-55](../decisions/ADR-55.md)–[ADR-60](../decisions/ADR-60.md)
> 给谁看：调用命令行、读写版本库/结果/回放/作业文件或接入宿主扩展的工程师。

## 1. 适用范围

场景库接受 v1 归档与 `asrp-scene/2`。v2 提供静态包导入、旧场景迁移、摘要视图与边溯源。v1 专用读取由 [T-55](../tasks/T-55.md) 退役。场景及会话分别见 [场景与数据](scene-and-data.md) 和 [会话与结果](sessions-and-results.md)。首次交付的外部契约由 [ADR-62](../decisions/ADR-62.md) 管理。

## 2. 命令行接口与示例

除 `run` 求解阶段保留原进度与总结文本外，以下命令成功时退出码为 `0` 且 stdout 输出单行 UTF-8 JSON；拒绝时 stdout 为空、stderr 恰输出一条 JSON 对象 `{"actual":…,"at":…,"code":…,"expected":…,"message":…}`，其中 `usage` 退出 `2`，其余退出 `1`。

下例均取自合成样本实跑记录（`C:\lab\demo` 为虚构目录；长命令按参数折行排版，执行时为单行）。重跑时场景版本哈希、夹具与运动摘要、几何指纹及 PC2 头不变；UUID、时间戳、耗时、运行目录日期及含这些值的产物摘要会变化。

### 2.1 `asrp scene import-v1`

将既有 `asrp-scene/1` 目录或 `scene.json` 及其依赖按原始字节导入场景库并发布不可变版本（库不存在或为空且未指定 `--expect-store-id` 时自动建库）。

```text
.venv/Scripts/python.exe -m asrp_core.cli scene import-v1 C:\lab\demo\s1 --store C:\lab\demo\store
# exit 0, stdout:
{"event_id":"52750578-0c76-432f-b65f-3cf0ff547ad6","revision":"dc84936c4a28aeb2c76ffa4cbe7c0f23178764043ecc2915a94000ba60b35c8b","store_id":"eea89d48-2582-4c5e-a6e4-b26bdf6a653b","warnings":[]}
# refusal example (missing source C:\lab\demo\s2, exit 1, stderr):
{"actual":null,"at":"C:\\lab\\demo\\s2","code":"missing","expected":null,"message":"File is missing"}
```

可能遇到的拒绝：
- `usage`：缺少源路径或 `--store`，或参数非法（退出 `2`）。
- `missing`：源目录、`scene.json`、依赖文件缺失，或带 `--expect-store-id` 时目标库不存在。
- `store_mismatch`：`--expect-store-id` 与库内 `store.json` 的 `store_id` 不符。
- `store_busy`：已有场景发布占用 `STORE/.writer.lock`。
- `unsupported_format`：源声明的 `format_version` 不是 `asrp-scene/1`，或四面体网格格式版本不受支持。
- `digest_mismatch`：依赖文件与声明中的 SHA-256 不符，或库中已有同路径文件字节不符。
- `invalid`：非法 JSON、路径越界或不安全、非空目标目录无库标识、实体或 v1 校验失败，或已有目标版本损坏。
- `conflict`：历史事件 ID 冲突。
- `io`：读写或安装文件时发生文件系统错误。

### 2.2 `asrp scene inspect`

校验场景库标识、版本清单与全部引用 blob，按需在内存中生成只读运行前场景视图（不写库）。完整输出见 [scene-view.json](examples/t44/scene-view.json)。

```text
.venv/Scripts/python.exe -m asrp_core.cli scene inspect
  dc84936c4a28aeb2c76ffa4cbe7c0f23178764043ecc2915a94000ba60b35c8b
  --store C:\lab\demo\store
  --expect-store-id eea89d48-2582-4c5e-a6e4-b26bdf6a653b
# exit 0, stdout (truncated):
{"attachments":[{"display_name":"tissue_on_jaw","id":"attachment.tissue_on_jaw","kind":"hard",…
```

可能遇到的拒绝：
- `usage`：缺少版本哈希或 `--store`，或参数非法（退出 `2`）。
- `missing`：场景库、版本清单或任一引用 blob 缺失。
- `store_mismatch`：`--expect-store-id` 与库的 `store_id` 不符。
- `digest_mismatch`：清单、blob 或四面体网格内容摘要与记录不符。
- `unsupported_format`：归档场景声明格式既不是 `asrp-scene/1` 也不是 `asrp-scene/2`（v2 摘要见 2.8）。
- `invalid`：版本号非法、非规范 JSON、版本目录含多余文件、实体表/闭包与声明不符，或 OBJ/四面体几何与引用非法。
- `io`：读取文件系统错误。

### 2.3 `asrp scene edit`

基于已发布父版本与补丁文件（`--patch -` 从 stdin 读取）整批校验并发布子版本；输入补丁见 [patch.json](examples/t44/patch.json)。

```text
.venv/Scripts/python.exe -m asrp_core.cli scene edit
  dc84936c4a28aeb2c76ffa4cbe7c0f23178764043ecc2915a94000ba60b35c8b
  --store C:\lab\demo\store
  --expect-store-id eea89d48-2582-4c5e-a6e4-b26bdf6a653b
  --patch C:\lab\demo\patch.json
# exit 0, stdout (single-line JSON, wrapped for display):
{"event_id":"39e751e1-ab25-4510-85bb-65d2ecaa48d9",
 "parent_revision":"dc84936c4a28aeb2c76ffa4cbe7c0f23178764043ecc2915a94000ba60b35c8b",
 "revision":"2ef67f40f793f264d85a21947d243938cef560046b3f63dbe06d16d46637f051",
 "store_id":"eea89d48-2582-4c5e-a6e4-b26bdf6a653b","warnings":[]}
# refusal example (out-of-range E_mpa=-1, exit 1, stderr):
{"actual":null,"at":"patch.ops[0].value","code":"invalid","expected":null,"message":"Value out of range for E_mpa"}
```

可能遇到的拒绝：
- `usage`：缺少父版本、`--store` 或 `--patch`，或参数非法（退出 `2`）。
- `missing`：补丁文件、场景库、父版本或父版 blob 缺失。
- `store_mismatch`：`--expect-store-id` 与库的 `store_id` 不符。
- `unsupported_format`：补丁 `format` 不是 `asrp-scene-patch/1`，或场景/四面体网格格式不受支持。
- `digest_mismatch`：父版本、父版 blob 或已有目标文件字节摘要不符。
- `invalid`：补丁结构/键/操作非法、重复改同一目标、未知实体 ID、改不可编辑字段、数值越界、显示名不合法或编辑后未过 v1 校验。
- `conflict`：历史事件 ID 冲突。
- `io`：读写或安装文件时发生文件系统错误。

`asrp-scene/2` 支持对物体、粘连和驱动批量执行 `rename`。ID、`source_to_id` 和 blob 保持原值。重复提交相同名称得到同一版本及新事件。v2 可在同一批补丁中混合改名和下面两种数值编辑。场景发布占锁时，编辑返回 `store_busy`。

v2 `set_material` 的 `id` 取组织对象 UUID。组织须引用一个独享的 neo-Hookean 材料。可改 `E_mpa`（大于 0）、`nu`（含 0、小于 0.5）、`density_t_per_mm3`（大于 0）。`set_mass_damping` 更新已有的 `solver.damping`，单位 s⁻¹，值须大于或等于 0。两种操作均接受有限 JSON 数字。整批通过创建期校验后才写版本和历史事件。相同的规范数值产生新事件，粘连沿用迁入的 N/mm。

~~~json
{"format":"asrp-scene-patch/1","ops":[{"op":"set_material","id":"<tissue-object-uuid>","field":"E_mpa","value":0.018},{"op":"set_mass_damping","value":0.5}]}
~~~

### 2.4 `asrp run`（带场景库与作业登记）

本节的 `--store` 模式在接收 v2 库版本时返回 `unsupported_format`，位置为 `scene.json#/format_version`。v2 通过下文的建造和候选运行使用。

核验库与版本后将不可变闭包复制到私有目录执行冷启动求解；成功收尾时原子发布 `results.json`，带 `--job` 时同时写入 `jobs/<job_id>.json` 与 `job-binding.json`。原有的文件模式 `asrp run <scene.json> <trajectory.json>`（成功时同样发布 `results.json`）与 `--feb` 保持兼容。

```text
.venv/Scripts/python.exe -m asrp_core.cli run
  2ef67f40f793f264d85a21947d243938cef560046b3f63dbe06d16d46637f051
  C:\lab\demo\s1\trajectory.json
  --store C:\lab\demo\store
  --expect-store-id eea89d48-2582-4c5e-a6e4-b26bdf6a653b
  --job C:\lab\demo\request.json
  --runs-dir C:\lab\demo\runs --threads 1
# exit 0, stdout (excerpt):
run folder C:\lab\demo\runs\2026-12-02_trajectory_001
progress   frame 0 / 45
progress   frame 16 / 45
progress   frame 45 / 45
run folder C:\lab\demo\runs\2026-12-02_trajectory_001
generator  k 1.0, 63 tet nodes, 144 tets, 31 hard nodes, 0 springs, display max distance 0.000 mm (limit 12.071)
…
report     C:\lab\demo\runs\2026-12-02_trajectory_001\run_report.json
run COMPLETE: 46 frames; plausibility PASSED (1 not run: c: the trajectory does not say where the gravity-only settle ends (settle_until_frame))
```

可能遇到的拒绝（带库启动前错误、作业记录错误及结果封装失败输出 JSON 错误对象；求解失败或合理性未过按文本退出 `1`，取消退出 `2`，均不发布 `results.json`）：
- `usage`：选项互斥或缺失（如 `--feb` 与库选项混用、`--job` 缺 `--store` 或 `--expect-store-id`、`--timeout` 非有限数；退出 `2`）。
- `missing`：场景库、版本、blob、运动文件或作业请求文件缺失。
- `store_mismatch`：`--expect-store-id` 或作业请求的 `store_id` 与库标识不符。
- `conflict`：作业请求的 `job_id` 已在库邮箱存在。
- `digest_mismatch`：版本/blob 损坏、运动文件与作业请求 `trajectory_sha256` 不符，或收尾封装核验摘要不符。
- `unsupported_format`：声明、运动或封存记录格式不受支持。
- `invalid`：作业请求字段/路径非法、请求 `revision` 与命令行不符、场景或运动校验失败，或收尾核验发现记录矛盾。
- `io`：复制输入、写作业记录或发布 `results.json` 发生文件系统错误。

#### `asrp build`

~~~text
asrp build REVISION --store STORE --profile legacy-v1 --out BUILD [--expect-store-id UUID]
~~~

从 `asrp-scene/2` 版本封存计算网格、材料、原序静止面、显示绑定、粘连支撑与 N/mm、驱动和 FEBio 编号。库只读。输出目录须位于库外且尚未存在。成功时 stdout 一行 JSON，含 `build_id`、`manifest`（`build.json`）、`revision`、`store_id`、`warnings`。同版本与配置在同一机器和运行环境（含 NumPy）下可复现建造身份，跨机器复现尚未验证。建造目录采用内部格式，格式更新后可从原版本重建。

建造记录 `build.json` 的格式是 `asrp-build/2`。它不含会话求解设置：`physical` 只有三项及各自来源，重力 `gravity_mm_per_s2`、质量阻尼 `damping`、帧率 `fps`。子步数、`rhoi`、重试和步长回退归会话求解设置，在开始计算时解析（见下面的候选运行）；帧间插值方式归段。`build_id` 是整份记录去掉 `build_id` 字段后的规范摘要。记录封存了场景版本号，所以身份绑定版本：同一版本和配置建出同一身份；旧场景声明过子步数这类值的，改声明就是新版本，也就是新建造。旧的 `asrp-build/1` 目录读取时报 `unsupported_format`，从原版本重建即可。

`--profile` 也可传 JSON 文件。内置 `legacy-v1` 使用场景首选四面体网格。显式配置可选择网格文件或生成规则格子。缺引用、摘要不符、节点或索引无效均会拒绝建造。配置要求唇缝时，细网格还须保留参考面的开口。

#### `asrp run BUILD MOTION --candidate-build`

~~~text
asrp run BUILD MOTION --candidate-build --store STORE [--expect-store-id UUID] --runs-dir RUNS --threads 1 --keep-xplt
~~~

`BUILD` 取建造输出目录，`MOTION` 为 `asrp-trajectory/1`，`STORE` 是建造所用的场景库。候选运行校验建造身份、成员和运动，然后在运行目录保存建造副本和原运动。FEBio 的工作目录和程序路径须为 ASCII。`--feb`、`--job` 与此模式互斥。可指定 `--threads 1` 做单线程对照，默认请求 4 线程并按 CPU 数截顶。

`--store` 必填，只读。库标识和场景版本号都要和建造记录里封存的一致（`--expect-store-id` 是调用方另加的一道核对），版本在库里读不到报 `missing`，标识不符报 `store_mismatch`，都在创建运行目录之前拒绝。`--runs-dir` 须在库外。结果发布以后，`results inspect` 和 `export-playback` 不再需要这个库。

**会话求解设置**在运行开始时由一个函数解析一次，写进运行记录 `candidate-run.json`（结果清单按摘要引用它）的 `solver_settings`；`session create` 用同一个函数，把同样的内容锁进会话记录。

| 键 | 取值 | 来源记为 |
|---|---|---|
| `analysis` | 场景 `solver.analysis` 声明了就用场景的（只接受 `dynamic`），否则 `dynamic` | `scene` 或 `default` |
| `substeps_per_frame` | 场景 `solver.substeps_per_frame`，场景必须声明，没有默认值 | `scene` |
| `numerical_damping_rhoi` | 场景声明了就用场景的，否则 `0.0` | `scene` 或 `default` |
| `max_retries` | `8`（一步不收敛后最多重试几次） | `default` |
| `opt_iter` | `10`（自适应步长的目标迭代数，不是硬上限） | `default` |
| `dtmin_fraction` | `1/256`（最小步长占子步步长的比例） | `default` |
| `qn_method` | `BFGS` | `default` |

`solver_settings` 有三部分：`values`（上表）、`sources`（每个值的来源；来自场景的带场景字段指针）、`environment`（FEBio 程序名和 SHA-256、请求线程数、实际线程数、线程环境变量）。

**段设置**写在同一份记录的 `segment_settings`：`interpolation`（`linear` 或 `smooth`）和 `smooth_samples_per_substep`（`4`）。候选运行没有段文件，取场景的 `solver.motion_between_frames`，没声明就是 `linear`；会话只认段文件里写的插值方式。

候选运行开始前的拒绝（此时还没有运行目录，求解器没有启动，库没有被写）：
- `usage`：缺 `--store`（退出 `2`）。
- `missing`：`--store` 目录不存在，或库里没有建造记录封存的那个场景版本。
- `store_mismatch`：库标识与建造记录不符，或与 `--expect-store-id` 不符。
- `digest_mismatch`：库里那个版本的清单字节与版本号不符，或建造成员与记录摘要不符。
- `unsupported_format`：`BUILD` 是旧的 `asrp-build/1`（位置 `build.json#/format`）。
- `invalid`：`--runs-dir` 在库内或就是库目录（位置 `--runs-dir`），运动帧率与建造的 `fps` 不符（位置 `<motion>#/fps`），或场景没有声明 `substeps_per_frame`（位置 `scene.json#/solver/substeps_per_frame`）。建造不检查会话求解设置，这一条由候选运行和 `session create` 在解析时拒绝。

执行和合理性检查通过后原子发布 `results.json`。若唯一异常是有限正体积的比值超出 `[0.5, 2.0]`，发布清单并记录 `volume_ratio_out_of_range`。倒置、文本记录缺损、超时或取消会留下诊断和 `results-required.json`。候选清单引用原序 float64 数组和实际驱动样本（`samples.json`：平移曲线是 FEBio 坐标，单位记 `febio_length`，等于几何毫米乘顶层 `physics_length_scale`；转动为 `rad`）。可以用 `results inspect` 验证，用 `export-playback` 导出可用的 `physics` 或 `final`。无 landmark 位移输入时，带绑定的组织缺少 `final` 层。骨表面公开 `physics` 和刚体变换。

#### `--keep-xplt`

在候选、普通场景运行和 `--feb` 模式中请求保留成功求解的 `model.xplt`，供 FEBio Studio 检查。候选数组和 PC2 来自文本节点记录。候选模式下，请求保留的图档缺失或无法读取会阻止发布。

### 2.5 `asrp results inspect`

只读核验并返回 `asrp-results/1` 结果清单，接受正式 `results.json`、含运行记录的旧运行目录或独立 `asrp-playback/1` 回放包目录；可选 `--expect-sha256` 核对规范清单摘要。完整输出见 [results.json](examples/t44/results.json)。

```text
.venv/Scripts/python.exe -m asrp_core.cli results inspect
  C:\lab\demo\runs\2026-12-02_trajectory_001\results.json
  --expect-sha256 5be38210f0b2a28cd120e1dd44cc098498118fb64cf1e6347015af5a14891605
# exit 0, stdout (truncated):
{"coordinates":{"length_unit":"mm","space":"world","up":"Z","vertex_order":"source_rows_0_based"},"evidence":[{"bytes":617,"format":"obj","path":"jaw.obj",…
```

可能遇到的拒绝：
- `usage`：缺少路径参数或 `--expect-sha256` 不是 64 位小写十六进制（退出 `2`）。
- `missing`：路径不存在、目录无可读结果/运行记录/旧包、存在 `results-required.json` 但缺正式 `results.json`，或证据文件缺失。
- `unsupported_format`：传入非 `results.json` 普通文件、未知格式版本、非场景生成模式（如 `--feb`），或外部参考包（含顶层 `topology`）。
- `digest_mismatch`：清单与 `--expect-sha256` 不符，或任一证据/数组/静止面/四面体文件与记录摘要不符。
- `invalid`：非规范 JSON、路径非法或越界、运行未完成、报告与 `provenance.json` 或层文件矛盾、数组或 PC2 头/长度/数值异常。
- `io`：读取结果文件发生文件系统错误。

### 2.6 `asrp results export-playback`

从经核验的结果清单中导出指定对象、参考表面与结果层（`physics` 或 `final`）的 `playback.json`（`asrp-playback/2`）与 `playback.pc2` 到 `--out` 目录。完整收据见 [playback.json](examples/t44/playback.json)。

```text
.venv/Scripts/python.exe -m asrp_core.cli results export-playback
  C:\lab\demo\runs\2026-12-02_trajectory_001\results.json
  --object tissue.tissue --surface surface.tissue.tissue.rest --layer physics
  --out C:\lab\demo\playback
  --expect-sha256 5be38210f0b2a28cd120e1dd44cc098498118fb64cf1e6347015af5a14891605
# exit 0, stdout:
{"manifest":"playback.json","receipt_sha256":"aa30c1e409fc3a69b48276f6ec3ce1a6c5bd627f70e423bf235bdd13ba9ff555","results_sha256":"5be38210f0b2a28cd120e1dd44cc098498118fb64cf1e6347015af5a14891605"}
# refusal example (unavailable final layer, exit 1, stderr):
{"actual":"landmark_layer_not_applied","at":"streams","code":"layer_unavailable","expected":null,"message":"The 'final' layer of object 'tissue.tissue' is not available: landmark_layer_not_applied"}
```

可能遇到的拒绝：
- `usage`：缺少必填参数、`--layer` 不是 `physics`/`final` 或 `--expect-sha256` 非法（退出 `2`）。
- `missing`：输入结果或被引用的静止面/数组文件缺失。
- `unsupported_format`：输入清单或静止面文件格式不受支持。
- `selection_mismatch`：`--object` 与 `--surface` 不匹配，或结果中无此流记录。
- `layer_unavailable`：请求的结果层不可用（`actual` 给出固定原因码）。
- `digest_mismatch`：清单与 `--expect-sha256` 不符、源文件与记录/指纹不符，或已有输出目录中的收据/缓存损坏。
- `conflict`：`--out` 已存在但非普通目录、文件集合不符、含符号链接/联接点，或属于另一请求的导出。
- `invalid`：绝对帧不连续或秒表非等距、`first_row` 非 0、形状不符、转 float32 溢出、输出目录名非法，或输入结果校验失败。
- `io`：读写或安装输出目录发生文件系统错误。

### 2.7 `asrp jobs list`

按发起文档、绑定 Scene 与文件绝对路径（未命名文档传 `-`）只读检索场景库 `jobs/` 中的持久作业记录，并核验未完结或已完结记录对应的结果清单。完整输出见 [jobs-list.json](examples/t44/jobs-list.json)。

```text
.venv/Scripts/python.exe -m asrp_core.cli jobs list
  --store C:\lab\demo\store
  --expect-store-id eea89d48-2582-4c5e-a6e4-b26bdf6a653b
  --document fa70a17f-e5d8-4869-a454-81f14fc58901
  --binding d7508ea9-f9f2-4cf4-9416-56a5bc448249
  --owner-file C:/lab/demo/Owner.blend
# exit 0, stdout (truncated):
{"jobs":[{"diagnostic":null,"format":"asrp-job/1","request":{"binding_id":"d7508ea9-f9f2-4cf4-9416-56a5bc448249","document_id":"fa70a17f-e5d8-4869-a454-81f14fc58901",…
```

可能遇到的拒绝（单条损坏或不可读的作业文件不阻断查询，其 `job_id` 列入返回数组 `unreadable`）：
- `usage`：缺少任一必填选项（包括 `--expect-store-id`；退出 `2`）。
- `missing`：场景库目录或 `store.json` 不存在。
- `store_mismatch`：`--expect-store-id` 与库内 `store.json` 的 `store_id` 不符。
- `invalid`：`--document`/`--binding` 非 UUIDv4、`--owner-file` 非已解析绝对路径（或 `-`）、库标识损坏，或 `jobs` 非目录/发生重定向。
- `io`：读取场景库或作业目录发生文件系统错误。

### 2.8 v2 导入、迁移、查询

```text
asrp import-bundle BUNDLE --store STORE [--expect-store-id U]
asrp scene migrate-v1 SOURCE --store STORE [--expect-store-id U]
asrp scene inspect R --store STORE [--expect-store-id U] [--edge ID --bundle DIR]
```

`BUNDLE` 是含 `seal.json` 的静态导出目录。`SOURCE` 是含 `scene.json` 及其依赖的 v1 目录，例如 `import-asset` 生成的两种嘴唇场景。导入返回 `revision`、`store_id`、`event_id`、`warnings`，历史事件的 `source_hint` 记下来源目录的绝对路径。每次导入分配新 ID，可共享字节相同的 blob。

v2 摘要返回 `asrp-scene-view/2`（[例子](examples/t45/scene-view-2.json)），列出物体、表面、材料（`id` 与 `model`）、粘连、纤维、驱动、坐标约定与计数。客户端按 ID 关联各表，物体的 `material_ids` 在 `materials` 里查模型名。每个驱动带 `channel`，即运动文件里这个驱动用的键；运动按它对到驱动 ID，`rename` 不改它，v1 迁移取 v1 驱动名（[ADR-63](../decisions/ADR-63.md)）。摘要校验清单与全部 blob 的 SHA-256，输出只含引用与计数。查边时同时提供 `--edge` 和 `--bundle`。目录可以搬移，内容须匹配该版的来源摘要。查边返回原始属性、连接、原始权重、采用权重及参与行。v1 迁移保留原始权重对的顺序。

权重表未列的行取表的 `default`。一行都没列的空表 `status` 为 `empty_sparse`，同样按 `default` 整面填充入库并给出 blob，`handling` 为 `["filled_default","empty_sparse"]`（v1 迁移前面另有 `legacy_exact`）。静态包的 `default` 是导出器读到的属性默认值（`tools/ziva_machine_export.py` 的 `weight_maps`），演示包的 23 张空表都是 `1.0`，即整面参与；v1 只列非零行，迁移用 `0.0`，空表即无参与行。`not_exported`、`unreadable` 没有 blob。

读取已发布的 v2 版本只核完整性（[ADR-56](../decisions/ADR-56.md)）：清单字节与 `R`、结构、引用、来源键、blob 摘要，以及视图要显示的阻断原因。参数取值范围只在生成新版本（导入、迁移、编辑）时检查，所以以后收紧的范围不会让旧版本读不出；对这样的旧版本做 `scene edit` 会在该参数处报 `invalid`。

常见拒绝见 2.1–2.3。v2 内容错误通过 `相对路径#/JSON指针` 指出字段，文件系统错误给出路径。

| 代码 | v2 情形与位置 |
| --- | --- |
| `usage` | 查边参数只给一个，或 CLI 参数错误 |
| `store_busy` | 场景导入、迁移或编辑占用 `STORE/.writer.lock`，读取仍可进行 |
| `missing` | 缺依赖、blob、密封条目，或边 ID 在 `scene.json#/attachments` 中不存在 |
| `digest_mismatch` | 文件字节损坏时给出文件路径。另一个有效来源目录在 `seal.json#/files` 或 `scene.json#` 拒绝 |
| `unsupported_format` | 格式或阶段不受支持，导出包长度单位不是 `cm`（`session_report.json#/linear_unit`），或对 v1 归档查边（`scene.json#/format`） |
| `invalid` | 非法 JSON、不安全路径、未知可执行字段或权重域；导出包未写长度单位时指向 `session_report.json#/linear_unit`。v1 迁移的绑定网格与组织来源不符时指向 `<binding>#/mesh`，绑定数据不可用时指向对应字段（如 `#/weights`、`#/bind_pre`）。v2 清单的来源键与行内来源指针不符时指向 `scene.json#/source_to_id/<key>`（键按 JSON Pointer 转义）。缺少必要处理原因时指向对应 `handling`，权重 blob 与边的有序表面不符时指向 `scene.json#/attachments/<i>/source_weights/blob`。库位于来源内时指向 `--store` |

v2 已知限制（调用方可见）：

- **重导入换身份**：同一导出包再导入一次得到新 ID 和新 `R`，绑在旧版本上的结果和 `.blend` 引用不跟过去。想保留身份就在原版本上 `scene edit`，不要重导。重导还会多记一条历史事件，并从来源补回库里被删掉的同摘要 blob。
- **v2 编辑范围**：可改名、编辑独享 neo-Hookean 材料的数值，以及场景已声明的质量阻尼。
- **v2 运行范围**：建造和候选冷启动支持迁入的单组织场景，可检验结果和导出回放。库运行和作业登记仍走 v1，统一入口由 [T-55](../tasks/T-55.md) 承接。
- **插件还不能挂 v2**：Blender 插件只认 `asrp-scene-view/1`，读 v2 随 [T-55](../tasks/T-55.md)。
- **写锁只管场景发布**：`.writer.lock` 只由导入、迁移、编辑占用；`run --job` 的作业登记不占锁，也不报 `store_busy`。
- **单用户 Windows 本机**：写锁用 Windows 文件锁；库路径不再拒绝 8.3 短名，短名和长名视为同一个文件。
- **首选四面体网格原样入库**：迁移保存原始字节和摘要；建造在 `tetmesh.load` 转换之前检查索引原始行。
- **纤维只列来源**：纤维不参与求解；材料连线认不出的纤维标 `missing_body`，不报错。

## 3. 文件格式与示例

v2 清单仍发布到 `scenes/R/scene.json`。物体、表面、材料、粘连、纤维和驱动以 `source_to_id` 保存来源键到 UUID 的映射。采用的参考面和权重分别通过 `asrp-rest-mesh/1` 与 `asrp-weights/1` SHA-256 引用。见 [v2 场景清单](examples/t45/scene-v2.json)、[它的摘要视图](examples/t45/scene-view-2.json) 和 [边溯源响应](examples/t45/edge-provenance.json)。

`asrp-weights/1` 包含 `weights`（按表面顶点顺序）、`legacy_order`（v1 原行序或 `null`）和 `reference_sha256`（所属有序表面的指纹）。读取权重时校验该指纹。指纹、权重和行序都相同的 blob 可以共享。

- **库标识 `store.json`（`asrp-store/1`）**：完整示例见 [store.json](examples/t44/store.json)；字段定义见 `src/asrp_core/revision_store.py`。
- **场景版本清单 `scenes/<R>/scene.json`（`asrp-v1-revision/1`）**：完整示例见 [revision-scene.json](examples/t44/revision-scene.json)；字段定义见 `src/asrp_core/v1_revision.py`。
- **历史事件 `history/<event_id>.json`**：导入与编辑完整示例见 [history-import.json](examples/t44/history-import.json)、[history-edit.json](examples/t44/history-edit.json)；字段定义见 `src/asrp_core/revision_store.py`。
- **运行前场景视图（`asrp-scene-view/1`，仅 stdout 输出不落盘）**：完整示例见 [scene-view.json](examples/t44/scene-view.json)；字段定义见 `src/asrp_core/scene_view.py`。
- **场景编辑补丁（`asrp-scene-patch/1`）**：完整示例见 [patch.json](examples/t44/patch.json)；字段定义见 `src/asrp_core/scene_edit.py`。
- **作业请求（`--job` 输入）**：完整示例见 [job-request.json](examples/t44/job-request.json)；字段定义见 `src/asrp_core/jobs.py`。
- **作业记录 `jobs/<job_id>.json`（`asrp-job/1`）与列表响应**：完整示例见 [job-record.json](examples/t44/job-record.json)、[jobs-list.json](examples/t44/jobs-list.json)；字段定义见 `src/asrp_core/jobs.py`。
- **公开结果清单 `results.json`（`asrp-results/1`）**：完整示例见 [results.json](examples/t44/results.json)；字段定义见 `src/asrp_core/results.py`（总结构）、`src/asrp_core/legacy_results.py`（历史运行）与 `src/asrp_core/results_bundle.py`（独立包）。
- **待发布结果标记 `results-required.json`（`asrp-results-required/1`）**：完整示例见 [results-required.json](examples/t44/results-required.json)；字段定义见 `src/asrp_core/results.py` 与 `src/asrp_core/run_revision.py`。
- **运行场景绑定 `scene-binding.json`（`asrp-run-binding/1`）**：完整示例见 [scene-binding.json](examples/t44/scene-binding.json)；字段定义见 `src/asrp_core/run_revision.py` 与 `src/asrp_core/legacy_results.py`。
- **运行作业绑定 `job-binding.json`（`asrp-run-job/1`）**：完整示例见 [job-binding.json](examples/t44/job-binding.json)；字段定义见 `src/asrp_core/jobs.py` 与 `src/asrp_core/legacy_results.py`。
- **导出回放收据 `playback.json`（`asrp-playback/2`）与 `playback.pc2`（`pc2/1`）**：收据完整示例见 [playback.json](examples/t44/playback.json)；字段定义见 `src/asrp_core/export_playback.py`（PC2 二进制头见下）。
- **`.blend` 场景引用属性**：每个绑定 Scene 仅存 `asrp_ref`（`asrp-blend-ref/1`）、`asrp_document_id` 与 `asrp_first_save_owner`，不写场景真身或绝对路径；字段定义见 `blender_addon/asrp_blender/blend_ref.py`。
- **`.blend` 网格逐点与附着标记**：导入网格携带逐点原行号 `asrp_source_row` 与身份/附着自定义属性；字段定义见 `blender_addon/asrp_blender/cache_binding.py`。

常用手工输入文件（[patch.json](examples/t44/patch.json)、[job-request.json](examples/t44/job-request.json) 原文）与 PC2 32 字节小端头（`POINTCACHE2\0`、版本 `1`、`58` 点、起始 `0.0`、步距 `1.0`、`46` 帧）：

```json
{
  "format": "asrp-scene-patch/1",
  "ops": [
    {
      "op": "set_material",
      "id": "tissue.tissue",
      "field": "E_mpa",
      "value": 0.03
    },
    {
      "op": "rename",
      "id": "bone.jaw",
      "display_name": "Lower jaw"
    }
  ]
}
```

```json
{
  "job_id": "b6e06e3f-5815-4a2a-a8f8-146874653bb8",
  "document_id": "fa70a17f-e5d8-4869-a454-81f14fc58901",
  "binding_id": "d7508ea9-f9f2-4cf4-9416-56a5bc448249",
  "owner_file": "C:/lab/demo/Owner.blend",
  "store_id": "eea89d48-2582-4c5e-a6e4-b26bdf6a653b",
  "revision": "2ef67f40f793f264d85a21947d243938cef560046b3f63dbe06d16d46637f051",
  "session_id": null,
  "parent_state_id": null,
  "target": "files",
  "trajectory_sha256": "5f4c7897e17d4969515a20b70cafbdaca17bb6750d5c5d35070de72098a827ed"
}
```

```text
50 4f 49 4e 54 43 41 43 48 45 32 00 01 00 00 00 3a 00 00 00 00 00 00 00 00 00 80 3f 2e 00 00 00
```

## 4. 调用方可依赖的保证

- 中断的导入、编辑或回放导出只留在临时目录，绝不在正式路径留下半个版本、半个 blob 或半份导出目录。
- 场景库中已发布的 `store.json`、`blobs/`、`scenes/<R>/` 与 `history/` 永不覆写，也不随关闭文件、另存为或后续编辑自动删除。
- 每次读取版本、视图、结果清单或导出回放都会按字节核对每个引用文件的长度与 SHA-256，单字节损坏即拒绝，绝不静默改用其他文件。
- `scene edit` 在整批补丁全部合法前不落盘任何文件；任一操作非法都会整批拒绝，不产历史事件也不改宿主引用。
- 同一规范化清单始终得到同一版本哈希并共享已有 blob，历史事件各自独立保存；v1 版本未改数值的仅改名编辑保持原 `scene.json` 字节不变（v2 的显示名在清单内，改名会得到新版本）。
- 请求不可用的结果层直接以 `layer_unavailable` 拒绝，绝不用 `physics` 冒充缺失的 `final`。
- 带 `results-required.json` 标记的新运行在正式 `results.json` 发布前不会被当作旧运行放行读取；失败或取消的运行绝不发布 `results.json`。
- 历史运行读取证明封存文件彼此及写者约定自洽（不防整目录重算重封）；`asrp-playback/1` 独立包只在自己的预览网格上播放，绝不附着到场景组织网格。
- 宿主附着缓存前必须同时核对库与版本身份、逐点原始行号（`asrp_source_row`）、静止坐标与面连接，任一检查失败整体回滚并保持原画面不变。
- `.blend` 只存绑定 Scene 的相对路径引用和文档/绑定标识，不存权威场景、数组或本机绝对路径；保存时缓存默认禁用，重开重新核验后才恢复。
- 后台作业结果只归属发起它的文档、路径、绑定 Scene 与同一场景版本；切换其他文件互不干扰，重开若有多条已完成作业待领则均不自动领取。
- 所有 JSON 命令失败时 stdout 为空、stderr 只输出一条结构化错误对象且无未捕获回溯；`export-playback` 拒绝时不遗留本次新建的目录。
