/**
 * 在地图上点一个坐标。`proximity` 准则的目的地用它。
 *
 * ## 为什么这个控件值得存在
 *
 * 目的地本质上是一对坐标，而在数字框里打 `-37.8216 / 144.9781` 有两个问题：
 * 一是没人知道自己家的经纬度，二是**打错一位小数不会有任何报错** —— 通勤时间
 * 照样算出一个看起来合理的数字，只是量的是另一个地方。数字框把这个风险留给了
 * 用户，而地图把它变成一件肉眼可验的事。
 *
 * 模型解构自由输入时对「我爸妈家」这类目的地填的是 `0, 0`（prompt 明确要求它
 * 填 0 而不是猜）。那个哨兵在这里的表现是：地图落在墨尔本、**不放标记**，
 * 并明说要点一下。
 *
 * ## 为什么是 Leaflet + OSM raster tile
 *
 * 约 45KB gzip，零注册、零密钥。矢量方案（MapLibre）清晰度更好但要 200KB
 * 和一个 tile 服务商账号 —— 这个应用里地图只是一个「确认点对了没」的取景器，
 * 不是主体，栅格图够用。
 *
 * ⚠️ **OSM 的 tile 使用政策要求两件事，缺一不可**：
 *   · 显示署名（右下角那行，Leaflet 的 attribution control 负责）
 *   · 低流量、非商业用途 —— 单用户偶尔开一下准则编辑器正在这个范围内
 * 若哪天这个界面要给多个用户用，就必须换到自托管或付费 tile 源，
 * 那不是「优化」，是政策要求。
 */

import L from "leaflet";
import "leaflet/dist/leaflet.css";
import { useEffect, useRef } from "react";

/** 墨尔本 CBD。没有坐标时的取景中心 —— 这个应用只看墨尔本的房子。 */
const MELBOURNE: [number, number] = [-37.8136, 144.9631];

/**
 * `0, 0` 是模型的「我不知道」哨兵，不是一个位置。
 *
 * 它落在几内亚湾，墨尔本房产不可能在那 —— 所以拿它当哨兵是安全的，这与
 * `CriteriaEditor.problems()` 里那处判断同源。
 */
function isUnset(lat: number, lon: number): boolean {
  return lat === 0 && lon === 0;
}

/**
 * 标记用 `divIcon` 而不是 Leaflet 自带的图标。
 *
 * ⚠️ 自带图标是通过相对路径去取 `marker-icon.png` 的，而打包器改写资源路径之后
 * 那个相对路径必然失效 —— 表现是**标记不见了**，控制台一条 404，地图本身
 * 完全正常。绕过它的常规做法是手动 import 三个 png 再改 `L.Icon.Default`；
 * 内联一个 SVG 则连那三个资源都不需要，而这个应用只需要一种标记。
 */
const PIN = L.divIcon({
  className: "", // 不要 Leaflet 的默认类，它会带上一个白底方块
  html: `<svg width="26" height="34" viewBox="0 0 26 34" aria-hidden>
    <path d="M13 33C13 33 24 20.5 24 13A11 11 0 1 0 2 13c0 7.5 11 20 11 20z"
          fill="#0071e3" stroke="white" stroke-width="2"/>
    <circle cx="13" cy="13" r="4" fill="white"/>
  </svg>`,
  iconSize: [26, 34],
  iconAnchor: [13, 34], // 针尖在底部中点 —— 锚点错了会让「点哪落哪」差半个图标
});

export function MapPicker({
  lat,
  lon,
  onPick,
}: {
  lat: number;
  lon: number;
  onPick: (lat: number, lon: number) => void;
}) {
  const container = useRef<HTMLDivElement>(null);
  const map = useRef<L.Map | null>(null);
  const marker = useRef<L.Marker | null>(null);

  // 点击与拖拽的回调要永远看到最新的 `onPick`，但地图只初始化一次 ——
  // 把回调放进 ref 是让这两件事同时成立的最短写法。直接闭包捕获会让地图
  // 一直调用第一次渲染时的那个 onPick，而它 patch 的是过期的草稿。
  const pick = useRef(onPick);
  pick.current = onPick;

  // ── 初始化。依赖为空：地图实例的生命周期跟着组件走，不跟着坐标走。
  useEffect(() => {
    if (!container.current || map.current) return;

    const instance = L.map(container.current, {
      center: MELBOURNE,
      zoom: 12,
      // 滚轮缩放默认开着，而这个地图嵌在一个可滚动的表单里 —— 用户想滚页面时
      // 会意外缩放地图。关掉滚轮、保留双击与 +/- 按钮，页面滚动就不会被劫持。
      scrollWheelZoom: false,
      attributionControl: true,
    });

    L.tileLayer("https://tile.openstreetmap.org/{z}/{x}/{y}.png", {
      // ⚠️ 署名是 OSM tile 使用政策的硬性要求，不是装饰。
      attribution: '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a>',
      maxZoom: 19,
    }).addTo(instance);

    instance.on("click", (e: L.LeafletMouseEvent) => {
      // 六位小数约 0.1m 精度，远超路由 API 的分辨率；再多位只是噪音，
      // 而且会让「坐标变没变」这种比较被浮点尾巴干扰。
      pick.current(
        Number(e.latlng.lat.toFixed(6)),
        Number(e.latlng.lng.toFixed(6)),
      );
    });

    map.current = instance;
    return () => {
      instance.remove();
      map.current = null;
      marker.current = null;
    };
  }, []);

  // ── 坐标 → 标记。数字框改动与地图点击都汇到这里，所以两个入口永远一致。
  useEffect(() => {
    const instance = map.current;
    if (!instance) return;

    if (isUnset(lat, lon)) {
      marker.current?.remove();
      marker.current = null;
      instance.setView(MELBOURNE, 12);
      return;
    }

    const position: [number, number] = [lat, lon];
    if (marker.current) {
      marker.current.setLatLng(position);
    } else {
      const pin = L.marker(position, { icon: PIN, draggable: true }).addTo(instance);
      pin.on("dragend", () => {
        const { lat: dragLat, lng } = pin.getLatLng();
        pick.current(Number(dragLat.toFixed(6)), Number(lng.toFixed(6)));
      });
      marker.current = pin;
    }

    // ⚠️ `setView` 而不是 `panTo`：坐标可能是在数字框里整个换掉的（粘贴一对
    // 新坐标），那时目标点通常不在当前视野里，平移动画会掠过半个墨尔本。
    // 缩放级别只在第一次放点时提到 15，之后保持用户自己调的那个 ——
    // 每点一下就把地图拉回 15 会让微调变得无法进行。
    instance.setView(position, Math.max(instance.getZoom(), 15));
  }, [lat, lon]);

  return (
    <div className="space-y-1">
      <div
        ref={container}
        // 高度必须显式给 —— Leaflet 往容器里塞绝对定位的图层，容器塌成 0 高
        // 时地图是「存在但不可见」，没有任何报错。
        className="h-56 w-full overflow-hidden rounded-lg border border-hairline/70"
        // Leaflet 自己的 z-index 到 1000，会盖住页面上的浮层。压回来。
        style={{ zIndex: 0 }}
      />
      <span className="block text-[11px] leading-relaxed text-ink-soft">
        {isUnset(lat, lon)
          ? "Click the map to place the destination — the model left it blank because it could not know where you meant."
          : "Click or drag the pin to move it. A tenth of a degree is about 11km, so it is worth checking the pin is on the right building."}
      </span>
    </div>
  );
}
