# Publish Format

## 目的

将本地执行结果转换为 [发布清单](../schemas/publish-manifest.schema.json)。发布读取已完成的
证据, 使用六态结论, 标明每条记录的来源。未完成 V3 用例列在 `withheld_cases`。
示例见 [publish-manifest.example.json](../examples/publish-manifest.example.json)。

## 六态执行结论

`functional_status` 仍只表示功能检查的 PASS/FAIL。对外展示使用独立的
`execution_disposition`，两者不互相覆盖。

| disposition | 中文结论 | 准入证据 |
|---|---|---|
| `EXECUTED_PASS` | 通过 | required functional checks 全部 PASS |
| `EXECUTED_FAIL` | 失败 | 显式 V3 结论至少有一项 required functional check 实际为 FAIL, 外部结论有失败证据 |
| `BLOCKED` | 阻塞 | 缺陷号或复现证据, 根据同一缺陷推定时在 `notes` 说明依据 |
| `SKIPPED` | 跳过 | 原因（能力缺失 / 范围外 / 依赖不满足） |
| `CASE_ISSUE` | 用例问题 | 用例缺陷或说明；不要求执行截图 |
| `NOT_EXECUTED` | 未执行 | 不得给出通过或失败结论 |

映射关系：

```text
通过 -> EXECUTED_PASS
失败 -> EXECUTED_FAIL
阻塞 -> BLOCKED
跳过 -> SKIPPED
用例问题 -> CASE_ISSUE
未执行 -> NOT_EXECUTED
```

缺省规则：未提供 `execution_disposition` 时，按 `functional_status` 推导为
`EXECUTED_PASS` 或 `EXECUTED_FAIL`，保持既有报告兼容。

## 上传文案

每个用例只允许一条对外发布记录。文案固定按步骤组织：

```markdown
步骤1：<中文说明>
![](<图片地址>)

步骤2：<中文说明>
![](<图片地址>)
```

规则：

- 步骤号从 1 开始连续编号。导出器将从既有报告或截图目录推断的附件按原顺序编号。
- 每张截图必须归属一个步骤，禁止只在末尾堆图。
- `caption` 必须含中文，长度 4–120 字；禁止纯 ASCII 文件名、禁止占位词。
- 禁止“页面 E2E 验证通过”“详见本地结果目录”“见附件”“略”等空话。
- 非执行结论（阻塞 / 跳过 / 用例问题 / 未执行）允许没有截图，但必须有
  `notes` 或 `defect` 写明具体依据。检查会拒绝占位词。
- 图片只允许 PNG / JPEG, 单张建议不超过 5 MB。附件路径相对于可信结果根目录, 拒绝绝对路径、
  `..` 和越界 symlink。清单默认放在 `<RESULT_ROOT>/publish/`, 自定义目录需为 lint、发布和核验传入
  `--result-root`。真实发布要求清单的 `plan.id` 和 `project.id` 与命令行一致。

## 截图命名

推荐使用以下文件名, 保留可读的步骤和说明。

```text
步骤<NN>-<中文说明>.png
```

`NN` 对应原步骤。使用 `--caption-map` 时以显式的说明及步骤顺序为准。

## 发布包

```text
<RESULT_ROOT>/publish/
├── manifest.json        # 发布清单
├── lint.md              # 发布前检查结果
├── reconcile.md         # 本地与外部状态对账
├── state.json           # 已发布记录（commentId、图片名），权限 0600
└── verify.md            # 发布后核验结果
```

## 幂等与安全

- 核验按计划归属、作者、发布标记、正文和图片内容识别已发布记录。
- `state.json` 记录待核验的写入、已核验评论 ID 和图片名。使用同一状态文件续跑。
- 替换先核验新记录, 再按同一目标和账号下的原发布标记清理旧记录。
- 严格对账覆盖清单范围内的全部状态差异和缺失用例。对账报告还包含远端执行人。
- 发布包只保存结果和证据, 凭据由环境配置提供。
