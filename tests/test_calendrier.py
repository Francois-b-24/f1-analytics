"""Une panne d'OpenF1 ne doit pas vider le calendrier pour la journée — hors ligne.

Le calendrier est gardé 24 h en mémoire, ce qui est voulu : il ne bouge pas.
Mais l'échec l'était aussi : une panne de quelques secondes laissait le
sélecteur vide pour tous les visiteurs jusqu'au lendemain.
"""
from __future__ import annotations

import pytest
import streamlit as st
from streamlit.runtime.caching import cache_utils

from src import openf1, ui

COURSES = [
    {"date_start": "2024-03-02T15:00:00+00:00", "country_name": "Bahrain",
     "circuit_short_name": "Sakhir", "location": "Sakhir"},
    {"date_start": "2099-12-06T13:00:00+00:00", "country_name": "Futur",
     "circuit_short_name": "Futur", "location": "Futur"},
]


class _OpenF1:
    """Faux calendrier : `en_panne` décide de la réponse, `appels` les compte."""

    en_panne = False
    appels = 0
    maintenant = 0.0

    def courses(self, annee: int) -> list[dict]:
        self.appels += 1
        if self.en_panne:
            raise openf1.OpenF1Error("panne simulée")
        return COURSES


@pytest.fixture
def api(monkeypatch):
    """Remplace OpenF1 et l'horloge des caches Streamlit."""
    faux = _OpenF1()
    st.cache_data.clear()
    monkeypatch.setattr(openf1, "courses", faux.courses)
    monkeypatch.setattr(cache_utils, "TTLCACHE_TIMER", lambda: faux.maintenant)
    yield faux
    st.cache_data.clear()


def test_le_calendrier_revient_peu_apres_une_panne(api):
    api.en_panne = True
    assert ui._get_event_schedule(2024) == []
    assert ui._last_completed_event(2024) is None

    api.en_panne = False
    api.maintenant += 120
    assert len(ui._get_event_schedule(2024)) == 2
    assert ui._last_completed_event(2024) == openf1.nom_grand_prix(COURSES[0])


def test_une_panne_ne_declenche_pas_un_appel_par_interaction(api):
    """Chaque essai coûte plusieurs secondes : on n'insiste pas aussitôt."""
    api.en_panne = True
    for _ in range(5):
        ui._get_event_schedule(2024)
        ui._last_completed_event(2024)
    assert api.appels == 1


def test_un_calendrier_recu_reste_en_memoire(api):
    """Une panne ultérieure ne touche pas un calendrier déjà obtenu."""
    attendu = ui._get_event_schedule(2024)
    api.en_panne = True
    api.maintenant += 3600
    assert ui._get_event_schedule(2024) == attendu
    assert ui._last_completed_event(2024) is not None
    assert api.appels == 1
