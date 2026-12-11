"""Maintenance materielle : tickets (pannes, reparations) par PC ou par salle."""

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QBrush, QColor
from PySide6.QtWidgets import (
    QAbstractItemView, QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFormLayout, QHBoxLayout, QHeaderView,
    QLabel, QLineEdit, QMessageBox, QPlainTextEdit, QPushButton, QTableWidget, QTableWidgetItem, QVBoxLayout,
    QWidget,
)

CATEGORIES = ["Panne matérielle", "Écran", "Clavier / souris", "Unité centrale (ne démarre pas)", "Réseau",
              "Son / micro / webcam", "Vidéoprojecteur / TNI", "Imprimante", "Logiciel / système", "Vol / casse",
              "Autre"]
PRIORITES = ["Basse", "Normale", "Haute", "Urgente"]
STATUTS = ["Ouvert", "En cours", "En attente (pièce / SAV)", "Résolu"]
RESOLU = "Résolu"

COULEURS_PRIORITE = {"Haute": "#d97706", "Urgente": "#c62828", "Basse": "#808080"}
COULEURS_STATUT = {"Ouvert": "#c62828", "En cours": "#d97706", "En attente (pièce / SAV)": "#7b1fa2",
                   RESOLU: "#1a7f37"}


def libelle_maintenance(info):
    """(nb tickets non resolus, hors service) -> (texte, couleur) pour les tableaux de PC."""
    n, hors_service = info or (0, False)
    if hors_service:
        return "HORS SERVICE", "#c62828"
    if n:
        return f"{n} ticket{'s' * (n > 1)} ouvert{'s' * (n > 1)}", "#d97706"
    return "", None


def _combo(valeurs, courant, editable=False):
    c = QComboBox()
    c.setEditable(editable)
    c.addItems(valeurs)
    if courant and courant not in valeurs:
        c.addItem(courant)
    if courant:
        c.setCurrentText(courant)
    return c


class TicketDialog(QDialog):
    """Creation (pour un ou plusieurs PC, ou pour une salle) ou modification d'un ticket."""

    def __init__(self, db, ticket=None, pcs=(), choix_pcs=(), salle_id=None, parent=None):
        super().__init__(parent)
        self.db = db
        self.ticket = ticket
        self.pcs = list(pcs)
        self.setWindowTitle(f"Ticket n° {ticket['id']}" if ticket else "Nouveau ticket de maintenance")
        self.resize(620, 640 if ticket else 520)
        t = ticket or {}
        form = QFormLayout()

        # --- ce que concerne le ticket
        self.choix_pc = self.choix_salle = None
        if ticket:
            pc = db.pc(ticket["pc_id"]) if ticket["pc_id"] else None
            salle = db.salle(ticket["salle_id"]) if ticket["salle_id"] else None
            concerne = (pc["nom"] if pc else ticket["pc_nom"]) or ""
            if pc and pc["salle"]:
                concerne += f" (salle {pc['salle']})"
            elif salle:
                concerne = (concerne + " – " if concerne else "") + f"salle {salle['nom']}"
            form.addRow("Concerne :", QLabel(f"<b>{concerne or '—'}</b>"))
            form.addRow("Créé le :", QLabel(ticket["cree_le"] + (f"   ·   résolu le {ticket['resolu_le']}"
                                                                  if ticket["resolu_le"] else "")))
        elif self.pcs:
            noms = ", ".join(p["nom"] for p in self.pcs[:8]) + ("…" if len(self.pcs) > 8 else "")
            texte = f"<b>{noms}</b>"
            if len(self.pcs) > 1:
                texte += f"<br><i>un ticket sera créé pour chacun des {len(self.pcs)} PC</i>"
            form.addRow("Concerne :", QLabel(texte, wordWrap=True))
        else:
            self.choix_pc = QComboBox()
            self.choix_pc.addItem("(aucun PC : ticket pour la salle)", None)
            for p in choix_pcs:
                self.choix_pc.addItem(p["nom"], p["id"])
            self.choix_salle = QComboBox()
            self.choix_salle.addItem("(aucune)", None)
            chemins = db.chemins()
            for s in sorted(db.salles(), key=lambda s: chemins.get(s["id"], s["nom"]).lower()):
                self.choix_salle.addItem(chemins.get(s["id"], s["nom"]), s["id"])
            self.choix_salle.setCurrentIndex(max(0, self.choix_salle.findData(salle_id)))
            self.choix_pc.currentIndexChanged.connect(self._pc_choisi)
            form.addRow("PC concerné :", self.choix_pc)
            form.addRow("Salle :", self.choix_salle)

        # --- contenu
        self.titre = QLineEdit(t.get("titre", ""))
        self.titre.setPlaceholderText("ex. Écran qui clignote, ne démarre plus…")
        self.categorie = _combo(CATEGORIES, t.get("categorie", ""), editable=True)
        self.priorite = _combo(PRIORITES, t.get("priorite", "Normale"))
        self.statut = _combo(STATUTS, t.get("statut", "Ouvert"))
        self.hors_service = QCheckBox("PC inutilisable en attendant la réparation")
        self.hors_service.setChecked(bool(t.get("hors_service", 0)))
        self.signale_par = QLineEdit(t.get("signale_par", ""))
        self.signale_par.setPlaceholderText("ex. M. Dupont (professeur)")
        self.description = QPlainTextEdit(t.get("description", ""))
        self.description.setPlaceholderText("Symptômes, circonstances…")
        self.resolution = QPlainTextEdit(t.get("resolution", ""))
        self.resolution.setPlaceholderText("Ce qui a été fait (pièce changée, n° de dossier SAV…)")
        self.resolution.setFixedHeight(70)
        ligne = QHBoxLayout()
        ligne.addWidget(QLabel("Priorité :"))
        ligne.addWidget(self.priorite)
        ligne.addSpacing(12)
        ligne.addWidget(QLabel("Statut :"))
        ligne.addWidget(self.statut, 1)
        form.addRow("Titre :", self.titre)
        form.addRow("Catégorie :", self.categorie)
        form.addRow(ligne)
        form.addRow("", self.hors_service)
        form.addRow("Signalé par :", self.signale_par)
        form.addRow("Description :", self.description)
        form.addRow("Résolution :", self.resolution)

        # --- suivi (journal des interventions)
        self.note = QLineEdit(placeholderText="Ajouter une note de suivi (enregistrée avec la date)")
        if ticket:
            suivi = QPlainTextEdit(readOnly=True)
            suivi.setPlainText("\n".join(f"[{s['date']}] {s['texte']}" for s in db.suivi_ticket(ticket["id"]))
                               or "(aucune note)")
            suivi.setFixedHeight(110)
            form.addRow("Suivi :", suivi)
        form.addRow("Note :", self.note)

        boutons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        boutons.button(QDialogButtonBox.Ok).setText("Enregistrer")
        boutons.accepted.connect(self.accept)
        boutons.rejected.connect(self.reject)
        lay = QVBoxLayout(self)
        lay.addLayout(form)
        lay.addWidget(boutons)

    def _pc_choisi(self):
        pc_id = self.choix_pc.currentData()
        pc = self.db.pc(pc_id) if pc_id else None
        if pc and pc["salle_id"]:
            self.choix_salle.setCurrentIndex(max(0, self.choix_salle.findData(pc["salle_id"])))

    def _valeurs(self):
        return {"titre": self.titre.text().strip(), "categorie": self.categorie.currentText().strip(),
                "priorite": self.priorite.currentText(), "statut": self.statut.currentText(),
                "hors_service": int(self.hors_service.isChecked()),
                "signale_par": self.signale_par.text().strip(), "description": self.description.toPlainText(),
                "resolution": self.resolution.toPlainText()}

    def accept(self):
        v = self._valeurs()
        if not v["titre"]:
            QMessageBox.warning(self, "Ticket", "Le titre est obligatoire.")
            return
        note = self.note.text().strip()
        if self.ticket:
            self._enregistrer_modification(v, note)
        else:
            if self.choix_pc is not None:
                pc_id = self.choix_pc.currentData()
                cibles = [self.db.pc(pc_id)] if pc_id else [None]
                salle_id = self.choix_salle.currentData()
                if not pc_id and not salle_id:
                    QMessageBox.warning(self, "Ticket", "Choisissez un PC ou une salle.")
                    return
            else:
                cibles, salle_id = self.pcs, None
            for pc in cibles:
                champs = dict(v, pc_id=pc["id"] if pc else None, pc_nom=pc["nom"] if pc else "",
                              salle_id=(pc["salle_id"] if pc else salle_id))
                ticket_id = self.db.ajouter_ticket(**champs)
                if note:
                    self.db.ajouter_suivi(ticket_id, note)
                if pc:
                    self.db.ajouter_historique(pc["id"], pc["nom"], f"Ticket n° {ticket_id} ouvert : {v['titre']}",
                                               "OK" if v["statut"] == RESOLU else "OUVERT", v["description"])
        super().accept()

    def _enregistrer_modification(self, v, note):
        t = self.ticket
        if v["statut"] != t["statut"]:
            self.db.ajouter_suivi(t["id"], f"Statut : {t['statut']} → {v['statut']}")
            if t["pc_id"] and v["statut"] == RESOLU:
                self.db.ajouter_historique(t["pc_id"], t["pc_nom"], f"Ticket n° {t['id']} résolu : {v['titre']}",
                                           "OK", v["resolution"])
        if note:
            self.db.ajouter_suivi(t["id"], note)
        self.db.modifier_ticket(t["id"], **v)


class OngletMaintenance(QWidget):
    """Liste des tickets du perimetre affiche (salle, groupe, tous les PC…)."""
    modifie = Signal()   # un ticket a ete cree / modifie : les tableaux de PC doivent etre rafraichis

    COLONNES = ["N°", "Statut", "Priorité", "PC", "Salle", "Titre", "Catégorie", "Hors service", "Signalé par",
                "Créé le", "Mis à jour"]

    def __init__(self, db, perimetre, parent=None, pcs_defaut=()):
        """perimetre() -> (pcs_par_id, salle_ids) ; salle_ids None = tout le parc.
        pcs_defaut : PC concernes par « Nouveau ticket » (fiche d'un PC)."""
        super().__init__(parent)
        self.db = db
        self.perimetre = perimetre
        self.pcs_defaut = list(pcs_defaut)
        self.texte = ""
        self.tickets = []

        self.vue = QComboBox()
        self.vue.addItems(["Tickets non résolus", "Tous les tickets"])
        self.vue.currentIndexChanged.connect(self.actualiser)
        self.modifie.connect(self.actualiser)
        b_nouveau = QPushButton("Nouveau ticket…")
        b_nouveau.clicked.connect(lambda: self.nouveau())
        b_ouvrir = QPushButton("Ouvrir")
        b_ouvrir.clicked.connect(self.ouvrir)
        b_resolu = QPushButton("Marquer résolu")
        b_resolu.clicked.connect(self.marquer_resolu)
        b_suppr = QPushButton("Supprimer")
        b_suppr.clicked.connect(self.supprimer)
        self.lbl = QLabel()
        haut = QHBoxLayout()
        for w in (self.vue, b_nouveau, b_ouvrir, b_resolu, b_suppr):
            haut.addWidget(w)
        haut.addStretch()
        haut.addWidget(self.lbl)

        self.table = QTableWidget(0, len(self.COLONNES))
        self.table.setHorizontalHeaderLabels(self.COLONNES)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setAlternatingRowColors(True)
        self.table.verticalHeader().hide()
        self.table.setSortingEnabled(True)
        en_tete = self.table.horizontalHeader()
        en_tete.setSectionResizeMode(QHeaderView.Interactive)
        en_tete.setSectionResizeMode(5, QHeaderView.Stretch)
        for col, largeur in enumerate((45, 150, 70, 120, 90, 250, 150, 85, 140, 125, 125)):
            self.table.setColumnWidth(col, largeur)
        self.table.doubleClicked.connect(lambda *_: self.ouvrir())

        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 4, 0, 0)
        lay.addLayout(haut)
        lay.addWidget(self.table)

    # ------------------------------------------------------------------
    def actualiser(self, *_):
        pcs_par_id, salle_ids = self.perimetre()
        non_resolus = self.vue.currentIndex() == 0
        tickets = []
        for t in self.db.tickets(non_resolus=non_resolus):
            dans_perimetre = salle_ids is None or t["pc_id"] in pcs_par_id or \
                (t["pc_id"] is None and t["salle_actuelle"] in salle_ids)
            contenu = " ".join(str(t[k]).lower() for k in ("pc", "salle", "titre", "categorie", "statut",
                                                            "signale_par", "description", "resolution"))
            if dans_perimetre and (not self.texte or self.texte in contenu):
                tickets.append(t)
        self.tickets = tickets
        selection = set(self.tickets_selectionnes())
        self.table.blockSignals(True)
        self.table.setSortingEnabled(False)
        self.table.clearContents()
        self.table.setRowCount(len(tickets))
        for i, t in enumerate(tickets):
            valeurs = [t["id"], t["statut"], t["priorite"], t["pc"], t["salle"], t["titre"], t["categorie"],
                       "OUI" if t["hors_service"] and t["statut"] != RESOLU else "", t["signale_par"],
                       t["cree_le"], t["maj_le"]]
            for col, v in enumerate(valeurs):
                item = QTableWidgetItem()
                item.setData(Qt.DisplayRole, v)   # tri numerique sur le n°
                self.table.setItem(i, col, item)
            self.table.item(i, 0).setData(Qt.UserRole, t["id"])
            self.table.item(i, 5).setToolTip(t["description"])
            for col, couleur in ((1, COULEURS_STATUT.get(t["statut"])), (2, COULEURS_PRIORITE.get(t["priorite"])),
                                 (7, "#c62828")):
                if couleur:
                    self.table.item(i, col).setForeground(QBrush(QColor(couleur)))
        self.table.setSortingEnabled(True)
        if selection:   # conserver la selection apres modification d'un ticket
            mode = self.table.selectionMode()
            self.table.setSelectionMode(QAbstractItemView.MultiSelection)
            for r in range(self.table.rowCount()):
                if self.table.item(r, 0).data(Qt.UserRole) in selection:
                    self.table.selectRow(r)
            self.table.setSelectionMode(mode)
        self.table.blockSignals(False)
        ouverts = sum(1 for t in tickets if t["statut"] != RESOLU)
        hs = len({t["pc_id"] for t in tickets if t["hors_service"] and t["statut"] != RESOLU and t["pc_id"]})
        self.lbl.setText(f"{len(tickets)} ticket(s) · {ouverts} non résolu(s) · {hs} PC hors service")

    def filtrer(self, texte):
        self.texte = texte.strip().lower()
        self.actualiser()

    def tickets_selectionnes(self):
        lignes = sorted({idx.row() for idx in self.table.selectionModel().selectedRows()})
        return [self.table.item(r, 0).data(Qt.UserRole) for r in lignes]

    def pcs_selectionnes(self):
        ids = set(self.tickets_selectionnes())
        return [t["pc_id"] for t in self.tickets if t["id"] in ids and t["pc_id"]]

    def pcs_affiches(self):
        return list(dict.fromkeys(t["pc_id"] for t in self.tickets if t["pc_id"]))

    # ------------------------------------------------------------------
    def nouveau(self, pcs=(), salle_id=None):
        pcs = pcs or self.pcs_defaut
        pcs_par_id, _ = self.perimetre()
        choix = sorted(pcs_par_id.values(), key=lambda p: p["nom"].lower())
        if TicketDialog(self.db, pcs=pcs, choix_pcs=choix, salle_id=salle_id, parent=self).exec():
            self.modifie.emit()

    def ouvrir(self):
        ids = self.tickets_selectionnes()
        if ids and TicketDialog(self.db, self.db.ticket(ids[0]), parent=self).exec():
            self.modifie.emit()

    def marquer_resolu(self):
        ids = [i for i in self.tickets_selectionnes() if self.db.ticket(i)["statut"] != RESOLU]
        if not ids:
            return
        for ticket_id in ids:
            t = self.db.ticket(ticket_id)
            self.db.ajouter_suivi(ticket_id, f"Statut : {t['statut']} → {RESOLU}")
            self.db.modifier_ticket(ticket_id, statut=RESOLU)
            if t["pc_id"]:
                self.db.ajouter_historique(t["pc_id"], t["pc_nom"], f"Ticket n° {ticket_id} résolu : {t['titre']}",
                                           "OK", t["resolution"])
        self.modifie.emit()

    def supprimer(self):
        ids = self.tickets_selectionnes()
        if ids and QMessageBox.question(self, "Supprimer", f"Supprimer définitivement {len(ids)} ticket(s) ?\n"
                                        "(Pour garder une trace, préférez « Marquer résolu ».)") == QMessageBox.Yes:
            for ticket_id in ids:
                self.db.supprimer_ticket(ticket_id)
            self.modifie.emit()
