## 任务

T-xx 任务名（链接到 docs/09-roadmap-and-tasks.md 里的任务卡）

## 做了什么、为什么

一两句话。

## 证据

真实命令和真实输出，逐条对应任务卡的验收标准：

```
（粘贴命令和输出）
```

## 自查

- [ ] 任务卡的每条验收标准都有证据
- [ ] 通过真正的入口（命令行或 Blender 按钮）跑过，用的是真实形状的数据
- [ ] 一张卡收尾：验收通过、审查意见处理完，`uv run python tools/close_card.py T-xx` 通过后，最后在最终提交上跑 `uv run python tools/verify.py --level release`，退出码 0，且 GitHub 检查是绿的；小合并请求：碰 `src/` 或 `blender_addon/` 的本机 `merge` 级退出码 0，其余看 GitHub 检查
- [ ] 新行为有测试；如果代码写错了，会失败的是：___
- [ ] 核心程序没有 import bpy，插件里没有计算代码
- [ ] 单位只在导入时换算，变量名或注释写明了单位
- [ ] 受影响的文档已更新（见 docs/08-engineering-standards.md 第 7 节）
- [ ] 没有提交实验室原始场景文件（`.mb`）、论文、运行结果、密钥

## 留给审查者的问题

拿不准、希望审查者重点看的地方。
