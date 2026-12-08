export type ModuleKey = 'agent' | 'figure' | 'polish' | 'translate';

export interface RecCard {
  icon: string;
  title: string;
  desc: string;
  prompt: string;
}

export interface ModuleConfig {
  key: ModuleKey;
  path: string;
  navLabel: string;
  navIcon: string;
  headerTitle: string;
  headerSub: string;
  newTaskLabel: string;
  workspace: string;
  listLabel: string;
  badge: string;
  hero: string;
  placeholder: string;
  modelDisplay: string;
  recs: RecCard[];
  chips: { icon: string; label: string; prompt: string }[];
}

export const MODULES: Record<ModuleKey, ModuleConfig> = {
  agent: {
    key: 'agent',
    path: '/',
    navLabel: 'Agent',
    navIcon: 'agent',
    headerTitle: '科研 Agent',
    headerSub: '研究与探索',
    newTaskLabel: '新建研究任务',
    workspace: '个人科研项目',
    listLabel: '最近对话',
    badge: '物理与天文 · 智能研究工作台',
    hero: '我能为你的研究做什么？',
    placeholder: '提出一个研究问题，或描述你希望完成的任务……',
    modelDisplay: 'Sol',
    recs: [
      {
        icon: 'book', title: '快速梳理一个研究方向',
        desc: '形成研究脉络、关键论文和待解决问题',
        prompt: '请帮我快速梳理一个研究方向：形成研究脉络、列出关键论文类型与待解决的问题。我的方向是：',
      },
      {
        icon: 'flask', title: '设计可复现实验方案',
        desc: '生成变量、对照、步骤和统计计划',
        prompt: '请帮我设计一个可复现的实验方案，包含变量、对照组、实验步骤和统计计划。研究目标：',
      },
      {
        icon: 'chart', title: '分析数据并解释结果',
        desc: '选择方法、检查假设并组织图表',
        prompt: '请帮我分析数据并解释结果：选择合适的统计方法、检查前提假设，并建议图表组织方式。数据背景：',
      },
    ],
    chips: [
      { icon: 'book', label: '文献综述', prompt: '请帮我撰写一段文献综述，主题是：' },
      { icon: 'flask', label: '实验设计', prompt: '请帮我设计实验方案，研究问题是：' },
      { icon: 'chart', label: '数据分析', prompt: '请帮我规划数据分析流程，数据情况：' },
      { icon: 'doc', label: '论文写作', prompt: '请帮我起草论文段落，目标期刊与主题：' },
    ],
  },
  figure: {
    key: 'figure',
    path: '/figure',
    navLabel: '科研绘图',
    navIcon: 'figure',
    headerTitle: '科研绘图 Agent',
    headerSub: 'Nature Figure',
    newTaskLabel: '开始科研绘图',
    workspace: 'Nature Figure 图件',
    listLabel: '图件与对话',
    badge: 'Nature Figure · 可审计科研绘图',
    hero: '你想让数据说明什么？',
    placeholder: '描述核心结论、数据含义或目标期刊……',
    modelDisplay: 'Astra',
    recs: [
      {
        icon: 'figure', title: '绘制论文主结果图',
        desc: '从原始数据形成主结论与证据映射',
        prompt: '请帮我绘制论文主结果图：从原始数据出发，形成主结论与证据的映射，给出图型与绘图方案。数据与结论：',
      },
      {
        icon: 'flask', title: '比较处理组差异',
        desc: '选择合适图型并保留统计与样本信息',
        prompt: '请帮我比较处理组差异：选择合适的图型，保留统计标注与样本信息。分组与数据：',
      },
      {
        icon: 'grid', title: '整理多面板 Figure',
        desc: '明确主面板、辅助证据与版式层级',
        prompt: '请帮我整理一个多面板 Figure：明确主面板、辅助证据与版式层级。包含的内容：',
      },
      {
        icon: 'grid', title: '用真实数据画 3D 曲面',
        desc: '附件传 CSV，后端 scipy 插值 + matplotlib 渲染',
        prompt: '请用我附件里的 (x,y,z) 数据画一张 3D 平滑曲面图（响应面），并在图注里说明实际使用的插值方法。',
      },
    ],
    chips: [
      { icon: 'figure', label: '主结果图', prompt: '请帮我设计论文主结果图，核心结论是：' },
      { icon: 'flask', label: '组间比较', prompt: '请帮我设计组间比较图，分组情况：' },
      { icon: 'grid', label: '多面板', prompt: '请帮我规划多面板 Figure 版式，各面板内容：' },
      { icon: 'doc', label: '期刊重绘', prompt: '请按目标期刊规范重绘我的图件，目标期刊与现有图描述：' },
      { icon: 'grid', label: '3D 曲面', prompt: '请用附件中的 (x,y,z) 数值渲染一张 3D 平滑曲面图。' },
    ],
  },
  polish: {
    key: 'polish',
    path: '/polish',
    navLabel: '语言润色',
    navIcon: 'polish',
    headerTitle: '语言润色 Agent',
    headerSub: 'Nature Polishing',
    newTaskLabel: '新建润色任务',
    workspace: 'Nature Polishing 稿件',
    listLabel: '稿件与对话',
    badge: 'Nature Polishing · 学术语言与结构',
    hero: '今天要润色哪一段？',
    placeholder: '粘贴摘要、段落或全文，并说明目标期刊与修改要求（如有）……',
    modelDisplay: 'Sol',
    recs: [
      {
        icon: 'doc', title: '润色论文摘要',
        desc: '压缩背景、突出结果并守住事实边界',
        prompt: '请润色以下论文摘要：压缩背景、突出结果并守住事实边界，附修改说明。摘要原文：\n',
      },
      {
        icon: 'polish', title: '中文学术稿转英文',
        desc: '转成自然、克制且可投稿的学术英文',
        prompt: '请把以下中文学术稿转成自然、克制且可投稿的学术英文，附关键措辞说明。原文：\n',
      },
      {
        icon: 'list', title: '重构结果与讨论',
        desc: '理顺证据顺序、因果强度与段落功能',
        prompt: '请重构以下结果与讨论部分：理顺证据顺序、因果强度与段落功能。原文：\n',
      },
    ],
    chips: [
      { icon: 'doc', label: '摘要润色', prompt: '请润色这段摘要：\n' },
      { icon: 'polish', label: '中译英', prompt: '请把这段中文学术稿翻译为可投稿的学术英文：\n' },
      { icon: 'list', label: '结果讨论', prompt: '请重构这段结果与讨论：\n' },
      { icon: 'check-circle', label: '全文一致性', prompt: '请检查以下全文的术语与时态一致性，并列出修改建议：\n' },
    ],
  },
  translate: {
    key: 'translate',
    path: '/translate',
    navLabel: '论文翻译',
    navIcon: 'translate',
    headerTitle: '科研 Agent',
    headerSub: '研究与探索',
    newTaskLabel: '新建翻译任务',
    workspace: '论文翻译',
    listLabel: '论文与译稿',
    badge: '论文翻译 · 逐页阅读与翻译',
    hero: '今天要翻译哪篇论文？',
    placeholder: '上传英文论文 PDF，并说明目标语言与需要翻译的页码……',
    modelDisplay: 'Sol',
    recs: [
      {
        icon: 'book', title: '整篇论文翻译',
        desc: '上传论文并说明目标语言',
        prompt: '请翻译整篇论文，目标语言为中文，保持术语一致并保留引用编号。论文内容：\n',
      },
      {
        icon: 'doc', title: '翻译指定页码',
        desc: '明确本次需要处理的论文页码',
        prompt: '请只翻译论文的指定页码（第 页），逐段对照输出。页面内容：\n',
      },
      {
        icon: 'check-circle', title: '核对术语与译文',
        desc: '对照原文检查术语、数值与引用',
        prompt: '请对照原文核对以下译文的术语、数值与引用，列出问题与修正。原文与译文：\n',
      },
    ],
    chips: [
      { icon: 'book', label: '全文翻译', prompt: '请全文翻译以下论文内容：\n' },
      { icon: 'doc', label: '指定页码', prompt: '请翻译以下指定页面的内容：\n' },
      { icon: 'check-circle', label: '译文校对', prompt: '请校对以下译文：\n' },
    ],
  },
};

export const MORE_SKILLS = [
  { id: 'lit-guide', label: '文献导读' },
  { id: 'data-chart', label: '数据图表' },
  { id: 'library', label: '文献库' },
  { id: 'knowledge-front', label: '知识前沿' },
  { id: 'my-ps', label: '我的PS' },
  { id: 'inspiration', label: '灵感前沿' },
  { id: 'food', label: '美食推荐' },
  { id: 'today-class', label: '今日课程' },
  { id: 'image-studio', label: 'AI 文生图' },
  { id: 'surface-3d', label: '3D 曲面图' },
];

export const JOB_LABELS: Record<string, string> = {
  chat: '研究对话',
  'lit-guide': '文献导读',
  chart: '数据图表',
  image: 'AI 文生图',
  surface3d: '3D 曲面图',
  'knowledge-front': '知识前沿',
  food: '美食推荐',
  inspiration: '灵感前沿',
  research: '深度联网分析',
  dataflow: '数据编排',
  ppt: '组会汇报 PPT',
};

export const REASONING_LEVELS = [
  { id: 'instant', label: '极速', desc: '直接回答，不额外推理' },
  { id: 'light', label: '轻量', desc: '简单推理与快速响应' },
  { id: 'standard', label: '标准', desc: '质量与速度平衡' },
  { id: 'deep', label: '深入', desc: '复杂分析与严谨写作' },
  { id: 'research', label: '深研', desc: '多步骤推理与要点校验' },
  { id: 'ultra', label: '极致', desc: '适合最难任务，耗时更长' },
];