# 文献→详细讲义PDF→PPT 管线（WorkBuddy方案落地）
分工：方案由 WorkBuddy 网页版提供（对照微信两份文件：原论文26页/讲义61页），
Noah 按方案改造项目代码并测试部署。
流程：lit-guide 讲解（详细拆解提示词）→ lit_deep.build_notes_ir（NotesIR单一事实源，
证据绑定/数字锁/双通道标注，附录B/C/D/E/F程序自动生成）→ lecture.pdf（WeasyPrint）
+ notes-ir.json + lecture.md → 基于讲义故事板的 report.pptx（一页一核心、备注讲稿、页脚来源）。

## DeepSeek 组装方案（2026-12-17 追加）
分工：方案 DeepSeek 网页版（无现成端到端项目，组装实现），Noah 落地。
组装：MinerU 解析（可选外部 CLI，装了优先、缺失回退 pypdf 并在覆盖清单注明）
→ 覆盖清单（lit_pipeline.build_coverage：每段恰好进一批、逐页/公式/图/表清点、
缺页/截断/失败批次如实列出，complete 才算全文读完；产物 coverage.json/md 并入讲义附录）
→ 详细讲义 PDF（Eisvogel/Pandoc+XeLaTeX 可选优先，缺失回退 WeasyPrint）
→ python-pptx 基于讲义生成 PPT。
验证：26 页原论文 26 段/5 批、缺页无、公式编号 102、图 1–6、complete=True；
讲义 PDF（WeasyPrint 回退，625KB）+ PPT（74KB）真生成。
注：ECS 未装 MinerU/Eisvogel（重依赖、磁盘紧张），当前走回退引擎；装上即自动启用。

## nature-skills 借鉴（2026-12-17，小诺要求打开测试后学过来）
来源：Yuan1z0825/nature-skills（Apache-2.0，57k stars）nature-reader + nature-paper2ppt。
本质是给 AI 代理的 SKILL.md 提示词包（路由+静态片段+references），不是可部署服务，
唯一代码是 PPT 审计/公式校验脚本；整包部署进后端无意义。
借鉴流程自写 `backend/app/lit_nature.py`（不复制其文案/脚本）：
source-map 稳定锚点（S/C/F/T/E）、公式确定性校验（裸 LaTeX/未闭合 $$/伪数学）、
Terminology Ledger 术语台账、不确定性说明；产物新增 source-map.json、
translation-notes.md，lit-audit.json 含 math_qa 与术语台账。
