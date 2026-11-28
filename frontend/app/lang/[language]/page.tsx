import type { Metadata } from "next";
import { api, PER_PAGE } from "@/lib/api";
import RankingList from "@/components/RankingList";
import JsonLd from "@/components/JsonLd";
import { itemListLd } from "@/lib/jsonld";
import Pagination from "@/components/Pagination";
import SortSelect from "@/components/SortSelect";
import { notFound, permanentRedirect } from "next/navigation";

/** 把 URL 里的语言名解析成库里的规范大小写（/lang/python → Python）。
 *  取不到语言列表时原样返回，避免后端抖动把页面打成 404。 */
async function resolveLang(raw: string): Promise<string | null> {
  try {
    const list = await api.languages();
    if (!list?.length) return raw;
    if (list.includes(raw)) return raw;
    return list.find((l) => l.toLowerCase() === raw.toLowerCase()) ?? null;
  } catch {
    return raw;
  }
}

// 动态渲染（仍为 SSR，SEO 不受影响）：避免构建期依赖 backend 在线做 SSG，
// 且页面读 cookie（i18n）与 ISR 静态化冲突会 500；后端榜单有 Redis 缓存撑性能
export const dynamic = "force-dynamic";

export async function generateMetadata({
  params,
}: {
  params: Promise<{ language: string }>;
}): Promise<Metadata> {
  const { language } = await params;
  const resolved = await resolveLang(decodeURIComponent(language));
  // 流式渲染下 notFound() 返回 200，未知语言要显式 noindex 防 soft-404 被收录
  if (resolved === null) return { title: "Not found", robots: { index: false } };
  const lang = resolved;
  const { getLocale } = await import("@/lib/i18n-server");
  const en = (await getLocale()) === "en";
  return {
    title: en ? `Top ${lang} open-source projects` : `${lang} 优秀开源项目榜`,
    description: en
      ? `Top ${lang} open-source projects ranked by composite score, updated daily.`
      : `综合评分排序的 ${lang} 优秀开源项目榜单，每日更新。`,
  };
}

export default async function LanguagePage({
  params,
  searchParams,
}: {
  params: Promise<{ language: string }>;
  searchParams: Promise<{ page?: string; sort?: string }>;
}) {
  const { language } = await params;
  const raw = decodeURIComponent(language);
  const resolved = await resolveLang(raw);
  if (resolved === null) notFound();
  const sp = await searchParams;
  if (resolved !== raw) {
    const qs = new URLSearchParams(Object.entries(sp).filter(([, v]) => typeof v === "string") as [string, string][]).toString();
    permanentRedirect(`/lang/${encodeURIComponent(resolved)}${qs ? `?${qs}` : ""}`);
  }
  const lang = resolved;
  const page = Math.max(1, Number(sp.page) || 1);
  const sort = sp.sort || "score";
  const { getLocale } = await import("@/lib/i18n-server");
  const en = (await getLocale()) === "en";
  const { items, total } = await api.topPaged({
    language: lang,
    sort,
    limit: PER_PAGE,
    offset: (page - 1) * PER_PAGE,
  });
  const SITE = process.env.SITE_URL || "https://radar.mxzshs.com";
  return (
    <>
      <JsonLd data={itemListLd(items, { name: `${lang}`, baseUrl: SITE, startRank: (page - 1) * PER_PAGE })} />
      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 12, flexWrap: "wrap" }}>
        <h1 className="page-title">{en ? `Top ${lang} projects` : `${lang} 优秀开源项目`}</h1>
        <SortSelect current={sort} />
      </div>
      <p className="page-sub">{en ? `${lang} projects ranked by composite score.` : `按综合评分排序的 ${lang} 项目。`}</p>
      <RankingList projects={items} metric="score" startRank={(page - 1) * PER_PAGE} />
      <Pagination total={total} page={page} basePath={`/lang/${encodeURIComponent(lang)}`} query={sort !== "score" ? { sort } : {}} />
    </>
  );
}
