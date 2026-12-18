"""Actions executables sur une selection de PC, en parallele.

Chaque action est une fonction (pc, ctx) -> (statut, detail), executee dans un thread
par PC. Ce module ne depend pas de Qt : l'interface fournit des callbacks.
"""

import os
import re
import threading
import time
from collections import Counter
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from typing import Callable, Optional

from . import reseau
from .config import PSEXEC, PSLOGGEDON, PSSHUTDOWN, WAPT_GET, WAPT_UNINSTALL
from .db import SALLE_WAPT, maintenant
from . import wapt
from .wapt import NON_INSTALLE

OK, ERREUR, ANNULE, IGNORE, EN_COURS = "OK", "ERREUR", "ANNULÉ", "IGNORÉ", "EN COURS"
ERREUR_TYPE_SESSION = 1385   # "l'utilisateur ne beneficie pas du type d'ouverture de session demande"
DISQUE_PLEIN = 200 * 2**20     # moins de 200 Mo libres sur C: : PsExec echoue
ALLUME, ETEINT = "ALLUMÉ", "ÉTEINT"


@dataclass
class Action:
    id: str
    libelle: str
    fonction: Callable
    confirmation: Optional[str] = None   # message de confirmation (actions sensibles)
    parametre: Optional[str] = None      # libelle d'un texte a saisir avant lancement
    psexec: bool = False                 # necessite le mot de passe
    historiser: bool = True              # enregistrer le resultat dans l'historique
    afficher_tache: bool = True          # afficher l'avancement dans la colonne 'Tache'


class Contexte:
    """Ce dont une action a besoin pendant son execution."""

    def __init__(self, db, params, motdepasse, valeur, on_log, on_pc):
        self.db = db
        self.params = params
        self.motdepasse = motdepasse
        self.valeur = valeur          # texte saisi (message, paquet, commande...)
        self.cancel = threading.Event()
        self._on_log = on_log
        self._on_pc = on_pc

    @property
    def delai(self):
        return int(self.params.get("delai_attente", 180))

    def log(self, pc, texte):
        self._on_log(f"[{pc['nom']}] {texte}")

    def tache(self, pc, statut, detail=""):
        """Affiche l'avancement dans la colonne 'Tache' (non enregistre)."""
        self._on_pc(pc["id"], {"tache": f"{statut} – {detail}" if detail else statut, "statut": statut})

    def maj(self, pc, origine="Lecture sur le poste", **champs):
        """Met a jour des champs du PC en base et a l'ecran."""
        self.db.modifier_pc(pc["id"], origine=origine, **champs)
        self._on_pc(pc["id"], champs)

    def creds(self):
        return f'-u "{self.params["utilisateur"]}" -p "{self.motdepasse}"'

    def lancer(self, pc, cmd, timeout=None):
        self.log(pc, f"Commande : {reseau.masquer_mdp(cmd)}")
        r = reseau.run_cmd(cmd, self.cancel, timeout)
        sortie = "\n".join(t.strip() for t in (r.out, r.err) if t.strip())
        self.log(pc, f"Code retour = {r.code}" + (f"\n{sortie}" if sortie else ""))
        return r

    def psexec(self, pc, commande_distante, options="-h"):
        cmd = (f'"{PSEXEC}" -accepteula -nobanner {options} -n 20 \\\\{_adresse(pc)} '
               f'{self.creds()} {commande_distante}')
        r = self.lancer(pc, cmd)
        if r.code == ERREUR_TYPE_SESSION and "-h" in options.split() and not self.cancel.is_set():
            # Le poste interdit l'ouverture de session de ce compte (strategie de groupe, ex. salle S002) :
            # le compte systeme (-s) n'ouvre pas de session et dispose des droits administrateur.
            self.log(pc, "Ouverture de session refusée par le poste (erreur 1385) : "
                         "nouvel essai avec le compte système")
            options = " ".join("-s" if o == "-h" else o for o in options.split())
            r = self.lancer(pc, f'"{PSEXEC}" -accepteula -nobanner {options} -n 20 \\\\{_adresse(pc)} '
                                f'{self.creds()} {commande_distante}')
        if not r.ok and "PSEXESVC" in r.out + r.err and not self.cancel.is_set():
            # Service PsExec copie vide (0 octet) sur le poste -> "%1 n'est pas une application Win32 valide"
            libre = reseau.espace_libre(_adresse(pc))
            if libre is not None and libre < DISQUE_PLEIN:
                message = (f"Disque C: du poste plein ({libre // 2**20} Mo libres) : PsExec ne peut pas "
                           "copier son service. Libérer de la place sur le poste.")
                self.log(pc, message)
                r.err = (r.err + "\n" + message).strip()
        return r


# ============================================================================
# Fonctions utilitaires
# ============================================================================

def _macs(pc):
    return {m.strip().upper() for m in ",".join((pc.get("mac") or "", pc.get("macs_autres") or "")).split(",")
            if m.strip()}


def _adresse(pc):
    """Nom a viser pour les commandes (PsExec, C$...) : l'IP si le DNS donne une ancienne adresse."""
    return pc.get("adresse") or pc["nom"]


def _ping_maj(pc, ctx, essais=1):
    allume, ip, adresse = reseau.joignable(pc["nom"], essais, ctx.cancel,
                                ip_connue=pc.get("ip") or "", macs=_macs(pc))
    pc["adresse"] = adresse if adresse != pc["nom"] else ""
    if adresse != pc["nom"]:
        ctx.log(pc, f"Le DNS donne une ancienne adresse : le PC est visé par son IP {adresse}")
    champs = {"etat": ALLUME if allume else ETEINT}
    if allume:
        champs["derniere_vue"] = maintenant()
        if ip:   # PC eteint : on garde l'IP connue (celle du DNS peut etre perimee)
            champs["ip"] = ip
            pc["ip"] = ip   # IP du moment, pour la verification du nom
    else:
        champs["utilisateur"] = ""
    ctx.maj(pc, **champs)
    return allume


def _session(pc, ctx):
    """Retourne (verification_ok, utilisateur)."""
    r = ctx.lancer(pc, f'"{PSLOGGEDON}" -accepteula -nobanner -l -x \\\\{_adresse(pc)}', timeout=60)
    if r.annule:
        return False, ""
    texte = r.out + "\n" + r.err
    if r.code != 0 and "logged on" not in texte.lower():
        return False, r.resume()
    utilisateur = reseau.utilisateur_connecte(texte)
    ctx.maj(pc, utilisateur=utilisateur)
    return True, utilisateur


def _resultat(r, message_ok):
    if r.annule:
        return ANNULE, "Interrompu"
    return (OK, message_ok) if r.ok else (ERREUR, r.resume())


def _psexec_si_allume(fonction):
    """Decorateur : verifie que le PC repond avant de lancer PsExec (evite 20 s d'attente)."""
    def wrapper(pc, ctx):
        ctx.tache(pc, EN_COURS, "Vérification que le PC est allumé")
        if not _ping_maj(pc, ctx, essais=3):
            return ERREUR, "PC éteint ou injoignable (ni ping ni port 445 après 3 essais)"
        if not _verifier_nom(pc, ctx):   # DNS ancien : la commande partirait sur une autre machine
            return ERREUR, (f"une autre machine ({pc.get('nom_reseau') or '?'}) répond à ce nom : rien n'a été "
                            "lancé (DNS ancien ou fiche à corriger)")
        ctx.tache(pc, EN_COURS, "Commande envoyée")
        return fonction(pc, ctx)
    return wrapper


# ============================================================================
# Actions
# ============================================================================

def _verifier_nom(pc, ctx):
    """Vrai nom de la machine qui repond a l'IP du PC, compare au nom dans le parc.
    Retourne False si une autre machine repond (confirme par NetBIOS)."""
    nom, mac, source = reseau.nom_reseau(pc.get("ip") or "")
    if not nom:
        return True
    ctx.maj(pc, nom_reseau=nom, nom_reseau_source=source, mac_reseau=mac, nom_verifie=maintenant())
    pc.update(nom_reseau=nom, nom_reseau_source=source, mac_reseau=mac)
    return not (source == "NetBIOS" and wapt.nom_court(nom) != wapt.nom_court(pc["nom"])[:15])


def actualiser(pc, ctx):
    """Etat (allume / eteint), vrai nom sur le reseau et, si allume, version de l'agent WAPT lue sur le poste."""
    allume = _ping_maj(pc, ctx)
    if allume and not ctx.cancel.is_set():
        if not _verifier_nom(pc, ctx):
            return ERREUR, "Une autre machine répond à ce nom : vérifier le nom (fiche du PC / DNS)"
        _lire_wapt(pc, ctx, journal=False)
    return OK, ALLUME if allume else ETEINT


def verifier_session(pc, ctx):
    if not _ping_maj(pc, ctx):
        return OK, "Éteint"
    ok, info = _session(pc, ctx)
    if not ok:
        return ERREUR, f"Vérification impossible : {info}"
    return OK, f"Session : {info}" if info else "Aucune session"


def allumer(pc, ctx):
    if not pc["mac"]:
        return ERREUR, "Adresse MAC inconnue"
    if _ping_maj(pc, ctx):
        return OK, "Déjà allumé"
    broadcast = pc.get("salle_broadcast") or ctx.params["broadcast"]
    macs = [pc["mac"]] + [m for m in (pc.get("macs_autres") or "").split(",") if m and m != pc["mac"]]
    for mac in macs:   # toutes les cartes du PC (LAN et Wi-Fi) : celle qui est branchee le reveille
        reseau.envoyer_wol(mac, broadcast)
    ctx.log(pc, f"Magic packet envoyé à {', '.join(macs)} via {broadcast}")
    ctx.tache(pc, EN_COURS, "Attente démarrage")
    etat = reseau.attendre_etat(pc["nom"], True, ctx.delai, ctx.cancel,
                                ip_connue=pc.get("ip") or "", macs=_macs(pc))
    if etat is None:
        return ANNULE, "Interrompu"
    _ping_maj(pc, ctx)
    return (OK, "Allumé") if etat else (ERREUR, f"Pas de réponse après {ctx.delai} s")


def _arreter(pc, ctx, redemarrer, forcer):
    if not _ping_maj(pc, ctx):
        return OK, "Déjà éteint"
    if not forcer:
        ctx.tache(pc, EN_COURS, "Vérification session")
        ok, info = _session(pc, ctx)
        if not ok:
            return ERREUR, f"Vérification session impossible : {info}"
        if info:
            return IGNORE, f"Session active : {info}"
    option = "-r" if redemarrer else "-s"
    ctx.tache(pc, EN_COURS, "Redémarrage" if redemarrer else "Extinction")
    r = ctx.lancer(pc, f'"{PSSHUTDOWN}" -accepteula -nobanner \\\\{_adresse(pc)} {ctx.creds()} {option} -f -t 0',
                   timeout=90)
    if not r.ok:
        return _resultat(r, "")
    if redemarrer:
        return OK, "Redémarrage lancé"
    ctx.tache(pc, EN_COURS, "Attente extinction")
    etat = reseau.attendre_etat(pc["nom"], False, ctx.delai, ctx.cancel,
                                ip_connue=pc.get("ip") or "", macs=_macs(pc))
    if etat is None:
        return ANNULE, "Interrompu"
    _ping_maj(pc, ctx)
    return (OK, "Éteint") if etat else (ERREUR, "Toujours joignable")


def eteindre(pc, ctx):
    return _arreter(pc, ctx, redemarrer=False, forcer=False)


def eteindre_force(pc, ctx):
    return _arreter(pc, ctx, redemarrer=False, forcer=True)


def redemarrer(pc, ctx):
    return _arreter(pc, ctx, redemarrer=True, forcer=False)


@_psexec_si_allume
def message(pc, ctx):
    texte = ctx.valeur.replace('"', "'")
    return _resultat(ctx.psexec(pc, f'msg * /TIME:300 "{texte}"'), "Message envoyé")


DEMARRAGE_MAX = 300    # s : un PC rallume doit ouvrir le partage de fichiers (port 445) dans ce delai
MARGE_DEMARRAGE = 45   # s : services Windows (gestionnaire de services, ADMIN$) prets apres le port 445


def _attendre_windows(pc, ctx):
    """Apres un allumage : attend que le poste accepte PsExec (port 445 ouvert, puis une marge)."""
    ctx.tache(pc, EN_COURS, "Attente du démarrage de Windows")
    fin = time.monotonic() + DEMARRAGE_MAX
    while time.monotonic() < fin:
        if reseau.port_ouvert(_adresse(pc)):
            return not ctx.cancel.wait(MARGE_DEMARRAGE)
        if ctx.cancel.wait(5):
            return False
    return False


def _allumer_le_temps_de(fonction):
    """Decorateur : PC eteint au lancement -> allume, action, puis eteint (sauf si un utilisateur s'est connecte
    entre-temps ou si la tache est annulee). PC deja allume -> action, et il reste allume."""
    def wrapper(pc, ctx):
        ctx.tache(pc, EN_COURS, "Vérification que le PC est allumé")
        if _ping_maj(pc, ctx, essais=3):
            return fonction(pc, ctx)
        statut, detail = allumer(pc, ctx)
        if statut != OK:
            return statut, f"PC éteint, allumage impossible : {detail}"
        if not _attendre_windows(pc, ctx):
            statut, detail = (ANNULE, "Interrompu") if ctx.cancel.is_set() else \
                (ERREUR, f"allumé, mais Windows ne répond pas après {DEMARRAGE_MAX} s")
        else:
            statut, detail = fonction(pc, ctx)
        if ctx.cancel.is_set():
            return statut, detail + " – PC laissé allumé (tâche annulée)"
        ctx.log(pc, "PC éteint au lancement de l'action : extinction")
        s2, d2 = _arreter(pc, ctx, redemarrer=False, forcer=False)
        return statut, detail + (" – PC rallumé puis éteint" if s2 == OK else f" – PC rallumé, non éteint : {d2}")
    wrapper.__name__ = fonction.__name__
    return wrapper


@_allumer_le_temps_de
@_psexec_si_allume
def wapt_installer(pc, ctx):
    # -c : PsExec copie l'installeur (local ou sur un partage) sur le poste avant de le lancer
    commande = f'"{ctx.params["installeur_wapt"]}" {ctx.params["options_installeur_wapt"]}'.strip()
    return _resultat(ctx.psexec(pc, commande, "-i -c -f -h"), "WAPT installé")


@_psexec_si_allume
def wapt_configurer(pc, ctx):
    url = ctx.params["url_config_wapt"]
    return _resultat(ctx.psexec(pc, f'{WAPT_GET} reset-config-from-url "{url}"', "-i -h"), "WAPT configuré")


@_psexec_si_allume
def wapt_mettre_a_jour(pc, ctx):
    r = ctx.psexec(pc, f"{WAPT_GET} update")
    if not r.ok:
        return _resultat(r, "")
    ctx.tache(pc, EN_COURS, "wapt-get upgrade")
    return _resultat(ctx.psexec(pc, f"{WAPT_GET} upgrade"), "Mises à jour WAPT appliquées")


@_psexec_si_allume
def wapt_installer_paquet(pc, ctx):
    paquet = ctx.valeur.strip()
    return _resultat(ctx.psexec(pc, f"{WAPT_GET} install {paquet}"), f"Paquet {paquet} installé")


@_allumer_le_temps_de
@_psexec_si_allume
def wapt_desinstaller(pc, ctx):
    statut, detail = _resultat(ctx.psexec(pc, f"{WAPT_UNINSTALL} /VERYSILENT /purge_wapt_dir=1"), "WAPT désinstallé")
    if statut == OK:
        champs = {"wapt_version": NON_INSTALLE, "wapt_verifie": maintenant()}
        if pc.get("salle") == SALLE_WAPT:   # plus de WAPT : n'a plus sa place dans cette salle
            champs["salle_id"] = None
            detail += " – passé en « Sans salle »"
        ctx.maj(pc, origine="Désinstallation de WAPT", **champs)
    return statut, detail


@_psexec_si_allume
def gpupdate(pc, ctx):
    return _resultat(ctx.psexec(pc, "gpupdate /force"), "Stratégies mises à jour")


@_psexec_si_allume
def commande(pc, ctx):
    return _resultat(ctx.psexec(pc, ctx.valeur), "Commande exécutée")


# ============================================================================
# Verification de l'agent WAPT directement sur le poste (partage administratif C$)
# ============================================================================

DOSSIERS_WAPT = (r"Program Files (x86)\wapt", r"Program Files\wapt")


def _version_fichier(chemin):
    """Version (ressource VERSIONINFO) d'un .exe, ou ''."""
    import ctypes
    from ctypes import wintypes

    class VS_FIXEDFILEINFO(ctypes.Structure):
        _fields_ = [(n, wintypes.DWORD) for n in (
            "signature", "struc", "ms", "ls", "prod_ms", "prod_ls", "masque", "flags", "os", "type", "sous_type",
            "date_ms", "date_ls")]

    ver = ctypes.WinDLL("version")
    ver.GetFileVersionInfoSizeW.argtypes = [wintypes.LPCWSTR, ctypes.POINTER(wintypes.DWORD)]
    ver.GetFileVersionInfoW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p]
    ver.VerQueryValueW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR, ctypes.POINTER(ctypes.c_void_p),
                                   ctypes.POINTER(wintypes.UINT)]
    taille = ver.GetFileVersionInfoSizeW(str(chemin), None)
    if not taille:
        return ""
    tampon = ctypes.create_string_buffer(taille)
    ptr, longueur = ctypes.c_void_p(), wintypes.UINT()
    if not ver.GetFileVersionInfoW(str(chemin), 0, taille, tampon) or \
            not ver.VerQueryValueW(tampon, "\\", ctypes.byref(ptr), ctypes.byref(longueur)) or not longueur.value:
        return ""
    info = ctypes.cast(ptr, ctypes.POINTER(VS_FIXEDFILEINFO)).contents
    v = (info.ms >> 16, info.ms & 0xFFFF, info.ls >> 16, info.ls & 0xFFFF)
    return ".".join(map(str, v)) if any(v) else ""


def _version_wapt(dossier):
    """Version de l'agent WAPT installe dans `dossier` (Path UNC), ou '' si introuvable."""
    try:   # fichier texte livre avec l'agent, ex. "2.6.1.17567-0f2b..."
        texte = (dossier / "version-full").read_text(encoding="utf-8", errors="replace").strip()
        if texte:
            return texte.split()[0].split("-")[0]
    except OSError:
        pass
    try:   # sources Python de l'agent : __version__ = "2.6.1"
        m = re.search(r"""__version__\s*=\s*['"]([^'"]+)""",
                      (dossier / "waptutils.py").read_text(encoding="utf-8", errors="replace"))
        if m:
            return m.group(1)
    except OSError:
        pass
    try:
        return _version_fichier(dossier / "wapt-get.exe")
    except OSError:
        return ""


def _ouvrir_c(pc, ctx, journal=True):
    """Acces a \\\\PC\\C$. Retourne (racine, connexion_ouverte) ; leve OSError si inaccessible.
    Essaie d'abord avec le compte Windows courant, puis avec les identifiants de l'application (net use)."""
    racine = rf"\\{_adresse(pc)}\C$"
    try:
        os.listdir(racine)
        return racine, False
    except OSError as e:
        erreur = e
    if not ctx.motdepasse:   # jamais de net use avec un mot de passe vide (risque de verrouillage du compte)
        raise erreur
    utilisateur = ctx.params["utilisateur"]
    if journal:
        ctx.log(pc, f"Accès direct refusé ({erreur.strerror or erreur}) : net use {racine} /user:{utilisateur}")
    r = reseau.run_cmd(f'net use {racine} "{ctx.motdepasse}" /user:"{utilisateur}"', ctx.cancel, 60)
    if not r.ok:
        raise OSError(f"Partage C$ inaccessible : {r.resume()}")
    os.listdir(racine)
    return racine, True


@_psexec_si_allume
def wapt_verifier(pc, ctx):
    return _lire_wapt(pc, ctx)


def _lire_wapt(pc, ctx, journal=True):
    """Lit sur le poste si l'agent WAPT est installe et sa version ; met a jour la base."""
    try:
        racine, connexion = _ouvrir_c(pc, ctx, journal)
    except OSError as e:
        return ERREUR, str(e.strerror or e)
    try:
        for sous_dossier in DOSSIERS_WAPT:
            dossier = Path(racine) / sous_dossier
            if (dossier / "wapt-get.exe").is_file():
                version = _version_wapt(dossier) or "version inconnue"
                if journal:
                    ctx.log(pc, f"WAPT trouvé dans C:\\{sous_dossier} : {version}")
                ctx.maj(pc, wapt_version=version, wapt_verifie=maintenant())
                return OK, f"WAPT {version}"
        ctx.maj(pc, wapt_version=NON_INSTALLE, wapt_verifie=maintenant())
        return OK, "WAPT non installé"
    finally:
        if connexion:
            reseau.run_cmd(f"net use {racine} /delete /y", None, 30)


# Problemes (types de wapt.problemes_types) que resoudre() sait traiter -> ce qui sera fait
SOLUTIONS = {
    "agent": "installer l'agent WAPT du serveur",
    "absent": "reconfigurer WAPT et réinscrire le poste sur le serveur",
    "non_vu": "réinscrire le poste sur le serveur WAPT",
    "paquets": "mettre à jour les paquets WAPT",
    "nom_wapt": "relancer la configuration WAPT pour que le poste se redéclare sous son nom",
    "renomme": "relancer la configuration WAPT pour que le poste se redéclare sous son nouveau nom",
}
REDECLARER = {"absent", "nom_wapt", "renomme"}   # configuration WAPT puis inscription sur le serveur


@_allumer_le_temps_de
@_psexec_si_allume
def resoudre(pc, ctx):
    """Traite les problemes WAPT du PC (ctx.params['problemes'][id] = types). S'arrete a la premiere erreur."""
    a_faire = set(ctx.params["problemes"].get(pc["id"], ()))
    faits = []

    def etape(libelle, fonction):
        if ctx.cancel.is_set():
            return ANNULE, "Interrompu"
        ctx.tache(pc, EN_COURS, libelle)
        statut, detail = fonction()
        if statut == OK:
            faits.append(libelle)
            return None
        return statut, f"{libelle} : {detail}" + (f" (déjà fait : {', '.join(faits)})" if faits else "")

    etapes = []
    if "agent" in a_faire:
        # la version connue peut etre ancienne : relue sur le poste, l'agent a pu etre mis a jour entre-temps
        statut, _ = _lire_wapt(pc, ctx)
        if statut == OK and ctx.db.pc(pc["id"])["wapt_version"] == ctx.params["version_serveur"]:
            faits.append("Agent WAPT déjà à jour")
        else:
            etapes.append(("Installation de l'agent WAPT", lambda: wapt_installer(pc, ctx)))
    elif a_faire & REDECLARER:   # l'agent fourni par le serveur est, lui, deja configure
        etapes.append(("Configuration WAPT", lambda: wapt_configurer(pc, ctx)))
    if a_faire & ({"agent", "non_vu"} | REDECLARER):
        etapes.append(("Inscription sur le serveur WAPT",
                       lambda: _resultat(ctx.psexec(pc, f"{WAPT_GET} register"), "Inscrit")))
    if "paquets" in a_faire:
        etapes.append(("Mise à jour des paquets", lambda: wapt_mettre_a_jour(pc, ctx)))
    for libelle, fonction in etapes:
        echec = etape(libelle, fonction)
        if echec:
            return echec
    if "agent" in a_faire:
        _lire_wapt(pc, ctx)   # nouvelle version affichee tout de suite
    return OK, ", ".join(faits)


ACTIONS = {a.id: a for a in [
    Action("resoudre", "Résoudre les problèmes", resoudre, psexec=True),
    Action("actualiser", "Actualiser l'état", actualiser, historiser=False, afficher_tache=False),
    Action("sessions", "Vérifier les sessions", verifier_session, historiser=False),
    Action("allumer", "Allumer", allumer),
    Action("eteindre", "Éteindre", eteindre, psexec=True,
           confirmation="Éteindre {n} PC ? (les PC avec une session ouverte seront ignorés)"),
    Action("eteindre_force", "Éteindre de force", eteindre_force, psexec=True,
           confirmation="Éteindre DE FORCE {n} PC, même si quelqu'un est connecté ?"),
    Action("redemarrer", "Redémarrer", redemarrer, psexec=True,
           confirmation="Redémarrer {n} PC ? (les PC avec une session ouverte seront ignorés)"),
    Action("message", "Envoyer un message", message, psexec=True, parametre="Message à afficher :"),
    Action("wapt_installer", "Installer WAPT", wapt_installer, psexec=True,
           confirmation="Installer WAPT sur {n} PC ?\n\nLes PC éteints seront allumés, puis éteints après l'installation ;\n"
                        "les PC déjà allumés resteront allumés."),
    Action("wapt_configurer", "Configurer WAPT", wapt_configurer, psexec=True,
           confirmation="Reconfigurer WAPT sur {n} PC ?"),
    Action("wapt_verifier", "Vérifier WAPT sur les postes (présence et version)", wapt_verifier, psexec=True),
    Action("wapt_maj","Mettre à jour (update + upgrade)", wapt_mettre_a_jour, psexec=True,
           confirmation="Lancer les mises à jour WAPT sur {n} PC ?"),
    Action("wapt_paquet", "Installer un paquet…", wapt_installer_paquet, psexec=True,
           parametre="Nom du paquet WAPT :"),
    Action("wapt_desinstaller", "Désinstaller WAPT", wapt_desinstaller, psexec=True,
           confirmation="DÉSINSTALLER WAPT de {n} PC ?\n\nLes PC éteints seront allumés, puis éteints après la désinstallation ;\nles PC déjà allumés resteront allumés."),
    Action("gpupdate", "gpupdate /force", gpupdate, psexec=True),
    Action("commande", "Commande personnalisée…", commande, psexec=True,
           parametre="Commande à exécuter sur les PC (via PsExec) :",
           confirmation="Exécuter cette commande sur {n} PC ?"),
]}


def executer(action, pcs, ctx, on_progression, max_paralleles=20):
    """Execute l'action sur tous les PC (bloquant ; a lancer dans un thread). Retourne le resume."""
    total = len(pcs)
    compteur = Counter()

    def un_pc(pc):
        if ctx.cancel.is_set():
            return ANNULE, "Non lancé"
        if action.afficher_tache:
            ctx.tache(pc, EN_COURS)
        try:
            return action.fonction(pc, ctx)
        except Exception as e:  # une erreur sur un PC ne doit pas bloquer les autres
            return ERREUR, f"Exception : {e}"

    with ThreadPoolExecutor(max_workers=max(1, max_paralleles)) as pool:
        futures = {pool.submit(un_pc, pc): pc for pc in pcs}
        for fait, future in enumerate(as_completed(futures), 1):
            pc = futures[future]
            statut, detail = future.result()
            compteur[statut] += 1
            if action.afficher_tache:
                ctx.tache(pc, statut, detail)
            if action.historiser:
                ctx.db.ajouter_historique(pc["id"], pc["nom"], action.libelle, statut, detail)
                ctx.maj(pc, dernier_resultat=f"{maintenant()[:16]} {action.libelle} : {statut} – {detail}")
                ctx.log(pc, f"{statut} : {detail}")
            on_progression(fait, total)

    return " | ".join(f"{k} : {v}" for k, v in compteur.most_common())
