/** @type {import('next').NextConfig} */
const nextConfig = {
  reactStrictMode: true,
  output: "standalone", // 生产 Docker 用精简独立产物
  poweredByHeader: false, // 不暴露 x-powered-by: Next.js
  // 基础安全头（CSP 暂不加：主题脚本是内联的，上 CSP 需 nonce 改造）
  async headers() {
    return [
      {
        source: "/:path*",
        headers: [
          { key: "Strict-Transport-Security", value: "max-age=15552000" },
          { key: "X-Content-Type-Options", value: "nosniff" },
          { key: "X-Frame-Options", value: "SAMEORIGIN" },
          { key: "Referrer-Policy", value: "strict-origin-when-cross-origin" },
          { key: "Permissions-Policy", value: "camera=(), microphone=(), geolocation=()" },
        ],
      },
    ];
  },
  // 后端基址：服务端取数用
  env: {
    API_BASE: process.env.API_BASE || "http://127.0.0.1:8077",
    SITE_URL: process.env.SITE_URL || "http://localhost:3000",
  },
  // 代理到后端同域：RSS 源 + 浏览器侧的用户接口(登录/收藏/推荐)
  async rewrites() {
    const api = process.env.API_BASE || "http://127.0.0.1:8077";
    return [
      { source: "/feed/:path*", destination: `${api}/feed/:path*` },
      { source: "/proxy-api/:path*", destination: `${api}/api/:path*` },
      { source: "/proxy-admin/:path*", destination: `${api}/admin/:path*` },
      { source: "/proxy-status", destination: `${api}/status` },
    ];
  },
};
module.exports = nextConfig;
