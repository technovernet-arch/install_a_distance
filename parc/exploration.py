"""Exploration du reseau : detecte toutes les machines allumees (ARP) et alimente la base.

- Balayage ARP (SendARP) : fonctionne meme si le pare-feu bloque le ping, et donne l'adresse MAC
  (donc le WOL). Limite au reseau local (meme segment), ce qui est le cas des salles.
- Nom obtenu par DNS inverse.
- Machine deja connue (meme MAC ou meme nom) : IP / etat / derniere vue mis a jour.
- Machine inconnue : ajoutee avec decouvert=1 -> visible dans la salle "Exploration du reseau"
  jusqu'a ce qu'elle soit rangee dans une salle.
- Machines decouvertes non revues depuis JOURS_PURGE jours : supprimees.
"""

import ctypes
import ipaddress
import re
import socket
import sqlite3
import struct
import subprocess
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta

from .db import maintenant

THREADS_ARP = 128
THREADS_DNS = 64
MAX_ADRESSES = 8192          # garde-fou : pas plus d'un /19 au total
JOURS_PURGE = 30

ALLUME, ETEINT = "ALLUMÉ", "ÉTEINT"


def plages_auto():
    """Reseau(x) des cartes reseau locales, d'apres ipconfig (ex. ['172.22.112.0/21'])."""
    try:
        sortie = subprocess.run(["ipconfig"], capture_output=True,
                                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout
    except OSError:
        return []
    texte = sortie.decode("cp850", errors="replace")
    reseaux, ip = [], None
    for ligne in texte.splitlines():
        m = re.search(r"(\d+\.\d+\.\d+\.\d+)", ligne)
        if not m:
            continue
        if "IPv4" in ligne:
            ip = m.group(1)
        elif ip and ("asque" in ligne or "ask" in ligne):
            reseau = ipaddress.ip_network(f"{ip}/{m.group(1)}", strict=False)
            if not reseau.is_link_local and not reseau.is_loopback and str(reseau) not in reseaux:
                reseaux.append(str(reseau))
            ip = None
    return reseaux


def lire_plages(texte):
    """'172.22.112.0/21, 10.0.0.0/24' -> liste d'objets reseau ; '' -> detection automatique."""
    morceaux = [p.strip() for p in re.split(r"[,;\s]+", texte or "") if p.strip()] or plages_auto()
    reseaux = [ipaddress.ip_network(p, strict=False) for p in morceaux]
    if sum(r.num_addresses for r in reseaux) > MAX_ADRESSES:
        raise ValueError(f"plage trop grande (> {MAX_ADRESSES} adresses)")
    return reseaux


def _sendarp(ip):
    dest = struct.unpack("<I", socket.inet_aton(ip))[0]
    tampon = ctypes.c_buffer(8)
    longueur = ctypes.c_ulong(6)
    if ctypes.windll.iphlpapi.SendARP(dest, 0, ctypes.byref(tampon), ctypes.byref(longueur)) == 0 \
            and longueur.value == 6:
        return ":".join(f"{b:02X}" for b in tampon.raw[:6])
    return None


def _nom_dns(ip):
    try:
        return socket.gethostbyaddr(ip)[0].split(".")[0]
    except OSError:
        return ""


def balayer(reseaux, cancel):
    """Retourne [(ip, mac, nom)] des machines qui repondent."""
    ips = [str(h) for r in reseaux for h in r.hosts()]

    def un(ip):
        return None if cancel.is_set() else _sendarp(ip)

    with ThreadPoolExecutor(THREADS_ARP) as pool:
        trouves = [(ip, mac) for ip, mac in zip(ips, pool.map(un, ips)) if mac and not mac_aleatoire(mac)]
    if cancel.is_set():
        return []
    with ThreadPoolExecutor(THREADS_DNS) as pool:
        noms = list(pool.map(_nom_dns, [ip for ip, _ in trouves]))
    return [(ip, mac, nom) for (ip, mac), nom in zip(trouves, noms)]


def mac_aleatoire(mac):
    """MAC 'administree localement' (2e chiffre 2, 6, A ou E) : adresse privee aleatoire de
    telephone/tablette, qui change regulierement. Jamais utilisee par un PC fixe."""
    return bool(int(mac[1], 16) & 2)


def _court(nom):
    return nom.split(".")[0].lower()


def explorer(db, plages, cancel, on_pc=lambda pc_id, champs: None):
    """Balaye le reseau et met a jour la base. Retourne un dict de statistiques."""
    reseaux = lire_plages(plages)
    machines = balayer(reseaux, cancel)
    if cancel.is_set():
        return None
    vue = maintenant()

    connus = db.query("SELECT id, nom, mac, ip, decouvert FROM pcs")
    par_mac = {p["mac"]: p for p in connus if p["mac"]}
    par_nom = {_court(p["nom"]): p for p in connus}
    stats = {"trouves": len(machines), "nouveaux": 0, "connus": 0, "decouverts": 0,
             "purges": 0, "plages": ", ".join(map(str, reseaux))}
    vus = set()

    for ip, mac, nom in machines:
        pc = par_mac.get(mac) or (par_nom.get(nom.lower()) if nom else None) or par_nom.get(ip)
        champs = {"ip": ip, "etat": ALLUME, "derniere_vue": vue}
        if pc is None:
            try:
                pc_id = db.ajouter_pc(nom=nom or ip, mac=mac, decouvert=1, **champs)
            except sqlite3.IntegrityError:
                continue
            pc = {"id": pc_id, "nom": nom or ip, "mac": mac, "decouvert": 1}
            par_mac[mac] = pc
            par_nom[_court(pc["nom"])] = pc
            stats["nouveaux"] += 1
        else:
            if not pc["mac"]:
                champs["mac"] = mac
            sans_nom = re.fullmatch(r"\d+\.\d+\.\d+\.\d+", pc["nom"])
            if pc["decouvert"] and nom and sans_nom and nom.lower() not in par_nom:
                champs["nom"] = nom      # machine decouverte sans nom, qui en a un maintenant
            try:
                db.modifier_pc(pc["id"], **champs)
            except sqlite3.IntegrityError:
                champs.pop("nom", None)
                db.modifier_pc(pc["id"], **champs)
            on_pc(pc["id"], champs)
            stats["connus" if not pc["decouvert"] else "decouverts"] += 1
        vus.add(pc["id"])

    # Machines decouvertes absentes de ce balayage : eteintes (l'ARP est fiable sur le reseau local).
    for p in db.query("SELECT id FROM pcs WHERE decouvert = 1 AND etat != ?", (ETEINT,)):
        if p["id"] not in vus:
            db.modifier_pc(p["id"], etat=ETEINT, utilisateur="")
    limite = (datetime.now() - timedelta(days=JOURS_PURGE)).strftime("%Y-%m-%d %H:%M:%S")
    # (une machine encore vue recemment par WAPT est conservee, meme si elle n'a pas ete vue sur le reseau)
    condition = "decouvert = 1 AND derniere_vue < ? AND wapt_vu < ?"
    stats["purges"] = len(db.query(f"SELECT id FROM pcs WHERE {condition}", (limite, limite)))
    db.execute(f"DELETE FROM pcs WHERE {condition}", (limite, limite))
    return stats
