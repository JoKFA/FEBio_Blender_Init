# 场景版本库、结果与作业接口

> 返回总览：[系统架构总览](README.md) ｜ 同级规范：[场景与数据](scene-and-data.md) ｜ [会话与结果](sessions-and-results.md)
> 关联决策：[ADR-46](../decisions/ADR-46.md)、[ADR-47](../decisions/ADR-47.md)、[ADR-49](../decisions/ADR-49.md)、[ADR-50](../decisions/ADR-50.md)、[ADR-52](../decisions/ADR-52.md)、[ADR-54](../decisions/ADR-54.md)、[ADR-55](../decisions/ADR-55.md)–[ADR-60](../decisions/ADR-60.md)、[ADR-62](../decisions/ADR-62.md)、[ADR-63](../decisions/ADR-63.md)
> 给谁看：调用命令行、读写版本库/结果/回放/作业文件或接入宿主扩展的工程师。

## 1. 适用范围

场景库接受 v1 归档与 `asrp-scene/2`。v2 提供静态包导入、旧场景迁移、摘要视图与边溯源。v1 专用读取由 [T-55](../tasks/T-55.md) 退役。场景及会话分别见 [场景与数据](scene-and-data.md) 和 [会话与结果](sessions-and-results.md)。首次交付的外部契约由 [ADR-62](../decisions/ADR-62.md) 管理。

## 2. 命令行接口与示例

除 `run` 求解阶段保留原进度与总结文本外，以下命令成功时退出码为 `0` 且 stdout 输出单行 UTF-8 JSON；拒绝时 stdout 为空、stderr 恰输出一条 JSON 对象 `{"actual":…,"at":…,"code":…,"expected":…,"message":…}`，其中 `usage` 与 `cancelled` 退出 `2`，其余退出 `1`。

2.1–2.8 的示例取自合成样本实跑记录（`C:\lab\demo` 为虚构目录；长命令按参数折行排版，执行时为单行）。重跑时场景版本哈希、夹具与运动摘要、几何指纹及 PC2 头不变；UUID、时间戳、耗时、运行目录日期及含这些值的产物摘要会变化。2.9、2.10 的示例只写出命令行和输出的形状：由命令产生的摘要、状态 ID 和 UUID 用 `<STATE_A>`、`<RESULTS_SHA>`、`<SESSION_ID>` 这类占位名表示，不是实跑值。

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

v2 `set_material` 的 `id` 取组织对象 UUID。组织须引用一个独享的 neo-Hookean 材料。可改 `E_mpa`（大于 0）、`nu`（含 0、小于 0.5）、`density_t_per_mm3`（大于 0）。`[地基]` [T-50](../tasks/T-50.md) 起，组织引用独享的 `neo-Hookean` 或 `StVK` 材料都能改上面三项，`field` 还可以是 `model`（值为这两种之一，切换不改三项数值，[ADR-65](../decisions/ADR-65.md)）；新拒绝在 T-50 开工时补进本节。`set_mass_damping` 更新已有的 `solver.damping`，单位 s⁻¹，值须大于或等于 0。两种操作均接受有限 JSON 数字。整批通过创建期校验后才写版本和历史事件。相同的规范数值产生新事件，粘连沿用迁入的 N/mm。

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
asrp run BUILD MOTION --candidate-build --store STORE [--expect-store-id UUID] [--settings FILE] --runs-dir RUNS --threads 1 --keep-xplt
~~~

`BUILD` 取建造输出目录，`MOTION` 为 `asrp-trajectory/1`，`STORE` 是建造所用的场景库。候选运行校验建造身份、成员和运动，然后在运行目录保存建造副本和原运动。FEBio 的工作目录和程序路径须为 ASCII。`--feb`、`--job` 与此模式互斥。可指定 `--threads 1` 做单线程对照，默认请求 4 线程并按 CPU 数截顶。

`--store` 必填，只读。库标识和场景版本号都要和建造记录里封存的一致（`--expect-store-id` 是调用方另加的一道核对），版本在库里读不到报 `missing`，标识不符报 `store_mismatch`，都在创建运行目录之前拒绝。`--runs-dir` 须在库外。结果发布以后，`results inspect` 和 `export-playback` 不再需要这个库。

**会话求解设置**在运行开始时由一个函数解析一次，写进运行记录 `candidate-run.json`（结果清单按摘要引用它）的 `solver_settings`；`session create` 用同一个函数，把同样的内容锁进会话记录。

| 键 | 取值 | 来源记为 |
|---|---|---|
| `analysis` | 场景 `solver.analysis` 声明了就用场景的（只接受 `dynamic`），否则 `dynamic` | `scene` 或 `default` |
| `substeps_per_frame` | `--settings` 文件给了就用它，否则用版本的 `session_defaults.substeps_per_frame`；两处都没有就拒绝，没有默认值 | `settings` 或 `scene` |
| `numerical_damping_rhoi` | `--settings` 文件、版本的 `session_defaults`、`0.0`，按这个先后取第一个有的 | `settings`、`scene` 或 `default` |
| `max_retries` | `8`（一步不收敛后最多重试几次） | `default` |
| `opt_iter` | `10`（自适应步长的目标迭代数，不是硬上限） | `default` |
| `dtmin_fraction` | `1/256`（最小步长占子步步长的比例） | `default` |
| `qn_method` | `BFGS` | `default` |

`solver_settings` 有三部分：`values`（上表）、`sources`（每个值的来源：`{"from":"settings","pointer":"settings.json#/<键>"}`、`{"from":"scene","pointer":"scene.json#/session_defaults/<键>"}` 或 `{"from":"default"}`）、`environment`（FEBio 程序名和 SHA-256、请求线程数、实际线程数、线程环境变量）。

**段设置**写在同一份记录的 `segment_settings`：`interpolation`（`linear` 或 `smooth`）和 `smooth_samples_per_substep`（`4`）。候选运行没有段文件，按 `--settings` 的 `motion_between_frames`、版本的 `session_defaults.motion_between_frames`、`linear` 的先后取；会话只认段文件里写的插值方式。

**这三项不在场景里。** `scene.json#/solver` 只收 `analysis`、`fps`、`damping`、`gravity_mm_per_s2`。导入和迁移在来源里读到子步数、`rhoi` 或帧间插值时，原样写进 `scene.json#/session_defaults`（每项是带 `value` 和 `source` 的参数，和其他参数同一形状），只作为会话的默认值；`scene edit` 改这一块报 `invalid`。所以换子步数不出新场景版本、不重新建造：建会话（或候选运行）时用 `--settings` 给。

`--settings FILE` 的格式是 `asrp-session-settings/1`，两个键都可以省：

```json
{"format":"asrp-session-settings/1","substeps_per_frame":4,"numerical_damping_rhoi":0.25}
```

候选运行的文件还可以写 `motion_between_frames`（`linear` 或 `smooth`）；交给 `session create` 的文件写了它报 `invalid`，因为会话的插值由每段的段文件定。取值范围和场景里原来一样：子步数是正整数（类型必须是整数，`2.0` 不算；`--settings` 文件和 `scene.json#/session_defaults/substeps_per_frame` 同一条规则，场景里写 `2.0` 报 `invalid`，位置 `scene.json#/session_defaults/substeps_per_frame`，在 `session create` 与候选运行解析设置时拒绝，不论 `--settings` 是否另给了整数值：被拒绝的是场景里的声明本身，不是胜出的取值；所以写给 FEBio 的 `<time_steps>` 永远是整数），`rhoi` 在 `[0, 1]` 或等于 `-2`。用到的文件原样复制成 `settings.json`，放进运行目录或会话目录，来源指针指向这份副本。

`session_defaults` 之外，旧版本的 `solver` 下仍带这三项的，建造、候选运行和 `session create` 都拒绝（`invalid`，位置 `scene.json#/solver/<键>`），要重新导入或迁移；首次交付前不做兼容（[ADR-62](../decisions/ADR-62.md)）。

候选运行开始前的拒绝（此时还没有运行目录，求解器没有启动，库没有被写）：
- `usage`：缺 `--store`（退出 `2`）。
- `missing`：`--store` 目录不存在，或库里没有建造记录封存的那个场景版本。
- `store_mismatch`：库标识与建造记录不符，或与 `--expect-store-id` 不符。
- `digest_mismatch`：库里那个版本的清单字节与版本号不符，或建造成员与记录摘要不符。
- `unsupported_format`：`BUILD` 是旧的 `asrp-build/1`（位置 `build.json#/format`）。
- `invalid`：`--runs-dir` 在库内或就是库目录（位置 `--runs-dir`），运动帧率与建造的 `fps` 不符（位置 `<motion>#/fps`），或 `--settings` 和版本的 `session_defaults` 都没有 `substeps_per_frame`（位置 `--settings`）。建造不检查会话求解设置，这一条由候选运行和 `session create` 在解析时拒绝。
- `--settings` 文件：缺失报 `missing`，`format` 不是 `asrp-session-settings/1` 报 `unsupported_format`（位置 `<文件>#/format`），不是严格 JSON（不是 UTF-8、重复键、NaN 等，位置 `<文件>`）、未知键或取值越界报 `invalid`（位置 `<文件>#/<键>`）。这份文件由人手写，键的顺序和空白不限。

执行和合理性检查通过后原子发布 `results.json`。若唯一异常是有限正体积的比值超出 `[0.5, 2.0]`，发布清单并记录 `volume_ratio_out_of_range`。倒置、文本记录缺损、超时或取消会留下诊断和 `results-required.json`。候选清单引用原序 float64 数组和实际驱动样本（`samples.json`：平移曲线是 FEBio 坐标，单位记 `febio_length`，等于几何毫米乘顶层 `physics_length_scale`；转动为 `rad`）。可以用 `results inspect` 验证，用 `export-playback` 导出可用的 `physics` 或 `final`。无 landmark 位移输入时，带绑定的组织缺少 `final` 层。骨表面公开 `physics` 和刚体变换。

#### `--keep-xplt`

在候选、普通场景运行和 `--feb` 模式中请求保留成功求解的 `model.xplt`，供 FEBio Studio 检查。候选数组和 PC2 来自文本节点记录。候选模式下，请求保留的图档缺失或无法读取会阻止发布。

### 2.5 `asrp results inspect`

只读核验并返回 `asrp-results/1` 结果清单，接受正式 `results.json`、含该文件的运行目录、会话状态目录（`SESSION/states/<state_id>`）、`results export-state` 导出的状态包目录，以及含运行记录的旧运行目录或独立 `asrp-playback/1` 回放包目录；可选 `--expect-sha256` 核对规范清单摘要。完整输出见 [results.json](examples/t44/results.json)。

读取会话状态或状态包时，不需要场景库，也不需要本状态或任何祖先状态的续算缓存。会话状态的静止参考面若标 `base: "session_build"`，指向会话 `build/` 内的文件；只有当 `results.json` 位于经核验的 `SESSION/states/<state_id>/` 目录，且会话、状态、建造身份一致时才放行，任何 `..` 路径都拒绝。会话状态与状态包走严格核验路径：清单缺失或损坏时直接拒绝，绝不改用旧运行读取。目录里有会话状态的证据（`state.json`、`segment.json`、`samples.json` 等）时先按会话状态或状态包认定，再看 `subject.kind`；`kind` 与证据矛盾（例如写成旧运行的 `legacy_run`）是 `invalid`，不会交给旧运行读取器。结果按 `(object, surface)` 身份和顶点原序核对，交换两张顶点数相同的表面会被拒绝。核验是完整的：会话状态对照封存建造推出的全部表面与流（缺一条流、缺一张表面都拒绝），状态包对照它自带证据推出的全集；流记录与数组头的比较包含 `base`；状态包里的静止参考面除了自身摘要，还要与所声明表面的几何指纹 `reference_sha256` 一致（换成另一张表面的文件会被拒绝）；状态包表面的静止参考面引用的 `format` 固定为 `asrp-rest-mesh/1`、`path` 固定为 `surfaces/<surface_id>/rest.json`，读者自己推出这两个值而不照抄清单，别的写法（例如 `path` 指向另一张表面的静止面文件）是 `invalid`，位置 `results.json#/surfaces/<i>/rest/<键>`（第一个不符的成员）；状态包清单里的表面 ID 唯一，推出的表面次序已去重，所以重复一张表面（连同它的流与轨道）通不过那一次整体比较；`checks.json` 说某张表面有 `final` 层时，它的数组头必须存在且 `base` 是 `v2.BASES` 里的值，缺头是 `missing` 或 `invalid`（位置为该头的路径 `streams/<surface_id>/final.json`），绝不读成“没有 `final` 层”；清单的 `status.warnings` 必须与 `checks.json` 的警告一致；会话状态与状态包的 `results.json` 里，除文件引用本身（路径、字节数、摘要）之外的每个值，都必须等于封存证据（`state.json` 的身份、`attempt.json`、`input.json` 与 `samples.json`、`checks.json`，以及引用所指的数组）所推出的值：`subject`、`scene`、`coordinates`、`producer`、`status`（已发布的状态读作 `complete`，`status.execution` 不是 `complete` 一律不过；`verification_scope` 与 `warnings` 同理）、`timeline`、每条刚体轨道及其每一帧变换（等于封存的有效输入里该刚体的位姿，也等于刚体 `physics` 数组所对应的位姿）、每张表面和每条流的非引用成员（`producer`、`dtype`、`first_row`、`shape`、`reason`、`base` 等）。`scene`（`format`、`store_id`、`revision`）不取自被核验的清单，而取自状态身份（`state.json#/identity/scene`，已被 `state_id` 覆盖），所以状态包能自证它所属的场景版本：改了包里清单的 `scene.revision` 或 `scene.store_id`（每个被引用的字节都不动）是 `invalid`，位置 `results.json#/scene/<键>`，`results inspect`、`export-playback` 与再次 `export-state` 一律拒绝。会话状态的刚体轨道按封存的有效输入比较。状态包推不出有效位姿：包里的五个证据文件都不带转轴点和通道到对象的映射（这两样在建造里，`input.json` 不进包），所以包的每条刚体轨道，清单里的每个变换须是严格的刚体矩阵（旋转块正交、行列式 `+1`、最后一行恰为 `0 0 0 1`，每个发布帧一个），并须与刚体 `physics` 数组一致。状态包的读者只从清单取三样东西，其余一律由证据推出：表面次序、帧率（由每个数组头的时间线摘要绑定）、刚体变换（按严格刚体矩阵检查）；这是一条类规则，不是逐字段的补丁。这个缺口在此如实写明：状态包对刚体轨道只证明“是与数组一致的刚体运动”，不证明就是会话里封存的那一条（表面的顶点数不足以定出整个矩阵时，一个非刚体矩阵也可能对这些顶点作用相同，所以必须有这条刚体矩阵检查）。读法是把清单与证据推出的清单整体比较一次，不逐字段打补丁；任何不符是 `invalid`，位置指向第一个不符的成员（如 `results.json#/status/execution`、`results.json#/rigid_tracks`）。读回、复用和两个导出共用这一个比较。`session advance` 复用已发布状态、`results export-playback` 与 `results export-state` 用的都是这同一个核验。

```text
.venv/Scripts/python.exe -m asrp_core.cli results inspect
  C:\lab\demo\runs\2026-12-02_trajectory_001\results.json
  --expect-sha256 5be38210f0b2a28cd120e1dd44cc098498118fb64cf1e6347015af5a14891605
# exit 0, stdout (truncated):
{"coordinates":{"length_unit":"mm","space":"world","up":"Z","vertex_order":"source_rows_0_based"},"evidence":[{"bytes":617,"format":"obj","path":"jaw.obj",…
```

可能遇到的拒绝：
- `usage`：缺少路径参数或 `--expect-sha256` 不是 64 位小写十六进制（退出 `2`）。
- `missing`：路径不存在、目录无可读结果/运行记录/旧包、存在 `results-required.json` 但缺正式 `results.json`，或被引用的静止面、数组或证据文件缺失。
- `unsupported_format`：传入非 `results.json` 普通文件、未知格式版本、非场景生成模式（如 `--feb`），或外部参考包（含顶层 `topology`）。
- `digest_mismatch`：清单与 `--expect-sha256` 不符，或任一证据/数组/静止面/四面体/会话建造引用文件与记录摘要不符。
- `invalid`：非规范 JSON、路径非法或越界、`base: "session_build"` 的清单不在有效的会话状态目录内、会话/状态/建造身份矛盾、运行未完成、表面身份或原序不符、报告与 `provenance.json` 或层文件矛盾、数组或 PC2 头/长度/数值异常。
- `io`：读取结果文件发生文件系统错误。

### 2.6 `asrp results export-playback`

从经核验的结果清单（运行结果、会话状态或状态包）中导出指定对象、参考表面与结果层（`physics` 或 `final`）的 `playback.json`（`asrp-playback/2`）与 `playback.pc2` 到 `--out` 目录。完整收据见 [playback.json](examples/t44/playback.json)。

会话状态和状态包不预存 `.pc2`，本命令按需从 float64 `.npy` 数组转换生成；导出不需要场景库，也不需要任何续算缓存。从子状态导出时，数组只含该状态发布的帧：`playback.pc2` 头的起始帧保持 `0.0`、采样步距保持 `1.0`，收据的 `first_row` 保持 `0`（它是该状态自己数组里的行号），收据的 `absolute_frames` 从 `parent_end_frame + 1` 开始，列出这些行对应的绝对帧。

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
- `layer_unavailable`：请求的结果层不可用（`at` 为 `streams`，`actual` 给出固定原因码：`no_display_processing`、`landmark_layer_not_applied`、`display_only_surface`，或声明 `base: "physics"` 的绑定面所属对象未在本建造中求解时的 `object_not_solved`）。
- `digest_mismatch`：清单与 `--expect-sha256` 不符、源文件与记录/指纹不符，或已有输出目录中的收据/缓存损坏。
- `conflict`：`--out` 已存在但非普通目录、文件集合不符、含符号链接/联接点，或属于另一请求的导出。
- `invalid`：绝对帧不连续或秒表非等距、`first_row` 非 0、数组形状或表面原序不符（含顶点数相同的两张表面被调换）、转 float32 溢出、输出目录名非法，或输入结果校验失败。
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

**导入时生成组织网格 `[地基]`**：现在 `import-bundle` 不写 `preferred_tet`，导入的组织只能在建造配置里选规则格子。[T-57](../tasks/T-57.md) 起，导入给每块软组织生成一次按表面判材料的格子写进 `preferred_tet`，在库内按输入摘要缓存，再导入同一表面不再生成。分不分开开口是按组织的开关，默认焊接；用 `scene edit` 改开关会发布新场景版本，并重新生成那块组织的网格（[ADR-64](../decisions/ADR-64.md)）。新选项、进度输出、取消和拒绝在 T-57 开工时补进本节。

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
| `invalid` | 非法 JSON、不安全路径、未知可执行字段或权重域；导出包未写长度单位时指向 `session_report.json#/linear_unit`。v1 迁移的绑定网格与组织来源不符时指向 `<binding>#/mesh`，绑定数据不可用时指向对应字段（如 `#/weights`、`#/bind_pre`）。v2 清单的来源键与行内来源指针不符时指向 `scene.json#/source_to_id/<key>`（键按 JSON Pointer 转义）。缺少必要处理原因时指向对应 `handling`，权重 blob 与边的有序表面不符时指向 `scene.json#/attachments/<i>/source_weights/blob`。旧 `asrp-scene/2` 清单仍含已改名的 `display_binding` 键时指向 `scene.json#/display_binding`，消息提示重新导入场景（见 [场景与数据](scene-and-data.md)）。库位于来源内时指向 `--store` |

v2 已知限制（调用方可见）：

- **重导入换身份**：同一导出包再导入一次得到新 ID 和新 `R`，绑在旧版本上的结果和 `.blend` 引用不跟过去。想保留身份就在原版本上 `scene edit`，不要重导。重导还会多记一条历史事件，并从来源补回库里被删掉的同摘要 blob。
- **v2 编辑范围**：可改名、编辑独享 neo-Hookean 材料的数值，以及场景已声明的质量阻尼。`[地基]` [T-50](../tasks/T-50.md) 起还可在 `neo-Hookean` 与 `StVK` 之间切换组织本构（[ADR-65](../decisions/ADR-65.md)）。
- **v2 运行范围**：建造、候选冷启动、会话（`session create`、`advance`、`clear-archive`）、结果核验、回放导出和单状态导出（`results export-state`）支持迁入的单组织场景及多张显示绑定表面。普通库运行和作业登记仍走 v1，统一入口由 [T-55](../tasks/T-55.md) 承接。
- **插件还不能挂 v2**：Blender 插件只认 `asrp-scene-view/1`，读 v2 随 [T-55](../tasks/T-55.md)。
- **写锁只管场景发布**：`.writer.lock` 只由导入、迁移、编辑占用；`run --job` 的作业登记不占锁，也不报 `store_busy`。
- **单用户 Windows 本机**：写锁用 Windows 文件锁；库路径不再拒绝 8.3 短名，短名和长名视为同一个文件。
- **首选四面体网格原样入库**：迁移保存原始字节和摘要；建造在 `tetmesh.load` 转换之前检查索引原始行。
- **纤维只列来源**：纤维不参与求解；材料连线认不出的纤维标 `missing_body`，不报错。

### 2.9 `asrp session`（会话创建、推进与清档）

会话围绕一份不可变建造维护一棵状态树。长度单位 `mm`、力 `N`、应力 `MPa`、时间 `s`；所有帧号都是绝对整数帧。下文 `REVISION`、`STATE` 为 64 位小写十六进制，`UUID` 为 UUIDv4。会话目录与状态目录的内容见 3.2，段文件见 3.1。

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

执行期间 stdout 与 stderr 静默，进度写在 `SESSION/work/active.json`（见 3.2）。按 Ctrl+C 取消时终止求解子进程树并返回 `cancelled`（退出 `2`）。

成功规则：
- **先复用**：命令先算出状态身份（3.2）。同一父状态、同一有效输入的子状态若已发布且全部已发布文件校验完整，直接复用并更新 `current.json`，返回 `reused: true`，不重新求解，也不看父状态的续算缓存；所以父缓存被 `clear-archive` 清掉以后，重发已完成的请求仍然成功。同身份状态已存在但损坏则拒绝，绝不覆盖。
- 没有这样的子状态时才需要父状态的续算缓存：存档与 plot 文件须同时存在且与 `state.json#/cache` 的记录一致，否则见下表。
- 根段发布绝对帧 `0..end_frame`；子段发布 `parent_end_frame + 1 .. end_frame`，父末帧仍归父状态。
- 动手前按顺序核对：`SESSION` 的全路径只含 ASCII 且不超过 100 个字符（与 `session create` 的 `--out` 同一条规则，会话目录搬走后可能不再满足，要在求解之前拒绝，不能算完才在发布时撞上 Windows 路径上限）；`session.json` 的格式；提交规则 `policy`；读取并核验建造；封存摘要（见 3.2 的“会话封存”）；建造 ID；锁定的求解环境；父状态。`advance` 与 `clear-archive` 在这几步上顺序相同：格式、`policy`、读建造、封存、建造 ID，`clear-archive` 再核目标状态。
- 求解器输入在启动前按计划回核；结束后对全部原始文本记录（取整、去重与挑帧之前）做硬门核对。新续算档只在满足下面四条时才接受：FEBio 正常结束；日志里的“converged at”时刻都是有限数（`nan`、`inf` 是 `solver_failed`，位置 `model.log`，与读不出来的时刻同样处理）且不递减（相等允许，往回走才拒绝：FEBio 只打印 6 位有效数字，大的绝对时间上健康的相邻步会打印出同一个时刻，实测三个相邻步都打印 `10000`）；最后收敛时刻等于计划末时，按日志的打印精度判（6 位有效数字：记录文本等于计划末时按 6 位有效数字写出的文本，或与之相差不超过该文本末位的半个单位）；日志在最后收敛步之后确有最终写档记录，且写出的存档文件通过对 FEBio 存档的结构核对（见 3.2 的“续算缓存”）。
- 求解失败时 `solver_failed` 的消息是日志里 FEBio 自己报的原因（与 T-46 的候选运行同一个读法：错误框里的话，如“负雅可比”；日志没有错误框时是“FEBio 因错误停止”），不是一句笼统的“没有正常结束”；日志读法认得的其他具体失败也一样把原因写进消息，例如正常结束却写着 `No contact pairs found` 时，消息说 “No contact pairs found”（接触对为空）；位置仍是 `model.log`。
- 全部适用的硬检查通过后，整目录原子发布到 `SESSION/states/<state_id>/`，再原子更新 `SESSION/current.json`。若唯一异常是有限正四面体体积比超出 `[0.5, 2.0]`，或重力下垂偏离估计（`sag_outside_estimate`，见 3.1），仍发布状态，并在 `checks.json` 记录明细，在 stdout 的 `warnings`（警告代码字符串的数组）里给出 `volume_ratio_out_of_range` 或 `sag_outside_estimate`。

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
| `unsupported` | `1` | 会话锁定的提交规则不是本程序支持的（`session.json#/policy`，`advance` 与 `clear-archive` 都在求解或移除之前拒绝，不按本程序自己的规则代判）；本段相邻两帧的计划时刻按 9 位有效数字写出后相同，记录无法区分（`<segment>#/end_frame`，求解前拒绝；只看写出的文本是否相同，文本不同就不拒绝，例如 1 fps 下第 100000000 帧与第 100000001 帧写作 `100000000` 与 `100000001`） |
| `digest_mismatch` | `1` | `session.json`、`build.json#/build_id`、建造成员、父状态或已存在的同身份状态的 `state_id` 与已封存成员摘要不符；`session.json` 的封存摘要与它所封存的成员（锁定的求解设置、输出计划、提交规则、建造身份）不符，或缺了其中任一成员，即创建之后有人改过或删去这些成员（`session.json#/solver_settings`，求解之前拒绝，不运行、不发布）；或父状态续算缓存的文件存在但大小或 SHA-256 与记录不符（`state.json#/cache/archive` 或 `state.json#/cache/plot`） |
| `environment_mismatch` | `1` | 本机 FEBio 程序名或 SHA-256、实际线程数、线程环境变量与创建会话时锁定的不符（`session.json#/solver_settings/environment/<key>`） |
| `recompute_required` | `1` | 需要续算缓存而存档或 plot 文件缺失（`state.json#/cache/archive` 或 `state.json#/cache/plot`）；需从仍有缓存的祖先或根重新计算 |
| `solver_failed` | `1` | 求解超时（`--timeout`）；FEBio 无法载入父档；异常退出、日志出现错误终止（消息是日志里 FEBio 报的原因）或 `No contact pairs found`（消息写明这一原因）；日志的收敛时刻不是有限数（`nan`、`inf`）或往回走（后一个小于前一个）；最后收敛时刻未达计划末时（按 6 位有效数字的打印精度判，容差为末位半个单位）；最后收敛步之后缺少最终写档记录；或写出的存档文件不是 FEBio 存档（结构核对不过，不发布，位置 `model.log`） |
| `invalid` | `1` | `--parent`、`--timeout` 非法；`SESSION` 的全路径含非 ASCII 字符或超过 100 个字符（`SESSION`，求解之前拒绝）；会话或父状态身份结构矛盾；段输入未过校验（见 3.1 的表，接头不符填 `actual` 和 `expected`）；启动前读回的求解输入与计划不符（`model.feb`，消息指出元素）；原始记录未过硬门（数量、时间不严格递增、时刻不等于计划的绝对帧时间（按打印精度判：记录里的时间文本必须等于计划时刻按 9 位有效数字写出的文本，或与之相差不超过该文本末位的半个单位）、末时不对、节点 ID 缺重错、行截断或有多余尾行、非有限值，位置 `<文件>#/records/<i>/time` 或 `<文件>#/records/<i>/rows`（`<文件>` 是出错的那份文本：`positions.txt`，对照谱系还有 `velocities.txt`、`stresses.txt`））；物理必做检查失败（硬粘连 `b` 或有效弹簧锚 `b2` 误差 `>= 0.001 mm`，`gravity` 根段的重力下垂不超过估计的 `1e-6` 倍的检查 `c`（偏离估计但不为零只是警告，见 3.1），四面体倒置、零体积或非有限 `d`（会话里 `[0.5, 2]` 只是警告带；原型 `asrp run` 按 [07](../07-validation.md) 检查 (d) 的范围判），位置 `checks.json#/objects/<object_id>/checks/<b,b2,c,d>`）；受驱的绑定表面无流、空流或控制未生效（`checks.json#/surfaces/<surface_id>/layers/final`；受驱指控制值加到基底后至少改变一个 float64 坐标，加上去任何坐标都不变的残差不算，见 [会话与结果](sessions-and-results.md) 第 3 节“分层边界”） |
| `io` | `1` | 文件系统错误（指向出错路径）。状态目录已发布而更新 `current.json` 失败时，`at` 为 `current.json`，`actual` 为已发布的 `state_id`；重发同一请求即复用该状态并推进指针 |

#### `asrp session clear-archive`

```console
asrp session clear-archive SESSION --state STATE
```

在会话写锁下核验会话与目标状态身份，移除该状态的续算缓存（`cache/` 内的存档与配对 plot 文件）。移除任何东西之前，按与 `advance` 相同的顺序核对：`session.json` 的格式、`policy`（与 `advance` 一样，另一个值是 `unsupported`，位置 `session.json#/policy`；缺失按封存不符算）、读建造、`session.json` 的封存、建造 ID，再核 `state.json` 的格式和状态身份（身份结构、摘要等于 `--state`、`session_id` 一致）；任何一项不过就拒绝，`cache/` 原样保留。清除不核对缓存文件的摘要：缓存损坏时，清除就是补救办法。目录里有任何东西被移除时返回 `removed: true`，缓存已空或已清过再次调用仍成功并返回 `removed: false`。操作不改 `results.json` 的任何字节、不改 `state_id`、不改 `state.json`，也不动 `current.json`。清理后该状态仍可 `results inspect`、`results export-playback` 与 `results export-state`；以它为 `--parent` 且没有已发布的同输入子状态时，`advance` 报 `recompute_required`。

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
- `unsupported`：会话锁定的提交规则不是本程序支持的（`session.json#/policy`，什么都不删）。
- `digest_mismatch`：会话、建造或目标状态的记录摘要不符（不含缓存文件内容）；`session.json` 的封存与它封存的成员不符，或缺了其中任一成员（`session.json#/solver_settings`，什么都不删）。
- `invalid`：`--state` 不是 64 位小写十六进制，或状态记录的 `session_id`、身份结构非法。
- `io`：删除缓存发生文件系统错误（如文件被占用）。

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
| `drivers` | 是（没有驱动时写 `{}`） | 对象：驱动的 `channel`（ASCII 字符串）→ 长度为 `end_frame - start_frame + 1` 的数组；每行 16 个有限数字，表示行优先的 4×4 刚体齐次变换 `[r00,r01,r02,tx, r10,r11,r12,ty, r20,r21,r22,tz, 0,0,0,1]`，世界坐标，几何 `mm`，Z 向上。行的合法性按 `asrp-trajectory/1` 矩阵所用的同一条规则、同一个函数判定，不另设容差（各元素允许 `1e-6` 的舍入）。通过校验的行只换算一次成**有效位姿**：3×3 部分换成最近的真旋转，末行置为精确的 `0,0,0,1`，平动不变；初始化判定、接头比较、状态身份、取样、求解器和刚体表面的 `physics` 都用这同一个有效位姿。旋转交给 FEBio 时取有效旋转的轴角（转角 `0..180°`，半圈附近也精确），所以六位小数舍入的 179.9° 输入发出的仍是 179.9°；转角限制见下方“刚体转动” |
| `landmarks` | 是（没有控制时写 `{}`） | 扁平对象：landmark 通道键（ASCII 字符串，即各显示绑定蒙皮文件 `names` 里的名字，全场景不重名，不按表面分组）→ 长度为 `end_frame - start_frame + 1` 的数组；每行 `[dx, dy, dz]` 三个有限数字，表示相对静止面的世界位移，几何 `mm` |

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
- 这条规则取代旧的“相对静止转角接近 `180°`（超过 `180° − 0.057°`）一律拒绝”：旧限制来自旧换算公式用转角的正弦去除反对称部分，在半圈附近数值不稳，不是 FEBio 的限制。候选冷启动入口共用同一换算。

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
- `session.json`（`asrp-session/1`）：`session_id`、来源场景三元组（`store_id`、`revision`、`format`）、唯一一份 `build/build.json` 的路径与 `build_id`、锁定的 `solver_settings`（`values`、`sources`、`environment`，与 2.4 相同）、提交规则标识 `policy`、输出计划 `output_plan`，以及创建时写下的封存摘要 `seal`。
  - **会话封存**：`seal` 是 `canonical({"build_id":…, "output_plan":…, "policy":…, "solver_settings":…})` 的 SHA-256，四个成员取 `session.json` 里的值，浮点数按仓库的规范 JSON 写法。`advance` 与 `clear-archive` 在动手之前（求解、复用、移除缓存之前）重算它：不等于 `seal` 就是 `digest_mismatch`，位置 `session.json#/solver_settings`，没有任何东西被写或被删。缺了任何一个被封存的成员（`build_id`、`output_plan`、`policy`、`solver_settings`）与改过一样，同样是 `digest_mismatch`、同一位置，不是没有位置的 `invalid`。顺序（`advance` 与 `clear-archive` 相同）：先判格式，再判 `policy` 是不是本程序支持的（`policy` 写着另一个值是 `unsupported`，位置 `session.json#/policy`；`policy` 缺失按缺成员算封存不符），再读建造，再核封存，最后核建造 ID。原因：锁定的子步数等在创建后被手工改动，会让之后每个状态在“锁定设置”的名义下用另一套设置求解，而状态身份里记的还是原来那套。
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
  policy               // "asrp-session-checks/1"
}))
```

- `scene` 是会话建造所基于的场景版本 `{format, store_id, revision}`，与 `session.json#/scene` 相同。身份因此覆盖场景版本：两个读者都从这里（不从被核验的清单）取 `results.json#/scene`，状态包由此自证场景。
- `session_id` 在 `session create` 时随机生成，所以 `state_id` 只在一个会话内是键：两个会话做同样的计算得到不同的 `state_id`，跨会话比较等价性要比结果摘要。
- `input_sha256` 是 `input.json` 字节的 SHA-256。`input.json` 记录有效输入：帧区间（`start_frame`、`end_frame`）；完整的 `initialization` 对象（含 `settle_until_frame`）；`interpolation`；每帧全部直接与派生刚体变换（无损，不论该刚体是否产生求解器曲线）；每帧全部已绑定的 landmark 控制值；实际送入 FEBio 的驱动曲线采样点和必达时间表。原始段文件只留作证据，不进入 `state_id`：调整 JSON 空白或键序、显式保持父末值还是省略通道、增删全零或全单位的未知通道，都不改变 `state_id`；改变 `settle_until_frame`，或移动一个没有求解器曲线的刚体面，则产生新的 `state_id`。有效输入里的数在计入身份和生成样本之前先把负零换成零（`-0.0` → `0.0`），所以把一个省略的中性通道显式写成 `[-0.0, 0, 0]` 也是同一个状态；原始段文件的字节照样留作证据。
- `settings_sha256` 是 `canonical({"solver_settings":…, "segment_settings":…})` 的 SHA-256，其中 `solver_settings` 是 `session.json#/solver_settings` 的整体（`values`、`sources` 与 `environment`，两个线程数都在内），`segment_settings` 是本段的插值方式与 `smooth_samples_per_substep`。
- `output_plan_sha256` 是 `output_plan.json` 字节的 SHA-256，记录根段确定的输出节点和数据通道。普通会话只写显示和必做检查所需节点的位置，不写速度、应力和没人读的刚体桩；对照谱系由 `session create --comparison` 建的会话产生：根段起写全部节点的位置与速度和全部单元的应力，这个选择锁在 `session.json#/output_plan`（`ordinary` 或 `comparison`），所以两种谱系永不共享状态。
- 浮点数按仓库的规范 JSON 写法写出。读者只用状态目录里的文件就能重算 `state_id`：`attempt.json#/settings` 原样保存整个 `{"solver_settings":…,"segment_settings":…}`，`settings_sha256` 就是它的规范 JSON 摘要。
- 不进入 `state_id`：原始段文件字节、目录路径、尝试 UUID、时间戳、超时、当前指针、输出数组、日志，以及 `cache/`。

**会话结果清单（`asrp-results/1`）**：键集不变：顶层仍是原来的 11 个键，`subject` 仍是 9 个键：`kind`、`id`（`session-state.<state_id>`）、`session_id`、`state_id`、`parent_state_id`、`build_id`、`continuable`、`absent_reason`、`recorded_run_id`（`null`）。段文件、锁定设置、样本和检查报告是 `evidence` 里按摘要列出的文件（`segment.json`、`samples.json`、`checks.json`、`attempt.json`、`state.json`）。数组流沿用 `array` 加 `header`（`asrp-display/2`）的写法。
- 会话状态：`subject.kind` 为 `"session_state"`，`continuable` 为 `true`，`absent_reason` 为 `null`。`continuable` 只表示这是一个可以被指定为 `--parent` 的会话状态，不说明续算缓存此刻在不在，清档也绝不改这个文件的字节。`surfaces[].rest` 多一个可选成员 `base`：会话状态里是 `"session_build"`，指向会话 `build/` 内的路径；导出包和其他产生者的清单都不写这个成员。
- 状态包：`subject.kind` 为 `"session_state_export"`，`continuable` 为 `false`，`absent_reason` 为 `"exported_state"`。静止参考面复制进包，路径改为包内相对路径。包的 `scene` 取自它自带的 `state.json` 身份；包的刚体轨道只证明是与数组一致的刚体运动，缺口见 2.5。
- 数组：每个 `(object, surface, layer)` 一个小端 float64 `.npy`，形状 `[frames, vertices, 3]`，几何 `mm`、世界坐标、Z 向上、顶点按原始行序。不写也不引用派生 `.pc2`。
- 绝对帧归属：根状态发布 `0..end_frame`；子状态发布 `parent_end_frame + 1 .. end_frame`。向子状态要父末帧 `parent_end_frame` 属于越界。
- 层与基底：公开层名只有 `physics` 与 `final`。带显示绑定的表面在场景 `display_bindings` 里显式声明 `base: "physics"` 或 `"rest"`。`base: "physics"`：`final = physics + W @ T`；所属对象未在本建造中求解时 `final` 不可用，原因 `object_not_solved`，绝不改用静止面。`base: "rest"`：纯参考面，`final = rest + W @ T`，没有 `physics` 层（`display_only_surface`）。刚体表面不论是否参与有限元求解，都由封存的驱动变换产生 `physics`，没有 `final`（`no_display_processing`）。每个已发布的 `final` 流都注明所用基底（流记录的成员 `base`，值为 `"physics"` 或 `"rest"`）。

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
- 所有 JSON 命令失败时 stdout 为空、stderr 只输出一条结构化错误对象且无未捕获回溯；`export-playback` 与 `export-state` 拒绝时不遗留本次新建的目录。
- 每个会话同一时刻只有一个写入者（`advance` 或 `clear-archive`）；另一个写入者立刻收到 `session_busy`，只读核验与导出不被写锁阻塞。进程退出或被强杀时操作系统释放锁，残留的 `.writer.lock` 不会卡住后续写入。
- 会话创建时锁定的求解设置、输出计划、提交规则和建造身份被封存：创建之后手工改过其中任何一项，`advance` 与 `clear-archive` 都在动手前拒绝（`digest_mismatch`），不会用另一套设置算出一个仍记着原设置的状态；`advance` 对 `SESSION` 路径的 ASCII 与 100 个字符限制和 `create` 一致。
- 父状态的目录、历史样本、结果数组与续算缓存永不被子段改写。续算总是在全新的私有尝试目录里用父缓存的已校验副本和相对文件名运行；把整个会话目录搬到另一条 ASCII 路径后仍可继续续算。
- 中断或失败的 `advance`（求解被强杀、续算首次写档后被杀、超时、检查未过）不发布半成品状态，不改父状态和 `current.json`，诊断留在 `work/`。
- 发布分两步：整目录原子改名进 `states/<state_id>/`，再原子替换 `current.json`。进程恰在两步之间被强杀时，新状态已完整可读（可按 `state_id` 访问），`current.json` 仍指向旧状态；重发同一请求会校验并复用该状态，同时把 `current.json` 推进过去。
- 同一父状态、同一有效输入的重试复用已校验的现存状态（`reused: true`，不重新求解），即使父状态的续算缓存已被清掉；同一父状态配不同的有效输入分叉出互不覆盖的子状态。同身份状态已损坏时重试直接拒绝，不重算覆写。
- 会话状态与状态包不依赖场景库，也不依赖任何续算缓存，就能完成核验、读数组、回放导出和再导出；状态包的场景版本由状态身份证明，不取自被核验的清单本身；读取从不回退到旧运行读取器，清单缺失或损坏也按严格路径拒绝。
- 续算缓存的存档与 plot 文件成对生效（缺任何一个 `recompute_required`，内容不符 `digest_mismatch`）。`clear-archive` 被中断时不会留下半份缓存，重复清理同一状态仍成功，不改变 `results.json` 的字节、`state.json` 和 `state_id`。
- 原始求解输出在取整、去重或挑帧之前先过硬门：帧数不对、时刻错位（时间文本既不等于计划时刻的 9 位有效数字写法，也不在其末位半个单位之内）、行截断、节点不符、非有限值、倒置或零体积四面体、硬粘连或有效弹簧锚漂移超限，以及受驱的绑定表面产生空结果或控制未到达，都阻止状态发布。
- 结果按 `(object, surface)` 身份与顶点原序严格核对：交换两张顶点数相同的表面，在会话读取和状态包读取中都被拒绝；声明 `base: "physics"` 的绑定面，所属对象未求解时绝不用静止面算 `final`。
- 从子状态导出的 `playback.pc2` 头保持起始 `0.0`、步距 `1.0`，实际绝对帧记在 `playback.json`。
