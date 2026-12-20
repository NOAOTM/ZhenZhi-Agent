'use client';
import React, { useEffect, useRef } from 'react';
/** Apache ECharts (Apache-2.0) 交互预览，与后端 Plotly HTML/PNG 并存。 */
export default function EChartsPreview({ rows, xCol, yCol, chartType }: {
  rows: Record<string, string>[]; xCol: string; yCol: string; chartType: string;
}) {
  const ref = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!ref.current || !rows.length || !xCol || !yCol) return undefined;
    let chart: any; let alive = true;
    import('echarts').then(echarts => {
      if (!alive || !ref.current) return;
      chart = echarts.init(ref.current);
      const xs = rows.map(r => r[xCol]); const ys = rows.map(r => Number(r[yCol]));
      const type = chartType === 'bar' ? 'bar' : chartType === 'scatter' ? 'scatter' : 'line';
      chart.setOption(chartType === 'pie'
        ? { tooltip: {}, series: [{ type: 'pie', data: xs.map((name, i) => ({ name, value: ys[i] })) }] }
        : { tooltip: { trigger: 'axis' }, xAxis: { type: 'category', data: xs },
            yAxis: { type: 'value' }, series: [{ type, data: ys, smooth: type === 'line' }] });
    }).catch(() => {});
    return () => { alive = false; chart?.dispose(); };
  }, [rows, xCol, yCol, chartType]);
  if (!rows.length) return null;
  return <div ref={ref} style={{ width: '100%', height: 360 }} aria-label="ECharts 交互预览" />;
}
