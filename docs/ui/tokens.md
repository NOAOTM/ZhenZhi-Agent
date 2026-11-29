# 设计变量（唯一允许使用的样式值来源，依据 docs/ui 截图提取）

## 颜色
| 变量 | 值 | 用途 |
|---|---|---|
| --color-bg | #f7f8f5 | 页面暖白背景 |
| --color-surface | #ffffff | 卡片/侧栏/输入区 |
| --color-surface-soft | #f2f5f0 | 推荐区浅绿底、次级面板 |
| --color-border | #e5e7e2 | 常规边框 |
| --color-border-strong | #d5d9d2 | 输入卡边框 |
| --color-text | #1a1f1c | 主文字 |
| --color-text-secondary | #6b7280 | 次级文字 |
| --color-text-faint | #9ca3af | 占位/提示 |
| --color-primary | #2e7d5b | Agent 主绿（按钮/徽章/在线点） |
| --color-primary-soft | #e3efe8 | 绿色浅底（徽章/选中态） |
| --color-figure | #3b82f6 | 科研绘图蓝 |
| --color-figure-soft | #e3edfb | 绘图浅底 |
| --color-polish | #b85c79 | 润色粉 |
| --color-polish-soft | #f7e8ee | 润色浅底 |
| --color-translate | #2a9d8f | 翻译青 |
| --color-translate-soft | #e2f2f0 | 翻译浅底 |
| --color-settings | #2563eb | 偏好页选中蓝/开关/保存按钮 |
| --color-settings-soft | #e8effd | 偏好选中浅蓝底 |
| --color-warning | #b45309 | 降级提示条文字 |
| --color-warning-soft | #fef3c7 | 降级提示条底 |
| --color-danger | #b91c1c | 错误提示 |
| --color-danger-soft | #fee2e2 | 错误浅底 |

## 字号 / 字重
| 变量 | 值 | 用途 |
|---|---|---|
| --fs-xs | 12px | 提示/副标题/计数 |
| --fs-sm | 13px | 导航/卡片描述/工具条 |
| --fs-md | 14px | 正文/输入 |
| --fs-lg | 16px | 卡片标题/强调 |
| --fs-xl | 20px | 页面小标题 |
| --fs-hero | 40px | Hero 衬线大标题 |
| --fs-page-title | 34px | 偏好页衬线标题 |
| --fw-regular | 400 | 正文 |
| --fw-medium | 500 | 导航/按钮 |
| --fw-semibold | 600 | 标题 |
| --font-serif | "Noto Serif SC","Songti SC","SimSun",serif | 标题（系统字体，不引新字体） |
| --font-sans | system-ui,-apple-system,"Segoe UI","Microsoft YaHei",sans-serif | 正文 |

## 间距（4/8px 网格）
--space-1: 4px; --space-2: 8px; --space-3: 12px; --space-4: 16px;
--space-5: 20px; --space-6: 24px; --space-8: 32px; --space-10: 40px; --space-12: 48px;

## 圆角
--radius-sm: 8px; --radius-md: 12px; --radius-lg: 16px; --radius-pill: 999px;

## 阴影
--shadow-card: 0 1px 2px rgba(26,31,28,.04), 0 8px 24px rgba(26,31,28,.06);
--shadow-pop: 0 4px 12px rgba(26,31,28,.08), 0 16px 40px rgba(26,31,28,.12);

## 布局
--sidebar-w: 240px; --header-h: 56px; --composer-max-w: 800px;

## 交互态
- hover：卡片边框加深至 --color-border-strong + --shadow-card；按钮底色加深 5%
- active（导航）：白底胶囊 + 1px 边框 + 左侧 3px 模块色竖条
- disabled（发送钮）：灰底 #e5e7e2、图标 --color-text-faint、cursor not-allowed
- focus：2px 模块色 outline-offset 2px
- 断点：<1280px 侧栏可折叠为图标态；<900px 推荐卡纵向堆叠

## PS 模块暗色主题（依据 docs/ui/08-ps.png 提取；与主应用亮色冲突时以截图为准，独立命名不混用）
| 变量 | 值 | 用途 |
|---|---|---|
| --ps-bg | #323232 | 菜单栏/选项栏/右dock/画布 surround 底色 |
| --ps-panel | #3c3c3c | 浮动面板体（图层/路径/历史） |
| --ps-panel-deep | #262626 | 面板头/输入井/画布外深色区 |
| --ps-border | #1e1e1e | 面板与区块分隔线 |
| --ps-text | #d9d9d9 | 主文字/图标 |
| --ps-dim | #9a9a9a | 次级文字/禁用图标 |
| --ps-active | #4a4a4a | 选中行/按下态底 |
| --ps-accent | #4980d4 | 选中高亮/链接/焦点 |
| --ps-canvas | #f5f7fa | 新建文档画布白 |
| --ps-danger | #e06c5a | 删除/错误 |
| --ps-fs | 12px | 面板正文/菜单 |
| --ps-fs-sm | 11px | 状态栏/图注 |
| --ps-row | 24px | 列表行高/工具格 |
| --ps-radius | 2px | PS 系小圆角 |
- hover：行底 --ps-active 50%；active：--ps-active；disabled：--ps-dim + not-allowed
- 间距沿用主应用 4/8 网格（--space-1/2/3）