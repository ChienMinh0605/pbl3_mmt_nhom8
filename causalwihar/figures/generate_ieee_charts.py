#!/usr/bin/env python3
"""Generate 4 authentic IEEE Transactions-style data figures for CausalWiHAR.

Style modeled directly on IEEE TMC / ToN / TWC publications:
  - Serif typography (DejaVu Serif + STIX math), pure black text
  - Full 4-sided thin black axis box, inward ticks, light dashed grid
  - Muted print-safe colors + subtle hatching + crisp 0.65 pt black bar edges
  - No top chart titles; subfigure labels (a), (b) placed below panels
  - Rectangular black-bordered legend boxes; plain text delta annotations
  - Outputs: 300-DPI PNG + vector PDF (pdf.fonttype = 42)
"""

from pathlib import Path
import numpy as np
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import matplotlib.patches as patches
from matplotlib.ticker import FixedLocator, FixedFormatter

OUT_DIR = Path(__file__).resolve().parent

# Restrained, print-safe IEEE Transactions palette
BLUE = "#1F4E79"       # Proposed (CausalWiHAR)
BLUE_LIGHT = "#EBF2F8"
RED = "#B83A2D"        # FALL / 500 ms budget / SRAM limit
RED_LIGHT = "#FBECEB"
GREEN = "#2B6E5C"      # LIE_DOWN / PTCM / D->E=0
GREEN_LIGHT = "#E9F4F0"
OCHRE = "#D9822B"      # B3 Causal CNN-GRU
GRAY_LIGHT = "#D9D9D9" # B2
GRAY_MID = "#A6A6A6"   # B4a
GRAY_DARK = "#6E6E6E"  # B4b
BLACK = "#000000"
TEXT_SUB = "#333333"
GRID = "#CCCCCC"

plt.rcParams.update({
    "font.family": "serif",
    "font.serif": ["DejaVu Serif", "Times New Roman", "Times"],
    "mathtext.fontset": "stix",
    "font.size": 8.8,
    "axes.labelsize": 9.2,
    "axes.labelcolor": BLACK,
    "xtick.color": BLACK,
    "ytick.color": BLACK,
    "text.color": BLACK,
    "axes.edgecolor": BLACK,
    "axes.linewidth": 0.75,
    "xtick.direction": "in",
    "ytick.direction": "in",
    "xtick.top": True,
    "ytick.right": True,
    "xtick.major.size": 3.5,
    "ytick.major.size": 3.5,
    "xtick.minor.size": 2.0,
    "ytick.minor.size": 2.0,
    "xtick.major.width": 0.65,
    "ytick.major.width": 0.65,
    "hatch.linewidth": 0.55,
    "pdf.fonttype": 42,
    "ps.fonttype": 42,
    "figure.facecolor": "white",
    "axes.facecolor": "white",
    "savefig.facecolor": "white",
})


def save_fig(fig, stem: str):
    fig.savefig(OUT_DIR / f"{stem}.png", dpi=300, bbox_inches="tight", pad_inches=0.08)
    fig.savefig(OUT_DIR / f"{stem}.pdf", bbox_inches="tight", pad_inches=0.06)
    plt.close(fig)
    print(f"Saved {stem}.png and {stem}.pdf")


def style_ieee_ax(ax, y_grid=True, x_grid=False):
    for spine in ax.spines.values():
        spine.set_visible(True)
        spine.set_color(BLACK)
        spine.set_linewidth(0.75)
    ax.set_axisbelow(True)
    ax.tick_params(which="both", direction="in", top=True, right=True)
    if y_grid:
        ax.yaxis.grid(True, linestyle="--", linewidth=0.5, color=GRID, alpha=0.85)
    if x_grid:
        ax.xaxis.grid(True, linestyle="--", linewidth=0.5, color=GRID, alpha=0.85)


# ---------------------------------------------------------------------------
# Fig. 3 — Baseline Comparison (B1–B4 vs CausalWiHAR-Ens5)
# ---------------------------------------------------------------------------
def make_fig3():
    splits = [
        "LOSO Room-A\n(18 sessions)",
        "Cross-Location\n(Loc-A1 ↔ Loc-A2)",
        "Test-A Holdout\n(5 sessions)",
        "Room-B\n(Cross-Room, 13 sess.)",
    ]
    series = [
        ("B1: RT-Fall (SVM)",         [0.464, 0.444, 0.456, 0.319], "white",    "///"),
        ("B2: SenseFi ResNet1D",      [0.591, 0.500, 0.572, 0.331], GRAY_LIGHT, ""),
        ("B4a: Global MK-MMD",        [np.nan, 0.545, np.nan, 0.281], GRAY_MID, "..."),
        ("B4b: KNN-MMD (1-shot)",     [np.nan, 0.491, np.nan, 0.336], GRAY_DARK,""),
        ("B3: Causal CNN-GRU*",       [0.904, 0.814, 0.912, 0.473], OCHRE,      "\\\\\\"),
        ("CausalWiHAR-Ens5 (Ours)",   [0.935, 0.864, 0.914, 0.431], BLUE,       ""),
    ]

    fig, ax = plt.subplots(figsize=(8.8, 4.15))
    style_ieee_ax(ax, y_grid=True, x_grid=False)

    x_centers = np.arange(len(splits))
    bar_w = 0.128
    gap = 0.012

    for i, (label, vals, color, hatch) in enumerate(series):
        for j, v in enumerate(vals):
            if np.isnan(v):
                continue
            present_idx = [k for k, (_, svals, _, _) in enumerate(series) if not np.isnan(svals[j])]
            pos = present_idx.index(i)
            n_present = len(present_idx)
            offset = (pos - (n_present - 1) / 2.0) * (bar_w + gap)
            xpos = x_centers[j] + offset
            ax.bar(
                xpos, v, width=bar_w, color=color, edgecolor=BLACK, linewidth=0.65,
                hatch=hatch if hatch else None,
                label=label if j == (1 if "B4" in label else 0) else None,
                zorder=3,
            )
            if j == 3 and "CausalWiHAR" in label:
                ax.text(
                    xpos, v - 0.025, f"{v:.3f}",
                    ha="center", va="top", fontsize=6.7, fontweight="bold",
                    color="white", rotation=90, zorder=5,
                )
            else:
                ax.text(
                    xpos, v + 0.014, f"{v:.3f}",
                    ha="center", va="bottom", fontsize=6.6,
                    fontweight="bold" if "CausalWiHAR" in label else "normal",
                    color=BLACK, rotation=90,
                )

    # Room-B Frozen BN (A2) marker — clean IEEE diamond + thin black arrow
    rb_j = 3
    cw_xpos = x_centers[rb_j] + (5 - 2.5) * (bar_w + gap)
    ax.plot([cw_xpos, cw_xpos], [0.431, 0.510], linestyle=":", linewidth=0.95, color=BLACK, zorder=4)
    ax.scatter(
        [cw_xpos], [0.510], marker="D", s=34, facecolor="white", edgecolor=GREEN,
        linewidth=1.5, zorder=5, label="Frozen BN (A2, Room-B)",
    )
    ax.annotate(
        "Frozen BN (A2): 0.510",
        xy=(cw_xpos, 0.518), xytext=(cw_xpos - 0.28, 0.675),
        ha="center", va="bottom", fontsize=7.5, color=BLACK,
        arrowprops=dict(arrowstyle="->", color=BLACK, lw=0.75, shrinkA=1, shrinkB=4),
        zorder=6,
    )

    ax.set_xticks(x_centers)
    ax.set_xticklabels(splits, fontsize=8.7)
    ax.set_ylabel("Macro-F1 Score (6-Class Stream)")
    ax.set_ylim(0.0, 1.09)
    ax.set_yticks(np.arange(0.0, 1.01, 0.2))
    ax.set_xlim(-0.52, 3.52)
    ax.tick_params(axis="x", top=False)

    # Ordered rectangular IEEE legend
    handles, labels = ax.get_legend_handles_labels()
    order_map = {lbl: idx for idx, lbl in enumerate(labels)}
    desired = [
        "B1: RT-Fall (SVM)",
        "B2: SenseFi ResNet1D",
        "B4a: Global MK-MMD",
        "B4b: KNN-MMD (1-shot)",
        "B3: Causal CNN-GRU*",
        "CausalWiHAR-Ens5 (Ours)",
        "Frozen BN (A2, Room-B)",
    ]
    h_ord = [handles[order_map[d]] for d in desired if d in order_map]
    l_ord = [d for d in desired if d in order_map]
    ax.legend(
        h_ord, l_ord, loc="upper center", bbox_to_anchor=(0.5, 1.18),
        ncol=4, frameon=True, fancybox=False, edgecolor=TEXT_SUB,
        facecolor="white", framealpha=1.0, fontsize=7.6,
        handlelength=1.8, columnspacing=1.2, borderpad=0.45,
    ).get_frame().set_linewidth(0.6)

    fig.text(
        0.09, -0.025,
        "*B3 LOSO Room-A uses K = 3 seeds (other B3 splits and CausalWiHAR-Ens5 use K = 5, d = 10 s). "
        "B4a/B4b are cross-domain UDA baselines.",
        fontsize=7.3, color=TEXT_SUB, style="italic",
    )
    save_fig(fig, "fig3_baseline_comparison")


# ---------------------------------------------------------------------------
# Fig. 4 — Ablation Study (A1 -> A2 -> A3 -> CausalWiHAR-Ens5)
# ---------------------------------------------------------------------------
def make_fig4():
    configs = [
        "A1\n(CD-CNN only)",
        "A2\n(Frozen BN)",
        "A3\n(w/o PTCM)",
        "CausalWiHAR\n-Ens5",
    ]
    data_cl = np.array([
        [0.655, 0.716, 0.490],  # A1
        [0.826, 0.823, 0.579],  # A2
        [0.848, 0.884, 0.569],  # A3
        [0.864, 0.875, 0.657],  # Full
    ])
    data_loso = np.array([
        [0.707, 0.803, 0.649],  # A1
        [0.915, 0.956, 0.875],  # A2
        [0.929, 0.952, 0.864],  # A3
        [0.935, 0.943, 0.879],  # Full
    ])
    metrics = [
        ("Macro-F1",    BLUE,  ""),
        ("FALL F1",     RED,   "///"),
        ("LIE_DOWN F1", GREEN, "..."),
    ]

    fig, axes = plt.subplots(1, 2, figsize=(9.2, 4.05), sharey=True)
    plt.subplots_adjust(wspace=0.06)

    x = np.arange(len(configs))
    bar_w = 0.242

    sub_labels = [
        "(a) Cross-Location (Loc-A1 ↔ Loc-A2)",
        "(b) LOSO Room-A (18 sessions)",
    ]

    for ax, mat, sub_lbl in zip(axes, [data_cl, data_loso], sub_labels):
        style_ieee_ax(ax, y_grid=True, x_grid=False)
        for m_idx, (m_name, color, hatch) in enumerate(metrics):
            xpos = x + (m_idx - 1) * (bar_w + 0.014)
            bars = ax.bar(
                xpos, mat[:, m_idx], width=bar_w, color=color,
                edgecolor=BLACK, linewidth=0.65, hatch=hatch if hatch else None,
                label=m_name, zorder=3,
            )
            for b_idx, b in enumerate(bars):
                h = b.get_height()
                ax.text(
                    b.get_x() + b.get_width() / 2.0, h + 0.012, f"{h:.3f}",
                    ha="center", va="bottom", fontsize=6.5,
                    fontweight="bold" if b_idx == 3 else "normal",
                    color=BLACK, rotation=90,
                )

        # Very subtle background shade on final proposed column
        ax.axvspan(2.55, 3.45, color="#F2F2F2", alpha=0.85, zorder=0)
        ax.set_xticks(x)
        ax.set_xticklabels(configs, fontsize=8.0)
        ax.tick_params(axis="x", top=False)
        ax.set_ylim(0.35, 1.15)
        ax.set_yticks(np.arange(0.4, 1.01, 0.1))
        ax.set_xlim(-0.52, 3.52)
        # IEEE subfigure caption placed BELOW the axis
        ax.set_xlabel(sub_lbl, fontsize=9.0, labelpad=7)

    axes[0].set_ylabel("F1 Score (K = 5, d = 10 s)")

    # Plain minimal black serif annotations + thin black arrows
    axes[0].annotate(
        "+0.209 Macro\n(D→E: 31.7%→0.2%)",
        xy=(0 - bar_w - 0.014, 0.742), xytext=(0.45, 1.060),
        ha="center", va="center", fontsize=7.0, color=BLACK,
        arrowprops=dict(arrowstyle="->", color=BLACK, lw=0.72, connectionstyle="arc3,rad=0.16"),
        zorder=6,
    )
    axes[0].annotate(
        "+0.088 LIE\n(PTCM)",
        xy=(3 + bar_w + 0.014, 0.745), xytext=(2.82, 1.065),
        ha="center", va="center", fontsize=7.0, color=BLACK,
        arrowprops=dict(arrowstyle="->", color=BLACK, lw=0.72, connectionstyle="arc3,rad=-0.20"),
        zorder=6,
    )
    axes[1].annotate(
        "+0.228 Macro\n(D→E: 32.1%→0.0%)",
        xy=(0 - bar_w - 0.014, 0.798), xytext=(0.45, 1.075),
        ha="center", va="center", fontsize=7.0, color=BLACK,
        arrowprops=dict(arrowstyle="->", color=BLACK, lw=0.72, connectionstyle="arc3,rad=0.16"),
        zorder=6,
    )

    handles, labels = axes[0].get_legend_handles_labels()
    leg = fig.legend(
        handles, labels, loc="upper center", bbox_to_anchor=(0.5, 1.03),
        ncol=3, frameon=True, fancybox=False, edgecolor=TEXT_SUB,
        facecolor="white", framealpha=1.0, fontsize=8.3,
        handlelength=1.8, columnspacing=1.8, borderpad=0.4,
    )
    leg.get_frame().set_linewidth(0.6)
    save_fig(fig, "fig4_ablation_study")


# ---------------------------------------------------------------------------
# Fig. 5 — Normalized Confusion Matrix on Test-A (KNN-MMD Fig. 4a IEEE style)
# ---------------------------------------------------------------------------
def make_fig5():
    classes = ["FALL", "LIE_DOWN", "DOWN", "WALK", "EMPTY", "KHAC"]
    cm = np.array([
        [142,  18,    0,    0,    0,    0],  # FALL (160)
        [  0, 337,    0,    0,    0,   23],  # LIE_DOWN (360)
        [  1,   0, 3384,    0,    0,  117],  # DOWN (3502)
        [  0,   0,    0, 1983,    0,    4],  # WALK (1987)
        [  0,   0,   36,    0, 1254,  450],  # EMPTY (1740)
        [  0,  44,  258,   21,  205, 8846],  # KHAC (9374)
    ])
    row_sums = cm.sum(axis=1, keepdims=True)
    cm_pct = 100.0 * cm / row_sums

    fig, ax = plt.subplots(figsize=(6.0, 5.05))
    im = ax.imshow(cm_pct, cmap="Blues", vmin=0, vmax=100, aspect="equal")

    for i in range(6):
        for j in range(6):
            val_pct = cm_pct[i, j]
            val_cnt = cm[i, j]
            txt_col = "white" if val_pct > 55 else BLACK
            if val_cnt == 0:
                ax.text(
                    j, i, "0.0%\n(0)", ha="center", va="center",
                    fontsize=7.0,
                    color=GREEN if (i == 2 and j == 4) else "#666666",
                    fontweight="bold" if (i == 2 and j == 4) else "normal",
                )
            else:
                ax.text(
                    j, i, f"{val_pct:.1f}%\n({val_cnt:,})", ha="center", va="center",
                    fontsize=7.0, color=txt_col,
                    fontweight="bold" if i == j else "normal",
                )

    # Crisp thin rectangle highlighting (DOWN, EMPTY) = 0.0%
    rect = patches.Rectangle(
        (4 - 0.47, 2 - 0.47), 0.94, 0.94,
        linewidth=1.8, edgecolor=GREEN, facecolor="none", zorder=5,
    )
    ax.add_patch(rect)
    ax.text(4.0, 2.34, "D→E = 0", ha="center", va="center", fontsize=6.0, fontweight="bold", color=GREEN)

    ax.set_xticks(np.arange(6))
    ax.set_yticks(np.arange(6))
    ax.set_xticklabels(classes, fontsize=8.0, rotation=25, ha="right")
    ax.set_yticklabels(classes, fontsize=8.0)
    ax.set_xlabel("Predicted Class", fontsize=9.2, labelpad=6)
    ax.set_ylabel("True Class", fontsize=9.2, labelpad=6)
    ax.tick_params(which="major", direction="out", top=False, right=False)

    # Clean row support counts outside right spine
    for i, total in enumerate(row_sums.flatten()):
        ax.text(5.58, i, f"n={total:,}", ha="left", va="center", fontsize=7.0, color=TEXT_SUB)

    # Subtle white dividers inside heatmap + crisp black outer spine
    ax.set_xticks(np.arange(-0.5, 6, 1), minor=True)
    ax.set_yticks(np.arange(-0.5, 6, 1), minor=True)
    ax.grid(which="minor", color="white", linestyle="-", linewidth=1.0)
    ax.tick_params(which="minor", bottom=False, left=False, top=False, right=False)
    for spine in ax.spines.values():
        spine.set_visible(True)
        spine.set_color(BLACK)
        spine.set_linewidth(0.8)

    cbar = fig.colorbar(im, ax=ax, fraction=0.044, pad=0.14, ticks=[0, 25, 50, 75, 100])
    cbar.ax.set_yticklabels(["0%", "25%", "50%", "75%", "100%"], fontsize=7.8)
    cbar.ax.tick_params(direction="in", width=0.6)
    cbar.set_label("Row-Normalized Recall (%)", fontsize=8.5)
    cbar.outline.set_edgecolor(BLACK)
    cbar.outline.set_linewidth(0.65)

    save_fig(fig, "fig5_confusion_matrix_testA")


# ---------------------------------------------------------------------------
# Fig. 6 — Model Footprint Pareto vs Measured ESP32-S3 Real-Time Latency
# ---------------------------------------------------------------------------
def make_fig6():
    fig, (ax1, ax2) = plt.subplots(
        1, 2, figsize=(9.85, 4.15), gridspec_kw={"width_ratios": [1.08, 1.0]}
    )
    plt.subplots_adjust(wspace=0.35)

    # --- Panel (a): Flash KB (log) vs Cross-Location Macro-F1 ---
    style_ieee_ax(ax1, y_grid=True, x_grid=True)
    ax1.set_xscale("log")

    # Subtle infeasible region (> 2.5 MB) with faint hatch (IEEE print-safe)
    ax1.axvspan(2500, 120000, facecolor="#F5EAEA", hatch="///", edgecolor="#DDBDBD",
                linewidth=0.0, alpha=0.55, zorder=0)
    ax1.axvline(2500, color=RED, linestyle=":", linewidth=1.0, zorder=1)
    ax1.axvline(21800, color=RED, linestyle="--", linewidth=0.95, zorder=1)
    ax1.axvline(44800, color=BLACK, linestyle="-.", linewidth=0.9, zorder=1)

    ax1.text(
        18000, 0.415, "CSI-BERT2\n(21.8 MB, 515.9 MFLOPs)",
        ha="right", va="bottom", fontsize=6.6, color=RED, rotation=90,
        bbox=dict(boxstyle="square,pad=0.10", facecolor="#F5EAEA", edgecolor="none", alpha=0.90),
    )
    ax1.text(
        52000, 0.415, "ResNet18\n(44.8 MB, KNN-MMD orig.)",
        ha="left", va="bottom", fontsize=6.6, color=BLACK, rotation=90,
        bbox=dict(boxstyle="square,pad=0.10", facecolor="#F5EAEA", edgecolor="none", alpha=0.90),
    )
    ax1.text(
        17500, 0.918, "Exceeds ESP32-S3\n512 KB SRAM budget",
        ha="center", va="center", fontsize=6.9, color=RED,
        bbox=dict(boxstyle="square,pad=0.22", facecolor="white", edgecolor=RED, linewidth=0.65),
    )

    # Dashed Pareto frontier connecting CausalWiHAR FP32 variants
    ax1.plot([156.5, 467.9, 779.2], [0.836, 0.847, 0.864],
             linestyle="--", color=BLUE, linewidth=1.1, zorder=2)

    # Baselines (distinct muted markers with thin black outlines)
    ax1.scatter([265.6], [0.545], s=44, marker="s", color=GRAY_MID, edgecolor=BLACK, linewidth=0.65, zorder=4)
    ax1.text(265.6, 0.592, "B4a: Global\nMK-MMD", ha="center", va="center", fontsize=6.6, color=BLACK)

    ax1.scatter([444.1], [0.500], s=44, marker="s", color=GRAY_LIGHT, edgecolor=BLACK, linewidth=0.65, zorder=4)
    ax1.text(470, 0.445, "B2: SenseFi\nResNet1D", ha="center", va="center", fontsize=6.6, color=BLACK)

    ax1.scatter([1079.0], [0.814], s=54, marker="^", color=OCHRE, edgecolor=BLACK, linewidth=0.65, zorder=4)
    ax1.text(1080, 0.742, "B3: Causal\nCNN-GRU (K=5)", ha="center", va="center", fontsize=6.6, color=BLACK)

    # CausalWiHAR FP32 variants
    ax1.scatter([156.5], [0.836], s=50, marker="o", color=GREEN, edgecolor=BLACK, linewidth=0.65, zorder=5)
    ax1.annotate("Single\n156.5 KB", xy=(156.5, 0.826), xytext=(148, 0.750),
                 ha="center", va="center", fontsize=6.5, color=BLACK,
                 arrowprops=dict(arrowstyle="-", color=BLACK, lw=0.6))

    ax1.scatter([467.9], [0.847], s=52, marker="o", color=GREEN, edgecolor=BLACK, linewidth=0.65, zorder=5)
    ax1.annotate("Ens3\n467.9 KB", xy=(467.9, 0.837), xytext=(445, 0.778),
                 ha="center", va="center", fontsize=6.5, color=BLACK,
                 arrowprops=dict(arrowstyle="-", color=BLACK, lw=0.6))

    ax1.scatter([779.2], [0.864], s=60, marker="o", color=BLUE, edgecolor=BLACK, linewidth=0.7, zorder=5)
    ax1.text(905, 0.864, "Ens5 FP32\n(779.2 KB)", ha="left", va="center",
             fontsize=6.0, fontweight="bold", color=BLUE, zorder=6)

    # Pareto-optimal Ens5 INT8 star (classic IEEE steel blue with thin black edge)
    ax1.scatter([252.4], [0.864], s=145, marker="*", color=BLUE, edgecolor=BLACK, linewidth=0.7, zorder=6)
    ax1.annotate(
        "Ens5 INT8\n(252.4 KB, 3.17×↓)",
        xy=(252.4, 0.873), xytext=(320, 0.942),
        ha="center", va="center", fontsize=6.2, fontweight="bold", color=BLUE,
        arrowprops=dict(arrowstyle="->", color=BLACK, lw=0.7, shrinkB=4),
        zorder=7,
    )

    ax1.set_xlim(90, 125000)
    ax1.set_ylim(0.395, 0.985)
    ax1.xaxis.set_major_locator(FixedLocator([100, 300, 1000, 3000, 10000, 50000]))
    ax1.xaxis.set_major_formatter(FixedFormatter(["100 KB", "300 KB", "1 MB", "3 MB", "10 MB", "50 MB"]))
    ax1.tick_params(axis="x", labelsize=7.5)
    ax1.set_ylabel("Cross-Location Macro-F1")
    ax1.set_xlabel("Model Flash Footprint (log scale)\n\n(a) Accuracy vs. Memory Footprint", fontsize=8.8, labelpad=4)

    # --- Panel (b): Measured ESP32-S3 N16R8 Latency per 500 ms Hop ---
    style_ieee_ax(ax2, y_grid=False, x_grid=True)

    modes = [
        "Batch K=1 (INT8)",
        "Batch K=3 (INT8)",
        "Batch K=5 (INT8)",
        "Live K=5 (INT8,\nTest-A)",
        "Live K=5 (FP32,\nTest-A)",
        "TX↔RX Soak\n114 s (FP32)",
    ]
    y = np.arange(len(modes))
    h = 0.56

    for idx, val, lbl in [
        (0, 34.38,  "34.4 ms (6.9%)"),
        (1, 90.70,  "90.7 ms (18.1%)"),
        (2, 146.93, "146.9 ms (29.4%)"),
    ]:
        ax2.barh(y[idx], val, height=h, color=GRAY_LIGHT, edgecolor=BLACK, linewidth=0.65, hatch="///", zorder=3)
        ax2.text(val + 8, y[idx], lbl, va="center", ha="left", fontsize=7.0, color=BLACK)

    # Stacked Live Stream K=5 INT8 (idx 3) and FP32 (idx 4)
    int8_parts = [0.62, 70.90, 16.02, 90.43]
    fp32_parts = [0.62, 85.32, 16.00, 96.73]
    comp_defs = [
        ("SI-CSI",  GRAY_DARK, ""),
        ("CD-CNN",  BLUE,      ""),
        ("PTCM",    OCHRE,     ""),
        ("BD-TCN",  GREEN,     "///"),
    ]
    for row_idx, parts, total_lbl in [
        (3, int8_parts, "178.0 ms (35.6%)"),
        (4, fp32_parts, "198.7 ms (39.7%)"),
    ]:
        left = 0.0
        for (cname, ccol, ht), val in zip(comp_defs, parts):
            ax2.barh(
                y[row_idx], val, left=left, height=h, color=ccol,
                edgecolor=BLACK, linewidth=0.55, hatch=ht if ht else None,
                label=cname if row_idx == 4 else None,
                zorder=3,
            )
            left += val
        ax2.text(left + 8, y[row_idx], total_lbl, va="center", ha="left", fontsize=7.0, color=BLACK)

    # TX<->RX Live Soak 114 s FP32 (idx 5)
    ax2.barh(y[5], 191.3, height=h, color=BLUE, edgecolor=BLACK, linewidth=0.65, zorder=3)
    ax2.plot([196.5, 196.5], [y[5] - 0.16, y[5] + 0.16], color=RED, linewidth=1.6, zorder=4)
    ax2.text(204, y[5], "191.3 ms (38.3%)\nqdrop = 0 (max 196.5)", va="center", ha="left",
             fontsize=6.8, color=BLACK)

    # 500 ms Real-Time Budget Line (plain IEEE label, no pill box)
    ax2.axvline(500, color=RED, linestyle="--", linewidth=1.25, zorder=4)
    ax2.text(
        488, 2.35, "500 ms\nReal-Time\nHop Budget",
        ha="right", va="center", fontsize=7.1, color=RED, fontweight="bold",
        bbox=dict(boxstyle="square,pad=0.18", facecolor="white", edgecolor=RED, linewidth=0.6),
    )

    ax2.set_yticks(y)
    ax2.set_yticklabels(modes, fontsize=7.7)
    ax2.tick_params(axis="y", right=False)
    ax2.set_xlim(0, 560)
    ax2.set_xticks([0, 100, 200, 300, 400, 500])
    ax2.set_ylim(-0.6, 5.65)
    ax2.set_xlabel("Measured Inference Latency per Hop (ms)\n\n(b) Measured ESP32-S3 N16R8 Latency (240 MHz)", fontsize=8.8, labelpad=4)

    leg = ax2.legend(
        loc="lower right", bbox_to_anchor=(0.985, 0.03),
        ncol=2, frameon=True, fancybox=False, facecolor="white",
        edgecolor=TEXT_SUB, framealpha=1.0, fontsize=6.9,
        title="Live Stream Breakdown", title_fontsize=6.9, handlelength=1.6,
    )
    leg.get_frame().set_linewidth(0.6)

    save_fig(fig, "fig6_esp32s3_tradeoff_latency")


if __name__ == "__main__":
    make_fig3()
    make_fig4()
    make_fig5()
    make_fig6()
