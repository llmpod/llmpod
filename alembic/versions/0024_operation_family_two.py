"""operation 值统一「家族.面」+ 端点协议收敛两族（数据迁移，单步直达）。

Revision ID: 0024_operation_family_two
Revises: 0023_responses_backfill
Create Date: 2026-12-07

一次迁移完成两级模型统一（两步数据动作按序执行，中间态不落库）：

1. **operation 值改名**：历史值无统一规约（chat.completions / responses /
   embeddings / rerank 点号混着 URL 路径分隔符、openai 家族省前缀）→ 统一
   「家族.面」恒两段（openai.chat 等；anthropic.* 本就是目标形态）。回填三张
   存 operation 值的表：request_log.operation（行级落账）、
   model_endpoint.operations（JSONB 数组元素替换）、metric_rollup.operation
   （指标 5 分钟桶维度，不回填则图表按 operation 分组新旧值裂行）。
2. **协议两族化**：ModelEndpoint.protocol 三值枚举（openai | anthropic |
   responses）混了两级语义——openai/anthropic 是族级标签、responses 是面级
   标签——收敛为两族，responses 行并入 openai 族行，承接面改由 operations
   数组承载（运行时候选过滤判据从「protocol 相等」改为
   「operation ∈ operations」，代码侧同提交改）：
   - 本地 responses 行并入同 (deployment_id, replica_id) 的 openai 行：
     operations 并入 openai.responses、同路由两行都有绑定的保留 openai 行
     绑定、仅 responses 行有绑定的改指 openai 行、删被并行；openai 行不存在
     （理论不该）则原地改族。绑定重指向保留原行（id 不变，逻辑外键不断链）。
   - 外部 responses 行：同 (api_base, served_model) 有 openai 行则并集
     operations 后删行，否则原地改族。
   - operations 全表重算：本地行存量值是引擎词表直抄（embedding 部署行也写
     [chat, embeddings, rerank]）无条件按族×path 重写（保留已并入的
     openai.responses 面）；外部行是运营声明非空保留、空值按族×path 兜底。
   - request_log.protocol：'responses' → 'openai'（面由 operation 区分）。
   - 列注释更新两族口径。唯一索引 (deployment, replica, protocol) 不变——
     族化后每副本每族至多一行，键依然成立。

刻意的映射快照与操作常量（不 import 运行时代码，防 revision 漂移）：与
llmpod/config/operations.py 同表同值。

幂等：新值已是目标形态，替换 no-op；重跑安全。downgrade 尽力可逆——先逆
两族化（含 openai.responses 面的 openai 行拆回独立 responses 行，绑定自
openai 行复制为保守近似；本地行 operations 的词表垃圾不还原），再逆值改名；
本地行 operations 与真实原始态的差额（垃圾词表）不可精确还原，属已知近似。
"""

from __future__ import annotations

from typing import Sequence, Union

from alembic import op
from sqlalchemy import String, text
from sqlalchemy.dialects.postgresql import JSONB

# revision identifiers, used by Alembic.
revision: str = "0024_operation_family_two"
down_revision: Union[str, None] = "0023_responses_backfill"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

# 历史 operation 值 → 新值（快照；权威来源 llmpod/config/operations.py 的
# OPERATION_RENAMES，anthropic.* 不在表内 = 本就是目标形态。models.list 是
# /v1/models 拒绝计数的指标标签，只落 metric_rollup）
_RENAMES = {
    "chat.completions": "openai.chat",
    "responses": "openai.responses",
    "embeddings": "openai.embeddings",
    "rerank": "openai.rerank",
    "models.list": "openai.models",
}

# 操作常量快照（与 llmpod/config/operations.py 同值）
_OP_RESPONSES = "openai.responses"
_OP_CHAT = "openai.chat"
_OP_MESSAGES = "anthropic.messages"
_OP_COUNT_TOKENS = "anthropic.count_tokens"

# 本地行重算口径：族 × path → operations（快照）。image/stt/tts 无操作常量，
# operations 置空（纯登记展示无流量）。
_LOCAL_PATH_OPS = {
    ("openai", "chat/completions"): [_OP_CHAT],
    ("openai", "embeddings"): ["openai.embeddings"],
    ("openai", "rerank"): ["openai.rerank"],
    ("openai", "messages"): [],
    ("openai", "responses"): [],
    ("openai", "images/generations"): [],
    ("openai", "audio/transcriptions"): [],
    ("openai", "audio/speech"): [],
    ("anthropic", "messages"): [_OP_MESSAGES, _OP_COUNT_TOKENS],
}
_ANTHROPIC_OPS = f'["{_OP_MESSAGES}", "{_OP_COUNT_TOKENS}"]'

# JSONB 数组元素替换：operations 是字符串数组，仅当元素恰在替换表内时改写。
# 绑定参数一律 CAST(... AS text) 包裹——text() 的绑定参数不能紧跟 :: 转换（会被
# 静默跳过不绑定），且 asyncpg 对多态上下文（jsonb 比较/入参）要求显式定型。
_JSONB_REPLACE = """
    UPDATE model_endpoint
    SET operations = (
        SELECT COALESCE(
            jsonb_agg(
                CASE
                    WHEN elem #>> '{}' = CAST(:old AS text) THEN to_jsonb(CAST(:new AS text))
                    ELSE elem
                END
                ORDER BY ord
            ),
            '[]'::jsonb
        )
        FROM jsonb_array_elements(operations) WITH ORDINALITY AS t(elem, ord)
    )
    WHERE operations @> CAST(CAST(:arr AS text) AS jsonb)
"""


def _rename_operation_values(conn, *, reverse: bool) -> None:
    """第一步（upgrade）/ 末步（downgrade）：operation 值改名，三张表逐值替换。

    逐条 UPDATE 而非 CASE WHEN 一把梭——替换表本身是快照，显式展开让行为与
    映射表逐行对得上。
    """
    for old, new in _RENAMES.items():
        src, dst = (new, old) if reverse else (old, new)
        conn.execute(text("UPDATE request_log SET operation = :dst WHERE operation = :src"), {"src": src, "dst": dst})
        conn.execute(text("UPDATE metric_rollup SET operation = :dst WHERE operation = :src"), {"src": src, "dst": dst})
        conn.execute(
            text(_JSONB_REPLACE),
            {"old": src, "new": dst, "arr": f'["{src}"]'},
        )


def _merge_response_bindings(conn) -> None:
    """本地 responses 行并入同副本的 openai 行（含绑定重指向）。"""
    # 逐对处理（本地行量级小，逐行 Python 逻辑比一条大 SQL 可核对）：
    # responses 行有对应 openai 行的组
    rows = conn.execute(
        text(
            """
            SELECT r.id AS resp_id, o.id AS openai_id
            FROM model_endpoint r
            JOIN model_endpoint o
              ON o.deployment_id = r.deployment_id
             AND o.model_deployment_replica_id = r.model_deployment_replica_id
             AND o.protocol = 'openai'
            WHERE r.protocol = 'responses'
              AND r.deployment_id IS NOT NULL
            """
        )
    ).fetchall()
    for resp_id, openai_id in rows:
        # openai 行 operations 并入 openai.responses（已含则 no-op）
        conn.execute(
            text(
                """
                UPDATE model_endpoint
                SET operations = (
                    SELECT jsonb_agg(DISTINCT elem)
                    FROM (
                        SELECT jsonb_array_elements(operations) AS elem
                        UNION ALL
                        SELECT to_jsonb(CAST(:resp_op AS text))
                    ) t
                )
                WHERE id = :openai_id
                """
            ),
            {"openai_id": openai_id, "resp_op": _OP_RESPONSES},
        )
        # 绑定重指向：responses 行的绑定改指 openai 行（同 (route_id, endpoint_id)
        # 已有绑定时直接删——两行同挂一路由的并集语义，保留 openai 行那份）
        conn.execute(
            text(
                """
                DELETE FROM route_binding rb_resp
                WHERE rb_resp.endpoint_id = :resp_id
                  AND EXISTS (
                      SELECT 1 FROM route_binding rb_open
                      WHERE rb_open.route_id = rb_resp.route_id
                        AND rb_open.endpoint_id = :openai_id
                  )
                """
            ),
            {"resp_id": resp_id, "openai_id": openai_id},
        )
        conn.execute(
            text("UPDATE route_binding SET endpoint_id = :openai_id WHERE endpoint_id = :resp_id"),
            {"resp_id": resp_id, "openai_id": openai_id},
        )
        conn.execute(text("DELETE FROM model_endpoint WHERE id = :resp_id"), {"resp_id": resp_id})
    # openai 行不存在的组：原地改族（保留行 id，绑定无需动）
    conn.execute(
        text(
            """
            UPDATE model_endpoint
            SET protocol = 'openai', operations = :resp_ops
            WHERE protocol = 'responses' AND deployment_id IS NOT NULL
            """
        ),
        {"resp_ops": f'["{_OP_RESPONSES}"]'},
    )


def _merge_external_responses(conn) -> None:
    """外部 responses 行并入同 (api_base, served_model) 的 openai 行。"""
    rows = conn.execute(
        text(
            """
            SELECT r.id AS resp_id, o.id AS openai_id
            FROM model_endpoint r
            JOIN model_endpoint o
              ON o.api_base = r.api_base
             AND o.served_model = r.served_model
             AND o.protocol = 'openai'
            WHERE r.protocol = 'responses'
              AND r.deployment_id IS NULL
            """
        )
    ).fetchall()
    for resp_id, openai_id in rows:
        # 外部行 operations 是运营声明：并集保留（声明了什么就都承接）
        conn.execute(
            text(
                """
                UPDATE model_endpoint
                SET operations = (
                    SELECT jsonb_agg(DISTINCT elem)
                    FROM (
                        SELECT jsonb_array_elements(operations) AS elem
                        UNION ALL
                        SELECT to_jsonb(CAST(:resp_op AS text))
                    ) t
                )
                WHERE id = :openai_id
                """
            ),
            {"openai_id": openai_id, "resp_op": _OP_RESPONSES},
        )
        conn.execute(
            text(
                """
                DELETE FROM route_binding rb_resp
                WHERE rb_resp.endpoint_id = :resp_id
                  AND EXISTS (
                      SELECT 1 FROM route_binding rb_open
                      WHERE rb_open.route_id = rb_resp.route_id
                        AND rb_open.endpoint_id = :openai_id
                  )
                """
            ),
            {"resp_id": resp_id, "openai_id": openai_id},
        )
        conn.execute(
            text("UPDATE route_binding SET endpoint_id = :openai_id WHERE endpoint_id = :resp_id"),
            {"resp_id": resp_id, "openai_id": openai_id},
        )
        conn.execute(text("DELETE FROM model_endpoint WHERE id = :resp_id"), {"resp_id": resp_id})
    conn.execute(
        text(
            """
            UPDATE model_endpoint
            SET protocol = 'openai', operations = :resp_ops
            WHERE protocol = 'responses' AND deployment_id IS NULL
            """
        ),
        {"resp_ops": f'["{_OP_RESPONSES}"]'},
    )


def _recompute_operations(conn) -> None:
    """operations 全表重算。

    本地行无条件重写（存量值是引擎词表直抄，不反映行的真实面）；外部行非空保留
    （运营声明），仅空值按族×path 推导兜底。anthropic 恒两面。
    """
    # anthropic 全部（本地+外部空值）→ [messages, count_tokens]；本地行非空也重写
    conn.execute(
        text(
            "UPDATE model_endpoint SET operations = CAST(:ops AS text)::jsonb "
            "WHERE protocol = 'anthropic' AND deployment_id IS NOT NULL"
        ),
        {"ops": _ANTHROPIC_OPS},
    )
    conn.execute(
        text(
            "UPDATE model_endpoint SET operations = CAST(:ops AS text)::jsonb "
            "WHERE protocol = 'anthropic' AND deployment_id IS NULL "
            "AND (operations IS NULL OR operations = '[]'::jsonb)"
        ),
        {"ops": _ANTHROPIC_OPS},
    )
    # 本地 openai 行按 path 重写（含并入后的行——统一重算覆盖）；例外：
    # 已并入的 openai.responses 必须保住（重算是清理引擎词表垃圾，不是撤销合并）
    for (_protocol, path), ops in _LOCAL_PATH_OPS.items():
        if _protocol != "openai":
            continue
        ops_json = "[" + ", ".join(f'"{o}"' for o in ops) + "]"
        conn.execute(
            text(
                """
                UPDATE model_endpoint
                SET operations = CASE
                    WHEN operations @> CAST(CAST(:resp_arr AS text) AS jsonb)
                    THEN CAST(:with_resp AS text)::jsonb
                    ELSE CAST(:ops AS text)::jsonb
                END
                WHERE protocol = 'openai'
                  AND deployment_id IS NOT NULL
                  AND COALESCE(path, '') = :path
                """
            ),
            {
                "ops": ops_json,
                "resp_arr": f'["{_OP_RESPONSES}"]',
                "with_resp": f'["{_OP_CHAT}", "{_OP_RESPONSES}"]',
                "path": path,
            },
        )
    # 本地 openai 行 path 不在映射内的（NULL 等）→ 生成类兜底 [chat]（本地 path 由
    # category 派生，NULL 仅出现在无已知 path 的类别）
    conn.execute(
        text(
            """
            UPDATE model_endpoint
            SET operations = CAST(:ops AS text)::jsonb
            WHERE protocol = 'openai' AND deployment_id IS NOT NULL
              AND operations = '[]'::jsonb
              AND COALESCE(path, '') NOT IN (
                  'chat/completions', 'embeddings', 'rerank', 'messages',
                  'images/generations', 'audio/transcriptions', 'audio/speech'
              )
            """
        ),
        {"ops": f'["{_OP_CHAT}"]'},
    )
    # 外部 openai 行空值兜底：path=embeddings/rerank 按面，其余 [chat]（与登记
    # 缺省口径一致——探测走 chat 强验证）
    conn.execute(
        text(
            "UPDATE model_endpoint SET operations = CAST(:emb AS text)::jsonb "
            "WHERE protocol = 'openai' AND deployment_id IS NULL "
            "AND (operations IS NULL OR operations = '[]'::jsonb) "
            "AND COALESCE(path, '') = 'embeddings'"
        ),
        {"emb": '["openai.embeddings"]'},
    )
    conn.execute(
        text(
            "UPDATE model_endpoint SET operations = CAST(:rr AS text)::jsonb "
            "WHERE protocol = 'openai' AND deployment_id IS NULL "
            "AND (operations IS NULL OR operations = '[]'::jsonb) "
            "AND COALESCE(path, '') = 'rerank'"
        ),
        {"rr": '["openai.rerank"]'},
    )
    conn.execute(
        text(
            "UPDATE model_endpoint SET operations = CAST(:chat AS text)::jsonb "
            "WHERE protocol = 'openai' AND deployment_id IS NULL "
            "AND (operations IS NULL OR operations = '[]'::jsonb) "
            "AND COALESCE(path, '') NOT IN ('embeddings', 'rerank')"
        ),
        {"chat": f'["{_OP_CHAT}"]'},
    )


def upgrade() -> None:
    conn = op.get_bind()
    # 第一步：operation 值改名（后续步骤消费新值常量）
    _rename_operation_values(conn, reverse=False)
    # 第二步：协议两族化
    _merge_response_bindings(conn)
    _merge_external_responses(conn)
    _recompute_operations(conn)
    conn.execute(text("UPDATE request_log SET protocol = 'openai' WHERE protocol = 'responses'"))
    # 列注释更新（comment 改动不会被 upgrade 自动带到存量库，须显式 alter）
    op.alter_column(
        "model_endpoint",
        "protocol",
        existing_type=String(50),
        comment="协议族：openai | anthropic（一族一条记录；承接哪些面见 operations）",
    )
    op.alter_column(
        "model_endpoint",
        "operations",
        existing_type=JSONB(),
        comment="承接的操作列表（openai.chat 等操作常量数组，运行时候选过滤判据；族段须等于 protocol）",
    )
    op.alter_column(
        "request_log",
        "protocol",
        existing_type=String(32),
        comment="协议族：openai | anthropic（面见 operation）",
    )


def downgrade() -> None:
    conn = op.get_bind()
    # 逆两族化（先）：含 openai.responses 面的 openai 行拆回独立 responses 行
    # （protocol='responses'、path='responses'、operations=[openai.responses]，
    # 绑定自 openai 行复制为保守近似）。逐行处理（配对需要新行 id ← 源行 id）；
    # 行拷贝用 INSERT...SELECT 整行取源列（免手写列清单与源表漂移）
    rows = conn.execute(
        text(
            "SELECT id FROM model_endpoint WHERE protocol = 'openai' "
            "AND operations @> CAST(CAST(:arr AS text) AS jsonb)"
        ),
        {"arr": f'["{_OP_RESPONSES}"]'},
    ).fetchall()
    for (openai_id,) in rows:
        created = conn.execute(
            text(
                """
                INSERT INTO model_endpoint (
                    deployment_id, model_deployment_replica_id, instance_id, engine_type,
                    protocol, api_base, path, api_key, served_model, name, provider_name,
                    context_window, operations, capabilities, enabled, health_status,
                    last_synced_at, created_at, updated_at
                )
                SELECT
                    deployment_id, model_deployment_replica_id, NULL, engine_type,
                    'responses', api_base, 'responses', api_key, served_model, name,
                    provider_name, context_window, CAST(:resp_ops AS text)::jsonb,
                    capabilities, enabled, health_status, last_synced_at, NOW(), NOW()
                FROM model_endpoint
                WHERE id = :openai_id
                RETURNING id
                """
            ),
            {"openai_id": openai_id, "resp_ops": f'["{_OP_RESPONSES}"]'},
        ).scalar()
        conn.execute(
            text(
                """
                INSERT INTO route_binding (route_id, endpoint_id, weight, priority, enabled)
                SELECT route_id, :new_id, weight, priority, enabled
                FROM route_binding src
                WHERE src.endpoint_id = :openai_id
                  AND NOT EXISTS (
                      SELECT 1 FROM route_binding dst
                      WHERE dst.endpoint_id = :new_id AND dst.route_id = src.route_id
                  )
                """
            ),
            {"new_id": created, "openai_id": openai_id},
        )
        # 源行 operations 去掉 openai.responses
        conn.execute(
            text(
                """
                UPDATE model_endpoint
                SET operations = (
                    SELECT COALESCE(jsonb_agg(elem), '[]'::jsonb)
                    FROM jsonb_array_elements(operations) AS t(elem)
                    WHERE elem #>> '{}' != CAST(:resp_op AS text)
                )
                WHERE id = :openai_id
                """
            ),
            {"openai_id": openai_id, "resp_op": _OP_RESPONSES},
        )
    # request_log 反向回填（operation 仍是新值可精确判定）
    conn.execute(
        text(
            "UPDATE request_log SET protocol = 'responses' "
            "WHERE protocol = 'openai' AND operation = :resp_op"
        ),
        {"resp_op": _OP_RESPONSES},
    )
    # 列注释回滚
    op.alter_column(
        "model_endpoint",
        "protocol",
        existing_type=String(50),
        comment="协议：openai | anthropic | responses（一协议一条记录）",
    )
    op.alter_column(
        "model_endpoint",
        "operations",
        existing_type=JSONB(),
        comment="支持的操作列表（JSON 数组）",
    )
    op.alter_column(
        "request_log",
        "protocol",
        existing_type=String(32),
        comment="协议：openai | anthropic | responses",
    )
    # 逆值改名（后）：新值 → 历史值
    _rename_operation_values(conn, reverse=True)
