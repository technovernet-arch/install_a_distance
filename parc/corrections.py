"""Correction du nom et des MAC des PC dans la base, avec ce que le RESEAU dit du PC.

Le reseau fait foi (WAPT n'est jamais utilise pour decider) :
- NetBIOS : la machine qui repond a l'IP du PC donne elle-meme son nom et la MAC de la carte utilisee ;
- l'annuaire (Active Directory) complete seulement un nom NetBIOS tronque a 15 caracteres ;
- l'exploration du reseau, pour les PC renommes dont le nouveau nom est sur.
Un PC renomme (meme carte, nouveau nom) est renomme dans le parc ; sa configuration WAPT est ensuite relancee
pour qu'il se redeclare sur le serveur WAPT sous son nouveau nom (voir actions.resoudre, type "renomme").
Rien n'est modifie sans confirmation de l'utilisateur.
"""

import sqlite3

from .db import normaliser_mac
from .wapt import nom_court


def liste_macs(texte):
    """'AA:..,BB:..' -> ['AA:..', 'BB:..'] (MAC invalides ignorees)."""
    macs = []
    for m in (texte or "").replace(";", ",").split(","):
        try:
            m = normaliser_mac(m)
        except ValueError:
            continue
        if m and m not in macs:
            macs.append(m)
    return macs


def macs_pc(pc):
    """MAC du PC dans l'application : la principale puis les autres cartes."""
    return liste_macs(",".join((pc.get("mac") or "", pc.get("macs_autres") or "")))


def _unique(macs):
    vus = []
    for m in macs:
        if m and m not in vus:
            vus.append(m)
    return vus


class NomsAnnuaire:
    """Noms complets des ordinateurs de l'annuaire, lus une seule fois et seulement si besoin."""

    def __init__(self):
        self._noms = None

    def complet(self, nom_netbios):
        """Nom complet si le nom NetBIOS (15 caracteres max) est tronque et sans ambiguite, sinon ''."""
        court = nom_court(nom_netbios)
        if len(court) < 15:
            return ""
        if self._noms is None:
            from .exploration import noms_ad
            self._noms = noms_ad()
        trouves = {n for n in self._noms if nom_court(n).startswith(court)}
        return trouves.pop() if len(trouves) == 1 else ""


def proposer(db, pc, macs_autres_pc, annuaire=None, tous=None):
    """Ce qu'il faudrait corriger dans la base pour ce PC, d'apres le reseau seulement.
    macs_autres_pc : MAC connues des autres PC du parc (base ou reseau).
    Retourne {"pc", "nom", "macs", "motifs", "renomme", ...} ou {"pc", "refus"}.
    "doublon_de" : la fiche est en trop (meme machine qu'un autre PC d'apres le reseau), a supprimer ;
    "supprimer" : doublon de l'onglet Exploration a supprimer en renommant ce PC."""
    connues = macs_pc(pc)
    nom = pc["nom"]
    netbios = pc.get("nom_reseau_source") == "NetBIOS" and pc.get("nom_reseau")
    mac_nb = pc.get("mac_reseau") if netbios else ""
    motifs = []
    resultat = {"pc": pc, "renomme": False}
    if tous is None:
        tous = db.query("SELECT * FROM pcs")

    # --- doublon par la carte : le reseau confirme qu'une carte de cette fiche est celle d'un autre PC
    # (ce PC a repondu lui-meme, NetBIOS, sous son propre nom avec cette carte). Utile quand cette fiche-ci
    # n'a pas de releve fiable (PC eteint, NetBIOS sans reponse).
    def confirme(p, m):
        return (p.get("nom_reseau_source") == "NetBIOS" and p.get("mac_reseau") == m
                and nom_court(p.get("nom_reseau")) == nom_court(p["nom"])[:15])

    moi_confirme = bool(netbios) and nom_court(pc["nom_reseau"]) == nom_court(nom)[:15]
    if not moi_confirme and connues:
        proprietaires = {}
        for m in connues:
            for p in tous:
                if p["id"] != pc["id"] and m in macs_pc(p) and (
                        confirme(p, m) or (pc.get("decouvert") and not p.get("decouvert"))):
                    proprietaires[m] = p
                    break
        if len(proprietaires) == len(connues):   # toutes ses cartes sont a d'autres PC : fiche en trop
            m, autre = next(iter(proprietaires.items()))
            preuve = (f"sur le réseau, la carte {m} répond sous le nom {autre['nom']}" if confirme(autre, m)
                      else f"même carte {m} (machine trouvée par l'exploration)")
            return {**resultat, "nom": nom, "macs": connues, "doublon_de": autre, "macs_garde": None,
                    "motifs": [f"doublon de {autre['nom']} : {preuve} → fiche {nom} supprimée"]}
        if proprietaires and not (netbios and mac_nb in connues):
            nouvelles = [m for m in connues if m not in proprietaires]
            return {**resultat, "nom": nom, "macs": nouvelles, "motifs": [
                "MAC retirée(s), confirmée(s) sur le réseau pour un autre PC : "
                + ", ".join(f"{m} ({p['nom']})" for m, p in proprietaires.items())]}

    # --- nom
    cible = nom
    if netbios and nom_court(pc["nom_reseau"]) != nom_court(nom)[:15]:
        if not mac_nb or mac_nb not in connues:
            return {"pc": pc, "refus": f"une autre machine ({pc['nom_reseau']}, carte {mac_nb or 'inconnue'}) répond "
                                       "à l'adresse de ce PC : enregistrement DNS ancien ou PC éteint, rien à corriger"}
        # meme carte reseau, autre nom. Le PC qui porte deja ce nom dans le parc ?
        court = nom_court(pc["nom_reseau"])
        autres = [p for p in tous if p["id"] != pc["id"] and nom_court(p["nom"])[:15] == court]
        autre = autres[0] if autres else None
        if autre is not None and (not autre.get("decouvert") or pc.get("decouvert")):
            # DOUBLON : sur le reseau, la carte de cette fiche repond sous le nom d'un autre PC du parc, qui a deja
            # sa fiche. Le reseau fait foi : cette fiche-ci est en trop, sa suppression est proposee. La fiche
            # gardee recoit la carte qui repond (le reste de ses cartes est verifie par sa propre correction).
            motif = (f"doublon de {autre['nom']} : sur le réseau, la carte {mac_nb} de cette fiche répond sous le "
                     f"nom {pc['nom_reseau']} → fiche {nom} supprimée")
            garde = macs_pc(autre)
            if mac_nb not in garde:
                garde = [mac_nb] + garde
                motif += f" ; carte {mac_nb} ajoutée à {autre['nom']}"
            return {**resultat, "nom": nom, "macs": connues, "motifs": [motif], "doublon_de": autre,
                    "macs_garde": garde if garde != macs_pc(autre) else None}
        # PC renomme : le reseau fait foi. NetBIOS tronque a 15 caracteres : nom complet par l'annuaire
        cible = pc["nom_reseau"].split(".")[0]
        complet = (annuaire or NomsAnnuaire()).complet(cible)
        if complet:
            cible = complet
        elif len(nom_court(cible)) >= 15:
            return {"pc": pc, "refus": f"renommé d'après le réseau, mais le nom NetBIOS {cible} est peut-être "
                                       "tronqué (15 caractères) et l'annuaire ne donne pas le nom complet"}
        motifs.append(f"renommé : {nom} → {cible} (même carte réseau {mac_nb})")
        resultat["renomme"] = True
        if autre is not None:   # machine de l'onglet Exploration qui porte deja ce nom : doublon a supprimer
            resultat["supprimer"] = autre
            motifs.append(f"doublon {autre['nom']} (onglet Exploration, même machine sur le réseau) supprimé")

    # --- MAC : la carte qui repond devient la principale ; les autres cartes de la fiche (Wi-Fi...) sont
    # gardees, sauf celles que le reseau attribue a un autre PC
    doublon = resultat.get("supprimer")
    cartes_doublon = macs_pc(doublon) + [doublon.get("mac_reseau") or ""] if doublon else []
    autres_pc = set(macs_autres_pc) - set(cartes_doublon)   # le doublon supprime n'est pas un autre PC
    if mac_nb:
        autres_cartes = [m for m in connues if m != mac_nb]
        retirees = [m for m in autres_cartes if m in autres_pc]
        nouvelles = [mac_nb] + [m for m in autres_cartes if m not in retirees]
        # cartes du doublon trouvees sous ce nom par l'exploration (Wi-Fi...) : reportees sur le PC
        nouvelles += [m for m in _unique(cartes_doublon) if m and m not in nouvelles and m not in autres_pc]
        if retirees:
            motifs.append(f"MAC retirée(s), appartenant à un autre PC : {', '.join(retirees)}")
    else:
        nouvelles = connues
        if cible == nom:
            return {"pc": pc, "refus": "pas de donnée réseau fiable : le PC ne répond pas à NetBIOS "
                                       "(éteint ou bloqué) – l'actualiser quand il est allumé"}
    ajoutees = [m for m in nouvelles if m not in connues]
    if ajoutees:
        motifs.append(f"MAC ajoutée(s), relevée(s) sur le réseau : {', '.join(ajoutees)}")
    if nouvelles and connues and nouvelles[0] != connues[0] and not ajoutees and not motifs:
        motifs.append("ordre des MAC (la carte qui répond en premier)")
    if cible == nom and nouvelles == connues:
        return {"pc": pc, "refus": "déjà à jour"}
    return {**resultat, "nom": cible, "macs": nouvelles, "motifs": motifs}


def proposer_renommes(db, renommes):
    """PC renommes trouves par l'exploration -> (propositions pour appliquer(), liste de refus en texte)."""
    propositions, refus = [], []
    pris = {nom_court(p["nom"]): p["id"] for p in db.query("SELECT id, nom FROM pcs")}
    pcs = {p["id"]: p for p in db.pcs_par_ids([r["pc"]["id"] for r in renommes])}
    for r in renommes:
        pc, cible = pcs.get(r["pc"]["id"]), r["nom"]
        if pc is None or nom_court(pc["nom"]) == nom_court(cible):
            continue    # supprime ou deja renomme entre-temps
        if pris.get(nom_court(cible), pc["id"]) != pc["id"]:
            refus.append(f"{pc['nom']} répond sous le nom {cible}, mais {cible} existe déjà dans le parc")
            continue
        pris[nom_court(cible)] = pc["id"]
        propositions.append({"pc": pc, "nom": cible, "macs": macs_pc(pc), "renomme": True,
                             "motifs": [f"renommé : {pc['nom']} → {cible} (même carte réseau {r['mac']}, "
                                        f"nom confirmé par {r['source']})"]})
    return propositions, refus


def appliquer(db, propositions, origine):
    """Enregistre les propositions dans la base. Retourne la liste des messages pour le journal."""
    messages = []
    for p in propositions:
        pc = p["pc"]
        if p.get("doublon_de"):   # fiche en trop : supprimee, la fiche gardee recoit la carte qui repond
            garde = p["doublon_de"]
            db.supprimer_pc(pc["id"], origine=origine)
            if p.get("macs_garde"):
                db.modifier_pc(garde["id"], origine=origine, mac=p["macs_garde"][0],
                               macs_autres=",".join(p["macs_garde"][1:]))
            messages.append(f"[{pc['nom']}] supprimé – {'; '.join(p['motifs'])}")
            continue
        champs = {"mac": p["macs"][0] if p["macs"] else "", "macs_autres": ",".join(p["macs"][1:])}
        if p["nom"] != pc["nom"]:
            champs.update(nom=p["nom"], nom_reseau="", nom_reseau_source="")
        if p.get("supprimer"):
            db.supprimer_pc(p["supprimer"]["id"], origine=origine)
            messages.append(f"[{p['supprimer']['nom']}] supprimé : doublon de {pc['nom']} (même carte réseau)")
        try:
            db.modifier_pc(pc["id"], origine=origine, **champs)
        except sqlite3.IntegrityError:
            messages.append(f"[{pc['nom']}] non corrigé : le nom {p['nom']} existe déjà dans le parc")
            continue
        messages.append(f"[{pc['nom']}] corrigé : {p['nom']}, {', '.join(p['macs']) or 'sans MAC'}"
                        f" – {'; '.join(p['motifs']) or 'MAC'}")
    return messages
