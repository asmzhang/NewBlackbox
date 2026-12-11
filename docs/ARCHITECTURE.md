# ARCHITECTURE — 仓库分层与入口决策表（2026-11-28 审计后建立）

> 审计 ① 新建（audit-python F8/F10/F15）。回答三个新人必问：入口在哪、为什么有这么多 check_*、为什么 X 是单文件。
> 层级总图见 [PANORAMA.md](PANORAMA.md)；协议细节见 [SCRIPT_ASSEMBLY.md](SCRIPT_ASSEMBLY.md)；依赖治理见 [DEPENDENCIES.md](DEPENDENCIES.md)。

## 1. 仓库分层

```
NewBlackbox（主仓库，asmzhang 分支）
├── app/                    宿主 APK（BlackBox 容器 + 注入 UI）
├── engine-core/            Java 侧引擎（ResidentRuntime 单例、EngineControl、InstrumentationSession）
├── native-instrumentation/ C 侧（bridge.c carrier/keeper、standard-gadget.c、modules.c）
├── tools/                  ★ 分析内核层（24 个 eN/pN 内核 + nb.py + check_*）
│   ├── scripts/            JS 脚本（四代并存，见 scripts/README.md）
│   ├── protocol.py         Python↔JS 协议常量（唯一）
│   ├── constants.py        设备包名常量（唯一）
│   ├── common_validate.py  共享校验（bounded_string/capability_decision）
│   └── checklib.py         验收报告助手（新脚本用，旧脚本不强迁）
├── docs/                   文档（裁决层 = INDEX.md）
└── artifacts/              本地产物（gitignored；验收/回归 JSON 在这里）
frida-c（兄弟仓，运行时依赖）
├── deps/npm-gumjs-runtime/ vendored frida-java-bridge（npm 6.3.9 原样，无补丁）
└── subprojects/frida-gum/  构建链（generate-runtime.py 自动再生 runtime-priv）
```

## 2. 入口决策表（audit F8：7 CLI + 4 capability 面 + 4 查询面的"为什么"）

| 入口 | 角色 | 什么时候用 |
|---|---|---|
| `python tools/nb.py <subcommand>` | **用户入口**。doctor/capabilities/bind/call/scope/campaign/query/export 全是**只读摘要**（读 artifacts/ 既有验收 JSON），不碰设备 | 日常检查、汇报、导出 |
| `python tools/engine_session.py …` | **设备执行入口**（TargetSession + start_fixture + submit/poll），内核层调用 | 需要真机跑新场景 |
| `python tools/check_eN_*.py --serial … --output …` | 各内核验收（设备执行 + 断言） | 回归/验收 |
| `python tools/check_p17_*.py / check_java_service.py / check_phone_*.py` | 旧代协议级/UI Binder/RPC 第三路径检查（与内核正交，故意保留） | 协议级回归 |
| `python tools/regression/run_regression.py --serial <id>` | 统一 runner（跨平台，唯一入口） | 全量回归 |
| `work/verify_*.py` | 历史手工 runner（gitignored，已被 tools/regression 取代） | 不再用 |

**nb.py 不是执行入口**（audit-python 第一峰）：`call/scope/campaign/bind` 只 summarize 对应验收 JSON；想重跑设备工作去 `engine_session.py` 或对应 check_*。

## 3. 单文件多角色（audit F10，故意不拆）

- `engine_session.py`（32.5KB）：TargetSession 生命周期 + 任务提交/轮询 + 五个 __engine* 装配 + Java service 客户端。拆分收益低：所有内核共享同一会话语义；已加 era 注释（P9/P11）。
- `ResidentRuntime.java`（566 行）：驻留单例。javadoc 段落地图见文件内；不拆类。
- `java-service.js`：五合一（limits/nativeBinding/dispatch/drainCalls/cleanup），文件头有协议总览。

## 4. 魔法参数速查（audit F15；改动前先看这里）

| 参数 | 值 | 定义处 |
|---|---|---|
| reply_bytes | 24576 | java-service.js:4-5 |
| TASK_LIMIT / CALL_LIMIT | 128 / 64 | engine_session.py:147/:241 |
| 活脚本上限 | 16（session）/ 内核层 32 | bridge.c MAX_SCRIPTS:9 / engine_session.py:342 |
| symbols 批量 | 1..32 | engine_session.py:381 |
| trace 参数域 | max_blocks 8192/max_samples 128/max_ms 500/max_events 512 | e2/e5 |
| 心跳 | 4s | engine_console.py:42-56 |
| wchan 判定 | do_freezer_trap | engine_client.py:53 + resident_console.py:27-28 + engine_discovery.py:38-41 |
| frida pin | 16.7.19（设备）/ 16.5.x（PC 客户端） | CMakeLists GUM_FRIDA_VERSION / venv |
| offset_spec | api33-arm64:jni16/quick24 | evidence_ledger.py:21（语义注释在此） |
| 设备包名 | HOST top.niunaijun.blackbox / fixture dev.nativeengine.fixture / 真实目标 com.twuppt.oeghtzfdih | constants.py |

## 5. 已知故意保留的"怪"

- ~~P18 carrier 槽位表三方对齐~~：已随 owner 补丁退役，`android.js` 回到 npm 6.3.9 原样
  （槽位表只存在于历史文档 P18_FIX_FINAL.md）。
- `check_target_compatibility.py` 硬编码真实目标 `com.twuppt.oeghtzfdih`（真实 APK 容器验证专用，已从 constants 取名）。
- E6/E7 双规范化问题（e7 用 analysis_raw 变通）——修 E6 需要动内核验收，收益低。
- 事件 epoch 两制（ledger :92 vs :169）——历史数据兼容，不动。
