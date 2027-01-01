"""Classements des championnats quand Ergast est en panne — hors ligne.

Le calcul de secours additionnait les points des courses une à une. Il oubliait
les sprints (Norris 2026 : 251 points au lieu de 284) et sautait sans le dire
toute course dont la requête échouait. L'échec complet restait, lui, affiché
une heure.

Règle retenue : un total n'est affiché que si « total avant la course + points
de la course = total après ». Sinon, mieux vaut « indisponible » qu'un faux.
"""
from __future__ import annotations

import pandas as pd
import pytest
import streamlit as st
from streamlit.runtime.caching import cache_utils

from src import data, openf1

GP = "Testland Grand Prix (Testville)"


def _course(cle: int, date: str, lieu: str) -> dict:
    return {"session_key": cle, "session_name": "Race", "date_start": date,
            "country_name": "Testland", "location": lieu, "circuit_short_name": lieu}


class _Api:
    """OpenF1 simulé. Manche 2 : un sprint a rapporté 8 et 7 points avant la course."""

    def __init__(self):
        self.maintenant = 0.0
        self.en_panne: set[str] = set()
        self.appels: list[str] = []
        self.reponses = {
            "sessions": [_course(1, "2024-03-02T15:00:00+00:00", "Autreville"),
                         _course(2, "2024-03-09T15:00:00+00:00", "Testville")],
            "session_result": [
                {"session_key": 1, "driver_number": 1, "position": 1, "points": 25},
                {"session_key": 1, "driver_number": 99, "position": 2, "points": 18},
                {"session_key": 2, "driver_number": 1, "position": 1, "points": 25},
                {"session_key": 2, "driver_number": 4, "position": 2, "points": 18},
            ],
            "championship_drivers": [
                {"session_key": 2, "driver_number": 1, "position_current": 1,
                 "points_start": 33, "points_current": 58},
                {"session_key": 2, "driver_number": 4, "position_current": 2,
                 "points_start": 7, "points_current": 25},
                {"session_key": 2, "driver_number": 99, "position_current": 3,
                 "points_start": 18, "points_current": 18},
            ],
            "championship_teams": [
                {"session_key": 2, "team_name": "Rouge", "position_current": 1,
                 "points_start": 51, "points_current": 76},
                {"session_key": 2, "team_name": "Bleu", "position_current": 2,
                 "points_start": 7, "points_current": 25},
            ],
            # Le n° 99 a couru la manche 1 mais pas la 2.
            "drivers": [
                {"session_key": 1, "driver_number": 99, "broadcast_name": "R EMPLACANT",
                 "team_name": "Rouge"},
                {"session_key": 1, "driver_number": 1, "broadcast_name": "A PREMIER",
                 "team_name": "Rouge"},
                {"session_key": 2, "driver_number": 1, "broadcast_name": "A PREMIER",
                 "team_name": "Rouge"},
                {"session_key": 2, "driver_number": 4, "broadcast_name": "B SECOND",
                 "team_name": "Bleu"},
            ],
        }

    def get(self, endpoint: str, **params) -> list[dict]:
        self.appels.append(endpoint)
        if endpoint in self.en_panne:
            raise openf1.OpenF1Error("panne simulée")
        lignes = self.reponses[endpoint]
        for champ in ("session_key", "driver_number"):
            if champ in params:
                lignes = [x for x in lignes if x[champ] == params[champ]]
        return lignes


@pytest.fixture
def api(monkeypatch):
    faux = _Api()
    st.cache_data.clear()
    monkeypatch.setattr(openf1, "_get", faux.get)
    monkeypatch.setattr(data, "_ergast", lambda: None)
    monkeypatch.setattr(cache_utils, "TTLCACHE_TIMER", lambda: faux.maintenant)
    yield faux
    st.cache_data.clear()


def test_secours_pilotes_compte_les_sprints(api):
    df = data.calcul_classement_pilote(2024, GP)
    assert list(df["Points"]) == [58, 25, 18]
    assert list(df["Position"]) == [1, 2, 3]
    assert list(df["BroadcastName"]) == ["A. PREMIER", "B. SECOND", "R. EMPLACANT"]
    assert list(df["TeamName"]) == ["Rouge", "Bleu", "Rouge"]


def test_secours_constructeurs_compte_les_sprints(api):
    df = data.calcul_classement_constructeur(2024, GP)
    assert list(df["TeamName"]) == ["Rouge", "Bleu"]
    assert list(df["Points"]) == [76, 25]


def test_secours_signale_sa_source(api):
    """La page doit pouvoir dire que ce n'est pas la source habituelle."""
    assert data.calcul_classement_pilote(2024, GP).attrs["source"] == "OpenF1"
    assert data.calcul_classement_constructeur(2024, GP).attrs["source"] == "OpenF1"


@pytest.mark.parametrize("calcul", [data.calcul_classement_pilote,
                                    data.calcul_classement_constructeur])
def test_total_incoherent_jamais_affiche(api, calcul):
    """Cas réel de Shanghai 2024 : Verstappen à 100 points au lieu de 110."""
    api.reponses["championship_drivers"][0]["points_current"] = 48
    api.reponses["championship_teams"][0]["points_current"] = 66
    assert calcul(2024, GP).empty


@pytest.mark.parametrize("calcul", [data.calcul_classement_pilote,
                                    data.calcul_classement_constructeur])
def test_resultat_manquant_jamais_affiche(api, calcul):
    """Un pilote absent des résultats de la course rend le total invérifiable."""
    api.reponses["session_result"].pop()
    assert calcul(2024, GP).empty


@pytest.mark.parametrize("calcul", [data.calcul_classement_pilote,
                                    data.calcul_classement_constructeur])
@pytest.mark.parametrize("endpoint", ["sessions", "session_result"])
def test_une_panne_n_est_pas_gardee_une_heure(api, calcul, endpoint):
    api.en_panne = {endpoint}
    assert calcul(2024, GP).empty
    nb_appels = len(api.appels)
    assert calcul(2024, GP).empty
    assert len(api.appels) == nb_appels, "l'échec doit être retenu un court instant"

    api.en_panne = set()
    api.maintenant += 120
    assert not calcul(2024, GP).empty


def test_ergast_reste_la_source_principale(api, monkeypatch):
    class _Reponse:
        content = [pd.DataFrame({
            "givenName": ["Ada"], "familyName": ["Premier"],
            "constructorNames": [["Rouge"]], "points": [58.0], "position": [1],
        })]

    class _Ergast:
        def get_driver_standings(self, season, round):
            assert (season, round) == (2024, 2)
            return _Reponse()

    monkeypatch.setattr(data, "_ergast", _Ergast)
    df = data.calcul_classement_pilote(2024, GP)
    assert df.to_dict("records") == [
        {"Position": 1, "BroadcastName": "A. PREMIER", "TeamName": "Rouge", "Points": 58}]
    assert "source" not in df.attrs
    assert "championship_drivers" not in api.appels
