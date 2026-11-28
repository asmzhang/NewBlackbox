# 已加载 SO 实例绑定

2026-11-24，在小米 23049RAD8C / Android 13 / ARM64 完成同路径多映射的绑定、调用、Hook 和
基本块 Trace 验证。新增 26 项检查全部通过；原有统一插桩、Native 调用、协议和目标 APK
兼容性回归均通过。代码位于 `asmzhang` 分支，未提交或推送。

## 解决的问题

同一个 SO 路径在不同 ClassLoader／链接器上下文中可能有多份映射。原来的 `module.load`
由宿主侧普通 dlopen 执行，不能代表应用当前使用的那份实例。

现在先枚举进程中已加载的实例，再按 `instance_id` 绑定。绑定使用已有 Gum Android 链接器 API，
以选中实例的地址作为 caller address，并指定 `RTLD_NOLOAD`。不会为绑定请求主动加载新副本。
还会核对固定引用句柄解析出的函数与所选 ELF 的地址一致；无法核对时返回错误，不改用全局符号。

绑定持有自己的动态库引用。在绑定存在期间，正常的其他引用释放不会卸载该实例；释放绑定只
释放我们自己的引用，不承诺强制卸载别人仍在使用的库。脚本卸载和绑定引用释放有明确顺序。

## 接口

所有请求沿用连接的 `session_id` 和目标 `context_epoch`，仍限 Application.onCreate 完成后的
Debug 控制通道。

| 方法 | 参数 | 返回或行为 |
|---|---|---|
| `module.instances` | 可选 `name` 精确过滤、`offset`、`limit`（1..128，默认 64） | `instances`、`total`、`next_offset` |
| `module.bind` | `instance_id` | 连接内 `binding`、实例的 base/size/path、绑定策略 |
| `symbol.resolve` | `binding`、`symbol` | 所选 ELF 自身定义的普通函数地址、偏移及实例信息 |
| `call.bound` | `binding`、`symbol`、`return`、`arguments` | 按已绑定实例执行，返回 `value` 和实际 `resolved` 信息 |
| `module.release` | `binding` | 释放该固定引用；存在活动脚本时返回 `RESOURCE_BUSY` |
| `session.reset` | 连接会话 | 卸载脚本、释放所有绑定和原有动态调用资源 |

实例记录包含 `instance_id`、`name`、`path`、`base` 和 `size`。同名同路径不会合并。
`instance_id` 描述观测到的加载周期，不是 Android 原生命名空间名称或内核句柄。

调用仍复用原有 dyncall 和类型检查，支持 i32/i64/f32/f64/cstr/ptr/void 的现有子集。
`call.bound` 不接受 PC 提供的函数地址；地址由当前绑定重新解析，必须属于选中映射的可执行区域。
指针参数仍限 null 或该 NativeSession 拥有的缓冲区。

## 符号与生命周期规则

- 只解析该 ELF 自己定义的普通函数导出，不回退到依赖库或全局同名符号。
- 变量、TLS、IFUNC、自定义 C++ ABI、结构体返回等不属于这轮新增支持。
- 绑定前、枚举前和解析前，使用 Gum 的直接 Android 链接器枚举复核实际存活映射。
- Gum 的 rtld 事件缓存曾在 dlclose 后短暂留有已移除实例。直接枚举修复了本轮的过期列表问题；
  释放绑定后也会刷新，已验证旧实例 ID 被拒绝和重载后得到新 ID。
- 模块变动导致无法取得稳定快照时返回 `MODULE_BUSY`，供调用方稍后重新枚举。
- 对活动脚本采用保守规则：先卸载脚本，再显式释放实例绑定，避免挂着 Hook 时释放最后的引用。
- PC 断开会自动先卸载其脚本，再释放绑定引用。

实例快照和分页不构成进程冻结。未验证脚本外极端并发卸载、同址且同路径立即重载等全部边界；
后续高并发模块控制仍需单独验证。已经成功绑定的正常引用负责保持该映射存活。

## 自有 SO 实测

更新的 fixture 提供只用于测试的静态状态和 `nativeInstanceCookie`。JNI 返回该实际实例的状态地址，
用于识别 Java 已注册 Native 方法究竟属于哪份映射，不靠 basename 或加载顺序猜测。

同一路径加载两份后验证：

1. 绑定前后实例列表相同，没有因绑定新增映射。
2. JNI cookie 与应用原实例的绑定调用一致，副本 cookie 不同。
3. 两份静态状态分别设为 111 和 222，互不影响，测试后均恢复 0。
4. 同一导出在两个实例中的地址不同，偏移相同，都属于各自的可执行区域。
5. 只 Hook 应用原实例：JNI 调用与 `call.bound` 均为 142，副本仍为 42。
6. 对原实例的绑定调用执行循环计算 45，并捕获该实例的基本块 Trace；脚本卸载后返回值恢复。
7. 混合整数/浮点 ABI 得到 16.5，中文 UTF-8 长度为 6，十个栈参数求和为 55。
8. 先释放原 dlopen 引用，绑定仍保持副本可调用；释放最后绑定后，旧 binding 与旧 instance_id 被拒绝。
9. 重新加载得到新的实例 ID；session.reset 后绑定失效。

另有分页、未知实例、错误类型、依赖符号拒绝、活动脚本阻止引用释放等检查，共 26 项。

## 用户提供 APK 的验证

新版宿主上，记事本 APK 的冷启动兼容性 16 项回归通过。对其真实加载的以下库，使用新接口
完成实例绑定、定义导出解析和地址核对，绑定前后没有新增映射：

- `libmmkv.so`
- `libn.so`
- `libogre.so`

每个库从自身普通函数导出中取一个进行地址核对，没有假设所有库都导出 JNI_OnLoad。
没有调用这些业务函数；业务 ABI 和自然执行时的函数级 Hook/Trace 仍是下一步。

## 构建与复现

```powershell
python tools/build.py --target engine --probe --control --instrumentation --offline
python tools/build.py --target fixture --offline

# 将更新的 fixture APK 导入容器并启动，读取本次实际 PID。
python tools/check_instance_binding.py --serial 3e6f1443 --pid FIXTURE_PID --output artifacts/p5-instance-binding.json

# 目标 APK 冷启动回归及真实模块的只读绑定校验。
python tools/check_target_compatibility.py --serial 3e6f1443 --restart-host --exercise-ui --output artifacts/p5-target-regression.json
python tools/check_target_bindings.py --serial 3e6f1443 --pid NOTEBOOK_PID --output artifacts/p5-target-bindings.json
```

已验证的 ARM64 宿主单独保存为 `artifacts/NewBlackbox-P5-arm64-debug.apk`。
P5 阶段末曾构建并检查默认基线 APK，不包含 engine 共享库。
后续 P6 的最新产物、启动自然调用和回归结果见 [STARTUP_OBSERVATION.md](STARTUP_OBSERVATION.md)。

主要实现：`native-instrumentation/src/modules.c`、`InstrumentationSession.java`、`EngineControl.java`。
原有 NativeSession 的 ABI 调用实现抽出为共享入口，绑定调用继续复用同一套 dyncall。
旧 `module.load`/`call.native` API 保留原语义。
