// 页面里的抓取逻辑：读当前房源的数据，跟踪 REA 自己的收藏状态。
//
// **收藏动作看请求，不看 DOM。** 页面自己发的 `addToCollection` /
// `removeFromCollection` mutation 由 inject.js 旁路读到（见那边的说明）——
// 它只在服务端真的记下这次收藏时才发出，带着 listingId，详情页与结果页发的是
// 同一个。于是**收藏这条路不再需要区分页面形态**。
//
// DOM 那条只剩一件事：「我来的时候它就已经收藏着」。那种情况没有 mutation
// 可看（收藏发生在装扩展之前，或在别的标签页里），只能读按钮状态。
//
// **只读这个页面已经有的东西，绝不发请求到 REA。** 数据有两个来源，对应两种进入
// 房源页的方式：
//
//   整页加载   服务端渲染的文档里内联着 `window.ArgonautExchange` —— 直接从 DOM 读
//   站内跳转   URL 变了但文档没换，新房源的数据是页面自己 fetch 回来的 ——
//              由 inject.js 在 MAIN world 里旁路观察，postMessage 过来
//
// 第二条是主要路径：从搜索结果页点进详情走的就是它。只做第一条的话，用户正常浏览
// 时**什么都抓不到**，而且是完全静默的。
//
// 这里**不解析**。payload 原样送到后端，由 `bluebower_collector.rea_payload` 那套
// 实测出来的逻辑去读（价格取值顺序、`media.images` 才是正确的键路径、区间取中值）。
// 唯一在 JS 里做的判断是"这份响应是不是房源详情"—— 那是路由决策，不是解析，而且
// 没有别的地方可以问。

const ANCHOR = "window.ArgonautExchange=";
const CHANNEL = "bluebower:payload";
const COLLECTION_CHANNEL = "bluebower:collection";

// REA 的收藏按钮。**认 aria-label，不认 class** —— 页面上那几个 class
// （`iqdgrg` / `kypfbP`）是 styled-components 的构建哈希，每次发版都会变。
// aria-label 是给读屏软件的语义，改它等于改无障碍行为。
//
// ⚠️ **详情页与结果页的措辞不一样**，这是实测出来的：
//
//   详情页   未收藏 `Save property`   已收藏 `Unsave property`  （动词，"点它会取消"）
//   结果页   未收藏 `Save property`   已收藏 `Saved property`   （状态，"已经收了"）
//
// 漏掉 `Saved property` 的后果不是报错，是**整张卡片从选择器里消失** ——
// 收藏之后按钮不再匹配，`querySelectorAll` 返回的集合里没有它，于是"状态翻转"
// 无从观察，一切静默。实测就是这样：点了收藏，service worker 里什么都没有。
const SAVED_LABELS = new Set(["unsave property", "saved property"]);
const UNSAVED_LABELS = new Set(["save property"]);
const SAVE_BUTTON = [...SAVED_LABELS, ...UNSAVED_LABELS]
  .map((label) => `button[aria-label="${label}" i]`)
  .join(", ");

/**
 * 从**详情页**的 URL 取 listing id：`/property-house-vic-malvern+east-151772328`。
 * 不是详情页就返回 null —— 这个返回值同时用来判断"现在在哪种页面上"。
 *
 * ⚠️ **路径必须以 `/property-` 开头，不能只看结尾的数字。** 搜索结果页的 URL 长这样：
 *
 *     /buy/property-house-with-3-bedrooms-…-in-glen+iris,+vic+3146/list-1
 *                                                                  ^^^^^^
 *
 * 结尾那个 `list-1` 会被"取末尾数字"的正则认成 id `1`，于是结果页被当成详情页，
 * 卡片那条路一次都不会被调用 —— 而且完全静默：点收藏什么都不发生，日志里也没有
 * 任何错误。实测就是这么丢掉的。
 */
function listingIdFromUrl() {
  // **取最后一段来判断**，而不是要求整条路径以 `/property-` 开头 —— 已售房源的
  // 详情页多了一层前缀：`/sold/property-house-vic-glen+iris-150749600`。
  //
  // ⚠️ 认不出它的后果全是静默的：`reportView` 不触发（没有浏览事件）、拦到的
  // payload 被丢掉（handler 拿它与当前 URL 比）、收藏时判不出手上的数据属于谁。
  // 实测就是这样 —— 已售房源只能靠"文档恰好就是这一条"侥幸落库。
  const last = location.pathname.replace(/\/$/, "").split("/").pop() || "";
  const match = last.match(/^property-[^/]*-(\d+)$/);
  return match ? match[1] : null;
}

/** 本脚本注入那一刻的房源 id。此刻 URL 与内联 payload 必然是同一条。 */
const DOCUMENT_LISTING_ID = listingIdFromUrl();

/**
 * 当前这条房源的数据从哪来。
 *
 * `payload` 非空 = 站内跳转，数据是拦到的；为空则回落到文档里的内联脚本。
 * `listingId` 是这份数据属于谁 —— 与当前 URL 对不上就什么都不发。
 */
const source = { listingId: DOCUMENT_LISTING_ID, payload: null };

/** 已经上报过浏览的那条房源。站内 A→B→A 会记三次，是对的。 */
let lastViewed = null;

/** 找到写着 ArgonautExchange 的那个内联 <script>。 */
function findPayloadScript() {
  for (const node of document.querySelectorAll("script:not([src])")) {
    const text = node.textContent || "";
    if (text.includes(ANCHOR)) return text;
  }
  return null;
}

/** 当前 URL 的房源，我们手上有没有它的数据。 */
function haveDataForCurrentListing() {
  const id = listingIdFromUrl();
  return id !== null && id === source.listingId;
}

/** 观察者，`stop()` 要用它。 */
let observer = null;

/**
 * 扩展还在不在。
 *
 * ⚠️ 开发期点 ↻ 重载扩展后，**已经打开的页面里那份旧 content script 不会被卸载**，
 * 但它持有的 `chrome.runtime` 已经失效。MutationObserver 还在跑，于是每次 DOM 变动
 * 都抛一次 `Extension context invalidated` —— 页面控制台被刷满，真正的日志全被淹没，
 * `chrome://extensions` 上也会挂一片红色错误。
 *
 * 用 `chrome.runtime?.id` 判活：上下文失效后它是 undefined，而读它本身也可能抛，
 * 所以整个包在 try 里。
 */
function extensionAlive() {
  try {
    return Boolean(chrome.runtime?.id);
  } catch {
    return false;
  }
}

/** 收手：断开观察者，不再发任何消息。 */
function stop(reason) {
  observer?.disconnect();
  observer = null;
  console.info("[bluebower] stopped —", reason);
}

/**
 * 组装消息里数据的那一半 —— **必须确认这份数据属于哪条房源**。
 *
 * ⚠️ 这里曾经不问归属，后果是一次 409：站内跳转时 URL 变了、文档没换，于是上一条
 * 房源的数据被配上了新 URL 送出去，服务端那道
 * `URL says A, payload says B` 是最后一道拦网。**客户端本来就知道答案**，不该让
 * 服务端去拒绝 —— 拒绝掉的那次收藏就丢了。
 *
 * 两个来源各有各的归属：
 *
 *   拦到的 payload   `source.listingId` 记着它属于谁（接收时与 URL 核对过）
 *   内联脚本         属于**文档**那条房源。详情文档只对 `DOCUMENT_LISTING_ID`
 *                    那一条有效；结果页文档（`DOCUMENT_LISTING_ID` 为 null）里有
 *                    几十条，由服务端按 id 挑
 *
 * 都对不上就返回 null —— 调用方据此发一条不带 payload 的消息（收藏那条路），
 * 或者干脆不发（浏览那条路）。
 */
function dataFields(listingId) {
  if (source.payload && source.listingId === listingId) return { payload: source.payload };
  if (DOCUMENT_LISTING_ID === null || DOCUMENT_LISTING_ID === listingId) {
    const script = findPayloadScript();
    if (script) return { script };
  }
  return null;
}

function baseMessage() {
  return {
    url: location.href,
    listingId: listingIdFromUrl(),
    capturedAt: new Date().toISOString(),
  };
}

// ────────────────────────────────────────────────────────────── 浏览

function reportView() {
  if (!haveDataForCurrentListing()) return;
  if (source.listingId === lastViewed) return; // 同一条房源的重复响应，不重复计次
  const data = dataFields(source.listingId);
  if (!data) return;
  lastViewed = source.listingId;
  chrome.runtime.sendMessage({ type: "bb:listing", ...baseMessage(), ...data });
}

// ────────────────────────────────────────────────────────────── 收藏状态

/**
 * 这条**当前**是不是收藏着的。
 *
 * 精确匹配整个 label，不用 `startsWith` —— `Save property`（未收藏）与
 * `Saved property`（已收藏）只差一个字母，前缀判断会把两者判成同一档。
 * 认不出的 label 一律当作未收藏：宁可漏一次收藏，也不能凭一个没见过的措辞
 * 断言"用户收藏了"。
 */
function isSaved(button) {
  return SAVED_LABELS.has((button.getAttribute("aria-label") || "").toLowerCase());
}

/** requestAnimationFrame 合帧用。 */
let queued = false;

// ──────────────────────────────────────────── 收藏动作（GraphQL mutation）

/**
 * 页面自己发出的 `addToCollection` / `removeFromCollection` —— **用户真的收藏了**。
 *
 * 这是收藏动作的**唯一**上报路径。DOM 那条只剩「我来的时候它就已经收藏着」，
 * 因为那种情况没有 mutation 可看（收藏发生在装扩展之前，或在别的标签页里）。
 *
 * 两件事 mutation 天然解决、DOM 永远解决不了：
 *   · 弹窗里点了 Done 才发 —— 中途放弃、未登录弹登录框都不会发
 *   · 页面加载时把已收藏状态补进 DOM 的那次翻转不会发
 *
 * payload 按页面形态取：详情页用当前房源的数据，结果页把整篇内联脚本送过去由
 * 服务端按 id 挑（与 `checkSavedOnLoad` 同一套理由）。**取消收藏不需要 payload**。
 */
function reportCollection(state, listingId) {
  const base = { url: location.href, listingId, capturedAt: new Date().toISOString() };

  if (state === "unsaved") {
    console.info("[bluebower] unsaved on REA (mutation)", listingId);
    chrome.runtime.sendMessage({ type: "bb:favorite", state: "unsaved", ...base });
    return;
  }

  // `dataFields` 只在这份数据确实属于 listingId 时才给东西 —— 见它的说明。
  const data = dataFields(listingId);
  if (!data) {
    // 收藏发生在一个没有房源数据的页面上（「我的收藏」、推荐位、翻页之后 id 不在
    // 当前文档里）。**照发** —— 收藏这个动作本身是明确的，缺的只是那份 payload，
    // 而库里多半已经有这条房源（你之前打开过它的详情页）。
    //
    // 后端在房源已知时只记收藏，未知时回 422 并说清楚该怎么办；扩展这边不做这个
    // 判断，因为「库里有没有」只有后端知道。
    console.info("[bluebower] saved on REA (mutation, no payload on this page)", listingId);
    chrome.runtime.sendMessage({
      type: "bb:favorite",
      state: "saved",
      trigger: "user-action",
      ...base,
    });
    return;
  }
  console.info("[bluebower] saved on REA (mutation)", listingId);
  chrome.runtime.sendMessage({
    type: "bb:favorite",
    state: "saved",
    trigger: "user-action",
    ...base,
    ...data,
  });
}

window.addEventListener("message", (event) => {
  if (event.source !== window || event.data?.channel !== COLLECTION_CHANNEL) return;
  if (!extensionAlive()) return stop("the extension was reloaded; refresh the page");
  const { state, listingId } = event.data;
  if (!state || !listingId) return;
  // on-load 扫描的缓存要跟着更新，否则下一帧会把这次变化再报一遍。
  cardState.set(String(listingId), state === "saved");
  reportCollection(state, String(listingId));
});

// ────────────────────────────────────────────────────────── 搜索结果页的收藏

/** 每张卡片上一次读到的收藏状态。`listingId → 是否收藏着`。 */
const cardState = new Map();

/**
 * 从收藏按钮往上找出它属于哪条房源。
 *
 * 卡片上没有任何写着 id 的属性，但**一定有一个指向详情页的链接** —— 那是卡片的
 * 全部意义。所以顺着 DOM 往上找最近的 `a[href*="/property-"]`，从 URL 尾部取 id。
 *
 * 用链接而不是 class：卡片的 class 是 styled-components 的构建哈希，每次发版都变；
 * 而"卡片里有一个通往这条房源的链接"是这个页面存在的前提。
 */
function listingIdForCard(button) {
  for (let node = button; node && node !== document.body; node = node.parentElement) {
    const link = node.querySelector?.('a[href*="/property-"]');
    const match = link?.getAttribute("href")?.match(/-(\d+)(?:\?|#|\/?$)/);
    if (match) return match[1];
  }
  return null;
}

/**
 * 扫一遍页面上所有收藏按钮，报「**我来的时候它就已经收藏着**」。
 *
 * ⚠️ **列表页的盲区曾经是真金白银的代价。** 在这里取消收藏，库里那条会一直是
 * `active`，队列里那条照跑照花钱，看板显示的清单是错的。实测一次：用户取消了 5 条，
 * 我们只收到 1 条 —— 另外 4 条都是在列表页点的。
 *
 * 收藏与取消的处理**不对称**，因为代价不对称：
 *
 *   取消  只要 id，不需要任何房源数据 —— 无条件上报
 *   收藏  需要房源数据。结果页的 payload 够用（实测文案 24/24、地块 24/24、
 *         价格 23/24），**唯独没有坐标**（0/24），由 worker 的补全步骤地理编码补上
 *
 * 发送时把整篇结果页的内联脚本一起送出去，由服务端按 id 挑出那一条 —— **不在 JS
 * 里解析**，且只有被点的那一条会入库。整页收下来就是在建 REA 的房源库副本。
 */
function checkSavedOnLoad() {
  for (const button of document.querySelectorAll(SAVE_BUTTON)) {
    // 卡片上取不到 id 就回落到 URL —— 详情页只有一个收藏按钮，且它属于当前 URL
    // 那条房源。**这一句就是「两种页面合成一条路」的全部代价。**
    const listingId = listingIdForCard(button) || listingIdFromUrl();
    if (!listingId) continue;

    const saved = isSaved(button);
    const previous = cardState.get(listingId);
    if (saved === previous) continue;
    const first = previous === undefined;
    cardState.set(listingId, saved);

    const base = {
      url: location.href,
      listingId,
      capturedAt: new Date().toISOString(),
    };

    if (!saved) {
      // 首次读到就是未收藏 = 本来就没收藏，不是一次取消。
      if (first) continue;
      console.info("[bluebower] unsaved on REA (DOM)", listingId);
      chrome.runtime.sendMessage({ type: "bb:favorite", state: "unsaved", ...base });
      continue;
    }

    if (!first) continue; // 当场收藏走 mutation 那条路，见 `reportCollection`
    // 这条路**必须有 payload**：它报的是"装扩展之前就收藏着"，那条房源库里多半
    // 还没有。而 `dataFields` 只在数据确实属于它时才给 —— 站内跳转后的过期文档
    // 到不了这里（那正是 409 的来源）。
    const data = dataFields(listingId);
    if (!data) continue;
    console.info("[bluebower] already saved on REA (on-load)", listingId);
    chrome.runtime.sendMessage({
      type: "bb:favorite",
      state: "saved",
      trigger: "on-load",
      ...base,
      ...data,
    });
  }
}

/** 合并成一帧一次。REA 的页面在加载期每秒产生成百上千次 mutation，
 *  逐条跑 querySelector 是白烧 CPU；状态翻转晚一帧没有任何影响。 */
function onFrame() {
  queued = false;
  if (!extensionAlive()) return stop("the extension was reloaded; refresh the page");
  // **不再按页面形态分流。** 收藏动作全部走 mutation（`reportCollection`），
  // 这里只剩「已经收藏着的有哪些」，而那件事在详情页与结果页是同一个问题：
  // 扫所有收藏按钮，取它们各自的房源 id。
  checkSavedOnLoad();
}

function scheduleCheck() {
  if (queued) return;
  queued = true;
  requestAnimationFrame(onFrame);
}

// ────────────────────────────────────────────────────────────── 站内跳转

window.addEventListener("message", (event) => {
  // 只收本页面 MAIN world 发来的。iframe 里的广告脚本 source 不是 window。
  if (event.source !== window || event.data?.channel !== CHANNEL) return;
  // inject.js 是页面世界的脚本，重载扩展杀不死它 —— 消息会一直来。
  if (!extensionAlive()) return stop("the extension was reloaded; refresh the page");

  const payload = event.data.payload;
  const id = payload?.details?.listing?.id;
  if (!id) return;

  // 拦到的响应可能属于用户刚离开的那条房源（请求发出后又点了别处）。
  // 与当前 URL 对不上就丢掉 —— 宁可少记一次，也不能把 A 的数据配上 B 的 URL。
  if (String(id) !== listingIdFromUrl()) return;

  if (source.listingId !== String(id)) {
    source.listingId = String(id);
    source.payload = payload;
    // 换房源了 —— on-load 的判定按房源 id 缓存在 cardState 里，不必重置。
    console.info("[bluebower] picked up", id, "from the page's own request");
  } else {
    source.payload = payload;
  }
  reportView();
  scheduleCheck();
});

// ────────────────────────────────────────────────────────────── 启动

function start() {
  console.info("[bluebower] content script on", location.href);

  // 详情页的整页加载：数据就在文档里，立刻上报。搜索结果页没有这一步 ——
  // 它上面没有 ArgonautExchange 的房源节点，等站内跳转时由 inject.js 供给。
  if (DOCUMENT_LISTING_ID) {
    const script = findPayloadScript();
    if (script) {
      console.info(`[bluebower] payload found in the document, ${script.length} chars`);
      reportView();
    } else {
      const inline = document.querySelectorAll("script:not([src])").length;
      console.warn(`[bluebower] no ArgonautExchange (inline scripts: ${inline})`);
      chrome.runtime.sendMessage({ type: "bb:error", reason: "no-payload", url: location.href });
    }
  }

  onFrame();
  observer = new MutationObserver(scheduleCheck);
  observer.observe(document.body, {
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
  start();
} catch (error) {
  console.warn("[bluebower] capture failed:", error.message);
}
