/**
 * 会话 token 的存放与读取。§9.4。
 *
 * ## 为什么前端只需要这一半
 *
 * OAuth 那一半在服务端，而且是**客户端无关**的：`/api/auth/google/start` 带着一个
 * 白名单里的 `redirect_uri` 把浏览器送去 Google，`/api/auth/google/callback` 换码、
 * 落库、签一个会话 JWT，然后 302 回 `redirect_uri#token=…`。扩展用
 * `chrome.identity.launchWebAuthFlow` 消费同一组端点。看板要做的只是：把 fragment
 * 里的 token 收下、放好、之后每个请求带上。
 *
 * ## token 放 localStorage，不放 cookie
 *
 * 会话是 30 天，而扩展与看板共用同一套端点。**cookie 对扩展没用**（它从
 * `chrome-extension://` 发请求），于是选 cookie 就得让服务端同时支持两种凭证形式
 * ——两条认证路径意味着两处会漏。localStorage 的代价是 XSS 可读，而这个应用没有
 * 用户产生的富文本渲染面，权衡之后接受。
 *
 * ⚠️ **token 在 URL fragment 里，不在 query。** fragment 不会被浏览器发给任何
 * 服务端，也不进 Referer 与 nginx 访问日志。收下之后立刻用 `history.replaceState`
 * 抹掉它，免得留在浏览器历史里。
 */

const KEY = "bluebower.session";

export interface Session {
  token: string;
  /** epoch ms。服务端给的是 `expires_in` 秒，收下时换算成绝对时刻。 */
  expiresAt: number;
}

type Listener = () => void;
const listeners = new Set<Listener>();

function notify(): void {
  for (const fn of listeners) fn();
}

/** React 的 `useSyncExternalStore` 用。另一个标签页登录/登出也会触发。 */
export function subscribeSession(fn: Listener): () => void {
  listeners.add(fn);
  const onStorage = (e: StorageEvent) => {
    if (e.key === KEY || e.key === null) notify();
  };
  window.addEventListener("storage", onStorage);
  return () => {
    listeners.delete(fn);
    window.removeEventListener("storage", onStorage);
  };
}

let cached: Session | null | undefined;

/**
 * 当前会话，过期即视为没有。
 *
 * 结果缓存在模块里：`useSyncExternalStore` 的 `getSnapshot` 每次渲染都会调用，
 * 而每次都 `JSON.parse` 一遍会返回**新对象**，React 判定为「变了」→ 无限重渲染。
 */
export function loadSession(): Session | null {
  if (cached !== undefined) return cached;
  cached = read();
  return cached;
}

function read(): Session | null {
  const raw = localStorage.getItem(KEY);
  if (!raw) return null;
  try {
    const parsed = JSON.parse(raw) as Session;
    if (typeof parsed.token !== "string" || typeof parsed.expiresAt !== "number") return null;
    if (parsed.expiresAt <= Date.now()) {
      localStorage.removeItem(KEY);
      return null;
    }
    return parsed;
  } catch {
    // 手工改坏的、或旧版本写的格式。当成没登录，而不是让整个应用挂在解析上。
    localStorage.removeItem(KEY);
    return null;
  }
}

export function sessionToken(): string | null {
  return loadSession()?.token ?? null;
}

export function saveSession(token: string, expiresInSeconds: number): void {
  const session: Session = { token, expiresAt: Date.now() + expiresInSeconds * 1000 };
  localStorage.setItem(KEY, JSON.stringify(session));
  cached = session;
  notify();
}

let signedOutBecause: string | null = null;

/**
 * 上一次登出的原因。**只有「被服务端拒绝」值得解释** —— 主动点 Sign out 的人不需要
 * 被告知发生了什么，而 token 过期的人需要，否则他看到的是「我明明登过」。
 */
export function signOutReason(): string | null {
  return signedOutBecause;
}

export function clearSession(reason?: string): void {
  localStorage.removeItem(KEY);
  cached = null;
  signedOutBecause = reason ?? null;
  notify();
}

/** 登录入口。回跳地址必须在服务端的 `AUTH_REDIRECT_ALLOWLIST` 里。 */
export function signInUrl(apiBaseUrl: string): string {
  const redirect = `${window.location.origin}/auth/callback`;
  return `${apiBaseUrl}/api/auth/google/start?redirect_uri=${encodeURIComponent(redirect)}`;
}
