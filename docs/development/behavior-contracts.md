# 行为契约与设计依据

[文档目录](../README.md) · [后端开发与验证](README.md)

这里记录跨模块协作时容易误判的行为。修改契约时，说明适用范围、需要避免的错误和可以复现边界条件的测试。

- [平台账号与租户隔离](#平台账号与租户隔离)
- [API Key 与模型授权](#api-key-与模型授权)
- [钱包、预算与配额](#钱包预算与配额)
- [推理转发与计量](#推理转发与计量)
- [部署与节点生命周期](#部署与节点生命周期)

## 平台账号与租户隔离

### 判断平台账号时，哪个 ID 固定为 0？

`PLATFORM_TENANT_ID = 0` 指平台租户的主键 `Tenant.id`。平台账号的 `User.tenant_id` 为 `0`，用户主键 `User.id` 由[数据库自增](../../llmpod/db/base.py)。初始化管理员也遵循这一规则。平台租户承载平台用户和角色，[租户管理接口](../../llmpod/apps/webserver/routes/admin/tenants.py)禁止禁用或删除它。

| 要判断的问题 | 判断依据 |
| --- | --- |
| 账号归哪个租户管理 | `User.tenant_id`。平台用户管理接口限定为 `PLATFORM_TENANT_ID` |
| 登录后能进入哪个访问域 | `_determine_access_domain` 检查所持角色。任一角色的 `Role.tenant_id == PLATFORM_TENANT_ID` 时进入平台域 |
| 是否拥有平台超管权限 | 同一个角色须同时属于平台租户且 `code` 命中 `SUPER_ADMIN_ROLE_CODES`，当前为 `super_admin` |
| 能否执行具体操作 | 先检查路由访问域，再由 `require_permission` 校验操作权限。平台超管可跳过操作权限检查 |

例如，平台 `operator` 与 `super_admin` 都能进入平台域，只有后者使会话的 `is_superuser` 为真。租户的 `tenant_admin` 角色本身不授予平台超管权限。不要用用户主键、用户名或单独的 `User.tenant_id == 0` 授予平台权限。

依据见[平台常量](../../llmpod/config/constants.py)、[初始化脚本](../../scripts/init_db.py)、[登录判定](../../llmpod/apps/webserver/services/auth/auth_service.py)和[路由鉴权](../../llmpod/apps/webserver/auth/deps.py)。回归见[角色与访问域](../../tests/unit/test_auth_service.py)和[平台用户及租户保护](../../tests/integration/test_admin_user_tenant_routes.py)。

### 为什么租户 0 不能读取 NULL 行？

`0` 表示数据归属平台租户，`NULL` 表示该行没有租户归属，例如平台直发 Key。两者只在特定平台列表中合并展示。访问域取自角色，数据归属取自会话租户，不能用其中一个推断另一个。

| 查询入口 | 数据范围 |
| --- | --- |
| 租户端读取或修改租户数据 | 用 `Depends(current_tenant_id)` 取得会话租户并精确匹配。即便取得 `0`，也只匹配 `tenant_id = 0` |
| 平台端的 API Key、审计日志、调用日志列表，未传租户或传 `0` | 显式启用平台范围，匹配 `tenant_id IS NULL OR tenant_id = 0` |
| 上述平台列表传入具体租户 ID | 精确匹配指定租户 |

租户端查询单个 Key 时同时匹配 Key ID 和租户 ID，跨租户与不存在均返回 404。不要用 `if tenant_id` 判断是否添加过滤条件，否则 `0` 会使过滤失效。调用 `list_api_keys` 时漏传具体租户且未开启平台范围，也可能查出全部租户的数据。

依据见[平台范围谓词](../../llmpod/services/tenant_scope.py)和[租户 Key 路由](../../llmpod/apps/webserver/routes/tenant/api_keys.py)。回归见[平台筛选](../../tests/unit/test_api_key_service_list.py)和[租户查询与越权访问](../../tests/integration/test_tenant_data_routes.py)。

### 为什么 Redis 里的登录令牌尚未过期，仍需重新登录？

会话保存登录时的角色和权限信息。用户被停用、删除或权限发生变化后，等待令牌自然过期会让旧权限继续生效。`get_current_user` 还会查数据库，核对账号状态以及 `User.auth_version` 与 `session_ver`。需要吊销旧会话时，版本递增与密码或角色变更在同一事务提交。

依据见[会话版本更新](../../llmpod/apps/webserver/services/auth/session_version_service.py)和[会话失效测试](../../tests/unit/test_session_version.py)。

## API Key 与模型授权

### 平台直发 Key 能访问哪些模型？

[平台签发接口](../../llmpod/apps/webserver/routes/admin/api_keys.py)省略 `tenant_id` 或传 `null` 时签发平台直发 Key，指定租户时只接受正整数。列表查询中 `0` 的特殊含义不适用于签发。网关用 `ctx.tenant_id is None` 识别直发 Key。

所有 Key 都受 `allowed_models` 和模型发布状态约束。空列表表示 Key 自身不限制模型，仍须检查发布状态。租户 Key 还要检查租户状态和模型封禁。已加载租户的封禁变化在下一次成功刷新快照后生效。快照尚未收录的租户需要回源查询，不能把资料缺失当成允许访问。

依据见[网关授权](../../llmpod/apps/proxyserver/authz.py)和[快照刷新与租户封禁测试](../../tests/integration/test_proxy_authz.py)。

### 更新字段时，省略、null 和空数组有什么区别？

更新 Key 的 `budget_limit`、`expires_at` 等可空字段时，`tri_state` 通过 `model_fields_set` 区分三种意图。省略字段保留原值，显式 `null` 清除限制，提供具体值则覆盖。预算为 `0` 仍然有上限。将缺省值统一转成 `None` 可能使一次改名意外清除预算。

`allowed_models` 是非空列，清空名单要传 `[]`，含义是解除 Key 自身的模型限制。不能把它解释成拒绝所有模型。

依据见 [tri_state 与 update_api_key](../../llmpod/services/api_key_service.py)和[字段更新测试](../../tests/integration/test_api_key_service.py)。

## 钱包、预算与配额

### 为什么跳过钱包仍可能超出预算？

钱包限制租户整体可用余额，`budget_limit` 限制单把 Key 的消费。两者分别判断。并发请求要先占用预算，避免多个请求同时花掉同一笔余额。

| 付费请求 | Key 预算与消费 | 租户钱包 |
| --- | --- | --- |
| 平台直发 Key | 配置上限时检查并冻结预算，无上限仍累计实际消费 | 不冻结、不扣款，不生成钱包流水或 `balance_hold` 明细 |
| 租户 Key | 按 Key 预算规则处理 | 预扣时冻结，结算时按实际费用扣款并释放冻结 |

设置预算上限时不能低于 `budget_spent + budget_frozen`。例如已消费 8 元、在途冻结 2 元，不能把上限改为 9 元。清除上限不清零已消费金额。管理 API 用十进制字符串传递金额，避免经 JavaScript `Number` 中转丢失精度。

依据见[计费服务](../../llmpod/apps/proxyserver/billing.py)、[金额展示](../../frontend/packages/hooks/src/tools/decimal.ts)、[预算更新测试](../../tests/integration/test_api_key_service.py)和 [PostgreSQL 并发计费测试](../../tests/io/test_billing_postgres.py)。

### 哪些路径可以释放冻结？

| 场景 | 处理与原因 |
| --- | --- |
| 已返回流式响应，生成器尚在工作 | `mark_streaming()` 将结算交给生成器，外层 `release()` 不得抢先解冻 |
| 响应被丢弃，生成器从未执行 | 生成器的清理逻辑也不会执行，由 `HeldReservation.close()` 兜底释放未消费的预扣 |
| 已交付内容，结算失败或提交结果不明 | 请求清理路径保留冻结待核对。立即解冻可能漏收，盲目重放扣款可能重复收费 |
| 已完成结算或释放 | 同一笔预扣不能再次调账。租户侧通过原子认领 `frozen` 明细处理结算与释放竞争 |

进程恢复另有规则。启动时发现未结的 `balance_hold` 或钱包冻结，`reset_frozen_state` 会保留现场。没有这些记录时，启动逻辑可清掉残留的 Key 预算冻结。平台直发 Key 没有钱包明细，定时回收器无法逐笔处理它的冻结。

[回收器](../../llmpod/apps/proxyserver/hold_reaper.py)只处理过期且超过宽限期的冻结明细，跳过本进程仍在处理的请求。预扣额不能代表实际费用，因此回收时释放预扣，避免余额永久锁死。这里依赖网关单进程运行，在途请求集合没有跨进程共享。

回归见[请求结算](../../tests/unit/test_billing.py)、[启动恢复](../../tests/integration/test_frozen_reset.py)和[过期冻结回收](../../tests/unit/test_hold_reaper.py)。

### 重置 Key 配额后为什么还要保存历史基线？

重置消费和用量保留调用日志。若只清 Redis，下一次从日志重建计数器时，历史用量会重新计入。`reset_budget` 按模型保存 `quota_baselines`，重建 Key 总量和 Key × 模型用量时扣除基线。单把 Key 的重置不清除跨 Key 的模型全局计数，也不重置 RPM、TPM 短时窗口。

依据见[重置逻辑](../../llmpod/services/api_key_service.py)、[配额重建](../../llmpod/apps/proxyserver/limits.py)和[重建测试](../../tests/integration/test_quota_rebuild.py)。

## 推理转发与计量

### 端点失败后，为什么有备用端点也不能重试？

推理 POST 可能已在上游开始生成和计费。客户端没收到首帧，无法证明上游没有收到请求。[转发循环](../../llmpod/apps/proxyserver/inference_handler.py)分别判断本次请求能否重放和端点是否需要冷却。

| 观察到的结果 | 本次请求的处理 |
| --- | --- |
| 直连建连失败或建连超时，隧道明确拒绝接收请求 | 确认尚未提交，仍需检查换端开关、重试预算、会话亲和策略和可用候选 |
| 已收到 HTTP 响应、读写超时、隧道中断且提交状态未知 | 不重放。后续请求是否避开该端点由[健康判断](../../llmpod/apps/proxyserver/routing/health.py)决定 |

例如，隧道满载拒绝新流时可以考虑换端，无须据此判定引擎故障。隧道在发送后断开时，即使有健康备选也不能把同一请求再发一次。见[换端与计量测试](../../tests/unit/test_tunnel_failover.py)。

### HTTP 200 或收到首帧能否判定推理成功？

还要检查协议内的错误及结束信号。转发应保留上游扩展字段、错误事件和用量信息。OpenAI Chat 的结束信号有两种容易混淆的情况。

- 上游在输出内容后发送错误事件，即使后面还有 `[DONE]`，也要保留错误并停止。
- 只有内容增量就断流时，不能补造 `[DONE]` 掩盖截断。已经收到有效 `finish_reason`、只缺结束标记时，可以正常收尾，并保留尾部 `usage`。

这样既兼容不同引擎的结束方式，也避免把不完整的响应计为成功。见[协议错误与流结束测试](../../tests/unit/test_proxy_upstream_errors.py)。

### 关闭请求体快照会停止计量吗？

快照开关决定是否保存请求和响应原文。关闭开关或读取开关失败时，仍记录计量行，标记 `snapshot_disabled=true`，不写原文块。开启后，块存储失败也应继续写计量行。因此缺少正文引用不能作为请求未发生的依据。原文可能含调用方传入的敏感内容，不能假定快照已经脱敏。

依据见[调用日志写入](../../llmpod/apps/proxyserver/request_logger.py)和[快照开关测试](../../tests/integration/test_request_logger.py)。

## 部署与节点生命周期

### 清扫上传目录时如何判断合并仍在进行？

大文件追加写入时，目录的修改时间可能保持不变。清扫应检查分片和合并临时文件的修改时间，在 `upload_finalize_stale_seconds` 窗口内仍有写入时跳过该目录。上传会话的暂存路径必须是上传根目录下属于该会话的直接子目录，缺失或不匹配时拒绝合并和删除。见[上传服务测试](../../tests/unit/test_upload_service.py)。

### 为什么 attempt 很大仍能启动，模型下载失败又不会锁住新部署？

- **任务编号**。同一 `resource_key` 下，新增任务的 `attempt` 取现存历史最大值加一，保证编号唯一。容器任务用 `trailing_fail_count` 计算末尾连续失败数，成功或取消会打断失败链。例如前三次均成功、第四次失败，此时只连续失败了一次。
- **镜像拉取**。任务键包含部署、节点和镜像信息。一个部署耗尽拉取重试次数，不应阻止另一个部署使用相同镜像。
- **模型下载**。同一模型在同一节点共用物理目录，并发下载会互相覆盖。因此不同部署复用活动任务，但 `ModelStagingGate` 按本次准备过程、按节点统计观察到的失败。节点上次报告的 `present` 可能已过期，放行还需要本次复核任务成功。

依据见[任务键与计数](../../llmpod/apps/manager/deployment/task_ops.py)、[模型准备](../../llmpod/apps/manager/deployment/placement.py)。回归见[容器任务](../../tests/integration/test_task_ops.py)和[共享下载](../../tests/integration/test_placement.py)。

### 预检和实际调度如何避免重复分配资源？

相同配置和资源快照下，预检与提交应使用一致的资源计算规则。预检不锁定资源，提交时仍要核对最新占用。并发部署可能在两次请求之间占用设备，因此预检通过不保证提交一定成功。

心跳反映已观测到的用量，`ResourceLedger` 记录编排时已承诺的容量。容器尚未启动时，监控里看似空闲的卡可能已经分配给其他部署。恢复预留时还要核对 `DeploymentGpuAssignment` 和 `Instance.spec` 中的持久化记录。

对统一内存设备，GPU 显存与主机内存使用同一物理容量。正常预留和查询可用量时，两侧都要扣除同节点另一侧已占的份额。独显的显存和主机内存独立核算。否则同一块物理内存可能被 CPU 和 GPU 部署各分配一次。

依据见[资源账本](../../llmpod/apps/manager/deployment/resource_ledger.py)、[预检与创建一致性测试](../../tests/unit/test_deployment_inspect_create_contract.py)和[统一内存测试](../../tests/unit/test_unified_ledger_cross_form.py)。

### 为什么重启时不能直接套用最新引擎默认值？

新建部署的默认值只在适用的引擎、镜像和任务类型下生效，并尊重显式配置。重启或编辑旧部署时，未修改的参数应沿用原配置。否则一次管理端升级就可能改变启动命令、镜像或设备映射。

NVIDIA 部署指定了 `image` 或 `image_tag` 时，更新[镜像目录](../../llmpod/config/inference_images.json)应保留原镜像或版本。两项都留空表示自动选择，重启或扩容时会按目标设备和驱动重新匹配，可能选用新的默认镜像。更新默认版本时需同时验证旧版本仍可指定、低版本驱动仍能匹配兼容镜像。见[镜像选择测试](../../tests/unit/test_image_catalog.py)。

旧版 Docker 昇腾部署尤其需要区分容器使用的设备顺序和当前资源核算使用的芯片标识。保留原设备绑定，按核实后的芯片 UUID 记账。无法唯一匹配时拒绝猜测，避免在另一张卡上启动实例。

依据见[昇腾兼容处理](../../llmpod/apps/manager/deployment/ascend_compat.py)、[新建默认参数](../../tests/unit/test_sglang_deployment_defaults.py)、[旧镜像和命令](../../tests/unit/test_legacy_ascend_engine.py)及[设备绑定测试](../../tests/unit/test_legacy_ascend_binding.py)。

### 运行中编辑部署何时会中断推理？

打开编辑表单和预检都不停止实例。镜像名和启动参数优先取最近下发的实例快照，缺少快照时按实例规格组装。逐项编辑时提交增量，避免把自动选择的镜像和引擎默认值固定到部署中。手动更换镜像名会清除旧版 `image_tag`，预检按新镜像重新生成默认命令。旧昇腾部署保留原镜像。

`GET /edit` 和新建部署预检按引擎和模型类别返回同一份 `param_suggestions`。推荐值仅供补全，不写入已有配置，也不改变 `protected_flags` 的限制。

逐项编辑不能覆盖平台管理项。提交完整命令时以命令为准，不能同时提交逐项参数。命令保留 `{port}`，多机 vLLM 还需保留 `{headless}`，由平台按实例展开。不同实例没有统一模板时，留空可继续按实例生成。清空自定义命令会恢复自动生成。

运行中提交须明确传入 `restart_running=true`。预检模拟释放本部署的预留，保留其他部署的占用。保存时再次核对状态与版本，停止所有实例后按原设备重启，期间推理会中断。停止未确认时保留原配置，不下发新实例。见[编辑部署测试](../../tests/unit/test_deployment_edit.py)。

### 为什么启动命令的显存占比可以高于资源预留比例？

新建和编辑部署时，启动命令、参数预览和编辑表单保留用户指定的显存占比。完整命令优先于逐项参数。缺少显式值时，编辑表单的 `gpu_memory_utilization` 沿用实例预留占比或引擎默认值。只改镜像或环境变量时保留原实例的预留。

平台为框架和系统保留空间，独显最多预留总显存的 90%，统一内存设备最多预留 80%。例如显式设置 `--gpu-memory-utilization 0.98` 时，独显按 90% 预留，引擎仍收到 `0.98`，可能因可用显存不足而启动失败。

超出建议值仅作提示。新建预检通过 `warnings` 返回，编辑预检通过 `advisories` 返回，无需设置 `force`。编辑预检的 `warnings` 仍用于需要确认强制提交的问题。见[新建预检与调度测试](../../tests/unit/test_deployment_inspect_create_contract.py)和[编辑部署测试](../../tests/unit/test_deployment_edit.py)。

### 心跳缺少 GPU 清单时，能否把旧卡置为离线？

注册和心跳中省略 `gpus` 表示本轮没有取得采样，例如采集超时或采集器抛出异常。管理端保留上次清单，等待下一次采样。显式上报 `gpus: []` 表示本轮清单为空，仍按原规则同步设备移除。见[心跳与设备清单测试](../../tests/unit/test_bootstrap_heartbeat.py)。

### 控制连接断开后，数据隧道为什么仍能转发？

Node 到 Manager 的 `/ws/node` 承载控制消息，到 ProxyServer 的 `/ws/tunnel` 承载推理流量。两条连接独立，控制连接重连或 Redis 状态上报失败本身不应中断已有推理流。

[隧道状态判断](../../llmpod/apps/proxyserver/tunnel_state.py)依据运维状态决定是否接收新请求。维护或已排空时停止接收新流，给已有请求留出结束时间。节点注销、集群停用、归属不匹配或退出隧道模式时关闭数据连接。见[跨进程重连测试](../../tests/io/test_tunnel_processes.py)。

### Docker 节点升级没有回执时，为什么不能自动重发？

没有回执可能意味着节点已替换容器、升级失败并回滚。反复推送同一版本会使节点陷入升级循环。Manager 按节点和目标版本持久化升级记录，先提交再发送。只有明确在容器替换前失败，才允许冷却后自动重试。未确认或已回滚时阻止同目标自动重发，迟到的旧回执不能覆盖新尝试。

收到成功通知仍需由目标版本节点的注册和心跳确认。管理员手动重试不会自动解除既有的回滚保护。见[升级记录](../../llmpod/apps/manager/node_upgrade_service.py)和[重试与回滚测试](../../tests/unit/test_node_upgrade.py)。
