"""Figures for the customer screen and the admin dashboard.

Every function takes plain data (lists of dicts or the service dataclasses) and returns a ``matplotlib.figure.Figure``.
Nothing here imports Tk, so the figures are rendered to PNG in the tests, and the GUI only has to put them on a canvas.
Numbers on the axes use the same Persian-digit formatting as the rest of the interface.
"""
from __future__ import annotations

from matplotlib.ticker import FuncFormatter

from billing_app.app import formatting as fmt
from billing_app.gui.charts import PALETTE, SERIES_COLORS, fa, new_figure, style_axes

STATUS_COLORS = {
    "PAID_ON_TIME": PALETTE["good"],
    "PAID_LATE": "#e0a800",
    "UNPAID": PALETTE["bad"],
    "SETTLED": PALETTE["grey"],
}
ZONE_COLORS = {"COLD": "#3b7dd8", "TEMPERATE": "#2e8b57", "MODERATE_HUMID": "#16a085", "HOT_DRY": "#e8741a", "HOT_HUMID": "#c0392b"}


def _num_axis(axis, decimals: int = 0, scale: float = 1.0) -> None:
    axis.set_major_formatter(FuncFormatter(lambda v, _: fmt.number(v / scale, decimals)))


def _headroom(ax, factor: float = 1.3) -> None:
    """Leave room above the data for a legend (so it never sits on a bar or a line)."""
    low, high = ax.get_ylim()
    ax.set_ylim(low, high * factor if high > 0 else high)


def _empty(fig, message: str):
    ax = fig.add_subplot(111)
    ax.axis("off")
    ax.text(0.5, 0.5, fa(message), ha="center", va="center", fontsize=12, color=PALETTE["grey"], transform=ax.transAxes)
    return fig


def _month_ticks(ax, keys: list[tuple[int, int]], every: int = 1) -> None:
    ax.set_xticks(range(len(keys)))
    labels = []
    for i, (year, month) in enumerate(keys):
        labels.append(fa(f"{fmt.month_short(month)}\n{fmt.digits(year)}") if i % every == 0 else "")
    ax.set_xticklabels(labels, fontsize=7.5)


# ------------------------------------------------------------------------------------------------ customer
def customer_figure(bills, info, zone_curve: dict | None = None, width: float = 8.5, height: float = 5.6):
    """Consumption (30-day kWh) with the regional pattern and the zone average, and the amount of each bill by status."""
    fig = new_figure(width, height)
    if not bills:
        return _empty(fig, "برای این مشترک قبضی ثبت نشده است.")
    top, bottom = fig.subplots(2, 1, sharex=True, gridspec_kw={"height_ratios": [3, 2]})
    keys = [b.key for b in bills]
    xs = list(range(len(bills)))

    style_axes(top, f"مصرف ماهانه (بر حسب {fmt.UNIT_KWH}، تعدیل‌شده به ۳۰ روز)")
    top.bar(xs, [b.normalized_kwh_30 for b in bills], color=PALETTE["primary"], width=0.65, label=fa("مصرف شما"))
    if info.category_code == "RESIDENTIAL":
        top.axhline(info.pattern_kwh, color=PALETTE["accent"], linestyle="--", linewidth=1.6, label=fa("الگوی مصرف منطقه"))
    if zone_curve:
        points = [(x, zone_curve[k]) for x, k in zip(xs, keys) if k in zone_curve]
        if points:
            top.plot([p[0] for p in points], [p[1] for p in points], color=PALETTE["good"], marker="o", markersize=4, linewidth=1.6,
                     label=fa(f"میانگین خانگی‌های اقلیم {fmt.climate_fa(info.climate_zone)}"))
    _num_axis(top.yaxis)
    _headroom(top, 1.32)
    top.legend(fontsize=8, frameon=False, loc="upper center", ncol=3)

    style_axes(bottom, "مبلغ هر قبض (میلیون ریال)")
    bottom.bar(xs, [b.total_amount / 1e6 for b in bills], color=[STATUS_COLORS.get(b.payment_status, PALETTE["grey"]) for b in bills], width=0.65)
    _num_axis(bottom.yaxis)
    shown = [s for s in STATUS_COLORS if any(b.payment_status == s for b in bills)]
    from matplotlib.patches import Patch

    bottom.legend(handles=[Patch(color=STATUS_COLORS[s], label=fa(fmt.status_fa(s))) for s in shown], fontsize=8, frameon=False, ncol=len(shown) or 1)
    _month_ticks(bottom, keys)
    bottom.invert_xaxis()  # the interface reads right to left, so time runs right to left too
    fig.tight_layout()
    return fig


# ------------------------------------------------------------------------------------------------ admin
def monthly_figure(monthly: list[dict], width: float = 9.0, height: float = 5.6):
    """Total consumption per month and the month-over-month change."""
    fig = new_figure(width, height)
    if not monthly:
        return _empty(fig, "هنوز تحلیلی اجرا نشده است.")
    rows = sorted(monthly, key=lambda r: (r["jalali_year"], r["jalali_month"]))
    keys = [(r["jalali_year"], r["jalali_month"]) for r in rows]
    top, bottom = fig.subplots(2, 1, sharex=True, gridspec_kw={"height_ratios": [3, 2]})
    style_axes(top, f"کل مصرف ماهانه (میلیون {fmt.UNIT_KWH})")
    top.bar(range(len(rows)), [r["total_kwh"] / 1e6 for r in rows], color=PALETTE["primary"], width=0.7)
    _num_axis(top.yaxis, 1)
    style_axes(bottom, "تغییر نسبت به ماه قبل (درصد)")
    changes = [r["kwh_change_pct"] for r in rows]
    bottom.bar(range(len(rows)), [c or 0 for c in changes], color=[PALETTE["good"] if (c or 0) >= 0 else PALETTE["bad"] for c in changes], width=0.7)
    bottom.axhline(0, color=PALETTE["grey"], linewidth=0.8)
    _num_axis(bottom.yaxis)
    _month_ticks(bottom, keys)
    bottom.invert_xaxis()
    fig.tight_layout()
    return fig


def province_figure(provinces: list[dict], width: float = 8.5, height: float = 8.2):
    """Average consumption per bill for every province, coloured by climate zone."""
    fig = new_figure(width, height)
    if not provinces:
        return _empty(fig, "هنوز تحلیلی اجرا نشده است.")
    rows = sorted(provinces, key=lambda r: r["avg_kwh_per_bill"])
    ax = fig.add_subplot(111)
    style_axes(ax, f"میانگین مصرف هر قبض به تفکیک استان ({fmt.UNIT_KWH})")
    ax.barh(range(len(rows)), [r["avg_kwh_per_bill"] for r in rows], color=[ZONE_COLORS.get(r["climate_zone"], PALETTE["grey"]) for r in rows], height=0.7)
    ax.set_yticks(range(len(rows)))
    ax.set_yticklabels([fa(r["province_fa"]) for r in rows], fontsize=7.5)
    _num_axis(ax.xaxis)
    from matplotlib.patches import Patch

    zones = [z for z in ZONE_COLORS if any(r["climate_zone"] == z for r in rows)]
    ax.legend(handles=[Patch(color=ZONE_COLORS[z], label=fa(fmt.climate_fa(z))) for z in zones], fontsize=8, frameon=False, loc="lower right")
    fig.tight_layout()
    return fig


def zone_seasonal_figure(zone_monthly: list[dict], width: float = 9.0, height: float = 4.8):
    """Seasonal curve of residential 30-day consumption for each climate zone."""
    fig = new_figure(width, height)
    if not zone_monthly:
        return _empty(fig, "هنوز تحلیلی اجرا نشده است.")
    keys = sorted({(r["jalali_year"], r["jalali_month"]) for r in zone_monthly})
    index = {k: i for i, k in enumerate(keys)}
    ax = fig.add_subplot(111)
    style_axes(ax, f"الگوی فصلی مصرف خانگی در اقلیم‌های مختلف ({fmt.UNIT_KWH}، ۳۰ روزه)")
    for zone in ZONE_COLORS:
        pts = sorted((index[(r["jalali_year"], r["jalali_month"])], r["avg_kwh_30d"]) for r in zone_monthly if r["climate_zone"] == zone)
        if pts:
            ax.plot([p[0] for p in pts], [p[1] for p in pts], marker="o", markersize=4, linewidth=1.8, color=ZONE_COLORS[zone], label=fa(fmt.climate_fa(zone)))
    _num_axis(ax.yaxis)
    _month_ticks(ax, keys)
    ax.invert_xaxis()
    _headroom(ax, 1.22)
    ax.legend(fontsize=8, frameon=False, ncol=5, loc="upper center")
    fig.tight_layout()
    return fig


def distribution_figure(distribution: list[dict], width: float = 9.0, height: float = 4.6):
    """Histogram of residential 30-day consumption."""
    fig = new_figure(width, height)
    if not distribution:
        return _empty(fig, "هنوز تحلیلی اجرا نشده است.")
    rows = sorted(distribution, key=lambda r: r["bucket_start"])
    ax = fig.add_subplot(111)
    style_axes(ax, f"توزیع مصرف خانگی ({fmt.UNIT_KWH} در ۳۰ روز)", "بازه‌ی مصرف", "تعداد قبض")
    ax.bar(range(len(rows)), [r["bills"] for r in rows], color=PALETTE["primary"], width=0.85)
    ax.set_xticks(range(len(rows)))
    ax.set_xticklabels([fmt.digits(r["bucket_start"]) + ("+" if r["bucket_end"] is None else "") for r in rows], fontsize=7, rotation=0)
    _num_axis(ax.yaxis)
    fig.tight_layout()
    return fig


def category_figure(categories: list[dict], names: dict[str, str] | None = None, width: float = 9.0, height: float = 4.4):
    """Consumption and unpaid rate by customer category."""
    fig = new_figure(width, height)
    if not categories:
        return _empty(fig, "هنوز تحلیلی اجرا نشده است.")
    rows = sorted(categories, key=lambda r: -r["total_kwh"])
    labels = [fa(fmt.category_fa(r["category_code"], names)) for r in rows]
    left, right = fig.subplots(1, 2)
    style_axes(left, f"سهم از کل مصرف (میلیون {fmt.UNIT_KWH})")
    left.bar(range(len(rows)), [r["total_kwh"] / 1e6 for r in rows], color=SERIES_COLORS[: len(rows)], width=0.65)
    _num_axis(left.yaxis, 1)
    style_axes(right, "نرخ مبلغ وصول‌نشده (درصد)")
    right.bar(range(len(rows)), [r["unpaid_rate_pct"] for r in rows], color=SERIES_COLORS[: len(rows)], width=0.65)
    _num_axis(right.yaxis, 1)
    for ax in (left, right):
        ax.set_xticks(range(len(rows)))
        ax.set_xticklabels(labels, fontsize=8)
    fig.tight_layout()
    return fig


def aging_figure(aging: list[dict], width: float = 8.5, height: float = 4.4):
    """Unpaid amount by how long it is past due, with the number of bills above each bar."""
    fig = new_figure(width, height)
    if not aging:
        return _empty(fig, "هنوز تحلیلی اجرا نشده است.")
    rows = sorted(aging, key=lambda r: r["bucket_order"])
    ax = fig.add_subplot(111)
    style_axes(ax, "مطالبات پرداخت‌نشده بر حسب تأخیر (میلیارد ریال)")
    colors = [PALETTE["grey"], "#e0a800", PALETTE["accent"], "#d35400", PALETTE["bad"]]
    amounts = [r["amount"] / 1e9 for r in rows]
    bars = ax.bar(range(len(rows)), amounts, color=colors[: len(rows)], width=0.65)
    top = max(amounts) if amounts and max(amounts) > 0 else 1
    for bar, r in zip(bars, rows):
        ax.text(bar.get_x() + bar.get_width() / 2, bar.get_height() + top * 0.015, fa(f"{fmt.number(r['bills'])} قبض"), ha="center", va="bottom", fontsize=8)
    ax.set_xticks(range(len(rows)))
    ax.set_xticklabels([fa(fmt.AGING_FA.get(r["bucket"], r["bucket"])) for r in rows], fontsize=8)
    ax.set_ylim(0, top * 1.15)
    _num_axis(ax.yaxis, 1)
    fig.tight_layout()
    return fig


def anomaly_figure(anomalies_by_rule: dict[str, int], evaluation: list[dict], width: float = 9.0, height: float = 4.4):
    """How many units each rule flagged (left) and how well the detector did against the injected truth (right)."""
    fig = new_figure(width, height)
    if not anomalies_by_rule and not evaluation:
        return _empty(fig, "هنوز تحلیلی اجرا نشده است.")
    left, right = fig.subplots(1, 2)
    style_axes(left, "تعداد موارد علامت گذاری شده به تفکیک قاعده")
    rules = [r for r in fmt.RULE_FA if r in anomalies_by_rule]
    left.bar(range(len(rules)), [anomalies_by_rule[r] for r in rules], color=PALETTE["accent"], width=0.65)
    left.set_xticks(range(len(rules)))
    left.set_xticklabels([fa(fmt.RULE_FA[r]) for r in rules], fontsize=8)
    _num_axis(left.yaxis)

    style_axes(right, "دقت و بازیابی آشکارساز (درصد)")
    recall = [e for e in evaluation if e["kind"] == "INJECTED" and e["pct"] is not None]
    if recall:
        right.bar(range(len(recall)), [e["pct"] for e in recall], color=PALETTE["good"], width=0.65)
        right.set_xticks(range(len(recall)))
        right.set_xticklabels([fa(fmt.INJECTED_FA.get(e["name"], e["name"])) for e in recall], fontsize=8)
        right.set_ylim(0, 112)
        _num_axis(right.yaxis)
        for i, e in enumerate(recall):
            right.text(i, e["pct"] + 1.5, fmt.percent(e["pct"], 0), ha="center", fontsize=8)
    else:
        right.axis("off")
        right.text(0.5, 0.5, fa("داده‌ی واقعیت برای ارزیابی موجود نیست."), ha="center", va="center", transform=right.transAxes, color=PALETTE["grey"])
    fig.tight_layout()
    return fig
