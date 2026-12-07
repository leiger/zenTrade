import type { NextConfig } from "next";

// 与 src/lib/backend-origin.ts 同一约定：API_URL 是 FastAPI 的绝对地址，可带或不带 /api 后缀
const backendOrigin = (process.env.API_URL?.trim() || 'http://127.0.0.1:8000')
  .replace(/\/$/, '')
  .replace(/\/api$/, '');

const nextConfig: NextConfig = {
  output: 'standalone',
  async rewrites() {
    return {
      beforeFiles: [],
      afterFiles: [],
      // fallback：Next 自己的 /api/auth/*、/api/quant/* Route Handler 优先，其余 /api/* 同源转发给 FastAPI，
      // 浏览器的 HttpOnly 会话 cookie 才能带到后端（生产环境由 Nginx 直接转发，走不到这里）
      fallback: [{ source: '/api/:path*', destination: `${backendOrigin}/api/:path*` }],
    };
  },
};

export default nextConfig;
