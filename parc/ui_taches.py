"""Panneau "Taches en cours" : detail de chaque tache (actions sur les PC, exploration, synchronisation WAPT),
ouvert depuis le bouton de la barre d'etat."""

import time

from PySide6.QtCore import QPoint, Qt, QTimer
from PySide6.QtGui import QBrush, QColor
from PySide6.QtWidgets import (
    QHBoxLayout, QHeaderView, QLabel, QPushButton, QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget,
)

from .actions import EN_COURS

COULEURS = {"OK": "#1a7f37", "ERREUR": "#c62828", "EN COURS": "#d97706", "ANNULÉ": "#808080",
            "IGNORÉ": "#7b1fa2", "En attente": "#808080"}
ORDRE = {EN_COURS: 0, "En attente": 1}   # puis les PC termines


def duree(debut):
    s = int(time.monotonic() - debut)
    return f"{s // 3600} h {s // 60 % 60:02d} min" if s >= 3600 else f"{s // 60} min {s % 60:02d} s" if s >= 60 \
        else f"{s} s"


class PanneauTaches(QWidget):
    """Fenetre flottante (reste ouverte pendant qu'on travaille), rafraichie chaque seconde."""

    def __init__(self, fenetre):
        super().__init__(fenetre, Qt.Tool)
        self.fenetre = fenetre
        self.setWindowTitle("Tâches en cours")
        self.resize(720, 380)
        self.arbre = QTreeWidget()
        self.arbre.setColumnCount(4)
        self.arbre.setHeaderLabels(["Tâche / PC", "Avancement", "Durée", "Détail"])
        self.arbre.header().setSectionResizeMode(3, QHeaderView.Stretch)
        for col, largeur in enumerate((240, 110, 90)):
            self.arbre.setColumnWidth(col, largeur)
        self.arbre.itemSelectionChanged.connect(self._maj_bouton)
        self.lbl_vide = QLabel("Aucune tâche en cours.")
        self.bt_annuler = QPushButton("Annuler la tâche sélectionnée", enabled=False)
        self.bt_annuler.clicked.connect(self._annuler)
        bt_fermer = QPushButton("Fermer")
        bt_fermer.clicked.connect(self.hide)
        bas = QHBoxLayout()
        bas.addWidget(self.lbl_vide, 1)
        bas.addWidget(self.bt_annuler)
        bas.addWidget(bt_fermer)
        lay = QVBoxLayout(self)
        lay.addWidget(self.arbre)
        lay.addLayout(bas)
        self.ouverts = set()     # taches depliees (conservees d'un rafraichissement a l'autre)
        self.minuteur = QTimer(self, interval=1000, timeout=self.rafraichir)

    # ----------------------------------------------------------------- affichage
    def afficher(self, bouton):
        """Ouvre le panneau juste au-dessus du bouton de la barre d'etat."""
        self.rafraichir()
        coin = bouton.mapToGlobal(QPoint(bouton.width(), 0))
        self.move(max(0, coin.x() - self.width()), max(0, coin.y() - self.height() - 40))
        self.show()
        self.raise_()

    def showEvent(self, event):
        self.minuteur.start()
        super().showEvent(event)

    def hideEvent(self, event):
        self.minuteur.stop()
        self.fenetre.bt_taches.setChecked(False)
        super().hideEvent(event)

    def _ligne(self, parent, textes, couleur=None, cle=None):
        item = QTreeWidgetItem(parent, textes)
        if couleur:
            item.setForeground(1, QBrush(QColor(couleur)))
        if cle is not None:
            item.setData(0, Qt.UserRole, cle)
        for col, texte in enumerate(textes):
            if texte:
                item.setToolTip(col, texte)
        return item

    def rafraichir(self):
        f = self.fenetre
        selection = [i.data(0, Qt.UserRole) for i in self.arbre.selectedItems()]
        defilement = self.arbre.verticalScrollBar().value()
        for i in range(self.arbre.topLevelItemCount()):
            item = self.arbre.topLevelItem(i)
            (self.ouverts.add if item.isExpanded() else self.ouverts.discard)(item.data(0, Qt.UserRole))
        self.arbre.clear()

        for numero, t in sorted(f.en_cours.items()):
            annule = t["ctx"].cancel.is_set()
            haut = self._ligne(self.arbre, [t["libelle"], f"{t['fait']} / {t['total']} PC", duree(t["debut"]),
                                            "Annulation demandée…" if annule else ""],
                               COULEURS["ANNULÉ"] if annule else COULEURS[EN_COURS], numero)
            f_gras = haut.font(0)
            f_gras.setBold(True)
            haut.setFont(0, f_gras)
            etats = []
            for pc_id, nom in t["noms"].items():
                statut, texte = t["etats"].get(pc_id, ("", ""))
                if not statut and t["afficher"]:
                    statut = "En attente"
                if statut:
                    detail = texte.split(" – ", 1)[1] if " – " in texte else ""
                    etats.append((ORDRE.get(statut, 2), nom, statut, detail))
            for _, nom, statut, detail in sorted(etats):
                self._ligne(haut, [nom, statut, "", detail], COULEURS.get(statut), numero)
            if not t["afficher"]:
                self._ligne(haut, ["(détail par PC non affiché pour cette tâche)", "", "", ""])
            haut.setExpanded(numero in self.ouverts or len(f.en_cours) == 1)

        fond = [("exploration", "Exploration du réseau", f.exploration_en_cours, getattr(f, "debut_exploration", 0),
                 "Balayage ARP, puis recherche des noms (NetBIOS, annuaire, DNS)"),
                ("synchro", "Synchronisation WAPT", f.synchro_en_cours, getattr(f, "debut_synchro", 0),
                 "Inventaire et état des paquets lus sur le serveur WAPT"),
                ("agent", "Agent WAPT du serveur", f.agent_en_cours, getattr(f, "debut_agent", 0),
                 "Vérification / téléchargement de l'agent distribué par le serveur WAPT")]
        for cle, libelle, actif, debut, detail in fond:
            if actif:
                self._ligne(self.arbre, [libelle, "en cours", duree(debut) if debut else "",
                                         detail + " (tâche de fond, sans annulation)"], COULEURS[EN_COURS], cle)

        n = self.arbre.topLevelItemCount()
        self.lbl_vide.setText("Aucune tâche en cours." if not n else f"{n} tâche(s) en cours.")
        for i in range(n):
            item = self.arbre.topLevelItem(i)
            if item.data(0, Qt.UserRole) in selection:
                item.setSelected(True)
        self.arbre.verticalScrollBar().setValue(defilement)
        self._maj_bouton()

    # ------------------------------------------------------------------- annuler
    def _taches_selectionnees(self):
        return {i.data(0, Qt.UserRole) for i in self.arbre.selectedItems()
                if isinstance(i.data(0, Qt.UserRole), int) and i.data(0, Qt.UserRole) in self.fenetre.en_cours}

    def _maj_bouton(self):
        self.bt_annuler.setEnabled(any(not self.fenetre.en_cours[n]["ctx"].cancel.is_set()
                                       for n in self._taches_selectionnees()))

    def _annuler(self):
        for numero in self._taches_selectionnees():
            t = self.fenetre.en_cours[numero]
            if not t["ctx"].cancel.is_set():
                t["ctx"].cancel.set()
                self.fenetre.journaliser(f"Annulation demandée : {t['libelle']}")
        self.rafraichir()
