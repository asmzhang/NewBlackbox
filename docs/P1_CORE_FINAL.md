# P1-core 收尾报告（2026-11-27）

## 结论

P1-core 已完成并在真机验证：Java native 方法声明现在可以按“精确签名 → ArtMethod jniCodeOffset → SO 实例 path+offset”进行事后关联，并经独立 `native_bindings` Java service 操作暴露给 PC 协议和手机分析页。没有扩大为全面 P1：早期 RegisterNatives 事件捕获和调用前地址预知仍明确不在范围内。

## 已完成变更

- `tools/scripts/java-service.js`
  - 新增 `moduleAt(value)`：把地址映射到进程模块，返回 `{name, path, base, size, offset}`。
  - 新增 `nearestSymbolAt(moduleName, value)`：找最近 export，并保留精确 `distance`。
  - 新增 `nativeBinding(p)`：按 `class_name/loader_id/method/argument_types/return_type` 精确定位 native 方法，读取 ArtMethod 的 `jniCodeOffset=16`、`quickCodeOffset=24`（pinned API 33 arm64 布局），输出 SO 归属、精确符号、quickCode trampoline 标记与来源置信度。
  - `dispatch()` 新增独立 `native_bindings` 分支，不修改原有 `describe/methods` 的 `native_addresses:false` 与 `initialization_requested:false` 契约。
- `tools/engine_session.py`
  - 新增 `java_native_binding(class_name, method, argument_types, return_type, **options)`，走现有 `java('native_bindings', params)` 通道。
- `app/src/main/java/top/niunaijun/blackboxa/view/analysis/AnalysisActivity.java`
  - Java 表单新增返回类型输入与“绑定 SO”按钮。
  - `formatBinding()` 展示状态/来源/置信度、jniCode、SO path+offset、精确 symbol（无精确符号时明确“不采用近似符号”）、quickCode 及 ART trampoline 标记。
- 新建验收工具
  - `tools/check_p1_core.py`：17 项验收。
  - `work/verify_p1core_reg.py`：用 UTF-8 JSON 解析复核 9 组回归计数。

## 关键判断规则

- native 地址取 `jniCode = ArtMethod + 16`；`quickCode = ArtMethod + 24` 只作为 ART trampoline 证据，不当 native 地址。
- SO 实例归属以地址落在 `[module.base, module.base + module.size)` 为准。
- `symbol_name` 仅在 `nearest.distance === 0` 时采纳；`distance > 0` 回退为 path+offset，不把近似 export 当符号名。
- `source` 是证据型启发式：JNIEXPORT 精确符号为 high；RegisterNatives 无精确导出名为 medium/low；libart trampoline 为 unresolved。它不是早期事件捕获。
- `initialization_requested` 永远为 false：查询本身不触发类初始化或主动调用。

## 验证证据

- P1-core：`artifacts/p1-core-acceptance.json`，`passed=true`，17/17 检查通过，pid=22801。
- P18 四变体：`plain_unload`、`native_unload`、`reload_after`、`same_method` 全部 `passed=true`，无新增回归。
- P17 九组回归（隔离 venv，frida 16.7.19）：用 `work/verify_p1core_reg.py` 以 UTF-8 JSON 严格解析，`TOTAL=512 ALLPASS=True`。
  - resident_handover 22 / engine_session 26 / java_service 101 / resident_scripts 61 / resident_native 45 / resident_trace 158 / async_calls 69 / phone_scripts 19 / protocol 11。
- 早期探针证据（见 `P1_PROBE_CONCLUSION.md`）：RegisterNatives 方法在 `after_application_on_create` 已能事后解析到 SO 地址；未调用 JNIEXPORT 仍在 libart trampoline，调用后才解析；loader 扫描 7 个、可加载目标类 1 个、唯一 jniCode 1 个，因此本 fixture 无多实例歧义，但模型保留 loader identity + module path+offset。

## 边界

- 只在 `after_application_on_create` 后做事后关联；不捕获此前已发生的 RegisterNatives 事件。
- 不预知未调用 JNIEXPORT 方法的最终 native 地址；其 jniCode 仍为 libart trampoline。
- source 仅为启发式标签，不是 JNI 注册事件回放。
- hook removal、hard cancel、native crash isolation、side-effect rollback 仍未覆盖。
- 所有 P9–P18 与 P1-core 工作仍未提交到 git；未擅自 commit 他人仓库。
