# 上游限制：多个脚本替换同一个 Java 方法

结论先说：frida 的 Java Bridge 不支持「两个脚本同时 replace 同一个方法」，也不支持「一个脚本卸载后另一个脚本的 hook 继续有效」。这不是本引擎的缺陷，**官方 frida-server 16.7.19 上完全复现**，因此 P18 的两个变体在回归里记作 `xfail`（采集证据、不判定失败），引擎也不再随包携带任何桥接补丁。

## 证据

官方 server（非 frida-c，`127.0.0.1:27042`）上跑同样的脚本：

| 对照 | 脚本 | 结果 |
| --- | --- | --- |
| 系统方法双脚本 | `work/official_two_scripts.py` | `call=2`，两家 hook 都能挂上（系统方法走的路径不同） |
| 应用方法双脚本 | `work/official_fixture_two.py` | 第二个脚本 `load()` 时连接断开：`SIGSEGV SEGV_MAPERR fault addr 0x7d2af3bf90`，栈 `art::FaultManager::GetMethodAndReturnPcAndSp` ← `IsInGeneratedCode` ← `HandleFault` |
| 应用方法：挂两个方法、卸一个 | `work/official_fixture_unload.py` | 卸载 A 之后 B 的 `javaGreeting` hook 被还原（`hello, hello, test` 回到原值），进程存活 |

源码也承认这一点，`frida-java-bridge/lib/android.js`（6.3.9）里那句注释：`Already replaced by another script. For now we don't support replacing methods from multiple scripts, but we'll allow users to try it if they're feeling adventurous.`

机制：每个脚本的 realm 各自保存一份「原始 prologue」，第二个脚本保存到的是第一个脚本的桩；最后一个卸载的脚本会把桩写回入口点，`+8` 槽里却是原始代码 → `BR x0` 跳到垃圾地址 → `SIGBUS/SIGSEGV`。详见 [P18_FIX_FINAL.md](P18_FIX_FINAL.md) 的字节证据（那是补丁时期的历史记录）。

## 回归口径

- `tools/regression/p18_control.py`：`same_method`、`reload_after` 两个变体在报告里写 `xfail: true` 与 `upstream_limitation` 说明，同时保留 `error`、`stages`、`crash_log` 供排查。
- `tools/regression/run_regression.py`：`status` 取 `pass | xfail | fail`；`xfail` 计入阶段表但不进 `failures`，摘要仍打印 `xfail=1`。
- `plain_unload`、`native_unload` 依旧是硬门槛（`passed=true` 才算过）。

## 产品侧建议（未实现）

引擎可以主动把这个限制变成明确的错误，而不是让用户撞上崩溃：在 `InstrumentationSession` 的脚本加载路径里记录「本会话里哪个脚本声明了 `implementation` 赋值」，第二个脚本再对同一方法下手时直接返回结构化错误（例如 `JAVA_HOOK_OWNER_CONFLICT`）。这需要桥接层暴露一个「方法已被占用」的查询点，目前没有做。

## 复现

```
adb -s 3e6f1443 forward tcp:27042 tcp:27042   # 官方 frida-server 16.7.19
python work/official_fixture_two.py
python work/official_fixture_unload.py
```

（`work/` 是本地研究脚本，未纳入版本库。）
