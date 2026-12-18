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
- Machines « Sans salle » ou de l'exploration non vues depuis 4 mois ou jamais vues : rangees dans « Obsolete » ;
  revues : remises d'ou elles venaient.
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

from .db import SALLE_NON_PC, SALLE_OBSOLETE, SALLE_WAPT, est_obsolete, maintenant
from .reseau import mac_de, nom_netbios

THREADS_ARP = 128
THREADS_DNS = 64
MAX_ADRESSES = 8192          # garde-fou : pas plus d'un /19 au total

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


_sendarp = mac_de   # requete ARP (definie dans reseau.py)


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
    # Ports ouverts des machines vues (sauf PC equipes de WAPT) : imprimante, Apple TV, PC Windows ?
    deja_pc = {p["mac"] for p in db.query("SELECT mac FROM pcs WHERE wapt_uuid != '' OR wapt_version != '' "
                                          "OR os != ''") if p["mac"]}
    ports_par_mac = sonder([(ip, mac) for ip, mac, _, _ in machines if mac not in deja_pc], cancel)
    par_mac = {p["mac"]: p for p in connus if p["mac"]}
    par_nom = {_court(p["nom"]): p for p in connus}
    stats = {"trouves": len(machines), "nouveaux": 0, "connus": 0, "decouverts": 0,
             "plages": ", ".join(map(str, reseaux))}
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
    stats["obsoletes"], stats["revenus"] = ranger_obsoletes(db)
    stats["non_pc"] = ranger_non_pc(db, ports_par_mac)
    stats["ranges_wapt"] = ranger_postes_wapt(db)
    return stats


# ----------------------------------------------------------------------------
# Appareils qui ne sont pas des PC (imprimantes, Apple TV, tablettes, telephones)
# ----------------------------------------------------------------------------

PORTS_WINDOWS = {445, 135, 3389}           # partage de fichiers, RPC, bureau a distance
PORTS_IMPRIMANTE = {9100, 515, 631}        # impression directe, LPD, IPP
PORT_AIRPLAY, PORT_IOS = 7000, 62078       # Apple TV (AirPlay) ; iPad / iPhone (service iOS)
PORTS_SONDES = sorted(PORTS_WINDOWS | PORTS_IMPRIMANTE | {PORT_AIRPLAY, PORT_IOS})
THREADS_PORTS = 128

NOMS_NON_PC = [
    ("Apple TV", re.compile(r"apple.?tv", re.I)),
    ("Tablette / téléphone", re.compile(r"^ipad|iphone|redmi|galaxy|android|xiaomi|huawei|oneplus", re.I)),
    ("Imprimante", re.compile(r"^brn|^npi[0-9a-f]{6}$|^mfp\d|^mfc|^km[0-9a-f]{6}$|canon|brother|-bro-|hl-l\d|"
                              r"epson|xerox|lexmark|ricoh|kyocera|imprim|copieur|printer", re.I)),
]


def _port_ouvert(ip, port, delai=0.7):
    try:
        with socket.create_connection((ip, port), timeout=delai):
            return True
    except OSError:
        return False


def sonder(machines, cancel):
    """{mac: ports ouverts} pour [(ip, mac)] (machines qui viennent de repondre a l'ARP)."""
    paires = [(ip, mac, port) for ip, mac in machines for port in PORTS_SONDES]

    def un(paire):
        return False if cancel.is_set() else _port_ouvert(paire[0], paire[2])

    resultat = {mac: set() for _, mac in machines}
    with ThreadPoolExecutor(THREADS_PORTS) as pool:
        for (_, mac, port), ouvert in zip(paires, pool.map(un, paires)):
            if ouvert:
                resultat[mac].add(port)
    return resultat


def type_appareil(pc, ports=None):
    """'Imprimante', 'Apple TV', 'Tablette / téléphone' ou None (PC, ou type inconnu).
    Les ports ouverts (sondes a l'exploration) priment ; sinon le nom de la machine."""
    if pc.get("wapt_uuid") or pc.get("wapt_version") or pc.get("os"):
        return None                      # WAPT ou Windows lu sur le poste : c'est un PC
    if ports:
        windows = ports & PORTS_WINDOWS
        if 9100 in ports or (ports & PORTS_IMPRIMANTE and not windows):
            return "Imprimante"          # (les copieurs ouvrent aussi 445 pour le scan vers dossier)
        if windows:
            return None
        if PORT_AIRPLAY in ports:
            return "Apple TV"
        if PORT_IOS in ports:
            return "Tablette / téléphone"
    for nom in (pc.get("nom") or "", pc.get("nom_reseau") or ""):
        for genre, motif in NOMS_NON_PC:
            if motif.search(nom.split(".")[0]):
                return genre
    return None


def ranger_non_pc(db, ports_par_mac=None):
    """Appareils non-PC sans salle (ou dans la salle des postes WAPT) : ranges dans la salle SALLE_NON_PC,
    creee au besoin. Un appareil range a la main dans une vraie salle n'est pas deplace.
    Retourne {type: nombre}."""
    ports_par_mac = ports_par_mac or {}
    candidats = db.query("SELECT p.* FROM pcs p LEFT JOIN salles s ON s.id = p.salle_id "
                         "WHERE p.salle_id IS NULL OR s.nom = ?", (SALLE_WAPT,))
    a_ranger = [(p, genre) for p in candidats if (genre := type_appareil(p, ports_par_mac.get(p["mac"])))]
    if not a_ranger:
        return {}
    salle = next((s for s in db.salles() if s["nom"].strip().lower() == SALLE_NON_PC.lower()), None)
    salle_id = salle["id"] if salle else db.ajouter_salle(
        SALLE_NON_PC, notes="Créée par l'exploration du réseau : imprimantes, Apple TV, tablettes et téléphones. "
                            "Ces appareils ne sont pas comptés dans « Tous les PC » ni dans les problèmes.",
        origine=ORIGINE)
    compte = {}
    for p, genre in a_ranger:
        champs = {"salle_id": salle_id}
        if not p["modele"]:
            champs["modele"] = genre
        db.modifier_pc(p["id"], origine=ORIGINE, **champs)
        compte[genre] = compte.get(genre, 0) + 1
    return compte


def ranger_obsoletes(db, origine=ORIGINE):
    """PC « Sans salle » et machines de l'exploration non vus depuis 4 mois, ou jamais vus -> salle SALLE_OBSOLETE (creee au
    besoin). A l'inverse, un PC de cette salle revu -> « Sans salle » (ou l'exploration, d'ou il venait).
    Les PC des autres salles restent dans leur salle (signales comme problemes). Retourne (ranges, revenus)."""
    pcs = db.query("SELECT p.*, COALESCE(s.nom, '') AS salle FROM pcs p LEFT JOIN salles s ON s.id = p.salle_id "
                   "WHERE p.salle_id IS NULL OR s.nom = ?", (SALLE_OBSOLETE,))
    revenus = [p for p in pcs if p["salle"] == SALLE_OBSOLETE and not est_obsolete(p)]
    for p in revenus:
        db.modifier_pc(p["id"], salle_id=None, origine=f"{origine} (revu sur le réseau)")
    a_ranger = [p for p in pcs if not p["salle"] and est_obsolete(p)]
    if a_ranger:
        salle = next((s for s in db.salles() if s["nom"].strip().lower() == SALLE_OBSOLETE.lower()), None)
        salle_id = salle["id"] if salle else db.ajouter_salle(
            SALLE_OBSOLETE, notes="Créée par l'exploration du réseau : PC sans salle non vus depuis 4 mois ou jamais vus. "
                                  "Un PC revu sur le réseau retourne automatiquement d'où il venait.",
            origine=origine)
        for p in a_ranger:   # decouvert conserve : une machine de l'exploration y retournera si elle est revue
            db.modifier_pc(p["id"], salle_id=salle_id, decouvert=p["decouvert"], origine=origine)
    return len(a_ranger), len(revenus)


def sortir_sans_wapt(db, origine=ORIGINE):
    """Postes de la salle SALLE_WAPT qui n'ont pas (ou plus) WAPT : agent non installe, ou ni declare sur le
    serveur WAPT ni agent lu sur le poste. Passes en « Sans salle ». Retourne leurs noms."""
    from .wapt import NON_INSTALLE
    postes = db.query("SELECT p.id, p.nom FROM pcs p JOIN salles s ON s.id = p.salle_id WHERE s.nom = ? "
                      "AND (p.wapt_version = ? OR (p.wapt_uuid = '' AND p.wapt_version = ''))",
                      (SALLE_WAPT, NON_INSTALLE))
    for p in postes:
        db.modifier_pc(p["id"], salle_id=None, origine=origine)
    return [p["nom"] for p in postes]


def ranger_postes_wapt(db):
    """Postes qui ont WAPT (declares sur le serveur WAPT ou agent lu sur le poste) mais aucune salle :
    ranges dans la salle SALLE_WAPT, creee au besoin. Retourne le nombre de postes ranges.
    A l'inverse, les postes de cette salle qui n'ont plus WAPT repassent en « Sans salle »."""
    from .wapt import NON_INSTALLE
    sortir_sans_wapt(db)
    postes = db.query("SELECT id FROM pcs WHERE salle_id IS NULL AND (wapt_uuid != '' OR wapt_version != '') "
                      "AND wapt_version != ?", (NON_INSTALLE,))
    if not postes:
        return 0
    salle = next((s for s in db.salles() if s["nom"].strip().lower() == SALLE_WAPT.lower()), None)
    salle_id = salle["id"] if salle else db.ajouter_salle(
        SALLE_WAPT, notes="Créée par l'exploration du réseau : postes équipés de WAPT qui n'étaient dans aucune "
                          "salle. Déplacez-les dans leur vraie salle.", origine=ORIGINE)
    for p in postes:
        db.modifier_pc(p["id"], salle_id=salle_id, origine=ORIGINE)
    return len(postes)
