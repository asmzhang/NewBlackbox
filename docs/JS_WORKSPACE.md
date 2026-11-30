# docs/JS_WORKSPACE.md — 手机端 JS 脚本工作区（现行）

> 状态：**现行**。P16_JS_WORKSPACE.md 保留为历史记录（编辑/导入的首版），本文件取代其"如何把脚本送进引擎"的描述。

## 1. 定位

"分析会话 → 工作区 = JS 脚本"是产品侧唯一的脚本入口：脚本在**设备上的引擎进程**里执行，
PC 端（`tools/engine_session.py`、`tools/nb.py`、`resident-client.js`）只是同一协议的客户端，
不参与执行、不接管脚本内容。UI 不做正式前端，只提供"把脚本送进去 + 看日志"的最小闭环。

## 2. 三条送脚本的路径

| 路径 | 控件 | 交互成本 | 适用 |
|---|---|---|---|
| 内置预设 | 下拉 `选择脚本预设` + `填入` | 2 次点击，无键盘 | 起手就要一个能跑的骨架 |
| 本地脚本 | 下拉 `选择本地脚本` + `刷新` / `导入` | 2–3 次点击，无键盘、无系统选择器 | 反复迭代的脚本、批量灌入 |
| 系统文件选择器 | `导入 JS` 按钮 | 需要浏览目录 | 一次性导入任意位置的文件 |

**预设**（`AnalysisActivity.PRESET_NAMES`）：`日志心跳`、`Java 观察骨架`、`Native 导出枚举`。
模板只含通用 API（`Java.perform` / `Module.enumerateExports` / `send`），**不含任何业务包名、类名或 SO 名**，
填入后仍需用户自己补目标标识；预设只是省掉样板代码，不代表已经绑定目标。

**本地脚本目录**：`getFilesDir()/scripts/`（宿主进程私有，无需存储权限）。
规则：只列 `.js`、按文件名排序、单文件上限 48 KiB、严格 UTF-8 解码、含 NUL 字节直接拒绝。
`刷新` 会重扫目录并在状态栏报告数量；`导入` 把选中文件的内容与文件名写进编辑器，**原样不改写**。

批量灌入示例（不需要 root，`run-as` 足够）：

```
adb push edited.js /data/local/tmp/edited.js
adb shell run-as top.niunaijun.blackbox mkdir -p files/scripts
adb shell run-as top.niunaijun.blackbox cp /data/local/tmp/edited.js files/scripts/edited.js
```

**系统文件选择器**：`导入 JS` 走 `ACTION_OPEN_DOCUMENT`（`*/*` + `CATEGORY_OPENABLE`），
读到的字节按 UTF-8 解码后原样进编辑器。不同 ROM 的 picker 包名不同（AOSP `com.android.documentsui`、
GMS `com.google.android.documentsui`），因此自动化只断言"picker 起来了"，不在 picker 里打字。

## 3. 加载 / 卸载 / 日志

- `加载`：把编辑器内容 + 文件名作为 `task.start{kind:"script",name,source}` 提交，
  引擎返回 `task_id`；状态栏显示任务号，提示去看日志。
- `卸载`：`task.stop{task_id}`；只回收该脚本自己注册的 hook，**不自动回滚脚本已产生的副作用**。
- `日志`：`task.logs{task_id,limit}`，只读保留窗口；`send` / `console` / `error` 都进同一序列。
- 草稿：编辑器内容按目标包名存 `SharedPreferences`，退出再进不丢（`draft_preserved_across_activity_reopen`）。

## 4. 测试

零键盘路径是硬约束（`tools/check_phone_scripts.py`）：编辑器与 picker **从不键入**，
预设与本地导入都靠点击完成；只有"系统 picker 能打开"这一项会触碰 picker，且仅断言前台包名后返回。

```
python tools/check_phone_scripts.py --serial <serial> --output artifacts/p16-phone-scripts.json
python tools/regression/run_regression.py --serial <serial> --only P17-phone_scripts
```

当前断言 20 项，全部覆盖：同宿主编辑器、预设填入、本地导入、加载/日志/卸载、
编译错误回显、picker 可打开、整文件字节一致、文件名一致、源码哈希一致、
Java+Native 直调结果、PC 只读同脚本、PC 接管后手机端被拒、PC 断连后原脚本存活、
卸载后日志仍在、普通目标结果不受影响、草稿保留。

## 5. 边界

- 脚本内容不出设备；`check_phone_scripts.py` 只断言哈希与结果值，不回传脚本文本。
- 本地脚本目录是宿主私有目录，不写外部存储，不申请存储权限。
- 预设模板不含业务标识，避免把"能跑"误当成"已定位目标"。
