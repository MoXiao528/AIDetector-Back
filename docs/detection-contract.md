# Detection Contract

这份文档只描述当前真实有效的检测契约，不再把未来能力和已开放能力混写。

## 1. 当前正式开放的能力

用户主链路正式开放的只有：

- `scan`

配套能力有：

- `auth`
- `quota`
- `history`
- `reports`
- `api keys`
- `admin`
- `teams`

下面这些当前不是正式开放功能：

- `polish`
- `translate`
- `citation`

如果你在代码里看到相关字段，先把它理解成兼容保留位，不要当成线上已开放能力。

## 2. 当前检测接口

主接口：

- `POST /api/v1/detect`

兼容入口：

- `POST /api/v1/scan/detect`
- `POST /api/v1/scan`
- `POST /api/scan/detect`
- `POST /api/scan`

五个入口共享同一套推理、配额和幂等边界。主入口返回 `DetectionResponse`，四个兼容入口继续返回 `AnalysisResponse`；新集成仍应只使用 `/api/v1/detect`。

前端主路径应该继续用：

- `POST /api/v1/detect`

### 长度预检

`POST /api/v1/detect/preflight` 接收 `{"text":"..."}`，沿用检测身份认证（游客、用户或具有 `detect:write` scope 的 API key），无需 `Idempotency-Key`。

返回字段：

| 字段 | 含义 |
| --- | --- |
| `characterCount` | 原文非空白 Unicode 码点数 |
| `tokenCount` | 与正式检测相同口径的 tokenizer 计数，包含特殊 token |
| `minimumTokens` | 固定为 256 |
| `ready` | 是否达到最低 token 数 |
| `estimatedAdditionalCharacters` | 按当前文本比例估计还需补充的非空白字符数；达标为 0，空文本或无法估算时为 null |

原文上限仍为 20,000 个 Unicode 码点，空文本可预检。预检在同一次同步鉴权回调中查询身份、检查 scope 并关闭数据库 Session，归还连接后才在线程池中进行分词计数；JWT、游客会话、API key、撤销状态与 scope 检查继续复用原逻辑。不调用模型、不创建检测记录、不预留或扣减额度。前端在编辑模式输入停止 500ms 后请求，文本变化立即使旧结果失效，只展示字符数、长度状态与近似补充建议；高亮预览暂停预检。建议值不是固定字数门槛，继续输入后会重新估算。

正式提交会重新执行同一长度校验。不足 256 token 时返回 `422 / TEXT_TOO_SHORT`，`detail` 包含上述字段和 `unit: "tokens"`，且不会启动推理或扣减额度。200 个字符不再作为最低检测条件。

## 3. 当前请求语义

### `Idempotency-Key`

五个检测入口都强制要求请求头：

```http
Idempotency-Key: 7b8b9d42-fb91-4e0f-a801-8ec6172eed9a
```

规则：

- 必须是 UUID；缺失或格式错误返回 `422`
- 一次用户发起的逻辑检测生成一个新 UUID
- 同一次逻辑检测遇到超时、断线或客户端重试时，必须复用原 UUID
- 同一 actor/key 正在处理时返回 `409`，并通过 `Retry-After` 告知等待秒数
- 同一 actor/key 换了请求内容时返回 `409`，不会启动第二次推理，也不会扣额度
- 已完成记录无法再回放结果时返回 `410`；复用旧 key 不会重新推理

这是 2.0.0 的硬切协议：服务端不补 key，也不为旧客户端保留无 key 分支。调用方必须和后端一起升级。

### `DetectRequest`

真实有效字段：

- `text`
- `editorHtml`
- `functions`
- `options`

`options.repre_guard` 是服务端检测结果的保留命名空间；客户端提交该顶层键（包括大小写或首尾空格别名）会在模型调用前返回 `422`。其他非保留 `options` metadata 继续兼容。

### `functions`

当前只允许：

- `scan`

现在不要再把下面这些当成有效请求能力：

- `polish`
- `translate`
- `citation`

## 4. 当前响应语义

### `score`

归一化后的 AI 概率，范围 `0 ~ 1`。

### `rawScore`

下游检测服务原始分数。

### `threshold`

下游检测服务阈值。

### `modelName`

对用户统一展示的模型版本名，不直接暴露真实 provider 模型名。

### `result.sentences`

新检测结果按原始非空段落返回，每条包含该段原文和用于高亮的聚合分数。历史快照可能包含合并段落范围。

主检测先对全文分句，再按原文顺序累加完整句子。拼接后经模型 tokenizer 计数，首次达到或超过 256 token 时在当前句末形成候选块。计数包含特殊 token，短段可与相邻内容共同检测。

文末尾块不足 256 token 且前面已有候选块时，将最后两块的原文拼接后重新计数，满足 `DETECT_MAX_INPUT_TOKENS` 硬上限（默认 512）就合并为一次推理，否则分别送检。尾块恰好 256 token 时独立送检，整篇不足 256 token 时在入口拒绝。最终块边界确定后计算模型分数、token 权重和段落覆盖关系。

`DETECT_MAX_INPUT_TOKENS` 是每次推理的硬上限，默认 512。追加一句会超过硬上限时，先提交已有缓冲，再处理该句。单句本身超限时切成满足硬上限的原文连续片段，所有余文继续检测。

全文 `score` 和 `rawScore` 按实际检测块的正文 token 数加权。`result.summary` 按检测块判定后的 AI/HUMAN token 权重计算占比。段落分数按各检测块在该段覆盖的正文 token 权重聚合，再映射为显示分数；`aiLikelyCount` 统计聚合后判为 AI 的显示段落数。分块详情保存在检测记录的 `options.repre_guard.segments`。

### 标题与署名的展示

明确的文档元信息返回 `sentences[].type="metadata"`，保留原文及格式，不单独高亮、展示 AI/Human 判断或计入 `aiLikelyCount`。`probability=0`、`score=0` 仅为兼容字段占位，不能解释为人工写作。旧 `/scan` 兼容响应新增可选 `type` 字段；`metadata` 对应的 `isAi=false`、`confidence=0` 同样不是人工判断。

识别规则仅包括：

- `editorHtml` 中明确的 `h1`～`h6`，且 HTML 全部非空段与 `inputText` 逐位置对应。
- 文章前两个非空段为“短标题＋独立署名”，且后面还有正文。标题最多 60 个非空白字符、无句末标点；署名最多 80 个非空白字符，匹配 `作者：`、`作者:`、`Author:` 或 `Author：`，名字部分不能含完整句子分隔符。

这些上限只用于上述结构的保守识别，不是普通段落的最低字数。短句、短对白、正文中提到作者都不会因为少于 40 字被过滤。

元信息仍随完整上下文送检，分块、全文 `score/summary` 和 Evidence 不变。历史读取、幂等回放、管理视图和 PDF 共用展示投影，不改写旧数据库快照；旧结果只有在原段位置及文本精确对应时才应用，覆盖正文的旧合并块不会被整体标为元信息。

### `result.sentences[].startParagraph / endParagraph`

表示该显示结果对应的原始非空段落范围。新结果中两者相等，历史合并块可以覆盖多段。

## 5. 富文本和高亮

如果请求里带了 `editorHtml`：

- 前端高亮预览优先基于原始富文本结构做局部标色
- 不再优先走纯文本重建整块 HTML

这能保住：

- 标题
- 列表
- 换行
- 强调
- 多段结构

如果没有 `editorHtml`：

- 系统会退化为基于纯文本的预览构建

## 6. 保留兼容字段

当前 `HistoryAnalysis` 和部分响应里仍然保留这些字段：

- `translation`
- `polish`
- `citations`

它们现在的真实状态是：

- `translation=""`
- `polish=""`
- `citations=[]`

这些字段存在的原因是：

- 历史记录结构稳定
- 兼容旧前端
- 给后续功能预留位

结论：

- 字段存在
- 不代表功能已上线

## 7. 二元公共分类契约

当前正式对用户展示的标签和摘要只有：

- `AI`
- `Human`

旧三分类历史仅作为内部持久化格式保留；读取时第三类标签、句段和摘要占比统一折叠进 `Human`。该投影不会迁移或改写数据库原始记录。

## 8. 文件解析边界

后端不再提供文件上传或解析接口：

- `POST /api/v1/detections/parse-files` 已硬删除，调用返回 `404`
- PDF、DOCX 和 TXT 均由浏览器在本地抽取文本
- 后端检测接口只接收抽取后的文本，不接收原始文件或 multipart 兼容请求

这不会改变当前首页和 Dashboard 的可见上传流程；它们原本就使用前端本地结构化导入逻辑。

## 9. 改动前最少要联动检查什么

### 改模型显示名

至少一起检查：

1. 后端常量
2. README
3. 本文档
4. 前端文案
5. 测试

### 改最小检测字数

至少一起检查：

1. 后端常量
2. 前端限制
3. 合并逻辑
4. README
5. 测试

### 改切段 / 合并逻辑

至少一起检查：

1. `_split_paragraphs`
2. `_merge_short_paragraphs`
3. 前端高亮映射逻辑
4. hover 联动
5. 测试

### 真正重新开放 `polish / translate / citation`

至少一起检查：

1. 前端功能入口
2. 结果 tab
3. 历史记录
4. PDF
5. OpenAPI
6. README
7. i18n
8. 测试

## 10. Evidence V1 本地计算与快照合同

EV4-01 已提供 `app.services.evidence_engine.EvidenceEngine` 的 Bundle 加载、响应校验、本地特征计算和 Reference 比较；
EV4-03 已接入应用生命周期和可选公共输出字段；EV4-02 已接通 Router HTTP 与本地比较，主检测分数、阈值和标签保持不变。
RepreGuard 的 D1 已本地实现内部 endpoint 和 py3langid 0.4.0 语言检查，并通过真实 Router 与主检测共存验收，整项 `DONE_LOCAL`；
EV4-04 已把 Evidence 快照接入既有结算事务。用户明确部署问题暂不处理，不阻塞后续本地开发。

### 配置与生命周期

| 配置 | 默认值 | 语义 |
|---|---|---|
| `DETECT_EVIDENCE_BUNDLE_PATH` | 空 | 部署提供的本地 Bundle 路径 |
| `DETECT_EVIDENCE_BUNDLE_SHA256` | 空 | 受控部署配置锁定的 64 位小写 SHA-256 |
| `DETECT_EVIDENCE_TIMEOUT_SECONDS` | `12` | Router HTTP、本地比较和词库匹配共用的总预算；有限 `(0,60]` 秒，非法值使 Evidence 降级 |

后端默认执行 Evidence，并公开已保存的有效快照。旧 `DETECT_EVIDENCE_MODE` 在进程环境或 dotenv 中的值均已失效，可删除该键。

主应用 lifespan 在 `app.state.evidence_engine` 持有一个实例；每次应用启动只构造一次，成功后的 `reference` 与已加载 Router 标识驻留内存，
响应校验不再读文件或重算 SHA。失败同样保留状态，重启应用才重试或应用新的配置；不实现在线配置热更新。
意外构造异常只记录固定告警并保留 `None`，不阻止主应用启动；退出时先等待已有 Evidence 任务结束，再关闭共享 HTTP 客户端。
路径、SHA、超时配置非法或加载失败只产生实例 `status=failed`，主服务可正常启动。

加载状态为 `ready/failed`，失败原因只为 `invalid_evidence_config/invalid_evidence_bundle`，
不包含本地路径、JSON 内容或底层异常。这里的 `ready` 仅表示消费实例已加载，不是产品 Evidence ready 或上线批准。

Bundle 读取上限及成员声明解压总量上限均为 32 MiB；先验证同一份读取 bytes 的外部 SHA，
再用标准库解析 ZIP，接受原 `manifest.json` 与 `reference.json` 两成员组合，或仅额外包含
`short_text_reference.json` 的三成员组合，不解压到磁盘。旧两成员 Bundle 保持兼容。
拒绝重复成员/JSON keys、额外成员、未知 schema、非有限数、路由合同漂移及不合法 Reference cells/metrics。
只验证消费所需语义，不重做研究 source/cohort 审计、不向 Runtime 扩散其细 SHA。

成功后的 `artifact_version` 使用 Bundle 外部 SHA；`reference_schema_version=1`、`feature_schema_version=1`。
Router 身份由 Bundle 的 `router.artifact_sha256` 绑定。冻结的 `serve_eligible=false` 和两个 waiver
保持原值；这份历史事实不阻止本地加载，也不授予 serve 权限。后续 EV4/EV6 验收控制上线。
回退应恢复匹配的 Bundle/Router 组合；单独更换成不匹配的一侧只能降级 Evidence。

### 公开读取

可选 `evidence` 仅位于标准 `DetectionResponse` 与 `HistoryRecordResponse` 顶层，结构直接沿用下方 `analyze` 结果；
不加入 `Analysis`、检测请求或手工历史输入。公共 Evidence 只读取已校验并保存的 `meta_json.evidence`，首次响应也使用这份快照；
`options.evidence` 仍是普通用户选项，按原规则清洗，不能成为服务端 Evidence。
新检测可产生该字段；幂等回放和普通历史列表/详情只读取已有快照，不加载 artifact、不重新推理或计算、不改写存储。
缺少、畸形或未知版本的快照只被省略，不造成主结果验证失败；有效的 `failed/unsupported/insufficient/partial/ready` 结果按原状态输出。
输出类型拒绝额外嵌套字段、非有限数和未知原因，校验固定指标/维度、版本、覆盖率与状态，避免透传路径、异常和额外正文。

检测列表和管理员详情共用 `project_public_meta_json`，移除原始根级 `evidence/artifactVersion`，防止绕过专用输出字段。
旧 scan 兼容接口和示例维持原白名单输出。PDF 的可选 `includeEvidence`（默认 `true`）控制是否导出已保存的写作特点。报告时间按可选 `timeZone`（默认 UTC，未知时区回退 UTC）显示，数据来自账号已有检测记录。

EV4-03 通过固定 Router 响应和预置快照验证投影；EV4-02 另用临时回环 HTTP Router、实际后端路由/客户端/特征计算验证请求链。
EV4-04 接通快照写入，首次响应、数据库、历史和幂等回放使用同一份已校验结果。

### EV4-04 快照与事务

`DetectionService.create_detection` 只接收服务端独立 `evidence` 参数，复用公开 schema 严格校验，再序列化为 JSON 基础类型。
合法结果写入既有 `Detection.meta_json.evidence`，根级 `artifactVersion` 取自同一结果；加载失败的合法快照允许该版本为 null。
客户端 options、Analysis 和手工历史输入不能创建服务端快照；不新建表或迁移。
合法的正常或降级结果都可保存，包括 `failed`、`unsupported` 和 `insufficient`。
校验或快照序列化失败时仅省略 Evidence 及其版本，首次响应也不输出未保存的候选结果。

快照随原检测结果、配额 ledger 和幂等完成状态一次提交；实际 flush/commit 失败沿用原事务回滚，不去掉 Evidence 重试第二次写入。
取消、过期 lease 和 owner 被接管仍按原合同处理；后台 Evidence 任务只计算，不能写快照。
提交成功后响应丢失，重放读取已提交快照，不重复模型调用、扣费或建记录。
历史读投影只校验已存快照 schema，不比对现在的制品 SHA，也不会补算或回写。更换 Bundle、改名、置顶及 guest claim 都使用原快照。旧记录没有快照时省略整个字段。

### EV4-02 整文调用与预算

所有五个检测入口共用 `_detect_impl`：先完成原有主检测分段和结果合并，再把原始 `payload.text` 一次性传给
`EvidenceEngine.run`；不规范化、不截断、不进入主检测重试/分段循环，不发送主标签或 score。
`run` 调用既有 `RepreGuardClient.route_evidence`，再在线程中调用已有同步 `analyze`；主标签仅供本地参考差异展示。
无有效配置或 Bundle、主检测失败、已完成幂等重放均不发起 Router HTTP。

Router 请求复用生效的检测 URL，JSON 为 `{"text":"用户原始整文","action":"evidence"}`，由检测端 `/detect` 分流；不再派生其他路径，不新增 URL 配置或客户端。
支持末尾为 `/detect` 或 `.php` 的 HTTP(S) 地址；后缀识别忽略大小写，请求实际 URL 保留配置中的大小写，生产实际地址必须为 HTTPS。query/fragment、userinfo、params、非 HTTP(S) 或其他路径在可选路径降级。
原协议要求 HTTPS PHP 透传整个 JSON 请求和响应以及令牌；仅提取 `text` 重建请求会丢失 action。下述可选 text 封装可适配这种请求转发，响应字段和令牌仍须完整保留。
复用连接池、`X-RepreGuard-Token`、128 KiB 声明/流式响应上限，不重试、不跟随重定向、不解析或透传非 200 错误正文。
HTTP 200 仍须通过严格 JSON（含重复键/非有限数拒绝）、schema 与已加载 SHA 校验。
传输失败/非 200 为 `model_unavailable`，超时为 `timeout`，畸形/超大响应或 SHA 不匹配为 `invalid_router_response`；
D1 合法 `failed/unsupported` 保留原原因；这些都只影响 Evidence。

单一总预算默认 12 秒（D1 默认 10 秒）；整体截止时间也约束持续零碎返回的 HTTP 响应，不能靠每次读超时续命。
后端每进程一个活动 Evidence 任务、零等待队列，繁忙立即返回 `failed/busy`。HTTP 后的特征计算、比较和词库匹配均在线程执行。
调用者超时或取消后，已有任务仍计入占位，直至有界 HTTP/实际线程结束；后台任务只计算，不做数据库结算或写入。
这不是 CPU/RSS 或 native 卡死硬隔离；不启动独立 worker/进程池。shutdown 等待占位任务完成，卡死线程也会阻碍正常退出。
运行日志只记录固定状态和耗时。

结算 lease 为 `max(DETECT_REQUEST_TIMEOUT, DETECT_SERVICE_TIMEOUT) + ceil(有效 Evidence 预算) + 30 秒结算缓冲`；
默认在 Bundle 可用时为 162 秒，Bundle 不可用时为 150 秒。Evidence 在结算事务加锁前完成或超时。
原 owner-token 与 lease 校验不放宽：取消请求保留原未知执行状态，过期/被接管的 owner 不能写结果或扣配额。
超时正常降级后主检测可结算，已完成 key 重放不再推理、扣费或新增记录。

<a id="text-封装协议演示分支"></a>

### text 封装协议

`DETECT_TEXT_ENVELOPE_ENABLED` 默认 `false`。开启后，主检测、整文 Evidence 和通过主检测执行的 readiness probe 都只发送一个 `text` 字段：

```json
{"text":"AIDT:1:detect\n用户原文"}
```

```json
{"text":"AIDT:1:evidence\n用户完整原文"}
```

JSON 中的 `\n` 解析后是一个 LF 分隔符。`AIDT:` 为保留命名空间，版本只接受 `1`，action 只接受 `detect/evidence`。检测端只按第一个 LF 分离协议头和正文，不 trim、不解码内层 JSON、不递归解释正文；正文自身的 CRLF、空白、引号、Unicode 和完整协议头都保留。封装请求只允许 `text`，额外 action（包括 null）或其他字段均拒绝；未知版本、错误 action、CRLF 协议头、缺少分隔符等返回固定脱敏 422。

协议不使用 Base64、HMAC、压缩或新密钥，继续要求 `X-RepreGuard-Token`。没有完整性签名，无法发现所有仍然合法的正文截短或改写；PHP 必须保留字符串内容、Token、响应字段和状态码。若 PHP 还有截断、trim 或响应裁剪，本方案不视为解决这些问题。

关闭开关时保持原 JSON 格式，`/evidence/route` 仍保留原请求协议。旧客户端直接向 `/detect` 发送以 `AIDT:` 开头的正文可能被解析或拒绝；这属于保留前缀的兼容例外。开启封装后，用户正文即使是一个完整合法封装，也只在外层解包一次。

| 检查位置 | 规则 |
|---|---|
| 公共业务入口 | 至少 256 token（含特殊 token）、原文最多 20,000 Unicode 码点 |
| 后端下游客户端，两种模式 | 原文严格字符串、非空白、1～20,000 Unicode 码点、可编码为 UTF-8；探针和分段不套用业务整文 256 token 下限 |
| 后端真正发送前 | 检查 HTTP 客户端生成的实际 JSON 字节，最多 128 KiB；发送检查过的同一份请求 |
| 检测端 ingress | 先鉴权，再检查声明长度和实际流，最多 128 KiB |
| 检测端请求模型前 | 单次解包，然后按还原原文检查 20,000 字符等原有条件；协议头不占原文字数 |

发送前失败不截断、不发网络请求，错误不包含原文、Token 或底层异常；请求体超限不触发主模型 token 超限拆分重试。主检测分块遵循第 4 节，极长单句的全部片段均送检，新结果 `truncated=false`。检测端 trim 和 Evidence 整文一次的响应/SHA、预算、失败隔离、结算与历史快照合同继续适用。

原文 Unicode 字符数与请求体字节数分别检查。后端通过不代表 PHP 重编码后的字节数也通过：例如将大量四字节 Unicode 字符重新序列化成 `\uXXXX` 转义会增加体积，检测端仍按实际 128 KiB 边界拒绝，不放宽限制。

#### 部署、验收和恢复

以下是获得部署授权后执行的操作，不表示目标服务器已验收。先记录实际部署 commit、镜像及受保护的配置备份（`.env`、实际使用的 Compose override、启动环境），保留 Token 与模型/Bundle。先更新兼容新旧协议的检测端并重启，再更新后端镜像、开启封装并重建 API。数据库无需迁移，不能使用删除卷的回退方式。

在后端仓库根目录，使用服务器原有的生产 Compose 文件组合重建；下面命令适用于原先就用默认 Compose 文件组合的部署：

```bash
docker compose up -d --no-deps --build --force-recreate api
```

后端镜像包含验收入口；服务 Token 和已配置的 Bundle/SHA 从运行环境读取，不放进命令参数。实际 PHP 的地址由操作者明确提供：

```bash
docker compose exec -T api python smoke_text_envelope.py --url https://umcat.cis.um.edu.mo/api/aidetect.php
```

脚本必须正常退出并通过主检测 probability 合同及 Evidence 五字段、匹配 SHA、`status=routed`、有效 route 和 `reason=null` 检查；仅 HTTP 200 或合法失败响应不是成功。该命令会真实调用模型，应在检测端与后端配置就绪后执行；本地模拟通过不能替代实际 PHP 回执。

Evidence 参考比较依赖匹配的 Bundle 与 Router。网页展示需部署支持该字段的前端 `dist`。

回退封装时，在后端设 `DETECT_TEXT_ENVELOPE_ENABLED=false` 并重建 API。PHP 丢弃 `action` 时，Evidence 请求可能被检测端当成主检测执行，返回的主检测响应会使 Evidence 降级。

`main` 合入此功能后也支持该配置，切回 `main` 不会关闭封装或恢复旧实现。代码回退应使用部署前记录的明确 commit 或镜像，并恢复对应版本的配置及实际 Compose 文件组合，不能把仓库内 Windows 开发 override 当作生产配置。

只有回退到尚未支持封装配置的旧版本时，才须从实际 `.env` **删除** `DETECT_TEXT_ENVELOPE_ENABLED`（仅设 false 仍是未知字段），同时清除 shell、Compose、service 的同名覆盖。其他配置键也应按目标版本核对，不放宽 Settings 校验。

切换代码不会更新运行中的容器，后端须按原部署方式重建或恢复镜像。若检测端也回退，先停止原服务进程，再恢复已记录版本并用原进程管理方式重启；仓库便携入口为 `python run_roberta_server.py`，不假设 systemd 单元名。恢复后分别验收主检测、Evidence 与已保存历史，不以分支名判断服务版本。

### D1 响应 schema v1

内部请求复用主检测入口：直连为 RepreGuard `POST /detect`，PHP 部署为生效 PHP 地址，均携带既有 `X-RepreGuard-Token`，
默认 JSON 精确为 `{"text":"用户原始整文","action":"evidence"}`；启用下述封装时只有 `text` 字段。不附主模型结果，不进入主检测分段循环。
未提供 `action` 或显式 `action="detect"` 时继续主检测；`action="evidence"` 直接复用 Evidence 处理、输入校验与独立容量，不运行主模型。其他 action 返回 422。
原 `POST /evidence/route` 仍接受精确的 `{"text":"用户原始整文"}`，供旧客户端兼容。先更新检测端再更新后端；新后端遇到旧检测端返回的分数时，按 `invalid_router_response` 降级而不重试。
请求体上限 128 KiB（含流式计数），text 严格要求非空白字符串、1–20,000 Unicode code points，
拒绝额外字段和类型转换。认证、体积和输入错误为非 2xx；输入校验响应不回显原文。
D1 业务结果含 `busy/timeout` 均为 HTTP 200，必须继续检查下面的 status/reason，不能仅看 HTTP 成功。

语言检查保留 py3langid 全部候选，`norm_probs=True`、不设 confidence 门。
初始化缓存公开 `rank("")`，逐请求对 NFKC/空白规范化后的整文只执行一次 `rank`：
排名与空输入完全相等、或首标签为 `und/zxx` 时返回 `failed/language_undetermined`；
首标签不在八语言时返回 `unsupported/unsupported_language`，不把 `wuu/yue/ary/arz` 映射到 `zh/ar`。
首标签受支持才执行冻结 XLM-R；不替换其最终 language/domain，也不加两模型一致性或低分拒绝门。
短文/混合文本按同一整文规则处理，不做分段投票或 Mixed；此分类器会误判，空信息检查也不覆盖所有无意义文本。

检测端的 `REPRE_GUARD_EVIDENCE_ENABLED` 默认关闭，显式启用才在启动时加载一次。Evidence 独立 1 active / 0 queued，复用既有 admission；
默认响应超时 10 秒，`REPRE_GUARD_EVIDENCE_TIMEOUT_SECONDS` 可配置为有限的 `(0,60]` 秒。
超时或请求取消后仍等工作线程实际结束才释放容量，其间返回 `failed/busy`。
关闭/加载失败返回 `failed/model_unavailable`、SHA 为 null；请求失败只影响 Evidence。
这是并发占位隔离，不是进程 CPU/RSS 或卡死线程的硬隔离；已通过本机主检测共存预算，目标部署未验收。

所有字段必须存在；无值用 `null`，所有层级拒绝额外字段。示例中的 SHA 来自当前已验收 artifact：

```json
{
  "schemaVersion": 1,
  "status": "routed",
  "routerArtifactSha256": "9a1a5be8f0d7599e682d30c7f50e3deb5f747b59ef720e288f6342e7c944f896",
  "route": {
    "language": "en",
    "domain": "academic",
    "confidence": {"language": 0.98, "domain": 0.81}
  },
  "reason": null
}
```

| status | Router SHA | route | reason |
|---|---|---|---|
| `routed` | 必须匹配已加载 Bundle | 完整对象 | `null` |
| `unsupported` | 必须匹配已加载 Bundle | `null` | `unsupported_language` |
| `failed` | 可为 `null`；有值必须匹配 | `null` | `model_unavailable/model_failure/busy/timeout/language_undetermined` 之一 |

`schemaVersion` 必须是真正的整数 `1`；SHA 必须为 64 位小写 hex。
`language` 只接受 `ar/de/en/es/fr/pt/ru/zh`；`domain` 只接受 `academic/news/novel/seo/webtext/wiki`。
两个 confidence 分别是语言边缘分数与所选语言内的条件领域分数，必须为有限的 `[0,1]` 数值，
拒绝 bool/字符串，但接受 0 和极低分数；不能用它们重新引入 abstain 或宣称路由正确概率。
不传原文、主模型 score/threshold/label、generator、本地路径、长度档或 reference fallback；
后两者属于后端特征与 Reference 消费职责。

`validate_router_response(payload)` 对合法响应返回独立副本；不合法的响应统一返回：

```json
{"schemaVersion":1,"status":"failed","routerArtifactSha256":null,"route":null,"reason":"invalid_router_response"}
```

消费者未成功加载时同形返回 `reason=bundle_unavailable`。这两个原因只由后端生成，不接受检测端提交。
此校验只确认端点的结构与身份声明，不能证明输入受支持，也不会将失败改成成功路由。

### 本地特征提取

```python
result = engine.extract_features(original_text, router_response)
```

该同步入口接收用户原始整文和 D1 合同响应，内部复用 `validate_router_response`；
仅在 Bundle 已加载、响应为 `routed` 且输入为字符串时按需导入 `evidence_features`。
不截断、预先改写或缓存用户文本，不调用模型、网络或 Reference 比较。
空字符串按冻结算法产生缺失值和资格原因；非字符串返回 `failed / invalid_text`。

内部结果固定包含：

| 字段 | 内容 |
|---|---|
| `status` | `extracted/unsupported/failed` |
| `artifactVersion` | 已加载的 Bundle SHA；未加载为 `null` |
| `featureSchemaVersion` | 本地消费的特征合同版本 `1` |
| `route` | 已校验的路由副本；无合法路由为 `null` |
| `features` | 成功时完整 37 个 V1 scalar 字段，否则 `null` |
| `missingReasons` | 每个缺失 scalar 的原因；未提取为 `{}` |
| `patterns` | 三类描述性计数和原文 offsets；未提取为 `null` |
| `reason` | `extracted` 时为 `null`，其余为固定原因码 |

`extracted` 只表示特征计算完成，不是产品 Evidence ready、语言识别通过或可比较承诺。
`features` 保持研究端字段名、单位与资格规则；`length_band` 原样保留
`below_minimum/short/medium/long/above_long`，不能把越界值夹到可比较长度档。
`eligible_directional/eligibility_reason` 也原样保留，后续比较仍须同时检查长度档和 Reference。
37 个 scalar 覆盖 22 个比较指标；这个提取入口不生成 percentile、quality、relation 或 AI/Human 判断。
Reference 比较由下方 `analyze` 入口完成。

允许缺失的 NaN 转为 JSON `null`，并与 `missingReasons` 严格一一对应：
非中文的 `char_mattr_zh/repeat_char_ngram_coverage_zh` 为 `not_applicable_for_language`，
其余允许缺失项为 `insufficient_observations`。Infinity、不允许缺失的 NaN、字段或类型不匹配均失败，
不把无效数值伪装成普通缺失。未知语言或语言资源缺失不能回退到其他语言。

`patterns` 只含 `descriptive_top_tokens/repeated_phrases/sentence_start_templates`，
每项仅 `count` 和 `offsets`；不含词语、片段、原文或主模型结果。
偏移为原文的 0-based Unicode code-point 半开区间 `[start,end)`，包括原文 emoji、CRLF 和 combining marks；
前端使用 JavaScript UTF-16 索引时须转换，不能直接套用。各组最多 20 个偏移；完整计数不截断，
高频词按语言最多 10 项（中文 20 项），重复短语和句首模板各最多 10 项。

加载失败、无效路由及合法 `unsupported/failed` 响应均不执行特征提取。
加载失败保留实例原因；Router 失败保留校验后的固定原因；特征依赖缺失、schema 不兼容、
计算或资源错误统一为 `feature_extraction_failed`。失败不返回半成品，不泄漏底层异常或用户文本，
也不改变 Bundle 的加载状态；后续请求可以独立计算。

提取器迁自研究仓库 `074fe307108d3ba3e3826062be836800cbd61ec3` 的 `src/features.py`，
既有算法和内嵌资源不变，只增加无 Arrow 依赖的 JSON 规范化；八语言 synthetic golden 原样迁入测试。
依赖声明为 `numpy>=2.2,<2.3`、`jieba==0.42.1`；本地验证环境为 NumPy `2.2.5` / Jieba `0.42.1`，
本批未安装依赖。Jieba 字典初始化与计算成本、真实部署兼容性和资源预算仍需后续验收。

### 本地 Reference 比较

```python
result = engine.analyze(original_text, router_response, main_label="AI")
```

入口复用一次 `extract_features`，接收原始整文、D1 合同响应和主检测已有标签。
`main_label` 只接受大小写不敏感的 `AI/Human`，非法值返回 `failed / invalid_main_label` 且不提取。
它只用于逐项差异提示；入口不接收 score/threshold，不计算新标签，也不改变主检测结果。

先同时要求 `eligible_directional=true` 和 `length_band=short/medium/long`；
即使超长文本的原资格字段为 true，也不能比较。资格不足时保留观察值、描述性 patterns 和原因。
Runtime 另按 NFKC/空白规范化后、占位符替换前的文本，合并 URL、DOI、引用、数字和参考文献段落的
排除区间；区间并集长度除以该文本长度，严格大于 40% 时返回 `insufficient / excluded_content_over_40pct`。
恰好 40% 不触发此门。该判断不使用替换后的长度差，不改变冻结提取器的 37 字段或 22 项观察值；
内部 `excluded_fraction/eligible_directional` 保留研究 V1 语义，不能单独作为 Runtime 比较许可。
这次修复不重建历史 Reference/Bundle，也不代表已确认历史研究样本受影响的范围。
Reference 必须存在合法 exact key，再按 `exact → language_length → language` 选择第一个
`source_group_count>=10` 的完整 cell；不跨语言，选定后不为缺失指标另找参考组。

#### 可选中文短文参考扩展

只有加载经过校验的 `short_text_reference.json` 且本次语言为中文、有效汉字数在 `[200,600)` 时，
使用短文比较策略；旧两成员 Bundle、非中文、600 汉字以上及其原 V1 结果仍按上述冻结规则执行。
短文的公开 `route.lengthBucket` 为 `brief_200_399` 或 `brief_400_599`；
内部冻结提取器的 `length_band/eligible_directional` 和全部 37 字段不变。
低于 200 汉字仍不比较，短文参考缺失时不回退到另一短文长度桶或 V1 的 600+ 样本。

短文不再用全局 10 句要求挡住所有指标，改为下列逐项观察要求；不满足时保留冻结观察值，
该项比较字段为 null，原因 `insufficient_observations`：

| 指标 | 最少观察 |
|---|---|
| `sentence_start_repeat/sentence_length_iqr/sentence_length_cv/sentence_adjacent_change_median` | 2 句 |
| `paragraph_length_iqr/paragraph_length_cv/paragraph_adjacent_jaccard/intro_conclusion_jaccard` | 2 段 |
| `paragraph_nonadjacent_jaccard_q90` | 3 段 |
| 其他指标 | 原观察值有限且非 null |

短文仍用规范化、占位符替换前的原文排除区间并集计算 `runtime_excluded_fraction`，
严格 `>0.4` 时整篇不比较；不再叠加冻结旧 `excluded_fraction` 的长度差门。
这是短文生产和消费共同采用的排除规则，未更改 V1 长文算法、主模型或历史快照。

新增成员有独立 `short_text_reference_schema_version=1`，保留 `feature_schema_version=1`。
启动时严格检查所有字段、类型、去重、14 个合法中文 cell（6 领域 exact + 1 language_length，各 2 桶）、
每 cell 的 22 个指标、方法元数据、样本数、验证覆盖率及 101 个有限非降序分位点。
`source.base_manifest_sha256/base_reference_sha256` 必须匹配同一 ZIP 中两个原成员的字节摘要；
`base_bundle_sha256/feature_sha256/config_sha256/pair_cache_sha256/runtime_features_sha256`
仅为格式严格的来源摘要，不在消费时读取其路径或重做语料审计。整 ZIP 仍由外部 SHA 固定，
原 manifest/reference 字节不改，任一加载校验错误只使 Evidence 降级。

短文参考先按 source-group 的固定 SHA-256 内部留出划分 fit/validation：
`sha256('short-text-reference-v1:' + source_group_id)` 前 8 字节按大端转整数，模 5 为 0 则 validation，
其余为 fit；同组不能跨集合。原 `analysis_split` 只用于来源审计，不修改原研究拆分；
该内部留出不表示外部验证或 Router 认证。每个指标以共同有效的 Human/AI 配对先按 source-group 取中位数，
至少 100 个 fit 组、50 个 validation 组；两侧 fit Q05–Q95 在 validation 的覆盖率均至少 0.8 才发布。
公开 `sampleCount` 为实际 fit 组数，JSON 中 `test_sample_count/*_test_coverage` 的字段名保留，
其集合由 `method.validation_split=validation` 明确指定。未通过样本门或覆盖率验收的指标不发布分位点，
运行时保留观察值和样本数，比较字段为 null；无有效参考样本为 `no_valid_source_groups`，
样本量未达到验收门槛为 `reference_metrics_unavailable`，仅任一侧覆盖率低于 0.8 时为
`reference_validation_failed`。quality 统一保留 `reference_metrics_unavailable`，
仅实际覆盖率验收失败时额外加入 `reference_validation_failed`，避免把缺样本误报为验证失败。

参考组选择只沿当前桶 `exact → language_length → unavailable`，cell 满足 100/50 组才能被选用；
选定后单个未通过验收的指标不另行池化。`quality.coverage` 分母仍为 22，
`ready/partial/insufficient` 与可比项数量严格一致，不生成新的 AI 概率、投票或主结果。

顶层结果字段如下：

| 字段 | 内容 |
|---|---|
| `status` | `ready/partial/insufficient/unsupported/failed` |
| `artifactVersion/featureSchemaVersion` | 已加载 Bundle SHA 或 `null` / 整数 `1` |
| `route` | 校验后的路由加原始 `lengthBucket` 与 `fallbackLevel`；未提取为 `null` |
| `quality` | `level/coverage/reasons`；可比较项数固定除以 **22** |
| `signals` | 特征提取成功时固定 22 项，缺项不删除；否则 `[]` |
| `patterns` | 提取入口的三类描述性计数和原文 offsets；未提取为 `null` |
| `corpusExpressions` | 可选的中文表达词库命中快照 |

22/22 为 `ready`，1–21/22 为 `partial`，0/22 或资格/参考组不可用为 `insufficient`；
这三个状态下 `quality.level=status`，其余状态的 level 为 `unavailable`、coverage 为 0。
备用组在 `fallbackLevel` 和 `reference_fallback_language_length/reference_fallback_language` 原因中披露，
不额外扣覆盖率或质量等级。当前冻结 Bundle 在全部 144 条支持路由上最多可比 19 项，
三个段落衔接指标没有参考数据；完整观察值也只能得到 `19/22`、`partial`，不能改写为 `19/19`。
覆盖率只表示数据完整程度，不表示判断正确率或上线资格。

每个 signal 的字段如下（仅 `referenceExtent` 为可选新增字段，其余保持原合同）：

| 字段 | 内容 |
|---|---|
| `dimension/metric` | 四维分类与冻结指标名 |
| `observed` | 原单位观察值；允许缺失为 `null` |
| `humanPercentile/aiPercentile` | 两侧 0–100 近似百分位；不可比为 `null` |
| `referenceRanges` | `{human:[Q05,Q95],ai:[Q05,Q95]}`；不可比为 `null` |
| `referenceExtent` | 可选 `[minimum,maximum]`，同一 artifactVersion、语言、指标的全部可用参考统计经验极值；新可比项提供，旧快照缺失时省略，不新增 `null` |
| `relation` | `{human:below/within/above,ai:below/within/above}`；不可比为 `null` |
| `notice` | `reference_mismatch/outside_both/null`，规则见下 |
| `sampleCount` | 选定 cell 中该指标的配对共同有效 source-group 数；保留实际 `0` 或 `1–9`，无 cell 为 `null` |
| `offsets` | 只对重复短语和句首重复指标映射对应 patterns 的原文区间；其余为 `[]` |
| `reasons` | 无法比较的具体原因，可同时包含观察值缺失与参考数据缺失；可比为 `[]` |

`referenceExtent` 在启动完成 Bundle 校验后聚合一次，按 `(language, metric)` 缓存。
遍历同一 ZIP 的 V1 Reference 与可选中文短文 Reference 中 cell 和 metric 均为 `ready` 的分组，
取两侧已有 101 分位点的 Q0 最小值与 Q100 最大值；跨领域、长度档和 exact/pooled 分组，
但不跨语言、不跨指标、不借用其他 Bundle。失败或未达样本门槛的统计不参与。
该字段描述已可用组级参考值的整体经验范围，不是当前 Q05–Q95 包络、理论取值界限或全部原始语料范围。
请求仅复制已缓存的两个端点，不随本次 observed 或选中的参考分组伸缩，不重算研究产物。
旧双成员 Bundle 同样支持该聚合；三成员 Bundle 会把已通过验证的中文短文统计并入中文标尺，
但不会改变短文/长文原有的比较分组选择、Q05/Q95、percentile、relation、22 项顺序或 coverage。

有此字段时必须为两个有限数字且下界不大于上界，允许相同端点；若 `referenceRanges` 存在，
两侧常见区间都必须完整包含于该 extent。非法 extent 按既有快照校验规则省略整个 Evidence，主结果保留。
历史缺字段合法，首次响应、历史列表/详情与幂等回放保持已存快照字段集合；不从当前 Bundle 回填，
不重写快照或参考版本。同语言整体标尺不表示新的分类阈值或准确率承诺。

近似百分位只使用已验证的 101 个 `inverted_cdf` 分位点 q：
`clamp((bisect_left(q,x)+bisect_right(q,x)-1)/2,0,100)`。
例如常量分布中等于常量为 50、低于为 0、高于为 100；重复值取分位点秩中点。
这不是精确 ECDF、插值、AI 来源概率或 Router confidence。

逐项展示规则使用两侧 **Q05–Q95 闭区间的值边界**：低于为 `below`、高于为 `above`，含端点为 `within`。
不能用近似百分位是否处于 5–95 代替值比较；并列值可能跨越分位边界，常量区间也有效。
仅当主标签对应的一侧在区间外、另一侧在区间内，才提示 `reference_mismatch`；
两侧都在区间外为 `outside_both`，其余为 `null`。这些是用户批准的 Runtime 描述性展示规则，
不是已验证的来源方向、置信区间或分类器；不得汇总投票、生成方向分数或覆盖主标签。
Bundle 冻结的 `descriptive_percentiles_only_no_direction_or_product_relation` 保持原值，
不能把本次展示规则倒写为研究验证结论。内容词 offsets 仍只作描述，不归因于 AI/Human。

提取前失败沿用既有固定原因；比较期间任何异常只返回 `failed / comparison_failed`，
清除当次 route/signals/patterns，不发布部分比较或异常内容，且不污染已加载实例及后续请求。
单项数据缺失会保留该项及原因；整体 quality 另以 `missing_observations/reference_metrics_unavailable` 披露，
资格通过并选定参考组后仍没有可比项时增加 `no_comparable_metrics`，无参考组为 `reference_cell_unavailable`。
资格失败沿用提取器原因，长度越界另有 `length_out_of_range`。以上都只影响 Evidence。

### 六领域中文表达词库

正式检测完成后，后端复用当次已校验的 `evidence.route`。中文按 `academic`、`news`、`novel`、`seo`、`webtext`、`wiki` 中的路由领域查表，长度预检跳过词库匹配。词库匹配只用本地固定分词，无额外模型请求。有合法中文路由时，`evidence.status=insufficient` 也可附带表达。无合法中文路由的结果省略该字段。

后端启动并加载有效 Bundle 后，校验并初始化随包词库和固定 Jieba 0.42.1 字典。每次检测逐 token 查表，从左到右选最长表达，同一表达去重后按领域词库排名返回。词库和来源摘要见[运行清单](../backend/app/assets/corpus_expressions/manifest.json)。

下面是父级路由为 `zh/news`、原文为“不仅仅是。值得关注的是。”时的坐标示意。示意文本仅说明偏移，正式检测仍需达到入口长度门槛。

```json
{
  "status": "matched",
  "lexiconVersion": "1.0.0",
  "lexiconSha256": "ea2793dd9b6bbc045194ccd8db8ab018006519dd961629cc879cd0a9cfe80ced",
  "expressions": ["不仅仅是", "值得关注的是"],
  "matches": [
    {"expression": "不仅仅是", "offsets": [{"start": 0, "end": 4}]},
    {"expression": "值得关注的是", "offsets": [{"start": 5, "end": 11}]}
  ]
}
```

`evidence.corpusExpressions` 包含必填的 `status`、`lexiconVersion`、`lexiconSha256`、`expressions` 和可选的 `matches`。`matched` 表示匹配完成且有去重的表达，`no_match` 表示匹配完成但没有命中，`unavailable` 表示词库加载、匹配或匹配预算不可用。后两态的 `expressions` 为 `[]`。已确认词库身份时返回版本和 64 位小写 SHA-256，身份未确认时两项均为 `null`，仅适用于 `unavailable`。

`matches` 仅可在 `matched` 时提供，并按 `expressions` 原顺序逐项对应。每个表达至少有一处坐标，`offsets` 按 `(start, end)` 升序去重，端点是原始提交全文的 0-based Unicode 码点索引，区间为 `[start, end)`，两端均为整数且 `0 ≤ start < end`。emoji 等补充面字符计一个码点，CRLF 计两个码点。旧快照、无法建立可靠坐标或 `matches` 校验失败时省略此字段，并保留有效的词表和其余 Evidence。

词库加载失败、运行异常或比较完成后匹配超时只影响表达字段。父级 Evidence 比较本身超时仍返回 `failed/timeout`。旧快照可缺少整个 `corpusExpressions`。若已存词表字段非法，读出时省略 `corpusExpressions`，保留其余有效 Evidence。

首次响应、历史和幂等回放读取同一份已保存的表达及坐标。前端详情和 PDF 只展示落在疑似 AI 正文段内的命中。PDF 还要求 `includeEvidence=true`，并独立决定是否展示参考图表。

- 摘要为 `AI=0%` 或 `Human=100%` 时，省略整块表达。
- 按 CRLF、CR 或 LF 分割保存的原文，跳过纯空白行，非空行保留首尾空白及原始端点。`startParagraph` 和 `endParagraph` 按非空行从 1 编号，包含两端。各段必须按顺序完整覆盖非空行，且互不重叠。某段的 `raw`（缺失时用 `text`）同样分行并跳过纯空白行后，必须逐行等于所指原文。一段可包含多个原始非空行。
- 每处坐标必须在原文范围内，且截取原文后经 NFKC 规范化的字面值必须等于 `expression`。只保留完整落入单个 `type="ai"` 正文段的命中。同一表达若在 AI 段和其他段都有命中，只使用 AI 段坐标。
- 旧快照缺坐标、任一坐标或段映射无法验证、没有合格命中时，省略整块表达。显示时标题为“疑似 AI 片段中的常见表达”，附“仅作为用词参考，不参与检测评分”。

前端和 PDF 的边界用例使用同一份[表达段落样例](../contract/fixtures/corpus-expression-visibility.json)。

词库固定抽查中，人类与 AI 文本各 60 篇，两个组都是 60/60 命中。命中仅作描述性用词参考，主分数、配额、22 项指标、覆盖率和特征版本不随表达变化。词库保留 `production_eligible=false` 和原用途限制，本次仅用于本地集成与测试。

### 按需读取段落写作观察

`POST /api/v1/detections/{detectionId}/paragraphs/{paragraphId}/evidence` 从本次检测保存的原文计算选中显示段的观察。请求没有正文，也无需 `Idempotency-Key`。会员使用 Bearer 或 `aid_access_token`，游客使用活动会话的 Bearer。接口仅查当前身份的记录，检测不存在或不归该身份所有时均返回 `404 HISTORY_NOT_FOUND`。API key 不支持此入口。

`detectionId` 是本次不可变检测文本快照的标识。`paragraphId` 取自同次检测的 `result.sentences[].id`。服务端按已存原文和非空行序号核对显示段，保留原文中的行首尾空白。重复文字按各自的编号和位置定位。检测生成的旧记录只要仍逐行对应、段标识与原文一致，也可读取正文段的观察。标题、署名等元信息、旧版合并段或无法核对的段返回 `unavailable / source_unavailable`。

- `sourceRange` 是保存原文中的段落区间。`basis.offsets` 是相对该段起点的区间。两者均为从 0 开始的 Unicode 码点半开区间 `[start,end)`。高亮时先加 `sourceRange.start` 换算成全文码点，再在界面切片时转成 UTF-16 索引。
- `route` 只取同次保存的可信全文语言和领域，标为 `source: document`。当前段的长度和观察从段内重新计算。缺少可信路由时返回 `unavailable / route_unavailable`，可以附带已保存的路由失败原因。
- `observations` 包含有效句长中位数和重复短语观察。句长使用整段依据，以有效汉字或词计量。每组重复短语报告完整出现次数和有限的原文位置。有合规统计窗口且未发现重复时，返回一次 `value: 0` 和空位置。无合规窗口或单项提取失败时，用 `null` 和该项的原因说明。
- 中文段落句长会在原文上补认明确的半角句末。数字之间的点、缩写以及难以和书目或标识符区分的点按原规则处理。该观察沿用有效汉字计数，比较需要与分句口径匹配的段落参考。
- 首版暂无适用的段落参考，已计算的结果带 `no_applicable_reference`。每项 `reference`、`direction` 和 `mainResultRelation` 均为 `null`，`comparisonRuleVersion` 同样为 `null`。有效方向须由适用的比较规则支持。同向或反向由有效方向和已有段落标签另行计算。

`complete` 表示两类观察都可用，`partial` 表示仅一类可用。`unavailable` 用于无法定位、无可信路由，或两项均因观察不足而无值。`failed` 用于任务繁忙、超时，或提取异常且两项均无值。单项缺失或失败时保留其他可用观察。段落计算每进程有一个独立槽位，超时或请求取消后，槽位仍占用到计算实际退出。段落接口只回传观察，历史记录与 PDF 继续读取各自已有的全文 Evidence 快照。点击解释不重新切块、评分、调用 Router 或扣减检测配额，也不写入历史。

### 验证

在仓库根目录、使用现有开发环境执行；普通测试使用合成 Bundle，不依赖研究仓库：

```powershell
python -B -m pytest -q -p no:cacheprovider backend/tests/test_paragraph_evidence.py backend/tests/test_evidence_http.py backend/tests/test_evidence_modes.py backend/tests/test_detection_idempotency.py backend/tests/test_evidence_engine.py backend/tests/test_evidence_features.py backend/tests/test_config.py
```

真实产物 smoke 显式设置 `EVIDENCE_TEST_BUNDLE_PATH` 为已验收 Bundle 的绝对路径再运行同一命令；
该测试只读加载，并锁定当前 Bundle SHA。未配置时只跳过此 smoke，不下载、复制或重建任何研究产物。
测试覆盖单项缺失、N=9/10 与 cell-atomic fallback、并列/常量/端点、固定分母、逐项差异及失败隔离；
真实 Bundle smoke 还执行原文特征提取与 19/22 本地比较，不加载 Router 模型。
短文扩展回归为 `backend/tests/test_short_text_reference.py`，覆盖长度边界、逐指标观察要求、
验收失败、排除比率、旧 Bundle 兼容及严格成员校验；设置 `EVIDENCE_SHORT_TEST_BUNDLE`
为新短文 Bundle 的绝对路径可运行固定 SHA 的真实产物 smoke，同样不调用 Router 或主模型。
`language_undetermined` 已覆盖合法/非法状态组合及无特征依赖时的失败透传，schema 仍为 v1。
现有合同测试读取静态 OpenAPI，确认 `EvidenceSignal.notice` 的 nullable 枚举包含 `null` 和两个合法提示值。
数据库回滚/提交后断线恢复使用独立文件 SQLite；既有 PostgreSQL opt-in 测试仍需其专用环境，不把 SQLite 结果表述为 PostgreSQL 或部署验收。

完整真实模型验收单独运行 `backend/tests/test_evidence_runtime_real.py`，普通全量测试默认跳过；复用 RepreGuard 的
`smoke_evidence_runtime.py --worker`，加载现有真实模型、关闭单元测试 tokenizer 替身，经实际注册/登录/检测 API 和独立 SQLite 完成全链。
临时回环服务只在本次测试存活，不访问已有业务数据库；不会下载、安装或修改持久配置。使用已有本地 NVIDIA 模型环境，显式提供以下进程环境变量：

| 环境变量 | 输入 |
|---|---|
| `RUN_EVIDENCE_REAL_RUNTIME` | `1` |
| `EVIDENCE_REAL_REPREGUARD_ROOT` | 现有 RepreGuard 仓库绝对路径 |
| `EVIDENCE_REAL_ROUTER_MODEL_PATH` | 已验收 production-final/model 目录绝对路径 |
| `EVIDENCE_REAL_MAIN_MODEL_PATH` | 现有 DetectRL-X 主模型本地目录绝对路径 |
| `EVIDENCE_REAL_LID_SITE` | 现有 py3langid 0.4.0 隔离 site 目录绝对路径 |
| `EVIDENCE_TEST_BUNDLE_PATH` | 已验收 Bundle 绝对路径 |
| `EVIDENCE_REAL_REPORT_PATH` | 现有输出目录下尚不存在的 `.json` 报告绝对路径；保存结果、版本和摘要，不存原文或密钥 |

```powershell
python -B -m pytest -q --tb=short -p no:cacheprovider backend/tests/test_evidence_runtime_real.py
```

执行后恢复这些进程环境变量；若执行账户无权访问默认 pytest 临时目录，使用工作区内确认不存在的新目录作为 `--basetemp`，不要复用已有目录。
旧模式的 2026-09-07 本机验收报告为 `scripts/loadtest/results/evidence-runtime-20260907-ev404-02.json`（本地忽略产物）。
三种 mode 共 7 次检测；EN/ZH 为 partial、意大利语为 unsupported；四次整文 Router 调用、三次 XLM-R forward，
首次响应/已存快照/历史/回放一致，读取不再调用模型或扣费，主 score/rawScore 差为 0、阈值/标签不变。
首轮中文样本低于冻结的 600 汉字门，正确返回 insufficient，与脚本 partial 预期不符；仅扩充固定样本后重跑，原失败报告保留，不修改资格规则。
验收是小样本业务正确性检查，不作 P95 性能结论；启动约 19.31 秒，首个主请求有约 11.48 秒冷启动，启用模式四次总请求约 0.078–0.657 秒。
资源保留门未触发，服务正常退出、活动计数归零。部署问题按用户决定暂不处理。


## 游客历史恢复（2026-09-12，本地修复）

- `GET /api/v1/guest/history` 接受 `page`、`per_page`、`sort`、`order`、`q`、`pinned`，返回 `items/total/page/perPage/totalPages`。每条记录与会员历史相同，游客的 `userId` 为 `null`。记录包含服务器保存的原文、HTML、分析和有效的 Evidence 快照。
- `GET/PATCH/DELETE /api/v1/guest/history/{id}` 分别读取、修改标题/置顶、删除；`POST /api/v1/guest/history/batch-delete` 接受 `{ids}`；`DELETE /api/v1/guest/history` 清空当前游客历史。没有游客历史创建或隐式认领接口。
- 必须显式提交活动游客 Bearer，仅访问该会话尚未认领的记录。用户令牌、API key、仅 Cookie、失效/已放弃/已认领游客会话不能访问。会员 `/api/v1/history` 保留原有会员鉴权。
- 写操作重新验证并锁定游客会话行，直到提交结束；与认领/放弃互斥。批删保持一个事务。历史管理不修改额度账本，不重算检测或 Evidence。
- 客户端以真实检测 ID 恢复同一会话历史；正文、HTML、分析与 Evidence 不写入浏览器 Web Storage。跨身份响应必须丢弃。会话失效后不会根据 IP 或任意客户端 SID 找回原文。
