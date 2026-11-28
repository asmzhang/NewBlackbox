# BlackBox - Virtual Engine

> 本仓库的工程文档以 [docs/INDEX.md](docs/INDEX.md) 为裁决入口（现状看 PANORAMA/HANDOVER，依赖治理看 DEPENDENCIES，命令契约看 STABLE_ENGINE_SURFACE）；本文其余部分是上游 BlackBox 与引擎演进说明。

本分支的 Android 工具主体只有 NewBlackbox 宿主 APK；引擎以库的形式内置。
当前手机默认使用直接 Frida JS：编辑/导入、加载/卸载和日志，详见 [JS 工作区](docs/P16_JS_WORKSPACE.md)。
P17 收敛重复状态与日志，兼容 Java 服务按需加载，见 [代码收敛](docs/P17_CODE_CLEANUP.md)。
engine-fixture 是开发验证目标。统一命令行首版已实现，完整 GUI 后移；
见 [全景与优先级](docs/PANORAMA.md)、[统一入口](docs/UNIFIED_CONSOLE.md) 和 [交付形态](docs/PRODUCT_SHAPE.md)。
P12 的手机独立 Java 观察与标准 Frida 接管流程见 [手机与 PC 交接](docs/P12_HANDOVER.md)。
P13 的异步 Java/Native 调用、取消、断开与引用寿命见 [调用执行](docs/P13_ASYNC_CALLS.md)。
P14 的手机 Native 观察、实际 SO 选择及标准 PC 共用任务见 [Native 观察](docs/P14_NATIVE_OBSERVER.md)。
P15 的手机/PC 驻留限定 Trace、预算与结果分页见 [驻留 Trace](docs/P15_RESIDENT_TRACE.md)。
正常测试目标“纸页笔记”见 [测试 APK](docs/FIXTURE_NOTEBOOK.md)。

## asmzhang development

Native execution/control development is documented in [docs/NATIVE_ENGINE.md](docs/NATIVE_ENGINE.md).
The unified Gum/GumJS integration and container acceptance results are in [docs/INSTRUMENTATION.md](docs/INSTRUMENTATION.md).
Loaded SO instance binding and namespace-aware calls are documented in [docs/INSTANCE_BINDING.md](docs/INSTANCE_BINDING.md).
Startup observation of naturally executing target SO exports and the next priorities are in [docs/STARTUP_OBSERVATION.md](docs/STARTUP_OBSERVATION.md).
Bounded native-sink Stalker tracing of a natural target JNI call is documented in [docs/SCOPED_TRACE.md](docs/SCOPED_TRACE.md).
Range attribution and external PLT exclusions are documented in [docs/TRACE_RANGE.md](docs/TRACE_RANGE.md).
The original app remains the default build. The new native core, probe and local debug channel are opt-in.

<p align="center">
  <img src="assets/usage.gif" alt="BlackBox Banner" width="100%"/>
</p>

BlackBox is a virtual engine that allows you to clone and run virtual applications on Android devices without installing APKs. This project works on Android 5.0 to 14.0+ and supports multiple architectures (ARM64, ARMv7, x86).

## Overview

This enhanced edition includes bug fixes, stability improvements, and Android 14+ compatibility tailored for modern devices.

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
git clone https://github.com/your-repo/NewBlackbox.git
cd NewBlackbox

# Build Debug APK (cross-platform driver; JDK 21 + Android SDK required)
python tools/build.py --target baseline

# Release builds are not part of the acceptance ladder; drive the Gradle task directly:
java -classpath gradle/wrapper/gradle-wrapper.jar org.gradle.wrapper.GradleWrapperMain :app:assembleRelease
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
