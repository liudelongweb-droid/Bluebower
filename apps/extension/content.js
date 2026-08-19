// 抓取当前房源详情页里的 hydration payload，交给 service worker 发走。
//
// **只读这一篇文档，绝不发请求到 REA。** 页面是服务端渲染的：markup 和
// `window.ArgonautExchange` 由同一次响应一起吐出来，所以要的东西已经在 DOM 里，
// 没有需要拦截的 XHR，也不需要注入到 MAIN world —— 内联 <script> 的 textContent
// 在 isolated world 直接读得到。
//
// 这里**不解析**。整段脚本文本原样送到后端，由 scripts/parse_rea_saved.py 那套
// 实测出来的逻辑去剥（三层嵌套的转义 JSON、价格取值顺序、media 的正确键路径）。
// 在 JS 里复制一份必然和 Python 那份漂移。

const ANCHOR = "window.ArgonautExchange=";

/** 找到写着 ArgonautExchange 的那个内联 <script>。 */
function findPayloadScript() {
  for (const node of document.querySelectorAll("script:not([src])")) {
    const text = node.textContent || "";
    if (text.includes(ANCHOR)) return text;
  }
  return null;
}

/** 从 URL 尾部取 listing id：`/property-house-vic-malvern+east-151772328`。 */
function listingIdFromUrl() {
  const match = location.pathname.match(/-(\d+)\/?$/);
  return match ? match[1] : null;
}

function capture() {
  // 这一行是排查的起点：页面控制台里看不到它，就说明 content script 根本没注入
  // —— 那是 manifest 的 matches 或扩展没加载的问题，跟解析无关。
  console.info("[bluebower] content script on", location.href);

  const script = findPayloadScript();
  if (!script) {
    const inline = document.querySelectorAll("script:not([src])").length;
    console.warn(`[bluebower] no ArgonautExchange (inline scripts: ${inline})`);
    chrome.runtime.sendMessage({ type: "bb:error", reason: "no-payload", url: location.href });
    return;
  }
  console.info(`[bluebower] payload found, ${script.length} chars — sending`);

  chrome.runtime.sendMessage({
    type: "bb:listing",
    url: location.href,
    listingId: listingIdFromUrl(),
    capturedAt: new Date().toISOString(),
    script,
  });
}

// 改完扩展代码但没点 ↻ 重新加载时，旧的 content script 还留在已打开的页面里，
// 它持有的 chrome.runtime 已经失效 —— 抛的是 "Extension context invalidated"。
// 不接住的话这个报错会盖住上面所有日志，看起来像是抓取逻辑坏了。
try {
  capture();
} catch (error) {
  console.warn("[bluebower] capture failed:", error.message);
}
