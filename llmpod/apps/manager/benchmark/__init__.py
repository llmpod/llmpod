"""基准测试执行面：对已发布的文本 / 多模态模型发压、采样、聚合，结果写回 ``benchmark_run``。

本包只在控制平面进程内运行（挂在后台任务中心的长协程），不对外提供 HTTP。
对外契约模型统一在 :mod:`llmpod.apps.manager.benchmark.contract`，管理端路由与
服务层直接 import 使用。
"""
