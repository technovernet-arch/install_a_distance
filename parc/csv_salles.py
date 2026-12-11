"""Mise a jour des fichiers CSV de salle (NOM,MAC[,MAC2...]) avec ce que le reseau et WAPT disent du PC.

Sources fiables seulement :
- NetBIOS : la machine qui repond a l'IP du PC donne elle-meme son nom et la MAC de la carte utilisee ;
- WAPT : la liste des cartes physiques du poste (LAN et Wi-Fi), quand le nom WAPT est celui du PC.
Le DNS (peut etre ancien) ne sert jamais a modifier un CSV.
"""

import shutil
from datetime import datetime

from .config import SALLES_DIR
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
    """MAC du PC dans l'application (= CSV) : la principale puis les autres cartes."""
    return liste_macs(",".join((pc.get("mac") or "", pc.get("macs_autres") or "")))


def _unique(macs):
    vus = []
    for m in macs:
        if m and m not in vus:
            vus.append(m)
    return vus


def proposer(db, pc, macs_autres_pc):
    """Ce qu'il faudrait ecrire dans le CSV pour ce PC.
    macs_autres_pc : MAC connues des autres PC du parc (CSV ou reseau).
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
                                       "DNS ancien ou PC éteint remplacé, rien à changer dans le CSV"}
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
        # liste complete des cartes physiques : l'ordre du CSV est garde, les cartes manquantes ajoutees
        nouvelles = _unique([m for m in connues if m in wapt_macs] + [mac_nb] + wapt_macs)
        retirees = [m for m in connues if m not in nouvelles]
        if retirees:
            motifs.append(f"MAC retirée(s), inconnue(s) de WAPT pour ce poste : {', '.join(retirees)}")
    elif mac_nb:
        # PC absent de WAPT : seule la carte qui repond est confirmee. Une MAC du CSV non confirmee est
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


# ------------------------------------------------------------------ fichiers
def _lire(chemin):
    brut = chemin.read_bytes()
    if brut.startswith((b"\xff\xfe", b"\xfe\xff")):
        encodage = "utf-16"
    elif brut.startswith(b"\xef\xbb\xbf"):
        encodage = "utf-8-sig"
    else:
        try:
            brut.decode("utf-8")
            encodage = "utf-8"
        except UnicodeDecodeError:
            encodage = "cp1252"
    fin = "\r\n" if b"\r\n" in brut or b"\r\x00\n\x00" in brut else "\n"
    return brut.decode(encodage), encodage, fin


def _sauvegarder(chemin):
    dossier = SALLES_DIR / "sauvegardes"
    dossier.mkdir(exist_ok=True)
    shutil.copy2(chemin, dossier / f"{chemin.stem}_{datetime.now():%Y%m%d-%H%M%S}{chemin.suffix}")


def appliquer(db, propositions):
    """Ecrit les propositions dans les CSV de salles/ (sauvegarde avant) et dans la base.
    Retourne la liste des messages pour le journal."""
    messages = []
    restantes = {nom_court(p["pc"]["nom"]): p for p in propositions}
    fichiers = sorted(SALLES_DIR.glob("*.csv"), key=lambda f: f.name.lower())
    for chemin in fichiers:
        try:
            texte, encodage, fin = _lire(chemin)
        except OSError as e:
            messages.append(f"{chemin.name} illisible : {e}")
            continue
        lignes = texte.splitlines()
        modifie = []
        for i, ligne in enumerate(lignes):
            cle = nom_court(ligne.split(",")[0])
            p = restantes.get(cle)
            if p and ligne.strip():
                nouvelle = ",".join([p["nom"], *p["macs"]])
                if ligne.strip() != nouvelle:
                    lignes[i] = nouvelle
                    modifie.append(p)
                p.setdefault("fichiers", []).append(chemin.name)
        if modifie:
            _sauvegarder(chemin)
            chemin.write_bytes((fin.join(lignes) + (fin if texte.endswith(("\n", "\r")) else "")).encode(encodage))
    for p in propositions:
        pc = p["pc"]
        if not p.get("fichiers"):   # absent de tous les CSV : ajoute au CSV de sa salle
            if pc.get("salle"):
                chemin = SALLES_DIR / f"{pc['salle']}.csv"
                if chemin.exists():
                    texte, encodage, fin = _lire(chemin)
                    _sauvegarder(chemin)
                    sep = "" if not texte or texte.endswith(("\n", "\r")) else fin
                    chemin.write_bytes((texte + sep + ",".join([p["nom"], *p["macs"]]) + fin).encode(encodage))
                else:
                    chemin.write_text(",".join([p["nom"], *p["macs"]]) + "\r\n", encoding="utf-8")
                p["fichiers"] = [f"{chemin.name} (ajouté)"]
            else:
                p["fichiers"] = ["aucun CSV (PC sans salle) : base seulement"]
        champs = {"mac": p["macs"][0] if p["macs"] else "", "macs_autres": ",".join(p["macs"][1:])}
        if p["nom"] != pc["nom"]:
            champs.update(nom=p["nom"], nom_reseau="", nom_reseau_source="")
        db.modifier_pc(pc["id"], **champs)
        messages.append(f"[{pc['nom']}] CSV mis à jour ({', '.join(p['fichiers'])}) : "
                        f"{','.join([p['nom'], *p['macs']])} – {'; '.join(p['motifs']) or 'MAC'}")
    return messages
