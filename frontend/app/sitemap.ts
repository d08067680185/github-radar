import type { MetadataRoute } from "next";
import { api } from "@/lib/api";

const SITE = process.env.SITE_URL || "http://localhost:3000";

type Entry = MetadataRoute.Sitemap[number];

// 每条 URL 带 hreflang 备用链接：中文走规范路径、英文走 /en 前缀，
// 让搜索引擎把 / 与 /en/* 识别为同一内容的两种语言版本。
function entry(
  path: string,
  opts: { lastModified: Date; changeFrequency: Entry["changeFrequency"]; priority: number },
): Entry {
  const enPath = path === "/" ? "/en" : `/en${path}`;
  return {
    url: `${SITE}${path}`,
    lastModified: opts.lastModified,
    changeFrequency: opts.changeFrequency,
    priority: opts.priority,
    alternates: { languages: { zh: `${SITE}${path}`, en: `${SITE}${enPath}` } },
  };
}

export default async function sitemap(): Promise<MetadataRoute.Sitemap> {
  const now = new Date();
  const staticPages: MetadataRoute.Sitemap = [
    entry("/", { lastModified: now, changeFrequency: "daily", priority: 1 }),
    entry("/trending", { lastModified: now, changeFrequency: "daily", priority: 0.9 }),
    entry("/categories", { lastModified: now, changeFrequency: "weekly", priority: 0.7 }),
    entry("/languages", { lastModified: now, changeFrequency: "weekly", priority: 0.7 }),
    entry("/digest", { lastModified: now, changeFrequency: "weekly", priority: 0.7 }),
    entry("/topics", { lastModified: now, changeFrequency: "weekly", priority: 0.7 }),
    entry("/rising", { lastModified: now, changeFrequency: "daily", priority: 0.7 }),
    entry("/picks", { lastModified: now, changeFrequency: "weekly", priority: 0.7 }),
    entry("/insights", { lastModified: now, changeFrequency: "weekly", priority: 0.6 }),
    entry("/map", { lastModified: now, changeFrequency: "weekly", priority: 0.5 }),
    entry("/about", { lastModified: now, changeFrequency: "monthly", priority: 0.4 }),
  ];

  try {
    const [langs, cats, repos, digests, topicList] = await Promise.all([
      api.languages(),
      api.categories(),
      api.sitemapRepos(),
      api.digestArchive().catch(() => []),
      api.topics(60).catch(() => []),
    ]);
    const topicPages: MetadataRoute.Sitemap = topicList.map((tp) =>
      entry(`/topic/${encodeURIComponent(tp.slug)}`, { lastModified: now, changeFrequency: "weekly", priority: 0.5 }),
    );
    // 周报一经存档不再变化：lastmod 用其周日期
    const digestPages: MetadataRoute.Sitemap = digests.map((d) =>
      entry(`/digest/${d.week_date}`, { lastModified: new Date(d.week_date), changeFrequency: "yearly", priority: 0.4 }),
    );
    const langPages: MetadataRoute.Sitemap = langs.map((l) =>
      entry(`/lang/${encodeURIComponent(l)}`, { lastModified: now, changeFrequency: "daily", priority: 0.6 }),
    );
    const catPages: MetadataRoute.Sitemap = cats.map((c) =>
      entry(`/category/${c.slug}`, { lastModified: now, changeFrequency: "daily", priority: 0.6 }),
    );
    // 全量项目详情页（原先只收前 200 个）；lastmod 取真实 push/采集时间，
    // 让搜索引擎按真实变化重抓。按综合分降序，前 500 个优先级略高。
    const ownerLast = new Map<string, Date>();
    const ownerCount = new Map<string, number>();
    const repoPages: MetadataRoute.Sitemap = repos.map((r, i) => {
      const lm = r.lastmod ? new Date(r.lastmod) : now;
      const owner = r.full_name.split("/")[0];
      ownerCount.set(owner, (ownerCount.get(owner) ?? 0) + 1);
      const prev = ownerLast.get(owner);
      if (!prev || lm > prev) ownerLast.set(owner, lm);
      return entry(`/repo/${r.full_name}`, {
        lastModified: lm, changeFrequency: "weekly", priority: i < 500 ? 0.6 : 0.4,
      });
    });
    // 只收录有 ≥2 个上榜项目的组织：单项目组织页与项目详情页内容几乎重复，属于单薄页
    const orgPages: MetadataRoute.Sitemap = [...ownerLast.entries()]
      .filter(([owner]) => (ownerCount.get(owner) ?? 0) >= 2)
      .map(([owner, lm]) =>
      entry(`/org/${encodeURIComponent(owner)}`, { lastModified: lm, changeFrequency: "weekly", priority: 0.3 }),
    );
    return [...staticPages, ...langPages, ...catPages, ...repoPages, ...orgPages, ...digestPages, ...topicPages];
  } catch {
    return staticPages;
  }
}
