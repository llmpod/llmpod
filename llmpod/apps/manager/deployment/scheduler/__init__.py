"""调度器三件：拓扑展开 / GPU 分配 / rank 解析。

- 拓扑展开：``adapter.expand_topology``（默认 ``expand_standard``，见 topology.py）。
- GPU 分配：``GpuScheduler``（有状态，依赖 ResourceLedger）。
- rank 解析：``RankResolver``。
"""
