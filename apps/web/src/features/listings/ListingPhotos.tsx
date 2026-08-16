/**
 * 房源照片。URL 是另存页里解析出的**模板**（`.../{size}/<hash>/image.jpg`），
 * `{size}` 在这里按用途替换 —— 尺寸是展示层的决定，所以替换发生在展示层。
 *
 * ## 这些图由浏览器取，不由我们取
 *
 * CLAUDE.md 禁的是 programmatic fetch：服务端自动抓 REA。`<img src>` 是浏览器
 * 渲染行为，我们既不落盘也不转存，这同时满足了「不把第三方房源内容提交进仓库」。
 * 两条线不能越：**别批量拉图缓存到本地**，**别把这个做成公开服务** —— 那时它就
 * 从「浏览器加载一张图」变成禁令说的那件事了。
 *
 * ⚠️ **没有加 `referrerPolicy="no-referrer"`。** 图片 CDN 常按 Referer 拒绝外站，
 * 加上它能规避这个检查 —— 但那是主动绕过对方的访问控制，比单纯热链灰一档，
 * 不该由我替你按下。所以这里走正常请求 + 加载失败降级：真被挡了会看到占位图而
 * 不是破图，届时再决定要不要加那一行。
 */

import { useState } from "react";

/** 两个尺寸都在另存页里真实出现过，因此确定是 REA 支持的档位。 */
const THUMB = "360x270";
const FULL = "800x600";

/**
 * 户型图用大尺寸。
 *
 * ⚠️ 与照片不同，户型图**不能按小尺寸取**：图上的房间标注和尺寸数字在
 * 360 宽下已经糊到读不出来，而那些数字正是买家看户型图的全部理由。
 * 宁可多下载一点。
 */
const PLAN = "800x600";

function src(template: string, size: string): string {
  return template.replace("{size}", size);
}

function Placeholder({ className = "" }: { className?: string }) {
  return (
    <div
      className={`flex items-center justify-center rounded-xl bg-black/[0.04] ${className}`}
      aria-hidden
    >
      <svg width="18" height="18" viewBox="0 0 24 24" className="text-ink-soft/40">
        <path
          d="M3 10.5L12 3l9 7.5M5 9.5V20h14V9.5"
          fill="none"
          stroke="currentColor"
          strokeWidth="1.5"
          strokeLinejoin="round"
        />
      </svg>
    </div>
  );
}

/**
 * 卡片头部的缩略图。
 *
 * `alt=""` 是刻意的：紧挨着它的就是地址文字，给图再配一遍地址会让屏幕阅读器
 * 把同一件事读两遍。图库里的图有各自的 alt。
 */
export function Thumbnail({ templates }: { templates: string[] }) {
  const [failed, setFailed] = useState(false);
  const first = templates[0];

  if (!first || failed) return <Placeholder className="size-[72px] shrink-0" />;

  return (
    <img
      src={src(first, THUMB)}
      alt=""
      loading="lazy"
      decoding="async"
      onError={() => setFailed(true)}
      className="size-[72px] shrink-0 rounded-xl object-cover"
    />
  );
}

/**
 * 展开后的照片条。横向滚动 —— 宽内容在自己的容器里滚，页面 body 绝不横向滚动。
 *
 * 全部 `loading="lazy"`：一屏六套房、每套十几张，不 lazy 就是展开瞬间几十个请求。
 */
export function PhotoStrip({ templates, address }: { templates: string[]; address: string }) {
  const [failed, setFailed] = useState<Set<number>>(new Set());
  if (templates.length === 0) return null;

  return (
    <section className="space-y-2">
      <div className="flex items-baseline justify-between">
        <h4 className="text-[13px] font-medium">Photos</h4>
        <span className="tnum text-[12px] text-ink-soft">{templates.length}</span>
      </div>

      <div className="-mx-1 overflow-x-auto px-1 pb-1">
        <div className="flex gap-2">
          {templates.map((template, i) =>
            failed.has(i) ? (
              <Placeholder key={template} className="h-36 w-48 shrink-0" />
            ) : (
              <img
                key={template}
                src={src(template, FULL)}
                alt={`${address}, photo ${i + 1} of ${templates.length}`}
                loading="lazy"
                decoding="async"
                onError={() => setFailed((s) => new Set(s).add(i))}
                className="h-36 shrink-0 rounded-lg object-cover"
              />
            ),
          )}
        </div>
      </div>
    </section>
  );
}

/**
 * 户型图。**与照片分开渲染，不是把它们接到同一条流后面。**
 *
 * 三处刻意与 `PhotoStrip` 不同，每一处都来自户型图本身的性质：
 *
 *   `object-contain` + 白底   户型图是**图纸**，边缘就是图例与尺寸标注。
 *                             照片那套 `object-cover` 会把它们裁掉，而裁掉的
 *                             恰好是这张图存在的理由。多数还是透明底 `.gif`，
 *                             深色主题下不给白底会糊成一片。
 *   更大的展示尺寸             同上：读不出房间尺寸的户型图等于没有。
 *   排在照片**前面**           信息密度更高。买家翻二十张照片是在找感觉，
 *                             看户型图是在做判断。
 *
 * 空列表直接不渲染 —— 中介没上传户型图非常常见，给它留一个「暂无」的空位
 * 只会在多数卡片上占地方。
 */
export function FloorplanStrip({
  templates,
  address,
}: {
  templates: string[];
  address: string;
}) {
  const [failed, setFailed] = useState<Set<number>>(new Set());
  if (templates.length === 0) return null;

  return (
    <section className="space-y-2">
      <div className="flex items-baseline justify-between">
        <h4 className="text-[13px] font-medium">Floorplan</h4>
        {templates.length > 1 && (
          <span className="tnum text-[12px] text-ink-soft">{templates.length}</span>
        )}
      </div>

      <div className="-mx-1 overflow-x-auto px-1 pb-1">
        <div className="flex gap-2">
          {templates.map((template, i) =>
            failed.has(i) ? (
              <Placeholder key={template} className="h-52 w-64 shrink-0" />
            ) : (
              <img
                key={template}
                src={src(template, PLAN)}
                alt={
                  templates.length > 1
                    ? `${address}, floorplan ${i + 1} of ${templates.length}`
                    : `${address}, floorplan`
                }
                loading="lazy"
                decoding="async"
                onError={() => setFailed((s) => new Set(s).add(i))}
                className="h-52 shrink-0 rounded-lg bg-white object-contain p-1"
              />
            ),
          )}
        </div>
      </div>
    </section>
  );
}
