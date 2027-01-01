"""Un lien direct vers une page doit passer par le routeur — hors ligne.

Défaut constaté en janvier 2027 : après un redémarrage, tant que personne
n'avait ouvert l'accueil, `/Meteo` affichait « Aucune session chargée », sans
navigation ni sélecteur. Si un dossier nommé `pages/` est voisin du point
d'entrée, Streamlit exécute directement le fichier de la page jusqu'au premier
appel à `st.navigation` : le routeur était donc contourné.

AppTest ne voit pas ce défaut, car il ne passe pas par le serveur. Ces tests
lancent un vrai serveur et s'y connectent comme un navigateur.
"""
from __future__ import annotations

import asyncio
import os
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

import pytest
from streamlit.proto.BackMsg_pb2 import BackMsg
from streamlit.proto.ForwardMsg_pb2 import ForwardMsg
from tornado.websocket import websocket_connect

from src.navigation import _DECLARATION, _SECTIONS

RACINE = Path(__file__).resolve().parent.parent
DELAI = 60


@pytest.fixture(params=["Home.py", "streamlit_app.py"])
def serveur(request, tmp_path):
    """Serveur neuf : personne n'a encore ouvert l'accueil."""
    with socket.socket() as prise:
        prise.bind(("127.0.0.1", 0))
        port = prise.getsockname()[1]

    # Proxy volontairement injoignable : aucune requête ne sort du test.
    env = {
        **os.environ,
        "F1_SANS_AUTO_CHARGEMENT": "1",
        "FASTF1_CACHE": str(tmp_path),
        "https_proxy": "http://127.0.0.1:9",
        "http_proxy": "http://127.0.0.1:9",
        "no_proxy": "127.0.0.1",
    }
    journal = tmp_path / "serveur.log"
    with journal.open("w") as sortie:
        processus = subprocess.Popen(
            [sys.executable, "-m", "streamlit", "run", request.param,
             "--server.headless=true", "--server.address=127.0.0.1",
             f"--server.port={port}", "--server.fileWatcherType=none"],
            cwd=RACINE, env=env, stdout=sortie, stderr=subprocess.STDOUT,
        )
        try:
            _attendre_serveur(port, processus, journal)
            yield port
        finally:
            processus.terminate()
            processus.wait(timeout=10)


def _attendre_serveur(port: int, processus, journal: Path) -> None:
    ouvreur = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    limite = time.monotonic() + DELAI
    while time.monotonic() < limite and processus.poll() is None:
        try:
            with ouvreur.open(f"http://127.0.0.1:{port}/_stcore/health", timeout=2):
                return
        except OSError:
            time.sleep(0.2)
    pytest.fail(f"Serveur non démarré :\n{journal.read_text()}")


async def _navigation_annoncee(port: int, page: str) -> tuple[list[str], int]:
    """Ouvre `/<page>` et retourne (sections, nombre de pages) reçus.

    Le contournement envoie lui aussi la liste des fichiers de `pages/`, mais
    sans section : seules les sections prouvent que le routeur a tourné.
    """
    connexion = await websocket_connect(f"ws://127.0.0.1:{port}/_stcore/stream")
    try:
        demande = BackMsg()
        demande.rerun_script.page_name = page
        await connexion.write_message(demande.SerializeToString(), binary=True)
        while (brut := await connexion.read_message()) is not None:
            message = ForwardMsg()
            message.ParseFromString(brut)
            type_recu = message.WhichOneof("type")
            if type_recu == "navigation":
                navigation = message.navigation
                return list(navigation.sections), len(navigation.app_pages)
            if type_recu == "script_finished":
                break
        return [], 0
    finally:
        connexion.close()


def test_lien_direct_passe_par_le_routeur(serveur):
    sections, nb_pages = asyncio.run(
        asyncio.wait_for(_navigation_annoncee(serveur, "Meteo"), DELAI)
    )
    assert sections == [nom for nom, _ in _SECTIONS], (
        "Le lien direct a exécuté la page sans passer par le routeur. "
        f"Sections reçues : {sections}"
    )
    assert nb_pages == len(_DECLARATION) + 1


def test_aucun_dossier_pages_a_cote_des_points_entree():
    """Le nom `pages/` est réservé par Streamlit et réactive le contournement."""
    assert not list((RACINE / "pages").glob("*.py")), (
        "Un dossier pages/ contient des scripts à côté du point d'entrée : "
        "les liens directs contourneraient le routeur. Utiliser vues/."
    )
