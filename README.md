# NewBlackbox — 真机全栈可编程动态分析引擎

> 把 unidbg 那套「直接调用 / Hook / Trace」的原语搬到**真实 Android 进程**里跑，
> 覆盖 Java ↔ ART ↔ native ↔ SO ↔ 运行时事件一条完整链。
> **PC 驱动为主**（CLI / JSON / RPC），手机端独立操作是可选辅助；
> 产物是证据账本，不是 UI，也不是模拟器。

## 这是什么

上游 BlackBox 是一个**免 root 的虚拟应用容器**：把 APK 克隆进沙箱运行，不用安装。
本项目在容器内部嵌入了一个**插桩引擎**，于是可以对运行中的目标应用做动态分析——
不需要 root、不需要重打包、不需要 PC 常驻。

| 层 | 是什么 | 代码位置 |
|---|---|---|
| **容器层**（上游 BlackBox） | 免 root 虚拟应用运行环境、多开、沙箱 | `Bcore/`、`black-reflection/`、`compiler/` |
| **引擎层**（本项目） | Gum/GumJS 插桩引擎 + 证据账本 + 分析内核 + CLI | `native-instrumentation/`、`engine-core/`、`tools/` |

引擎以动态库 `libengine_instrumentation.so` 的形式内置在宿主 APK 里，由 `engine-core`
的 `InstrumentationSession` 驱动，通过 `tools/engine_session.py` 从 PC 侧或手机侧下发脚本。

### 两种驱动方式

| 方式 | 需要 PC | 入口 | 用来做什么 |
|---|---|---|---|
| **PC 驱动（主路径）** | 是 | `tools/nb.py run`、`tools/engine_console.py`、`tools/engine_session.py`、`tools/regression/run_regression.py` | 可编程分析、批量调用与 trace、回归、证据归档 |
| **手机独立（辅，可选）** | 否 | 外部投递（在文件管理器/分享面板里「用分析会话打开」一个 `.js`）、脚本工作区（预设 / 本地脚本 / 系统选择器）、resident profile 的 `scripts` 数组 | 能独立跑完一次分析（收到脚本 → 加载 → hook / 调用 → 读结果），但不是主路径 |

手机端**可以独立完成一次完整分析**（引擎和证据账本都在设备内），但定位是**可选便利层**：
复用同一套引擎和同一套证据语义，不新增能力，也不承担主分析流程。
正式 UI 永久后置。手机侧有两个无需 PC 的入口，职责不同：

- **外部投递（给人用）**：`ACTION_VIEW` / `ACTION_SEND` 把 `.js` 直接送进编辑器，1 次点击、无键盘；
  投递只填内容不执行，仍由用户按 `加载`。
- **resident profile 的 `scripts` 数组（给无头/CI 用）**：把 `.js` 放进 `files/scripts/` 并在配置里列名，
  引擎启动即加载——这条需要 adb，不是用户入口，但可脚本化、可 CI。

## 能做什么

- **Java**：观察调用、类型化主动调用、hook 替换；`RegisterNatives` → `jniCode` → 具体 SO 实例绑定
- **Native**：导出枚举、类型化主动调用、观察、有界 Stalker trace、多源同 scope
- **证据**：每条结论标 `observed` / `inferred` / `unknown`，可 `digest` / `verify` / `replay`，不把推断说成观测
- **批量与受控**：批量调用与 trace、协作取消、预算上限、边界隔离
- **本地工作台**：报告索引、查询、导航、仅元数据导出

## 不做什么（重要）

- **不是 unidbg 替代品**：不做静态模拟执行，用的是真实 linker 和真实 ART
- **不做正式 UI**：手机端只有脚本工作区，主驱动是 CLI/PC（正式 UI 永久后置）
- **不导出字节**：样本 / SO / APK / 报告正文 / 内存 dump 一律不出本机
- **显式不支持**：硬取消、信号隔离、内存回滚——验收里明确拒绝，不是"还没做"

## 五分钟上手

```bash
# 0. 工具链自检/自愈：发现 SDK 并写 local.properties、建 venv、装 frida==16.7.19
python tools/bootstrap_env.py                      # --check 只检查不修改
#    出网受限时：pip download frida==16.7.19 --only-binary=:all: --no-deps -d wheels
#               python tools/bootstrap_env.py --find-links wheels

# 1. 依赖契约体检（12 项，失败会指出是哪一条）
python tools/nb.py doctor

# 2. 构建宿主 APK（含引擎库）
python tools/build.py --instrumentation --standard-gadget --probe --control --target engine

# 3. 装到设备并启动目标
adb -s <serial> install -r -d app/build/outputs/apk/debug/BlackBox_4.0.0_arm64-v8a-debug.apk

# 4. 看能力声明与边界
python tools/nb.py capabilities

# 5. 真跑一次分析（唯一会连设备的命令）
python tools/nb.py run --spec work/p1-run-spec.json --serial <serial>

# 6. 跑全量回归（32 个阶段，含工具链预检 F0-env）
python tools/regression/run_regression.py --serial <serial>
```

`nb.py` 的 9 个命令：`doctor` / `capabilities` / `bind` / `call` / `scope` / `campaign` /
`query` / `export` / `run`。其中只有 `run` 会连接设备，其余全部只读本地证据。
契约见 [docs/STABLE_ENGINE_SURFACE.md](docs/STABLE_ENGINE_SURFACE.md)。
环境准备全部可执行化，新机不需要手工编辑任何文件——见
[docs/HANDOVER.md](docs/HANDOVER.md) §3–§4。

## 能力边界（如实记录）

- 已验证设备范围：ARM64、4 KiB 页，`offset_spec = api33-arm64:jni16/quick24`（API 29 布局为 `jni24/quick32`）
- 多脚本 Java hook：**不支持**（上游限制：一个方法只能被一个脚本替换；官方 16.7.19 同样崩）。
  单脚本 hook/卸载正常，两个相关变体在回归里记为有意 xfail，见
  [docs/UPSTREAM_MULTI_SCRIPT_LIMIT.md](docs/UPSTREAM_MULTI_SCRIPT_LIMIT.md)
- loader identity 未知时 join 强度保持 `partial`，不升级成完整链
- 未做：F3 启动期覆盖扩展、F4 跨进程/IPC 观察；F2 只读内存内省已完成（`dump_read_only`，零写入、字节不出本机）

## 文档入口

`docs/INDEX.md` 是唯一裁决层（每篇一行、标注现行/历史）。常看这几篇：

| 想知道 | 看 |
|---|---|
| 项目全景、阶段进度、能力边界 | [docs/PANORAMA.md](docs/PANORAMA.md) |
| 仓库分层、入口分裂决策、数据流 | [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) |
| 命令行契约 | [docs/STABLE_ENGINE_SURFACE.md](docs/STABLE_ENGINE_SURFACE.md) |
| 证据账本语义 | [docs/E0_EVIDENCE_LEDGER.md](docs/E0_EVIDENCE_LEDGER.md) |
| 依赖治理（frida-c / deps.lock） | [docs/DEPENDENCIES.md](docs/DEPENDENCIES.md) |
| 换机交接清单 | [docs/HANDOVER.md](docs/HANDOVER.md) |
| 手机端脚本工作区 | [docs/JS_WORKSPACE.md](docs/JS_WORKSPACE.md) |
| 后续路线（F 系列） | [docs/ROADMAP_F_SERIES.md](docs/ROADMAP_F_SERIES.md) |

## 仓库与依赖

```text
NewBlackbox（主项目，工作分支 asmzhang —— 克隆用 git clone -b asmzhang）
  ├─ app/ Bcore/ engine-core/ engine-fixture/   容器 + 引擎库 + 验证目标
  ├─ native-instrumentation/                    libengine_instrumentation.so 构建
  ├─ tools/                                     nb.py、E0–E12 内核、回归 runner
  ├─ docs/                                      50 篇阶段文档（INDEX 为裁决层）
  └─ deps.lock                                  frida-c 提交/源 hash/offset_spec 锁定
frida-c（运行时构建依赖，必须与 NewBlackbox 并列放置）
  └─ 自包含：vendored deps（含改过的 frida-java-bridge android.js）随仓库走
```

`deps.lock` 以 `../frida-c` 相对路径引用，`nb.py doctor` 校验提交号、源 hash、生成物新鲜度
与导出符号。生成物（`runtime-priv/`、`gumquickscript-java.h`）由构建自动再生，**不要手工同步**。

---

# 上游 BlackBox（容器层）

以下内容来自上游项目，描述的是容器层能力；引擎层的说明见本文上半部分。

<p align="center">
  <img src="assets/usage.gif" alt="BlackBox Banner" width="100%"/>
</p>

BlackBox is a virtual engine that allows you to clone and run virtual applications on Android devices
without installing APKs. This project works on Android 5.0 to 14.0+ and supports multiple architectures
(ARM64, ARMv7, x86).

## Overview

This enhanced edition includes bug fixes, stability improvements, and Android 14+ compatibility
tailored for modern devices.

### Key Features

*   **Virtual App Cloning**: Run multiple instances of applications.
*   **Sandboxed Environment**: Isolated process execution.
*   **No Root Required**: Runs entirely in userspace.
*   **Multi-Architecture**: Support for 32-bit and 64-bit apps.
*   **Device Spoofing**: Modify device information for virtual apps.
*   **Fake Location**: Spoof GPS coordinates.

## Requirements

*   **Android Version**: Android 5.0 (API 21) or higher.
*   **RAM**: 2GB minimum recommended.
*   **Architecture**: ARMv7a, ARM64-v8a, x86.

## Build Instructions

### Prerequisites
*   Android Studio (Arctic Fox or newer)
*   JDK 17
*   Android SDK 34+
*   NDK (Version 29.0.13846066)

### Building from Source

```bash
# Clone the repository
git clone -b asmzhang https://github.com/asmzhang/NewBlackbox.git
cd NewBlackbox

# Build Debug APK (cross-platform driver; JDK 21 + Android SDK required)
python tools/build.py --target baseline
```

## Integration

To use BlackBox Core in your own project, add the AAR dependency:

```gradle
dependencies {
    implementation fileTree(dir: "libs", include: ["*.aar"])
}
```

Refer to `Docs.md` for detailed API documentation.

## Troubleshooting

*   **App Crashes**: Check logcat for UID mismatches or permission errors.
*   **Installation Failures**: Verify potential architecture mismatches or storage permissions.
*   **Android 15**: Ensure you are using the latest build which handles stricter security policies.

## Credits

*   **Main Developer**: ALEX502
*   **Original Framework**: VirtualApp, VirtualAPK
*   **Native Hooks**: Dobby, xDL
*   **Reflection**: BlackReflection, FreeReflection

## License

Copyright 2022 BlackBox

Licensed under the Apache License, Version 2.0 (the "License");
you may not use this file except in compliance with the License.
You may obtain a copy of the License at

   http://www.apache.org/licenses/LICENSE-2.0

Unless required by applicable law or agreed to in writing, software
distributed under the License is distributed on an "AS IS" BASIS,
WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
See the License for the specific language governing permissions and
limitations under the License.
