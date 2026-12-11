"""Fenetres de dialogue : parametres, salle, fiche PC, import CSV."""

import re
import sqlite3
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtGui import QBrush, QColor
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFileDialog, QFormLayout, QHBoxLayout,
    QHeaderView, QLabel, QLineEdit, QMessageBox, QPlainTextEdit, QPushButton, QSpinBox,
    QTableWidget, QTableWidgetItem, QTabWidget, QVBoxLayout, QWidget,
)

from . import importation
from .config import KEYRING_SERVICE, SALLES_DIR
from .db import normaliser_mac
from .maintenance import OngletMaintenance

try:
    import keyring
except ImportError:  # keyring est optionnel : sans lui le mot de passe est demande a chaque session
    keyring = None


def mdp_enregistre(utilisateur):
    if keyring is None:
        return None
    try:
        return keyring.get_password(KEYRING_SERVICE, utilisateur)
    except Exception:
        return None


def enregistrer_mdp(utilisateur, mdp):
    if keyring is not None:
        keyring.set_password(KEYRING_SERVICE, utilisateur, mdp)


def oublier_mdp(utilisateur):
    if keyring is not None:
        try:
            keyring.delete_password(KEYRING_SERVICE, utilisateur)
        except Exception:
            pass


def cle_wapt(utilisateur):
    """Cle du mot de passe WAPT dans le gestionnaire d'identifiants (distincte du compte PsExec)."""
    return f"wapt:{utilisateur}"


def cle_mdp_cle(chemin_cle):
    """Cle du mot de passe de la cle privee du certificat client dans le gestionnaire d'identifiants."""
    return f"wapt-cle:{chemin_cle.lower()}"


def _boutons(dialog):
    bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
    bb.accepted.connect(dialog.accept)
    bb.rejected.connect(dialog.reject)
    return bb


# ============================================================================
class ParametresDialog(QDialog):
    def __init__(self, params, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Paramètres")
        self.resize(720, 0)
        form = QFormLayout()

        self.utilisateur = QLineEdit(params["utilisateur"])
        self.mdp = QLineEdit()
        self.mdp.setEchoMode(QLineEdit.Password)
        deja = mdp_enregistre(params["utilisateur"])
        self.mdp.setPlaceholderText("(enregistré – laisser vide pour le conserver)" if deja
                                    else "(demandé au premier besoin si vide)")
        self.memoriser = QCheckBox("Mémoriser dans le gestionnaire d'identifiants Windows")
        self.memoriser.setChecked(True)
        self.memoriser.setEnabled(keyring is not None)
        btn_oublier = QPushButton("Oublier le mot de passe enregistré")
        btn_oublier.setEnabled(bool(deja))
        btn_oublier.clicked.connect(lambda: (oublier_mdp(self.utilisateur.text()), btn_oublier.setEnabled(False)))
        ligne_mdp = QHBoxLayout()
        ligne_mdp.addWidget(self.memoriser)
        ligne_mdp.addStretch()
        ligne_mdp.addWidget(btn_oublier)

        self.broadcast = QLineEdit(params["broadcast"])
        self.installeur = QLineEdit(params["installeur_wapt"])
        self.installeur.setPlaceholderText("vide = agent téléchargé automatiquement depuis le serveur WAPT")
        self.options_installeur = QLineEdit(params["options_installeur_wapt"])
        self.url = QLineEdit(params["url_config_wapt"])
        def spin(mini, maxi, valeur, suffixe=""):
            s = QSpinBox()
            s.setRange(mini, maxi)
            s.setValue(int(valeur))
            s.setSuffix(suffixe)
            return s

        self.parallelisme = spin(1, 100, params["parallelisme"])
        self.delai = spin(30, 1800, params["delai_attente"], " s")
        self.auto = spin(0, 120, params["auto_actualisation"], " min")
        self.auto.setSpecialValueText("désactivée")
        self.explo = spin(0, 240, params["exploration_intervalle"], " min")
        self.explo.setSpecialValueText("désactivée")
        self.plages = QLineEdit(params["exploration_plages"])
        self.plages.setPlaceholderText("vide = réseau local détecté automatiquement (ex. 172.22.112.0/21)")

        form.addRow("Compte administrateur :", self.utilisateur)
        form.addRow("Mot de passe :", self.mdp)
        form.addRow("", ligne_mdp)
        form.addRow("Broadcast WOL par défaut :", self.broadcast)
        btn_installeur = QPushButton("Parcourir…")
        btn_installeur.clicked.connect(lambda: self._choisir_fichier(
            self.installeur, "Installeur WAPT", "Programmes (*.exe *.msi)"))
        ligne_installeur = QHBoxLayout()
        ligne_installeur.addWidget(self.installeur)
        ligne_installeur.addWidget(btn_installeur)
        form.addRow("Installeur WAPT :", ligne_installeur)
        form.addRow("Options de l'installeur :", self.options_installeur)
        form.addRow("URL de configuration WAPT :", self.url)
        form.addRow("PC traités en parallèle :", self.parallelisme)
        form.addRow("Attente max allumage/extinction :", self.delai)
        form.addRow("Actualisation automatique :", self.auto)
        form.addRow("Exploration du réseau, toutes les :", self.explo)
        form.addRow("Plages à explorer :", self.plages)

        # --- serveur WAPT
        self.wapt_url = QLineEdit(params["wapt_url"])
        self.wapt_user = QLineEdit(params["wapt_utilisateur"])
        self.wapt_mdp = QLineEdit()
        self.wapt_mdp.setEchoMode(QLineEdit.Password)
        deja_wapt = mdp_enregistre(cle_wapt(params["wapt_utilisateur"]))
        self.wapt_mdp.setPlaceholderText("(enregistré – laisser vide pour le conserver)" if deja_wapt
                                         else "mot de passe de la console WAPT")
        self.wapt_cert = QLineEdit(params["wapt_certificat"])
        self.wapt_cert.setPlaceholderText("vide = certificat non vérifié")
        btn_cert = QPushButton("Parcourir…")
        btn_cert.clicked.connect(self._choisir_certificat)
        ligne_cert = QHBoxLayout()
        ligne_cert.addWidget(self.wapt_cert)
        ligne_cert.addWidget(btn_cert)
        self.wapt_crt_client = QLineEdit(params["wapt_cert_client"])
        self.wapt_crt_client.setPlaceholderText("vide = pas de certificat client")
        self.wapt_cle_client = QLineEdit(params["wapt_cle_client"])
        self.wapt_cle_client.setPlaceholderText("clé privée correspondante (.pem)")
        self.wapt_mdp_cle = QLineEdit()
        self.wapt_mdp_cle.setEchoMode(QLineEdit.Password)
        deja_cle = mdp_enregistre(cle_mdp_cle(params["wapt_cle_client"]))
        self.wapt_mdp_cle.setPlaceholderText("(enregistré – laisser vide pour le conserver)" if deja_cle
                                             else "uniquement si la clé est protégée par un mot de passe")

        def ligne_fichier(champ, titre, filtre):
            btn = QPushButton("Parcourir…")
            btn.clicked.connect(lambda: self._choisir_fichier(champ, titre, filtre))
            ligne = QHBoxLayout()
            ligne.addWidget(champ)
            ligne.addWidget(btn)
            return ligne

        self.wapt_int = spin(0, 1440, params["wapt_intervalle"], " min")
        self.wapt_int.setSpecialValueText("désactivée")
        btn_test = QPushButton("Tester la connexion")
        btn_test.clicked.connect(self._tester_wapt)
        self.lbl_test = QLabel()
        self.lbl_test.setWordWrap(True)
        ligne_test = QHBoxLayout()
        ligne_test.addWidget(btn_test)
        ligne_test.addWidget(self.lbl_test, 1)

        form.addRow(QLabel("<b>Serveur WAPT</b>"))
        form.addRow("Adresse du serveur :", self.wapt_url)
        form.addRow("Compte console WAPT :", self.wapt_user)
        form.addRow("Mot de passe WAPT :", self.wapt_mdp)
        form.addRow("Certificat DU SERVEUR :", ligne_cert)
        self.wapt_cert.setToolTip("Sert uniquement à vérifier l'identité du serveur WAPT.\n"
                                  r"Valeur normale : C:\Program Files (x86)\wapt\ssl\server\<serveur>.crt")
        form.addRow("Certificat client (.crt) :", ligne_fichier(self.wapt_crt_client, "Certificat client",
                                                                "Certificats (*.crt *.pem)"))
        form.addRow("Clé privée du certificat :", ligne_fichier(self.wapt_cle_client, "Clé privée",
                                                                "Clés (*.pem *.key)"))
        form.addRow("Mot de passe de la clé :", self.wapt_mdp_cle)
        form.addRow("Synchronisation, toutes les :", self.wapt_int)
        form.addRow("", ligne_test)

        lay = QVBoxLayout(self)
        lay.addLayout(form)
        lay.addWidget(_boutons(self))

    def valeurs(self):
        return {
            "utilisateur": self.utilisateur.text().strip(),
            "broadcast": self.broadcast.text().strip(),
            "installeur_wapt": self.installeur.text().strip(),
            "options_installeur_wapt": self.options_installeur.text().strip(),
            "url_config_wapt": self.url.text().strip(),
            "parallelisme": self.parallelisme.value(),
            "delai_attente": self.delai.value(),
            "auto_actualisation": self.auto.value(),
            "exploration_intervalle": self.explo.value(),
            "exploration_plages": self.plages.text().strip(),
            "wapt_url": self.wapt_url.text().strip(),
            "wapt_utilisateur": self.wapt_user.text().strip(),
            "wapt_certificat": self.wapt_cert.text().strip(),
            "wapt_cert_client": self.wapt_crt_client.text().strip(),
            "wapt_cle_client": self.wapt_cle_client.text().strip(),
            "wapt_intervalle": self.wapt_int.value(),
        }

    def mdp_wapt(self):
        """Mot de passe WAPT saisi, ou celui deja enregistre."""
        return self.wapt_mdp.text() or mdp_enregistre(cle_wapt(self.wapt_user.text().strip())) or ""

    def mdp_cle(self):
        """Mot de passe de la cle privee saisi, ou celui deja enregistre."""
        return self.wapt_mdp_cle.text() or mdp_enregistre(cle_mdp_cle(self.wapt_cle_client.text().strip())) or ""

    def _choisir_fichier(self, champ, titre, filtre):
        f, _ = QFileDialog.getOpenFileName(self, titre, champ.text(), f"{filtre};;Tous les fichiers (*.*)")
        if f:
            champ.setText(f.replace("/", "\\"))

    def _choisir_certificat(self):
        f, _ = QFileDialog.getOpenFileName(self, "Certificat du serveur WAPT", self.wapt_cert.text(),
                                           "Certificats (*.crt *.pem);;Tous les fichiers (*.*)")
        if f:
            self.wapt_cert.setText(f.replace("/", "\\"))

    def _tester_wapt(self):
        from .wapt import ClientWapt, ErreurWapt
        self.lbl_test.setText("Connexion…")
        QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            client = ClientWapt(self.wapt_url.text().strip(), self.wapt_user.text().strip(),
                                self.mdp_wapt(), self.wapt_cert.text().strip(),
                                self.wapt_crt_client.text().strip(), self.wapt_cle_client.text().strip(),
                                self.mdp_cle())
            postes = client.postes()
            self.lbl_test.setText(f"<span style='color:#1a7f37'>OK : {len(postes)} poste(s) dans WAPT</span>")
        except ErreurWapt as e:
            self.lbl_test.setText(f"<span style='color:#c62828'>Échec : {e}</span>")
        finally:
            QApplication.restoreOverrideCursor()

    def accept(self):
        from .exploration import lire_plages
        try:
            lire_plages(self.plages.text())
        except ValueError as e:
            QMessageBox.warning(self, "Plages à explorer", f"Plage invalide : {e}")
            return
        super().accept()


# ============================================================================
def combo_groupes(db, courant=None, exclure=()):
    """Liste deroulante des groupes (avec leur chemin), plus « (aucun – à la racine) »."""
    combo = QComboBox()
    combo.addItem("(aucun – à la racine)", None)
    chemins = db.chemins()
    for gid, chemin in sorted(((k[1], v) for k, v in chemins.items() if isinstance(k, tuple)),
                              key=lambda x: x[1].lower()):
        if gid not in exclure:
            combo.addItem(chemin, gid)
    combo.setCurrentIndex(max(0, combo.findData(courant)))
    return combo


class GroupeDialog(QDialog):
    """Groupe de salles : établissement (Lycée, Collège), bâtiment, étage…"""

    def __init__(self, db, groupe=None, parent_defaut=None, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Modifier le groupe" if groupe else "Nouveau groupe")
        self.resize(450, 0)
        self.nom = QLineEdit(groupe["nom"] if groupe else "")
        self.nom.setPlaceholderText("ex. Lycée, Collège, Bâtiment A…")
        exclure = db.sous_groupes(groupe["id"]) if groupe else ()
        self.parent_groupe = combo_groupes(db, groupe["parent_id"] if groupe else parent_defaut, exclure)
        self.notes = QPlainTextEdit(groupe["notes"] if groupe else "")
        self.notes.setFixedHeight(80)
        form = QFormLayout(self)
        form.addRow("Nom :", self.nom)
        form.addRow("Dans :", self.parent_groupe)
        form.addRow("Notes :", self.notes)
        form.addRow(_boutons(self))

    def accept(self):
        if not self.nom.text().strip():
            QMessageBox.warning(self, "Groupe", "Le nom est obligatoire.")
            return
        super().accept()

    def valeurs(self):
        return {"nom": self.nom.text().strip(), "parent_id": self.parent_groupe.currentData(),
                "notes": self.notes.toPlainText()}


class SalleDialog(QDialog):
    def __init__(self, db, salle=None, groupe_defaut=None, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Modifier la salle" if salle else "Nouvelle salle")
        self.resize(450, 0)
        salle = salle or {"nom": "", "broadcast": "", "notes": "", "groupe_id": groupe_defaut}
        self.nom = QLineEdit(salle["nom"])
        self.groupe = combo_groupes(db, salle["groupe_id"])
        self.broadcast = QLineEdit(salle["broadcast"])
        self.broadcast.setPlaceholderText(f"par défaut : {db.params()['broadcast']}")
        self.notes = QPlainTextEdit(salle["notes"])
        self.notes.setFixedHeight(80)
        form = QFormLayout(self)
        form.addRow("Nom :", self.nom)
        form.addRow("Dans le groupe :", self.groupe)
        form.addRow("Broadcast WOL :", self.broadcast)
        form.addRow("Notes :", self.notes)
        form.addRow(_boutons(self))

    def accept(self):
        if not self.nom.text().strip():
            QMessageBox.warning(self, "Salle", "Le nom est obligatoire.")
            return
        super().accept()

    def valeurs(self):
        return {"nom": self.nom.text().strip(), "broadcast": self.broadcast.text().strip(),
                "notes": self.notes.toPlainText(), "groupe_id": self.groupe.currentData()}


# ============================================================================
class PcDialog(QDialog):
    CHAMPS = [("nom", "Nom du PC"), ("mac", "Adresse MAC"), ("modele", "Modèle"),
              ("numero_serie", "N° de série"), ("date_achat", "Date d'achat"),
              ("fin_garantie", "Fin de garantie"), ("annee_dotation", "Année de dotation")]

    def __init__(self, db, pc=None, salle_id=None, parent=None, client_wapt=None):
        super().__init__(parent)
        self.db = db
        self.pc = pc
        self.client_wapt = client_wapt   # fonction -> ClientWapt (ou None si WAPT non configure)
        self.setWindowTitle(f"Fiche PC – {pc['nom']}" if pc else "Nouveau PC")
        self.resize(760, 560)

        onglets = QTabWidget()
        fiche = QWidget()
        form = QFormLayout(fiche)
        self.champs = {}
        for cle, libelle in self.CHAMPS:
            self.champs[cle] = QLineEdit(pc[cle] if pc else "")
            form.addRow(libelle + " :", self.champs[cle])
        self.champs["date_achat"].setPlaceholderText("AAAA-MM-JJ")
        self.champs["fin_garantie"].setPlaceholderText("AAAA-MM-JJ")
        self.champs["annee_dotation"].setPlaceholderText("AAAA")

        self.salle = QComboBox()
        self.salle.addItem("(aucune)", None)
        chemins = db.chemins()
        for s in sorted(db.salles(), key=lambda s: chemins.get(s["id"], s["nom"]).lower()):
            self.salle.addItem(chemins.get(s["id"], s["nom"]), s["id"])
        courant = pc["salle_id"] if pc else salle_id
        self.salle.setCurrentIndex(max(0, self.salle.findData(courant)))
        form.addRow("Salle :", self.salle)

        self.notes = QPlainTextEdit(pc["notes"] if pc else "")
        form.addRow("Notes :", self.notes)

        if pc:
            from .wapt import libelle_statut
            infos = [
                ("État", f"{pc['etat'] or '?'}  –  IP {pc['ip'] or '?'}  –  vu le {pc['derniere_vue'] or '-'}"),
                ("Utilisateur", pc["utilisateur"] or "-"),
                ("Fabricant", pc["fabricant"] or "-"),
                ("Système", pc["os"] or "-"),
                ("Processeur", pc["cpu"] or "-"),
                ("Mémoire", pc["ram"] or "-"),
                ("WAPT", f"{libelle_statut(pc['wapt_statut'])}"
                         + (f"  –  dernière remontée {pc['wapt_vu']}" if pc["wapt_vu"] else "")),
            ]
            if pc["wapt_detail"]:
                infos.append(("", pc["wapt_detail"]))
            for libelle, valeur in infos:
                lbl = QLabel(valeur)
                lbl.setWordWrap(True)
                lbl.setTextInteractionFlags(Qt.TextSelectableByMouse)
                form.addRow(f"{libelle} :" if libelle else "", lbl)
        onglets.addTab(fiche, "Fiche")

        if pc and pc["wapt_uuid"] and client_wapt:
            onglets.addTab(self._onglet_wapt("installed_packages", ["Paquet", "Version", "Statut", "Installé le"],
                                             ("package", "version", "install_status", "install_date")),
                           "Paquets WAPT")
            onglets.addTab(self._onglet_wapt("installed_softwares", ["Logiciel", "Version", "Éditeur"],
                                             ("name", "version", "publisher")),
                           "Logiciels installés")

        if pc:
            maint = OngletMaintenance(db, lambda: ({pc["id"]: pc}, set()), pcs_defaut=[pc])
            maint.vue.setCurrentIndex(1)   # tous les tickets du PC, resolus compris
            n = len(db.tickets(pc_id=pc["id"], non_resolus=True))
            onglets.addTab(maint, f"Maintenance ({n} ouvert{'s' * (n > 1)})" if n else "Maintenance")

            hist = db.historique(pc["id"])
            table = QTableWidget(len(hist), 4)
            table.setHorizontalHeaderLabels(["Date", "Action", "Statut", "Détail"])
            table.setEditTriggers(QTableWidget.NoEditTriggers)
            table.verticalHeader().hide()
            for i, h in enumerate(hist):
                for j, cle in enumerate(("date", "action", "statut", "detail")):
                    table.setItem(i, j, QTableWidgetItem(h[cle]))
            table.resizeColumnsToContents()
            table.horizontalHeader().setStretchLastSection(True)
            onglets.addTab(table, f"Historique ({len(hist)})")

        lay = QVBoxLayout(self)
        lay.addWidget(onglets)
        lay.addWidget(_boutons(self))

    def _onglet_wapt(self, champ, titres, cles):
        """Onglet charge a la demande depuis le serveur WAPT (evite d'attendre a l'ouverture)."""
        page = QWidget()
        lay = QVBoxLayout(page)
        haut = QHBoxLayout()
        btn = QPushButton("Charger depuis le serveur WAPT")
        filtre = QLineEdit(placeholderText="Filtrer…")
        filtre.setClearButtonEnabled(True)
        info = QLabel()
        haut.addWidget(btn)
        haut.addWidget(info, 1)
        haut.addWidget(filtre)
        table = QTableWidget(0, len(titres))
        table.setHorizontalHeaderLabels(titres)
        table.setEditTriggers(QTableWidget.NoEditTriggers)
        table.verticalHeader().hide()
        table.setSortingEnabled(True)
        lay.addLayout(haut)
        lay.addWidget(table)

        def filtrer(texte):
            texte = texte.lower()
            for i in range(table.rowCount()):
                ligne = " ".join(table.item(i, j).text().lower() for j in range(len(cles)) if table.item(i, j))
                table.setRowHidden(i, texte not in ligne)

        def charger():
            from .wapt import ErreurWapt
            QApplication.setOverrideCursor(Qt.WaitCursor)
            try:
                lignes = self.client_wapt().donnees_poste(self.pc["wapt_uuid"], champ)
            except ErreurWapt as e:
                info.setText(f"<span style='color:#c62828'>{e}</span>")
                return
            finally:
                QApplication.restoreOverrideCursor()
            lignes = [l for l in lignes if isinstance(l, dict)]
            table.setSortingEnabled(False)
            table.setRowCount(len(lignes))
            erreurs = 0
            for i, l in enumerate(lignes):
                for j, cle in enumerate(cles):
                    valeur = str(l.get(cle) or "")
                    item = QTableWidgetItem(valeur[:19].replace("T", " ") if cle.endswith("date") else valeur)
                    table.setItem(i, j, item)
                if str(l.get("install_status", "")).upper() == "ERROR":
                    erreurs += 1
                    for j in range(len(cles)):
                        table.item(i, j).setForeground(QBrush(QColor("#c62828")))
            table.setSortingEnabled(True)
            table.sortByColumn(0, Qt.AscendingOrder)
            table.resizeColumnsToContents()
            info.setText(f"{len(lignes)} élément(s)" + (f", dont {erreurs} en erreur" if erreurs else ""))
            filtrer(filtre.text())

        btn.clicked.connect(charger)
        filtre.textChanged.connect(filtrer)
        return page

    def accept(self):
        valeurs = {cle: w.text().strip() for cle, w in self.champs.items()}
        valeurs["salle_id"] = self.salle.currentData()
        valeurs["notes"] = self.notes.toPlainText()
        if not valeurs["nom"]:
            QMessageBox.warning(self, "PC", "Le nom est obligatoire.")
            return
        if valeurs["annee_dotation"] and not re.fullmatch(r"(19|20)\d\d", valeurs["annee_dotation"]):
            QMessageBox.warning(self, "PC", "Année de dotation : 4 chiffres (ex. 2021).")
            return
        try:
            normaliser_mac(valeurs["mac"])
            if self.pc:
                self.db.modifier_pc(self.pc["id"], **valeurs)
            else:
                self.db.ajouter_pc(**valeurs)
        except ValueError as e:
            QMessageBox.warning(self, "PC", str(e))
            return
        except sqlite3.IntegrityError:
            QMessageBox.warning(self, "PC", f"Un PC nommé « {valeurs['nom']} » existe déjà.")
            return
        super().accept()


# ============================================================================
class ImportDialog(QDialog):
    def __init__(self, db, parent=None):
        super().__init__(parent)
        self.db = db
        self.rapport = ""
        self.setWindowTitle("Importer des fichiers CSV de salle")
        self.resize(760, 600)

        self.dossier = QLineEdit(str(SALLES_DIR))
        btn = QPushButton("Choisir le dossier…")
        btn.clicked.connect(self.choisir_dossier)
        ligne = QHBoxLayout()
        ligne.addWidget(QLabel("Dossier :"))
        ligne.addWidget(self.dossier)
        ligne.addWidget(btn)

        aide = QLabel("Cochez les fichiers à importer et ajustez le nom de salle (modifiable). "
                      "Les fichiers « bis » (sous-listes) sont décochés par défaut.")
        aide.setWordWrap(True)

        self.table = QTableWidget(0, 3)
        self.table.setHorizontalHeaderLabels(["Fichier", "Salle (modifiable)", "PC"])
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.Stretch)
        self.table.horizontalHeader().setSectionResizeMode(1, QHeaderView.Stretch)
        self.table.verticalHeader().hide()

        self.deplacer = QCheckBox("Si un PC existe déjà : le déplacer dans la salle importée (sinon : ignoré)")

        lay = QVBoxLayout(self)
        lay.addLayout(ligne)
        lay.addWidget(aide)
        lay.addWidget(self.table)
        lay.addWidget(self.deplacer)
        lay.addWidget(_boutons(self))
        self.charger()

    def choisir_dossier(self):
        d = QFileDialog.getExistingDirectory(self, "Dossier des CSV", self.dossier.text())
        if d:
            self.dossier.setText(d)
            self.charger()

    def charger(self):
        fichiers = sorted(Path(self.dossier.text()).glob("*.csv"), key=lambda p: p.name.lower())
        self.table.setRowCount(len(fichiers))
        for i, f in enumerate(fichiers):
            try:
                postes, erreurs = importation.lire_csv(f)
                nb = f"{len(postes)}" + (f" ({len(erreurs)} erreur(s))" if erreurs else "")
            except OSError as e:
                postes, nb = [], f"illisible : {e}"
            item = QTableWidgetItem(f.name)
            item.setData(Qt.UserRole, str(f))
            item.setFlags(Qt.ItemIsUserCheckable | Qt.ItemIsEnabled)
            bis = "bis" in f.stem.lower()
            item.setCheckState(Qt.Checked if postes and not bis else Qt.Unchecked)
            self.table.setItem(i, 0, item)
            self.table.setItem(i, 1, QTableWidgetItem(f.stem))
            n = QTableWidgetItem(nb)
            n.setFlags(Qt.ItemIsEnabled)
            self.table.setItem(i, 2, n)
        self.table.resizeColumnToContents(2)

    def accept(self):
        lignes = []
        total = {"ajoutes": 0, "deplaces": 0, "ignores": 0}
        for i in range(self.table.rowCount()):
            item = self.table.item(i, 0)
            if item.checkState() != Qt.Checked:
                continue
            salle = self.table.item(i, 1).text().strip() or Path(item.text()).stem
            stats = importation.importer(self.db, item.data(Qt.UserRole), salle, self.deplacer.isChecked())
            for k in total:
                total[k] += stats[k]
            lignes.append(f"{item.text()} → {salle} : {stats['ajoutes']} ajouté(s), "
                          f"{stats['deplaces']} déplacé(s), {stats['ignores']} déjà connu(s)")
            lignes += [f"    {e}" for e in stats["erreurs"]]
        if not lignes:
            QMessageBox.information(self, "Import", "Aucun fichier coché.")
            return
        self.rapport = (f"Total : {total['ajoutes']} ajouté(s), {total['deplaces']} déplacé(s), "
                        f"{total['ignores']} déjà connu(s)\n\n" + "\n".join(lignes))
        super().accept()
