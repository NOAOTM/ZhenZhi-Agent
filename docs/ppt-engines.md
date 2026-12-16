# 文献 PPT 多引擎整合（5 项目评估）

| 项目 | 许可 | 形态 | 整合方式 | 不整体部署原因 |
|---|---|---|---|---|
| sxswz213/DeepSlides | MIT | LangGraph 多模型全栈 | design-first 全局色板+逐页三层设计+三维评估（ppt_engines.design_spec/evaluate_design） | 需多 LLM/搜索付费 key，与已有管线重复 |
| ianustec/openwebui-generate-slides | MIT | Open WebUI 单文件工具 | JSON spec 产出 slides.json，版式名对齐 | 绑 Open WebUI Files API |
| hugohe3/ppt-master | MIT | agent skill 提示词包 | 原生表格/图表/转场/备注旁白 | 需大上下文 agent 驱动，非服务 |
| gitbrent/PptxGenJS | MIT | JS 库 | 前端真依赖 pptxgenjs，浏览器端双引擎生成 | — |
| marp-team/marp | MIT | Markdown 生态 | slides.marp.md 产出 + @marp-team/marp-core 预览 | marp-cli 需 Chromium，实例磁盘紧张 |

全部 MIT，与本项目兼容；借流程/格式处已在代码注明来源，未复制其代码。
产出：report.pptx（python-pptx）+ slides.json + slides.marp.md。
