"""Historique des modifications du parc : renommages, deplacements, ajouts, suppressions, fiches, parametres."""

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QComboBox, QDialog, QDialogButtonBox, QHBoxLayout, QLabel, QLineEdit, QTableWidget, QTableWidgetItem, QVBoxLayout,
)

from .db import CATEGORIES_MODIFICATIONS, LIBELLES_CHAMPS

TITRES = ["Date", "Type", "Nom", "Modification", "Avant", "Après", "Origine"]
LIMITE = 2000


def table_modifications():
    table = QTableWidget(0, len(TITRES))
    table.setHorizontalHeaderLabels(TITRES)
    table.setEditTriggers(QTableWidget.NoEditTriggers)
    table.setSelectionBehavior(QTableWidget.SelectRows)
    table.setWordWrap(False)
    table.verticalHeader().hide()
    table.horizontalHeader().setStretchLastSection(True)
    return table


def remplir(table, modifications):
    table.setRowCount(len(modifications))
    for i, m in enumerate(modifications):
        valeurs = (m["date"], m["objet"], m["objet_nom"], LIBELLES_CHAMPS.get(m["champ"], m["champ"]),
                   m["avant"], m["apres"], m["origine"])
        for j, v in enumerate(valeurs):
            item = QTableWidgetItem(v.replace("\n", " "))
            item.setToolTip(v)
            table.setItem(i, j, item)
    table.resizeColumnsToContents()
    for j in range(len(TITRES)):
        table.setColumnWidth(j, min(table.columnWidth(j), 260))


class HistoriqueDialog(QDialog):
    def __init__(self, db, parent=None):
        super().__init__(parent)
        self.db = db
        self.setWindowTitle("Historique des modifications")
        self.setWindowFlag(Qt.WindowMaximizeButtonHint)
        self.resize(1150, 650)
        self.categorie = QComboBox()
        self.categorie.addItem("Toutes les modifications", "")
        for cle, (libelle, _) in CATEGORIES_MODIFICATIONS.items():
            self.categorie.addItem(libelle, cle)
        self.texte = QLineEdit(placeholderText="Rechercher (ancien ou nouveau nom, MAC, salle, date…)")
        self.texte.setClearButtonEnabled(True)
        self.compte = QLabel()
        self.table = table_modifications()
        haut = QHBoxLayout()
        haut.addWidget(self.categorie)
        haut.addWidget(self.texte, 1)
        haut.addWidget(self.compte)
        boutons = QDialogButtonBox(QDialogButtonBox.Close)
        boutons.rejected.connect(self.reject)
        lay = QVBoxLayout(self)
        lay.addLayout(haut)
        lay.addWidget(self.table)
        lay.addWidget(boutons)
        self.attente = QTimer(self, singleShot=True, interval=250)   # pas une recherche a chaque touche
        self.attente.timeout.connect(self.charger)
        self.texte.textChanged.connect(lambda _: self.attente.start())
        self.categorie.currentIndexChanged.connect(lambda _: self.charger())
        self.charger()

    def charger(self):
        lignes = self.db.modifications(categorie=self.categorie.currentData(), texte=self.texte.text().strip(),
                                       limite=LIMITE)
        remplir(self.table, lignes)
        self.compte.setText(f"{len(lignes)} modification(s)"
                            + (" – les plus récentes, affinez la recherche" if len(lignes) == LIMITE else ""))
