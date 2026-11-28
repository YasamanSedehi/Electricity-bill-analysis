"""Window creation and the look shared by both GUIs: fonts, colours and the ttk style.

The order matters and follows the Phase 1 findings: DPI awareness first, then the project fonts are registered with
Windows, and only then is the Tk root created (a font registered after the root exists is not found).
"""
from __future__ import annotations

from dataclasses import dataclass

from billing_app.app import formatting as fmt
from billing_app.gui import fonts, rtl

COLORS = {
    "bg": "#f4f6f9",
    "card": "#ffffff",
    "header": "#1f3a5f",
    "header_text": "#ffffff",
    "primary": "#2f6db5",
    "primary_dark": "#24558f",
    "text": "#1f2d3d",
    "muted": "#6b7a8c",
    "border": "#d5dde6",
    "good": "#2e8b57",
    "warn": "#9a7400",
    "bad": "#c0392b",
    "bad_bg": "#fdecea",
    "good_bg": "#e8f5ee",
    "warn_bg": "#fff6dd",
}
STATUS_FG = {"PAID_ON_TIME": COLORS["good"], "PAID_LATE": COLORS["warn"], "UNPAID": COLORS["bad"], "SETTLED": COLORS["muted"]}
STATUS_BG = {"PAID_ON_TIME": COLORS["good_bg"], "PAID_LATE": COLORS["warn_bg"], "UNPAID": COLORS["bad_bg"], "SETTLED": COLORS["bg"]}


@dataclass(frozen=True)
class Theme:
    family: str
    size: int = 10

    def font(self, size: int | None = None, bold: bool = False) -> tuple:
        return (self.family, size or self.size, "bold") if bold else (self.family, size or self.size)

    @property
    def mono(self) -> tuple:
        return ("Consolas", 9)


def scale(root, pixels: int) -> int:
    """Pixels scaled to the screen's DPI (Tk's pixel sizes such as the table row height do not scale by themselves)."""
    try:
        return max(1, int(pixels * root.winfo_fpixels("1i") / 96))
    except Exception:  # noqa: BLE001
        return pixels


def fit_size(width: int, height: int, screen_w: int, screen_h: int, margin_w: int = 40, margin_h: int = 120) -> tuple[int, int, int, int]:
    """(width, height, x, y) of a window that is at most the wished size, always fits on the screen, and is centred.

    ``margin_h`` leaves room for the title bar and the task bar: a window taller than the screen has an unreachable bottom."""
    w = max(480, min(width, screen_w - margin_w))
    h = max(360, min(height, screen_h - margin_h))
    return w, h, max(0, (screen_w - w) // 2), max(0, (screen_h - h) // 2 - 20)


def fit_geometry(widget, width: int, height: int) -> str:
    """A Tk geometry string for a window wished to be ``width`` x ``height`` (at 96 DPI), scaled to this screen and clamped to it."""
    w, h, x, y = fit_size(scale(widget, width), scale(widget, height), widget.winfo_screenwidth(), widget.winfo_screenheight())
    return f"{w}x{h}+{x}+{y}"


def create_root(settings, title: str, geometry: str = "1180x780", minsize: tuple[int, int] = (1000, 660)):
    """A configured Tk root and its Theme. ``geometry`` is the WISHED size: the window is shrunk to fit the screen."""
    import tkinter as tk

    fonts.enable_windows_dpi_awareness()
    fonts.register_tk_fonts(settings.path("paths.fonts_dir"))
    rtl.init_from_settings(settings)
    fmt.configure(settings)
    root = tk.Tk()
    family = fonts.pick_tk_family(settings.get("ui.font_family"), settings.get("ui.fallback_fonts", [])) or "TkDefaultFont"
    theme = Theme(family)
    root.title(rtl.fix_rtl(title))
    wish_w, wish_h = (int(v) for v in geometry.split("+")[0].split("x"))
    root.geometry(fit_geometry(root, wish_w, wish_h))
    root.minsize(min(scale(root, minsize[0]), root.winfo_screenwidth() - 40), min(scale(root, minsize[1]), root.winfo_screenheight() - 120))
    root.configure(bg=COLORS["bg"])
    apply_style(root, theme)
    return root, theme


def apply_style(root, theme: Theme) -> None:
    from tkinter import ttk

    style = ttk.Style(root)
    try:
        style.theme_use("clam")  # the only built-in theme that honours colours on every platform
    except Exception:  # noqa: BLE001
        pass
    style.configure(".", font=theme.font(), background=COLORS["bg"], foreground=COLORS["text"])
    style.configure("TFrame", background=COLORS["bg"])
    style.configure("Card.TFrame", background=COLORS["card"], relief="solid", borderwidth=1, bordercolor=COLORS["border"])
    style.configure("TLabel", background=COLORS["bg"], foreground=COLORS["text"], font=theme.font())
    style.configure("TButton", font=theme.font(), padding=(14, 6))
    style.configure("Accent.TButton", font=theme.font(bold=True), padding=(16, 7), background=COLORS["primary"], foreground="white")
    style.map("Accent.TButton", background=[("active", COLORS["primary_dark"]), ("disabled", COLORS["border"])], foreground=[("disabled", COLORS["muted"])])
    style.configure("TNotebook", background=COLORS["bg"], borderwidth=0)
    style.configure("TNotebook.Tab", font=theme.font(bold=True), padding=(18, 8))
    style.map("TNotebook.Tab", background=[("selected", COLORS["card"])], foreground=[("selected", COLORS["primary_dark"])])
    style.configure("Treeview", font=theme.font(), rowheight=scale(root, 28), background=COLORS["card"], fieldbackground=COLORS["card"], bordercolor=COLORS["border"])
    style.configure("Treeview.Heading", font=theme.font(bold=True), background="#e8eef5", foreground=COLORS["text"], padding=(6, 6))
    style.map("Treeview", background=[("selected", "#cfe0f5")], foreground=[("selected", COLORS["text"])])
    style.configure("TEntry", padding=6)
    style.configure("TCombobox", padding=5)
    style.configure("TLabelframe", background=COLORS["bg"], bordercolor=COLORS["border"])
    style.configure("TLabelframe.Label", background=COLORS["bg"], foreground=COLORS["primary_dark"], font=theme.font(bold=True))
