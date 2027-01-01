"""Plusieurs visiteurs en même temps — hors ligne.

Streamlit sert chaque visiteur dans son propre thread, mais deux ressources
sont communes à tout le processus :

* **matplotlib**, dont `pyplot` tient un registre global de figures : un
  graphique ne doit ni échouer ni se mélanger à celui d'un autre visiteur ;
* **le quota OpenF1** : des visiteurs qui ouvrent la même session doivent
  partager un seul chargement, sans quoi l'API répond 429.
"""
from __future__ import annotations

import io
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402
import pytest  # noqa: E402

from src import data as donnees  # noqa: E402
from src import openf1  # noqa: E402

VISITEURS = 8


def _png(fig) -> bytes:
    tampon = io.BytesIO()
    fig.savefig(tampon, format="png")
    plt.close(fig)
    return tampon.getvalue()


def _tours(decalage: int) -> pd.DataFrame:
    return pd.DataFrame([
        {"Driver": f"P{rang:02d}", "LapNumber": tour,
         "Position": float((rang + tour + decalage) % 10 + 1)}
        for rang in range(10) for tour in range(1, 21)
    ])


def _telemetrie(phase: float) -> pd.DataFrame:
    angle = np.linspace(0, 2 * np.pi, 200)
    return pd.DataFrame({
        "X": np.cos(angle) * 1000,
        "Y": np.sin(angle + phase) * 600,
        "Speed": 200 + 80 * np.sin(3 * angle + phase),
        "nGear": (np.arange(200) // 25 % 8 + 1).astype(float),
    })


# Six graphiques tous différents : un mélange entre visiteurs se verrait.
GRAPHIQUES = [
    lambda: donnees.figure_positions_par_tour(_tours(0)),
    lambda: donnees.figure_positions_par_tour(_tours(3)),
    lambda: donnees.figure_carte_vitesse(_telemetrie(0.0)),
    lambda: donnees.figure_carte_vitesse(_telemetrie(0.7)),
    lambda: donnees.figure_carte_rapports(_telemetrie(0.0)),
    lambda: donnees.figure_carte_rapports(_telemetrie(0.7)),
]


def test_graphiques_simultanes_identiques_a_un_rendu_isole(monkeypatch):
    plt.close("all")
    attendus = [_png(creer()) for creer in GRAPHIQUES]
    assert len(set(attendus)) == len(GRAPHIQUES)

    # Pause entre la création d'une figure et son dessin : d'autres visiteurs
    # ouvrent la leur entre-temps. Tout code qui dessinerait sur la figure
    # « courante » de pyplot (`plt.gca()`, `plt.title()`…) se trompe alors de cible.
    creer_figure = plt.subplots

    def _subplots_lents(*args, **kwargs):
        resultat = creer_figure(*args, **kwargs)
        time.sleep(0.02)
        return resultat

    monkeypatch.setattr(plt, "subplots", _subplots_lents)

    def visiter(i: int) -> bool:
        rang = i % len(GRAPHIQUES)
        return _png(GRAPHIQUES[rang]()) == attendus[rang]

    with ThreadPoolExecutor(VISITEURS) as visiteurs:
        resultats = list(visiteurs.map(visiter, range(48)))

    assert all(resultats), f"{resultats.count(False)} graphiques altérés sur {len(resultats)}"
    assert plt.get_fignums() == []


@pytest.fixture
def openf1_simule(monkeypatch):
    """Session minimale servie sans réseau ; retourne les endpoints appelés."""
    appels: list[str] = []
    verrou = threading.Lock()

    def _faux_get(endpoint: str, **params) -> list[dict]:
        with verrou:
            appels.append(endpoint)
        time.sleep(0.05)  # laisse aux autres visiteurs le temps d'arriver
        return {
            "drivers": [{"driver_number": 1, "name_acronym": "VER", "full_name": "M V",
                         "team_name": "RB"}],
            "laps": [{"driver_number": 1, "lap_number": n, "lap_duration": 90.0 + n,
                      "date_start": f"2026-07-19T13:0{n}:00+00:00"} for n in range(1, 4)],
        }.get(endpoint, [])

    monkeypatch.setattr(openf1, "_get", _faux_get)
    monkeypatch.setattr(openf1, "trouver_session", lambda *_: {
        "session_key": 1, "session_name": "Race", "date_start": "2026-07-19T13:00:00+00:00"})
    donnees._chargement_dataframes.clear()
    yield appels
    donnees._chargement_dataframes.clear()


def test_visiteurs_simultanes_partagent_un_seul_chargement(openf1_simule):
    depart = threading.Barrier(VISITEURS)

    def visiter(_: int) -> int:
        depart.wait()
        return len(donnees.chargement_session(2026, "Test Grand Prix", "R")["tours"])

    with ThreadPoolExecutor(VISITEURS) as visiteurs:
        assert list(visiteurs.map(visiter, range(VISITEURS))) == [3] * VISITEURS

    assert len(openf1_simule) == len(set(openf1_simule)), (
        f"Endpoints appelés plusieurs fois : {sorted(openf1_simule)}"
    )
