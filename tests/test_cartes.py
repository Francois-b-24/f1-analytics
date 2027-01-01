"""Le tracé du circuit doit tenir en entier dans le cadre — hors ligne."""
import matplotlib
import numpy as np
import pandas as pd
import pytest

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402

from src.data import figure_carte_rapports, figure_carte_vitesse  # noqa: E402


@pytest.mark.parametrize("creer", [figure_carte_vitesse, figure_carte_rapports])
@pytest.mark.parametrize("largeur, hauteur", [(1000, 1000), (4000, 400), (400, 4000)])
def test_trace_non_rogne(creer, largeur, hauteur):
    """L'épaisseur du trait compte : il déborde des points extrêmes."""
    angle = np.linspace(0, 2 * np.pi, 200)
    fig = creer(pd.DataFrame({
        "X": np.cos(angle) * largeur,
        "Y": np.sin(angle) * hauteur,
        "Speed": 200 + 80 * np.sin(angle),
        "nGear": (np.arange(200) // 25 % 8 + 1).astype(float),
    }))
    try:
        fig.canvas.draw()
        ax = fig.axes[0]
        piste = ax.lines[0]
        demi_trait = piste.get_linewidth() / 2 * fig.dpi / 72
        pixels = ax.transData.transform(piste.get_xydata())
        cadre = ax.get_window_extent()

        assert pixels[:, 0].min() - demi_trait >= cadre.x0
        assert pixels[:, 0].max() + demi_trait <= cadre.x1
        assert pixels[:, 1].min() - demi_trait >= cadre.y0
        assert pixels[:, 1].max() + demi_trait <= cadre.y1
    finally:
        plt.close(fig)
