// 页面世界（MAIN world）：观察页面**自己发出**的请求，把房源详情的响应交给
// content script。
//
// **为什么必须有这个文件。** REA 从搜索结果页点进房源走的是客户端路由 —— URL 变了
// 但文档没换。Chrome 只在真实文档加载时注入 content script，所以那一跳完全静默；
// 而且这份文档里根本没有新房源的数据，它是页面异步取回来的。从 DOM 想办法是死路，
// 只能看页面自己的网络往来。
//
// **边界没有变：这里一个请求都不发。** 只是在页面已经发生的 fetch / XHR 上挂了个
// 旁路，读一份它本来就要读的响应。REA 那边看到的请求数、请求指纹与不装扩展时完全
// 一致。真去主动拉数据就是爬虫了，那是 §2.2 明确排除的。
//
// **为什么在 MAIN world。** isolated world 有自己的 `window`，patch 那一个对页面的
// fetch 毫无影响。代价是这里的代码与页面共享全局环境，所以：不留全局变量、不改
// 任何页面能观察到的行为、出错一律吞掉。**这段脚本坏掉绝不能让 REA 的页面坏掉。**

(() => {
  const CHANNEL = "bluebower:payload";

  /**
   * 这份响应是不是一条**完整的**房源详情。
   *
   * 这是**路由判断，不是解析** —— 解析只有一份，在 Python 那边。这里只回答"要不要
   * 转发"，而这个问题必须在 JS 里回答，没有别的地方可以问。
   *
   * 判据是 id **加上**地址。只看 id 不够：页面还会为相似房源、卡片之类取一些更轻的
   * 查询，它们同样有 `details.listing.id` 却没有地址，转发过去只会换回一串
   * `422 no-address` —— 实测就是这样。地址是契约的必填项，没有它的 payload 本来
   * 就构不成一条房源。
   *
   * 顺带这也是那条边界的落点：搜索结果的响应同样流经这里，但它没有
   * `details.listing`，于是被丢掉。结果页给的是存根（没有文案、没有坐标），
   * 收进来只会污染排序。
   */
  function listingPayload(json) {
    const data = json?.data ?? json;
    const listing = data?.details?.listing;
    const hasAddress = listing?.address?.display?.shortAddress || listing?.address?.suburb;
    return listing?.id && hasAddress ? data : null;
  }

  function forward(payload, url) {
    // 只发给同一个页面里的 content script。`window.postMessage` 的接收方会核对
    // `event.source === window`，所以 iframe 里的广告脚本冒充不了。
    window.postMessage({ channel: CHANNEL, payload, from: url }, window.location.origin);
  }

  /** 读一份响应体而不动页面自己那份。 */
  function peek(response, url) {
    // `clone()` 必须在页面读之前调用，否则 body 已被消费。fetch 的返回值我们
    // 立刻克隆，页面拿到的仍是原始那个。
    response
      .clone()
      .json()
      .then((json) => {
        const payload = listingPayload(json);
        if (payload) forward(payload, url);
      })
      .catch(() => {
        /* 不是 JSON，或者页面已经把 body 消费掉了 —— 都不是我们的事 */
      });
  }

  const originalFetch = window.fetch;
  window.fetch = function (...args) {
    const promise = originalFetch.apply(this, args);
    try {
      const url = String(args[0]?.url ?? args[0] ?? "");
      promise.then((response) => peek(response, url)).catch(() => {});
    } catch {
      /* 观察失败绝不能影响页面的请求 */
    }
    return promise;
  };

  // REA 的打包产物里 fetch 和 XHR 都有。只挂一个会看运气。
  const originalOpen = XMLHttpRequest.prototype.open;
  const originalSend = XMLHttpRequest.prototype.send;

  XMLHttpRequest.prototype.open = function (method, url, ...rest) {
    this.__bbUrl = String(url);
    return originalOpen.call(this, method, url, ...rest);
  };

  XMLHttpRequest.prototype.send = function (...args) {
    this.addEventListener("load", () => {
      try {
        // responseType 为 "json" 时 responseText 会抛 —— 两种都读一下。
        const raw = this.responseType === "json" ? this.response : this.responseText;
        const json = typeof raw === "string" ? JSON.parse(raw) : raw;
        const payload = listingPayload(json);
        if (payload) forward(payload, this.__bbUrl || "");
      } catch {
        /* 同上：不是 JSON 就算了 */
      }
    });
    return originalSend.apply(this, args);
  };
})();
