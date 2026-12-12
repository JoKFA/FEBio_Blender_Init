# 16 从实验室导出到 Blender 的完整流程

> 给谁看：照着命令一步步做的研究员。每一节只写命令、它写出什么、去哪里读更多。命令的全部选项、输出键名和拒绝码以 [store-and-results-interface.md](architecture/store-and-results-interface.md) 为准，本页只串顺序。
> v1 已在 [T-55](tasks/T-55.md) 退役（`asrp import-asset`、`asrp check`、`asrp run <scene.json> <trajectory.json>`、`jobs`、原型面板），只在标签 `prototype-2026-12-02` 里可用（[ADR-61](decisions/ADR-61.md)）。按 G-14，本页随产品同步更新。

**一句话**：实验室的静态导出包导入一个场景库，选一份建造配置，把实验室的运动转成一段运动，用一条 `asrp run` 算出结果，导出回放包在 Blender 里播放，再和 Ziva 的导出比较。计算从不在 Blender 里做（[ADR-03](decisions/ADR-03.md)）；Blender 只读结果清单（[06](06-ui.md)）。

```
① 导入导出包 ─→ ② 建造配置 ─→ ③ 转换运动 ─→ ④ asrp run（或显式会话）─→ ⑤ 导出回放 → Blender 播放
   import-bundle    legacy-v1 等    convert-motion      结果清单 results.json              │
                                                                                          └─→ ⑥ asrp compare 对 Ziva 的导出
```

## 0. 开始之前（每台电脑做一次）

1. `uv sync`，再 `uv run asrp doctor`。每一行都应是 `ok`。FEBio 要在 febio.org 免费注册后下载，位置不对时设 `ASRP_FEBIO`。
2. Blender 插件：用 Blender 的 `extension build` 在 `dist/` 下打包，Edit > Preferences > Add-ons > Install from Disk，勾上 ASRP，展开它把 `ASRP project folder` 设成仓库文件夹（有 `pyproject.toml` 的那个）（命令见根目录 [README](../README.md)）。
3. 所有给求解器的路径只用 ASCII。
4. 库、会话目录和建造目录都放在仓库外或 `runs/` 下；Ziva 的导出是实验室的数据，放在仓库外（[12](12-lab-export-checklist.md)）。

```
$ uv run asrp doctor
[ok   ] python       3.13.6 (...\.venv\Scripts\python.exe)
[ok   ] uv           ...\uv.EXE
[ok   ] febio        C:\Program Files\FEBioStudio\bin\febio4.exe (from default install location)
[ok   ] blender      C:\Program Files\Blender Foundation\Blender 5.2\blender.exe (from default install location)
[ok   ] ascii path   ...
```

## 1. ① 把导出包导入场景库

```bash
uv run asrp import-bundle BUNDLE --store STORE
```

`BUNDLE` 是含 `seal.json` 的静态导出目录（Ziva 机器上用 `tools/ziva_machine_export.py` 导出，见 [12](12-lab-export-checklist.md)）。写出：场景库 `STORE` 里一个新的场景版本。输出一行 JSON，其中 `revision` 就是后面所有命令的 `REVISION`，`store_id` 可以给后面的 `--expect-store-id`。同一个包再导入会得到新的版本。

```
{"event_id":"34bee2b0-...","revision":"fd4a6cec...","store_id":"a1bf809e-...","warnings":[]}
```

要看库里有什么：`uv run asrp scene inspect REVISION --store STORE`。详见接口页 2.8 和 [场景与数据](architecture/scene-and-data.md)。

## 2. ② 建造配置

```bash
uv run asrp build REVISION --store STORE --profile PROFILE --out BUILD
```

建造配置（`PROFILE`）决定计算网格、纳入的通道和每类粘连怎么算。`legacy-v1` 是封存的嘴唇回归配置，`demo-v1` 是新演示场景的配置（[build-and-attachments.md](architecture/build-and-attachments.md)）；也可以给配置文件。写出：库外一个尚不存在的目录 `BUILD`，含 `build.json`。`asrp run` 和 `session create` 自己会建造，所以只想算结果时可以跳过这一步，它用来先检查配置能不能用。

```
{"build_id":"f5677e0e...","manifest":"build.json","revision":"f5934ae1...","store_id":"77e60e64-...","warnings":[]}
```

## 3. ③ 把实验室的运动转成一段

```bash
uv run asrp convert-motion MOTION REVISION OUT --store STORE --transitions TABLE --starts-at-rest
```

`MOTION` 是实验室的 `combined_checkpoints.pkl`（只当数据读，不执行文件里的代码），`--transitions TABLE` 给实验室的过渡表，`--starts-at-rest` 是调用方的声明，过渡表也必须说明这段从中性开始，否则拒绝。`STORE` 请写绝对路径。写出：一个 `asrp-segment/1` 文件 `OUT`。`asrp set-motion-title SEGMENT TITLE` 改标题，`asrp list-motions DIRECTORY` 列出一个目录里的段。

```
{"drivers":["jaw01"],"end_frame":28,"landmarks":300,"motion_sha256":"f6f751a8...","revision":"2d7883c2...","segment":"...\\segment_aa.json","start_frame":0,"store_id":"6d429e73-...","table_sha256":"40480c6c...","transitions":["dataV22_AU0_neutral to dataV22_phoneme_AA"],"unused_columns":[...]}
```

格式见接口页 2.1 和 3.1。

## 4. ④ 运行：普通 `asrp run` 或显式会话

普通运行一条命令做完（等价于 `session create`、`session advance --parent root`、`results export-state`）：

```bash
uv run asrp run REVISION SEGMENT --store STORE --expect-store-id UUID --profile PROFILE --runs-dir RUNS --threads 1
```

写出：`RUNS` 下一个 6 字符的会话目录，里面是会话、状态和 `export/` 下可搬移的状态包。成功输出一行 JSON：`session`、`state_id`、`results`（活状态清单）、`export` 和 `warnings`。

```
progress   creating the session
progress   solving the root segment in ...\runs\sface8
progress   solving frame 1 / 46
（中间每隔几帧一行进度，略）
progress   solving frame 46 / 46
progress   checking
progress   publishing
progress   exporting the state
{"export":"...\\runs\\sface8\\export\\results.json","export_sha256":"145ef2bb...","results":"...\\runs\\sface8\\states\\387b87e0...\\results.json","results_sha256":"4ebc71db...","session":"...\\runs\\sface8","session_id":"ced13a6b-...","state_id":"387b87e0...","warnings":["volume_ratio_unmarked_mesh"]}
```

要从一个状态接着往下算（多段运动），用显式会话：

```bash
uv run asrp session create REVISION --store STORE --profile PROFILE --out SESSION
uv run asrp session advance SESSION --parent root --segment SEGMENT
uv run asrp session list-states SESSION
uv run asrp results export-state RESULTS --out OUT
```

`--parent` 填 `root` 或上一个状态的 ID。会话、状态身份和清档见接口页 2.9、2.10 和 [会话与结果](architecture/sessions-and-results.md)。只想直接跑一个现成的模型时用 `asrp run --feb MODEL.feb`（接口页 2.4）。

```
$ uv run asrp session advance session_01 --parent root --segment motions/segment.json
{"parent_state_id":null,"results":"states/2a32bde9.../results.json","results_sha256":"01b092c1...","reused":false,"session_id":"356252a2-...","state_id":"2a32bde9...","warnings":["volume_ratio_unmarked_mesh"]}
```

## 5. ⑤ 导出回放，在 Blender 里播放

```bash
uv run asrp results inspect RESULTS
uv run asrp results export-playback RESULTS --object OBJECT --surface SURFACE --layer physics --out OUT
```

`results inspect` 列出这次结果里的对象、表面和层；`--layer` 取 `physics` 或 `final`（加 `--with-ancestors` 把多段拼成从根到叶的一条）。写出：`OUT` 下的 `playback.json` 和 `playback.pc2`。

```
{"manifest":"playback.json","receipt_sha256":"8e055f89...","results_sha256":"4af99b82..."}
```

Blender 里的步骤（不开面板，插件只剩两个操作）：

1. `Check backend`：在 Edit > Preferences > Add-ons > ASRP 里，`ASRP project folder` 下面的按钮。运行 `asrp doctor`，在状态栏显示后端是否可用。
2. `Load result manifest`：File > Import > `ASRP result manifest (results.json)`。在文件浏览器里选结果清单 `results.json`，在右侧填`Object`、`Surface`、`Layer`（`Physics` 或 `Final`），可选 `Expected manifest SHA-256` 和 `With ancestors`。插件调用上面的 `export-playback` 核验后在自己的网格上预览，空格播放。

宿主约定见 [06](06-ui.md)。

## 6. ⑥ 和 Ziva 比较

```bash
uv run asrp compare RESULTS ZIVA --object OBJECT --surface SURFACE --ziva-physics STREAM --ziva-driver SOURCE_NAME --out OUT
```

`ZIVA` 是 Ziva 机器上导出的目录，放在仓库外。比较前先核对：顶点数、第 0 帧原序静止坐标（差不超过 `1e-4 mm`）、帧数和驱动逐帧一致，不符就拒绝并指出第一处；差多少只作参考，没有合格线（[ADR-17](decisions/ADR-17.md)）。写出：`OUT` 下的 `compare_report.json`、`heatmap.json`、`heatmap_<layer>.f32` 和 `ziva_playback/`。

```
{"layers":{"final":{"available":false,"reason":"no Ziva stream was given for the final layer (--ziva-final)"},"physics":{"max_mm":1.000007...,"mean_mm":0.99999999...}},"out":"...\\compare_out","pairing":{"driver":{...},"frames":47,"rest_gate_mm":0.0001,"rest_max_mm":4.2e-06,"vertices":10240},"report":"compare_report.json"}
```

输出含 Ziva 的形状，所以 `OUT` 也必须在仓库外或 `runs/` 下。拒绝码和键名见接口页 2.7。

## 7. 去哪里读更多

| 想知道 | 看 |
|---|---|
| 每条命令的全部选项、输出键名、拒绝码 | [store-and-results-interface.md](architecture/store-and-results-interface.md) |
| 建造配置、网格、粘连 | [build-and-attachments.md](architecture/build-and-attachments.md) |
| 场景库、会话、结果的结构 | [scene-and-data.md](architecture/scene-and-data.md)、[sessions-and-results.md](architecture/sessions-and-results.md) |
| Blender 里读结果清单 | [06](06-ui.md) |
| 每个 Ziva 设置在 FEBio 里怎么表达、踩过的坑 | [05](05-ziva-to-febio.md)、[05 踩坑清单](05-febio-pits.md) |
| 合理性检查查什么 | [07](07-validation.md) 第 3 节 |
| Ziva 机器上的导出 | [12](12-lab-export-checklist.md) |
| v1 的 12 步流程（历史） | 标签 `prototype-2026-12-02`，说明在 [15](15-prototype.md) 和 [archive/prototype/](archive/prototype/04-v1-architecture.md) |
