"""Chemins et valeurs par defaut du centre de controle."""

import configparser
from pathlib import Path

WAPT_INI = r"C:\Program Files (x86)\wapt\wapt-get.ini"


def config_agent_wapt():
    """(url_serveur, certificat) lus dans le wapt-get.ini de l'agent WAPT installe sur ce PC."""
    ini = configparser.ConfigParser(interpolation=None)
    try:
        ini.read(WAPT_INI, encoding="utf-8")
    except (OSError, configparser.Error, UnicodeDecodeError):
        return "", ""
    if not ini.has_section("global"):
        return "", ""
    g = ini["global"]
    return g.get("wapt_server", "").strip(), g.get("verify_cert", "").strip()


def certificat_agent_wapt():
    """(certificat, cle) de l'agent WAPT de ce PC, signes par le serveur : c'est ce que le serveur accepte
    comme certificat client. Lisibles seulement en administrateur."""
    try:
        for crt in sorted(Path(WAPT_INI).parent.joinpath("private").glob("*.crt"),
                          key=lambda f: f.stat().st_mtime, reverse=True):
            if crt.with_suffix(".pem").is_file():
                return str(crt), str(crt.with_suffix(".pem"))
    except OSError:
        pass
    return "", ""


_WAPT_URL, _WAPT_CERT = config_agent_wapt()
_WAPT_CRT_CLIENT, _WAPT_CLE_CLIENT = certificat_agent_wapt()

APP_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = APP_DIR / "donnees"
DB_PATH = DATA_DIR / "parc.db"
TOOLS_DIR = APP_DIR / "outils"
SALLES_DIR = APP_DIR / "salles"

PSEXEC = TOOLS_DIR / "PsExec64.exe"
PSLOGGEDON = TOOLS_DIR / "PsLoggedon.exe"
PSSHUTDOWN = TOOLS_DIR / "psshutdown.exe"

WAPT_GET = r"C:\progra~2\wapt\wapt-get.exe"
WAPT_UNINSTALL = r"C:\progra~2\wapt\unins000.exe"

KEYRING_SERVICE = "CentreControleParc"

# Parametres modifiables dans l'application (stockes dans la base).
DEFAULTS = {
    "utilisateur": r"TLPU048\remymichel.laine",
    "broadcast": "172.22.119.255",
    "installeur_wapt": "",                  # waptsetup.exe : demande au premier lancement de l'installation
    "options_installeur_wapt": "/VERYSILENT",
    "url_config_wapt": ("https://a003-labo/wapt/conf.d/"
                        "default_70da88846f9dffe98bb594966cfe52ffd236345b7da4c2d4fd038c2799df5de3.json"),
    "parallelisme": "20",
    "delai_attente": "180",       # secondes d'attente max apres allumage / extinction
    "auto_actualisation": "5",    # minutes, 0 = desactive
    # Exploration du reseau : un balayage complet du /21 (2046 adresses) prend ~1 min en tache de fond,
    # sans charge notable (~2000 petites requetes ARP). 15 min = bon compromis fraicheur / discretion.
    "exploration_intervalle": "15",   # minutes, 0 = desactivee
    "exploration_plages": "",         # vide = reseau local detecte automatiquement
    # Serveur WAPT : valeurs par defaut lues dans la configuration de l'agent WAPT de ce PC.
    "wapt_url": _WAPT_URL or "https://A003-labo.TLPU048.etab.local",
    "wapt_utilisateur": "admin",
    "wapt_certificat": _WAPT_CERT,    # vide = certificat non verifie
    # Certificat client exige par le serveur (message "Requires ssl auth") : par defaut, celui de l'agent WAPT.
    "wapt_cert_client": _WAPT_CRT_CLIENT,
    "wapt_cle_client": _WAPT_CLE_CLIENT,
    "wapt_intervalle": "30",          # minutes entre deux synchronisations, 0 = desactivee
}
