# MeterSphere 适配器

本文件记录 `scripts/publish_metersphere.py` 使用的接口和操作顺序。
接口适配目标为 `v2.10.16-lts`, 可用 `GET /api/system/version` 确认版本。

## 1. 模块前缀

MeterSphere 是多模块网关，不是单一 `/api`：

| 模块 | 前缀 | 示例 |
|---|---|---|
| 测试跟踪（计划、用例、评论） | `/track` | `POST /track/test/plan/case/list/1/100` |
| 系统 / 用户 | `/api` | `GET /api/user/info` |
| 项目 / 设置 | `/project`、`/setting` | 由页面请求确认 |

网关会剥掉一层 `/api`。把 `/api/test/case/comment/save` 当测试跟踪接口会得到 404。

## 2. 鉴权

两种方式：

1. 用户会话（推荐）：请求头
   ```text
   X-AUTH-TOKEN: <sessionId>
   CSRF-TOKEN: <csrfToken>
   ```
   `sessionId` 和 `csrfToken` 来自浏览器 `localStorage["Admin-Token"]`。
   会话可复用，不必每次登录。
2. API Key：只用于 `/api` 系统接口；测试跟踪模块未验证。

运行前将用户已确认的 MeterSphere 入口设为 `METERSPHERE_BASE_URL`。从同一个已授权登录会话
取得 `Admin-Token` 内的两个值, 分别设为 `METERSPHERE_SESSION_ID` 和 `METERSPHERE_CSRF_TOKEN`。
使用已授权的浏览器会话文件时, 设置 `METERSPHERE_STATE_FILE` 供适配器按源读取这一对值。终端示例
只引用环境配置, 凭据留在当前授权会话。

注意：

- **`CSRF-TOKEN` 对 GET 也是必需的**；缺失时返回 500，不是 401。
- 会话失效时返回 302，响应头 `authentication-status: invalid`。
- 路径不存在时返回 404，响应体 `path` 是剥掉 `/api` 后的真实路径。

## 3. 计划与用例

```text
POST /track/test/plan/case/list/{page}/{size}
Body: {planId, projectId, components, nodeIds, ...}
Resp: data.listObject[], data.itemCount, data.pageCount
```

关键 ID 链：

```text
用例编号 num(101664)
  -> 计划用例 id        listObject[].id       用于 belongId、状态变更
  -> 功能用例 caseId    listObject[].caseId   用于评论查询/保存
```

评论和图片都挂在 `caseId` 上；执行评论的 `belongId` 用计划用例 `id`。

## 4. 评论

```text
GET  /track/test/case/comment/list/{caseId}          # 全部
GET  /track/test/case/comment/list/{caseId}/{type}   # CASE / PLAN / REVIEW
POST /track/test/case/comment/save
Body: {caseId, description, type, belongId}
GET  /track/test/case/comment/delete/{commentId}
```

| 场景 | type | belongId |
|---|---|---|
| 计划执行评论 | `PLAN` | 计划用例 id |
| 用例自身评论 | `CASE` | 空 |
| 评审评论 | `REVIEW` | 评审 id |

计划执行页默认筛选 `PLAN`；写成 `CASE` 会显示“暂无评论”。

## 5. 图片

```text
POST /track/resource/md/temp/upload      # multipart: file + request
POST /track/resource/md/save/image       # {projectId, resourceId, fileNames}
GET  /resource/md/get?fileName=<name>    # 注意：不在 /track 下
```

`request` 字段是 JSON 片段：

```json
{"id": "8位十六进制", "fileName": ".png"}
```

返回文件名形如 `abcd1234.png`。**只上传不登记，图片会消失**；必须再用
`save/image` 把 `fileNames` 绑定到 `resourceId`（通常用功能用例 `caseId`）。

## 6. 其它

```text
GET  /track/is-login                     # 会话校验，返回当前用户
POST /track/test/plan/case/edit          # 执行结果；字段多，本版本不自动写
```

`POST /track/test/plan/case/edit` 的最小可靠字段包括 `id`、`caseId`、`status`、
`projectId`、`results`、`remark`、`name`。状态写入会覆盖他人记录，本适配器默认
不提供自动状态变更，只输出对账清单。

## 7. 安全

- 会话和 CSRF 通过环境变量提供, 或从 `METERSPHERE_STATE_FILE` 指定的 0600 浏览器会话文件按源匹配。
  发布结果的 `state.json` 只保存恢复信息和记录 ID。鉴权请求遇到重定向会停止。
- 评论归属由计划用例 ID、当前账号和发布标记确定。替换先核验新评论和图片, 再核对旧评论归属后处理。
- 评论保存回执丢失时按标记查远端。保留原状态文件, 用相同目标和文件查看是否已可见。仍未确认时
  保留待核验状态, 避免第二次保存。附件登记或删除结果不明时, 先核实相关记录再恢复。
- 同一状态文件只允许一个发布进程。跨主机且相互独立的状态文件没有服务端幂等保证。

## 8. 发布操作

从 skill 目录运行, 将下面的路径和两个 ID 设置为用户授权的目标。会话和 CSRF 按上面的鉴权段落配置。

```bash
result_root=/absolute/path/to/test-results
meter_plan_id=plan-id
meter_project_id=project-id
manifest="$result_root/publish/manifest.json"
remote_status="$result_root/publish/remote-status.json"

python3 scripts/export-publish-manifest.py --result-root "$result_root" \
  --plan-id "$meter_plan_id" --project-id "$meter_project_id"
python3 scripts/lint-publish.py --manifest "$manifest" --report "$result_root/publish/lint.md"
python3 scripts/publish_metersphere.py check
python3 scripts/publish_metersphere.py fetch-status --plan "$meter_plan_id" --project "$meter_project_id" \
  --output "$remote_status"
python3 scripts/reconcile-results.py --manifest "$manifest" --remote "$remote_status" \
  --output "$result_root/publish/reconcile.md" --strict
python3 scripts/publish_metersphere.py publish --manifest "$manifest" \
  --plan "$meter_plan_id" --project "$meter_project_id" --dry-run
```

lint 或 dry-run 报错时先修复输入。严格对账报差异时带清单和执行人请用户确认。取得明确写入授权后,
执行发布并核验。已获授权替换自身旧评论时, 预检和发布使用 `--replace-own`。

```bash
python3 scripts/publish_metersphere.py publish --manifest "$manifest" \
  --plan "$meter_plan_id" --project "$meter_project_id"
python3 scripts/publish_metersphere.py verify --manifest "$manifest" \
  --plan "$meter_plan_id" --project "$meter_project_id" > "$result_root/publish/verify.md" 2>&1
```

执行状态由对账单独确认, 此流程只回填执行评论和截图。核验失败时保留结果清单和状态文件, 根据
报错复查目标评论和图片。命令只在实际查到匹配正文和图片后报告核验成功。
