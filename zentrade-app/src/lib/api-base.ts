/**
 * 浏览器端 API 基址。
 *
 * 默认同源 `/api`：会话 JWT 存在 HttpOnly cookie 里，JS 读不到，只有同源请求会自动带上它。
 * 生产由 Nginx 把 /api/ 转给 FastAPI；本地开发由 next.config.ts 的 rewrites 转发。
 * 把 NEXT_PUBLIC_API_URL 设成跨域绝对地址会让请求不带 cookie，后端一律 401。
 */
const DEFAULT_API_BASE = '/api';

/**
 * Dev fix: browser may resolve `localhost` to IPv6 (::1) while uvicorn binds 127.0.0.1 → fetch fails.
 * Relative bases (e.g. /api) are unchanged for reverse-proxy / Docker browser setups.
 */
export function normalizeBrowserApiBase(raw: string): string {
  const b = raw.trim().replace(/\/$/, '');
  if (!b) return DEFAULT_API_BASE;
  if (!/^https?:\/\//i.test(b)) return b;
  try {
    const u = new URL(b);
    if (u.hostname === 'localhost' || u.hostname === '::1') {
      u.hostname = '127.0.0.1';
    }
    return u.toString().replace(/\/$/, '');
  } catch {
    return b;
  }
}

export const API_BASE = normalizeBrowserApiBase(
  process.env.NEXT_PUBLIC_API_URL || DEFAULT_API_BASE,
);

/** WebSocket 地址（仅浏览器端调用）：相对基址按当前页面的协议与主机补全，握手同样带会话 cookie。 */
export function apiWebSocketUrl(path: string): string {
  if (/^https?:\/\//i.test(API_BASE)) {
    return `${API_BASE.replace(/^http/i, 'ws')}${path}`;
  }
  const scheme = window.location.protocol === 'https:' ? 'wss' : 'ws';
  return `${scheme}://${window.location.host}${API_BASE}${path}`;
}
