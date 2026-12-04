# External Evidence Import

## 适用场景

用例由外部流程执行（例如 Web UI E2E、人工页面操作、独立 CLI 会话），本 skill
不执行这些操作，只接收其证据并纳入统一结果与发布清单。

边界：

- 本 skill 不启动浏览器、不操作页面、不注入故障。
- 外部流程负责产出截图、步骤对应关系和执行结论。
- 本 skill 负责校验、归一化、生成报告和发布包。

## 输入协议

外部流程在用例目录下提供 `external-evidence.json`：

```json
{
  "schema_version": 1,
  "case_id": "101664",
  "title": "直接创建空加密云硬盘",
  "disposition": "EXECUTED_PASS",
  "executed_local": "2026-12-03T14:20:00+08:00",
  "executor": "tester@example.invalid",
  "notes": "",
  "defect": "",
  "steps": [
    {
      "step": 1,
      "caption": "加密卷创建完成，状态 Available",
      "image": "screenshots/步骤01-加密卷创建完成.png"
    }
  ]
}
```

要求：

- `disposition` 使用 `publish-format.md` 的六态。
- `steps[].step` 从 1 开始且递增；每张图只归属一个步骤。
- `image` 相对用例目录，禁止绝对路径和 `..`。
- 阻塞、跳过、用例问题和未执行均须提供 `notes` 或 `defect` 说明依据。单项有效依据即可发布,
  占位词不构成依据。
- 外部流程不得写入口令、Token、Cookie 或完整密钥材料。

## 导入流程

1. 单独导入时, 将材料放入 `<RESULT_ROOT>/cases/<CASE_ID>/`。用例编号与目录一致。
2. 用 `export-publish-manifest.py --result-root "$result_root"` 导出。外部证据路径先按用例目录解析,
   再转换为运行根相对路径。已有 `publish-case.json` 的图片继续按运行根相对路径解析。
3. 本地和外部输入有同一编号时比较结论、步骤和已有依据。可合并的条目记录所有来源, 冲突时返回错误。
4. 用 `lint-publish.py` 核验完整清单。准备用于 MeterSphere 写入时同时提供计划和项目 ID。

## 与 V3 的关系

V3 contract 用于可声明、可自动判定的后端用例。外部证据保存在各自的记录中。两个来源可共用
发布清单, 通过逐条 `sources` 区分。V3 未完成用例单列为暂缓, 外部证据与其编号相同会报告冲突。
