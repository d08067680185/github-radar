import { api } from "@/lib/api";
import { listOgImage, OG_SIZE, OG_ALT, OG_CONTENT_TYPE } from "@/lib/og";

// 全站默认 OG 图：首页及没有专属 OG 图的页面（trending/rising/insights 等）都继承它；
// repo/org/topic/category/lang/digest/list 各自有专属图会覆盖。
// 爬虫抓图不带 cookie，无法区分语言，故中英双语同框。
export const alt = OG_ALT;
export const size = OG_SIZE;
export const contentType = OG_CONTENT_TYPE;
// 项目约定：数据页一律 force-dynamic，避免构建期/空库期把兜底内容烤进缓存
export const dynamic = "force-dynamic";

export default async function Og() {
  let subtitle = "Discover great open-source projects";
  let chips: string[] = [];
  try {
    const [stats, top] = await Promise.all([api.stats(), api.top({ limit: 5 })]);
    subtitle = `${stats.projects.toLocaleString()} 个项目 · ${stats.languages} 种语言 · 每日更新`;
    chips = top.map((p) => p.full_name);
  } catch {
    /* 后端不可达时退回静态文案 */
  }
  return listOgImage({
    label: "Open Source Radar",
    title: "发现真正优秀的开源项目",
    subtitle,
    chips,
  });
}
