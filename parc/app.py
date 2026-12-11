"""Point d'entree de l'application."""

import ctypes
import sys
from pathlib import Path

from PySide6.QtWidgets import QApplication

from .config import DB_PATH
from .db import Database
from .ui_principale import FenetrePrincipale


def relancer_en_administrateur():
    """Le serveur WAPT n'accepte que le certificat de l'agent WAPT, lisible seulement en administrateur :
    relance l'application elevee (invite UAC). Retourne True si la relance a eu lieu."""
    if "--sans-admin" in sys.argv:
        return False
    try:
        if ctypes.windll.shell32.IsUserAnAdmin():
            return False
        params = " ".join(f'"{a}"' for a in [str(Path(sys.argv[0]).resolve())] + sys.argv[1:])
        # > 32 = succes ; sinon (invite UAC refusee...) on continue sans droits administrateur
        return ctypes.windll.shell32.ShellExecuteW(None, "runas", sys.executable, params, None, 1) > 32
    except (AttributeError, OSError):
        return False


def main():
    if relancer_en_administrateur():
        return
    app = QApplication(sys.argv)
    app.setApplicationName("Centre de contrôle du parc")
    app.setStyle("Fusion")
    fenetre = FenetrePrincipale(Database(DB_PATH))
    fenetre.show()
    sys.exit(app.exec())
