# E7：可编程分析方案（2026-11-27）

## 1. 定位

E7 把 E6 的单次 `AnalysisSpec` 升级为可复现、可批量、可索引的本地分析方案。一次 `CampaignSpec` 编排多个命名分析场景，复用 `E6AnalysisSession.run_analysis()`，输出统一方案报告：

- campaign_id / plan_hash
- 场景列表与每场景 E6 结果摘要
- 聚合账本统计
- unresolved 汇总与失败项
- 本地源码哈希与 git heads

E7 是纯编排层，不新增 hook、native code、网络传输或 UI。所有样本、SO、APK、报告只保存在本机。

## 2. 文件

- `tools/e7_analysis_campaign.py`
  - `validate_campaign_spec(spec)`：校验并规范化 CampaignSpec。
  - `canonical_plan_hash(campaign)`：对规范化方案做稳定 SHA-256。
  - `E7CampaignRunner(session, ledger=None).run_campaign(spec)`：单一入口。
- `tools/check_e7_analysis_campaign.py`：本地验收脚本。
- `artifacts/e7-analysis-campaign-acceptance.json`：本地验收报告。
- `work/verify_e7_reg.py`：严格 UTF-8 本地回归汇总脚本。

## 3. CampaignSpec 字段

| 字段 | 含义 |
|---|---|
| `campaign_id` | 方案 ID |
| `budget.max_scenarios` | 场景数上限，1..8 |
| `budget.stop_on_failure` | 首场景失败是否立即中止 |
| `scenarios[].id` | 场景唯一 ID |
| `scenarios[].analysis` | 一个合法 E6 AnalysisSpec |

关键实现细节：`validate_campaign_spec()` 保存原始 `analysis` 用于执行；因为 E6 `run_analysis()` 会再次规范化 AnalysisSpec，直接执行已规范化对象会破坏 `call.arguments` 形状（E7 首次验收发现并修复此问题）。

## 4. 输出报告

`run_campaign()` 返回：

- `passed` / `status` / `campaign_id` / `plan_hash`
- `serial` / `pid` / `offset_spec`
- `spec`：规范化 CampaignSpec
- `scenarios`：每场景摘要（analysis_id、status、target_ids、call_values、unresolved 等）
- `unresolved`：跨场景汇总的未决项
- `failures`：失败项列表
- `ledger_summary`：总数、事件计数、证据等级计数
- `ledger`：完整 append-only 账本记录

## 5. 账本事件

| event_type | 说明 |
|---|---|
| `e7_campaign_started` | 方案开始、plan_hash 与场景 ID |
| `e7_scenario_result` | 单场景成功摘要 |
| `e7_scenario_failed` | 单场景失败 |
| `e7_campaign_completed` | 方案完成、失败数、未决项数 |
| `e6_*` / `e4_*` / `e5_*` / `capability_gate` / `active_call_*` / `generalized_scope_*` | 复用 E6 及其下游事件 |

所有 E7 自身事件均为 `observed`。E7 不生成 `register_natives` 事件，不把 loader unknown 升级为完整因果链。

## 6. 证据边界

- `loader_id=unknown` ⇒ unresolved / partial，不升级为 observed_to_observed。
- `call_id` 是编排 ID；source 事件里的 `call_id` 是 task-local。
- Campaign hash 只保证规范化方案的本地可复现性，不证明运行结果跨设备完全一致。
- 不提供 debugger、hard cancel、native crash isolation、副作用回滚或 UI。
- 不证明所有 SO/符号都适合主动调用或 trace；例如 bionic `abs` 可能因 IFUNC/tiny body 不适合 trace arming（E5 已记录）。
- 不外发样本、SO、APK、报告或地址数据。

## 7. 复现命令

```powershell
Set-Location 'D:\work\test\NewBlackbox'
& 'D:\work\test\frida-c\build-verify-client\Scripts\python.exe' -m py_compile tools\e7_analysis_campaign.py tools\check_e7_analysis_campaign.py
& 'D:\work\test\frida-c\build-verify-client\Scripts\python.exe' tools\check_e7_analysis_campaign.py --serial 3e6f1443 --output artifacts\e7-analysis-campaign-acceptance.json
& 'D:\work\test\frida-c\build-verify-client\Scripts\python.exe' work\verify_e7_reg.py
```

## 8. 实测结果（2026-11-27）

- E7 验收：`artifacts/e7-analysis-campaign-acceptance.json`，29 项全绿，pid=17376。
- plan_hash：`ada918d9d9c3551091f48e23da30e57de6ef3d0dfa992c02f44a243833cd3a1c`
- 三场景：
  - `fixture-analysis`：`Fixture.nativeAdd(20,22)=42`
  - `libc-call-analysis`：`libc.getpid()=pid`
  - `libc-scope-analysis`：native + trace 两源事件，scope partial
- 账本：全 observed；无 `register_natives` 伪造；unresolved 明确保留 loader unknown 与 scope partial。
- 回归：见 `artifacts/e7-reg-summary.json`（P18 四变体、P1-core 17、E1 16、E2 24、E3 24、E4 18、E5 32、E6 27、P17 512/512），`TOTAL 512 ALLPASS True`。
