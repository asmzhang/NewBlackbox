# 换机交接清单（2026-11-28 定格）

## 1. Git 状态（已收尾）

| 仓库 | 本地分支 | 远端同步 | HEAD |
|---|---|---|---|
| NewBlackbox | `asmzhang` | origin/main 0/0、origin/asmzhang 0/0（13 提交已推） | `7e1716b` |
| frida-c | `main` | origin/main 0/0（2 提交已推） | `92554433` |

- 两仓库工作区干净；仅剩 `+p+` 空垃圾目录（未跟踪，无影响）。
- NewBlackbox 远端有旧 tag `main`（c170aed），推送需全限定 refspec
  `git push origin asmzhang:refs/heads/main`；新机遇同名歧义同理。
- frida-c 自包含：vendored deps（55,277 文件，含改过的
  `deps/npm-gumjs-runtime/node_modules/frida-java-bridge/lib/android.js`）随 git 走。

## 2. 新机克隆（保持并列目录）

**工作分支是 `asmzhang`，不是 main**——克隆必须显式指定（origin/main 只是同内容镜像，
历史演进都在 asmzhang 分支上）。deps.lock 以 `../frida-c` 相对路径引用，两仓库必须在同一父目录下：

```powershell
mkdir D:\work\test; cd D:\work\test
git clone -b asmzhang https://github.com/asmzhang/NewBlackbox.git
git clone https://github.com/asmzhang/frida-c.git
```

## 3. Git 之外需重建的部分

| 项 | 旧机位置 | 新机做法 |
|---|---|---|
| Android SDK/NDK | D:\platform\Android\Sdk（NDK 25.2.9519653、cmake 3.31.6、platform-tools/adb） | 安装后改 NewBlackbox\local.properties 的 `sdk.dir`，或构建命令传 `-SdkRoot` |
| Python 验证 venv | frida-c\build-verify-client（未跟踪） | `python -m venv build-verify-client` 后安装 `frida==16.7.19`（与设备端 GUM_FRIDA_VERSION 对齐） |
| 构建产物 | artifacts/（1.4GB 证据）、build-*、runtime-priv、gumquickscript-java.h | 全部可由构建再生；依赖治理后生成物单源自动再生，禁止手改 |
| 设备环境 | Redmi marble，Android 13 arm64，序列号 3e6f1443；宿主+fixture APK | gradle assembleDebug 重装；`tools\fixture_control.py` 起目标 |
| 验收证据 | artifacts/*.json（878 份） | 可选拷贝以保留历史证据；不拷则按 §4 重跑生成 |

## 4. 新机验证三步

```powershell
# 1) 依赖契约：deps.lock 的 frida-c 提交/android.js sha256/导出符号/生成物新鲜度
python tools\nb.py doctor

# 2) 构建（需进程级 Bypass；输出 artifacts/instrumentation-jni/arm64-v8a/libengine_instrumentation.so）
powershell -Command "Set-ExecutionPolicy -Scope Process Bypass -Force; D:\work\test\NewBlackbox\tools/build.py --instrumentation --standard-gadget --probe --control --target engine --sdk-root <SDK路径>"

# 3) 回归基线：P18 四变体 + E 阶段验收 + P17 九组（隔离 venv 跑，协议组需 start_fixture 元组解包取 pid）
```

锁定基线（deps.lock）：frida-c commit `4a0d508cf0233e7b9639794abaf973ad296a8e26`、
android.js sha256 `9DDADFB4E66BB926DCDBFAB53235E765591B50B5DFB71A179D4075F59746EB6C`、
offset_spec `api33-arm64:jni16/quick24`。

## 5. 已知坑位（防重复踩）

- `start_fixture(serial)` 返回元组 `(pid, runtime)`，不是 dict。
- `p18_control.py` 的变体是位置参数，不是 `--variant`。已提交的可移植版在
  `tools/regression/p18_control.py`（runner 引用该路径）；`work/p18_control.py` 只是历史本地副本。
- 回归 runner：`python tools/regression/run_regression.py --serial <id>`（顺序执行全量阶段，
  输出 artifacts/regression-summary.json）。
- 验收输入基线：两份跨报告 join 的原始报告已快照提交在 `tools/regression/baseline/`；
  `tools/baseline_reports.py` 的 `bootstrap()` 会在 check_e0_ledger / check_p2_core_b /
  check_e1 / evidence_query 读到 artifacts 缺文件时自动按字节补齐（绝不覆盖已有文件）。
- P17 各 check 脚本：功能组要 `--serial`，本地组（E12/F0/F1）不要 `--serial`。
- 入口脚本只有 Python：构建 `tools/build.py`、回归 `tools/regression/run_regression.py`；
  不再有 .ps1/.sh/.bat，也没有 PowerShell 执行策略或 `$LASTEXITCODE` 一类陷阱。
- 并行跑设备回归会互相干扰（UIAutomation/fixture 状态争用），一律顺序执行。
- Windows 杀软坑位（2026-11-30 实测定位）：`frida-c\build-verify-client\Scripts\python.exe`
  （venv 启动器）被腾讯电脑管家判为不可信，其拉起的 java 对任何盘符的文件做写模式打开
  会被拒（`gradle-8.14-bin.zip.lck (拒绝访问)`），读打开正常；mise 基座 python 拉起的 java
  完全正常。build.py 纯标准库，直接用基座 python 跑即可：
  `C:\Users\Administrator\AppData\Local\mise\installs\python\3.12.13\python.exe tools\build.py ...`。
  回归 runner 的 fetch_python 优先 venv python 没问题（回归不拉 java）。
- 构建陷阱已根治：generate-runtime.py 每次镜像 vendored node_modules + CMake DEPENDS 含 deps JS；
  但仍不要手改 runtime-priv/gumquickscript-java.h（生成物）。
