// 转发抓取结果；以及 Google 登录。
//
// **为什么 fetch 必须在这里而不在 content script 里**：content script 的 fetch
// 走页面的 origin，发去 127.0.0.1 是跨域请求，会被 CORS 拦。service worker 的
// fetch 用扩展自己的身份，对 host_permissions 里列出的主机不受 CORS 约束 ——
// 于是后端不用为了这个开 CORS，design.md §9.2「前后端同源、不配 CORS」保持不变。

const RECEIVER = "http://127.0.0.1:8848/ingest"; // 开发期接收器（scripts/ingest_dev_server.py）
const API = "http://localhost:8000/api";

// `https://<扩展 id>.chromiumapp.org/cb`。这个地址必须原样出现在后端的
// AUTH_REDIRECT_ALLOWLIST 里 —— 白名单是精确匹配，理由见 auth.py::check_redirect。
const REDIRECT_URI = chrome.identity.getRedirectURL("cb");

/** 角标是唯一的反馈渠道 —— 没有它，失败是完全无声的。 */
function badge(tabId, text, color) {
  const target = tabId === undefined ? {} : { tabId };
  chrome.action.setBadgeText({ ...target, text });
  chrome.action.setBadgeBackgroundColor({ ...target, color });
}

// ────────────────────────────────────────────────────────────── 登录

async function storedToken() {
  const { bbToken } = await chrome.storage.local.get("bbToken");
  return bbToken ?? null;
}

/**
 * 走一趟 Google。
 *
 * 打开的**不是** Google 而是我们自己的 /auth/google/start —— client secret 只存在
 * 服务端，Google 那边也只需登记一个重定向地址。整个往返由 Chrome 托管：它认得
 * chromiumapp.org 这个地址，一旦服务端 302 到那里就把窗口关掉并把完整 URL 交回来。
 */
async function login() {
  const url = `${API}/auth/google/start?redirect_uri=${encodeURIComponent(REDIRECT_URI)}`;
  const landed = await chrome.identity.launchWebAuthFlow({ url, interactive: true });

  // token 在 fragment 里，不在 query 里 —— fragment 不会被浏览器发去任何服务端，
  // 也不进 Referer 与访问日志。
  const params = new URLSearchParams(new URL(landed).hash.slice(1));
  const token = params.get("token");
  if (!token) throw new Error("callback carried no token");
  await chrome.storage.local.set({ bbToken: token });
  return token;
}

/** 用 token 换回"我是谁"。登录成功与否以这一步为准，不以拿到 token 为准。 */
async function whoami(token) {
  const response = await fetch(`${API}/auth/me`, {
    headers: { Authorization: `Bearer ${token}` },
  });
  if (response.status === 401) {
    // 会话过期或账号被删。清掉本地 token，下一次点击就是一次干净的重新登录。
    await chrome.storage.local.remove("bbToken");
    throw new Error("session rejected — signed out");
  }
  if (!response.ok) throw new Error(`/auth/me returned ${response.status}`);
  return response.json();
}

// 点扩展图标 = 登录（已登录则显示当前账号）。
chrome.action.onClicked.addListener(async (tab) => {
  badge(tab?.id, "...", "#64748b");
  try {
    const me = await whoami((await storedToken()) ?? (await login()));
    console.info("[bluebower] signed in as", me.email);
    badge(tab?.id, "OK", "#16a34a");
  } catch (error) {
    console.warn("[bluebower] sign-in failed:", error.message);
    badge(tab?.id, "!", "#dc2626");
  }
});

// 装好/重载时打一行，省得为了查扩展 id 去翻 chrome://extensions。
chrome.runtime.onInstalled.addListener(() => {
  console.info("[bluebower] add this to AUTH_REDIRECT_ALLOWLIST:", REDIRECT_URI);
});

// ────────────────────────────────────────────────────────────── 抓取转发

// 抓取消息的三种形态与它们的角标。收藏用 ★ 而不是同一个 OK —— 浏览快照每开一页
// 都会发一条，收藏是用户的一次明确动作，两者在工具栏上必须一眼分得开。
const KINDS = {
  "bb:listing": { badge: "OK", color: "#16a34a" },
  "bb:favorite": { badge: "★", color: "#ca8a04" },
};

chrome.runtime.onMessage.addListener((message, sender) => {
  const tabId = sender.tab?.id;

  if (message.type === "bb:error") {
    badge(tabId, "!", "#b45309");
    console.warn("[bluebower] no payload on", message.url);
    return;
  }
  const kind = KINDS[message.type];
  if (!kind) return;

  badge(tabId, "...", "#64748b");
  (async () => {
    // 开发期接收器还不校验身份，但 token 现在就带上：等 ingest 端点搬进 API，
    // 只需要改 URL，不用再动这条链路。
    const token = await storedToken();
    const headers = { "Content-Type": "application/json" };
    if (token) headers.Authorization = `Bearer ${token}`;

    const response = await fetch(RECEIVER, {
      method: "POST",
      headers,
      body: JSON.stringify(message),
    });
    const body = await response.json().catch(() => ({}));
    if (!response.ok || body.ok === false) {
      badge(tabId, "!", "#dc2626");
      console.warn("[bluebower] rejected:", body.error || response.status);
      return;
    }
    badge(tabId, kind.badge, kind.color);
    console.info("[bluebower] %s:", body.recorded ?? "captured", body.address ?? message.url);
  })().catch((error) => {
    // 接收器没起来就是这一条。不重试：下次刷新页面自然会再发一次。
    badge(tabId, "!", "#dc2626");
    console.warn("[bluebower] receiver unreachable:", error.message);
  });
});
