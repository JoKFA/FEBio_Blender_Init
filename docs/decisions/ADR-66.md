# ADR-66：普通运行即会话一段、运动只留段格式、深审计走 `results inspect --deep`

**状态**　已定（2026-12-11）；按 [ADR-62](ADR-62.md) 五步定 [T-55](../tasks/T-55.md) 的三个研究员接口；修改 [ADR-63](ADR-63.md) 第 1 条里“`convert-motion` 的输出不用改”

## 决定

1. **普通运行**：
   - `asrp run REVISION SEGMENT --store STORE --profile PROFILE` 依次建会话、从根推进这一段、导出这个状态，和手动走 `session create`、`session advance`、`results export-state` 三步得到同样的结果。
   - 成功时 stdout 只输出一份 JSON，列出会话、状态、活结果和导出清单的路径与摘要；进度和错误走 stderr。
   - `--profile` 必填，不猜默认建造配置。会话目录是 `<runs-dir>/s` 加 5 位十六进制，守住 100 字符的路径上限。
   - 已提交后导出失败，报出已提交的状态和恢复命令，不把已发布的状态标成失败。`--feb` 照旧直接跑一份 FEBio 输入。
2. **运动只留一种格式 `asrp-segment/1`**：
   - `convert-motion` 按场景驱动的 `channel` 把实验室运动文件转成段。可省的 `source`、`title` 只作说明，不进有效运动和状态身份。
   - 不升版本号：段格式还没交付实验室。`asrp-trajectory/1` 随 T-55 删除，不做适配（[ADR-61](ADR-61.md)）。
   - `--transitions` 读实验室自己的过渡表（控制器仓库的 `automation/deformation_path_db.json`）：`deformation_paths` 是过渡名到路径字符串的表，`state_map` 是昵称到姿态名的表。
   - 运动的下颌列对哪个驱动由 `--driver` 给出；省略时取场景里唯一的铰链驱动，没有或不止一个时拒绝，不写死关节名。
3. **深审计**：
   - 入口是 `asrp results inspect RESULTS --deep`，只对会话活状态。它从证据重算物理和显示数组，重读 `model.log`，由建造重写 `model.feb` 并逐字节对照存档。任一份不符就拒绝，并指出第一处。
   - 深审计不重新求解。日常读回和 `session advance` 不变。
   - 导出包没有完整的建造和求解输入，报 `unsupported`；子段缺父输入时报 `missing`。
   - 状态由另一版写入器建造，或发布时的 numpy 版本与当前不同，报 `unsupported` 并写明哪一项，不报 `invalid`：后续卡改写入器后，旧状态重写不出同样的字节，这不说明证据被改。

## 五步记录

1. **查先例**（2026-12-11 读的官方页）：
   - **组合命令**：[`docker container run`](https://docs.docker.com/reference/cli/docker/container/run/) 的 Description 说它在新容器里跑一条命令，需要时先拉镜像，再建好并启动容器。[`git pull`](https://git-scm.com/docs/git-pull) 的 DESCRIPTION 说它先用同样的参数跑 `git fetch`，再合并或变基。两者都是上层命令组合底层命令，底层命令仍可单独用。第 1 条照做。
   - **名字不进内容身份**：[`git hash-object`](https://git-scm.com/docs/git-hash-object) 的 OPTIONS 里 `--path` 一项说文件位置不直接影响对象 ID。[`docker image tag`](https://docs.docker.com/reference/cli/docker/image/tag/) 的 Description 说它建一个指向源镜像的标签。第 2 条的 `source`、`title` 照做。
   - **深查要显式调用**：[`git fsck`](https://git-scm.com/docs/git-fsck) 的 DESCRIPTION 说它核对对象库里对象的连通和有效；它是单独的命令，日常读写不跑它，深浅用选项分（`--connectivity-only` 不读文件内容，只查连通，更浅更快）。[`zpool scrub`](https://openzfs.github.io/openzfs-docs/man/master/8/zpool-scrub.8.html) 逐块核校验和，进度在 `zpool status` 里看，`-p` 暂停，`-s` 停止。
   - 第 3 条和先例一样：深查不混进日常读写，给进度，能停。入口用选项而不是新命令，因为输入、身份核对和报告格式都和 `results inspect` 相同。
2. **时间预算**：
   - `convert-motion` 一个段约 1 秒，大表接近 10 秒时给进度。
   - `asrp run` 约 1 秒内给出第一行阶段；求解要几分钟，所以超过 10 秒给阶段和求解进度，Ctrl+C 停求解并清理失败尝试。
   - 深审计按读整份证据算，超过 10 秒给阶段进度并可取消，不改原状态。
3. **实测**：
   - 三个命令还不存在。先在 T-55 起点上实测它们依赖的两件事，范围如下：
     - 嘴唇 M-1 走候选入口，新对封存最大 1.33e-10 mm；会话根对冷启动只比了第 0–14 帧，差 0 mm。
     - 无头 Blender 读候选导出的两层 47 帧，最大 7.6e-6 mm（float32 舍入）；故意对调两行会被判错。
   - 2026-12-11 补测会话这条路：嘴唇 lips-ours 整段 47 帧作为一个会话根，两层对封存最大 1.33e-10 mm；用 `results export-playback` 导出后，无头 Blender 逐帧读，对封存数组最大 7.6e-6 mm。对调两行、移动一个静止顶点、翻转一个面，三种坏例都被判错。
   - 三个命令的用时在第 2、3、5 片验收时补进本节。超预算就回到本 ADR 改。
4. **记 ADR**：本页。
5. **独立复核**：在 T-55 的设计审查里比对上面的引用和原始页面。

## 放弃的方案

- 普通运行保留 v1 轨迹路径，加适配层：ADR-61 已定不兼容 v1。
- `asrp run` 默认一个建造配置：猜错时结果和封存基线对不上，却不报错。
- 升到 `asrp-segment/2` 或在段里加单位字段：段格式还没交付，单位由格式号定（mm–N–MPa–s）。
- 深审计放进 `session advance` 或每次读回：每次都要重读全部证据，慢；T-55 起步约束已排除。
- 另设顶层 `asrp audit` 命令：输入和报告与 `results inspect` 重复。
- 给候选过渡分支写深审计：候选在 T-55 第 5 片就删。

## 后果

- [接口页](../architecture/sessions-and-results.md) 和 [store-and-results-interface](../architecture/store-and-results-interface.md) 按本页写命令、拒绝和输出；T-55 按片实现。
- 实验室首交时，本页三个接口都按 ADR-62 的登记表逐项确认实际调用。

返回 [决策索引](../10-decisions.md)
