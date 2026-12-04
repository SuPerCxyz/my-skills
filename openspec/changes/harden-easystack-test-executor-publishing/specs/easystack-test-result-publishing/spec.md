# Spec Delta

## Purpose

从 EasyStack V3 运行和外部执行证据生成可追溯的用例结论与发布清单, 让操作者能在写入 MeterSphere 前核对目标和证据, 并核验每条已发布的评论。

## ADDED Requirements

### Requirement: Validate case disposition before freezing the V3 verdict

V3 SHALL 在冻结 verdict 前验证显式六态结论、功能检查与所需依据, 既有结果缺少显式结论时保留有效 PASS/FAIL 的推导。

#### Scenario: Reject a contradictory or invalid observation

- **WHEN** 观察中的显式已执行结论与 harness 派生的功能结果冲突, 或结论未知, 或非执行结论缺少所需依据
- **THEN** finalize 返回错误, verdict、事件及推进状态仍可在修正观察后正常生成

#### Scenario: Report an unfinished V3 case

- **WHEN** V3 用例仍未完成, 包括其目录已有截图或已派生中间结果的情况
- **THEN** 报告或导出单列该用例的阶段及原因, 可发布条目只包含通过结果校验的已完成用例

### Requirement: Import and reconcile external execution evidence

导出器 SHALL 支持独立外部证据及与 V3 结果混合的输入, 用稳定用例编号标识证据来源, 将用例相对截图路径归一为结果根目录相对路径。

#### Scenario: Import a standalone evidence case

- **WHEN** 用例目录提供有效的 `external-evidence.json` 及其截图
- **THEN** 即使缺少运行合约或执行状态汇总, 也可导出该用例, 并用相同的路径定位其证据

#### Scenario: Combine compatible sources and report conflicts

- **WHEN** 运行目录同时包含已校验的 V3 结果和外部证据
- **THEN** 不同用例可共存, 同一用例的冲突被明确报告, 且不会静默覆盖或生成可发布的冲突条目

### Requirement: Check publication inputs before writes

发布入口 SHALL 在任何远端写入前校验清单、计划和项目绑定以及所有附件, 与 lint 共用同一结果根目录和解析规则。

#### Scenario: Reject invalid inputs

- **WHEN** 清单或目标绑定无效, 或附件缺失、类型不支持或路径逃逸结果根目录
- **THEN** 返回错误且无上传和评论写入

#### Scenario: Preview a publication without writing

- **WHEN** 操作者使用 `--dry-run`
- **THEN** 输出发现的问题和可执行动作, 远端记录和本地发布状态均保持原样

### Requirement: Reconcile all in-scope execution statuses

对账 SHALL 比较清单内各用例的本地结论、远端状态和远端执行人, 严格模式对状态差异和计划内缺失用例返回非零。

#### Scenario: Identify a non-passing disagreement

- **WHEN** 本地为失败, 同一计划用例的远端状态为跳过
- **THEN** 报告这条差异与执行人, 严格对账失败

### Requirement: Scope and verify MeterSphere execution comments

适配器 SHALL 依据目标计划用例、已核实的当前账号及发布标记识别记录, 并核验目标、结论、正文和关联图片。

#### Scenario: Match only a comment for the target plan case

- **WHEN** 同一账号在其他计划或手工创建的评论含相同步骤文案
- **THEN** 这些评论不会被当成已发布记录, 替换也只可能处理符合当前计划归属和发布标记的记录

#### Scenario: Publish an evidenced outcome without screenshots

- **WHEN** 清单包含无图的阻塞、跳过、用例问题或未执行结论, 且依据有效
- **THEN** 评论体现该结论及依据, 核验以远端实际存在的这条评论为准

#### Scenario: Verify a replacement before removing the previous comment

- **WHEN** 操作者选择替换既有的发布评论
- **THEN** 旧评论在新评论与附件核验成功前仍可用, 失败时报告部分结果及恢复状态

### Requirement: Resolve ambiguous writes and protect session credentials

适配器 SHALL 根据远端可观察结果恢复回执不明的写入, 并使会话凭据仅发送到所配置的源。

#### Scenario: Check whether an ambiguous save took effect

- **WHEN** 评论保存请求的回执超时或丢失
- **THEN** 先按发布标记查询远端, 恢复可核验的已保存状态, 无法判定时停止自动重发并报告待核验状态

#### Scenario: Block credentials on a cross-origin redirect

- **WHEN** API 试图把鉴权请求重定向到不同源
- **THEN** 目标源收不到会话凭据, 适配器返回可识别的请求失败
