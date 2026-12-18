"""Base SQLite : salles, PC, historique des actions et des modifications, parametres.

Toute modification suivie (voir CHAMPS_SUIVIS) est enregistree ici, quelle que soit son origine."""

import re
import sqlite3
import threading
from datetime import datetime, timedelta
from pathlib import Path

from .config import DEFAULTS

SCHEMA = """
CREATE TABLE IF NOT EXISTS salles (
    id        INTEGER PRIMARY KEY,
    nom       TEXT NOT NULL UNIQUE COLLATE NOCASE,
    broadcast TEXT NOT NULL DEFAULT '',
    notes     TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS pcs (
    id               INTEGER PRIMARY KEY,
    nom              TEXT NOT NULL UNIQUE COLLATE NOCASE,
    mac              TEXT NOT NULL DEFAULT '',
    ip               TEXT NOT NULL DEFAULT '',
    salle_id         INTEGER REFERENCES salles(id) ON DELETE SET NULL,
    modele           TEXT NOT NULL DEFAULT '',
    numero_serie     TEXT NOT NULL DEFAULT '',
    date_achat       TEXT NOT NULL DEFAULT '',
    fin_garantie     TEXT NOT NULL DEFAULT '',
    notes            TEXT NOT NULL DEFAULT '',
    etat             TEXT NOT NULL DEFAULT '',
    utilisateur      TEXT NOT NULL DEFAULT '',
    derniere_vue     TEXT NOT NULL DEFAULT '',
    dernier_resultat TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS historique (
    id      INTEGER PRIMARY KEY,
    date    TEXT NOT NULL,
    pc_id   INTEGER REFERENCES pcs(id) ON DELETE CASCADE,
    pc_nom  TEXT NOT NULL,
    action  TEXT NOT NULL,
    statut  TEXT NOT NULL,
    detail  TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_historique_pc ON historique(pc_id, date);
CREATE TABLE IF NOT EXISTS tickets (
    id           INTEGER PRIMARY KEY,
    pc_id        INTEGER REFERENCES pcs(id) ON DELETE SET NULL,
    pc_nom       TEXT NOT NULL DEFAULT '',        -- conserve si le PC est supprime
    salle_id     INTEGER REFERENCES salles(id) ON DELETE SET NULL,
    titre        TEXT NOT NULL,
    categorie    TEXT NOT NULL DEFAULT '',
    priorite     TEXT NOT NULL DEFAULT 'Normale',
    statut       TEXT NOT NULL DEFAULT 'Ouvert',
    hors_service INTEGER NOT NULL DEFAULT 0,      -- 1 = PC inutilisable en attendant la reparation
    signale_par  TEXT NOT NULL DEFAULT '',
    description  TEXT NOT NULL DEFAULT '',
    resolution   TEXT NOT NULL DEFAULT '',
    cree_le      TEXT NOT NULL,
    maj_le       TEXT NOT NULL,
    resolu_le    TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_tickets_pc ON tickets(pc_id);
CREATE TABLE IF NOT EXISTS tickets_suivi (
    id        INTEGER PRIMARY KEY,
    ticket_id INTEGER NOT NULL REFERENCES tickets(id) ON DELETE CASCADE,
    date      TEXT NOT NULL,
    texte     TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS groupes (
    id        INTEGER PRIMARY KEY,
    nom       TEXT NOT NULL,
    parent_id INTEGER REFERENCES groupes(id) ON DELETE SET NULL,
    notes     TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS modifications (
    id        INTEGER PRIMARY KEY,
    date      TEXT NOT NULL,
    objet     TEXT NOT NULL,                      -- 'PC', 'Salle', 'Groupe', 'Ticket', 'Paramètre'
    objet_id  INTEGER,                            -- sans cle etrangere : conserve apres suppression
    objet_nom TEXT NOT NULL,
    champ     TEXT NOT NULL,                      -- colonne modifiee, 'ajout' ou 'suppression'
    avant     TEXT NOT NULL DEFAULT '',
    apres     TEXT NOT NULL DEFAULT '',
    origine   TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_modifications ON modifications(objet, objet_id);
CREATE TABLE IF NOT EXISTS parametres (
    cle    TEXT PRIMARY KEY,
    valeur TEXT NOT NULL
);
"""

# Colonnes ajoutees apres la premiere version (creees automatiquement sur une base existante).
COLONNES_AJOUTEES = {
    "decouvert":   "INTEGER NOT NULL DEFAULT 0",   # 1 = trouve sur le reseau / dans WAPT, pas encore range
    "wapt_uuid":   "TEXT NOT NULL DEFAULT ''",
    "fabricant":   "TEXT NOT NULL DEFAULT ''",
    "os":          "TEXT NOT NULL DEFAULT ''",
    "cpu":         "TEXT NOT NULL DEFAULT ''",
    "ram":         "TEXT NOT NULL DEFAULT ''",
    "wapt_statut": "TEXT NOT NULL DEFAULT ''",     # OK / TO-UPGRADE / ERROR / '' (absent)
    "wapt_detail": "TEXT NOT NULL DEFAULT ''",     # paquets en erreur ou a mettre a jour
    "wapt_vu":     "TEXT NOT NULL DEFAULT ''",     # derniere remontee de l'agent WAPT
    "annee_dotation": "TEXT NOT NULL DEFAULT ''",  # saisie a la main (onglet Salle)
    "wapt_version": "TEXT NOT NULL DEFAULT ''",    # lue sur le poste : '2.6.1', 'Non installé', '' (non verifie)
    "wapt_verifie": "TEXT NOT NULL DEFAULT ''",    # date de cette verification
    "nom_reseau":  "TEXT NOT NULL DEFAULT ''",     # nom du PC qui repond a son IP (NetBIOS, sinon DNS inverse)
    "nom_reseau_source": "TEXT NOT NULL DEFAULT ''",   # 'NetBIOS' (fiable) ou 'DNS' (peut etre ancien)
    "mac_reseau":  "TEXT NOT NULL DEFAULT ''",     # MAC annoncee par NetBIOS
    "nom_verifie": "TEXT NOT NULL DEFAULT ''",     # date de cette verification
    "wapt_nom":    "TEXT NOT NULL DEFAULT ''",     # nom du poste dans WAPT
    "wapt_macs":   "TEXT NOT NULL DEFAULT ''",     # cartes physiques du poste selon WAPT (LAN, Wi-Fi)
    "macs_autres": "TEXT NOT NULL DEFAULT ''",     # MAC des autres cartes du PC (Wi-Fi, station d'accueil...)
    "cree_le":     "TEXT NOT NULL DEFAULT ''",     # date d'ajout de la fiche (PC jamais vu : base de l'obsolescence)
}

PC_FIELDS = ("nom", "mac", "ip", "salle_id", "modele", "numero_serie", "date_achat",
             "fin_garantie", "notes", "etat", "utilisateur", "derniere_vue", "dernier_resultat",
             *COLONNES_AJOUTEES)
EXPLORATION = -1   # salle virtuelle : machines decouvertes non rangees
SALLE_WAPT = "Postes WAPT sans salle"   # remplie par l'exploration ; WAPT desinstalle -> « Sans salle »
SALLE_NON_PC = "Appareils non-PC"   # imprimantes, Apple TV, tablettes... : hors de « Tous les PC » et des problemes
SALLE_OBSOLETE = "Obsolète"         # PC non vus depuis JOURS_OBSOLETE jours : hors de « Tous les PC » et des problemes
SALLES_A_PART = (SALLE_NON_PC, SALLE_OBSOLETE)
JOURS_OBSOLETE = 122                # 4 mois


def dernier_signe(pc):
    """Derniere fois que le PC a ete vu (reseau ou serveur WAPT) ; jamais vu : date d'ajout de sa fiche."""
    return max(pc.get("derniere_vue") or "", pc.get("wapt_vu") or "") or pc.get("cree_le") or ""


def limite_obsolete():
    return (datetime.now() - timedelta(days=JOURS_OBSOLETE)).strftime("%Y-%m-%d %H:%M:%S")


def jamais_vu(pc):
    return not (pc.get("derniere_vue") or pc.get("wapt_vu"))


def est_obsolete(pc):
    """Non vu depuis JOURS_OBSOLETE jours (reseau ou serveur WAPT), ou encore jamais vu."""
    return jamais_vu(pc) or dernier_signe(pc) < limite_obsolete()
SALLE_FIELDS = ("nom", "broadcast", "notes", "groupe_id")
TICKET_FIELDS = ("pc_id", "pc_nom", "salle_id", "titre", "categorie", "priorite", "statut", "hors_service",
                 "signale_par", "description", "resolution", "cree_le", "maj_le", "resolu_le")
GROUPE_FIELDS = ("nom", "parent_id", "notes")

MANUEL = "Saisie manuelle"
# Historique des modifications. Les valeurs qui bougent sans cesse (etat, IP, utilisateur...) n'y sont pas.
CHAMPS_SUIVIS = {
    "pcs": ("PC", ("nom", "salle_id", "mac", "macs_autres", "modele", "numero_serie", "date_achat", "fin_garantie",
                   "annee_dotation", "notes", "fabricant", "os", "cpu", "ram", "wapt_version")),
    "salles": ("Salle", ("nom", "groupe_id", "broadcast", "notes")),
    "groupes": ("Groupe", ("nom", "parent_id", "notes")),
    "tickets": ("Ticket", ("titre", "categorie", "priorite", "statut", "hors_service", "description", "resolution")),
}
LIBELLES_CHAMPS = {
    "ajout": "Ajout", "suppression": "Suppression", "nom": "Renommage", "salle_id": "Salle", "groupe_id": "Groupe",
    "parent_id": "Groupe parent", "mac": "Adresse MAC", "macs_autres": "Autres adresses MAC", "modele": "Modèle",
    "numero_serie": "N° de série", "date_achat": "Date d'achat", "fin_garantie": "Fin de garantie",
    "annee_dotation": "Année de dotation", "notes": "Notes", "fabricant": "Fabricant", "os": "Système",
    "cpu": "Processeur", "ram": "Mémoire", "wapt_version": "Version de l'agent WAPT", "broadcast": "Broadcast WOL",
    "titre": "Titre", "categorie": "Catégorie", "priorite": "Priorité", "statut": "Statut",
    "hors_service": "Hors service", "description": "Description", "resolution": "Résolution", "valeur": "Valeur",
}
CATEGORIES_MODIFICATIONS = {
    "renommages": ("Renommages", ("nom",)),
    "deplacements": ("Déplacements (salle, groupe)", ("salle_id", "groupe_id", "parent_id")),
    "ajouts": ("Ajouts et suppressions", ("ajout", "suppression")),
    "mac": ("Adresses MAC", ("mac", "macs_autres")),
}
SEPARATEUR = " › "   # dans les chemins "Lycée › Bâtiment A › A003"


def maintenant():
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def normaliser_mac(texte):
    """'84-69-93-48-7f-3d' -> '84:69:93:48:7F:3D'. Leve ValueError si invalide. '' accepte."""
    brut = re.sub(r"[:\-.\s]", "", texte or "").upper()
    if not brut:
        return ""
    if not re.fullmatch(r"[0-9A-F]{12}", brut):
        raise ValueError(f"adresse MAC invalide : {texte!r}")
    return ":".join(brut[i:i + 2] for i in range(0, 12, 2))


def normaliser_macs(texte):
    """Plusieurs MAC separees par des virgules -> 'AA:..,BB:..' sans doublon. Leve ValueError si invalide."""
    macs = [normaliser_mac(m) for m in re.split(r"[,;]", texte or "") if m.strip()]
    return ",".join(dict.fromkeys(macs))


class Database:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(path), check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.lock = threading.RLock()
        with self.lock, self.conn:
            self.conn.execute("PRAGMA foreign_keys = ON")
            self.conn.executescript(SCHEMA)
            colonnes = {r[1] for r in self.conn.execute("PRAGMA table_info(pcs)")}
            for nom, definition in COLONNES_AJOUTEES.items():   # base creee par une version precedente
                if nom not in colonnes:
                    self.conn.execute(f"ALTER TABLE pcs ADD COLUMN {nom} {definition}")
            if "groupe_id" not in {r[1] for r in self.conn.execute("PRAGMA table_info(salles)")}:
                # hierarchie (Lycee / College > batiments > salles) ajoutee apres la premiere version
                self.conn.execute("ALTER TABLE salles ADD COLUMN groupe_id INTEGER "
                                  "REFERENCES groupes(id) ON DELETE SET NULL")
            # Date d'ajout des fiches anterieures a cette colonne : leur ajout dans l'historique, sinon le debut
            # de l'historique (fiches importees avant), sinon maintenant
            debut = self.conn.execute("SELECT MIN(date) FROM modifications").fetchone()[0] or maintenant()
            self.conn.execute(
                "UPDATE pcs SET cree_le = COALESCE((SELECT MIN(m.date) FROM modifications m WHERE m.objet = 'PC' "
                "AND m.objet_id = pcs.id AND m.champ = 'ajout'), ?) WHERE cree_le = ''", (debut,))

    # ------------------------------------------------------------ bas niveau
    def query(self, sql, args=()):
        with self.lock:
            return [dict(r) for r in self.conn.execute(sql, args)]

    def execute(self, sql, args=()):
        with self.lock, self.conn:
            return self.conn.execute(sql, args).lastrowid

    # ------------------------------------------------------------ parametres
    def params(self):
        valeurs = dict(DEFAULTS)
        valeurs.update({r["cle"]: r["valeur"] for r in self.query("SELECT cle, valeur FROM parametres")})
        return valeurs

    def set_params(self, valeurs: dict):
        with self.lock, self.conn:
            avant = self.params()
            for k, v in valeurs.items():
                if k in DEFAULTS and str(v) != avant[k]:   # reglages seulement, pas les donnees internes
                    self._noter("Paramètre", None, k, "valeur", avant[k], v, MANUEL)
            self.conn.executemany(
                "INSERT INTO parametres(cle, valeur) VALUES(?, ?) "
                "ON CONFLICT(cle) DO UPDATE SET valeur = excluded.valeur",
                [(k, str(v)) for k, v in valeurs.items()])

    # ---------------------------------------------------------------- salles
    def salles(self):
        return self.query("""
            SELECT s.*, COUNT(p.id) AS nb_pc
            FROM salles s LEFT JOIN pcs p ON p.salle_id = s.id
            GROUP BY s.id ORDER BY s.nom COLLATE NOCASE""")

    def salle(self, salle_id):
        rows = self.query("SELECT * FROM salles WHERE id = ?", (salle_id,))
        return rows[0] if rows else None

    def salle_par_nom(self, nom):
        rows = self.query("SELECT * FROM salles WHERE nom = ?", (nom,))
        return rows[0] if rows else None

    def ajouter_salle(self, nom, broadcast="", notes="", groupe_id=None, origine=MANUEL):
        with self.lock, self.conn:
            salle_id = self.conn.execute("INSERT INTO salles(nom, broadcast, notes, groupe_id) VALUES(?, ?, ?, ?)",
                                         (nom.strip(), broadcast.strip(), notes, groupe_id)).lastrowid
            self._noter("Salle", salle_id, nom.strip(), "ajout", "", self._texte("groupe_id", groupe_id), origine)
        return salle_id

    def modifier_salle(self, salle_id, **champs):
        self._update("salles", SALLE_FIELDS, salle_id, champs)

    def supprimer_salle(self, salle_id):
        salle = self.salle(salle_id)
        if not salle:
            return
        with self.lock, self.conn:
            chemin = self._texte("salle_id", salle_id)
            for p in self.query("SELECT id, nom FROM pcs WHERE salle_id = ?", (salle_id,)):
                self._noter("PC", p["id"], p["nom"], "salle_id", chemin, "", "Salle supprimée")
            self._noter("Salle", salle_id, salle["nom"], "suppression", chemin, "", MANUEL)
            self.conn.execute("DELETE FROM salles WHERE id = ?", (salle_id,))

    # --------------------------------------------------------------- groupes
    def groupes(self):
        return self.query("SELECT * FROM groupes ORDER BY nom COLLATE NOCASE")

    def groupe(self, groupe_id):
        rows = self.query("SELECT * FROM groupes WHERE id = ?", (groupe_id,))
        return rows[0] if rows else None

    def ajouter_groupe(self, nom, parent_id=None, notes=""):
        with self.lock, self.conn:
            groupe_id = self.conn.execute("INSERT INTO groupes(nom, parent_id, notes) VALUES(?, ?, ?)",
                                          (nom.strip(), parent_id, notes)).lastrowid
            self._noter("Groupe", groupe_id, nom.strip(), "ajout", "", self._texte("parent_id", parent_id), MANUEL)
        return groupe_id

    def modifier_groupe(self, groupe_id, **champs):
        if champs.get("parent_id") is not None and champs["parent_id"] in self.sous_groupes(groupe_id):
            raise ValueError("un groupe ne peut pas être placé dans lui-même ou dans un de ses sous-groupes")
        self._update("groupes", GROUPE_FIELDS, groupe_id, champs)

    def supprimer_groupe(self, groupe_id):
        """Le contenu du groupe (sous-groupes et salles) remonte d'un niveau."""
        g = self.groupe(groupe_id)
        if not g:
            return
        with self.lock, self.conn:
            chemin, parent = self._texte("parent_id", groupe_id), self._texte("parent_id", g["parent_id"])
            for objet, table, champ in (("Groupe", "groupes", "parent_id"), ("Salle", "salles", "groupe_id")):
                for x in self.query(f"SELECT id, nom FROM {table} WHERE {champ} = ?", (groupe_id,)):
                    self._noter(objet, x["id"], x["nom"], champ, chemin, parent, "Groupe supprimé")
            self._noter("Groupe", groupe_id, g["nom"], "suppression", chemin, "", MANUEL)
            self.conn.execute("UPDATE groupes SET parent_id = ? WHERE parent_id = ?", (g["parent_id"], groupe_id))
            self.conn.execute("UPDATE salles SET groupe_id = ? WHERE groupe_id = ?", (g["parent_id"], groupe_id))
            self.conn.execute("DELETE FROM groupes WHERE id = ?", (groupe_id,))

    def sous_groupes(self, groupe_id):
        """Ensemble du groupe et de tous ses descendants."""
        enfants = {}
        for g in self.query("SELECT id, parent_id FROM groupes"):
            enfants.setdefault(g["parent_id"], []).append(g["id"])
        resultat, a_voir = set(), [groupe_id]
        while a_voir:
            gid = a_voir.pop()
            if gid not in resultat:
                resultat.add(gid)
                a_voir.extend(enfants.get(gid, []))
        return resultat

    def salles_du_groupe(self, groupe_id):
        groupes = self.sous_groupes(groupe_id)
        return [s["id"] for s in self.query("SELECT id, groupe_id FROM salles") if s["groupe_id"] in groupes]

    def chemins(self):
        """{('g', id): 'Lycée › Bâtiment A', id_salle: 'Lycée › Bâtiment A › A003'}"""
        groupes = {g["id"]: g for g in self.groupes()}

        def chemin_groupe(gid, vus=()):
            g = groupes.get(gid)
            if g is None or gid in vus:
                return ""
            parent = chemin_groupe(g["parent_id"], vus + (gid,))
            return parent + SEPARATEUR + g["nom"] if parent else g["nom"]

        resultat = {("g", gid): chemin_groupe(gid) for gid in groupes}
        for s in self.query("SELECT id, nom, groupe_id FROM salles"):
            parent = chemin_groupe(s["groupe_id"])
            resultat[s["id"]] = parent + SEPARATEUR + s["nom"] if parent else s["nom"]
        return resultat

    # ------------------------------------------------------------------- pcs
    def pcs(self, salle_id=None):
        """salle_id=None -> tous les PC ; 0 -> PC sans salle ; EXPLORATION -> machines decouvertes ;
        ('g', id) -> PC de toutes les salles du groupe et de ses sous-groupes."""
        sql = ("SELECT p.*, COALESCE(s.nom, '') AS salle, COALESCE(s.broadcast, '') AS salle_broadcast "
               "FROM pcs p LEFT JOIN salles s ON s.id = p.salle_id")
        args = ()
        if salle_id is None:
            sql += " WHERE p.decouvert = 0 AND COALESCE(s.nom, '') NOT IN (?, ?)"
            args = SALLES_A_PART
        elif salle_id == 0:
            sql += " WHERE p.salle_id IS NULL AND p.decouvert = 0"
        elif salle_id == EXPLORATION:
            sql += " WHERE p.decouvert = 1 AND p.salle_id IS NULL"
        elif isinstance(salle_id, tuple):
            args = tuple(self.salles_du_groupe(salle_id[1]))
            sql += f" WHERE p.salle_id IN ({','.join('?' * len(args)) or 'NULL'})"
        else:
            sql += " WHERE p.salle_id = ?"
            args = (salle_id,)
        return self.query(sql + " ORDER BY p.nom COLLATE NOCASE", args)

    def pcs_par_ids(self, ids):
        if not ids:
            return []
        marks = ",".join("?" * len(ids))
        return self.query(
            "SELECT p.*, COALESCE(s.nom, '') AS salle, COALESCE(s.broadcast, '') AS salle_broadcast "
            f"FROM pcs p LEFT JOIN salles s ON s.id = p.salle_id WHERE p.id IN ({marks}) "
            "ORDER BY p.nom COLLATE NOCASE", tuple(ids))

    def pc(self, pc_id):
        rows = self.pcs_par_ids([pc_id])
        return rows[0] if rows else None

    def pc_par_nom(self, nom):
        rows = self.query("SELECT * FROM pcs WHERE nom = ?", (nom,))
        return rows[0] if rows else None

    def ajouter_pc(self, origine=MANUEL, **champs):
        champs = {k: v for k, v in champs.items() if k in PC_FIELDS}
        champs.setdefault("cree_le", maintenant())
        champs["mac"] = normaliser_mac(champs.get("mac", ""))
        if "macs_autres" in champs:
            champs["macs_autres"] = normaliser_macs(champs["macs_autres"])
        cols = ", ".join(champs)
        marks = ", ".join("?" * len(champs))
        with self.lock, self.conn:
            pc_id = self.conn.execute(f"INSERT INTO pcs({cols}) VALUES({marks})", tuple(champs.values())).lastrowid
            self._noter("PC", pc_id, champs["nom"], "ajout", "", self._resume_pc(champs), origine)
        return pc_id

    def modifier_pc(self, pc_id, origine=MANUEL, **champs):
        if "mac" in champs:
            champs["mac"] = normaliser_mac(champs["mac"])
        if "macs_autres" in champs:
            champs["macs_autres"] = normaliser_macs(champs["macs_autres"])
        if champs.get("salle_id") is not None:
            champs.setdefault("decouvert", 0)   # range dans une salle : sort de l'exploration
            # (sauf decouvert=1 explicite : machine de l'exploration rangee en « Obsolete », qui y retournera)
        self._update("pcs", PC_FIELDS, pc_id, champs, origine)

    def supprimer_pc(self, pc_id, origine=MANUEL):
        pc = self.pc(pc_id)
        if not pc:
            return
        with self.lock, self.conn:
            self._noter("PC", pc_id, pc["nom"], "suppression", self._resume_pc(pc), "", origine)
            self.conn.execute("DELETE FROM pcs WHERE id = ?", (pc_id,))

    # ------------------------------------------------------- tickets (maintenance)
    def tickets(self, pc_id=None, non_resolus=False):
        sql = ("SELECT t.*, COALESCE(p.nom, t.pc_nom) AS pc, COALESCE(sp.id, t.salle_id) AS salle_actuelle, "
               "COALESCE(sp.nom, st.nom, '') AS salle "
               "FROM tickets t LEFT JOIN pcs p ON p.id = t.pc_id "
               "LEFT JOIN salles sp ON sp.id = p.salle_id LEFT JOIN salles st ON st.id = t.salle_id")
        conditions, args = [], []
        if pc_id is not None:
            conditions.append("t.pc_id = ?")
            args.append(pc_id)
        if non_resolus:
            conditions.append("t.statut != 'Résolu'")
        if conditions:
            sql += " WHERE " + " AND ".join(conditions)
        return self.query(sql + " ORDER BY t.id DESC", tuple(args))

    def ticket(self, ticket_id):
        rows = self.query("SELECT * FROM tickets WHERE id = ?", (ticket_id,))
        return rows[0] if rows else None

    def ajouter_ticket(self, **champs):
        champs = {k: v for k, v in champs.items() if k in TICKET_FIELDS}
        champs["cree_le"] = champs["maj_le"] = maintenant()
        if champs.get("statut") == "Résolu":
            champs["resolu_le"] = champs["maj_le"]
        cols = ", ".join(champs)
        with self.lock, self.conn:
            ticket_id = self.conn.execute(f"INSERT INTO tickets({cols}) VALUES({', '.join('?' * len(champs))})",
                                          tuple(champs.values())).lastrowid
            self._noter("Ticket", ticket_id, self._nom_ticket(ticket_id), "ajout", "", champs.get("titre", ""), MANUEL)
        return ticket_id

    def modifier_ticket(self, ticket_id, **champs):
        avant = self.ticket(ticket_id)
        champs["maj_le"] = maintenant()
        if "statut" in champs and avant:
            if champs["statut"] == "Résolu" and avant["statut"] != "Résolu":
                champs["resolu_le"] = champs["maj_le"]
            elif champs["statut"] != "Résolu":
                champs["resolu_le"] = ""
        self._update("tickets", TICKET_FIELDS + ("maj_le", "resolu_le"), ticket_id, champs)

    def supprimer_ticket(self, ticket_id):
        ticket = self.ticket(ticket_id)
        if not ticket:
            return
        with self.lock, self.conn:
            self._noter("Ticket", ticket_id, self._nom_ticket(ticket_id), "suppression", ticket["titre"], "", MANUEL)
            self.conn.execute("DELETE FROM tickets WHERE id = ?", (ticket_id,))

    def suivi_ticket(self, ticket_id):
        return self.query("SELECT * FROM tickets_suivi WHERE ticket_id = ? ORDER BY date, id", (ticket_id,))

    def ajouter_suivi(self, ticket_id, texte):
        self.execute("INSERT INTO tickets_suivi(ticket_id, date, texte) VALUES(?, ?, ?)",
                     (ticket_id, maintenant(), texte))

    def maintenance_par_pc(self):
        """{pc_id: (nb tickets non resolus, hors service)}"""
        return {r["pc_id"]: (r["n"], bool(r["hs"])) for r in self.query(
            "SELECT pc_id, COUNT(*) AS n, MAX(hors_service) AS hs FROM tickets "
            "WHERE statut != 'Résolu' AND pc_id IS NOT NULL GROUP BY pc_id")}

    # ------------------------------------------------------------ historique
    def ajouter_historique(self, pc_id, pc_nom, action, statut, detail=""):
        self.execute("INSERT INTO historique(date, pc_id, pc_nom, action, statut, detail) "
                     "VALUES(?, ?, ?, ?, ?, ?)", (maintenant(), pc_id, pc_nom, action, statut, detail))

    def historique(self, pc_id, limite=500):
        return self.query("SELECT * FROM historique WHERE pc_id = ? ORDER BY date DESC, id DESC LIMIT ?",
                          (pc_id, limite))

    # --------------------------------------------------------- modifications
    def modifications(self, objet="", objet_id=None, categorie="", texte="", limite=2000):
        """Modifications enregistrees, les plus recentes d'abord. texte : cherche aussi les anciennes valeurs."""
        conditions, args = [], []
        if objet:
            conditions.append("objet = ?")
            args.append(objet)
        if objet_id is not None:
            # SQLite peut reattribuer l'id d'un objet supprime : on s'arrete au dernier ajout de cet id
            conditions.append("objet_id = ? AND id >= COALESCE((SELECT MAX(id) FROM modifications "
                              "WHERE objet = ? AND objet_id = ? AND champ = 'ajout'), 0)")
            args += [objet_id, objet, objet_id]
        if categorie:
            champs = CATEGORIES_MODIFICATIONS[categorie][1]
            conditions.append(f"champ IN ({','.join('?' * len(champs))})")
            args += champs
        if texte:
            conditions.append("instr(lower(date || ' ' || objet || ' ' || objet_nom || ' ' || avant || ' ' || apres "
                              "|| ' ' || origine), lower(?)) > 0")
            args.append(texte)
        sql = "SELECT * FROM modifications" + (" WHERE " + " AND ".join(conditions) if conditions else "")
        return self.query(sql + " ORDER BY id DESC LIMIT ?", (*args, limite))

    def _noter(self, objet, objet_id, nom, champ, avant, apres, origine):
        """A appeler dans la transaction de la modification elle-meme."""
        self.conn.execute("INSERT INTO modifications(date, objet, objet_id, objet_nom, champ, avant, apres, origine) "
                          "VALUES(?, ?, ?, ?, ?, ?, ?, ?)",
                          (maintenant(), objet, objet_id, nom, champ, str(avant), str(apres), origine))

    def _texte(self, champ, valeur):
        """Valeur lisible : chemin de la salle ou du groupe au lieu de son id."""
        if valeur is None:
            return ""
        if champ == "salle_id":
            return self.chemins().get(valeur, "")
        if champ in ("groupe_id", "parent_id"):
            return self.chemins().get(("g", valeur), "")
        if champ == "hors_service":
            return "Oui" if valeur else "Non"
        return str(valeur)

    def _resume_pc(self, pc):
        infos = (("", self._texte("salle_id", pc.get("salle_id")) or "sans salle"), ("MAC ", pc.get("mac")),
                 ("IP ", pc.get("ip")), ("n° de série ", pc.get("numero_serie")))
        return ", ".join(libelle + v for libelle, v in infos if v)

    def _nom_ticket(self, ticket_id):
        t = self.query("SELECT COALESCE(p.nom, t.pc_nom) AS pc FROM tickets t LEFT JOIN pcs p ON p.id = t.pc_id "
                       "WHERE t.id = ?", (ticket_id,))
        return f"N° {ticket_id}" + (f" ({t[0]['pc']})" if t and t[0]["pc"] else "")

    # ----------------------------------------------------------------- outil
    def _update(self, table, autorises, row_id, champs, origine=MANUEL):
        champs = {k: v for k, v in champs.items() if k in autorises}
        if not champs:
            return
        sets = ", ".join(f"{k} = ?" for k in champs)
        objet, suivis = CHAMPS_SUIVIS[table]
        suivis = [k for k in suivis if k in champs]
        with self.lock, self.conn:
            avant = self.query(f"SELECT * FROM {table} WHERE id = ?", (row_id,)) if suivis else []
            changes = [(k, self._texte(k, avant[0][k]), self._texte(k, champs[k])) for k in suivis
                       if avant and avant[0][k] != champs[k]]
            self.conn.execute(f"UPDATE {table} SET {sets} WHERE id = ?", (*champs.values(), row_id))
            for k, ancien, nouveau in changes:
                nom = self._nom_ticket(row_id) if table == "tickets" else avant[0]["nom"]
                self._noter(objet, row_id, nom, k, ancien, nouveau, origine)
