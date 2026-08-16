"""digest → HTML。design.md §5.2。

## 为什么是内联样式而不是 `<style>`

邮件客户端（尤其 Outlook 与 Gmail 的网页版）会剥掉或改写 `<head>` 里的样式表。
`premailer` 的存在就是为了把 CSS 内联进每个标签 —— 它是 `pyproject.toml` 里
那个看起来多余的依赖的理由。

这一版**先不引 premailer**：现在的输出是给浏览器预览的（`scripts/preview_digest.py`），
而内联化只在真发邮件时才必要。等 ACS 那一步再接，那时把 `render_html` 的输出
过一遍 `premailer.transform` 即可，模板不用动。

## 为什么模板是字符串常量而不是 `.html` 文件

包里带模板文件要处理 `importlib.resources`、打包配置、以及「模板改了但轮子没重建」
这类问题。这一封邮件的结构是稳定的（六个区，两种卡片），放在代码里反而让它与
`Section` 枚举挨着，改一处能看到另一处。

## 语言

**全部英文** —— 它是发给用户的界面文本（CLAUDE.md 语言规则）。
"""

from __future__ import annotations

from jinja2 import Environment, select_autoescape

from .digest import SECTION_ORDER, SECTION_TITLE, Digest, Entry

_ENV = Environment(
    # 房源描述与 rationale 来自模型和中介文案，两者都可能含 `<`、`&`。
    # 不自动转义就是一封渲染错乱的邮件，最坏是一个 HTML 注入面。
    autoescape=select_autoescape(default_for_string=True, default=True),
    trim_blocks=True,
    lstrip_blocks=True,
)


def _money(value: int | None) -> str:
    return f"${value:,}" if value else "—"


_ENV.filters["money"] = _money


_TEMPLATE = _ENV.from_string(
    """<!-- BlueBower digest -->
<div style="font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',sans-serif;
            max-width:640px;margin:0 auto;color:#1d1d1f;line-height:1.5">

  <p style="font-size:13px;color:#6e6e73;margin:0 0 24px">
    {{ digest.total() }} {{ 'listing' if digest.total() == 1 else 'listings' }},
    {{ digest.generated_at.strftime('%a %d %b') }}
  </p>

{% for section in order %}
{% set entries = digest.sections.get(section, []) %}
{% if entries %}
  <h2 style="font-size:13px;text-transform:uppercase;letter-spacing:.06em;
             color:#6e6e73;font-weight:600;margin:28px 0 12px">
    {{ titles[section] }}
    {% if section.value == 'still_here' and digest.overflow %}
    <span style="font-weight:400;text-transform:none;letter-spacing:0">
      — including {{ digest.overflow }} more surfaced by your preference change
    </span>
    {% endif %}
  </h2>

{% for entry in entries %}
{% if entry.full %}
  <div style="border:1px solid #e5e5e7;border-radius:12px;padding:16px;margin-bottom:10px">
    <div style="display:flex;justify-content:space-between;gap:12px">
      <strong style="font-size:16px">{{ entry.candidate.listing_id }}</strong>
      <span style="font-size:13px;color:#6e6e73;white-space:nowrap">
        fit {{ '%.0f'|format(entry.candidate.fit_score) }}
        · value {{ '%.0f'|format(entry.candidate.value_score) }}
      </span>
    </div>
    <p style="font-size:13px;color:#6e6e73;margin:6px 0 0">
      {{ entry.candidate.asking_price|money }}
      {% if entry.candidate.auction_date %}
      · auction {{ entry.candidate.auction_date.strftime('%a %d %b') }}
      {% endif %}
    </p>
    {# 为什么这封邮件里有这套房子 —— 每一条都要能回答，否则它就是垃圾邮件 #}
    <p style="font-size:13px;margin:8px 0 0">{{ entry.decision.detail }}</p>
  </div>
{% else %}
  <p style="font-size:13px;margin:0 0 6px;color:#6e6e73">
    <span style="color:#1d1d1f">{{ entry.candidate.listing_id }}</span>
    · fit {{ '%.0f'|format(entry.candidate.fit_score) }}
    · value {{ '%.0f'|format(entry.candidate.value_score) }}
    · {{ entry.candidate.asking_price|money }}
  </p>
{% endif %}
{% endfor %}
{% endif %}
{% endfor %}

</div>
"""
)


def render_html(digest: Digest) -> str:
    """渲染成 HTML。**空 digest 返回空串** —— 见 `Digest.is_empty`。

    一封「今天没有」的邮件每天来一封，比不来更快地训练收件人去忽略它。
    让这一层直接给空串，调用方就不必记得去判断。
    """
    if digest.is_empty():
        return ""
    return _TEMPLATE.render(digest=digest, order=SECTION_ORDER, titles=SECTION_TITLE).strip()


def render_text(digest: Digest) -> str:
    """纯文本版。邮件要同时带 `text/plain`，否则部分客户端与垃圾邮件评分会扣分。

    也是调 digest 时最快的一眼 —— 比在浏览器里开 HTML 快。
    """
    if digest.is_empty():
        return ""
    lines: list[str] = [
        f"BlueBower — {digest.total()} listings, {digest.generated_at:%a %d %b}",
        "",
    ]
    for section in SECTION_ORDER:
        entries: list[Entry] = digest.sections.get(section, [])
        if not entries:
            continue
        lines.append(SECTION_TITLE[section].upper())
        for entry in entries:
            line = (
                f"  {entry.candidate.listing_id}"
                f"  fit {entry.candidate.fit_score:.0f}"
                f"  value {entry.candidate.value_score:.0f}"
                f"  {_money(entry.candidate.asking_price)}"
            )
            lines.append(line if not entry.full else f"{line}\n      {entry.decision.detail}")
        lines.append("")
    if digest.overflow:
        lines.append(f"(+{digest.overflow} more surfaced by your preference change)")
    return "\n".join(lines).strip()
