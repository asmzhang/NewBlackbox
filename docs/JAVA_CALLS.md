# Java/JNI 方法索引与主动调用

2026-11-25，更新至 P17。手机主要入口为直接 Frida JS，见 P16_JS_WORKSPACE.md；本文件保留原类型化 API 的兼容说明。
驻留兼容 Java 服务从 P17 起在第一次 `java` 请求时加载，直接 JS 不触发它；见 P17_CODE_CLEANUP.md。
Java 方法索引、主动调用、对象句柄和异常可通过原来的
`TargetSession` 使用，也已接入标准 Frida 的驻留 Java 服务。Android 使用同一个 NewBlackbox 宿主，
当前 runtime_revision=8。P13 异步调用、取消和资源寿命见 [P13_ASYNC_CALLS.md](P13_ASYNC_CALLS.md)。

## 实际链路

```text
PC：TargetSession.java / call_java / construct_java
    ↓ 原有 script.post / events.poll
目标进程：一个按需启动的 java.service 脚本
    ↓ 已有 GumJS + Java Bridge
真实 ClassLoader + ART 反射
    ├─ Class.forName(name, false, selectedLoader)：索引不请求类初始化
    ├─ Method.invoke / Constructor.newInstance：显式主动调用
    ├─ 已注册 native 方法：ART 正常进入 JNI，提供 JNIEnv/receiver
    └─ Java.retain：跨请求保留对象；显式释放或服务停止时清理
```

反射复用真实 Android 的类型检查和调用路径。没有另写 JVM、JNI 模拟层或新增 Hook 引擎。
调用方法会按 ART 语义触发必要的类初始化及方法副作用；索引只请求元数据。
反射/类加载可见性仍受目标环境约束，不能承诺任意类或隐藏 API 都能访问。

一个目标连接按需持有一个 Java 服务，占用现有 16 个脚本槽中的一个。
它和 Java Hook、Native Hook、Trace 共用事件队列、连接与清理规则。
`tasks` 可查看服务，`stop TASK_ID` 可单独停止服务。

## 命令行

```powershell
python tools/engine_console.py --serial 3e6f1443
```

连接当前目标 PID 后：

```text
java {"operation":"describe"}
java {"operation":"loaders","params":{"limit":16}}
java {"operation":"classes","params":{"prefix":"dev.nativeengine.fixture.","limit":16}}
java {"operation":"methods","params":{"class_name":"dev.nativeengine.fixture.Fixture","limit":16}}
java {"operation":"methods","params":{"class_name":"dev.nativeengine.fixture.Fixture","native_only":true}}
java {"operation":"invoke","params":{"class_name":"dev.nativeengine.fixture.Fixture","method":"nativeAdd","static":true,"argument_types":["int","int"],"return_type":"int","arguments":[{"type":"int","value":20},{"type":"int","value":22}]}}
java {"operation":"handles"}
```

示例调用只适用于自有 fixture。方法名不能推导参数 ABI；用户目标需先确认完整签名。

## 操作与索引边界

| operation | 关键参数 | 结果 |
|---|---|---|
| describe | 无 | 实际线程、loader、限额、句柄数及能力边界 |
| loaders | offset、limit | 保留的真实 loader ID；bootstrap 是解析选择器 |
| classes | prefix，后续传 snapshot、offset、limit | 当前进程已加载类名的单个快照 |
| methods | class_name、loader_id、scope、name、native_only、constructors、offset、limit | 准确参数/返回类型、修饰符、JNI 描述符及声明类 |
| invoke | class_name、method、argument_types、return_type、static、arguments | 方法元数据、类型化结果、执行线程 |
| construct | class_name、argument_types、return_type="void"、arguments | 默认保留新对象，返回句柄 |
| array.read | handle、offset、limit、result_mode | 对已保留数组读取一页元素 |
| handles | offset、limit | 当前服务保留的对象及实际类名 |
| release | handles 数组 | 批量释放；先验证全部句柄再开始释放 |

`loader_id` 默认 `target`，也可使用 `loaders` 返回的 ID 或 `bootstrap`。
结果中的 loader ID 依据 JNI 对象身份判定，identity_hash 仅供显示。
Android 的核心类可能返回实际 `java.lang.BootClassLoader` 对象，而非 null；保留真实结果。

`classes` 是进程范围的已加载类名集合，去重后排序。它不代表 APK 全部 DEX 定义，
同名类的具体定义需通过 `methods` 的 loader 选择确定。新快照会替换旧快照；
旧 snapshot 会被拒绝。类名最多保留 20000 个，超出时返回 truncated。

方法索引使用 `Class.forName(..., false, loader)`，不请求目标类初始化；这不表示
目标类此前没有初始化。`scope=declared` 默认只取本类声明及构造器；`public` 取公开方法
（可包含继承项）和公开构造器。方法页按名称/描述符/声明类排序。
类定义变化或新类加载后的快照应重新获取，方法分页尚未提供热替换事务快照。

`native=true` 表示 Java 声明带 native 修饰符。它没有提供 RegisterNatives 的注册记录、
函数地址或 SO 对应关系，也不证明该方法当前已成功注册。
本阶段调用已注册 native 方法使用 ART 的正常 JNI 路径，不支持把任意 JNI 指针当普通 C ABI 调用。

## 显式类型与对象

```python
from engine_session import TargetSession

with TargetSession(serial, pid) as s:
    declarations = s.java_methods('dev.nativeengine.fixture.Fixture', native_only=True)
    result = s.call_java(
        'dev.nativeengine.fixture.Fixture', 'nativeRoundTrip',
        ['java.lang.String'], 'java.lang.String',
        [{'type': 'java.lang.String', 'value': '真机📱'}], static=True)
    assert result['value']['value'] == 'hello, 真机📱'

    obj = s.construct_java('java.lang.StringBuilder', ['java.lang.String'],
                           [{'type': 'java.lang.String', 'value': '开始'}])['value']['handle']
    s.call_java('java.lang.StringBuilder', 'append', ['java.lang.String'],
                'java.lang.StringBuilder', [{'type': 'java.lang.String', 'value': '📱'}],
                static=False, receiver=obj)
    # append 返回的对象也会保留独立句柄，可用 handles 查看并释放。
    s.release_java(obj)
```

| 参数形式 | 示例/约束 |
|---|---|
| 基本类型 | {"type":"int","value":42}；类型必须与参数准确一致 |
| long | {"type":"long","value":"9223372036854775807"}；十进制字符串保留 64 位精度 |
| char | {"type":"char","value":"A"}；一个 UTF-16 单元 |
| String | {"type":"java.lang.String","value":"中文📱"} |
| null | {"type":"null"}；只允许引用参数 |
| 对象 | {"handle":"当前服务返回的ID"}；检查实际对象的可赋值性 |
| 数组 | {"type":"[I","value":[{"type":"int","value":1}]} |
| 嵌套数组 | 使用 [[I 或 [[Ljava.lang.String; 等 Java Class 类型名，每层元素仍显式标型 |

byte/short/int 范围、long 范围、boolean/char、有限浮点值、引用可赋值性和 receiver 均先检查。
float/double 的非有限返回值使用字符串和 nonfinite 标志表达，保持 JSON 有效。
不自动把数字字符串转 int、不把 long 缩成 JS number、不把无关对象传给引用参数。

invoke 必须显式传 static 布尔值。实例调用还必须提供 receiver 句柄。
非公开调用必须显式 `allow_nonpublic=true`，默认拒绝。
基本类型和普通 String 默认按值返回；其它引用对象（含数组）返回句柄。
`result_mode=handle` 可显式保留 String；构造器默认返回句柄。
引用结果可以多次保留同一个 Java 对象，每个句柄分别拥有一个保留引用。

句柄不是裸指针，不直接输出 jobject 地址。ID 带 workspace、服务任务和 generation，
对原连接服务，释放、停止服务、reset 或断开后均失效；重连和服务重启不能复用。
驻留服务的对象由目标进程持有，PC 断开不会使它们失效；同一运行时重连可继续使用。
被调用方法自身保存的对象不受这些句柄的释放控制。

## 限额、异常与超时

每服务最多 128 个对象句柄、32 个 loader；每页最多 32 项、每类最多 8192 个成员。
输入数组每层最多 256 项、嵌套最多 8 层、字符串最多 4096 个 UTF-16 单元。
SDK 请求和成功响应分别限 24 KiB UTF-8；结果过大时请求更小页面或保留 String 句柄后切片。
错误响应保留最多 2048 单元的异常消息及堆栈，并报告截断。

Method.invoke 包装的 InvocationTargetException 会展开为真实异常类型、消息及堆栈，
通过 `JavaServiceError.error` 和统一事件返回；CLI 也显示结构化 details。
业务方法抛异常不会消耗服务监听器，后续合法请求可继续。
失败响应前本次新保留的对象引用会回收；方法已经产生的副作用不会回滚。

主动调用运行在 `engine-call-*` 工作线程，GumJS 负责提交及编码结果，不是应用主线程。
依赖 UI Looper/特定线程的方法需要后续执行策略，不能据此承诺任意业务调用都能成功。
SDK 等待超时抛 `JavaWaitTimeout` 并返回 request_id；停止等待不等于取消。
迟到结果仍进入同一事件流，下一请求依据 ID 分流，不自动重试。
迟到结果包含对象句柄时，使用 handles/release 管理或停止服务清理。

已验证两个 Java 工作线程阻塞时，控制请求、GumJS 计时器和自然 Hook 仍能继续。
有界队列、异步状态、排队取消、协作中断和真实对象/SO 引用寿命已在 P13 验收。
无限阻塞、native 崩溃和硬取消尚未隔离。stop/reset/disconnect 不是硬终止正在执行的方法；
原连接放弃运行体后，它仍占进程限额至实际返回。驻留 PC 断开则保留原调用，不自动取消。
独立进程隔离无法直接复用目标进程的对象引用。

## 真机复现

小米 23049RAD8C / Android 13 / ARM64 / 4 KiB 页。以下保留原 P10 报告命名；当前使用 P17 宿主。

```powershell
python tools/check_java_service.py --serial 3e6f1443 --output artifacts/p10-java-service.json
$fixturePid = (Get-Content artifacts/p10-java-service.json -Raw | ConvertFrom-Json).pid
python tools/check_java_console.py --serial 3e6f1443 --pid $fixturePid --output artifacts/p10-java-console.json
python tools/check_engine_session.py --serial 3e6f1443 --pid $fixturePid --output artifacts/p10-check_engine_session.json
python tools/check_engine_console.py --serial 3e6f1443 --pid $fixturePid --output artifacts/p10-check_engine_console.json
python tools/check_instance_binding.py --serial 3e6f1443 --pid $fixturePid --output artifacts/p10-check_instance_binding.json
python tools/check_instrumentation_protocol.py --serial 3e6f1443 --pid $fixturePid --output artifacts/p10-check_instrumentation_protocol.json
python tools/check_rpc.py --serial 3e6f1443 --pid $fixturePid --output artifacts/p10-check_rpc.json

python tools/check_target_java_index.py --serial 3e6f1443 --output artifacts/p10-target-java-index.json
$targetPid = (Get-Content artifacts/p10-target-java-index.json -Raw | ConvertFrom-Json).pid
python tools/check_target_compatibility.py --serial 3e6f1443 --pid $targetPid --exercise-ui --output artifacts/p10-target-compatibility.json
```

fixture 测试只主动调用自有代码及标准库。目标 APK 检查只读元数据；兼容回归主动调用的是
自有 probe SO，并透传观察目标生命周期。不会创建或修改笔记。
自动启动辅助程序会重启这台小米上的 Blackbox，复现前应结束正在进行的目标分析。
完整计数、样本和局限见 P10_ACCEPTANCE.md 与对应 JSON。
