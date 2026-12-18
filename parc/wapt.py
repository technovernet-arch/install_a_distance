"""Lien avec le serveur WAPT (Community) : inventaire materiel/logiciel et etat des paquets.

API utilisee (lecture seule) :
  POST /api/v3/login                      -> ouverture de session (cookie)
  GET  /api/v1/hosts?columns=...          -> liste des postes
  GET  /api/v1/host_data?uuid=..&field=.. -> paquets / logiciels installes d'un poste
"""

import json
from collections import Counter
import re
import sqlite3
import ssl
import warnings
from datetime import datetime, timedelta, timezone
from pathlib import Path

import requests
from requests.adapters import HTTPAdapter

from .db import JOURS_OBSOLETE, SALLES_A_PART, dernier_signe, est_obsolete, maintenant, normaliser_mac

COLONNES = ("uuid,computer_name,computer_fqdn,mac_addresses,connected_ips,manufacturer,productname,"
            "serialnr,os_name,os_version,host_status,last_seen_on,last_update_status,host_info,"
            "last_logged_on_user")
JOURS_RECENT = 30
RAM_PAR_SYNCHRO = 25   # postes interroges (donnees detaillees) par synchronisation pour trouver la RAM

STATUTS = {"OK": "OK", "TO-UPGRADE": "PAQUETS À METTRE À JOUR", "ERROR": "PAQUETS EN ERREUR", "RUNNING": "EN COURS"}


class ErreurWapt(Exception):
    pass


class _AdaptateurSSL(HTTPAdapter):
    """Adaptateur requests utilisant un contexte SSL fourni (certificat client a cle chiffree)."""

    def __init__(self, contexte):
        self.contexte = contexte
        super().__init__()

    def init_poolmanager(self, *args, **kwargs):
        kwargs["ssl_context"] = self.contexte
        return super().init_poolmanager(*args, **kwargs)

    def proxy_manager_for(self, *args, **kwargs):
        kwargs["ssl_context"] = self.contexte
        return super().proxy_manager_for(*args, **kwargs)


class ClientWapt:
    def __init__(self, url, utilisateur, motdepasse, certificat="", cert_client="", cle_client="", mdp_cle=""):
        self.url = url.rstrip("/")
        self.auth = (utilisateur, motdepasse)
        # Certificat du serveur (celui de l'agent WAPT) ; sinon pas de verification (serveur interne).
        self.verify = certificat if certificat else False
        self.session = requests.Session()
        self.connecte = False
        if cert_client:
            # Certificat client : exige par le serveur quand il repond "Requires ssl auth".
            contexte = ssl.create_default_context(cafile=certificat or None)
            if not certificat:
                contexte.check_hostname = False
                contexte.verify_mode = ssl.CERT_NONE
            for chemin in (cert_client, cle_client):
                if not chemin:
                    continue
                try:
                    open(chemin, "rb").close()
                except PermissionError:
                    raise ErreurWapt(f"accès refusé au certificat client {chemin} : lancez le centre de contrôle "
                                     "en administrateur (le dossier de l'agent WAPT est réservé aux administrateurs)")
                except OSError:
                    raise ErreurWapt(f"fichier du certificat client introuvable : {chemin}")
            try:
                # Mot de passe toujours fourni par une fonction : sans cela, OpenSSL tente de le demander
                # dans une console inexistante ("[Errno 9] Bad file descriptor").
                contexte.load_cert_chain(cert_client, cle_client or None, password=lambda: (mdp_cle or "").encode())
            except (OSError, ssl.SSLError) as e:
                if not mdp_cle:
                    raise ErreurWapt("la clé privée du certificat client est protégée par un mot de passe : "
                                     "saisissez-le dans Paramètres → Mot de passe de la clé") from e
                raise ErreurWapt("certificat client inutilisable : mot de passe de la clé incorrect, "
                                 f"ou clé ne correspondant pas au certificat ({e})") from e
            self.session.mount("https://", _AdaptateurSSL(contexte))

    def _requete(self, methode, chemin, **kw):
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")   # avertissement "certificat non verifie"
            try:
                r = self.session.request(methode, self.url + chemin, verify=self.verify, timeout=60, **kw)
            except requests.exceptions.SSLError as e:
                if "CERTIFICATE_VERIFY_FAILED" in str(e):
                    raise ErreurWapt(
                        "impossible de vérifier l'identité du serveur WAPT : le champ « Certificat du serveur » doit "
                        r"contenir le certificat DU SERVEUR (ex. C:\Program Files (x86)\wapt\ssl\server\<serveur>.crt), "
                        "pas votre certificat personnel – celui-ci va dans « Certificat client »") from e
                raise ErreurWapt(f"connexion sécurisée au serveur impossible : {e}") from e
            except requests.RequestException as e:
                raise ErreurWapt(f"serveur WAPT injoignable : {e}") from e
        if r.status_code == 401 and "ssl auth" in r.text.lower():
            raise ErreurWapt("identifiants acceptés, mais le serveur exige un certificat client "
                             "(Paramètres → Certificat client)")
        if r.status_code == 401:
            raise ErreurWapt("identifiants WAPT refusés")
        if r.status_code == 400 and "ssl certificate" in r.text.lower():
            raise ErreurWapt("le serveur WAPT refuse ce certificat client (il ne le reconnaît pas) : "
                             "utilisez le certificat de l'agent WAPT de ce PC "
                             r"(C:\Program Files (x86)\wapt\private\<identifiant>.crt et .pem, sans mot de passe)")
        try:
            donnees = r.json()
        except ValueError:
            raise ErreurWapt(f"réponse inattendue du serveur (HTTP {r.status_code})")
        if not donnees.get("success", False):
            raise ErreurWapt(donnees.get("msg") or f"erreur serveur (HTTP {r.status_code})")
        return donnees.get("result")

    def connecter(self):
        if not self.connecte:
            self._requete("POST", "/api/v3/login", json={"user": self.auth[0], "password": self.auth[1]})
            self.connecte = True

    def _get(self, chemin, params):
        self.connecter()
        try:
            return self._requete("GET", chemin, params=params)
        except ErreurWapt as e:
            if str(e) != "identifiants WAPT refusés":
                raise
            # session refusee : nouvel essai en authentification basique
            return self._requete("GET", chemin, params=params, auth=self.auth)

    def postes(self):
        try:
            return self._get("/api/v1/hosts", {"columns": COLONNES, "limit": 10000}) or []
        except ErreurWapt:
            return self._get("/api/v1/hosts", {"limit": 10000}) or []   # colonnes par defaut

    def donnees_poste(self, uuid, champ):
        """champ : 'installed_packages' ou 'installed_softwares'."""
        return self._get("/api/v1/host_data", {"uuid": uuid, "field": champ}) or []


# ============================================================================
# Extraction des informations d'un poste WAPT (tolerante aux variations de format)
# ============================================================================

def _liste(v):
    if v is None:
        return []
    if isinstance(v, str):
        return [x for x in re.split(r"[,;\s]+", v) if x]
    return list(v)


def _date_locale(iso):
    if not iso:
        return ""
    try:
        d = datetime.fromisoformat(str(iso).replace("Z", "+00:00"))
        if d.tzinfo is None:
            d = d.replace(tzinfo=timezone.utc)
        return d.astimezone().strftime("%Y-%m-%d %H:%M:%S")
    except ValueError:
        return str(iso)[:19].replace("T", " ")


def _taille(valeur):
    """Memoire totale -> "8 Go". L'unite (octets, Ko ou Mo) est deduite de l'ordre de grandeur."""
    try:
        o = float(valeur)
    except (TypeError, ValueError):
        return ""
    if o <= 0:
        return ""
    if o < 2 ** 20:        # en Mo (jusqu'a 1 To)
        o *= 1024 ** 2
    elif o < 2 ** 30:      # en Ko
        o *= 1024
    if o >= 1024 ** 3 / 2:
        return f"{round(o / 1024 ** 3)} Go"
    return f"{round(o / 1024 ** 2)} Mo"


def _memoire(h, info):
    """Cherche la memoire physique totale aux differents endroits possibles de l'inventaire WAPT."""
    for v in (info.get("physical_memory"), info.get("total_memory"), h.get("physical_memory"),
              h.get("total_memory")):
        if v:
            return v
    for source in (h.get("wmi"), info.get("wmi")):
        cs = (source or {}).get("Win32_ComputerSystem") if isinstance(source, dict) else None
        if isinstance(cs, list):
            cs = cs[0] if cs else None
        if isinstance(cs, dict) and cs.get("TotalPhysicalMemory"):
            return cs["TotalPhysicalMemory"]
    dmi = h.get("dmi") or info.get("dmi")
    if isinstance(dmi, dict):
        barrettes = dmi.get("Memory_Device") or []
        total = 0
        for b in barrettes if isinstance(barrettes, list) else []:
            m = re.match(r"\s*(\d+)\s*(MB|GB)", str(b.get("Size", "")), re.I) if isinstance(b, dict) else None
            if m:
                total += int(m.group(1)) * (1024 if m.group(2).upper() == "GB" else 1)
        if total:
            return total   # en Mo
    return _chercher_cle(h, "totalphysicalmemory")


def _chercher_cle(o, cle, profondeur=0):
    """Premiere valeur non vide d'une cle (insensible a la casse) dans une structure JSON imbriquee."""
    if profondeur > 6:
        return None
    if isinstance(o, dict):
        for k, v in o.items():
            if str(k).lower() == cle and v:
                return v
        o = list(o.values())
    if isinstance(o, list):
        for v in o:
            trouve = _chercher_cle(v, cle, profondeur + 1)
            if trouve:
                return trouve
    return None


def _noms_paquets(v):
    noms = []
    for x in _liste(v):
        if isinstance(x, dict):
            x = x.get("package") or x.get("name") or ""
        elif isinstance(x, (list, tuple)):
            x = x[0] if x else ""
        noms.append(str(x))
    return [n for n in noms if n]


def resumer(h):
    """Poste WAPT brut -> champs pour la base."""
    info = h.get("host_info") or {}
    maj = h.get("last_update_status") or {}
    statut = (h.get("host_status") or "").upper()
    erreurs = _noms_paquets(maj.get("errors"))
    a_jour = _noms_paquets(maj.get("upgrades")) + _noms_paquets(maj.get("pending", {}).get("install")
                                                              if isinstance(maj.get("pending"), dict) else [])
    if erreurs:
        detail = "En erreur : " + ", ".join(erreurs)
    elif a_jour:
        detail = "À mettre à jour : " + ", ".join(dict.fromkeys(a_jour))
    else:
        detail = ""
    os_nom = " ".join(x for x in (h.get("os_name"), h.get("os_version")) if x)
    macs = []
    for m in _liste(h.get("mac_addresses") or info.get("mac")):
        try:
            macs.append(normaliser_mac(str(m)))
        except ValueError:
            pass
    macs.sort(key=lambda m: bool(int(m[1], 16) & 2))   # cartes physiques avant cartes virtuelles
    return {
        "uuid": h.get("uuid", ""),
        # nom court : certains postes remontent leur nom complet (b212-03.tlpu048.etab.local)
        "nom": (h.get("computer_name") or h.get("computer_fqdn") or "").strip().split(".")[0],
        "macs": [m for m in macs if m],
        "ips": [str(i) for i in _liste(h.get("connected_ips")) if re.fullmatch(r"\d+\.\d+\.\d+\.\d+", str(i))],
        "champs": {
            "wapt_uuid": h.get("uuid", ""),
            "wapt_nom": (h.get("computer_name") or h.get("computer_fqdn") or "").strip(),
            # cartes physiques seulement (adresse locale = carte virtuelle : Hyper-V, VPN...)
            "wapt_macs": ",".join(m for m in macs if m and not int(m[1], 16) & 2),
            "fabricant": (h.get("manufacturer") or "").strip(),
            "modele": (h.get("productname") or "").strip(),
            "numero_serie": (h.get("serialnr") or "").strip(),
            "os": os_nom,
            "cpu": (info.get("cpu_name") or "").strip(),
            "ram": _taille(_memoire(h, info)),
            "wapt_statut": statut,
            "wapt_detail": detail,
            "wapt_vu": _date_locale(h.get("last_seen_on")),
        },
        "utilisateur": h.get("last_logged_on_user") or "",
    }


ORIGINE = "Synchronisation WAPT"   # dans l'historique des modifications


def synchroniser(db, client, exemple=None):
    """Recupere tous les postes WAPT et met a jour la base. Retourne des statistiques."""
    bruts = client.postes()
    if exemple and bruts:
        try:   # un poste brut, pour verifier le format reel de l'inventaire
            Path(exemple).write_text(json.dumps(bruts[0], indent=2, ensure_ascii=False, default=str), encoding="utf-8")
        except OSError:
            pass
    postes = [resumer(h) for h in bruts]
    postes = [p for p in postes if p["nom"]]
    postes.sort(key=lambda p: p["champs"]["wapt_vu"])   # le plus recent l'emporte en cas de doublon
    recent = (datetime.now() - timedelta(days=JOURS_RECENT)).strftime("%Y-%m-%d %H:%M:%S")

    connus = db.query("SELECT id, nom, mac, ip, wapt_uuid, decouvert FROM pcs")
    par_uuid = {p["wapt_uuid"]: p for p in connus if p["wapt_uuid"]}
    # MAC partagee par plusieurs PC (erreur de saisie, machine renommee) : inutilisable
    macs = Counter(p["mac"] for p in connus if p["mac"])
    par_mac = {p["mac"]: p for p in connus if p["mac"] and macs[p["mac"]] == 1}
    par_nom = {p["nom"].split(".")[0].lower(): p for p in connus}

    stats = {"postes": len(postes), "associes": 0, "nouveaux": 0, "erreurs": 0, "a_mettre_a_jour": 0}
    vus = set()
    a_ecrire = {}   # en une fois : deux postes WAPT pour un meme PC ne remplissent pas l'historique
    for p in postes:
        # le nom d'abord (unique dans le parc), puis l'uuid (PC renomme), puis la MAC si elle est unique
        pc = (par_nom.get(p["nom"].split(".")[0].lower()) or par_uuid.get(p["uuid"])
              or next((par_mac[m] for m in p["macs"] if m in par_mac), None))
        champs = {k: v for k, v in p["champs"].items() if v or k in ("wapt_statut", "wapt_detail")}
        if pc is None:
            if p["champs"]["wapt_vu"] < recent:
                continue   # poste WAPT ancien (machine reinstallee / sortie du parc) : ignore
            try:
                pc_id = db.ajouter_pc(nom=p["nom"], mac=p["macs"][0] if p["macs"] else "",
                                      ip=p["ips"][0] if p["ips"] else "", decouvert=1, origine=ORIGINE,
                                      derniere_vue=p["champs"]["wapt_vu"], **champs)
            except (sqlite3.IntegrityError, ValueError):
                continue
            pc = {"id": pc_id, "nom": p["nom"], "mac": "", "ip": "", "wapt_uuid": p["uuid"], "decouvert": 1}
            par_nom[p["nom"].lower()] = pc
            stats["nouveaux"] += 1
        else:
            if not pc["mac"] and p["macs"]:
                champs["mac"] = p["macs"][0]
            if not pc["ip"] and p["ips"]:
                champs["ip"] = p["ips"][0]
            a_ecrire.setdefault(pc["id"], {}).update(champs)
            stats["associes"] += 1
        par_uuid[p["uuid"]] = pc
        vus.add(pc["id"])
        stats["erreurs"] += p["champs"]["wapt_statut"] == "ERROR"
        stats["a_mettre_a_jour"] += p["champs"]["wapt_statut"] == "TO-UPGRADE"

    for pc_id, champs in a_ecrire.items():
        db.modifier_pc(pc_id, origine=ORIGINE, **champs)

    # PC qui ne sont (plus) dans WAPT
    for p in db.query("SELECT id FROM pcs WHERE wapt_uuid != ''"):
        if p["id"] not in vus:
            db.modifier_pc(p["id"], wapt_uuid="", wapt_nom="", wapt_macs="", wapt_statut="", wapt_detail="Absent du serveur WAPT")
    # RAM : absente de la liste des postes, presente dans les donnees detaillees (wmi / dmi) de chaque poste.
    # Par lots (RAM_PAR_SYNCHRO postes a chaque synchronisation) pour ne pas charger le serveur.
    stats["ram"] = 0
    for pc in db.query("SELECT id, wapt_uuid FROM pcs WHERE wapt_uuid != '' AND ram = '' LIMIT ?",
                       (RAM_PAR_SYNCHRO,)):
        for champ in ("wmi", "dmi"):
            try:
                donnees = client.donnees_poste(pc["wapt_uuid"], champ)
            except ErreurWapt:
                continue
            if exemple and donnees and not Path(exemple).with_name(f"wapt_exemple_{champ}.json").exists():
                try:
                    Path(exemple).with_name(f"wapt_exemple_{champ}.json").write_text(
                        json.dumps(donnees, indent=2, ensure_ascii=False, default=str), encoding="utf-8")
                except OSError:
                    pass
            ram = _taille(_memoire({champ: donnees}, {}))
            if ram:
                db.modifier_pc(pc["id"], origine=ORIGINE, ram=ram)
                stats["ram"] += 1
                break
    stats["date"] = maintenant()
    return stats


def libelle_statut(statut):
    return STATUTS.get(statut, statut) if statut else "absent du serveur"


def libelle_serveur(pc):
    """Etat du poste sur le serveur WAPT. Sans declaration sur le serveur, distingue le poste ou l'agent
    est pourtant installe (version lue sur le poste) : il faut le redeclarer (register)."""
    if not pc.get("wapt_uuid"):
        version = pc.get("wapt_version") or ""
        if version and version != NON_INSTALLE:
            return "agent installé, non déclaré sur le serveur"
        return "absent du serveur"
    return libelle_statut(pc.get("wapt_statut"))


# ============================================================================
# Agent WAPT distribue par le serveur (/wapt/waptagent.exe) : sert d'installeur et de version de reference
# ============================================================================

NON_INSTALLE = "Non installé"
JOURS_NON_VU = 7   # un poste qui n'a pas remonte au serveur depuis ce delai est signale


def url_agent(params):
    return params["wapt_url"].rstrip("/") + "/wapt/waptagent.exe"


def agent_serveur(params, on_progression=None, annule=lambda: False):
    """Met a jour la copie locale (donnees/waptagent.exe) de l'agent du serveur, retelechargee seulement s'il a
    change. Retourne (chemin, message) ; message non vide = serveur injoignable, copie locale utilisee.
    Leve ErreurWapt si aucun agent n'est disponible, InterruptedError si annule()."""
    from email.utils import parsedate_to_datetime
    from .config import DATA_DIR
    cible = DATA_DIR / "waptagent.exe"
    url = url_agent(params)
    certificat = params["wapt_certificat"]
    verify = certificat if certificat and Path(certificat).is_file() else False
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        try:
            r = requests.head(url, timeout=10, verify=verify)
            r.raise_for_status()
            taille = int(r.headers.get("Content-Length") or 0)
            date = r.headers.get("Last-Modified")
            date = parsedate_to_datetime(date).timestamp() if date else 0
        except (requests.RequestException, ValueError, TypeError) as e:
            if cible.is_file():
                return cible, f"serveur WAPT injoignable ({e}) : copie locale de l'agent utilisée"
            raise ErreurWapt(f"Impossible de récupérer l'agent sur le serveur WAPT :\n{url}\n\n{e}") from e
        if cible.is_file() and cible.stat().st_size == taille and (not date or int(cible.stat().st_mtime) == int(date)):
            return cible, ""   # deja a jour
        partiel = cible.with_suffix(".part")
        try:
            with requests.get(url, stream=True, timeout=30, verify=verify) as r:
                r.raise_for_status()
                total = int(r.headers.get("Content-Length") or 0)
                recu = 0
                with open(partiel, "wb") as f:
                    for bloc in r.iter_content(256 * 1024):
                        f.write(bloc)
                        recu += len(bloc)
                        if on_progression:
                            on_progression(recu, total)
                        if annule():
                            raise InterruptedError
            if total and recu != total:
                raise OSError(f"téléchargement incomplet ({recu} / {total} octets)")
            partiel.replace(cible)
        except (requests.RequestException, OSError) as e:
            partiel.unlink(missing_ok=True)
            raise ErreurWapt(f"Téléchargement impossible :\n{url}\n\n{e}") from e
        except InterruptedError:
            partiel.unlink(missing_ok=True)
            raise
    if date:
        import os
        os.utime(cible, (date, date))   # date du serveur : sert a detecter une nouvelle version
    return cible, ""


def version_agent(chemin):
    """Version d'un waptagent.exe, ex. '2.6.1.17901' (meme format que celle lue sur les postes)."""
    from .actions import _version_fichier
    try:
        return _version_fichier(chemin)
    except OSError:
        return ""


def nom_court(nom):
    return (nom or "").strip().split(".")[0].upper()


def ecarts_nom(pc):
    """Incoherences entre le nom et les MAC du PC dans l'application et ce que dit le reseau (qui fait foi)."""
    ecarts = []
    nom = nom_court(pc.get("nom"))
    reseau = nom_court(pc.get("nom_reseau"))
    # NetBIOS tronque les noms a 15 caracteres
    if reseau and reseau != (nom[:15] if pc.get("nom_reseau_source") == "NetBIOS" else nom):
        source = "d'après le DNS, peut-être ancien" if pc.get("nom_reseau_source") == "DNS" else "la machine répond"
        ecarts.append(f"sur le réseau, ce nom mène à {pc['nom_reseau']} ({source})")
        return ecarts   # nom different : c'est une autre machine, ses MAC different forcement
    # un PC peut avoir plusieurs cartes (LAN, Wi-Fi) : MAC principale + autres MAC
    macs = [m for m in [pc.get("mac") or "", *(pc.get("macs_autres") or "").split(",")] if m]
    if pc.get("mac_reseau") and macs and pc["mac_reseau"] not in macs:
        ecarts.append(f"MAC réelle {pc['mac_reseau']} absente de la fiche ({', '.join(macs)})")
    return ecarts


def ecart_nom_wapt(pc):
    """Nom sous lequel le poste est declare dans WAPT, s'il differe de son nom (que le reseau ne contredit pas) :
    le poste doit se redeclarer sur le serveur WAPT."""
    if not pc.get("wapt_nom") or nom_court(pc["wapt_nom"]) == nom_court(pc.get("nom")):
        return ""
    if any("mène à" in e for e in ecarts_nom(pc)):   # le reseau contredit le nom : traite par le renommage
        return ""
    return pc["wapt_nom"]


def problemes(pc, version_serveur):
    """Liste des problemes d'un PC (WAPT, maintenance) : sert au compteur rouge de la liste des salles."""
    return [texte for _, texte in problemes_types(pc, version_serveur)]


def problemes_types(pc, version_serveur):
    """[(type, texte)] ; type : 'agent', 'paquets', 'absent', 'non_vu', 'hors_service', 'obsolete', 'nom' ou
    'nom_wapt'."""
    if pc.get("salle_id") is None:
        return []   # PC sans salle (imprimantes, anciens postes, machines a ranger) : jamais signales
    if pc.get("salle") in SALLES_A_PART:
        return []   # imprimantes, Apple TV... ; PC obsoletes : pas de problemes
    p = []
    version = pc.get("wapt_version", "")
    if version == NON_INSTALLE:
        p.append(("agent", "WAPT non installé"))
    elif version and version_serveur and version != version_serveur:
        p.append(("agent", f"agent WAPT {version} à mettre à jour ({version_serveur})"))
    if pc.get("wapt_statut") == "ERROR":
        p.append(("paquets", "paquets WAPT en erreur"))
    elif pc.get("wapt_statut") == "TO-UPGRADE":
        p.append(("paquets", "paquets WAPT à mettre à jour"))
    if not pc.get("wapt_uuid") and version != NON_INSTALLE:
        p.append(("absent", "agent WAPT installé mais poste non déclaré sur le serveur WAPT" if version
                  else "absent du serveur WAPT"))
    elif pc.get("wapt_vu") and pc["wapt_vu"] < (datetime.now() - timedelta(days=JOURS_NON_VU)).strftime("%Y-%m-%d %H:%M:%S"):
        p.append(("non_vu", f"pas vu par WAPT depuis plus de {JOURS_NON_VU} jours"))
    if pc.get("maintenance") and pc["maintenance"][1]:
        p.append(("hors_service", "hors service (maintenance)"))
    if est_obsolete(pc):
        signe = dernier_signe(pc)
        vu = max(pc.get("derniere_vue") or "", pc.get("wapt_vu") or "")
        p.append(("obsolete", f"obsolète : pas vu depuis plus de {JOURS_OBSOLETE // 30} mois (dernière fois le "
                              f"{signe[:10]})" if vu else f"obsolète : jamais vu sur le réseau ni par WAPT "
                              f"(fiche du {signe[:10]})"))
    p += [("nom", f"nom : {e}") for e in ecarts_nom(pc)]
    if ecart_nom_wapt(pc):
        p.append(("nom_wapt", f"déclaré dans WAPT sous l'ancien nom {pc['wapt_nom']}"))
    return p
