# ADR-65：软组织本构按组织可选：neo-Hookean（默认）与 StVK

**状态**　已定（2026-12-11）；扩展 [ADR-55](ADR-55.md) 第 3 条在 `asrp-scene/2` 上的编辑范围

## 决定

1. **两种本构**：软组织材料的 `model` 可选 `neo-Hookean`（默认）或 `StVK`，按组织各自声明在场景版本里。两者共用杨氏模量 `E_mpa`、泊松比 `nu`、密度 `density_t_per_mm3`，切换本构不改这三个值。`BaraffWitkinZiva` 只给皮肤布料（[T-51](../tasks/T-51.md)），组织不能选。
2. **写进 FEBio**：`neo-Hookean` 写 FEBio 的 `neo-Hookean`；`StVK` 写 `isotropic elastic`。FEBio 特性手册给它的应变能是 `W = ½λ(tr E)² + μ E:E`，就是 StVK；手册另有一个 `St.Venant-Kirchhoff` 类型，参数相同。[T-50](../tasks/T-50.md) 开工先在 FEBio 4.13 上用单个四面体单轴拉伸对手算核对所选类型，再写代码。
3. **怎么切换**：用 `scene edit` 的 `set_material`，`field` 为 `model`。一批补丁可以同时切多块组织，发布一个新场景版本；按 [ADR-47](ADR-47.md) 第 3 条重新建造、新开会话。不用新材料重算旧弹簧刚度（[ADR-48](ADR-48.md)）。切回原来的本构，建造与原来的逐字节相同。
4. **导入 Ziva 静态包**：
   - Ziva 的组织是 `StVK` 加抗压参数 `compressionResistance`（实验室场景实测 `20000`，[00](../00-current-settings.md) 第 3 节）。FEBio 的 `isotropic elastic` 没有这个抗压项。
   - 所以导入时组织本构写 `neo-Hookean`，处理标 `asrp_setting`，来源指向 Ziva 的 `StVK`；`scene inspect` 把这一项列为与来源不同。研究员要 StVK 时，一次 `scene edit` 切过去。
   - 选了 `StVK` 的组织不施加 `compressionResistance`，建造记录和 `scene inspect` 写明“未施加”。Ziva 的体积保持 `volume_conservation`（实验室场景全为 `0`）两种本构都不施加，同样写明。
5. **面板**：2 月版在新面板的改参数区切换本构，和改 `E` 等数值同一处（[06](../06-ui.md) 第 2 节第 7 步）；在 Blender 里给对象赋属性时选本构随 [T-39](../tasks/T-39.md)（3 月），默认 `neo-Hookean`。

## 理由

- 实验室研究员 2026-12-07 问到 StVK，请我们先记一笔。负责人 2026-12-11 要求做成在给组织赋予属性时可以切换，以后实验室要对比时直接切。
- 现在场景格式已经接受 `StVK`，但建造只收 `neo-Hookean`（报 `unsupported`），`scene edit` 也只改 neo-Hookean 的数值，所以导入的静态包既建不了，也改不了材料（T-47 收卡后复审）。
- 默认 `neo-Hookean`：全部封存基线、合理性门限和实验室目前跑的都是它。StVK 只在小变形下和线弹性一致；FEBio 特性手册也写明 St.Venant-Kirchhoff 在大变形下会出非物理行为，建议用 neo-Hookean。脸上压缩大，纯 StVK 在大压缩下变软，甚至让单元翻转。
- 导入时不照抄 `StVK`：Ziva 加抗压项正是为了补 StVK 压缩变软的毛病，照抄会让研究员以为拿到了 Ziva 的材料，实际少了这一项。写 `neo-Hookean` 并标明来源，差别看得见，切换只要一步。

## 代价

- Ziva 的“StVK 加抗压项”在 FEBio 里没有完全对应的材料，两种选择都和 Ziva 不同。本构要不要向 Ziva 对齐属于本构校准（[T-41](../tasks/T-41.md)），不在这里定。
- StVK 组织没有封存基线，合理性只按通用门限判。

## 放弃的方案

- 只支持 neo-Hookean、导入时换掉：研究员没法对比，实验室的问题没有出口。
- 导入时原样保留 `StVK` 并直接建造：见理由最后一条。
- 在建造配置里覆盖本构：材料属于场景，改材料要发布新场景版本（ADR-47 第 3 条）。

## 后果

- T-50 实现第 1 到 4 条；`set_material` 的新字段和拒绝在 T-50 开工时写进[接口页](../architecture/store-and-results-interface.md) 2.3 节。
- 第 5 条进新面板的纸面设计（改参数区）和 T-39。

返回 [决策索引](../10-decisions.md)
