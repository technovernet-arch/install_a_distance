"""Import / export des fichiers CSV de salle (format : NOM_PC,AA:BB:CC:DD:EE:FF[,MAC 2e carte...])."""

import csv
import sqlite3

from .db import normaliser_mac


def lire_csv(chemin):
    """Retourne (liste de (nom, mac, autres MAC 'AA:..,BB:..'), liste d'erreurs). Gere UTF-8, UTF-16 et ANSI."""
    with open(chemin, "rb") as f:
        brut = f.read()
    if brut.startswith((b"\xff\xfe", b"\xfe\xff")):
        texte = brut.decode("utf-16")
    else:
        try:
            texte = brut.decode("utf-8-sig")
        except UnicodeDecodeError:
            texte = brut.decode("cp1252")

    postes, erreurs = [], []
    for num, ligne in enumerate(texte.splitlines(), 1):
        ligne = ligne.strip()
        if not ligne:
            continue
        cols = [c.strip() for c in ligne.split(",")]
        if len(cols) < 2:
            erreurs.append(f"ligne {num} ignorée : {ligne!r}")
            continue
        try:
            macs = [normaliser_mac(c) for c in cols[1:] if c]
        except ValueError as e:
            erreurs.append(f"ligne {num} : {e}")
            continue
        postes.append((cols[0], macs[0] if macs else "", ",".join(dict.fromkeys(macs[1:]))))
    return postes, erreurs


def importer(db, chemin, nom_salle, deplacer_existants=False):
    """Importe un CSV dans la salle (creee si besoin).

    PC deja connu : ignore, sauf si deplacer_existants=True (salle et MAC mis a jour).
    Retourne un dict de compteurs + la liste des erreurs.
    """
    postes, erreurs = lire_csv(chemin)
    if not postes:
        return {"ajoutes": 0, "deplaces": 0, "ignores": 0, "erreurs": erreurs or ["aucun PC valide"]}
    salle = db.salle_par_nom(nom_salle)
    salle_id = salle["id"] if salle else db.ajouter_salle(nom_salle)

    stats = {"ajoutes": 0, "deplaces": 0, "ignores": 0}
    for nom, mac, autres in postes:
        existant = db.pc_par_nom(nom)
        if existant is None:
            try:
                db.ajouter_pc(nom=nom, mac=mac, macs_autres=autres, salle_id=salle_id)
                stats["ajoutes"] += 1
            except sqlite3.IntegrityError:
                stats["ignores"] += 1
        elif deplacer_existants:
            db.modifier_pc(existant["id"], salle_id=salle_id, mac=mac or existant["mac"],
                           macs_autres=autres if mac else existant["macs_autres"])
            stats["deplaces"] += 1
        else:
            stats["ignores"] += 1
    stats["erreurs"] = erreurs
    return stats


def exporter(pcs, chemin):
    with open(chemin, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        for pc in pcs:
            w.writerow([pc["nom"], pc["mac"], *[m for m in (pc.get("macs_autres") or "").split(",") if m]])
