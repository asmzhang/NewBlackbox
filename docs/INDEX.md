# docs/INDEX.md — 文档单一裁决层（2026-11-28 审计后建立）

> 目的：46+ 篇文档按阶段累积，新人无法判断"哪篇说了算"。本文件是**唯一裁决层**：每篇文档一行，标注状态。其余文档互相冲突时，以本表状态为准。
> 状态定义：**现行**=当前架构/能力的权威说明；**半现行**=能力仍有效但细节被后续文档修订；**历史**=阶段性记录，保留供考古，不再更新。
> 维护规则：新增文档必须在此登记一行；文档废弃只改状态不删除。
> 历史数字口径：E 系列报告里的「P18 四变体全过 / P17 十组 533」是**当时**（owner 补丁期）的记录；
> 现行判据只有一条——33 阶段 runner 的 `artifacts/regression-summary.json` 里
> `failures=[]` / `allpass=true`，其中 `P18-reload_after`、`P18-same_method` 为有意 xfail
> （上游不支持一个方法被多个脚本替换，见 `UPSTREAM_MULTI_SCRIPT_LIMIT.md`）。

## 0. 入口（从这里开始）

| 文档 | 状态 | 一句话 |
|---|---|---|
| 根目录 [`README.md`](../README.md) | 现行 | **项目描述**：这是什么、两种驱动方式（PC 主 / 手机辅）、能做什么与不做什么、五分钟上手 |
| [PANORAMA.md](PANORAMA.md) | 现行 | 全景与交割定格（2026-12-11：stock 6.3.9 基线、上游多脚本限制、阶段表与能力边界） |
| [HANDOVER.md](HANDOVER.md) | 现行 | 换机交接清单（git/克隆/环境自愈/基线数字/坑位/入口边界） |
| [ARCHITECTURE.md](ARCHITECTURE.md) | 现行 | 仓库分层、入口分裂决策表、数据流（审计 ① 新建） |
| [DEPENDENCIES.md](DEPENDENCIES.md) | 现行 | 依赖治理：frida-c 单源、deps.lock、nb doctor |
| [ROADMAP_F_SERIES.md](ROADMAP_F_SERIES.md) | 现行 | F 系列路线（F1 完成；F2 内存内省→F3 启动期→F4 IPC） |

## 1. 上游仓库（不改，只引用）

| 文档 | 状态 | 一句话 |
|---|---|---|
| [FRIDA_C_NOTES.md](FRIDA_C_NOTES.md) | 历史 | frida-c 选型核查（2026-11-24；构建/证据细节以 DEPENDENCIES.md 为准） |
| 根目录 `Docs.md` | 无关 | 上游 BlackBox 用户指南，与本引擎无关 |
| [INSTRUMENTATION.md](INSTRUMENTATION.md) | 现行 | 统一插桩首版（Gum/GumJS 容器验收） |
| [NATIVE_ENGINE.md](NATIVE_ENGINE.md) | 现行 | native engine asmzhang 分支说明 |

## 2. 引擎核心（native + Java service）

| 文档 | 状态 | 一句话 |
|---|---|---|
| [SCRIPT_ASSEMBLY.md](SCRIPT_ASSEMBLY.md) | 现行 | Python↔JS 脚本拼接协议唯一说明（__engine* 全局，审计 ① 新建） |
| [JS_WORKSPACE.md](JS_WORKSPACE.md) | 现行 | 手机端 JS 脚本工作区：外部投递/预设/本地脚本/系统选择器、加载与日志语义 |
| [UNIFIED_CONSOLE.md](UNIFIED_CONSOLE.md) | 现行 | 交互式驱动入口（`tools/engine_console.py`：targets/modules/start/tasks/submit 原语）；声明式封装见 `nb.py run` |
| [UPSTREAM_MULTI_SCRIPT_LIMIT.md](UPSTREAM_MULTI_SCRIPT_LIMIT.md) | 现行 | 上游事实：一个方法不能被多个脚本替换（官方 16.7.19 同样崩），P18 补丁退役理由与 xfail 口径 |
| [P18_FIX_FINAL.md](P18_FIX_FINAL.md) | 历史 | 补丁版 carrier/keeper/owner/client 机制（已退役；现状以 UPSTREAM_MULTI_SCRIPT_LIMIT.md 为准） |
| [P17_CODE_CLEANUP.md](P17_CODE_CLEANUP.md) | 半现行 | 收敛 JS 路径与状态（P17；现行为 F0/E 层） |
| [P16_JS_WORKSPACE.md](P16_JS_WORKSPACE.md) | 历史 | 直接使用 Frida JS（编辑/导入/卸载；送脚本方式以 JS_WORKSPACE.md 为准） |
| [P15_RESIDENT_TRACE.md](P15_RESIDENT_TRACE.md) | 历史 | 驻留任务 bounded trace（后被 E2/E5 语义化） |
| [P14_NATIVE_OBSERVER.md](P14_NATIVE_OBSERVER.md) | 历史 | Native 观察任务首版 |
| [P13_ASYNC_CALLS.md](P13_ASYNC_CALLS.md) | 历史 | 异步调用/取消/资源寿命 |
| [P12_HANDOVER.md](P12_HANDOVER.md) | 历史 | 手机独立任务与 PC 接管 |
| [TRACE_RANGE.md](TRACE_RANGE.md) | 半现行 | P8 范围归因与外部 PLT 排除 |
| [SCOPED_TRACE.md](SCOPED_TRACE.md) | 半现行 | 自然 native 调用限定的 Stalker trace（E2/E5 后仍有效） |
| [STARTUP_OBSERVATION.md](STARTUP_OBSERVATION.md) | 历史 | 启动期自然 native 调用观察（P2 时代） |
| [INSTANCE_BINDING.md](INSTANCE_BINDING.md) | 现行 | 已加载 SO 实例绑定 |
| [JAVA_CALLS.md](JAVA_CALLS.md) | 半现行 | Java/JNI 索引与主动调用（P10 时代；现行为 E1） |

## 3. 证据与内核层（E/F 系列，现行权威）

| 文档 | 状态 | 一句话 |
|---|---|---|
| [E0_EVIDENCE_LEDGER.md](E0_EVIDENCE_LEDGER.md) | 现行 | 证据账本：observed/inferred/unknown 语义 |
| [E1_ACTIVE_CALL_KERNEL.md](E1_ACTIVE_CALL_KERNEL.md) | 现行 | 可编程主动调用内核 |
| [E2_CALL_TRACE_KERNEL.md](E2_CALL_TRACE_KERNEL.md) | 现行 | 调用关联 bounded trace |
| [E3_CALL_SCOPE.md](E3_CALL_SCOPE.md) | 现行 | 多源调用作用域 |
| [E4_GENERALIZATION.md](E4_GENERALIZATION.md) | 现行 | 泛化验证与可复现分析包（libc 第二目标） |
| [E5_TRACE_SCOPE_GENERALIZATION.md](E5_TRACE_SCOPE_GENERALIZATION.md) | 现行 | trace/scope 泛化到非 fixture 目标 |
| [E6_PROGRAMMABLE_SESSION.md](E6_PROGRAMMABLE_SESSION.md) | 现行 | 统一可编程分析会话 |
| [E7_ANALYSIS_CAMPAIGN.md](E7_ANALYSIS_CAMPAIGN.md) | 现行 | 可复现分析方案（plan_hash） |
| [E8_CORE_STABILIZATION.md](E8_CORE_STABILIZATION.md) | 现行 | 内核固化与统一失败语义 |
| [E9_GENERALIZATION_MATRIX.md](E9_GENERALIZATION_MATRIX.md) | 现行 | 目标泛化矩阵 |
| [E10_CONTROLLED_EXECUTION.md](E10_CONTROLLED_EXECUTION.md) | 现行 | 受控执行边界（硬取消/回滚不支持） |
| [E11_BATCH_ANALYSIS_PRIMITIVES.md](E11_BATCH_ANALYSIS_PRIMITIVES.md) | 现行 | 批量分析原语（含 dump 能力探测） |
| [E12_LOCAL_WORKBENCH.md](E12_LOCAL_WORKBENCH.md) | 现行 | 本地工作台：索引/查询/导航/导出 |
| [STABLE_ENGINE_SURFACE.md](STABLE_ENGINE_SURFACE.md) | 现行 | F0 稳定引擎表面（nb.py 9 命令契约；只有 `run` 连设备） |
| [EVIDENCE_INTEGRITY.md](EVIDENCE_INTEGRITY.md) | 现行 | F1 证据完整性与确定性重放 |
| [F2_MEMORY_INTROSPECTION.md](F2_MEMORY_INTROSPECTION.md) | 现行 | F2 只读内存内省（dump_read_only；零写入、字节不出本机） |

## 4. 目标与验证资产

| 文档 | 状态 | 一句话 |
|---|---|---|
| [FIXTURE_NOTEBOOK.md](FIXTURE_NOTEBOOK.md) | 现行 | 纸页笔记：可正常操作的自有测试 APK |
| [TARGET_COMPATIBILITY.md](TARGET_COMPATIBILITY.md) | 半现行 | 用户 APK 容器内插桩验证（灵感记事本） |

## 5. 历史（P 时代结论与计划，保留供考古）

| 文档 | 状态 | 一句话 |
|---|---|---|
| [P1_PROBE_CONCLUSION.md](P1_PROBE_CONCLUSION.md) | 历史 | P1 证据探针结论（设备 3e6f1443 实测） |
| [P1_CORE_FINAL.md](P1_CORE_FINAL.md) | 历史 | P1-core 收尾报告 |
| [P2_EARLY_START_CONCLUSION.md](P2_EARLY_START_CONCLUSION.md) | 历史 | 早期启动/纯 SO worker 前置结论 |
| [P9_ACCEPTANCE.md](P9_ACCEPTANCE.md) | 历史 | 最小统一入口与共享 JNI 寿命验收 |
| [P10_ACCEPTANCE.md](P10_ACCEPTANCE.md) | 历史 | Java/JNI 主动调用与对象管理验收 |
| [NEXT_PLAN.md](NEXT_PLAN.md) | 历史 | 2026-11-25 计划（死链已修正；全景以 PANORAMA 为准） |
| [PRODUCT_SHAPE.md](PRODUCT_SHAPE.md) | 历史 | 交付形态（止于 P17；交付形态现行为 STABLE_ENGINE_SURFACE） |
| [Android真机原生执行与控制引擎-完整方案.md](Android真机原生执行与控制引擎-完整方案.md) | 历史 | v1.0 完整设计稿（设计时期，未实现部分以 E/F 系列为准） |
