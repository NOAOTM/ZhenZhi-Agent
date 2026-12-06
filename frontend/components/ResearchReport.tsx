'use client';

import React, { useMemo, useState } from 'react';
import { AdvancedResearchResult, JobArtifact, reportUrl } from '@/lib/api';
import { Icon } from './Icons';

const MAX_SOURCES = 8;

function hostOf(url: string): string {
  try { return new URL(url).hostname.replace(/^www\./, ''); } catch { return url; }
}

/**
 * 深度联网分析的产物面板：下载入口 + 参考来源 + 如实的降级说明。
 * 报告正文与逻辑图由 ChatView 里的 BlogMarkdown/MermaidBlock 渲染，这里不重复展示。
 */
export default function ResearchReport({ result, artifacts, running, error }: {
  result: AdvancedResearchResult | null;
  artifacts?: JobArtifact[];
  running: boolean;
  error?: string | null;
}) {
  const [sourcesOpen, setSourcesOpen] = useState(true);

  const sources = useMemo(() => {
    const seen = new Set<string>();
    const out: NonNullable<AdvancedResearchResult['sources']> = [];
    for (const s of result?.sources || []) {
      const url = (s.url || '').trim();
      if (!url || seen.has(url)) continue;
      seen.add(url);
      out.push(s);
      if (out.length >= MAX_SOURCES) break;
    }
    return out;
  }, [result]);

  const mdFile = (artifacts || []).find(a => a.kind === 'md');
  const mmdFile = (artifacts || []).find(a => a.kind === 'mmd');
  const pdfUrl = result?.pdf_url || '';
  const pdfError = result?.pdf_error || '';
  const failed = running ? false
    : (!!error && !result) || result?.status === 'error' || result?.status === 'timeout';

  return (
    <div className="rp-panel">
      <div className="rp-head">
        <span className="rp-title">深度联网文献分析 · 产物</span>
        <span className={`rp-badge ${running ? 'is-running' : failed ? 'is-error' : 'is-done'}`}>
          {running ? '生成中' : failed ? '未完成' : '已完成'}
        </span>
      </div>

      {running && <div className="rp-skeleton"><i /><i /></div>}

      {!running && error && <div className="rp-notice is-error">{error}</div>}

      {!running && result && (
        <>
          <div className="rp-meta">
            {result.title ? <span className="rp-doctitle">{result.title}</span> : null}
            {result.model ? <span>模型 · {result.model}</span> : null}
            {result.llm_status === 'mock' ? <span className="rp-tag is-mock">模型降级兜底</span> : null}
            {sources.length ? <span>{sources.length} 条联网来源</span> : null}
          </div>

          <div className="rp-actions">
            {pdfUrl ? (
              <>
                <a className="rp-btn is-primary" href={reportUrl(pdfUrl)} download="report.pdf">
                  <Icon name="arrow" size={14} /> 下载 PDF 报告
                </a>
                <a className="rp-btn" href={reportUrl(pdfUrl, true)} target="_blank" rel="noopener noreferrer">
                  <Icon name="eye" size={14} /> 在线预览
                </a>
              </>
            ) : (
              <span className="rp-hint">
                {result.pdf_expired
                  ? 'PDF 已按保留期清理，正文仍可查看，需要文件请重新发起一次分析。'
                  : pdfError
                    ? `PDF 未生成：${pdfError}。正文与逻辑图不受影响，可先下载 Markdown。`
                    : '未生成 PDF：服务端缺少渲染依赖或可用内存不足时会自动跳过，正文与逻辑图不受影响。'}
              </span>
            )}
            {mdFile ? <a className="rp-btn" href={mdFile.url} download={mdFile.name}>Markdown</a> : null}
            {mmdFile ? <a className="rp-btn" href={mmdFile.url} download={mmdFile.name}>逻辑图源文件</a> : null}
          </div>

          {result.error && result.status !== 'error' && (
            <div className="rp-notice">{result.error}</div>
          )}

          {sources.length > 0 && (
            <div className="rp-sources">
              <button className="rp-src-head" type="button" onClick={() => setSourcesOpen(v => !v)}
                      aria-expanded={sourcesOpen}>
                <span className={`rp-src-caret ${sourcesOpen ? 'chev-open' : ''}`}>
                  <Icon name="chevron" size={12} />
                </span>
                参考来源（{sources.length}）
              </button>
              {sourcesOpen && (
                <ol className="rp-src-list">
                  {sources.map(s => (
                    <li key={s.url}>
                      <a href={s.url} target="_blank" rel="noopener noreferrer">
                        {s.title || hostOf(s.url)}
                      </a>
                      <span className="rp-src-host">{hostOf(s.url)}</span>
                      {s.snippet ? <div className="rp-src-snip">{s.snippet}</div> : null}
                    </li>
                  ))}
                </ol>
              )}
            </div>
          )}

          <div className="rp-disclaimer">
            报告由模型基于检索摘要生成，结论请以原文与官方数据为准。PDF 在服务端保留 24 小时后自动清理。
          </div>
        </>
      )}

      {!running && !result && !error && (
        <div className="rp-notice">报告正文已写入对话，产物记录未取回（可能已超过保留期）。</div>
      )}
    </div>
  );
}
