// 抓取当前房源详情页的 hydration payload，并跟踪 REA 自己的收藏状态。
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

// REA 的收藏按钮。**认 aria-label，不认 class** —— 页面上那几个 class
// （`iqdgrg` / `kypfbP`）是 styled-components 的构建哈希，每次发版都会变；
// `save-listing__button` 看着稳定些，但它和哈希类混在同一个 class 列表里，
// 谁先失效无从判断。aria-label 是给读屏软件的语义，改它等于改无障碍行为。
const SAVE_BUTTON = 'button[aria-label="Save property"], button[aria-label="Unsave property"]';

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

function baseMessage() {
  return {
    url: location.href,
    listingId: listingIdFromUrl(),
    capturedAt: new Date().toISOString(),
  };
}

// ────────────────────────────────────────────────────────────── 浏览快照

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
  chrome.runtime.sendMessage({ type: "bb:listing", ...baseMessage(), script });
}

// ────────────────────────────────────────────────────────────── 收藏状态

/** 按钮写着 "Unsave" ⇒ 这条**当前是收藏着的**。 */
function isSaved(button) {
  return (button.getAttribute("aria-label") || "").toLowerCase().startsWith("unsave");
}

/** 最近一次真实用户手势的时刻。见 `watchSaveState` 里的水合竞态。 */
let lastGesture = 0;
const GESTURE_WINDOW_MS = 5000;

for (const type of ["pointerdown", "keydown"]) {
  // 捕获阶段：REA 的处理器会 stopPropagation，冒泡阶段收不全。
  document.addEventListener(type, () => (lastGesture = Date.now()), true);
}

/**
 * 跟踪收藏状态的**翻转**，而不是监听点击。
 *
 * 三个理由，每一个单独都足以否掉 click 监听：
 *
 *   1. 同一个按钮点第二下是**取消**收藏。只看点击分不出这两件事。
 *   2. 收藏要走一个弹窗：点星 → 选收藏夹 → 点 Done 才真正生效，中途可以放弃。
 *      按点击算会把放弃掉的也收进来。未登录 REA 时点它弹的是登录框，同理。
 *   3. 在别处（列表页、"我的收藏"）改过状态后回到这一页，没有任何点击发生，
 *      但状态已经变了。只有读 DOM 才知道。
 *
 * ⚠️ **翻转本身不足以判断是不是用户干的** —— 这是实测踩到的。
 *
 *   已收藏的房源，首屏渲染出来的按钮是 `Save property`：文档由服务端渲染，
 *   而服务端不知道**你**收藏过什么。页面加载约一秒后，REA 的客户端拉到你的
 *   收藏列表，才把它改成 `Unsave property`。
 *
 *   于是每打开一个已收藏的房源，都会看到一次"从未收藏翻到已收藏" —— 与用户
 *   真的点了收藏在 DOM 上完全一样。实测日志里这条比浏览快照晚 1 秒到达，
 *   而整场没有出现过一条 on-load，正是这个原因。
 *
 *   所以用**最近是否有真实手势**来分辨：水合翻转前面没有任何 pointerdown /
 *   keydown，用户操作前面必然有（Done 那一下就是）。分不清的代价是把一次
 *   on-load 记成 user-action；不分的代价是每个已收藏房源都被记成"刚刚收藏"。
 */
function watchSaveState() {
  let known = null;
  let queued = false;

  const check = () => {
    queued = false;
    const button = document.querySelector(SAVE_BUTTON);
    if (!button) return; // 按钮还没渲染出来，等下一次 mutation
    const saved = isSaved(button);
    if (saved === known) return;

    const first = known === null;
    known = saved;
    if (saved) {
      // 首次读到就是收藏态 = 装扩展之前就收过；此外只有紧跟着手势的翻转才算
      // 用户操作，其余是 REA 客户端补上收藏状态（见上面的 ⚠️）。
      const byUser = !first && Date.now() - lastGesture < GESTURE_WINDOW_MS;
      const trigger = byUser ? "user-action" : "on-load";
      const script = findPayloadScript();
      console.info(`[bluebower] saved on REA (${trigger})`);
      chrome.runtime.sendMessage({
        type: "bb:favorite",
        state: "saved",
        trigger,
        ...baseMessage(),
        script,
      });
    } else if (!first) {
      // 取消收藏不带 payload —— 它是一条状态变更，不是一份快照。
      console.info("[bluebower] unsaved on REA");
      chrome.runtime.sendMessage({ type: "bb:favorite", state: "unsaved", ...baseMessage() });
    }
  };

  /** 合并成一帧一次。REA 的页面在加载期每秒产生成百上千次 mutation，
   *  逐条跑 querySelector 是白烧 CPU；状态翻转晚一帧没有任何影响。 */
  const schedule = () => {
    if (queued) return;
    queued = true;
    requestAnimationFrame(check);
  };

  check();
  new MutationObserver(schedule).observe(document.body, {
    subtree: true,
    childList: true,
    attributes: true,
    // 只关心这一个属性。不加过滤的话每次 React 改 class/style 都会唤醒我们。
    attributeFilter: ["aria-label"],
  });
}

// 改完扩展代码但没点 ↻ 重新加载时，旧的 content script 还留在已打开的页面里，
// 它持有的 chrome.runtime 已经失效 —— 抛的是 "Extension context invalidated"。
// 不接住的话这个报错会盖住上面所有日志，看起来像是抓取逻辑坏了。
try {
  capture();
  watchSaveState();
} catch (error) {
  console.warn("[bluebower] capture failed:", error.message);
}
