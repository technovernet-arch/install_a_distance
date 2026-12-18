"""Fenetre principale du centre de controle."""

import os
import re
import threading
import time
from collections import Counter
from datetime import datetime, timedelta
from email.utils import parsedate_to_datetime

from PySide6.QtCore import QObject, QRect, Qt, QTimer, Signal
from PySide6.QtGui import QAction, QBrush, QColor, QFont, QFontMetrics, QKeySequence
from PySide6.QtWidgets import (
    QAbstractItemView, QComboBox, QFileDialog, QHBoxLayout, QHeaderView, QInputDialog, QLabel, QLineEdit,
    QMainWindow, QMenu, QMessageBox, QPlainTextEdit, QProgressBar, QProgressDialog, QApplication,
    QPushButton, QSplitter, QTabWidget, QTableWidget, QTableWidgetItem, QToolButton, QTreeWidget,
    QTreeWidgetItem, QVBoxLayout, QWidget, QStyledItemDelegate, QStyleOptionViewItem, QStyle,
)

from . import corrections, exploration, wapt
from .actions import ACTIONS, ALLUME, ETEINT, NON_INSTALLE, SOLUTIONS, Contexte, executer
from .config import DATA_DIR
from .db import EXPLORATION, SALLE_NON_PC, SALLE_OBSOLETE, SALLES_A_PART, est_obsolete
from .maintenance import OngletMaintenance, libelle_maintenance
from .ui_dialogues import (
    GroupeDialog, ParametresDialog, PcDialog, SalleDialog, cle_mdp_cle, cle_wapt, enregistrer_mdp,
    mdp_enregistre,
)
from .ui_historique import HistoriqueDialog
from .ui_taches import PanneauTaches

COULEURS_STATUT = {"OK": "#1a7f37", "ERREUR": "#c62828", "EN COURS": "#d97706",
                   "ANNULÉ": "#808080", "IGNORÉ": "#7b1fa2"}
COULEURS_ETAT = {ALLUME: "#1a7f37", ETEINT: "#808080"}
COULEURS_WAPT = {"OK": "#1a7f37", "TO-UPGRADE": "#d97706", "ERROR": "#c62828", "": "#808080"}

# Onglet "Controle" (modele, systeme... : onglet Inventaire WAPT)
COLONNES = ["Nom", "État", "Allumé / éteint", "WAPT", "Version WAPT", "Tâche / dernier résultat", "IP", "MAC",
            "Dernière vue"]
C_NOM, C_PB, C_ETAT, C_WAPT, C_WVER, C_TACHE, C_IP, C_MAC, C_VUE = range(len(COLONNES))
COULEUR_ALERTE = "#c62828"
VERSION_SERVEUR = [""]   # version de l'agent du serveur WAPT, pour les filtres (mise a jour par la fenetre)


def libelle_version(pc, version_serveur):
    """(texte, couleur) de la version de l'agent WAPT lue sur le poste, comparee a celle du serveur."""
    v = pc["wapt_version"]
    if not v:
        return "", None
    if v == NON_INSTALLE:
        return NON_INSTALLE, COULEUR_ALERTE
    if not version_serveur:
        return v, None
    if v == version_serveur:
        return f"{v} – à jour", "#1a7f37"
    return f"{v} – à mettre à jour", "#d97706"

# Onglet "Salle" : bilan de la salle
COLONNES_SALLE = ["Nom", "Allumé / éteint", "Client WAPT", "Version WAPT", "Année de dotation", "Version de Windows", "Maintenance"]
S_NOM, S_ETAT, S_WAPT, S_WVER, S_DOTATION, S_WIN, S_MAINT = range(len(COLONNES_SALLE))

# Onglet "Inventaire WAPT"
COLONNES_INV = ["Nom", "Fabricant", "Modèle", "N° de série", "Processeur", "RAM", "Système", "Version de Windows",
                "IP", "MAC", "Statut WAPT", "Détail WAPT", "Dernière remontée WAPT"]
(I_NOM, I_FABRICANT, I_MODELE, I_SERIE, I_CPU, I_RAM, I_OS, I_WIN, I_IP, I_MAC, I_STATUT, I_DETAIL,
 I_VU) = range(len(COLONNES_INV))

# Numero de build Windows -> version commerciale
VERSIONS_WINDOWS = {
    10240: "1507", 10586: "1511", 14393: "1607", 15063: "1703", 16299: "1709", 17134: "1803", 17763: "1809",
    18362: "1903", 18363: "1909", 19041: "2004", 19042: "20H2", 19043: "21H1", 19044: "21H2", 19045: "22H2",
    22000: "21H2", 22621: "22H2", 22631: "23H2", 26100: "24H2", 26200: "25H2",
}


def version_windows(os_nom):
    """'Windows 10 Pro Education 10.0.19044' -> 'Windows 10 21H2'."""
    m = re.search(r"10\.0\.(\d{5})", os_nom or "")
    if not m:
        return ""
    build = int(m.group(1))
    systeme = "Windows 11" if build >= 22000 else "Windows 10"
    if "server" in os_nom.lower():
        systeme = os_nom[:m.start()].strip()
    version = VERSIONS_WINDOWS.get(build)
    return f"{systeme} {version}" if version else f"{systeme} (build {build})"


def client_wapt_libelle(pc):
    """(libelle, couleur) de l'etat du client WAPT pour l'onglet Salle."""
    if not pc["wapt_uuid"]:
        if pc["wapt_version"] and pc["wapt_version"] != NON_INSTALLE:
            return "Agent installé, non déclaré sur le serveur", "#d97706"
        return "Non trouvé sur le serveur", "#808080"
    statut = pc["wapt_statut"]
    if statut == "OK":
        return "À jour", "#1a7f37"
    if statut == "TO-UPGRADE":
        return "Paquets à mettre à jour", "#d97706"
    if statut == "ERROR":
        return "Paquets en erreur", "#c62828"
    return wapt.libelle_statut(statut), "#d97706"

# Filtres rapides : libelle -> fonction(pc) -> bool
FILTRES = {
    "Tous les PC": lambda p: True,
    "Allumés": lambda p: p["etat"] == ALLUME,
    "Éteints": lambda p: p["etat"] == ETEINT,
    "Session ouverte": lambda p: bool(p["utilisateur"]) and p["etat"] == ALLUME,
    "WAPT : paquets en erreur": lambda p: p["wapt_statut"] == "ERROR",
    "WAPT : paquets à mettre à jour": lambda p: p["wapt_statut"] == "TO-UPGRADE",
    "WAPT : absents": lambda p: not p["wapt_uuid"],
    "WAPT : non installé (vérifié sur le poste)": lambda p: p["wapt_version"] == NON_INSTALLE,
    "WAPT : agent à mettre à jour": lambda p: "à mettre à jour" in libelle_version(p, VERSION_SERVEUR[0])[0],
    "Nom incohérent (réseau / parc / WAPT)": lambda p: bool(wapt.ecarts_nom(p)),
    "Problème (compteur rouge des salles)": lambda p: bool(wapt.problemes(p, VERSION_SERVEUR[0])),
    "Obsolète (non vu depuis 4 mois ou jamais vu)": lambda p: est_obsolete(p),
    "WAPT : pas remonté depuis 7 j": lambda p: bool(p["wapt_vu"]) and p["wapt_vu"] < _il_y_a(7),
    "Maintenance : ticket ouvert": lambda p: bool(p.get("maintenance")),
    "Maintenance : hors service": lambda p: bool(p.get("maintenance") and p["maintenance"][1]),
}


def _il_y_a(jours):
    from datetime import timedelta
    return (datetime.now() - timedelta(days=jours)).strftime("%Y-%m-%d %H:%M:%S")

TOUS, SANS_SALLE = None, 0


def est_groupe(cle):
    return isinstance(cle, tuple)


def est_salle(cle):
    return isinstance(cle, int) and cle > 0


class ArbreSalles(QTreeWidget):
    """Arbre groupes / salles ; glisser-deposer pour ranger une salle ou un groupe dans un groupe."""
    deplace = Signal(object, object)   # cle de l'element deplace, cle du groupe cible (None = racine)

    def __init__(self):
        super().__init__()
        self.setHeaderHidden(True)
        self.setDragDropMode(QAbstractItemView.InternalMove)
        self.setDropIndicatorShown(True)

    def dropEvent(self, event):
        source = self.currentItem()
        cible = self.itemAt(event.position().toPoint())
        event.ignore()   # l'arbre est reconstruit depuis la base
        if source is None:
            return
        cle = source.data(0, Qt.UserRole)
        cle_cible = cible.data(0, Qt.UserRole) if cible is not None else None
        if cible is not None and not est_groupe(cle_cible):
            # depot sur une salle : dans le groupe de cette salle ; sur une entree speciale : a la racine
            parent = cible.parent() if est_salle(cle_cible) else None
            cle_cible = parent.data(0, Qt.UserRole) if parent is not None else None
        if (est_groupe(cle) or est_salle(cle)) and cle != cle_cible:
            self.deplace.emit(cle, cle_cible)


ROLE_ALERTES = Qt.UserRole + 1   # nombre de PC a probleme d'une salle / d'un groupe (liste des salles)


class DelegueArbre(QStyledItemDelegate):
    """Liste des salles : ecrit en rouge, a la suite du texte, le nombre de PC a probleme."""

    def _alerte(self, index):
        n = index.data(ROLE_ALERTES)
        return f"⚠ {n}" if n else ""

    def paint(self, painter, option, index):
        super().paint(painter, option, index)
        alerte = self._alerte(index)
        if not alerte:
            return
        opt = QStyleOptionViewItem(option)
        self.initStyleOption(opt, index)
        style = opt.widget.style() if opt.widget else QApplication.style()
        zone = style.subElementRect(QStyle.SE_ItemViewItemText, opt, opt.widget)
        marge = style.pixelMetric(QStyle.PM_FocusFrameHMargin, None, opt.widget) + 1
        x = zone.left() + marge + QFontMetrics(opt.font).horizontalAdvance(opt.text + "  ")
        police = QFont(opt.font)
        police.setBold(True)
        painter.save()
        painter.setFont(police)
        painter.setPen(QColor(COULEUR_ALERTE))
        painter.drawText(QRect(x, zone.top(), QFontMetrics(police).horizontalAdvance(alerte) + 4, zone.height()),
                         Qt.AlignVCenter | Qt.AlignLeft, alerte)
        painter.restore()

    def sizeHint(self, option, index):
        taille = super().sizeHint(option, index)
        alerte = self._alerte(index)
        if alerte:
            police = QFont(option.font)
            police.setBold(True)
            taille.setWidth(taille.width() + QFontMetrics(police).horizontalAdvance("  " + alerte) + 6)
        return taille


class Bus(QObject):
    """Signaux emis depuis les threads de travail, recus dans le thread de l'interface."""
    log = Signal(str)
    pc = Signal(int, object)
    progression = Signal(int, int, int)   # n° de tache, fait, total
    fini = Signal(int, str)               # n° de tache, resume
    exploration = Signal(object)     # dict de statistiques, ou str en cas d'erreur
    wapt = Signal(object)            # idem pour la synchronisation WAPT
    agent = Signal(str, str)         # version de l'agent du serveur WAPT, message d'erreur


class FenetrePrincipale(QMainWindow):
    def __init__(self, db):
        super().__init__()
        self.db = db
        self.motdepasse = None
        self.en_cours = {}               # n° de tache -> {"ctx", "libelle", "pcs", "fait", "total"}
        self.numero_tache = 0
        self.taches = {}                 # pc_id -> (texte, statut) de la derniere tache affichee
        self.lignes = {}                 # pc_id -> item de la colonne Nom
        self.fermer_apres = False
        self.derniere_actualisation = time.monotonic()
        self.exploration_en_cours = False
        self.prochaine_exploration = time.monotonic() + 60   # 1re exploration 1 min apres le lancement
        self.stop_exploration = threading.Event()
        self.renommes = []                                   # PC renommes vus par la derniere exploration
        self.renommes_signales = set()                       # deja ecrits dans le journal
        self.proposer_renommes = False                       # exploration demandee par l'utilisateur
        self.synchro_en_cours = False
        self.prochaine_synchro = time.monotonic() + 5        # 1re synchro WAPT peu apres le lancement
        self.pcs_par_id = {}                                 # donnees des PC affiches (pour les filtres)
        self.mdp_wapt_session = None                         # si le gestionnaire d'identifiants est absent
        self.mdp_cle_session = None
        self.erreur_client_wapt = ""

        self.bus = Bus()
        self.bus.log.connect(self.journaliser)
        self.bus.pc.connect(self.maj_pc)
        self.bus.progression.connect(self.maj_progression)
        self.bus.fini.connect(self.tache_finie)
        self.bus.exploration.connect(self.exploration_finie)
        self.bus.wapt.connect(self.synchro_finie)
        self.bus.agent.connect(self.version_serveur_recue)
        self.version_serveur = VERSION_SERVEUR[0] = self.db.params().get("wapt_version_serveur", "")   # derniere connue
        self.agent_en_cours = False
        self.alerte_synchro = False   # arret de la synchronisation WAPT deja signale dans le journal

        self.setWindowTitle("Centre de contrôle du parc")
        self.resize(1400, 850)
        self._creer_interface()
        self._creer_menus()
        self.charger_salles()

        self.minuteur = QTimer(self, interval=30_000, timeout=self._minuteur)
        self.minuteur.start()
        self.minuteur_taches = QTimer(self, interval=1000, timeout=self._maj_bouton_taches)
        self.minuteur_taches.start()
        self._maj_bouton_taches()
        QTimer.singleShot(2_000, self.maj_version_serveur)
        QTimer.singleShot(5_000, self._minuteur)   # declenche la 1re synchro WAPT sans attendre 30 s

        if not self.db.salles() and not self.db.pcs():
            QTimer.singleShot(300, self._premier_lancement)
        else:
            QTimer.singleShot(300, lambda: self.salle_changee(actualiser=True))

    # ================================================================ interface
    def _creer_interface(self):
        # --- salles
        self.groupes_replies = set()
        self.arbre = ArbreSalles()
        self.arbre.currentItemChanged.connect(lambda *_: self.salle_changee())
        self.arbre.itemDoubleClicked.connect(
            lambda item, _: self.modifier_salle() if est_salle(item.data(0, Qt.UserRole)) else None)
        self.arbre.itemCollapsed.connect(lambda item: self._groupe_replie(item, True))
        self.arbre.itemExpanded.connect(lambda item: self._groupe_replie(item, False))
        self.arbre.deplace.connect(self.deplacer_dans_arbre)
        self.arbre.setContextMenuPolicy(Qt.CustomContextMenu)
        self.arbre.customContextMenuRequested.connect(self._menu_arbre)
        self.arbre.setToolTip("Glissez une salle ou un groupe sur un groupe pour l'y ranger.\n"
                              "Clic droit : nouvelle salle, nouveau groupe, modifier, supprimer.\n"
                              "En rouge : nombre de PC à problème (WAPT non installé, agent ou paquets à "
                              "mettre à jour, paquets en erreur, absent du serveur WAPT ou non vu depuis "
                              f"{wapt.JOURS_NON_VU} jours, hors service, nom incohérent entre réseau, parc et WAPT).\n"
                              "Filtre « Problème (compteur rouge des salles) » pour les voir.")
        self.arbre.setItemDelegate(DelegueArbre(self.arbre))
        btn_plus = QToolButton(text="+ Nouveau")
        btn_plus.setPopupMode(QToolButton.InstantPopup)
        menu_plus = QMenu(btn_plus)
        menu_plus.addAction("Nouvelle salle…", self.nouvelle_salle)
        menu_plus.addAction("Nouveau groupe (établissement, bâtiment…)…", self.nouveau_groupe)
        btn_plus.setMenu(menu_plus)
        btn_modif = QPushButton("Modifier")
        btn_modif.clicked.connect(self.modifier_salle)
        btn_suppr = QPushButton("Supprimer")
        btn_suppr.clicked.connect(self.supprimer_salle)
        boutons = QHBoxLayout()
        for b in (btn_plus, btn_modif, btn_suppr):
            boutons.addWidget(b)
        panneau_salles = QWidget()
        lay = QVBoxLayout(panneau_salles)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addWidget(QLabel("<b>Salles</b>"))
        lay.addWidget(self.arbre)
        lay.addLayout(boutons)

        # --- PC
        self.filtre = QLineEdit(placeholderText="Rechercher (nom, utilisateur, IP, modèle, paquet…)")
        self.filtre.setClearButtonEnabled(True)
        self.filtre.textChanged.connect(self.appliquer_filtre)
        self.filtre_rapide = QComboBox()
        self.filtre_rapide.addItems(list(FILTRES))
        self.filtre_rapide.currentIndexChanged.connect(self.appliquer_filtre)
        self.lbl_compte = QLabel()
        haut = QHBoxLayout()
        self.lbl_salle = QLabel()
        haut.addWidget(self.lbl_salle)
        haut.addStretch()
        haut.addWidget(self.lbl_compte)
        haut.addWidget(self.filtre_rapide)
        haut.addWidget(self.filtre, 1)

        self.table = self._nouvelle_table(COLONNES, {C_NOM: 150, C_PB: 55, C_ETAT: 100, C_WAPT: 120, C_WVER: 190, C_IP: 105,
                                                     C_MAC: 125, C_VUE: 125}, C_TACHE)
        self.table_salle = self._nouvelle_table(COLONNES_SALLE, {S_NOM: 160, S_ETAT: 90, S_WAPT: 140, S_WVER: 110,
                                                                 S_DOTATION: 130, S_WIN: 200}, S_MAINT)
        self.table_salle.setEditTriggers(QAbstractItemView.DoubleClicked | QAbstractItemView.EditKeyPressed
                                         | QAbstractItemView.SelectedClicked)
        self.table_salle.itemChanged.connect(self._dotation_modifiee)
        self.table_inventaire = self._nouvelle_table(COLONNES_INV, {
            I_NOM: 140, I_FABRICANT: 90, I_MODELE: 200, I_SERIE: 110, I_CPU: 260, I_RAM: 60, I_OS: 230,
            I_WIN: 130, I_IP: 105, I_MAC: 125, I_STATUT: 110, I_VU: 130}, I_DETAIL)
        self.tables = [self.table, self.table_salle, self.table_inventaire]
        self.lignes_tables = {t: {} for t in self.tables}   # table -> pc_id -> item de la colonne Nom
        self._remplissage = False

        self.lbl_resume_salle = QLabel(wordWrap=True)
        page_salle = QWidget()
        lay_salle = QVBoxLayout(page_salle)
        lay_salle.setContentsMargins(0, 4, 0, 0)
        lay_salle.addWidget(self.lbl_resume_salle)
        lay_salle.addWidget(self.table_salle)
        self.onglets = QTabWidget()
        self.onglets.addTab(self.table, "Contrôle")
        self.onglets.addTab(page_salle, "Salle")
        self.onglets.addTab(self.table_inventaire, "Inventaire WAPT")
        self.onglet_maint = OngletMaintenance(self.db, self._perimetre)
        self.onglet_maint.modifie.connect(self.remplir_table)
        self.onglet_maint.table.itemSelectionChanged.connect(self._maj_compte)
        self.onglet_maint.table.setContextMenuPolicy(Qt.CustomContextMenu)
        self.onglet_maint.table.customContextMenuRequested.connect(self._menu_contextuel)
        self.onglets.addTab(self.onglet_maint, "Maintenance")
        self.onglets.setTabToolTip(1, "État de la salle : client WAPT, année de dotation (double-clic pour la saisir), "
                                      "version de Windows, maintenance")
        self.onglets.setTabToolTip(2, "Informations matérielles et logicielles remontées par WAPT")
        self.onglets.setTabToolTip(3, "Tickets de maintenance matérielle des PC et des salles affichés")
        self.onglets.currentChanged.connect(self._onglet_change)

        panneau_pcs = QWidget()
        lay = QVBoxLayout(panneau_pcs)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addLayout(haut)
        lay.addWidget(self.onglets)

        # --- journal
        self.journal = QPlainTextEdit(readOnly=True)
        self.journal.setMaximumBlockCount(5000)
        self.journal.setStyleSheet("font-family: Consolas, monospace; font-size: 9pt;")

        haut_split = QSplitter(Qt.Horizontal)
        haut_split.addWidget(panneau_salles)
        haut_split.addWidget(panneau_pcs)
        haut_split.setSizes([230, 1170])
        split = QSplitter(Qt.Vertical)
        split.addWidget(haut_split)
        split.addWidget(self.journal)
        split.setSizes([620, 200])
        self.setCentralWidget(split)

        # --- barre d'etat
        self.progression = QProgressBar(maximumWidth=300)
        self.progression.hide()
        self.lbl_etat = QLabel("Prêt")
        self.lbl_exploration = QLabel("Exploration du réseau : dans 1 min")
        self.lbl_wapt = QLabel("WAPT : …")
        self.bt_taches = QToolButton(checkable=True, autoRaise=True)
        self.bt_taches.setToolTip("Détail de chaque tâche en cours (actions sur les PC, exploration, WAPT)")
        self.bt_taches.clicked.connect(self._basculer_taches)
        self.panneau_taches = PanneauTaches(self)
        self.statusBar().addWidget(self.lbl_etat, 1)
        self.statusBar().addPermanentWidget(self.bt_taches)
        self.statusBar().addPermanentWidget(self.progression)
        self.statusBar().addPermanentWidget(self.lbl_wapt)
        self.statusBar().addPermanentWidget(self.lbl_exploration)

    def _qaction(self, id_action):
        a = QAction(ACTIONS[id_action].libelle, self)
        a.triggered.connect(lambda: self.lancer_action(id_action))
        self.actions_parc.append(a)
        return a

    def _creer_menus(self):
        self.actions_parc = []
        barre = self.addToolBar("Actions")
        barre.setMovable(False)
        barre.setToolButtonStyle(Qt.ToolButtonTextOnly)

        a_actu = self._qaction("actualiser")
        a_actu.setShortcut(QKeySequence("F5"))
        for id_action in ("actualiser", "sessions"):
            barre.addAction(a_actu if id_action == "actualiser" else self._qaction(id_action))
        barre.addSeparator()
        for id_action in ("allumer", "eteindre", "redemarrer"):
            barre.addAction(self._qaction(id_action))
        barre.addSeparator()

        self.menu_wapt = QMenu("WAPT", self)
        self.menu_wapt.addAction("Synchroniser avec le serveur WAPT", self.lancer_synchro)
        self.menu_wapt.addSeparator()
        self.menu_wapt.addAction(self._qaction("wapt_verifier"))
        self.menu_wapt.addSeparator()
        for id_action in ("wapt_maj", "wapt_paquet", "wapt_installer", "wapt_configurer", None,
                          "wapt_desinstaller"):
            if id_action is None:
                self.menu_wapt.addSeparator()
            else:
                self.menu_wapt.addAction(self._qaction(id_action))
        self.menu_autres = QMenu("Autres", self)
        for id_action in ("message", "gpupdate", "eteindre_force", "commande"):
            self.menu_autres.addAction(self._qaction(id_action))
        for menu in (self.menu_wapt, self.menu_autres):
            b = QToolButton()
            b.setText(menu.title() + " ▾")
            b.setMenu(menu)
            b.setPopupMode(QToolButton.InstantPopup)
            barre.addWidget(b)
        barre.addSeparator()
        self.a_annuler = QAction("Annuler la tâche", self, enabled=False)
        self.a_annuler.triggered.connect(self.annuler)
        barre.addAction(self.a_annuler)

        m = self.menuBar().addMenu("&Fichier")
        m.addAction("Exporter le journal…", self.exporter_journal)
        m.addAction("Vider le journal", self.journal.clear)
        m.addSeparator()
        m.addAction("Paramètres…", self.parametres)
        m.addSeparator()
        m.addAction("Quitter", self.close)

        m = self.menuBar().addMenu("&Parc")
        m.addAction("Nouvelle salle…", self.nouvelle_salle)
        m.addAction("Nouveau groupe (établissement, bâtiment…)…", self.nouveau_groupe)
        m.addAction("Modifier la salle / le groupe…", self.modifier_salle)
        m.addAction("Supprimer la salle / le groupe", self.supprimer_salle)
        m.addSeparator()
        m.addAction("Nouveau PC…", self.nouveau_pc)
        m.addAction("Fiche du PC…", self.fiche_pc)
        m.addAction("Année de dotation des PC sélectionnés…", self.saisir_dotation)
        m.addAction("Déplacer les PC sélectionnés…", self.deplacer_pcs)
        m.addAction("Supprimer les PC sélectionnés", self.supprimer_pcs)
        m.addSeparator()
        m.addAction("Signaler une panne sur les PC sélectionnés…", self.signaler_panne)
        m.addAction("Nouveau ticket de maintenance…", self.nouveau_ticket)
        m.addSeparator()
        m.addAction("Explorer le réseau maintenant", self.explorer_maintenant)
        m.addAction("PC renommés détectés…", self.traiter_renommes)
        m.addSeparator()
        m.addAction("Historique des modifications…", lambda: HistoriqueDialog(self.db, self).exec())

        m = self.menuBar().addMenu("&Actions")
        m.addActions(self.actions_parc[:5])
        m.addMenu(self.menu_wapt)
        m.addMenu(self.menu_autres)

    def _menu_contextuel(self, pos):
        if not self.pcs_selectionnes():
            return
        m = QMenu(self)
        m.addAction("Résoudre les problèmes…", self.resoudre_problemes)
        m.addSeparator()
        m.addAction("Fiche du PC…", self.fiche_pc)
        m.addAction("Signaler une panne…", self.signaler_panne)
        m.addSeparator()
        m.addActions(self.actions_parc[:5])
        m.addMenu(self.menu_wapt)
        m.addMenu(self.menu_autres)
        m.addSeparator()
        m.addAction("Année de dotation…", self.saisir_dotation)
        m.addAction("Déplacer vers une salle…", self.deplacer_pcs)
        m.addAction("Corriger nom et MAC avec les données du réseau…", self.corriger_reseau)
        m.addAction("Supprimer du parc", self.supprimer_pcs)
        table = self.table_active() or self.onglet_maint.table
        m.exec(table.viewport().mapToGlobal(pos))

    # =================================================================== salles
    def salle_courante(self):
        """None = tous les PC, 0 = sans salle, EXPLORATION, id de salle, ou ('g', id) pour un groupe."""
        item = self.arbre.currentItem()
        return item.data(0, Qt.UserRole) if item else TOUS

    def _groupe_courant(self):
        """Groupe dans lequel creer un element : le groupe selectionne, ou celui de la salle selectionnee."""
        cle = self.salle_courante()
        if est_groupe(cle):
            return cle[1]
        if est_salle(cle):
            salle = self.db.salle(cle)
            return salle["groupe_id"] if salle else None
        return None

    def charger_salles(self, selection=TOUS):
        self.arbre.blockSignals(True)
        self.arbre.clear()
        tous = self.db.pcs()
        par_salle = Counter(p["salle_id"] for p in tous)
        groupes = {g["id"]: g for g in self.db.groupes()}
        salles = self.db.salles()
        for s in salles:   # salle des appareils non-PC : absente de « Tous les PC », comptee a part
            if s["nom"] in SALLES_A_PART:
                par_salle[s["id"]] = s["nb_pc"]

        enfants_g, enfants_s = {}, {}
        for g in groupes.values():
            parent = g["parent_id"] if g["parent_id"] in groupes else None
            enfants_g.setdefault(parent, []).append(g)
        for s in salles:
            enfants_s.setdefault(s["groupe_id"] if s["groupe_id"] in groupes else None, []).append(s)

        totaux = {}   # groupe -> (nb PC, nb salles), sous-groupes compris

        def total(gid, vus=()):
            if gid not in totaux:
                pcs = sum(par_salle[s["id"]] for s in enfants_s.get(gid, []))
                nb_salles = len(enfants_s.get(gid, []))
                for g in enfants_g.get(gid, []):
                    if g["id"] not in vus:
                        p, n = total(g["id"], vus + (gid,))
                        pcs, nb_salles = pcs + p, nb_salles + n
                totaux[gid] = (pcs, nb_salles)
            return totaux[gid]

        a_selectionner = None

        def ajouter(parent, texte, cle, infobulle=""):
            nonlocal a_selectionner
            item = QTreeWidgetItem([texte])
            item.setData(0, Qt.UserRole, cle)
            if infobulle:
                item.setToolTip(0, infobulle)
            if not (est_groupe(cle) or est_salle(cle)):
                item.setFlags(item.flags() & ~Qt.ItemIsDragEnabled)
            if parent is None:
                self.arbre.addTopLevelItem(item)
            else:
                parent.addChild(item)
            if cle == selection:
                a_selectionner = item
            return item

        def remplir(parent_item, gid):
            for g in enfants_g.get(gid, []):
                pcs, nb_salles = total(g["id"])
                item = ajouter(parent_item, f"{g['nom']} ({pcs} PC · {nb_salles} salle{'s' * (nb_salles > 1)})",
                               ("g", g["id"]), g["notes"])
                police = item.font(0)
                police.setBold(True)
                item.setFont(0, police)
                remplir(item, g["id"])
                item.setExpanded(g["id"] not in self.groupes_replies)
            for s in enfants_s.get(gid, []):
                ajouter(parent_item, f"{s['nom']} ({par_salle[s['id']]})", s["id"], s["notes"])

        # Ordre : Exploration du reseau, Tous les PC, Appareils non-PC, puis groupes et salles, Sans salle
        item = ajouter(None, f"Exploration du réseau (non classés) ({len(self.db.pcs(EXPLORATION))})", EXPLORATION,
                       "Machines trouvées sur le réseau et rangées dans aucune salle.\n"
                       "Mise à jour automatique ; utilisez « Déplacer vers une salle » pour les ranger.")
        police = item.font(0)
        police.setItalic(True)
        item.setFont(0, police)
        item_tous = ajouter(None, f"Tous les PC ({len(tous)})", TOUS)
        a_part = {s["nom"]: s for liste in enfants_s.values() for s in liste if s["nom"] in SALLES_A_PART}
        for liste in enfants_s.values():
            liste[:] = [s for s in liste if s["nom"] not in SALLES_A_PART]
        for nom in SALLES_A_PART:   # sous « Tous les PC » : Appareils non-PC, puis Obsolete
            if nom in a_part:
                s = a_part[nom]
                ajouter(None, f"{s['nom']} ({par_salle[s['id']]})", s["id"], s["notes"])
        remplir(None, None)
        sans = par_salle[None]
        if sans:
            ajouter(None, f"Sans salle ({sans})", SANS_SALLE)
        self.arbre.setCurrentItem(a_selectionner or item_tous)
        self.arbre.blockSignals(False)
        self.maj_alertes_arbre()
        self.salle_changee(actualiser=False)

    def _groupe_replie(self, item, replie):
        cle = item.data(0, Qt.UserRole)
        if est_groupe(cle):
            (self.groupes_replies.add if replie else self.groupes_replies.discard)(cle[1])

    def salle_changee(self, actualiser=True):
        self.remplir_table()
        item = self.arbre.currentItem()
        cle = self.salle_courante()
        chemin = self.db.chemins().get(cle) if (est_groupe(cle) or est_salle(cle)) else None
        texte = item.text(0) if item else ""
        if chemin and item and item.parent() is not None:
            texte = chemin + texte[texte.rfind(" ("):]
        self.lbl_salle.setText(f"<b>{texte}</b>")
        if actualiser and self.table.rowCount():
            # etat + version WAPT lue sur les postes (les PC occupes par une autre tache sont ignores)
            self.lancer_action("actualiser", self.pcs_affiches(), silencieux=True)

    def _onglet_change(self, *_):
        self._maj_compte()
        if self.onglets.currentWidget() in (self.table, self.table_salle.parentWidget()) and \
                time.monotonic() - self.derniere_actualisation > 30 and self.table.rowCount():
            self.lancer_action("actualiser", self.pcs_affiches(), silencieux=True)

    def maj_alertes_arbre(self):
        """Compteur rouge de la liste des salles : nombre de PC a probleme par salle / groupe."""
        maintenance = self.db.maintenance_par_pc()
        par_salle = Counter()
        for pc in self.db.pcs():
            pc["maintenance"] = maintenance.get(pc["id"])
            if wapt.problemes(pc, self.version_serveur):
                par_salle[pc["salle_id"]] += 1

        def parcourir(item):
            cle = item.data(0, Qt.UserRole)
            enfants = sum(parcourir(item.child(i)) for i in range(item.childCount()))
            if cle == TOUS:
                n = sum(par_salle.values())
            elif cle == SANS_SALLE:
                n = par_salle[None]
            elif est_salle(cle):
                n = par_salle[cle]
            else:
                n = enfants if est_groupe(cle) else 0
            item.setData(0, ROLE_ALERTES, n)
            return n

        for i in range(self.arbre.topLevelItemCount()):
            parcourir(self.arbre.topLevelItem(i))
        self.arbre.viewport().update()

    def _menu_arbre(self, pos):
        item = self.arbre.itemAt(pos)
        if item is not None:
            self.arbre.setCurrentItem(item)
        cle = self.salle_courante()
        m = QMenu(self)
        m.addAction("Nouvelle salle…", self.nouvelle_salle)
        m.addAction("Nouveau groupe (établissement, bâtiment…)…", self.nouveau_groupe)
        if est_groupe(cle) or est_salle(cle):
            m.addSeparator()
            m.addAction("Modifier…", self.modifier_salle)
            m.addAction("Supprimer", self.supprimer_salle)
        m.exec(self.arbre.viewport().mapToGlobal(pos))

    def nouvelle_salle(self):
        d = SalleDialog(self.db, groupe_defaut=self._groupe_courant(), parent=self)
        if d.exec():
            try:
                salle_id = self.db.ajouter_salle(**d.valeurs())
            except Exception as e:
                QMessageBox.warning(self, "Salle", f"Création impossible : {e}")
                return
            self.charger_salles(salle_id)

    def nouveau_groupe(self):
        d = GroupeDialog(self.db, parent_defaut=self._groupe_courant(), parent=self)
        if d.exec():
            groupe_id = self.db.ajouter_groupe(**d.valeurs())
            self.charger_salles(("g", groupe_id))

    def modifier_salle(self):
        cle = self.salle_courante()
        if est_groupe(cle):
            groupe = self.db.groupe(cle[1])
            d = GroupeDialog(self.db, groupe, parent=self)
            if d.exec():
                try:
                    self.db.modifier_groupe(cle[1], **d.valeurs())
                except ValueError as e:
                    QMessageBox.warning(self, "Groupe", str(e))
                self.charger_salles(cle)
            return
        if not est_salle(cle):
            return
        d = SalleDialog(self.db, self.db.salle(cle), parent=self)
        if d.exec():
            try:
                self.db.modifier_salle(cle, **d.valeurs())
            except Exception as e:
                QMessageBox.warning(self, "Salle", f"Modification impossible : {e}")
            self.charger_salles(cle)

    def supprimer_salle(self):
        cle = self.salle_courante()
        if est_groupe(cle):
            groupe = self.db.groupe(cle[1])
            if QMessageBox.question(self, "Supprimer le groupe",
                                    f"Supprimer le groupe « {groupe['nom']} » ?\n"
                                    "Ses salles et sous-groupes ne sont pas supprimés : ils remontent d'un niveau.") \
                    == QMessageBox.Yes:
                self.db.supprimer_groupe(cle[1])
                self.charger_salles(("g", groupe["parent_id"]) if groupe["parent_id"] else TOUS)
            return
        if not est_salle(cle):
            return
        salle = self.db.salle(cle)
        if QMessageBox.question(self, "Supprimer la salle",
                                f"Supprimer la salle « {salle['nom']} » ?\n"
                                "Ses PC ne sont pas supprimés : ils passent dans « Sans salle ».") \
                == QMessageBox.Yes:
            self.db.supprimer_salle(cle)
            self.charger_salles(("g", salle["groupe_id"]) if salle["groupe_id"] else TOUS)

    def deplacer_dans_arbre(self, cle, cible):
        """Glisser-deposer : salle ou groupe `cle` deplace dans le groupe `cible` (None = racine)."""
        groupe_id = cible[1] if est_groupe(cible) else None
        try:
            if est_groupe(cle):
                if groupe_id == cle[1]:
                    return
                self.db.modifier_groupe(cle[1], parent_id=groupe_id)
            elif est_salle(cle):
                self.db.modifier_salle(cle, groupe_id=groupe_id)
        except ValueError as e:
            QMessageBox.warning(self, "Déplacer", str(e))
        self.charger_salles(cle)

    def _nouvelle_table(self, colonnes, largeurs, extensible):
        t = QTableWidget(0, len(colonnes))
        t.setHorizontalHeaderLabels(colonnes)
        t.setSelectionBehavior(QAbstractItemView.SelectRows)
        t.setEditTriggers(QAbstractItemView.NoEditTriggers)
        t.setAlternatingRowColors(True)
        t.verticalHeader().hide()
        t.setSortingEnabled(True)
        en_tete = t.horizontalHeader()
        en_tete.setSectionResizeMode(QHeaderView.Interactive)
        en_tete.setSectionResizeMode(extensible, QHeaderView.Stretch)
        for col, largeur in largeurs.items():
            t.setColumnWidth(col, largeur)
        t.doubleClicked.connect(lambda idx, t=t: self._double_clic(t, idx))
        t.setContextMenuPolicy(Qt.CustomContextMenu)
        t.customContextMenuRequested.connect(self._menu_contextuel)
        t.itemSelectionChanged.connect(self._maj_compte)
        return t

    def table_active(self):
        """Tableau de PC de l'onglet affiche ; None pour l'onglet Maintenance (tableau de tickets)."""
        if not hasattr(self, "onglets"):
            return self.table
        i = self.onglets.currentIndex()
        return self.tables[i] if i < len(self.tables) else None

    def _perimetre(self):
        """PC affiches et salles concernees par la selection de l'arbre (None = tout le parc)."""
        cle = self.salle_courante()
        if cle is TOUS:
            salles = None
        elif est_groupe(cle):
            salles = set(self.db.salles_du_groupe(cle[1]))
        elif est_salle(cle):
            salles = {cle}
        else:
            salles = set()
        return self.pcs_par_id, salles

    def signaler_panne(self):
        pcs = self.db.pcs_par_ids(self.pcs_selectionnes())
        if pcs:
            self.onglet_maint.nouveau(pcs=pcs)

    def nouveau_ticket(self):
        cle = self.salle_courante()
        self.onglet_maint.nouveau(salle_id=cle if est_salle(cle) else None)

    def _double_clic(self, table, index):
        if table is self.table_salle and index.column() == S_DOTATION:
            return   # edition de l'annee de dotation
        self.fiche_pc()

    # ====================================================================== PC
    def remplir_table(self):
        pcs = self.db.pcs(self.salle_courante())
        selection = set(self.pcs_selectionnes())
        maintenance = self.db.maintenance_par_pc()
        for pc in pcs:
            pc["maintenance"] = maintenance.get(pc["id"])
        self.pcs_par_id = {pc["id"]: pc for pc in pcs}
        self._etat_synchro = self.synchro_perimee()
        self._remplissage = True
        for table in self.tables:
            table.setSortingEnabled(False)
            table.clearContents()
            table.setRowCount(len(pcs))
            self.lignes_tables[table] = {}
        for i, pc in enumerate(pcs):
            self._remplir_controle(i, pc)
            self._remplir_salle(i, pc)
            self._remplir_inventaire(i, pc)
        for table in self.tables:
            table.setSortingEnabled(True)
            if selection:   # conserver la selection lors d'un rafraichissement
                table.blockSignals(True)
                for pc_id in selection & self.lignes_tables[table].keys():
                    table.selectRow(self.lignes_tables[table][pc_id].row())
                table.blockSignals(False)
        self._remplissage = False
        self.lignes = self.lignes_tables[self.table]
        self.appliquer_filtre()

    def _ligne(self, table, i, pc, valeurs):
        for col, v in enumerate(valeurs):
            item = QTableWidgetItem(v)
            if table is not self.table_salle or col != S_DOTATION:
                item.setFlags(item.flags() & ~Qt.ItemIsEditable)
            table.setItem(i, col, item)
        item = table.item(i, 0)
        item.setData(Qt.UserRole, pc["id"])
        self.lignes_tables[table][pc["id"]] = item

    def _remplir_controle(self, i, pc):
        t = self.table
        self._ligne(t, i, pc, [pc["nom"], "", pc["etat"], wapt.libelle_serveur(pc),
                               pc["wapt_version"], pc["dernier_resultat"], pc["ip"], pc["mac"], pc["derniere_vue"]])
        self._colorer(i, C_ETAT, COULEURS_ETAT.get(pc["etat"]), t)
        perimee, date_synchro = self._etat_synchro   # calcule une fois par remplir_table
        infos_wapt = "\n".join(x for x in (
            pc["wapt_detail"], f"Dernière remontée : {pc['wapt_vu']}" if pc["wapt_vu"] else "",
            " – ".join(x for x in (pc["fabricant"], pc["modele"], pc["cpu"], pc["ram"]) if x)) if x)
        if perimee:   # donnees du serveur WAPT anciennes : grisees, avec leur date
            item = t.item(i, C_WAPT)
            item.setText(f"{item.text()} (au {date_synchro[8:10]}/{date_synchro[5:7]})" if date_synchro
                         else f"{item.text()} (jamais synchronisé)")
            self._colorer(i, C_WAPT, "#9e9e9e", t)
            infos_wapt = (f"⚠ Synchronisation avec le serveur WAPT arrêtée : données du {date_synchro[:16]}"
                          if date_synchro else "⚠ Jamais synchronisé avec le serveur WAPT") + \
                ("\n" + infos_wapt if infos_wapt else "")
        else:
            self._colorer(i, C_WAPT, COULEURS_WAPT.get(pc["wapt_statut"]), t)
        t.item(i, C_WAPT).setToolTip(infos_wapt)
        self._version_wapt(t, i, C_WVER, pc)
        self._etat_station(i, pc)
        if pc["id"] in self.taches:
            texte, statut = self.taches[pc["id"]]
            t.item(i, C_TACHE).setText(texte)
            self._colorer(i, C_TACHE, COULEURS_STATUT.get(statut), t)

    def _remplir_salle(self, i, pc):
        t = self.table_salle
        client, couleur = client_wapt_libelle(pc)
        maint, couleur_maint = libelle_maintenance(pc["maintenance"])
        self._ligne(t, i, pc, [pc["nom"], pc["etat"], client, pc["wapt_version"], pc["annee_dotation"], version_windows(pc["os"]),
                               maint])
        self._colorer(i, S_ETAT, COULEURS_ETAT.get(pc["etat"]), t)
        self._colorer(i, S_WAPT, couleur, t)
        self._version_wapt(t, i, S_WVER, pc)
        self._colorer(i, S_MAINT, couleur_maint, t)
        t.item(i, S_MAINT).setToolTip("Onglet Maintenance pour le détail ; clic droit → « Signaler une panne »")
        if pc["wapt_detail"]:
            t.item(i, S_WAPT).setToolTip(pc["wapt_detail"])
        t.item(i, S_WIN).setToolTip(pc["os"])
        t.item(i, S_DOTATION).setToolTip("Double-clic pour saisir l'année (ou clic droit sur plusieurs PC)")

    def _remplir_inventaire(self, i, pc):
        t = self.table_inventaire
        self._ligne(t, i, pc, [pc["nom"], pc["fabricant"], pc["modele"], pc["numero_serie"], pc["cpu"], pc["ram"],
                               pc["os"], version_windows(pc["os"]), pc["ip"], pc["mac"],
                               wapt.libelle_serveur(pc), pc["wapt_detail"], pc["wapt_vu"]])
        self._colorer(i, I_STATUT, COULEURS_WAPT.get(pc["wapt_statut"]), t)
        t.item(i, I_DETAIL).setToolTip(pc["wapt_detail"])
        t.item(i, I_CPU).setToolTip(pc["cpu"])

    def _etat_station(self, ligne, pc):
        """Colonne 'État' : OK ou Pb, memes criteres que le compteur rouge des salles ; details en infobulle."""
        item = self.table.item(ligne, C_PB)
        if item is None:
            return
        nom = pc["nom_reseau"]
        pbs = wapt.problemes(pc, self.version_serveur)
        if pbs:
            texte, couleur = "Pb", COULEUR_ALERTE
            resume = [f"{len(pbs)} problème(s) :"] + [f"• {p}" for p in pbs]
        elif pc["salle_id"] is None:
            texte, couleur = "", None
            resume = ["Station sans salle : problèmes non vérifiés"]
        else:
            texte, couleur = "OK", "#1a7f37"
            resume = ["Aucun problème"]
        item.setText(texte)
        self._colorer(ligne, C_PB, couleur, self.table)
        infos = resume + ["", f"Nom dans l'application : {pc['nom']}",
                 f"Nom sur le réseau : {nom} ({pc['nom_reseau_source']}, le {pc['nom_verifie'][:16]})" if nom
                 else "Nom sur le réseau : pas encore vérifié (PC éteint depuis l'ouverture de la page)",
                 f"Nom dans WAPT : {pc['wapt_nom'] or '—'}"]
        infos.append(f"MAC enregistrée(s) : {', '.join(corrections.macs_pc(pc)) or '—'}")
        if pc["mac_reseau"]:
            infos.append(f"MAC de la carte qui répond : {pc['mac_reseau']}")
        if pc["wapt_macs"]:
            infos.append(f"Cartes connues de WAPT : {pc['wapt_macs'].replace(',', ', ')}")
        item.setToolTip("\n".join(infos))

    def _version_wapt(self, table, ligne, col, pc):
        """Colonne 'Version WAPT' (lue directement sur le poste)."""
        item = table.item(ligne, col)
        if item is None:
            return
        texte, couleur = libelle_version(pc, self.version_serveur)
        item.setText(texte)
        self._colorer(ligne, col, couleur, table)
        infos = [f"Lue sur le poste le {pc['wapt_verifie']}" if pc["wapt_verifie"] else
                 "Pas encore lue : PC éteint depuis l'ouverture de la page"]
        infos.append(f"Version de l'agent sur le serveur WAPT : {self.version_serveur}" if self.version_serveur
                     else "Version du serveur WAPT inconnue (serveur injoignable ?)")
        item.setToolTip("\n".join(infos))

    def _colorer(self, ligne, col, couleur, table=None):
        item = (table or self.table).item(ligne, col)
        if item is not None:
            item.setForeground(QBrush(QColor(couleur)) if couleur else QBrush())

    def _dotation_modifiee(self, item):
        if self._remplissage or item.column() != S_DOTATION:
            return
        pc_id = self.table_salle.item(item.row(), S_NOM).data(Qt.UserRole)
        annee = item.text().strip()
        if annee and not re.fullmatch(r"(19|20)\d\d", annee):
            QMessageBox.warning(self, "Année de dotation", "Saisissez une année sur 4 chiffres (ex. 2021).")
            annee = self.pcs_par_id.get(pc_id, {}).get("annee_dotation", "")
            self._remplissage = True
            item.setText(annee)
            self._remplissage = False
            return
        self.db.modifier_pc(pc_id, annee_dotation=annee)
        if pc_id in self.pcs_par_id:
            self.pcs_par_id[pc_id]["annee_dotation"] = annee
        self._maj_resume_salle()

    def saisir_dotation(self):
        ids = self.pcs_selectionnes()
        if not ids:
            return
        annee, ok = QInputDialog.getText(self, "Année de dotation",
                                         f"Année de dotation des {len(ids)} PC sélectionnés\n(vide pour effacer) :")
        annee = annee.strip()
        if not ok:
            return
        if annee and not re.fullmatch(r"(19|20)\d\d", annee):
            QMessageBox.warning(self, "Année de dotation", "Saisissez une année sur 4 chiffres (ex. 2021).")
            return
        for pc_id in ids:
            self.db.modifier_pc(pc_id, annee_dotation=annee)
        self.remplir_table()

    def appliquer_filtre(self):
        texte = self.filtre.text().strip().lower()
        garder = FILTRES[self.filtre_rapide.currentText()]
        visibles = set()
        for pc_id, pc in self.pcs_par_id.items():
            contenu = " ".join(str(pc[k]).lower() for k in (
                "nom", "etat", "utilisateur", "ip", "mac", "modele", "os", "wapt_detail", "cpu", "ram", "fabricant",
                "numero_serie", "notes", "annee_dotation", "wapt_version"))
            contenu += " " + " ".join(x.lower() for x in (
                wapt.libelle_serveur(pc), client_wapt_libelle(pc)[0], version_windows(pc["os"]),
                self.taches.get(pc_id, ("",))[0], libelle_maintenance(pc.get("maintenance"))[0]))
            if (not texte or texte in contenu) and garder(pc):
                visibles.add(pc_id)
        for table in self.tables:
            for i in range(table.rowCount()):
                table.setRowHidden(i, table.item(i, 0).data(Qt.UserRole) not in visibles)
        self.onglet_maint.filtrer(texte)
        self._maj_resume_salle()
        self._maj_compte()

    def _maj_resume_salle(self):
        """Bilan des PC affiches : client WAPT, versions de Windows, annees de dotation."""
        pcs = [self.pcs_par_id[i] for i in self.pcs_affiches(self.table_salle) if i in self.pcs_par_id]
        if not pcs:
            self.lbl_resume_salle.setText("")
            return

        def bilan(valeurs):
            return ", ".join(f"{v} : {n}" for v, n in Counter(valeurs).most_common())

        self.lbl_resume_salle.setText(
            f"<b>{len(pcs)} PC</b> · <b>Client WAPT</b> – {bilan(client_wapt_libelle(p)[0] for p in pcs)}"
            f"<br><b>Version WAPT (poste)</b> – "
            f"{bilan(libelle_version(p, self.version_serveur)[0] or 'non lue' for p in pcs)}"
            f"<br><b>Windows</b> – {bilan(version_windows(p['os']) or 'inconnue' for p in pcs)}"
            f"<br><b>Dotation</b> – {bilan(p['annee_dotation'] or 'non renseignée' for p in pcs)}"
            f"<br><b>Maintenance</b> – {sum(1 for p in pcs if p['maintenance'] and p['maintenance'][1])} PC hors service, "
            f"{sum(p['maintenance'][0] for p in pcs if p['maintenance'])} ticket(s) non résolu(s) sur ces PC")

    def _maj_compte(self):
        if self._remplissage:   # tableau en cours de remplissage : recalcule a la fin
            return
        t = self.table_active()
        if t is None:
            self.lbl_compte.setText(self.onglet_maint.lbl.text())
            return
        visibles = [r for r in range(t.rowCount()) if not t.isRowHidden(r)]
        allumes = sum(1 for r in visibles
                      if self.pcs_par_id.get(t.item(r, 0).data(Qt.UserRole), {}).get("etat") == ALLUME)
        sel = len(self.pcs_selectionnes())
        self.lbl_compte.setText(f"{len(visibles)} PC · {allumes} allumé(s)" + (f" · {sel} sélectionné(s)" if sel else ""))

    def pcs_selectionnes(self):
        t = self.table_active()
        if t is None:
            return self.onglet_maint.pcs_selectionnes()
        lignes = {idx.row() for idx in t.selectionModel().selectedRows()}
        return [t.item(r, 0).data(Qt.UserRole) for r in sorted(lignes) if not t.isRowHidden(r)]

    def pcs_affiches(self, table=None):
        t = table or self.table_active()
        if t is None:
            return self.onglet_maint.pcs_affiches()
        return [t.item(r, 0).data(Qt.UserRole) for r in range(t.rowCount()) if not t.isRowHidden(r)]

    def maj_pc(self, pc_id, champs):
        if "salle_id" in champs:
            self.salles_a_recharger = True
        if "tache" in champs:
            self.taches[pc_id] = (champs["tache"], champs.get("statut", ""))
            for tache in self.en_cours.values():
                if pc_id in tache["pcs"]:
                    tache["etats"][pc_id] = (champs.get("statut", ""), champs["tache"])
        if pc_id in self.pcs_par_id:
            self.pcs_par_id[pc_id].update({k: v for k, v in champs.items() if k in self.pcs_par_id[pc_id]})
        item = self.lignes_tables[self.table].get(pc_id)
        if item is not None:
            ligne = item.row()
            correspondance = {"etat": C_ETAT, "tache": C_TACHE, "ip": C_IP,
                              "derniere_vue": C_VUE}
            for cle, col in correspondance.items():
                if cle in champs:
                    self.table.item(ligne, col).setText(champs[cle])
            if "etat" in champs:
                self._colorer(ligne, C_ETAT, COULEURS_ETAT.get(champs["etat"]))
            if "statut" in champs:
                self._colorer(ligne, C_TACHE, COULEURS_STATUT.get(champs["statut"]))
        if champs.keys() & {"nom_reseau", "mac_reseau", "wapt_version"} and pc_id in self.pcs_par_id:
            item = self.lignes_tables[self.table].get(pc_id)
            if item is not None:
                self._remplissage = True
                self._etat_station(item.row(), self.pcs_par_id[pc_id])
                self._remplissage = False
        if "wapt_version" in champs and pc_id in self.pcs_par_id:
            for table, col in ((self.table, C_WVER), (self.table_salle, S_WVER)):
                item = self.lignes_tables[table].get(pc_id)
                if item is not None:
                    self._remplissage = True
                    self._version_wapt(table, item.row(), col, self.pcs_par_id[pc_id])
                    self._remplissage = False
        item = self.lignes_tables[self.table_salle].get(pc_id)
        if item is not None and "etat" in champs:
            self._remplissage = True
            self.table_salle.item(item.row(), S_ETAT).setText(champs["etat"])
            self._colorer(item.row(), S_ETAT, COULEURS_ETAT.get(champs["etat"]), self.table_salle)
            self._remplissage = False
        item = self.lignes_tables[self.table_inventaire].get(pc_id)
        if item is not None and "ip" in champs:
            self.table_inventaire.item(item.row(), I_IP).setText(champs["ip"])

    def fiche_pc(self):
        ids = self.pcs_selectionnes()
        if not ids:
            return
        client = self.client_wapt if self.client_wapt() else None
        PcDialog(self.db, self.db.pc(ids[0]), parent=self, client_wapt=client).exec()
        # rafraichir meme si la fiche est fermee sans enregistrer (tickets crees depuis la fiche)
        self.charger_salles(self.salle_courante())

    def nouveau_pc(self):
        salle = self.salle_courante()
        if PcDialog(self.db, salle_id=salle if est_salle(salle) else None, parent=self).exec():
            self.charger_salles(salle)

    def deplacer_pcs(self):
        ids = self.pcs_selectionnes()
        if not ids:
            return
        chemins = self.db.chemins()
        salles = sorted(self.db.salles(), key=lambda s: chemins.get(s["id"], s["nom"]).lower())
        noms = [chemins.get(s["id"], s["nom"]) for s in salles] + ["(aucune)"]
        nom, ok = QInputDialog.getItem(self, "Déplacer", f"Déplacer {len(ids)} PC vers la salle :", noms, 0, False)
        if not ok:
            return
        salle_id = next((s["id"] for s in salles if chemins.get(s["id"], s["nom"]) == nom), None)
        for pc_id in ids:
            self.db.modifier_pc(pc_id, salle_id=salle_id, decouvert=0)
        self.charger_salles(self.salle_courante())

    def _proposer_corrections(self, ids):
        """(corrections de nom et de MAC possibles, refus) pour ces PC, d'apres le reseau (qui fait foi)."""
        tous = self.db.query("SELECT * FROM pcs")
        choisis = self.db.pcs_par_ids(ids)
        annuaire = corrections.NomsAnnuaire()   # lu une fois, seulement pour un nom NetBIOS tronque
        propositions, refus = [], []
        for pc in choisis:
            autres = {m for p in tous if p["id"] != pc["id"]
                      for m in corrections.macs_pc(p) + [p["mac_reseau"]] if m}
            p = corrections.proposer(self.db, pc, autres, annuaire, tous)
            (refus if "refus" in p else propositions).append(p)
        supprimes = {p["supprimer"]["id"] for p in propositions if p.get("supprimer")}
        # fiche gardee d'un doublon : jamais supprimee ni modifiee par une autre proposition
        gardes = {p["doublon_de"]["id"] for p in propositions if p.get("doublon_de")}
        supprimes |= {p["pc"]["id"] for p in propositions if p["pc"]["id"] in gardes}
        refus += [{"pc": p["pc"], "refus": "doublon supprimé par le renommage d'un autre PC"}
                  for p in propositions if p["pc"]["id"] in supprimes]
        propositions = [p for p in propositions if p["pc"]["id"] not in supprimes]
        return propositions, refus

    def resoudre_problemes(self):
        """Corrige ce qui peut l'etre sur les PC selectionnes ; liste ce qui reste a faire a la main."""
        ids = self.pcs_selectionnes()
        maintenance = self.db.maintenance_par_pc()
        pbs = {}
        for pc in self.db.pcs_par_ids(ids):
            pc["maintenance"] = maintenance.get(pc["id"])
            types = wapt.problemes_types(pc, self.version_serveur)
            if types:
                pbs[pc["id"]] = (pc, types)
        if not pbs:
            QMessageBox.information(self, "Résoudre les problèmes",
                                    "Aucun problème connu sur les PC sélectionnés.\n"
                                    "(les PC sans salle ne sont pas vérifiés)")
            return

        ids_nom = [i for i, (_, types) in pbs.items() if any(t == "nom" for t, _ in types)]
        propositions, refus = self._proposer_corrections(ids_nom) if ids_nom else ([], [])
        corriges = {p["pc"]["id"]: p for p in propositions}
        refuses = {p["pc"]["id"]: p["refus"] for p in refus}
        a_traiter, auto, manuel = {}, [], []
        for pc_id, (pc, types) in pbs.items():
            solutions = []
            if pc_id in corriges:
                solutions.append(("supprimer la fiche (" if corriges[pc_id].get("doublon_de") else
                                  "corriger la fiche (") + "; ".join(corriges[pc_id]["motifs"]) + ")")
            if corriges.get(pc_id, {}).get("doublon_de"):   # fiche supprimee : rien a lancer
                auto.append(f"• {pc['nom']} : {solutions[0]}")
                continue
            # Nom qui mene a une autre machine : ne rien lancer, l'action se ferait sur cette autre machine
            reseau = wapt.nom_court(pc["nom_reseau"])
            autre = bool(reseau) and reseau[:15] != wapt.nom_court(pc["nom"])[:15] and pc_id not in corriges
            faisables = [t for t, _ in types if t in SOLUTIONS]
            if corriges.get(pc_id, {}).get("renomme"):   # se redeclarer sur WAPT sous le nouveau nom
                faisables = [t for t in faisables if t != "nom_wapt"] + ["renomme"]
            if faisables and not autre:
                a_traiter[pc_id] = faisables
                solutions += [SOLUTIONS[t] for t in faisables]
            if solutions:
                auto.append(f"• {pc['nom']} : {', '.join(solutions)}")
            if autre:
                manuel.append(f"• {pc['nom']} : ce nom mène à la machine {pc['nom_reseau']}, aucune action lancée")
            else:
                manuel += [f"• {pc['nom']} : {texte}" + (f" – {refuses[pc_id]}" if t == "nom" else "")
                           for t, texte in types if t not in SOLUTIONS and not (t == "nom" and pc_id in corriges)]

        details = "\n".join(auto + ([""] if auto and manuel else []) + (["À traiter à la main :"] + manuel if manuel else []))
        if not auto:
            boite = QMessageBox(QMessageBox.Information, "Résoudre les problèmes",
                                "Aucun de ces problèmes ne peut être résolu automatiquement.\n\n"
                                + "\n".join(manuel[:15]), QMessageBox.Ok, self)
            boite.setDetailedText(details)
            boite.exec()
            return
        n_doublons = sum(1 for p in propositions if p.get("doublon_de"))
        texte = (f"Résoudre les problèmes de {len(auto)} PC ?\n\n"
                 + (f"⚠ {n_doublons} fiche(s) en doublon seront SUPPRIMÉES (même carte réseau qu'un autre PC, "
                    "qui répond sous son nom sur le réseau).\n\n" if n_doublons else "")
                 + "\n".join(auto[:15])
                 + (f"\n… et {len(auto) - 15} autre(s), voir les détails" if len(auto) > 15 else "")
                 + (f"\n\nÀ traiter à la main : {len(manuel)} problème(s), voir les détails." if manuel else "")
                 + ("\n\nLes PC éteints seront allumés, puis éteints une fois leurs problèmes traités ;\n"
                    "les PC déjà allumés resteront allumés." if a_traiter else ""))
        boite = QMessageBox(QMessageBox.Question, "Résoudre les problèmes", texte,
                            QMessageBox.Yes | QMessageBox.No, self)
        boite.setDetailedText(details)
        if boite.exec() != QMessageBox.Yes:
            return
        if self.pcs_occupes() & set(a_traiter):
            QMessageBox.information(self, "Résoudre les problèmes",
                                    "Une tâche est déjà en cours sur ces PC (par exemple l'actualisation automatique).\n"
                                    "Rien n'a été lancé : réessayez quand elle sera terminée.")
            return
        if propositions:   # d'abord les noms : les actions s'adressent aux PC par leur nom
            for m in corrections.appliquer(self.db, propositions, "Résolution des problèmes (réseau)"):
                self.journaliser(m)
            self.charger_salles(self.salle_courante())
        if a_traiter:
            self.lancer_action("resoudre", list(a_traiter), problemes=a_traiter)

    def corriger_reseau(self):
        """Corrige nom et MAC des PC selectionnes d'apres le reseau ; propose la suppression des doublons."""
        ids = self.pcs_selectionnes()
        if not ids:
            return
        propositions, refus = self._proposer_corrections(ids)
        details = [(f"• {p['pc']['nom']} : SUPPRIMÉ" if p.get("doublon_de") else
                     f"• {p['pc']['nom']} → {','.join([p['nom'], *p['macs']])}") + "\n    " + "; ".join(p["motifs"])
                   for p in propositions]
        n_doublons = sum(1 for p in propositions if p.get("doublon_de"))
        ignores = [f"• {p['pc']['nom']} : {p['refus']}" for p in refus]
        if not propositions:
            QMessageBox.information(self, "Corriger nom et MAC", "Aucune modification à faire.\n\n"
                                    + "\n".join(ignores[:40]))
            return
        texte = (f"Corriger {len(propositions)} PC dans le parc ? "
                 "(les anciennes valeurs restent dans l'historique des modifications)\n\n"
                 + (f"Dont {n_doublons} doublon(s) à SUPPRIMER : même carte réseau qu'un autre PC, qui répond "
                    "sous son nom sur le réseau (voir les détails).\n\n" if n_doublons else "")
                 + "Le réseau fait foi : nom et MAC donnés par la machine elle-même (NetBIOS, à la dernière "
                 "actualisation). WAPT n'est pas utilisé."
                 + self._texte_redeclarer(propositions))
        boite = QMessageBox(QMessageBox.Question, "Corriger nom et MAC", texte,
                            QMessageBox.Yes | QMessageBox.No, self)
        boite.setDetailedText("\n".join(details + ([""] + ["Non modifiés :"] + ignores if ignores else [])))
        if boite.exec() != QMessageBox.Yes:
            return
        for m in corrections.appliquer(self.db, propositions, "Correction d'après le réseau"):
            self.journaliser(m)
        for p in refus:
            self.journaliser(f"[{p['pc']['nom']}] non corrigé : {p['refus']}")
        self.charger_salles(self.salle_courante())
        self._redeclarer(propositions)

    @staticmethod
    def _texte_redeclarer(propositions):
        n = sum(1 for p in propositions if p.get("renomme"))
        return (f"\n\nPuis, pour les {n} PC renommé(s) : configuration WAPT relancée pour qu'ils se "
                "redéclarent sur le serveur WAPT sous leur nouveau nom (les PC éteints seront allumés le temps "
                "de l'opération, puis éteints).") if n else ""

    def _redeclarer(self, propositions):
        """PC renommes : relance la configuration WAPT pour qu'ils se redeclarent sous leur nouveau nom."""
        ids = [p["pc"]["id"] for p in propositions if p.get("renomme")]
        if ids:
            self.lancer_action("resoudre", ids, problemes={i: ["renomme"] for i in ids})

    def supprimer_pcs(self):
        ids = self.pcs_selectionnes()
        if ids and QMessageBox.question(
                self, "Supprimer", f"Supprimer {len(ids)} PC du parc, et l'historique de leurs actions ?\n"
                "L'historique des modifications est conservé.") == QMessageBox.Yes:
            for pc_id in ids:
                self.db.supprimer_pc(pc_id)
            self.charger_salles(self.salle_courante())

    # ================================================================ actions
    def obtenir_mdp(self):
        if self.motdepasse:
            return self.motdepasse
        utilisateur = self.db.params()["utilisateur"]
        mdp = mdp_enregistre(utilisateur)
        if not mdp:
            mdp, ok = QInputDialog.getText(self, "Mot de passe", f"Mot de passe de {utilisateur} :",
                                           QLineEdit.Password)
            if not ok or not mdp:
                return None
        self.motdepasse = mdp
        return mdp

    def pcs_occupes(self):
        return {pc_id for t in self.en_cours.values() for pc_id in t["pcs"]}

    def lancer_action(self, id_action, pc_ids=None, silencieux=False, problemes=None):
        action = ACTIONS[id_action]
        if pc_ids is None:
            pc_ids = self.pcs_selectionnes()
            if not pc_ids:
                pc_ids = self.pcs_affiches()
                if pc_ids and action.historiser and not action.confirmation and \
                        QMessageBox.question(self, action.libelle,
                                             f"Aucun PC sélectionné.\nAppliquer « {action.libelle} » "
                                             f"aux {len(pc_ids)} PC affichés ?") != QMessageBox.Yes:
                    return
        occupes = self.pcs_occupes()
        pcs = self.db.pcs_par_ids([i for i in pc_ids if i not in occupes])
        if not pcs:
            if not silencieux and pc_ids:
                self.lbl_etat.setText(f"{action.libelle} : PC déjà occupé(s) par une tâche en cours")
            return
        if not silencieux and len(pcs) < len(pc_ids):
            self.journaliser(f"{action.libelle} : {len(pc_ids) - len(pcs)} PC ignoré(s), "
                             "déjà occupé(s) par une tâche en cours")

        valeur = ""
        if action.parametre:
            valeur, ok = QInputDialog.getText(self, action.libelle, action.parametre)
            if not ok or not valeur.strip():
                return
        if action.confirmation and not silencieux:
            texte = action.confirmation.format(n=len(pcs))
            if len(pcs) <= 5:
                texte += "\n\n" + ", ".join(p["nom"] for p in pcs)
            if QMessageBox.question(self, action.libelle, texte) != QMessageBox.Yes:
                return
        mdp = ""
        if action.psexec:
            mdp = self.obtenir_mdp()
            if mdp is None:
                return
        elif id_action == "actualiser":   # lecture de la version WAPT : mot de passe connu, jamais demande
            mdp = self.motdepasse or mdp_enregistre(self.db.params()["utilisateur"]) or ""

        params = self.db.params()
        if problemes:
            params.update(problemes=problemes, version_serveur=self.version_serveur)
        if id_action == "wapt_installer" or any("agent" in types for types in (problemes or {}).values()):
            params["installeur_wapt"] = self.preparer_installeur_wapt()
            if not params["installeur_wapt"]:
                return
        ctx = Contexte(self.db, params, mdp, valeur, self.bus.log.emit, self.bus.pc.emit)
        self.numero_tache += 1
        numero = self.numero_tache
        self.en_cours[numero] = {"ctx": ctx, "libelle": f"{action.libelle} – {len(pcs)} PC",
                                 "pcs": {p["id"] for p in pcs}, "fait": 0, "total": len(pcs),
                                 "synchro": id_action == "resoudre",   # relire l'etat WAPT a la fin
                                 "debut": time.monotonic(), "noms": {p["id"]: p["nom"] for p in pcs},
                                 "etats": {}, "afficher": action.afficher_tache}   # panneau "Taches en cours"
        self.derniere_actualisation = time.monotonic()
        self._maj_taches()
        if not silencieux:
            self.journaliser(f"===== {action.libelle} sur {len(pcs)} PC =====")
        paralleles = 64 if id_action in ("actualiser", "sessions") else int(params["parallelisme"])

        def travail():
            try:
                resume = executer(action, pcs, ctx, lambda f, t: self.bus.progression.emit(numero, f, t),
                                  paralleles)
                self.bus.fini.emit(numero, "" if silencieux else f"{action.libelle} terminé – {resume}")
            except Exception as e:
                self.bus.fini.emit(numero, f"{action.libelle} : erreur inattendue – {e!r}")

        threading.Thread(target=travail, daemon=True).start()

    def preparer_installeur_wapt(self):
        """Chemin de l'installeur WAPT a deployer, ou None (abandon).
        Par defaut : l'agent du serveur WAPT (deja configure pour ce serveur), telecharge dans 'donnees'
        et retelecharge seulement s'il a change sur le serveur. Un fichier impose dans les parametres l'emporte."""
        params = self.db.params()
        impose = params["installeur_wapt"]
        if impose:
            if os.path.isfile(impose):
                return impose
            QMessageBox.warning(self, "Installer WAPT", f"Installeur introuvable :\n{impose}\n\n"
                                "Corrigez-le dans Fichier → Paramètres, ou videz le champ pour utiliser "
                                "l'agent du serveur WAPT.")
            return None
        url = wapt.url_agent(params)
        attente = QProgressDialog(f"Vérification de l'agent WAPT sur le serveur…\n{url}", "Annuler", 0, 100, self)
        attente.setWindowTitle("Installeur WAPT")
        attente.setWindowModality(Qt.WindowModal)
        attente.setMinimumDuration(500)

        def progression(recu, total):
            attente.setValue(int(recu * 100 / total) if total else 0)
            attente.setLabelText(f"Téléchargement de {url}…\n{recu / 1e6:.1f} Mo"
                                 + (f" / {total / 1e6:.1f} Mo" if total else ""))
            QApplication.processEvents()

        try:
            chemin, message = wapt.agent_serveur(params, progression, attente.wasCanceled)
        except InterruptedError:
            return None
        except wapt.ErreurWapt as e:
            attente.close()
            QMessageBox.warning(self, "Installer WAPT", str(e))
            return None
        finally:
            attente.close()
        if message:
            self.journaliser(message)
        self.version_serveur_recue(wapt.version_agent(chemin), "")
        return str(chemin)

    # ------------------------------------------------- version de l'agent du serveur
    def maj_version_serveur(self):
        """En tache de fond : version de l'agent distribue par le serveur WAPT (reference des postes)."""
        if self.agent_en_cours or self.db.params()["installeur_wapt"]:
            return
        self.agent_en_cours = True
        self.debut_agent = time.monotonic()
        params = self.db.params()

        def travail():
            try:
                chemin, message = wapt.agent_serveur(params)
                self.bus.agent.emit(wapt.version_agent(chemin), message)
            except Exception as e:
                self.bus.agent.emit("", str(e))

        threading.Thread(target=travail, daemon=True).start()

    def version_serveur_recue(self, version, erreur):
        self.agent_en_cours = False
        if erreur:
            self.journaliser(f"Agent WAPT du serveur : {erreur}".replace("\n\n", " – ").replace("\n", " "))
        if version and version != self.version_serveur:
            self.version_serveur = VERSION_SERVEUR[0] = version
            self.db.set_params({"wapt_version_serveur": version})
            self.journaliser(f"Version de l'agent WAPT sur le serveur : {version}")
            self.remplir_table()
            self.maj_alertes_arbre()

    def annuler(self):
        a_annuler = [t for t in self.en_cours.values() if not t["ctx"].cancel.is_set()]
        for t in a_annuler:
            t["ctx"].cancel.set()
        if a_annuler:
            self.lbl_etat.setText("Annulation en cours…")
            self.journaliser(f"Annulation demandée ({len(a_annuler)} tâche(s)).")

    def _maj_taches(self, texte=None):
        """Barre d'etat : taches en cours et progression cumulee."""
        taches = list(self.en_cours.values())
        self.a_annuler.setEnabled(bool(taches))
        self.a_annuler.setText("Annuler les tâches" if len(taches) > 1 else "Annuler la tâche")
        self.progression.setVisible(bool(taches))
        if taches:
            self.progression.setMaximum(max(1, sum(t["total"] for t in taches)))
            self.progression.setValue(sum(t["fait"] for t in taches))
            self.lbl_etat.setText(" | ".join(t["libelle"] for t in taches))
        elif texte is not None:
            self.lbl_etat.setText(texte or "Prêt")

    def _nb_taches(self):
        return len(self.en_cours) + sum((self.exploration_en_cours, self.synchro_en_cours, self.agent_en_cours))

    def _maj_bouton_taches(self):
        n = self._nb_taches()
        self.bt_taches.setText(f"▲ Tâches en cours : {n}" if n else "Tâches en cours : aucune")
        police = self.bt_taches.font()
        police.setBold(bool(n))
        self.bt_taches.setFont(police)

    def _basculer_taches(self):
        if self.panneau_taches.isVisible():
            self.panneau_taches.hide()
        else:
            self.panneau_taches.afficher(self.bt_taches)
            self.bt_taches.setChecked(True)

    def maj_progression(self, numero, fait, total):
        if numero in self.en_cours:
            self.en_cours[numero].update(fait=fait, total=total)
            self._maj_taches()
        self._maj_compte()

    def tache_finie(self, numero, resume):
        tache = self.en_cours.pop(numero, None)
        if getattr(self, "salles_a_recharger", False):
            self.salles_a_recharger = False
            self.charger_salles(self.salle_courante())   # PC sortis d'une salle (WAPT desinstalle)
        else:
            self.maj_alertes_arbre()
        self._maj_taches(resume)
        if resume:
            self.journaliser(resume)
        if self.fermer_apres and not self.en_cours:
            self.close()
        elif tache and tache["synchro"]:
            self.lancer_synchro(manuelle=False)

    def _minuteur(self):
        params = self.db.params()
        minutes = int(params["auto_actualisation"])
        if minutes and not self.en_cours and time.monotonic() - self.derniere_actualisation >= minutes * 60:
            ids = self.pcs_affiches()
            if ids:
                self.lancer_action("actualiser", ids, silencieux=True)
        if int(params["exploration_intervalle"]) and time.monotonic() >= self.prochaine_exploration:
            self.lancer_exploration()
        if int(params["wapt_intervalle"]) and time.monotonic() >= self.prochaine_synchro:
            self.lancer_synchro(manuelle=False)

    # ================================================================ exploration
    def explorer_maintenant(self):
        self.proposer_renommes = True    # les PC renommes seront proposes a la fin
        self.lancer_exploration()

    def lancer_exploration(self):
        """Exploration en tache de fond, independante des actions (ne les bloque pas)."""
        if self.exploration_en_cours:
            return
        self.exploration_en_cours = True
        self.debut_exploration = time.monotonic()
        self.lbl_exploration.setText("Exploration du réseau : en cours…")
        plages = self.db.params()["exploration_plages"]

        def travail():
            try:
                stats = exploration.explorer(self.db, plages, self.stop_exploration, self.bus.pc.emit)
                self.bus.exploration.emit(stats)
            except Exception as e:
                self.bus.exploration.emit(f"{e}")

        threading.Thread(target=travail, daemon=True).start()

    def exploration_finie(self, stats):
        self.exploration_en_cours = False
        intervalle = int(self.db.params()["exploration_intervalle"])
        self.prochaine_exploration = time.monotonic() + max(intervalle, 1) * 60
        heure = datetime.now().strftime("%H:%M")
        proposer, self.proposer_renommes = self.proposer_renommes, False
        if stats is None:
            return
        if isinstance(stats, str):
            self.lbl_exploration.setText(f"Exploration du réseau : erreur à {heure}")
            self.journaliser(f"Exploration du réseau : erreur – {stats}")
            return
        self.lbl_exploration.setText(f"Exploration à {heure} : {stats['trouves']} machines, "
                                     f"{stats['nouveaux']} nouvelle(s)"
                                     + (f", {len(stats['renommes'])} renommée(s)" if stats["renommes"] else ""))
        self.lbl_exploration.setToolTip(
            f"Plage : {stats['plages']}\nPC des salles vus : {stats['connus']}\n"
            f"Machines non rangées vues : {stats['decouverts']} (+ {stats['nouveaux']} nouvelles)\n"
            f"Rangées dans « {SALLE_OBSOLETE} » (non vues depuis 4 mois ou jamais vues) : {stats['obsoletes']}\n"
            f"Revues et sorties de « {SALLE_OBSOLETE} » : {stats['revenus']}\n"
            + (f"Prochaine dans {intervalle} min" if intervalle else "Exploration automatique désactivée"))
        if stats["nouveaux"]:
            self.journaliser(f"Exploration du réseau : {stats['nouveaux']} nouvelle(s) machine(s) – voir "
                             "« Exploration du réseau (non classés) »")
        if stats["obsoletes"]:
            self.journaliser(f"Exploration du réseau : {stats['obsoletes']} PC non vu(s) depuis 4 mois ou jamais vu(s) rangé(s) "
                             f"dans « {SALLE_OBSOLETE} »")
        if stats["revenus"]:
            self.journaliser(f"Exploration du réseau : {stats['revenus']} PC de « {SALLE_OBSOLETE} » revu(s) sur le "
                             "réseau – remis dans « Sans salle » ou « Exploration du réseau »")
        if stats.get("non_pc"):
            detail = ", ".join(f"{n} {genre.lower()}" for genre, n in sorted(stats["non_pc"].items()))
            self.journaliser(f"Exploration du réseau : appareils non-PC rangés dans la salle « {SALLE_NON_PC} » "
                             f"({detail})")
        if stats.get("ranges_wapt"):
            self.journaliser(f"Exploration du réseau : {stats['ranges_wapt']} poste(s) équipé(s) de WAPT sans salle "
                             f"rangé(s) dans la salle « {exploration.SALLE_WAPT} » – à déplacer dans leur vraie salle")
        self.renommes = stats["renommes"]
        for r in self.renommes:
            cle = (r["pc"]["id"], r["nom"].lower())
            if cle not in self.renommes_signales:
                self.renommes_signales.add(cle)
                self.journaliser(f"[{r['pc']['nom']}] PC renommé ? Sa carte réseau {r['mac']} répond maintenant sous "
                                 f"le nom {r['nom']} ({r['ip']}) – voir le menu « PC renommés détectés… »")
        self.charger_salles(self.salle_courante())   # met a jour les compteurs (selection conservee)
        if proposer and self.renommes:
            self.traiter_renommes()

    def traiter_renommes(self):
        """Propose d'appliquer les nouveaux noms trouves par la derniere exploration."""
        propositions, refus = corrections.proposer_renommes(self.db, self.renommes)
        ignores = [f"• {r}" for r in refus]
        if not propositions:
            QMessageBox.information(self, "PC renommés", "\n".join(
                ["Aucun PC à renommer d'après la dernière exploration."] + ([""] + ignores if ignores else [])))
            return
        lignes = [f"• {p['pc']['nom']} → {p['nom']}" for p in propositions]
        texte = (f"{len(propositions)} PC répondent sous un nouveau nom (même carte réseau) :\n\n"
                 + "\n".join(lignes[:25]) + ("\n…" if len(lignes) > 25 else "")
                 + "\n\nLes renommer dans le parc ? "
                   "(salle, historique et tickets sont conservés)"
                 + self._texte_redeclarer(propositions)
                 + (f"\n\n{len(refus)} autre(s) à vérifier à la main : voir les détails." if refus else ""))
        boite = QMessageBox(QMessageBox.Question, "PC renommés", texte, QMessageBox.Yes | QMessageBox.No, self)
        boite.setDetailedText("\n".join([f"• {p['pc']['nom']} : {'; '.join(p['motifs'])}" for p in propositions]
                                        + (["", "Non modifiés :"] + ignores if ignores else [])))
        if boite.exec() != QMessageBox.Yes:
            return
        for m in corrections.appliquer(self.db, propositions, "Exploration, confirmé"):
            self.journaliser(m)
        faits = {p["pc"]["id"] for p in propositions}
        self.renommes = [r for r in self.renommes if r["pc"]["id"] not in faits]
        self.charger_salles(self.salle_courante())
        self._redeclarer(propositions)
        self.lancer_exploration()    # les machines qui portent maintenant les anciens noms peuvent etre ajoutees

    # ===================================================================== WAPT
    def client_wapt(self):
        """Client WAPT pret a l'emploi, ou None si le mot de passe WAPT n'est pas renseigne."""
        p = self.db.params()
        self.erreur_client_wapt = ""
        mdp = mdp_enregistre(cle_wapt(p["wapt_utilisateur"])) or self.mdp_wapt_session
        if not (p["wapt_url"] and p["wapt_utilisateur"] and mdp):
            return None
        mdp_cle = mdp_enregistre(cle_mdp_cle(p["wapt_cle_client"])) or self.mdp_cle_session or ""
        cle = (p["wapt_url"], p["wapt_utilisateur"], mdp, p["wapt_certificat"],
               p["wapt_cert_client"], p["wapt_cle_client"], mdp_cle)
        if getattr(self, "_client_cle", None) != cle:
            try:
                self._client, self._client_cle = wapt.ClientWapt(*cle), cle
            except wapt.ErreurWapt as e:
                self.erreur_client_wapt = str(e)
                return None
        return self._client

    def synchro_perimee(self):
        """(perimee, date de la derniere synchronisation WAPT reussie). Perimee : plus de 2 intervalles
        (au moins 1 h) sans synchronisation reussie, ou jamais."""
        params = self.db.params()
        date = params.get("wapt_derniere_synchro", "")
        if not date:   # base d'avant cette fonction : date de la remontee la plus recente
            date = self.db.query("SELECT MAX(wapt_vu) AS d FROM pcs")[0]["d"] or ""
        limite = max(2 * int(params["wapt_intervalle"] or 0), 60)
        return (not date or date < (datetime.now() - timedelta(minutes=limite)).strftime("%Y-%m-%d %H:%M:%S")), date

    def lancer_synchro(self, manuelle=True):
        """Synchronisation WAPT en tache de fond (inventaire + etat des paquets)."""
        if self.synchro_en_cours:
            return
        client = self.client_wapt()
        if client is None and self.erreur_client_wapt:
            self.synchro_finie(self.erreur_client_wapt)
            return
        if client is None:
            _, date_synchro = self.synchro_perimee()
            depuis = f" – dernière synchronisation : {date_synchro[:16]}" if date_synchro else ""
            self.lbl_wapt.setText(f"<span style='color:#c62828'>WAPT : non configuré{depuis}</span>")
            self.lbl_wapt.setToolTip("Mot de passe du compte de la console WAPT non enregistré : "
                                     "Fichier → Paramètres.")
            if not self.alerte_synchro:
                self.alerte_synchro = True
                self.journaliser(f"Synchronisation WAPT arrêtée : mot de passe du compte WAPT "
                                 f"« {self.db.params()['wapt_utilisateur']} » non enregistré "
                                 f"(Fichier → Paramètres){depuis}. La colonne WAPT est grisée.")
                self.remplir_table()
            self.prochaine_synchro = float("inf")   # reprendra apres enregistrement des parametres
            if manuelle:
                QMessageBox.information(self, "WAPT", "Renseignez d'abord le compte de la console WAPT "
                                                      "dans Fichier → Paramètres.")
            return
        self.synchro_en_cours = True
        self.debut_synchro = time.monotonic()
        self.lbl_wapt.setText("WAPT : synchronisation…")

        def travail():
            try:
                self.bus.wapt.emit(wapt.synchroniser(self.db, client, DATA_DIR / "wapt_exemple_poste.json"))
            except Exception as e:
                self.bus.wapt.emit(f"{e}")

        threading.Thread(target=travail, daemon=True).start()

    def synchro_finie(self, stats):
        self.synchro_en_cours = False
        intervalle = int(self.db.params()["wapt_intervalle"])
        self.prochaine_synchro = time.monotonic() + max(intervalle, 1) * 60
        heure = datetime.now().strftime("%H:%M")
        if isinstance(stats, str):
            self.lbl_wapt.setText(f"<span style='color:#c62828'>WAPT : erreur à {heure}</span>")
            self.lbl_wapt.setToolTip(stats)
            _, date_synchro = self.synchro_perimee()
            self.journaliser(f"Synchronisation WAPT : erreur – {stats}"
                             + (f" (dernière synchronisation réussie : {date_synchro[:16]})" if date_synchro else ""))
            self.remplir_table()
            return
        self.alerte_synchro = False
        self.db.set_params({"wapt_derniere_synchro": stats["date"]})
        alertes = []
        if stats["erreurs"]:
            alertes.append(f"<span style='color:#c62828'>{stats['erreurs']} en erreur</span>")
        if stats["a_mettre_a_jour"]:
            alertes.append(f"<span style='color:#d97706'>{stats['a_mettre_a_jour']} à mettre à jour</span>")
        self.lbl_wapt.setText(f"WAPT à {heure} : {stats['postes']} postes" +
                              (" · " + " · ".join(alertes) if alertes else ""))
        self.lbl_wapt.setToolTip(
            f"Postes WAPT associés au parc : {stats['associes']}\n"
            f"Nouveaux (ajoutés à l'Exploration du réseau) : {stats['nouveaux']}\n"
            "Filtre « WAPT : paquets en erreur » pour les voir.\n"
            + (f"Prochaine synchronisation dans {intervalle} min" if intervalle
               else "Synchronisation automatique désactivée"))
        self.journaliser(f"Synchronisation WAPT : {stats['postes']} postes, {stats['erreurs']} en erreur, "
                         f"{stats['a_mettre_a_jour']} à mettre à jour, {stats['nouveaux']} nouveau(x)")
        self.charger_salles(self.salle_courante())
        self.maj_version_serveur()

    # =================================================================== journal
    def journaliser(self, texte):
        horodatage = datetime.now().strftime("%H:%M:%S")
        lignes = texte.splitlines() or [""]
        self.journal.appendPlainText("\n".join(f"[{horodatage}] {l}" for l in lignes))
        try:
            dossier = DATA_DIR / "journaux"
            dossier.mkdir(parents=True, exist_ok=True)
            with open(dossier / f"{datetime.now():%Y-%m-%d}.log", "a", encoding="utf-8") as f:
                f.write("\n".join(f"[{horodatage}] {l}" for l in lignes) + "\n")
        except OSError:
            pass

    def exporter_journal(self):
        chemin, _ = QFileDialog.getSaveFileName(self, "Exporter le journal", "journal.txt", "Texte (*.txt)")
        if chemin:
            with open(chemin, "w", encoding="utf-8") as f:
                f.write(self.journal.toPlainText())

    # ============================================================== fichiers
    def parametres(self):
        d = ParametresDialog(self.db.params(), self)
        if not d.exec():
            return
        valeurs = d.valeurs()
        ancien_utilisateur = self.db.params()["utilisateur"]
        self.db.set_params(valeurs)
        if valeurs["utilisateur"] != ancien_utilisateur:
            self.motdepasse = None
        mdp = d.mdp.text()
        if mdp:
            self.motdepasse = mdp
            if d.memoriser.isChecked() and d.memoriser.isEnabled():
                try:
                    enregistrer_mdp(valeurs["utilisateur"], mdp)
                except Exception as e:
                    QMessageBox.warning(self, "Mot de passe", f"Enregistrement impossible : {e}")

        # Mot de passe WAPT : toujours memorise (la synchronisation automatique en a besoin)
        mdp_wapt = d.wapt_mdp.text()
        if mdp_wapt:
            self.mdp_wapt_session = mdp_wapt
            try:
                enregistrer_mdp(cle_wapt(valeurs["wapt_utilisateur"]), mdp_wapt)
            except Exception as e:
                QMessageBox.warning(self, "Mot de passe WAPT",
                                    f"Enregistrement impossible ({e}) : il sera redemandé au prochain lancement.")
        mdp_cle = d.wapt_mdp_cle.text()
        if mdp_cle:
            self.mdp_cle_session = mdp_cle
            try:
                enregistrer_mdp(cle_mdp_cle(valeurs["wapt_cle_client"]), mdp_cle)
            except Exception as e:
                QMessageBox.warning(self, "Mot de passe de la clé", f"Enregistrement impossible ({e}).")
        if not self.synchro_en_cours:   # parametres modifies : synchroniser rapidement
            self.prochaine_synchro = time.monotonic()
            QTimer.singleShot(500, self._minuteur)

    def _premier_lancement(self):
        if QMessageBox.question(self, "Bienvenue", "Le parc est vide.\nExplorer le réseau maintenant ?") \
                == QMessageBox.Yes:
            self.explorer_maintenant()

    # =============================================================== fermeture
    def closeEvent(self, event):
        if not self.en_cours:
            self.stop_exploration.set()
            event.accept()
            return
        if self.fermer_apres or QMessageBox.question(
                self, "Quitter", "Une tâche est en cours. L'annuler et quitter ?") == QMessageBox.Yes:
            self.fermer_apres = True
            self.annuler()
        event.ignore()
