"""Operations reseau de base : ping, Wake-on-LAN, execution de commandes (PsTools)."""

import ctypes
import re
import socket
import struct
import subprocess
import time
from dataclasses import dataclass

from .config import TOOLS_DIR

NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def espace_libre(hote, lecteur="C"):
    """Octets libres sur le disque du poste (partage administratif C$), ou None si illisible."""
    libre = ctypes.c_ulonglong(0)
    ok = ctypes.windll.kernel32.GetDiskFreeSpaceExW(f"\\\\{hote}\\{lecteur}$\\", ctypes.byref(libre), None, None)
    return libre.value if ok else None


@dataclass
class Resultat:
    code: object          # int, ou None si la commande a ete interrompue
    out: str = ""
    err: str = ""
    annule: bool = False
    expire: bool = False

    @property
    def ok(self):
        return self.code == 0

    def resume(self, longueur=150):
        """Derniere ligne utile de la sortie, pour la colonne 'Detail'."""
        if self.annule:
            return "Annule"
        if self.expire:
            return "Delai depasse"
        for texte in (self.err, self.out):
            lignes = [l.strip() for l in texte.splitlines() if l.strip()]
            if lignes:
                return lignes[-1][:longueur]
        return f"Code retour {self.code}"


def _decode(data):
    return (data or b"").decode("cp850", errors="replace").replace("\r", "")


def kill_tree(pid):
    subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"],
                   capture_output=True, creationflags=NO_WINDOW)


def run_cmd(cmd, cancel=None, timeout=None):
    """Lance cmd, attend sa fin. S'interrompt si cancel (threading.Event) est leve ou si timeout (s)."""
    try:
        proc = subprocess.Popen(cmd, cwd=str(TOOLS_DIR), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                stdin=subprocess.DEVNULL, creationflags=NO_WINDOW)
    except OSError as e:
        return Resultat(None, "", f"Lancement impossible : {e}")
    debut = time.monotonic()
    while True:
        try:
            out, err = proc.communicate(timeout=0.3)
            return Resultat(proc.returncode, _decode(out), _decode(err))
        except subprocess.TimeoutExpired:
            annule = cancel is not None and cancel.is_set()
            expire = timeout is not None and time.monotonic() - debut > timeout
            if annule or expire:
                kill_tree(proc.pid)
                out, err = proc.communicate()
                return Resultat(None, _decode(out), _decode(err), annule=annule, expire=expire)


def ping(hote, timeout_ms=500):
    """Retourne (repond, ip). L'IP est lue dans la sortie de ping meme si l'hote ne repond pas."""
    try:
        r = subprocess.run(["ping", "-n", "1", "-w", str(timeout_ms), "-4", hote], capture_output=True,
                           creationflags=NO_WINDOW, timeout=timeout_ms / 1000 + 5)
    except (subprocess.TimeoutExpired, OSError):
        return False, ""
    sortie = _decode(r.stdout)
    m = re.search(r"\[(\d+\.\d+\.\d+\.\d+)\]", sortie) or re.search(r"(\d+\.\d+\.\d+\.\d+)", sortie)
    return (r.returncode == 0 and "TTL=" in sortie.upper()), (m.group(1) if m else "")


def port_ouvert(hote, port=445, timeout=1.5):
    """True si une connexion TCP aboutit (445 = partage de fichiers, utilise par PsExec)."""
    try:
        with socket.create_connection((hote, port), timeout=timeout):
            return True
    except OSError:
        return False


def mac_de(ip):
    """Adresse MAC de la machine qui a cette IP (requete ARP, meme reseau local), ou None.
    Repond meme si le pare-feu bloque le ping."""
    try:
        dest = struct.unpack("<I", socket.inet_aton(ip))[0]
    except OSError:
        return None
    tampon = ctypes.c_buffer(8)
    longueur = ctypes.c_ulong(6)
    if ctypes.windll.iphlpapi.SendARP(dest, 0, ctypes.byref(tampon), ctypes.byref(longueur)) == 0 \
            and longueur.value == 6:
        return ":".join(f"{b:02X}" for b in tampon.raw[:6])
    return None


def _ip_du_pc(ip, macs, nom=""):
    """Vrai si l'IP repond (ping ou port 445) ET appartient bien au PC : une de ses MAC, et pas d'autre nom
    annonce par NetBIOS (une MAC fausse dans la base, copiee d'un autre PC, viserait sinon cet autre PC).
    Sert quand le DNS donne une ancienne adresse (portable en Wi-Fi qui a change d'IP)."""
    if not (ip and macs) or not (ping(ip, 500)[0] or port_ouvert(ip)) or (mac_de(ip) or "") not in macs:
        return False
    nom_nb = nom_netbios(ip)[0] if nom else ""
    return not nom_nb or nom_nb.upper() == nom.split(".")[0].upper()[:15]


def joignable(hote, essais=1, cancel=None, ip_connue="", macs=()):
    """Retourne (allume, ip, adresse). Un ping peut se perdre ou etre filtre : on teste aussi le port 445,
    et on reessaie `essais` fois avant de conclure que le PC est eteint.
    Si le nom ne repond pas, on essaie l'IP connue (trouvee par l'exploration) quand le DNS en donne
    une autre : `adresse` vaut alors cette IP, a utiliser a la place du nom pour viser le PC."""
    ip = ""
    for n in range(essais):
        repond, ip_ping = ping(hote, 1000 if n else 500)
        ip = ip_ping or ip
        if repond or (ip and port_ouvert(ip)):   # sans IP (nom non resolu), inutile d'essayer le port
            return True, ip, hote
        if ip_connue and ip_connue != ip and _ip_du_pc(ip_connue, macs, hote):
            return True, ip_connue, ip_connue
        if cancel is not None and cancel.wait(1):
            break
    return False, ip, hote


def attendre_etat(hote, allume, delai_s, cancel, intervalle=3, ip_connue="", macs=()):
    """Ping jusqu'a ce que l'hote soit allume/eteint. Retourne True, False (delai) ou None (annule)."""
    fin = time.monotonic() + delai_s
    while time.monotonic() < fin:
        if cancel.is_set():
            return None
        repond = ping(hote)[0] or (ip_connue and _ip_du_pc(ip_connue, macs, hote))
        if bool(repond) == allume:
            return True
        cancel.wait(intervalle)
    return False


def envoyer_wol(mac, broadcast):
    brut = bytes.fromhex(re.sub(r"[^0-9A-Fa-f]", "", mac))
    if len(brut) != 6:
        raise ValueError(f"adresse MAC invalide : {mac!r}")
    paquet = b"\xff" * 6 + brut * 16
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        for port in (7, 9):
            s.sendto(paquet, (broadcast, port))


def masquer_mdp(cmd):
    return re.sub(r'(-p\s+")([^"]*)(")', r"\1********\3", cmd)


def utilisateur_connecte(sortie_psloggedon):
    """Analyse la sortie de 'PsLoggedon -l -x'. Retourne 'DOMAINE\\user' ou ''."""
    s = sortie_psloggedon.lower()
    if any(m in s for m in ("no one is logged on", "no users are logged on", "nobody is logged on")):
        return ""
    # Une ligne par compte ("DOMAINE\user"). Les comptes systeme ("NT SERVICE\...",
    # "NT AUTHORITY\...", "Font Driver Host\...") contiennent un espace : exclus par \S+.
    for ligne in sortie_psloggedon.splitlines():
        ligne = ligne.strip()
        if re.fullmatch(r"[^\s\\]+\\[^\s\\]+", ligne) and not ligne.endswith("$"):
            return ligne
    return ""


def nom_netbios(ip, timeout=1.0, essais=2):
    """Interroge la machine elle-meme (requete NetBIOS NBSTAT, UDP 137, comme 'nbtstat -A').
    Retourne (nom de l'ordinateur, MAC 'AA:BB:..') ou ('', '') si pas de reponse (NetBIOS bloque)."""
    import random
    import struct
    tid = random.randint(0, 0xFFFF)
    nom = b"*" + b"\0" * 15
    encode = bytes(c for o in nom for c in (ord("A") + (o >> 4), ord("A") + (o & 0x0F)))
    requete = struct.pack(">HHHHHH", tid, 0, 1, 0, 0, 0) + b"\x20" + encode + b"\0" + struct.pack(">HH", 0x21, 1)
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.settimeout(timeout)
        for _ in range(essais):
            try:
                s.sendto(requete, (ip, 137))
                while True:
                    data, _adr = s.recvfrom(2048)
                    if len(data) > 57 and struct.unpack(">H", data[:2])[0] == tid:
                        break
            except OSError:   # delai depasse, port ferme
                continue
            try:
                n = data[56]
                noms = [data[57 + 18 * k: 57 + 18 * (k + 1)] for k in range(n)]
                mac_brut = data[57 + 18 * n: 57 + 18 * n + 6]
            except IndexError:
                return "", ""
            nom_pc = ""
            for e in noms:   # nom unique de type <00> = nom de l'ordinateur
                if len(e) == 18 and e[15] == 0 and not (e[16] & 0x80):
                    nom_pc = e[:15].decode("cp850", "replace").strip()
                    break
            mac = ":".join(f"{b:02X}" for b in mac_brut) if len(mac_brut) == 6 and any(mac_brut) else ""
            return nom_pc, mac
    return "", ""


def nom_reseau(ip):
    """Vrai nom du PC qui repond a cette IP. Retourne (nom, mac, source) :
    source 'NetBIOS' (la machine repond elle-meme : fiable) ou 'DNS' (enregistrement inverse, peut etre ancien)."""
    if not ip:
        return "", "", ""
    nom, mac = nom_netbios(ip)
    if nom:
        return nom, mac, "NetBIOS"
    try:
        return socket.gethostbyaddr(ip)[0].split(".")[0], "", "DNS"
    except OSError:
        return "", "", ""
