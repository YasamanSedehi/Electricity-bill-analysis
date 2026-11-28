"""The benchmark figure: time per task against dataset size, plus the peak memory of the full analytics run."""
from __future__ import annotations

from matplotlib.ticker import FuncFormatter, LogLocator

from billing_app.benchmark import results as R
from billing_app.gui.charts import PALETTE, fa, new_figure, style_axes

ENGINE_STYLE = {"pandas": (PALETTE["primary"], "o", "pandas"), "spark": (PALETTE["accent"], "s", "Spark")}


def build_figure(results: dict, width: float = 13.0, height: float = 7.4):
    """Two rows of three panels: five tasks (seconds, log-log) and the memory panel. Returns a Matplotlib Figure."""
    ms = R.measurements_of(results)
    fig = new_figure(width, height)
    tasks = [t for t in R.TASKS if any(m.task == t for m in ms)]
    axes = fig.subplots(2, 3)[:, ::-1].flatten() if tasks else []  # right-to-left reading order

    for ax, task in zip(axes, tasks):
        style_axes(ax, R.TASK_LABELS_FA[task], "تعداد قبض (میلیون)", "زمان (ثانیه)")
        sizes = sorted({m.bills for m in ms if m.task == task})
        for engine in R.ENGINES:
            color, marker, label = ENGINE_STYLE[engine]
            good = [m for m in R.lookup(ms, engine, task) if m.ok]
            if good:
                ax.plot([m.bills / 1e6 for m in good], [m.warm for m in good], marker=marker, color=color, label=label, linewidth=1.8)
            for m in R.lookup(ms, engine, task):  # failed runs are marked, never silently dropped
                if m.status in R.FAILURE_STATUSES:
                    where = ax.get_xaxis_transform()  # x in data units, y as a fraction of the axes height
                    ax.plot([m.bills / 1e6], [0.06], marker="X", color=PALETTE["bad"], linestyle="none", transform=where, clip_on=False)
                    ax.text(m.bills / 1e6, 0.14, fa({"memory_error": "حافظه کم", "timeout": "زمان تمام شد"}.get(m.status, "ناموفق")),
                            transform=where, ha="right", va="bottom", fontsize=8, color=PALETTE["bad"])
        ax.set_xscale("log")
        ax.set_yscale("log")
        ax.yaxis.set_major_locator(LogLocator(base=10, subs=(1.0, 2.0, 5.0)))
        ax.yaxis.set_major_formatter(FuncFormatter(lambda v, _: f"{v:g}"))
        ax.set_xticks([s / 1e6 for s in sizes])
        ax.set_xticklabels([f"{s / 1e6:g}" for s in sizes])
        ax.minorticks_off()
        if ax.get_legend_handles_labels()[0]:
            ax.legend(fontsize=8, frameon=False)

    if len(axes) > len(tasks):
        mem = axes[len(tasks)]
        style_axes(mem, "اوج حافظه — تحلیل کامل", "تعداد قبض (میلیون)", "حافظه (گیگابایت)")
        for engine in R.ENGINES:
            color, marker, label = ENGINE_STYLE[engine]
            good = [m for m in R.lookup(ms, engine, "full_analytics") if m.ok and m.peak_rss_mb]
            if good:
                mem.plot([m.bills / 1e6 for m in good], [m.peak_rss_mb / 1024 for m in good], marker=marker, color=color, label=label, linewidth=1.8)
        if mem.get_legend_handles_labels()[0]:
            mem.legend(fontsize=8, frameon=False)
        for extra in axes[len(tasks) + 1:]:
            extra.set_visible(False)

    env = results.get("environment", {})
    note = f"CPU: {env.get('cpu_cores_logical', '?')}   RAM: {env.get('ram_gb', '?')} GB   pandas {env.get('pandas')}   pyspark {env.get('pyspark')}"
    fig.suptitle(fa("مقایسه‌ی pandas و Spark روی داده‌ی قبض برق"), fontsize=14)
    fig.text(0.5, 0.005, note, ha="center", va="bottom", fontsize=8, color=PALETTE["grey"])
    fig.tight_layout(rect=(0, 0.02, 1, 0.95))
    return fig


def save_figure(results: dict, path, dpi: int = 130) -> None:
    fig = build_figure(results)
    fig.savefig(path, dpi=dpi)
