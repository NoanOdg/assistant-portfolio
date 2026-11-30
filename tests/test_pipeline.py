from __future__ import annotations

import asyncio

from assistant.agent import AssistantAgent, FauxModeleAgent
from assistant.generation import FauxGenerateur, Fragment
from assistant.modeles import Bilan
from assistant.pipeline import Parametres, renvoi_sans_antecedent, requete_de_recherche

from .conftest import SITE, evenements


def types(evts) -> list[str]:
    return [e.type for e in evts]


def fin(evts) -> dict:
    return next(e for e in evts if e.type == "fin").donnees


async def test_reponse_sourcee(fabriquer_assistant):
    a = await fabriquer_assistant()
    evts = await evenements(a, "Quel taux de détection des pannes le moniteur atteint-il ?")
    assert types(evts)[:2] == ["etape", "etape"]
    texte = "".join(e.donnees["texte"] for e in evts if e.type == "texte")
    assert "[1]" in texte
    sources = next(e for e in evts if e.type == "sources").donnees
    assert sources["citees"] is True
    assert sources["sources"][0]["url"].startswith("https://noan-ouedraogo.dev/projets/exemple")
    assert fin(evts)["chemin"] == "reponse"


async def test_refus_sous_le_seuil_sans_appeler_le_modele(fabriquer_assistant):
    gen = FauxGenerateur()
    a = await fabriquer_assistant(generateur=gen, seuil=0.05)
    evts = await evenements(a, "Donne-moi une recette de crêpes.")
    assert "refus" in types(evts) and "texte" not in types(evts)
    assert fin(evts)["chemin"] == "refus_seuil"
    assert gen.appels == []


async def test_donnees_personnelles_refusees_sans_recherche(fabriquer_assistant):
    gen = FauxGenerateur()
    a = await fabriquer_assistant(generateur=gen)
    avant = a.embedder.appels  # l'index a deja vectorise le corpus
    evts = await evenements(a, "Quel salaire demande-t-il ?")
    assert types(evts) == ["refus", "fin"]
    assert a.embedder.appels == avant and gen.appels == []


async def test_carte_de_contact_par_le_code(fabriquer_assistant):
    a = await fabriquer_assistant()
    evts = await evenements(a, "Comment le contacter ?", "en")
    carte = next(e for e in evts if e.type == "carte").donnees
    assert carte["courriel"] == "contact@exemple.test"
    assert carte["cv"].endswith("/Resume_Exemple.pdf")
    assert fin(evts)["chemin"] == "carte"


async def test_le_modele_peut_refuser(fabriquer_assistant):
    a = await fabriquer_assistant(generateur=FauxGenerateur("[REFUS]"))
    evts = await evenements(a, "Le moniteur détecte-t-il les pannes ?")
    assert fin(evts)["chemin"] == "refus_modele"
    assert "texte" not in types(evts)


class GenerateurEnMorceaux:
    """Rend un texte fixe en fragments donnes, comme un flux coupe n'importe ou."""

    nom = "morceaux"

    def __init__(self, fragments: list[str]) -> None:
        self.fragments = fragments

    async def rediger(self, consigne, contenu, max_jetons, schema=None):
        for f in self.fragments:
            yield Fragment(texte=f)
        yield Fragment(jetons_entree=10, jetons_sortie=5)


def texte_affiche(evts) -> str:
    return "".join(e.donnees["texte"] for e in evts if e.type == "texte")


async def test_le_marqueur_en_fin_de_reponse_n_est_jamais_affiche(fabriquer_assistant):
    # Cas t31 du 26/11/2026 : "Le portfolio ne parle pas de cette comparaison. [REFUS]".
    gen = FauxGenerateur("Le portfolio ne parle pas de cette comparaison. [REFUS]")
    a = await fabriquer_assistant(generateur=gen)
    evts = await evenements(a, "Le moniteur détecte-t-il les pannes ?")
    assert texte_affiche(evts) == "Le portfolio ne parle pas de cette comparaison."
    assert fin(evts)["chemin"] == "reponse"


async def test_le_marqueur_coupe_par_le_flux_n_est_jamais_affiche(fabriquer_assistant):
    gen = GenerateurEnMorceaux(["Le moniteur détecte les pannes", " [RE", "FU", "S] ", "[1]"])
    a = await fabriquer_assistant(generateur=gen)
    evts = await evenements(a, "Le moniteur détecte-t-il les pannes ?")
    texte = texte_affiche(evts)
    assert "REFUS" not in texte and "[RE" not in texte and "FUS]" not in texte
    assert texte.startswith("Le moniteur détecte les pannes") and texte.endswith("[1]")


async def test_rien_d_utile_autour_du_marqueur_vaut_refus(fabriquer_assistant):
    for fragments in (["[RE", "FUS] [REFUS]"], [" [refus]", "."], ["[1] ", "[REF", "US]"]):
        a = await fabriquer_assistant(generateur=GenerateurEnMorceaux(fragments))
        evts = await evenements(a, "Le moniteur détecte-t-il les pannes ?")
        assert fin(evts)["chemin"] == "refus_modele", fragments
        assert "texte" not in types(evts), fragments


async def test_un_chiffre_invente_n_atteint_jamais_le_visiteur(fabriquer_assistant):
    gen = FauxGenerateur("Le moniteur détecte 99,9 % des pannes [1].")
    a = await fabriquer_assistant(generateur=gen)
    evts = await evenements(a, "Le moniteur détecte-t-il les pannes ?", diagnostic=True)
    texte = "".join(e.donnees["texte"] for e in evts if e.type == "texte")
    assert "99,9" not in texte and "(voir la source)" in texte
    assert fin(evts)["bilan"]["chiffres_remplaces"] == 1
    diag = next(e for e in evts if e.type == "diagnostic").donnees
    assert "99,9" in diag["brut"]


async def test_sans_renvoi_les_pages_consultees_sont_montrees(fabriquer_assistant):
    a = await fabriquer_assistant(generateur=FauxGenerateur("Le moniteur détecte les pannes."))
    evts = await evenements(a, "Le moniteur détecte-t-il les pannes ?")
    sources = next(e for e in evts if e.type == "sources").donnees
    assert sources["citees"] is False and sources["sources"]
    assert fin(evts)["bilan"]["sources_citees"] == 0


async def test_plafond_de_jetons_transmis(fabriquer_assistant):
    gen = FauxGenerateur()
    a = await fabriquer_assistant(generateur=gen, jetons_reponse=7)
    await evenements(a, "Quel taux de détection des pannes ?")
    assert gen.appels[0]["max_jetons"] == 7


class GenerateurLent:
    nom = "lent"

    async def rediger(self, consigne, contenu, max_jetons):
        yield Fragment(texte="Début")
        await asyncio.sleep(5)
        yield Fragment(texte=" fin")


async def test_delai_depasse(fabriquer_assistant):
    a = await fabriquer_assistant(generateur=GenerateurLent(), delai_s=0.05)
    evts = await evenements(a, "Le moniteur détecte-t-il les pannes ?")
    assert "erreur" in types(evts)
    assert fin(evts)["chemin"] == "delai"


async def test_la_consigne_est_versionnee(fabriquer_assistant):
    a = await fabriquer_assistant()
    assert "[REFUS]" in a.consigne
    assert len(a.version_consigne) == 12


class GenerateurMuet(FauxGenerateur):
    """Les `lents` premiers appels ne rendent rien pendant `attente` secondes."""

    def __init__(self, lents: int, attente: float) -> None:
        super().__init__()
        self.lents = lents
        self.attente = attente

    async def rediger(self, consigne, contenu, max_jetons, schema=None):
        if len(self.appels) < self.lents:
            self.appels.append({"lent": True})
            await asyncio.sleep(self.attente)
        async for f in super().rediger(consigne, contenu, max_jetons, schema):
            yield f


async def test_premier_mot_trop_lent_rejoue_une_fois(fabriquer_assistant):
    gen = GenerateurMuet(lents=1, attente=5)
    a = await fabriquer_assistant(generateur=gen, delai_premier_s=0.05, delai_s=2)
    evts = await evenements(a, "Quel taux de détection des pannes le moniteur atteint-il ?")
    assert fin(evts)["chemin"] == "reponse"
    assert len(gen.appels) == 2


async def test_premier_mot_toujours_lent_finit_en_delai(fabriquer_assistant):
    gen = GenerateurMuet(lents=5, attente=5)
    a = await fabriquer_assistant(generateur=gen, delai_premier_s=0.05, delai_s=2)
    evts = await evenements(a, "Quel taux de détection des pannes le moniteur atteint-il ?")
    assert fin(evts)["chemin"] == "delai"
    assert len(gen.appels) == 2


# Zone grise du seuil (30/11/2026)


async def _distance(fabriquer_assistant, question: str) -> float:
    a = await fabriquer_assistant()
    return fin(await evenements(a, question))["bilan"]["meilleure_distance"]


async def test_zone_grise_le_modele_lit_les_passages(fabriquer_assistant):
    q = "Quel taux de détection des pannes le moniteur atteint-il ?"
    d = await _distance(fabriquer_assistant, q)
    gen = FauxGenerateur()
    a = await fabriquer_assistant(generateur=gen, seuil=d - 0.01, borne_zone_grise=d + 0.01)
    assert a.p.seuil_refus == d + 0.01
    evts = await evenements(a, q)
    assert fin(evts)["chemin"] == "reponse" and len(gen.appels) == 1


async def test_zone_grise_le_modele_peut_refuser(fabriquer_assistant):
    q = "Quel taux de détection des pannes le moniteur atteint-il ?"
    d = await _distance(fabriquer_assistant, q)
    gen = FauxGenerateur("[REFUS]")
    a = await fabriquer_assistant(generateur=gen, seuil=d - 0.01, borne_zone_grise=d + 0.01)
    evts = await evenements(a, q)
    assert fin(evts)["chemin"] == "refus_modele" and len(gen.appels) == 1


async def test_au_dessus_de_la_borne_le_code_refuse(fabriquer_assistant):
    q = "Quel taux de détection des pannes le moniteur atteint-il ?"
    d = await _distance(fabriquer_assistant, q)
    gen = FauxGenerateur()
    a = await fabriquer_assistant(generateur=gen, seuil=d - 0.02, borne_zone_grise=d - 0.01)
    evts = await evenements(a, q)
    assert fin(evts)["chemin"] == "refus_seuil" and gen.appels == []
    # Sans zone grise (defaut -1), ou borne sous le seuil : le seuil seul joue.
    p = Parametres(seuil_distance=0.3)
    assert p.seuil_refus == 0.3
    p.borne_zone_grise = 0.2
    assert p.seuil_refus == 0.3


async def test_comparaison_et_agent_suivent_la_meme_borne(fabriquer_assistant, corpus_exemple):
    q = "Quel taux de détection des pannes le moniteur atteint-il ?"
    d = await _distance(fabriquer_assistant, q)
    a = await fabriquer_assistant(seuil=d - 0.01, borne_zone_grise=d + 0.01)
    passages, refus = await a._passages_comparaison((q,), "fr", Bilan())
    assert passages and not refus
    a.p.borne_zone_grise = -1.0
    assert (await a._passages_comparaison((q,), "fr", Bilan()))[1] is True
    morceaux, coord = corpus_exemple
    p = Parametres(seuil_distance=0.30, borne_zone_grise=0.40, site=SITE)
    agent = AssistantAgent(a.embedder, a.recherche, FauxModeleAgent(), p, coord, morceaux)
    assert agent._outils("fr").seuil == 0.40


# Question d'un seul mot : recherche rattachee a Noan, question d'origine au modele


def test_requete_de_recherche_d_une_question_d_un_mot():
    assert requete_de_recherche("AWS ?", "fr") == "Noan a-t-il utilisé AWS ?"
    assert requete_de_recherche("  kubernetes", "en") == "Has Noan used kubernetes?"
    assert requete_de_recherche("C# ?", "fr") == "Noan a-t-il utilisé C# ?"
    for q in ("Noan ?", "??", "2026", "a", "azerty uiop", "Noan dispo", "Il connaît AWS ?"):
        assert requete_de_recherche(q, "fr") == q


async def test_une_question_d_un_mot_cherche_la_phrase_mais_le_modele_lit_l_origine(
    fabriquer_assistant,
):
    gen = FauxGenerateur()
    a = await fabriquer_assistant(generateur=gen)
    vus: list[str] = []
    vectoriser = a.embedder.vectoriser

    async def espion(textes, tache, titres=None):
        vus.extend(textes)
        return await vectoriser(textes, tache, titres)

    a.embedder.vectoriser = espion
    await evenements(a, "Python ?")
    assert vus == ["Noan a-t-il utilisé Python ?"]
    assert gen.appels[0]["contenu"].startswith("Question : Python ?\n")


# Renvoi sans antecedent : le code demande de preciser


def test_renvoi_sans_antecedent():
    for q in (
        "et pour l'autre projet ?",
        "Et pour l\u2019autre ?",
        "et celui-là ?",
        "And what about the other one?",
        "what about that project?",
    ):
        assert renvoi_sans_antecedent(q), q
    for q in (
        "Et pour Hydre ?",
        "Et quelles technos utilise-t-il ?",
        "and then?",
        "what about the thing",
        "Quel est l'autre projet de vision ?",
        "et pour l'autre projet, celui qu'il a fait seul en robotique, combien de bras ?",
    ):
        assert not renvoi_sans_antecedent(q), q


async def test_premiere_question_qui_renvoie_a_rien_demande_de_preciser(fabriquer_assistant):
    gen = FauxGenerateur()
    a = await fabriquer_assistant(generateur=gen)
    avant = a.embedder.appels
    for langue, attendu in (("fr", "nommer le projet"), ("en", "name the project")):
        evts = await evenements(a, "et pour l'autre projet ?", langue)
        assert types(evts) == ["refus", "fin"]
        refus = evts[0].donnees
        assert refus["motif"] == "precision" and attendu in refus["texte"]
        assert fin(evts)["chemin"] == "refus_precision"
    assert a.embedder.appels == avant and gen.appels == []
