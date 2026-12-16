# OpenUI 接入 ZhenZhi-Agent（阿里云实例）

## 这是什么
- OpenUI（wandb/openui，Apache-2.0）：用自然语言描述界面、实时渲染，可导出
  React/Svelte/Web Components。给科研助手补「一句话生成组会汇报页/数据看板原型」。
- 以 sidecar 容器接入现有 Docker 网络，不改主 compose、不动前后端容器，
  回滚就是停掉 openui 容器。
- 同名另一项目 thesysdev/openui 是生成式 UI 语言框架（npm 包嵌进 Next.js），
  不是可独立部署的服务；若小诺指的是它，走二期前端集成，不要混装。

## 大文件为什么不进 GitHub 分支
- GitHub 普通 Git 单文件上限 100MiB，Docker 镜像 tar 必然超限且污染仓库；
  连接器快照上限更小（16MiB 纯文本）。
- 正确路线：分支只放本目录的小文本（compose/配置/说明）；实例直接从
  ghcr.io 拉取官方镜像。拉取慢时先在本地验证镜像可拉，再考虑 GHCR 转存
  或 Release 附件（单文件 2GiB），不要把镜像塞进 git 历史。

## 实例上执行（父 agent 浏览器进 Workbench 后）
前置核查（4核/8GB，磁盘曾 81% 已用、剩 7.2GB）：
1. df -h 与 free -h，确认剩余磁盘 > 4GB、可用内存 > 2GB；不足先清理旧镜像，
   不要硬拉。keyan-sd 的 GLIBC 报错容器与本次无关，不要顺手重构。
2. 确认现有前后端容器 healthy、Ollama 在宿主机可达后再动。

部署：
3. 在实例的 ZhenZhi-Agent 目录拉取本分支（feature/openui-enhancements），
   只新增 deploy/ 目录；.env 里按需补 OPENUI_PORT/LITELLM_MASTER_KEY，
   密钥只填实例本地，永不提交。
4. 先只起 openui 一个服务（见 docker-compose.openui.yml 头部用法），
   端口只绑 127.0.0.1:7878。OpenUI 无强鉴权，禁止直接公网暴露；
   对外走现有前端反代加鉴权，或 SSH 隧道本地访问。
5. 验证：容器 Up、curl 127.0.0.1:7878 返回 200、用一句话生成一个
   「文献汇报看板」界面并导出 React 代码；同时复查原前端 3100 与
   后端健康检查仍 200，证明没拖垮原项目。
6. 增强项分批开 profile，不要一次全开（8GB 内存）：
   - gateway（LiteLLM）：统一 Ollama 本地模型与 Agnes flash 免费模型，
     OpenUI/后端以后只改 base URL；master key 只绑回环。
   - search（SearXNG）：免费 JSON 搜索，作为 Tavily 的备选/降级；
     启用前改 settings.yml 的 secret_key，JSON 格式已在配置中开启。
   - Docling（PDF 结构化解析）暂不上本机：CPU 镜像约 4.4GB，
     磁盘清理或换大盘后再评估；context-mode/icm-architect 是
     开发机侧工具，不进实例；magnitude 留魔搭隔离试。
7. 用完停实例省免费额度；汇报时写明镜像拉取大小、容器状态、
   7878 验证结果、原项目健康状态与剩余磁盘/额度。

## 模型质量提醒
宿主机 qwen3:4b / deepseek-r1:7b 生成复杂 UI 容易翻车；OpenUI 效果
强依赖模型。优先经 LiteLLM 接 Agnes flash（免费）或百炼免费名单内模型，
本地小模型只作离线兜底。付费模型一律不接。
