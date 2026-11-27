# P1 证伪探针结论（基于设备 3e6f1443 实测）

## 目标

在「直接做 P1（JS 入口稳定性 + JNI 关联）」之前，用两个不改核心的探针回答：

- 探针 A：在 `after_application_on_create` attach 时，JNI 方法的 native 地址是否已可观测？
- 探针 B：ArtMethod 的 native pointer 能否可靠映射到具体 SO 实例？多 ClassLoader 是否有歧义？

证据文件：

- `work/p1_probe_a.py` → `artifacts/p1-probe-a-jni-observability.json`（passed=true）
- `work/p1_probe_b.py` → `artifacts/p1-probe-b-artmethod-so-mapping.json`（passed=true）

## 探针 A：早期 JNI 注册可观测性

- `Fixture`（JNI_OnLoad 中 RegisterNatives 注册）的 4 个 native 方法，在 attach 时 `ArtMethod+16`（jniCodeOffset）已解析为 `libengine_fixture.so+0x2ae20 / +0x2ae54 / +0x2ae80 / +0x2aea4`；`ArtMethod+24`（quickCodeOffset）为 `libart.so+0x21a2c0`。
- `AsyncFixture`（JNIEXPORT 静态导出、未显式 RegisterNatives）的 `nativeGate/nativeState/nativeReset/nativeRelease` 在 attach 时 jniCode 全部指向 `libart.so+0x20f750`，quickCode 指向 `libart.so+0x21a180`——尚未解析到 SO 地址。

结论 A：

1. RegisterNatives 的**结果状态**在 `after_application_on_create` 可补齐（声明→地址→SO 实例可做）。
2. 但注册**事件本身**发生更早，当前准备点看不到；若 P1 要求捕获 RegisterNatives 调用时刻，需要 P2 早启动。
3. JNIEXPORT 静态导出的地址是**首次调用后才解析**，attach 时无法预取；P1 若要求「调用前给出 native 地址」，必须靠 hook generic JNI trampoline / 首次调用触发，或 P2 早启动，不能靠静态扫描。

## 探针 B：ArtMethod → SO 实例映射可靠性

- 调用前：`asyncGate` jniCode=`libart+0x20f750`、quickCode=`libart+0x21a180`（未解析）；必须读 jniCodeOffset(16)，不能读 quickCodeOffset(24)，后者恒为 libart trampoline。
- `RegisterNatives` 方法：jniCode=`libengine_fixture.so+0x2ae20`，nearest export 为 `_ZN7_JNIEnv9FindClassEPKc` distance=52（**错误匹配**）——RegisterNatives 注册的是静态 helper，无 JNIEXPORT 符号名。
- JNIEXPORT 方法首次调用后：`asyncState` jniCode=`libengine_fixture.so+0x2b7e8`，nearest export `Java_dev_nativeengine_fixture_AsyncFixture_nativeState` distance=0；`asyncGate` 调用后 `libengine_fixture.so+0x2b7b4`，nearest export `Java_dev_nativeengine_fixture_AsyncFixture_nativeGate` distance=0。
- 多 ClassLoader：`enumerateClassLoadersSync()` 共 7 个 loader，能加载 fixture 类的 1 个（PathClassLoader，nativeLibraryDirectories 指向具体 SO 路径），uniqueJniCodes 只有 1 个；本 fixture 无同名 SO 多实例歧义。
- SO base 每次 ASLR 变化，但 module path + offset 稳定（size 430080）。

结论 B：

1. native pointer → SO 实例映射本身**可靠**：以「模块实例 path + offset」为主键即可唯一定位；jniCodeOffset 是唯一有效的 native 入口字段。
2. nearest export 只在 **distance=0** 时可作为符号名；distance>0 是误导（RegisterNatives helper），必须回退为「path+offset + 声明来源（RegisterNatives / JNIEXPORT）」元数据，不能用最近符号名当作函数名。
3. 多 ClassLoader 当前无歧义，但模型必须保留 loader identity 与 module instance path 两个维度，不能假设全局唯一。

## 分支决定

不采用「P18 后直接全面做 P1」，也不退回「先做 P2」；采用**收窄范围的 P1**：

- 立即做（P1-core）：声明 → jniCodeOffset 地址 → SO 实例 path+offset 的事后关联，覆盖 RegisterNatives 与已调用的 JNIEXPORT；符号名只在 distance=0 时写入。
- 明确移出 P1 范围、留作独立决策：①RegisterNatives 调用事件捕获（需要 P2 早启动）；②未调用 JNIEXPORT 的调用前地址预知（需要 generic-JNI trampoline hook 或首次调用触发）。
- 若后续要求这两项，先做 P2 最小早启动，再扩展 P1。

理由：反对者指出的「早期事件补不到」「符号名误配」「trampoline 不是 native 地址」三点中，后两点已被数据量化且可在 P1-core 内规避；第一点只影响事件级捕获，不影响声明→地址→实例的事后关联主路径。
