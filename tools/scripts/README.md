# tools/scripts/README.md — JS 脚本代际分类（审计 ★4）

> 引擎经四代演进，JS 脚本全部保留。新会话/新能力只用"现行"列；其余是历史通道或开发专用。
> 拼接协议（谁拼谁、全局常量名）见 [docs/SCRIPT_ASSEMBLY.md](../../docs/SCRIPT_ASSEMBLY.md)。

## 现行（当前引擎运行时使用）

| 脚本 | 角色 | 拼接 spec |
|---|---|---|
| `java-service.js` | Java 服务：加载/执行/绑定/观察/trace 一体（五合一，文件头有协议总览） | `__engineJavaServiceSpec` |
| `managed-task.js` | managed 任务底座（P9 入口） | `__engineManagedSpec` |
| `managed-java-observer.js` | managed 组合：Java 观察段 | `__engineJavaSpec` |
| `native-observer.js` | native 观察底座（Provides: counters/nextCall/observerInFlight/observerTrace/listeners/stopped） | `__engineObserverSpec` |
| `managed-native-observer.js` | managed 组合：native 观察段（Requires 上面六个全局） | 拼在 native-observer.js 之后 |
| `scoped-native-trace.js` | bounded Stalker trace + sink | `__engineTraceSinkSource`（scoped_trace.py） |

## 历史（仍可运行，被 E 层语义取代）

| 脚本 | 时代 | 说明 |
|---|---|---|
| `resident-client.js` | P12-P15 | PC 独立客户端适配（老 EngineClient 第三路径） |
| `startup-native-observer.js` | P2 | 启动期观察（schema 与现行 native-observer 不同：module 对象 vs 事件计数） |
| `async-fixture-control.js` | P13 | fixture 异步控制（dev） |

## 开发专用（fixture/真实目标直连，非运行时通道）

| 脚本 | 说明 |
|---|---|
| `fixture-instrumentation.js` | fixture APK 直连插桩（check_p17/java 系列用） |
| `fixture-scoped-trace.js` | fixture 直连 trace（check_scoped_trace.py，`__engineFixtureTraceSpec`） |
| `instance-binding.js` | SO 实例绑定（check_instance_binding.py，`__engineBindingSpec`） |
| `target-compatibility.js` | 真实 APK"灵感记事本"（com.twuppt.oeghtzfdih）容器验证（check_target_compatibility.py） |

## 修改纪律

1. 改现行脚本 = 改运行时行为：必须过 P17/P18/E 层回归（tools/regression/run_regression.ps1）。
2. 新增组合任务：按 SCRIPT_ASSEMBLY.md 顺序拼 spec，新脚本文件头写 Requires/Provides。
3. 不删除历史脚本（P17 通道、P2 通道仍被 check_* 引用）。
