# SCRIPT_ASSEMBLY — Python ↔ JS 脚本拼接协议（唯一说明）

> 审计 ① 新建（audit-engine 契约一 / audit-python F5）。此协议在两处**手工镜像**实现，历史上没有任何文档描述它：
> - Python 侧：`tools/engine_session.py`（运行时装配）
> - Java 侧：`engine-core/src/main/java/dev/nativeengine/ResidentRuntime.java`（驻留任务装配，约 :299-322）
> 两侧必须保持同一约定；改协议时同时改两侧，并以本文件为准。

## 1. 协议本体

Python/Java 把"任务描述 JSON"序列化为 `const __engine<X>Spec={...};` 的一行 JS 声明，**前置拼接**到脚本源码开头，然后交给引擎加载。JS 侧脚本在文件头读取这些全局常量决定行为。

| 全局常量 | 写入方（Python） | 消费方（JS 脚本） | 语义 |
|---|---|---|---|
| `__engineJavaServiceSpec` | engine_session.py:366 | java-service.js | Java 服务模式（加载类/执行/绑定等 op） |
| `__engineManagedSpec` | engine_session.py:372 | managed-task.js | 统一 managed 任务（P9 时代入口） |
| `__engineJavaSpec` | engine_session.py:380 | managed-java-observer.js / managed-task.js | Java 观察附加段 |
| `__engineObserverSpec` | engine_session.py:406、native_observer.py:28 | native-observer.js（及 managed 组合） | Native 观察任务 |
| `__engineObserverTrace` | engine_session.py:403 | managed-native-observer.js | 观察任务的 trace 附加段（`new EngineScopedNativeTrace(...)`） |
| `__engineTraceSinkSource` | scoped_trace.py:11 | scoped-native-trace.js | Stalker sink 源码注入 |
| `__engineStartupSpec` | check_startup_observation.py:45 | startup-native-observer.js | 启动期观察（P2 通道，dev-only） |
| `__engineFixtureTraceSpec` | check_scoped_trace.py:55 | scoped-native-trace.js（fixture 变体） | fixture 直连 trace（dev-only） |
| `__engineBindingSpec` | check_instance_binding.py:81 | instance-binding.js | SO 实例绑定（dev-only） |

规范名清单以 `tools/protocol.py::JS_GLOBALS` 为准（`__engineStartupSpec/__engineFixtureTraceSpec/__engineBindingSpec` 是 dev-only 变体，故意不在运行时清单内）。

## 2. 拼接规则

1. **顺序固定**：服务 spec（如 `__engineJavaServiceSpec`）在前，任务 spec 在后；managed 组合任务按 `__engineManagedSpec` → `__engineJavaSpec` → `__engineObserverSpec` → `__engineObserverTrace` 的顺序拼接（engine_session.py:366-406）。
2. **一行一全局**：每个 spec 必须是单条 `const` 声明 + `;`，值为 `json.dumps()` 结果（UTF-8，无换行）。JS 侧按常量名解析，不假设字段默认值。
3. **拼接是隐形全局**：managed-native-observer.js 依赖 native-observer.js 先定义的 `counters/nextCall/observerInFlight/observerTrace/listeners/stopped`（各 JS 文件头已注明 Requires/Provides）——组合顺序错了会 ReferenceError 而不是静默错误。
4. **通道与注册表是两套**（audit ☆10，故意保留）：
   - managed 通道：`engine_session.py` `self.tasks`（Python 内存）↔ Java `ResidentRuntime.TASKS`（驻留单例），消息走 `java.service`（Python 侧字符串）= Java 侧 `"java"` 服务。
   - EngineControl per-connection 会话（EngineControl.java:63-66）与驻留单例 ResidentRuntime.java:67 是两回事；驻留任务跨连接存活。
5. **事件名来自 `tools/protocol.py`**：`TRACE_EVENTS`（6 个 `scoped-trace-*`）、`TERMINAL_TASK_STATES`、`JAVA_EVENTS`、`NATIVE_EVENTS`。内核（e2/e3/e5）与 runner 不得再手写事件名。

## 3. 修改清单（改协议时的 checklist）

- [ ] `tools/protocol.py`（JS_GLOBALS/事件名）
- [ ] `tools/engine_session.py`（Python 装配）
- [ ] `engine-core/.../ResidentRuntime.java`（Java 装配镜像）
- [ ] 对应 `tools/scripts/*.js` 文件头 Requires/Provides 注释
- [ ] `tools/scripts/README.md` 表格
- [ ] 本文件表格
