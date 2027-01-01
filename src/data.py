from __future__ import annotations

import logging
from concurrent.futures import ThreadPoolExecutor

import pandas as pd
import streamlit as st
from . import adaptateurs, openf1
from .theme import (
    AXIS,
    CATEGORIQUE,
    FOND_PISTE,
    GRID,
    INK_PRIMARY,
    INK_SECONDARY,
    SURFACE,
    couleur_pilote,
)
from .utils import formatage_timedelta
import matplotlib.pyplot as plt
import numpy as np
import matplotlib as mpl
from matplotlib.collections import LineCollection

logger = logging.getLogger("f1_analytics.data")


def _err_figure(msg: str, *, figsize=(12, 6.75), dpi=100):
    """Crée une figure matplotlib unique qui affiche un message d'erreur lisible.

    Thème cohérent avec l'app — couleurs issues de `src.theme`.
    """
    fig, ax = plt.subplots(figsize=figsize, dpi=dpi)
    fig.patch.set_facecolor(SURFACE)
    ax.set_facecolor(SURFACE)
    ax.text(0.5, 0.5, msg, ha="center", va="center",
            color=INK_PRIMARY, fontsize=12, wrap=True)
    ax.axis("off")
    return fig


def _safe_figure(fn):
    """Décorateur : enveloppe une fonction de génération de figure dans un
    try/except global qui retourne une `_err_figure` lisible au lieu de
    crasher la page Streamlit. Log la trace complète via logger.exception.
    """
    import functools

    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except Exception as exc:
            logger.exception("Échec de %s", fn.__name__)
            return _err_figure(
                f"Erreur lors du rendu : {type(exc).__name__}\n{exc}",
                figsize=kwargs.get("figsize", (12, 6.75)),
                dpi=kwargs.get("dpi", 100),
            )

    return wrapper

def _charger_endpoints_parallele(session_key: int, noms: list[str]) -> dict[str, list]:
    """Charge plusieurs endpoints OpenF1 en parallèle.

    Chaque nom correspond à une fonction de `src.openf1` prenant le session_key.
    Un endpoint qui échoue renvoie une liste vide plutôt que d'interrompre les
    autres : la gestion fine (tours manquants, etc.) reste à l'appelant.
    """
    fonctions = {
        "pilotes": openf1.pilotes,
        "tours": openf1.tours,
        "relais": openf1.relais,
        "arrets": openf1.arrets,
        "positions": openf1.positions,
        "meteo": openf1.meteo,
        "resultats": openf1.resultats,
    }

    def _un(nom: str) -> tuple[str, list]:
        try:
            return nom, fonctions[nom](session_key)
        except Exception as exc:
            logger.info("Endpoint %s indisponible: %s", nom, exc)
            return nom, []

    with ThreadPoolExecutor(max_workers=openf1.REQUETES_SIMULTANEES) as executor:
        return dict(executor.map(_un, noms))


@st.cache_data(show_spinner=False, max_entries=64, ttl=1800)
def _telemetrie_pilote_cache(
    session_key: int, driver_number: int, date_debut: str, lap_seconds: float
) -> pd.DataFrame:
    """Télémétrie d'un pilote sur son meilleur tour — une requête, mise en cache.

    Bornée à la fenêtre temporelle du tour : ~90 Ko, contre ~5,5 Mo pour la
    télémétrie non filtrée d'un pilote. Cachée par (session, pilote) : une page
    qui réaffiche le même pilote ne relance aucune requête.

    Le meilleur tour d'un pilote étant figé une fois la session terminée, ses
    paramètres constituent une clé de cache stable.
    """
    fin = pd.to_datetime(date_debut, format="ISO8601", utc=True) + pd.Timedelta(seconds=lap_seconds)
    car, pos = openf1.telemetrie_tour(session_key, driver_number, date_debut, fin.isoformat())
    return adaptateurs.construire_telemetrie(car, pos)


def telemetrie_pilote(data: dict, code_pilote: str) -> pd.DataFrame:
    """Télémétrie du meilleur tour d'un pilote, chargée à la demande.

    Point d'entrée des pages : remplace l'ancien dictionnaire `tel_par_pilote`
    qui pré-chargeait les 22 pilotes (~45 s) alors que la plupart ne sont jamais
    consultés. Ici, seul le pilote demandé est récupéré, puis mis en cache.

    Retourne un DataFrame vide si la télémétrie est indisponible pour ce pilote.
    """
    infos = data.get("best_laps", {}).get(code_pilote)
    session_key = data.get("session_key")
    if not infos or session_key is None:
        return pd.DataFrame()

    numero = infos.get("DriverNumber")
    debut = infos.get("DateDebut")
    duree = infos.get("LapSeconds")
    if numero is None or not debut or duree is None or pd.isna(duree):
        return pd.DataFrame()

    try:
        return _telemetrie_pilote_cache(int(session_key), int(numero), debut, float(duree))
    except Exception as exc:
        logger.warning("Télémétrie indisponible pour %s: %s: %s",
                       code_pilote, type(exc).__name__, exc)
        return pd.DataFrame()


@st.cache_data(show_spinner="Chargement de la session F1…", max_entries=2, ttl=1800)
def _chargement_dataframes(annee: int, course: str, sess_type: str, _v: int = 6):
    """Charge tous les DataFrames d'une session depuis OpenF1.

    L'API Live Timing officielle est inaccessible depuis certains hébergements
    (IP de datacenter refusées) : OpenF1 sert donc de source de données. Le
    contrat de retour est inchangé, les pages n'ont pas à le savoir.

    _v : version interne pour invalider le cache en cas de changement de schéma.
    """
    session = openf1.trouver_session(annee, course, sess_type)
    if session is None:
        raise RuntimeError(
            f"Session introuvable : {annee} – {course} ({sess_type}). "
            "Elle n'a peut-être pas encore eu lieu, ou n'est pas publiée."
        )

    session_key = session["session_key"]
    logger.info("Chargement OpenF1 %s / %s / %s (session_key=%s)",
                annee, course, sess_type, session_key)

    # Les endpoints de session sont indépendants une fois le session_key connu :
    # on les charge en parallèle plutôt qu'à la suite (~0,5 s chacun en série).
    brut = _charger_endpoints_parallele(session_key, [
        "pilotes", "tours", "relais", "arrets", "positions", "meteo", "resultats",
    ])
    pilotes_bruts = brut["pilotes"]

    tours = adaptateurs.construire_tours(
        brut["tours"], pilotes_bruts, brut["relais"], brut["arrets"],
    )
    if tours.empty:
        raise RuntimeError(
            f"Aucun tour disponible pour {annee} – {course} ({sess_type}). "
            "Les données paraissent quelques heures après la session."
        )

    # Positions par tour : nécessaires au graphique d'évolution (page
    # Performances) et n'existent que pour les courses.
    try:
        tours = adaptateurs.ajouter_positions(tours, brut["positions"])
    except Exception as exc:
        logger.info("Positions par tour indisponibles: %s", exc)

    driver_codes = sorted(tours["Driver"].dropna().unique().tolist())

    try:
        meteo = adaptateurs.construire_meteo(brut["meteo"], session.get("date_start"))
    except Exception as exc:
        logger.info("Données météo indisponibles: %s", exc)
        meteo = pd.DataFrame()

    try:
        resultats = adaptateurs.construire_resultats(brut["resultats"], pilotes_bruts)
    except Exception as exc:
        logger.info("Résultats officiels indisponibles: %s", exc)
        resultats = pd.DataFrame()

    # La télémétrie n'est PLUS chargée ici : 22 pilotes coûtaient ~45 s alors
    # que la Home n'en affiche aucune. Elle est désormais récupérée à la demande,
    # par pilote, via `telemetrie_pilote()` — voir ce point d'entrée. On ne
    # retient que ce qu'il faut pour ce chargement paresseux : le meilleur tour
    # de chaque pilote (numéro, fenêtre temporelle).
    best_laps: dict[str, dict] = {}
    for _, tour in tours[tours.get("IsPersonalBest", False)].iterrows():
        code = tour.get("Driver")
        if code:
            best_laps[code] = {
                "LapTime": tour.get("LapTime"),
                "LapNumber": int(tour["LapNumber"]) if pd.notna(tour.get("LapNumber")) else None,
                "DriverNumber": int(tour["DriverNumber"]) if pd.notna(tour.get("DriverNumber")) else None,
                "DateDebut": tour.get("DateDebut"),
                "LapSeconds": tour.get("LapSeconds"),
            }

    logger.info("Session chargée: %d tours, %d pilotes (télémétrie à la demande)",
                len(tours), len(driver_codes))
    return dict(
        nom=session.get("session_name") or sess_type,
        tours=tours,
        pilotes=driver_codes,
        meteo=meteo,
        resultats=resultats,
        best_laps=best_laps,
        session_key=session_key,
    )


def chargement_session(annee: int, course: str, sess_type: str):
    """
    Charge une session F1 et retourne ses données.

    Les données proviennent d'OpenF1 et sont mises en cache par `cache_data`.
    Tout est renvoyé sous forme de DataFrames : il n'y a plus d'objet Session
    vivant à maintenir, ce qui supprime à la fois les DataNotLoadedError et
    l'empreinte mémoire de ~600 Mo par session.

    Paramètres
    ----------
    annee : int
    course : str
        Nom du Grand Prix tel qu'affiché dans le sélecteur
        (ex: "Belgium Grand Prix", "United States Grand Prix (Austin)").
    sess_type : str
        "FP1", "FP2", "FP3", "Q", "R".

    Retour
    ------
    dict
        - nom : nom de la session
        - tours : DataFrame des tours
        - pilotes : liste des codes pilotes
        - meteo : DataFrame météo
        - resultats : DataFrame résultats officiels
        - best_laps : {code pilote: infos du meilleur tour (dont fenêtre télémétrie)}
        - session_key : identifiant OpenF1 de la session
        - session : None — conservé pour compatibilité des appels existants

    La télémétrie n'est pas incluse : elle se charge à la demande via
    `telemetrie_pilote(data, code)` ou `tour_rapide_tel(data, code)`.
    """
    dfs = _chargement_dataframes(annee, course, sess_type)
    return {**dfs, "session": None}


# Expose .clear() comme avant pour Home.py (bouton "Réessayer")
chargement_session.clear = _chargement_dataframes.clear

def tour_rapide_tel(data: dict, code_pilote: str):
    """
    Retourne les infos du meilleur tour et sa télémétrie pour un pilote.

    La télémétrie est chargée à la demande (voir `telemetrie_pilote`) : seul le
    pilote demandé est récupéré, pas les 22 de la grille.

    Paramètres
    ----------
    data : dict
        Retour de `chargement_session` (contient `best_laps`, `session_key`).
    code_pilote : str
        Code 3-lettres (ex: "HAM", "VER").

    Retour
    ------
    tuple[dict, pd.DataFrame]
        (infos meilleur tour {LapTime, LapNumber}, DataFrame télémétrie).

    Raises
    ------
    ValueError
        Si aucune télémétrie disponible pour ce pilote.
    """
    tel = telemetrie_pilote(data, code_pilote)
    if tel.empty:
        raise ValueError(f"Télémétrie indisponible pour {code_pilote}")

    best = data.get("best_laps", {}).get(code_pilote, {})
    return best, tel

class ClassementIndisponible(RuntimeError):
    """Aucun classement fiable pour cette épreuve."""


def _manche(annee: int, upto_event: str) -> tuple[int, int]:
    """Numéro de manche (1-based) et `session_key` de la course `upto_event`.

    Le calendrier vient d'OpenF1 : les libellés doivent correspondre à ceux du
    sélecteur, et l'ancien appel à `fastf1.get_event_schedule` reposait sur
    l'API Live Timing, inaccessible depuis l'hébergement.
    """
    for rang, course in enumerate(openf1.courses(annee), start=1):
        if openf1.nom_grand_prix(course) == upto_event:
            return rang, course["session_key"]
    raise ClassementIndisponible(f"{upto_event} absent du calendrier {annee}")


def _verifier_totaux(totaux: list[dict], cle: str, gains: dict) -> None:
    """Exige « total avant la course + points de la course = total après ».

    Les deux sources d'OpenF1 ont chacune des erreurs : totaux figés en cours
    de course (Shanghai 2024), résultats manquants (Djeddah 2023). Elles se
    contrôlent l'une l'autre. Vérifié sur les 93 manches de 2023 à 2026, chez
    les pilotes : 82 totaux retenus, dont 80 exacts et 2 à un point près.
    """
    if not totaux:
        raise ClassementIndisponible("Aucun total publié pour cette course")
    connus = {t[cle] for t in totaux}
    if any(points for nom, points in gains.items() if nom not in connus):
        raise ClassementIndisponible("Points marqués hors du classement")
    for t in totaux:
        attendu = (t.get("points_start") or 0) + gains.get(t[cle], 0)
        if abs(attendu - (t.get("points_current") or 0)) > 0.01:
            raise ClassementIndisponible(f"Totaux incohérents pour {t[cle]}")


def _classement_secours(session_key: int, *, ecuries: bool) -> pd.DataFrame:
    """Classement publié par OpenF1, retenu seulement s'il est cohérent.

    Sert quand Ergast est indisponible. Lève plutôt que de rendre un total
    douteux. `attrs["source"]` permet à la page de signaler cette source.
    """
    fiches = {p["driver_number"]: p for p in openf1.pilotes(session_key)}
    gains_pilotes = {r["driver_number"]: r.get("points") or 0
                     for r in openf1.resultats(session_key)}

    if ecuries:
        totaux = openf1.championnat_ecuries(session_key)
        gains: dict = {}
        for numero, points in gains_pilotes.items():
            equipe = fiches.get(numero, {}).get("team_name")
            gains[equipe] = gains.get(equipe, 0) + points
        _verifier_totaux(totaux, "team_name", gains)
    else:
        totaux = openf1.championnat_pilotes(session_key)
        _verifier_totaux(totaux, "driver_number", gains_pilotes)

    totaux = sorted(totaux, key=lambda t: (-(t.get("points_current") or 0),
                                           t.get("position_current") or 999))
    lignes = []
    for position, t in enumerate(totaux, start=1):
        ligne = {"Position": position}
        if ecuries:
            ligne["TeamName"] = t["team_name"]
        else:
            numero = t["driver_number"]
            # Un pilote remplacé en cours de saison est absent de cette course.
            fiche = fiches.get(numero) or (
                openf1.fiches_pilote(numero, session_key) or [{}])[-1]
            # « L NORRIS » → « L. NORRIS », comme avec Ergast.
            initiale, _, nom = (fiche.get("broadcast_name") or "").partition(" ")
            ligne["BroadcastName"] = f"{initiale}. {nom}" if nom else f"N° {numero}"
            ligne["TeamName"] = fiche.get("team_name")
        ligne["Points"] = int(t.get("points_current") or 0)
        lignes.append(ligne)

    df = pd.DataFrame(lignes)
    df.attrs["source"] = "OpenF1"
    return df


def _classement_ou_vide(classement, annee: int, upto_event: str) -> pd.DataFrame:
    try:
        return classement(annee, upto_event)
    except Exception as exc:  # noqa: BLE001 — la page affiche alors « indisponible »
        logger.warning("Classement %s / %s indisponible : %s", annee, upto_event, exc)
        return pd.DataFrame()


def _ergast() -> "object | None":
    """Retourne une instance Ergast si disponible, sinon None."""
    try:
        from fastf1.ergast import Ergast
        return Ergast()
    except Exception as exc:
        logger.info("Ergast indisponible: %s", exc)
        return None


# Chaque classement a deux niveaux de cache : 1 h pour un résultat, 60 s pour un
# échec. La fonction interne lève, et Streamlit ne garde pas un appel qui lève.
@st.cache_data(ttl=60, show_spinner=False, max_entries=8)
def calcul_classement_pilote(annee: int, upto_event: str) -> pd.DataFrame:
    """Classement des pilotes, ou DataFrame vide s'il est indisponible."""
    return _classement_ou_vide(_classement_pilote, annee, upto_event)


@st.cache_data(ttl=3600, show_spinner="Calcul du classement pilotes…", max_entries=8)
def _classement_pilote(annee: int, upto_event: str) -> pd.DataFrame:
    """
    Calcule le classement cumulé des pilotes jusqu'à un événement donné.

    Utilise l'API Ergast (intégrée à FastF1) au lieu de boucler sur
    `sess.load()` de chaque course — 1 appel HTTP léger vs N téléchargements lourds.

    Retour
    ------
    pd.DataFrame
        Colonnes : Position, BroadcastName, TeamName, Points.

    Lève `ClassementIndisponible` ou l'erreur réseau si rien n'est fiable.
    """
    rnd, session_key = _manche(annee, upto_event)

    erg = _ergast()
    if erg is not None:
        try:
            resp = erg.get_driver_standings(season=annee, round=rnd)
            if resp.content:
                df = resp.content[0]
                df = df.assign(
                    BroadcastName=(df['givenName'].str.upper().str[0] + '. ' + df['familyName'].str.upper()),
                    TeamName=df['constructorNames'].apply(lambda x: x[0] if isinstance(x, list) and x else None),
                    Points=pd.to_numeric(df['points'], errors='coerce').fillna(0).astype(int),
                    Position=pd.to_numeric(df['position'], errors='coerce').fillna(0).astype(int),
                )
                return df[['Position', 'BroadcastName', 'TeamName', 'Points']].reset_index(drop=True)
        except Exception as exc:
            logger.warning("Ergast driver_standings a échoué, repli sur OpenF1: %s", exc)

    return _classement_secours(session_key, ecuries=False)


@st.cache_data(ttl=60, show_spinner=False, max_entries=8)
def calcul_classement_constructeur(annee: int, upto_event: str) -> pd.DataFrame:
    """Classement des constructeurs, ou DataFrame vide s'il est indisponible."""
    return _classement_ou_vide(_classement_constructeur, annee, upto_event)


@st.cache_data(ttl=3600, show_spinner="Calcul du classement constructeurs…", max_entries=8)
def _classement_constructeur(annee: int, upto_event: str) -> pd.DataFrame:
    """
    Calcule le classement cumulé des constructeurs jusqu'à un événement donné.

    Utilise Ergast (1 appel léger), avec repli sur OpenF1.

    Retour
    ------
    pd.DataFrame
        Colonnes : Position, TeamName, Points.
    """
    rnd, session_key = _manche(annee, upto_event)

    erg = _ergast()
    if erg is not None:
        try:
            resp = erg.get_constructor_standings(season=annee, round=rnd)
            if resp.content:
                df = resp.content[0]
                df = df.assign(
                    TeamName=df['constructorName'],
                    Points=pd.to_numeric(df['points'], errors='coerce').fillna(0).astype(int),
                    Position=pd.to_numeric(df['position'], errors='coerce').fillna(0).astype(int),
                )
                return df[['Position', 'TeamName', 'Points']].reset_index(drop=True)
        except Exception as exc:
            logger.warning("Ergast constructor_standings a échoué, repli sur OpenF1: %s", exc)

    return _classement_secours(session_key, ecuries=True)


def classement_session(nb_tours: pd.DataFrame, results_df: pd.DataFrame, sess_type: str) -> pd.DataFrame:
    """
    Calcule le classement d'une session donnée.
    
    Paramètres
    ----------
    nb_tours : pd.DataFrame
        DataFrame contenant les tours de la session.
    results_df : pd.DataFrame
        DataFrame contenant les résultats officiels (si disponibles).
    sess_type : str
        Type de session ("FP1", "FP2", "FP3", "Q", "R").
    
    Retour
    ------
    pd.DataFrame
        DataFrame du classement avec colonnes selon le type de session.
        DataFrame vide si données insuffisantes.
    """
    if sess_type == 'R' and not results_df.empty and 'Position' in results_df:
        cols = [c for c in ["Position","BroadcastName","DriverNumber","TeamName","TeamColor","Points","Status","Time","FastestLapTime"] if c in results_df.columns]
        df = results_df[cols].copy()
        for c in ["Time","FastestLapTime"]:
            if c in df.columns:
                try:
                    df[c] = df[c].apply(formatage_timedelta)
                except Exception:
                    pass
        return df.sort_values('Position').reset_index(drop=True)

    if 'Driver' not in nb_tours or 'LapTime' not in nb_tours:
        return pd.DataFrame()
    tmp = (nb_tours.dropna(subset=['Driver','LapTime'])
                  .groupby('Driver', as_index=False)
                  .agg(BestLapTime=('LapTime','min'),
                       BestLapNo=('LapNumber','min')))
    tmp['BestLapStr'] = tmp['BestLapTime'].apply(formatage_timedelta)
    if 'Team' in nb_tours.columns:
        team_map = nb_tours.dropna(subset=['Driver']).drop_duplicates('Driver').set_index('Driver')['Team'].to_dict()
        tmp['Team'] = tmp['Driver'].map(team_map)
    tmp = tmp.sort_values('BestLapTime').reset_index(drop=True)
    tmp['Position'] = tmp.index + 1
    return tmp[['Position','Driver','Team','BestLapNo','BestLapStr'] if 'Team' in tmp.columns else ['Position','Driver','BestLapNo','BestLapStr']]



@_safe_figure
def figure_positions_par_tour(tours: pd.DataFrame, pilotes=None):
    """Trace l'évolution de la position de chaque pilote au fil des tours.

    Paramètres
    ----------
    tours : pd.DataFrame
        DataFrame `tours` de `chargement_session`, avec les colonnes
        Driver, LapNumber et Position.
    pilotes : list[str] | None
        Codes pilotes à tracer. Si None, tous ceux présents.

    Retour
    ------
    matplotlib.figure.Figure
    """
    if tours is None or len(tours) == 0:
        return _err_figure("Aucun tour dans cette session", figsize=(10, 5))

    manquantes = {"Driver", "LapNumber", "Position"} - set(tours.columns)
    if manquantes:
        return _err_figure(
            "Colonnes manquantes : " + ", ".join(sorted(manquantes)) + ".\n"
            "Cette visualisation n'est disponible que pour les courses (R).",
            figsize=(10, 5),
        )

    valides = tours.dropna(subset=["Position"])
    if valides.empty:
        return _err_figure(
            "Aucune donnée de position — cette visualisation ne concerne que les courses (R).",
            figsize=(10, 5),
        )

    if pilotes is None:
        pilotes = sorted(valides["Driver"].dropna().unique().tolist())
    if not pilotes:
        return _err_figure("Aucun pilote détecté dans les tours", figsize=(10, 5))

    # `layout="constrained"` plutôt qu'un `tight_layout()` en fin de fonction :
    # avec le backend Agg et une légende placée hors des axes, tight_layout
    # retient de la mémoire même après `plt.close(fig)` — mesuré à +30 Mo sur
    # 30 figures, contre +6 Mo ici. C'est cette fuite qui faisait tuer le
    # processus après quelques visites de la page Performances.
    fig, ax = plt.subplots(figsize=(10, 5), layout="constrained")
    fig.patch.set_facecolor(SURFACE)
    ax.set_facecolor(SURFACE)
    ax.tick_params(colors=INK_PRIMARY)
    for spine in ax.spines.values():
        spine.set_edgecolor(AXIS)
    ax.xaxis.label.set_color(INK_PRIMARY)
    ax.yaxis.label.set_color(INK_PRIMARY)
    ax.title.set_color(INK_PRIMARY)
    ax.grid(True, color=GRID, linewidth=0.5, alpha=0.7)

    nb_trace = 0
    for rang, code in enumerate(pilotes):
        lignes = valides[valides["Driver"] == code].sort_values("LapNumber")
        if lignes.empty:
            continue
        # Palette validée du thème, et trait alterné au-delà de 8 pilotes pour
        # que deux séries de même couleur restent distinguables.
        ax.plot(
            lignes["LapNumber"], lignes["Position"],
            label=code, linewidth=1.6,
            color=couleur_pilote(rang),
            linestyle=["-", "--", ":"][(rang // len(CATEGORIQUE)) % 3],
        )
        nb_trace += 1

    if nb_trace == 0:
        plt.close(fig)
        return _err_figure(
            "Aucune position n'a pu être tracée — vérifie que c'est bien une course (R).",
            figsize=(10, 5),
        )

    # Bornes dérivées de la grille réelle (22 voitures en 2026, 20 auparavant).
    try:
        nb_positions = int(valides["Position"].max())
    except (ValueError, TypeError):
        nb_positions = 0
    if nb_positions < 1:
        nb_positions = max(len(pilotes), 20)

    ax.set_ylim([nb_positions + 0.5, 0.5])
    ticks = [1] + list(range(5, nb_positions + 1, 5))
    if ticks[-1] != nb_positions:
        ticks.append(nb_positions)
    ax.set_yticks(ticks)
    ax.set_xlabel("Tour")
    ax.set_ylabel("Position")
    # La légende porte du texte secondaire : la couleur de la série reste sur
    # le trait, l'étiquette garde une encre neutre.
    leg = ax.legend(
        bbox_to_anchor=(1.02, 1.0), loc="upper left", title="Pilotes",
        fontsize=8, frameon=False, labelcolor=INK_SECONDARY,
    )
    if leg is not None:
        leg.get_title().set_color(INK_PRIMARY)

    return fig


def _cadrer_trace(ax, x: np.ndarray, y: np.ndarray) -> None:
    """Cadre le circuit en laissant la place de l'épaisseur du trait.

    Des limites posées au ras des points coupaient la piste aux extrémités. La
    marge est commune aux deux axes, donc suffisante aussi pour un circuit
    très allongé, où une marge proportionnelle à chaque axe serait trop fine.
    """
    marge = 0.04 * max(np.ptp(x), np.ptp(y))
    ax.set_xlim(x.min() - marge, x.max() + marge)
    ax.set_ylim(y.min() - marge, y.max() + marge)
    ax.set_aspect('equal')


@_safe_figure
def figure_carte_vitesse(tel: pd.DataFrame,
                         cmap=mpl.cm.plasma,
                         figsize=(12, 6.75),
                         dpi=100,
                         linewidth_track: float = 16,
                         linewidth_speed: float = 5,
                         show_colorbar: bool = True):
    """
    Crée et renvoie une figure Matplotlib : visualisation de la vitesse sur la trajectoire.

    Paramètres
    ----------
    tel : pd.DataFrame
        Télémétrie d'un tour (colonnes X, Y et Speed), telle que renvoyée par
        `telemetrie_pilote(data, code)`.
    cmap : matplotlib colormap
        Colormap utilisée (par défaut plasma).
    figsize : tuple[float, float]
        Taille de la figure en pouces.
    dpi : int
        Résolution de la figure.
    linewidth_track : float
        Épaisseur de la ligne de fond (piste).
    linewidth_speed : float
        Épaisseur de la ligne colorée par la vitesse.
    show_colorbar : bool
        Afficher la barre de couleurs.

    Retour
    ------
    matplotlib.figure.Figure
    """
    if tel is None or len(tel) == 0:
        return _err_figure("Télémétrie vide", figsize=figsize, dpi=dpi)
    if not all(c in tel.columns for c in ("X", "Y", "Speed")):
        return _err_figure("Colonnes X/Y/Speed manquantes", figsize=figsize, dpi=dpi)

    x = np.asarray(tel['X'], dtype=float)
    y = np.asarray(tel['Y'], dtype=float)
    speed = np.asarray(tel['Speed'], dtype=float)

    points = np.array([x, y]).T.reshape(-1, 1, 2)
    segments = np.concatenate([points[:-1], points[1:]], axis=1)

    fig, ax = plt.subplots(sharex=True, sharey=True, figsize=figsize, dpi=dpi)
    fig.patch.set_facecolor(SURFACE)
    ax.set_facecolor(SURFACE)
    ax.axis('off')

    ax.plot(x, y, color=FOND_PISTE, linewidth=linewidth_track, zorder=0)
    norm = plt.Normalize(speed.min(), speed.max())
    lc = LineCollection(segments, cmap=cmap, norm=norm, linewidth=linewidth_speed)
    lc.set_array(speed)
    ax.add_collection(lc)
    _cadrer_trace(ax, x, y)

    if show_colorbar:
        cbaxes = fig.add_axes([0.25, 0.05, 0.5, 0.04])
        cb = mpl.colorbar.ColorbarBase(cbaxes,
                                       norm=mpl.colors.Normalize(speed.min(), speed.max()),
                                       cmap=cmap, orientation="horizontal")
        cb.set_label("Vitesse (km/h)", color=INK_PRIMARY)
        cb.ax.tick_params(colors=INK_PRIMARY)
        cb.outline.set_edgecolor(AXIS)
    return fig


# --- Visualisation des rapports engagés (nGear) ---
@_safe_figure
def figure_carte_rapports(tel: pd.DataFrame,
                           cmap=None,
                           figsize=(12, 6.75),
                           dpi=100,
                           linewidth_track: float = 16,
                           linewidth_gears: float = 4,
                           show_colorbar: bool = True):
    """Visualisation des rapports engagés le long de la trajectoire.

    Paramètres
    ----------
    tel : pd.DataFrame
        Télémétrie pré-extraite (colonnes X, Y, nGear).
    """
    if cmap is None:
        cmap = mpl.colormaps['Paired']

    if tel is None or len(tel) == 0:
        return _err_figure("Télémétrie vide", figsize=figsize, dpi=dpi)
    if not all(c in tel.columns for c in ("X", "Y", "nGear")):
        return _err_figure("Colonnes X/Y/nGear manquantes", figsize=figsize, dpi=dpi)

    x = np.asarray(tel['X'], dtype=float)
    y = np.asarray(tel['Y'], dtype=float)
    gear = np.asarray(tel['nGear'], dtype=float)

    points = np.array([x, y]).T.reshape(-1, 1, 2)
    segments = np.concatenate([points[:-1], points[1:]], axis=1)

    fig, ax = plt.subplots(sharex=True, sharey=True, figsize=figsize, dpi=dpi)
    fig.patch.set_facecolor(SURFACE)
    ax.set_facecolor(SURFACE)

    ax.plot(x, y, color=FOND_PISTE, linewidth=linewidth_track, zorder=0)
    lc = LineCollection(segments, norm=plt.Normalize(1, cmap.N + 1), cmap=cmap, linewidth=linewidth_gears)
    lc.set_array(gear)
    ax.add_collection(lc)
    _cadrer_trace(ax, x, y)
    ax.axis('off')

    if show_colorbar:
        # `fig.colorbar` et non `plt.colorbar` : la variante pyplot cible la
        # figure *courante* du gestionnaire global, pas celle qu'on construit.
        cbar = fig.colorbar(mappable=lc, ax=ax, boundaries=np.arange(1, 10), fraction=0.046, pad=0.04)
        cbar.set_ticks(np.arange(1.5, 9.5))
        cbar.set_ticklabels(np.arange(1, 9))
        cbar.set_label("Rapport", color=INK_PRIMARY)
        cbar.ax.tick_params(colors=INK_PRIMARY)
        cbar.outline.set_edgecolor(AXIS)
    return fig


