"""同进程 MCP 工单工具（Day09 骨架）。

- ``care_server``：Care 业务函数的 MCP 包装，只暴露 ``kind``/``detail``。
- ``client``：对话域调用端，负责可信上下文绑定、超时、重试与审计。
"""
