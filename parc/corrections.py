"""Correction du nom et des MAC des PC dans la base, avec ce que le reseau et WAPT disent du PC.

Sources fiables seulement :
- NetBIOS : la machine qui repond a l'IP du PC donne elle-meme son nom et la MAC de la carte utilisee ;
- WAPT : la liste des cartes physiques du poste (LAN et Wi-Fi), quand le nom WAPT est celui du PC ;
- l'exploration du reseau, pour les PC renommes dont le nouveau nom est sur.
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


def proposer(db, pc, macs_autres_pc):
    """Ce qu'il faudrait corriger dans la base pour ce PC.
    macs_autres_pc : MAC connues des autres PC du parc (base ou reseau).
    Retourne {"pc", "nom", "macs", "motifs"} ou {"pc", "refus"}."""
    connues = macs_pc(pc)
    nom = pc["nom"]
    netbios = pc.get("nom_reseau_source") == "NetBIOS" and pc.get("nom_reseau")
    mac_nb = pc.get("mac_reseau") if netbios else ""
    wapt_macs = liste_macs(pc.get("wapt_macs"))
    motifs = []

    # --- nom
    cible = nom
    if netbios and nom_court(pc["nom_reseau"]) != nom_court(nom)[:15]:
        meme_machine = mac_nb and (mac_nb in connues)
        if not meme_machine:
            return {"pc": pc, "refus": f"une autre machine ({pc['nom_reseau']}) répond à ce nom : enregistrement "
                                       "DNS ancien ou PC éteint remplacé, rien à corriger"}
        # meme carte reseau, autre nom : PC renomme. NetBIOS tronque a 15 caracteres : nom complet par WAPT
        cible = pc["nom_reseau"]
        if pc.get("wapt_nom") and nom_court(pc["wapt_nom"]).startswith(nom_court(cible)):
            cible = pc["wapt_nom"].split(".")[0]
        motifs.append(f"renommé : {nom} → {cible} (même carte réseau {mac_nb})")
        existant = db.pc_par_nom(cible)
        if existant and existant["id"] != pc["id"]:
            return {"pc": pc, "refus": f"PC renommé en {cible}, mais ce nom existe déjà dans le parc : "
                                       f"supprimer d'abord le doublon {cible}"}

    # --- MAC
    wapt_ok = wapt_macs and pc.get("wapt_nom") and nom_court(pc["wapt_nom"]) == nom_court(cible)
    if wapt_ok:
        # liste complete des cartes physiques : l'ordre est garde, les cartes manquantes ajoutees
        nouvelles = _unique([m for m in connues if m in wapt_macs] + [mac_nb] + wapt_macs)
        retirees = [m for m in connues if m not in nouvelles]
        if retirees:
            motifs.append(f"MAC retirée(s), inconnue(s) de WAPT pour ce poste : {', '.join(retirees)}")
    elif mac_nb:
        # PC absent de WAPT : seule la carte qui repond est confirmee. Une MAC de la base non confirmee est
        # retiree (sinon une MAC fausse resterait, et "Allumer" reveillerait une autre machine)
        nouvelles = [mac_nb]
        retirees = [m for m in connues if m != mac_nb]
        if retirees:
            autre_pc = [m for m in retirees if m in macs_autres_pc]
            motifs.append(f"MAC retirée(s), non confirmée(s) par le réseau : {', '.join(retirees)}"
                          + (f" (dont {', '.join(autre_pc)} appartenant à un autre PC)" if autre_pc else ""))
    else:
        nouvelles = connues
        if cible == nom:
            return {"pc": pc, "refus": "pas de donnée fiable : le PC ne répond pas à NetBIOS "
                                       "(éteint ou bloqué) et n'est pas dans WAPT sous ce nom"}
    ajoutees = [m for m in nouvelles if m not in connues]
    if ajoutees:
        motifs.append(f"MAC ajoutée(s) : {', '.join(ajoutees)}")
    if nouvelles and connues and nouvelles[0] != connues[0] and not ajoutees and not motifs:
        motifs.append("ordre des MAC")
    if cible == nom and nouvelles == connues:
        return {"pc": pc, "refus": "déjà à jour"}
    return {"pc": pc, "nom": cible, "macs": nouvelles, "motifs": motifs}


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
        propositions.append({"pc": pc, "nom": cible, "macs": macs_pc(pc),
                             "motifs": [f"renommé : {pc['nom']} → {cible} (même carte réseau {r['mac']}, "
                                        f"nom confirmé par {r['source']})"]})
    return propositions, refus


def appliquer(db, propositions, origine):
    """Enregistre les propositions dans la base. Retourne la liste des messages pour le journal."""
    messages = []
    for p in propositions:
        pc = p["pc"]
        champs = {"mac": p["macs"][0] if p["macs"] else "", "macs_autres": ",".join(p["macs"][1:])}
        if p["nom"] != pc["nom"]:
            champs.update(nom=p["nom"], nom_reseau="", nom_reseau_source="")
        try:
            db.modifier_pc(pc["id"], origine=origine, **champs)
        except sqlite3.IntegrityError:
            messages.append(f"[{pc['nom']}] non corrigé : le nom {p['nom']} existe déjà dans le parc")
            continue
        messages.append(f"[{pc['nom']}] corrigé : {p['nom']}, {', '.join(p['macs']) or 'sans MAC'}"
                        f" – {'; '.join(p['motifs']) or 'MAC'}")
    return messages
