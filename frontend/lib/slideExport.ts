// PptxGenJS (MIT) + Marp Core (MIT)：浏览器端双引擎，与后端同一 JSON spec。
import PptxGenJS from "pptxgenjs";
import { Marp } from "@marp-team/marp-core";

export interface SlideSpec {
  title: string;
  theme?: string;
  slides: Array<Record<string, any>>;
}

/** 由后端 slides.json 在浏览器端再生成一份原生 PPTX 并下载。 */
export async function exportWithPptxGenJS(spec: SlideSpec): Promise<void> {
  const pres = new PptxGenJS();
  pres.layout = "LAYOUT_WIDE";
  pres.title = spec.title;
  for (const sl of spec.slides) {
    const slide = pres.addSlide();
    slide.addText(String(sl.title ?? ""), {
      x: 0.6, y: 0.4, w: 12, h: 0.9, fontSize: 30, bold: true,
      color: "0F2A43", fontFace: "Microsoft YaHei",
    });
    const bullets: string[] = sl.bullets ?? sl.takeaways ?? [];
    if (bullets.length) {
      slide.addText(bullets.map((b) => ({ text: String(b),
        options: { bullet: true, breakLine: true } })),
        { x: 0.8, y: 1.7, w: 11.5, h: 4.5, fontSize: 22,
          fontFace: "Microsoft YaHei" });
    }
    if (sl.layout === "table" && sl.rows) {
      slide.addTable([sl.headers ?? [], ...sl.rows],
        { x: 0.8, y: 1.7, w: 11.5, fontSize: 16 });
    }
    if (sl.layout === "chart" && sl.labels) {
      slide.addChart(pres.ChartType.bar,
        [{ name: "要点数", labels: sl.labels, values: sl.values }],
        { x: 0.8, y: 1.7, w: 11.5, h: 4.5 });
    }
    if (sl.notes) slide.addNotes(String(sl.notes));
  }
  await pres.writeFile({ fileName: "report-pptxgenjs.pptx" });
}

/** Marp Markdown → HTML 预览（marp-cli 转 PPTX 需 Chromium，不部署）。 */
export function renderMarpPreview(markdown: string): string {
  const marp = new Marp({ html: true });
  return marp.render(markdown).html;
}
