"""Exploration du reseau : detecte toutes les machines allumees (ARP) et alimente la base.

- Balayage ARP (SendARP) : fonctionne meme si le pare-feu bloque le ping, et donne l'adresse MAC
  (donc le WOL). Limite au reseau local (meme segment), ce qui est le cas des salles.
- Nom : donne par la machine elle-meme (NetBIOS), sinon par Active Directory + DNS direct, sinon par le DNS
  inverse. Ce dernier garde d'anciens noms (adresses reattribuees) : il est ignore s'il est contredit.
- Machine deja connue (meme MAC ou meme nom) : IP / etat / derniere vue mis a jour.
- Carte reseau connue mais nom different : PC renomme. Le nouveau nom, s'il est sur, est propose
  a l'utilisateur ("renommes" dans les statistiques), ou applique directement si le PC n'est pas range.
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
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta

from .db import maintenant
from .reseau import nom_netbios

THREADS_ARP = 128
THREADS_DNS = 64
MAX_ADRESSES = 8192          # garde-fou : pas plus d'un /19 au total
JOURS_PURGE = 30

ALLUME, ETEINT = "ALLUMÉ", "ÉTEINT"
ORIGINE = "Exploration du réseau"      # dans l'historique des modifications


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
    """Retourne [(ip, mac, nom, source)] des machines qui repondent (voir trouver_noms)."""
    ips = [str(h) for r in reseaux for h in r.hosts()]

    def un(ip):
        return None if cancel.is_set() else _sendarp(ip)

    with ThreadPoolExecutor(THREADS_ARP) as pool:
        trouves = [(ip, mac) for ip, mac in zip(ips, pool.map(un, ips)) if mac and not mac_aleatoire(mac)]
    if cancel.is_set():
        return []
    noms = trouver_noms([ip for ip, _ in trouves])
    return [(ip, mac, *nom) for (ip, mac), nom in zip(trouves, noms)]


def mac_aleatoire(mac):
    """MAC 'administree localement' (2e chiffre 2, 6, A ou E) : adresse privee aleatoire de
    telephone/tablette, qui change regulierement. Jamais utilisee par un PC fixe."""
    return bool(int(mac[1], 16) & 2)


def _court(nom):
    return nom.split(".")[0].lower()


def noms_ad():
    """Noms de tous les ordinateurs d'Active Directory ([] si le domaine n'est pas accessible)."""
    script = ("$s=[adsisearcher]'(objectCategory=computer)'; $s.PageSize=500; "
              "[void]$s.PropertiesToLoad.Add('name'); $s.FindAll() | % { $_.Properties['name'][0] }")
    try:
        r = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", script], capture_output=True,
                           timeout=60, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.TimeoutExpired):
        return []
    return [n for n in r.stdout.decode("cp850", "replace").split() if n] if r.returncode == 0 else []


def _ips_dns(nom):
    try:
        return socket.gethostbyname_ex(nom)[2]
    except OSError:
        return []


def trouver_noms(ips):
    """[(nom, source)] pour chaque IP. source : 'NetBIOS', 'Active Directory' ou 'DNS' = nom sur ;
    '' = nom non confirme (tablette, imprimante...) ou inconnu."""
    ad = noms_ad()
    with ThreadPoolExecutor(THREADS_DNS) as pool:
        netbios = list(pool.map(lambda ip: nom_netbios(ip)[0], ips))
        inverses = list(pool.map(_nom_dns, ips))
        a_resoudre = list({n.lower(): n for n in ad + [n for n in inverses if n]}.values())
        directs = dict(zip((n.lower() for n in a_resoudre), pool.map(_ips_dns, a_resoudre)))
    ad_par_ip, ad_par_netbios = defaultdict(list), defaultdict(list)
    for nom in ad:
        ad_par_netbios[nom[:15].lower()].append(nom)      # NetBIOS : 15 caracteres maximum
        for ip in directs[nom.lower()]:
            ad_par_ip[ip].append(nom)
    connus_ad = {n.lower() for n in ad}

    def choisir(ip, nb, inverse):
        if nb:
            complets = [n for n in [inverse, *ad_par_ip[ip]] if n[:15].lower() == nb.lower()] \
                or ad_par_netbios[nb.lower()]
            return (complets[0] if complets else nb), "NetBIOS"
        if len(ad_par_ip[ip]) == 1:
            return ad_par_ip[ip][0], "Active Directory"
        if inverse and ip in directs[inverse.lower()]:
            return inverse, "DNS"
        if inverse and (directs[inverse.lower()] or inverse.lower() in connus_ad):
            return "", ""        # ce nom est celui d'une autre machine : enregistrement inverse perime
        return inverse, ""

    return [choisir(*t) for t in zip(ips, netbios, inverses)]


def _renomme(pc, nom, source):
    """True si la machine de ce PC (meme carte reseau) porte maintenant, de facon sure, un autre nom."""
    return bool(source) and _court(nom)[:15] != _court(pc["nom"])[:15]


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
    # PC du parc renommes : proposes a l'utilisateur (menu Parc)
    stats["renommes"] = [{"pc": par_mac[mac], "nom": nom, "source": source, "ip": ip, "mac": mac}
                         for ip, mac, nom, source in machines
                         if mac in par_mac and not par_mac[mac]["decouvert"] and _renomme(par_mac[mac], nom, source)]
    ids_renommes = {r["pc"]["id"] for r in stats["renommes"]}

    for ip, mac, nom, source in machines:
        pc = par_mac.get(mac)
        if pc is None:
            pc = (par_nom.get(nom.lower()) if nom else None) or par_nom.get(ip)
            if pc and pc["id"] in ids_renommes:
                # Ce nom est encore celui d'un PC renomme depuis : c'est une autre machine. Ajoutee sous son IP,
                # elle prendra son vrai nom a l'exploration qui suivra la mise a jour du PC renomme.
                pc, nom = par_nom.get(ip), ""
        champs = {"ip": ip, "etat": ALLUME, "derniere_vue": vue}
        if pc is None:
            try:
                pc_id = db.ajouter_pc(nom=nom or ip, mac=mac, decouvert=1, origine=ORIGINE, **champs)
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
            if pc["decouvert"] and nom and nom.lower() not in par_nom \
                    and (sans_nom or (pc["mac"] == mac and _renomme(pc, nom, source))):
                champs["nom"] = nom      # machine non rangee sans nom, ou renommee
            try:
                db.modifier_pc(pc["id"], origine=ORIGINE, **champs)
            except sqlite3.IntegrityError:
                champs.pop("nom", None)
                db.modifier_pc(pc["id"], origine=ORIGINE, **champs)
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
    a_purger = db.query(f"SELECT id FROM pcs WHERE {condition}", (limite, limite))
    for p in a_purger:
        db.supprimer_pc(p["id"], origine=f"Absent depuis {JOURS_PURGE} jours")
    stats["purges"] = len(a_purger)
    return stats
