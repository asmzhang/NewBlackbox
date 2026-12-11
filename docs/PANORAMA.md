# 全景与交接（2026-12-11 更新：stock 6.3.9 基线）

本轮阶段：F2 只读内存内省（2026-12）——dump_read_only 能力迁移 + 有界只读读取；
上一轮为手机端入口收尾（2026-11-30）。
项目定位：真机全栈可编程动态分析工作台——保留 unidbg 的直接调用/Hook/Trace 原语，
把执行环境换成真实 Android/ART 进程，覆盖 Java↔ART↔native↔SO↔运行时事件完整链。
接口形态为 CLI/JSON/Markdown/RPC（unidbg 风格），不做正式 UI；样本/SO/APK/报告正文/内存
dump 不出本机。

驱动方式：**PC 驱动为主**（`tools/nb.py run`、`engine_console.py`、`engine_session.py`、回归 runner），
手机端独立操作为**可选辅助**（外部 intent 投递 + 脚本工作区 + resident profile 的 `scripts` 文件投递）。
手机端复用同一引擎与同一证据语义，不新增能力，不承担主分析流程；正式 UI 永久后置。

## 仓库与形态

```text
NewBlackbox（主项目，github.com/asmzhang/NewBlackbox，**工作分支 asmzhang**——克隆用 `-b asmzhang`，origin/main 仅同内容镜像）
  ├─ 引擎宿主 App（Bcore/NewBlackbox）+ engine-core 库 + engine-fixture 验证目标
  ├─ native-instrumentation：libengine_instrumentation.so（bridge.c/standard-gadget.c）
  ├─ tools/：nb.py 统一 CLI、E0–E12 各阶段内核与验收、evidence_integrity.py
  ├─ docs/：49 篇文档（P9–P17、P18、E0–E12、F0、F1、JS_WORKSPACE、DEPENDENCIES、PANORAMA、HANDOVER…）
  └─ deps.lock：frida-c 提交/源 hash/offset_spec/生成物/导出符号 的锁定契约
frida-c（运行时构建依赖，github.com/asmzhang/frida-c，分支 stock-6.3.9）
  └─ 自包含：vendored deps 随仓库走（frida-java-bridge 为 npm 6.3.9 原样；
     generate-runtime.py 生成时叠加 20 行 ARM32 容错，见 DEPENDENCIES.md）
```

两仓库必须保持并列目录（NewBlackbox 旁放 frida-c），deps.lock 以 `../frida-c` 相对路径引用。

## 阶段总览（全部已验收、已提交、已推送）

| 阶段 | 内容 | 提交 | 验收 |
|---|---|---|---|
| P9–P17 | 驻留引擎闭环：统一任务/Java 调用/异步寿命/驻留观察/Trace/JS 入口/代码收敛 | 含于 0cf61e4 | 各 P 文档 |
| P18 | **收敛为上游事实**：一个方法不能被多个脚本替换，官方 16.7.19 server 同样崩；owner 补丁退役，`frida-java-bridge` 回到 npm 6.3.9 原样 | 11560da（stock 钉版）+ 9b987a5（xfail 记录） | 文档 `UPSTREAM_MULTI_SCRIPT_LIMIT.md`；plain/native 两变体 pass，reload/same_method 为有意 xfail |
| P22 | ART 预热窗口：realm 在早期挂载被判死时重试（500ms×60，按指纹识别） | fd8fe37 | Pixel 6 探针 RESULT 52 复现两次 |
| P1-core | 声明→地址→SO 实例绑定（native_bindings，jniCodeOffset=16/quickCodeOffset=24 固定 API33 arm64） | 含于 0cf61e4 | 17/17 |
| P2-core-a/b | before_create_application 模块观察 + 真实 JNI RegisterNatives 捕获（JNIEnv vtable 槽 215） | 含于 0cf61e4 | 9/9 |
| E0 | 证据账本（observed/inferred/unknown 语义，不升级伪造） | 含于 0cf61e4 | 随各阶段 |
| E1 | 可编程主动调用内核（类型化 Java/native 调用、批量、预算） | 7cbea32 | 16/16 |
| E2 | 调用关联有界 trace（call_id 编排、限额、截断如实记录） | — | 24/24 |
| E3 | 多源调用作用域（java.observe+native.observe+native.trace 同 scope） | — | 24/24 |
| E4 | 目标泛化适配（libc getpid/abs 第二目标，strlen 显式拒绝） | e9ad5ee | 18/18 |
| E5 | trace/scope 泛化（libc.so getpid scope，abs IFUNC 限制如实记录） | 0cf68da | 32/32 |
| E6 | 统一可编程分析会话（AnalysisSpec 单入口） | 7cbea32 | 27/27 |
| E7 | 可复现分析 campaign（canonical plan_hash） | 5ef94b7 | 29/29 |
| E8 | 内核固化（KERNEL_VERSION/SCHEMA_VERSION/统一失败语义/report_index/facade） | 0eda893 | 19/19 |
| E9 | 泛化矩阵（多目标×多能力×边界与拒绝路径） | a8e6e1c | 35/35 |
| E10 | 受控执行边界（协作取消/预算/资源释放/隔离；硬取消等显式 UNSUPPORTED） | c915284 | 29/29 |
| E11 | 批量分析原语（批量调用/trace/语义标注/只读 dump 能力探测不落字节） | 4ca07b3 | 37/37 |
| E12 | 本地工作台（build_index/query/navigate/仅元数据 export，473 份报告索引） | 7fcdffc | 47/47 |
| 依赖治理 | 生成物单源自动再生（generate-runtime.py/CMake DEPENDS）+ deps.lock + nb doctor | ddf8960 + 92554433 | doctor 12/12 + 毒化重生成证明 |
| F0 | 稳定引擎表面：nb.py doctor/capabilities/bind/call/scope/campaign/query/export/**run** | a757aad + 本轮 | surface 40/40 + run 23/23 |
| F1 | 证据完整性与可重放：digest/verify/index/replay（sidecar、篡改检测、plan_hash 对账） | 7e1716b | 32/32 |
| F2 | 只读内存内省：模块/符号锚定的有界只读读取，dump_unsupported→dump_read_only，零写入、字节不出本机 | 本轮 | 48/48 |
| 手机端入口 | 外部投递（ACTION_VIEW/SEND，只填不执行）+ 本地脚本/预设 + resident `scripts` | 本轮 | 投递 20/20 + 工作区 20/20 |
| 环境自愈 | `tools/bootstrap_env.py`：SDK 发现 + 自动写 `local.properties` + venv + frida 钉版本（回归阶段 F0-env） | 本轮 | env 10/10 |

全量回归（**33 阶段**，`tools/regression/run_regression.py` 报告
`artifacts/regression-summary.json` → `failures=[]` / `allpass=true`）：F0 env/doctor/surface/run、
P18 四变体（两个有意 xfail）、P1-core、E1–E12、F1、F2、P17 十组。
xfail 在报告里仍是 `passed=false`，判据看 `status` 字段。
新机不需要手工编辑任何文件：`python tools/bootstrap_env.py` 备好环境，
`tools/build.py` 自己发现 SDK 并写回 `local.properties`。

## 统一入口

```powershell
python tools\nb.py doctor          # 依赖契约校验（12 检查）
python tools\nb.py capabilities    # 能力与边界声明
python tools\nb.py bind            # P2-core-b 观察到的 RegisterNatives→绑定
python tools\nb.py call            # E1 类型化调用验收摘要
python tools\nb.py scope           # E5 泛化 scope 摘要
python tools\nb.py campaign        # E7 campaign 摘要（plan_hash）
python tools\nb.py query --stage E11
python tools\nb.py export --report e12-export-e11.json   # 仅元数据
python tools\nb.py run --spec <spec.json> --serial <serial>   # 唯一连设备的命令
python tools\engine_console.py --serial <serial> --pid <pid>  # 交互式原语（start/post/submit）
python tools\evidence_integrity.py digest/verify/index/replay
```

前八条只读本地证据；`run` 与 `engine_console` 是驱动面，`run` 是声明式封装
（一次 AnalysisSpec → 一份报告），`engine_console` 是逐原语交互。

## 能力边界（如实记录）

- 已验证设备范围：小米 Android 13、ARM64、4 KiB 页（offset_spec `api33-arm64:jni16/quick24`）；
  Pixel 6（API 35）能装能启动、native 侧可用，但 Java hook 不可用（libart 无 `DoCall` 动态符号，
  P22 的重试只对 API 33 的预热抖动有效）。
- 多脚本 Java Hook：**不支持**（上游限制，非本项目缺陷）。卸载任一脚本会还原共享 ART 入口，
  同方法双挂会栈溢出；两个变体在回归里是 xfail，证据与官方对照见
  `docs/UPSTREAM_MULTI_SCRIPT_LIMIT.md`。
- 不支持且显式拒绝：硬取消、信号隔离、内存回滚、dump 字节外发（E10/E11 验收覆盖）。
- loader identity unknown 时 join 强度保持 partial，不升级为完整链。
- F2 已做只读内存内省（`tools/f2_memory_introspection.py`）：模块/符号锚定的有界只读
  读取（≤4096 字节/次），能力声明 dump_read_only，零写入（机械 grep 强制），读取字节
  只落 sha256+长度元数据、不出本机；不做地址空间扫描与批量 dump。
- F 系列未做：F3 启动期覆盖扩展（P2）、F4 跨进程/IPC 观察（P3）；
  E13 正式 UI 继续后置（仅用户明确要求时启动）。手机端已有"JS 脚本 / 观察预设"工作区，
  并内置 3 个通用脚本预设（日志心跳 / Java 观察骨架 / Native 导出枚举）可一键填入编辑器；
  预设不含任何业务包名/类名/SO 名，仅减少手工输入，不改变能力边界。
  无需 PC 的入口有两条：`ACTION_VIEW` / `ACTION_SEND` 外部投递（给人用，1 次点击、只填不执行），
  以及 resident profile 的 `scripts` 数组（给无头/CI 用，需要 adb）。

## 如何对齐 unidbg 的功能意图

本项目使用真实 Android 进程，不采用 unidbg 的模拟执行模型。对应的功能目标逐项有入口和验收：

| unidbg 常用功能意图 | 本项目对应方向 |
|---|---|
| 加载 ELF、解析符号、调用函数 | 实际 linker 环境、具体实例、明确 ABI（E1/E4） |
| VM/JNI、Java 对象和方法调用 | 真实 ART/ClassLoader + 受管理对象句柄（E1） |
| Hook Java/Native 函数 | 同一 Gum/Java Bridge/Interceptor；一个方法只允许一个脚本替换（上游限制，xfail 记录） |
| 指令、调用、访存 Trace | Stalker 有界范围 + call_id 关联（E2/E3/E5） |
| 快照、可重复执行 | plan_hash + 证据 digest/verify/replay（E7/F1） |
| 寄存器、断点、执行控制 | 协作取消/边界隔离已验收；硬取消/断点属显式 UNSUPPORTED（E10） |

## 换机交接

见 HANDOVER.md：两仓库均已推送（NewBlackbox `a85ec73`、frida-c `stock-6.3.9`），新机按清单重建
venv/SDK/设备环境后用 `python tools\nb.py doctor`（12/12）验证依赖契约，再跑 33 阶段回归。

## 后续优先级

| 优先级 | 工作 | 完成条件 |
|---|---|---|
| F3（下一） | 启动期覆盖扩展（更早边界/壳阶段观察） | 新边界证据 + 回归全绿 |
| F4 | 跨进程/IPC 观察 | 同上 |
| E13 | 正式 UI | 仅用户明确要求时启动 |
