"""Matplotlib set-up shared by the benchmark figure, the admin dashboard and the customer's consumption chart.

Figures are built with ``matplotlib.figure.Figure`` directly (not ``pyplot``), so the same function can draw into a PNG
file or into a Tk canvas without touching any global state. Persian text goes through ``rtl.chart_text``, which (on
Matplotlib >= 3.11) only adds invisible direction marks, because Matplotlib lays Persian out itself through libraqm.
"""
from __future__ import annotations

from billing_app.gui import fonts, rtl

PALETTE = {
    "primary": "#2f6db5",
    "accent": "#e8741a",
    "good": "#2e8b57",
    "bad": "#c0392b",
    "grey": "#7f8c8d",
    "light": "#dfe6ee",
}
SERIES_COLORS = ("#2f6db5", "#e8741a", "#2e8b57", "#8e44ad", "#c0392b", "#16a085", "#7f8c8d")

_family: str | None = None


def setup_matplotlib(settings) -> str:
    """Register the project fonts with Matplotlib and make the configured Persian font the default. Returns the family."""
    global _family
    import matplotlib

    rtl.init_from_settings(settings)
    fonts.register_matplotlib_fonts(settings.path("paths.fonts_dir"))
    candidates = [settings.get("ui.font_family"), *settings.get("ui.fallback_fonts", [])]
    _family = fonts.pick_matplotlib_family([c for c in candidates if c])
    matplotlib.rcParams["font.family"] = [_family, "DejaVu Sans"]  # DejaVu covers anything the Persian font lacks
    matplotlib.rcParams["axes.unicode_minus"] = False
    return _family


def fa(text: str) -> str:
    """Persian (or mixed) text prepared for a Matplotlib label."""
    return rtl.chart_text(text)


def new_figure(width: float = 8.0, height: float = 4.2, dpi: int = 100):
    from matplotlib.figure import Figure

    return Figure(figsize=(width, height), dpi=dpi, facecolor="white")


def style_axes(ax, title: str | None = None, xlabel: str | None = None, ylabel: str | None = None) -> None:
    """Light grid, no top/right frame, Persian title and labels."""
    if title:
        ax.set_title(fa(title), fontsize=11, pad=8)
    if xlabel:
        ax.set_xlabel(fa(xlabel), fontsize=9)
    if ylabel:
        ax.set_ylabel(fa(ylabel), fontsize=9)
    ax.grid(True, color=PALETTE["light"], linewidth=0.8)
    ax.set_axisbelow(True)
    for side in ("top", "right"):
        ax.spines[side].set_visible(False)
    ax.tick_params(labelsize=8)
