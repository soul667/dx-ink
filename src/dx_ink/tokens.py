"""DX Ink design tokens: minimalist DX Paper & Obsidian aesthetic (shared with DX PinShot & DX Writing)."""
from __future__ import annotations

from dataclasses import dataclass

SERIF_CSS = '"Newsreader", "Noto Serif CJK SC", "Noto Serif", "Source Han Serif SC", Georgia, serif'
MONO_CSS = '"JetBrains Mono", "DejaVu Sans Mono", "Noto Sans Mono", monospace'
SANS_CSS = '"Inter", "Noto Sans CJK SC", "PingFang SC", sans-serif'


@dataclass(frozen=True)
class Theme:
    name: str
    bg_page: str
    bg_panel: str
    bg_subtle: str
    bg_card: str
    grid_dot: str
    text_primary: str
    text_secondary: str
    text_muted: str
    border_hairline: str
    border_strong: str
    ink_primary: str
    ink_redline: str
    accent_brass: str
    accent_tint: str
    win_sage: str
    win_tint: str
    fidget_glow: str


PAPER_THEME = Theme(
    name="paper",
    bg_page="#FAF9F5",
    bg_panel="#FFFFFF",
    bg_subtle="#F2EFE7",
    bg_card="#F6F3EB",
    grid_dot="#DFDAD0",
    text_primary="#191817",
    text_secondary="#575551",
    text_muted="#8C8982",
    border_hairline="#E6E2D8",
    border_strong="#A39D93",
    ink_primary="#1A1918",
    ink_redline="#B0302E",
    accent_brass="#B89B67",
    accent_tint="rgba(184, 155, 103, 0.16)",
    win_sage="#2D6A4F",
    win_tint="rgba(45, 106, 79, 0.14)",
    fidget_glow="#B89B67",
)

OBSIDIAN_THEME = Theme(
    name="obsidian",
    bg_page="#121211",
    bg_panel="#1A1A18",
    bg_subtle="#21201E",
    bg_card="#1D1C1A",
    grid_dot="#2A2925",
    text_primary="#ECEAE4",
    text_secondary="#A6A39B",
    text_muted="#706D66",
    border_hairline="#2C2B27",
    border_strong="#6A665E",
    ink_primary="#F0EDE6",
    ink_redline="#E07A7A",
    accent_brass="#C2A36B",
    accent_tint="rgba(194, 163, 107, 0.18)",
    win_sage="#74C69D",
    win_tint="rgba(116, 198, 157, 0.16)",
    fidget_glow="#74C69D",
)


def get_theme(name: str = "paper") -> Theme:
    return OBSIDIAN_THEME if (name or "").strip().lower() == "obsidian" else PAPER_THEME
