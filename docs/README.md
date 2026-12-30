# LLMPod 文档

[项目首页](../README.md) · [开发约定](../AGENTS.md)

## 使用与运维

- [Docker 部署](usage/deployment.md)涵盖安装、配置、节点接入模式和升级。
- [udocker 节点](usage/udocker-node.md)介绍无 Docker 环境的安装、运行与维护。
- [API 接入](usage/api.md)提供鉴权、模型选择和推理请求示例。

## 开发与验证

- [后端开发](development/README.md)介绍进程职责、本地环境和分层测试。
- [行为契约与设计依据](development/behavior-contracts.md)解释租户隔离、网关计费、故障恢复和部署兼容性的边界。
- [前端开发](../frontend/README.md)介绍三个应用的启动、检查和构建。
- [多模态网关](development/multimodal-gateway.md)说明图片、语音与音色接口的实现和计费。
- [udocker 发行包](../scripts/udocker/README.md)说明节点包的构建与验证。

## 文档维护

| 内容 | 位置 | 更新时机 |
| --- | --- | --- |
| 项目介绍与快速开始 | 根目录 `README.md` | 首次安装或体验流程变化时 |
| 公开的操作步骤、API 用法 | `docs/usage/` | 用户看到的行为变化时 |
| 系统架构、开发环境和验证方法 | `docs/development/` | 接口、模块协作方式或开发流程变化时 |
| 单个子项目的命令 | 对应目录的 `README.md` | 依赖或脚本变化时，在本页保留入口 |
| 业务行为、边界条件和设计原因 | `docs/development/behavior-contracts.md` | 行为或适用范围变化时，同步更新回归测试 |
| 组件边界和通用开发约定 | 根目录 `AGENTS.md` | 代码归属或通用规则变化时 |

每个主题维护一份说明，其他页面用相对链接引用。新页面在本页登记，命令注明执行目录，示例使用占位凭据。移动或删除文档时检查引用、图片和脚本路径。
