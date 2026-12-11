"""
Deploiement postes - WAPT / PsExec / WOL
Conversion Python de "Install_a_distance - graphique.au3".

Prerequis : Python 3.8+ pour Windows (avec tkinter, installe par defaut),
            PsExec64.exe, psloggedon.exe et psshutdown.exe dans le dossier du script.
Lancement : python install_a_distance.py  (elevation admin demandee automatiquement)
"""

import ctypes
import os
import queue
import re
import socket
import subprocess
import sys
import threading
import time
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

# ============================================================================
# CONFIG PAR DEFAUT
# ============================================================================

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))

DEFAULT_IP = "172.22.119.255"
DEFAULT_CSV = os.path.join(SCRIPT_DIR, "salles", "profs-college.csv")
DEFAULT_USER = r"TLPU048\remymichel.laine"
DEFAULT_PASSWORD = "A_REMPLACER"
DEFAULT_APP = r"\\TLPU048-APP22\Logiciels\WAPT\waptsetup.exe /VERYSILENT"
DEFAULT_CONFIG_URL = ("https://a003-labo/wapt/conf.d/"
                      "default_70da88846f9dffe98bb594966cfe52ffd236345b7da4c2d4fd038c2799df5de3.json")

PSEXEC = os.path.join(SCRIPT_DIR, "PsExec64.exe")
PSLOGGEDON = os.path.join(SCRIPT_DIR, "psloggedon.exe")
PSSHUTDOWN = os.path.join(SCRIPT_DIR, "psshutdown.exe")

# ============================================================================
# MODE DEBUG
# ============================================================================
# SHOW_CONSOLE    = True  -> chaque commande s'ouvre dans une console visible
#                            (restant ouverte, sortie non capturee)
# USE_DETACH      = True  -> ajoute -d a PsExec64 (n'attend pas la fin du programme distant)
# DEBUG_MAX_HOSTS = 0     -> tous les postes ; n -> limite aux n premiers postes du CSV
# ============================================================================

SHOW_CONSOLE = False
USE_DETACH = False
DEBUG_MAX_HOSTS = 0

PING_TIMEOUT_S = 120
POLL_INTERVAL_S = 0.4

STATE_COLORS = {
    "OK": "#008000", "Réussi": "#008000",
    "ERREUR": "#C00000",
    "EN COURS": "#CC6600", "LANCEMENT": "#CC6600", "PING": "#CC6600",
    "VERIF": "#CC6600", "ARRET": "#CC6600",
    "ANNULE": "#808080",
    "SESSION ACTIVE": "#800080",
}

ERROR_MARKERS = ("error", "failed", "access is denied", "network path was not found",
                 "could not", "impossible", "not found")

NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
NEW_CONSOLE = getattr(subprocess, "CREATE_NEW_CONSOLE", 0)


# ============================================================================
# OUTILS (sans interface)
# ============================================================================

def ensure_admin():
    """Equivalent de #RequireAdmin : relance le script en administrateur si besoin."""
    if os.name != "nt":
        return
    try:
        if ctypes.windll.shell32.IsUserAnAdmin():
            return
    except OSError:
        return
    params = " ".join(f'"{a}"' for a in [os.path.abspath(__file__)] + sys.argv[1:])
    ret = ctypes.windll.shell32.ShellExecuteW(None, "runas", sys.executable, params, None, 1)
    if ret > 32:
        sys.exit(0)
    # Elevation refusee : on continue sans droits admin.


def read_csv_hosts(path):
    """Lit un CSV 'NOM_PC,AA:BB:CC:DD:EE:FF' -> liste de (nom, mac_sans_separateurs)."""
    with open(path, "rb") as f:
        raw = f.read()
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        encodings = ("utf-16",)
    else:
        encodings = ("utf-8-sig", "cp1252")
    for encoding in encodings:
        try:
            lines = raw.decode(encoding).splitlines()
            break
        except UnicodeDecodeError:
            continue
    else:
        raise ValueError("encodage du fichier non reconnu")

    hosts = []
    for num, line in enumerate(lines, 1):
        line = line.strip()
        if not line:
            continue
        cols = [c.strip() for c in line.split(",")]
        if len(cols) < 2:
            raise ValueError(f"ligne {num} invalide : {line!r}")
        mac = re.sub(r"[:\-\s]", "", cols[1])
        if not re.fullmatch(r"[0-9A-Fa-f]{12}", mac):
            raise ValueError(f"ligne {num} : adresse MAC invalide {cols[1]!r}")
        hosts.append((cols[0], mac.upper()))
    return hosts


def magic_packet(mac):
    return b"\xff" * 6 + bytes.fromhex(mac) * 16


def send_wol(broadcast_ip, mac):
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        return s.sendto(magic_packet(mac), (broadcast_ip, 7))


def ping(host, timeout_ms=250):
    try:
        r = subprocess.run(["ping", "-n", "1", "-w", str(timeout_ms), host],
                           capture_output=True, text=True, creationflags=NO_WINDOW,
                           timeout=timeout_ms / 1000 + 5)
    except (subprocess.TimeoutExpired, OSError):
        return False
    return r.returncode == 0 and "TTL=" in r.stdout.upper()


def mask_password(cmd):
    cmd = re.sub(r'(-p\s+")([^"]*)(")', r"\1********\3", cmd)
    return re.sub(r'(-p\s+)(?!")(\S+)', r"\1********", cmd)


def looks_like_error(text):
    s = text.lower()
    return any(m in s for m in ERROR_MARKERS)


def is_success(exit_code, out, err):
    return exit_code == 0 and not err.strip() and not looks_like_error(out)


def get_logged_on_user(text):
    s = text.lower()
    if any(m in s for m in ("no one is logged on", "no users are logged on", "nobody is logged on")):
        return ""
    m = re.search(r"([A-Za-z0-9._-]+\\[A-Za-z0-9._$-]+)", text)
    return m.group(1) if m else ""


def format_duration(seconds):
    seconds = int(seconds)
    return f"{seconds // 60} min {seconds % 60} s"


def kill_process_tree(pid):
    subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"],
                   capture_output=True, creationflags=NO_WINDOW)


class Job:
    """Commande lancee en arriere-plan avec capture de stdout/stderr."""

    def __init__(self, row, cmd):
        self.row = row
        self.cmd = cmd
        self.out = ""
        self.err = ""
        self.exit_code = None
        self.start = time.monotonic()
        self.finished = threading.Event()
        self.proc = None
        self.launch_error = None
        try:
            if SHOW_CONSOLE:
                self.proc = subprocess.Popen(f'cmd /d /k "{cmd}"', cwd=SCRIPT_DIR,
                                             creationflags=NEW_CONSOLE)
            else:
                self.proc = subprocess.Popen(cmd, cwd=SCRIPT_DIR, stdout=subprocess.PIPE,
                                             stderr=subprocess.PIPE, stdin=subprocess.DEVNULL,
                                             creationflags=NO_WINDOW)
        except OSError as e:
            self.launch_error = str(e)
            self.finished.set()
            return
        threading.Thread(target=self._wait, daemon=True).start()

    def _wait(self):
        out, err = self.proc.communicate()
        self.out = (out or b"").decode("cp850", errors="replace").replace("\r", "")
        self.err = (err or b"").decode("cp850", errors="replace").replace("\r", "")
        self.exit_code = self.proc.returncode
        self.finished.set()

    def kill(self):
        if self.proc and self.proc.poll() is None:
            kill_process_tree(self.proc.pid)


# ============================================================================
# APPLICATION
# ============================================================================

class App:
    def __init__(self, root):
        self.root = root
        self.hosts = []
        self.row_ids = []
        self.cancel = threading.Event()
        self.running = False
        self.close_after_task = False
        self.ui_queue = queue.Queue()
        self.cfg = {}

        root.title("Deploiement postes - WAPT / PsExec / WOL")
        root.geometry("1220x870")
        root.protocol("WM_DELETE_WINDOW", self.on_close)
        self._build_gui()
        root.after(100, self._process_ui_queue)

        if os.path.isfile(DEFAULT_CSV):
            self.load_csv()

    # ------------------------------------------------------------------ GUI
    def _build_gui(self):
        pad = {"padx": 4, "pady": 3}
        top = ttk.Frame(self.root, padding=10)
        top.pack(fill="x")
        top.columnconfigure(1, weight=1)

        self.var_ip = tk.StringVar(value=DEFAULT_IP)
        self.var_csv = tk.StringVar(value=DEFAULT_CSV)
        self.var_user = tk.StringVar(value=DEFAULT_USER)
        self.var_pass = tk.StringVar(value=DEFAULT_PASSWORD)
        self.var_app = tk.StringVar(value=DEFAULT_APP)
        self.var_url = tk.StringVar(value=DEFAULT_CONFIG_URL)

        ttk.Label(top, text="IP broadcast :").grid(row=0, column=0, sticky="w", **pad)
        ttk.Entry(top, textvariable=self.var_ip, width=25).grid(row=0, column=1, sticky="w", **pad)

        ttk.Label(top, text="CSV salle :").grid(row=1, column=0, sticky="w", **pad)
        csv_frame = ttk.Frame(top)
        csv_frame.grid(row=1, column=1, sticky="ew", **pad)
        csv_frame.columnconfigure(0, weight=1)
        ttk.Entry(csv_frame, textvariable=self.var_csv).grid(row=0, column=0, sticky="ew")
        self.btn_browse = ttk.Button(csv_frame, text="Parcourir...", command=self.browse_csv)
        self.btn_browse.grid(row=0, column=1, padx=(6, 0))
        self.btn_load = ttk.Button(csv_frame, text="Charger CSV", command=self.load_csv)
        self.btn_load.grid(row=0, column=2, padx=(6, 0))

        ttk.Label(top, text="Utilisateur :").grid(row=2, column=0, sticky="w", **pad)
        cred = ttk.Frame(top)
        cred.grid(row=2, column=1, sticky="w", **pad)
        ttk.Entry(cred, textvariable=self.var_user, width=35).pack(side="left")
        ttk.Label(cred, text="Mot de passe :").pack(side="left", padx=(20, 6))
        ttk.Entry(cred, textvariable=self.var_pass, show="*", width=30).pack(side="left")

        ttk.Label(top, text="Commande a deployer :").grid(row=3, column=0, sticky="w", **pad)
        ttk.Entry(top, textvariable=self.var_app).grid(row=3, column=1, sticky="ew", **pad)

        ttk.Label(top, text="URL config WAPT :").grid(row=4, column=0, sticky="w", **pad)
        ttk.Entry(top, textvariable=self.var_url).grid(row=4, column=1, sticky="ew", **pad)

        btns = ttk.Frame(self.root, padding=(10, 0))
        btns.pack(fill="x")
        self.btn_wake = ttk.Button(btns, text="Demarrer les PC", command=lambda: self.start_task(self.task_wake))
        self.btn_uninst = ttk.Button(btns, text="Desinstaller WAPT", command=lambda: self.start_task(self.task_uninstall))
        self.btn_deploy = ttk.Button(btns, text="Deployer WAPT", command=lambda: self.start_task(self.task_deploy))
        self.btn_config = ttk.Button(btns, text="Configurer WAPT", command=lambda: self.start_task(self.task_config))
        self.btn_shut = ttk.Button(btns, text="Eteindre les PC", command=lambda: self.start_task(self.task_shutdown))
        self.btn_cancel = ttk.Button(btns, text="Annuler", command=self.request_cancel, state="disabled")
        self.btn_save = ttk.Button(btns, text="Exporter journal", command=self.export_log)
        self.btn_clear = ttk.Button(btns, text="Vider journal", command=self.clear_log)
        for b in (self.btn_wake, self.btn_uninst, self.btn_deploy, self.btn_config, self.btn_shut,
                  self.btn_cancel, self.btn_save, self.btn_clear):
            b.pack(side="left", padx=4, pady=8, ipady=4)
        self.busy_buttons = (self.btn_browse, self.btn_load, self.btn_wake, self.btn_uninst,
                             self.btn_deploy, self.btn_config, self.btn_shut, self.btn_clear)

        grp = ttk.LabelFrame(self.root, text="Suivi de tache", padding=8)
        grp.pack(fill="x", padx=10, pady=4)
        grp.columnconfigure(1, weight=1)
        self.lbl_task = ttk.Label(grp, text="Aucune")
        self.lbl_pc = ttk.Label(grp, text="-")
        self.lbl_status = ttk.Label(grp, text="En attente")
        ttk.Label(grp, text="Tache :").grid(row=0, column=0, sticky="w")
        self.lbl_task.grid(row=0, column=1, sticky="w")
        ttk.Label(grp, text="Etat :").grid(row=0, column=2, sticky="w", padx=(20, 4))
        self.lbl_status.grid(row=0, column=3, sticky="w")
        ttk.Label(grp, text="Poste :").grid(row=1, column=0, sticky="w")
        self.lbl_pc.grid(row=1, column=1, sticky="w")
        self.progress = ttk.Progressbar(grp, maximum=100)
        self.progress.grid(row=2, column=0, columnspan=3, sticky="ew", pady=(6, 0))
        self.lbl_pct = ttk.Label(grp, text="0 %", width=6, anchor="e")
        self.lbl_pct.grid(row=2, column=3, sticky="e", pady=(6, 0))

        panes = ttk.PanedWindow(self.root, orient="horizontal")
        panes.pack(fill="both", expand=True, padx=10, pady=(4, 10))

        left = ttk.Frame(panes)
        ttk.Label(left, text="Machines :").pack(anchor="w")
        cols = ("pc", "mac", "etat", "detail")
        self.tree = ttk.Treeview(left, columns=cols, show="headings")
        for col, title, width in zip(cols, ("Nom du PC", "Adresse MAC", "Etat", "Detail"),
                                     (180, 130, 110, 180)):
            self.tree.heading(col, text=title)
            self.tree.column(col, width=width)
        for state, color in STATE_COLORS.items():
            self.tree.tag_configure(state, foreground=color)
        sb = ttk.Scrollbar(left, command=self.tree.yview)
        self.tree.configure(yscrollcommand=sb.set)
        sb.pack(side="right", fill="y")
        self.tree.pack(fill="both", expand=True)
        panes.add(left, weight=1)

        right = ttk.Frame(panes)
        ttk.Label(right, text="Journal detaille :").pack(anchor="w")
        self.txt_log = tk.Text(right, wrap="word", state="disabled")
        sb2 = ttk.Scrollbar(right, command=self.txt_log.yview)
        self.txt_log.configure(yscrollcommand=sb2.set)
        sb2.pack(side="right", fill="y")
        self.txt_log.pack(fill="both", expand=True)
        panes.add(right, weight=1)

    # ------------------------------------------------- communication thread -> UI
    def ui(self, func, *args):
        """Appelable depuis n'importe quel thread : execute func dans le thread UI."""
        self.ui_queue.put((func, args))

    def _process_ui_queue(self):
        try:
            while True:
                func, args = self.ui_queue.get_nowait()
                func(*args)
        except queue.Empty:
            pass
        self.root.after(100, self._process_ui_queue)

    def log(self, text):
        line = f"[{time.strftime('%H:%M:%S')}] {text}"
        print(line)
        self.ui(self._append_log, line + "\n")

    def _append_log(self, line):
        self.txt_log.configure(state="normal")
        self.txt_log.insert("end", line)
        self.txt_log.see("end")
        self.txt_log.configure(state="disabled")

    def set_label(self, label, text):
        self.ui(label.configure, {"text": text})

    def set_row(self, row, state, detail=""):
        def apply():
            if 0 <= row < len(self.row_ids):
                pc, mac = self.hosts[row]
                self.tree.item(self.row_ids[row], values=(pc, mac, state, detail), tags=(state,))
        self.ui(apply)

    def update_progress(self, done, total, status=""):
        pct = max(0, min(100, int(done * 100 / total))) if total > 0 else 0
        self.ui(self.progress.configure, {"value": pct})
        self.set_label(self.lbl_pct, f"{pct} %")
        if status:
            self.set_label(self.lbl_status, status)

    # ------------------------------------------------------------- actions UI
    def browse_csv(self):
        f = filedialog.askopenfilename(title="Choisir le fichier CSV", initialdir=SCRIPT_DIR,
                                       filetypes=[("Fichiers CSV", "*.csv"), ("Tous les fichiers", "*.*")])
        if f:
            self.var_csv.set(os.path.normpath(f))

    def clear_log(self):
        self.txt_log.configure(state="normal")
        self.txt_log.delete("1.0", "end")
        self.txt_log.configure(state="disabled")
        self.log("Journal vide.")

    def export_log(self):
        f = filedialog.asksaveasfilename(title="Exporter le journal", initialdir=SCRIPT_DIR,
                                         initialfile="journal_deploiement.txt", defaultextension=".txt",
                                         filetypes=[("Fichier texte", "*.txt")])
        if not f:
            return
        try:
            with open(f, "w", encoding="utf-8") as fh:
                fh.write(self.txt_log.get("1.0", "end-1c"))
        except OSError as e:
            messagebox.showerror("Erreur", f"Impossible d'ecrire le fichier.\n{e}")
            return
        self.log(f"Journal exporte vers : {f}")

    def request_cancel(self):
        if self.running and not self.cancel.is_set():
            self.cancel.set()
            self.lbl_status.configure(text="Annulation demandee...")
            self.log("Annulation demandee par l'utilisateur.")

    def on_close(self):
        if self.running:
            self.close_after_task = True
            if not self.cancel.is_set():
                self.cancel.set()
                self.lbl_status.configure(text="Annulation demandee...")
                self.log("Fermeture demandee : annulation de la tache en cours.")
        else:
            self.root.destroy()

    def set_busy(self, busy):
        for b in self.busy_buttons:
            b.configure(state="disabled" if busy else "normal")
        self.btn_cancel.configure(state="normal" if busy else "disabled")

    def load_csv(self):
        path = self.var_csv.get().strip()
        self.begin_task("Chargement du fichier CSV", 1)
        self.lbl_pc.configure(text=path)
        try:
            hosts = read_csv_hosts(path)
        except FileNotFoundError:
            self.log(f"ERREUR : fichier introuvable : {path}")
            self.end_task("Erreur")
            messagebox.showerror("Erreur", f"Fichier introuvable : {path}")
            return
        except (OSError, ValueError) as e:
            self.log(f"ERREUR : lecture du CSV impossible : {e}")
            self.end_task("Erreur")
            messagebox.showerror("Erreur CSV", f"Impossible de lire le fichier CSV.\n{e}")
            return

        self.hosts = hosts
        self.tree.delete(*self.tree.get_children())
        self.row_ids = [self.tree.insert("", "end", values=(pc, mac, "PRET", "-")) for pc, mac in hosts]
        self.log("CSV charge.")
        self.log(f"Nombre de postes trouves : {len(hosts)}")
        self.end_task("CSV charge")

    # ------------------------------------------------------- cycle de tache
    def start_task(self, func):
        if self.running:
            return
        if not self.hosts:
            messagebox.showwarning("CSV non charge", "Charge d'abord un fichier CSV contenant des machines.")
            return
        self.cfg = {
            "ip": self.var_ip.get().strip(),
            "user": self.var_user.get(),
            "password": self.var_pass.get(),
            "app": self.var_app.get().strip(),
            "url": self.var_url.get().strip(),
        }
        threading.Thread(target=self._run_task, args=(func,), daemon=True).start()

    def _run_task(self, func):
        try:
            func()
        except Exception as e:  # filet de securite : ne jamais laisser l'UI bloquee
            self.log(f"ERREUR inattendue : {e!r}")
            self.ui(self.end_task, "Erreur")

    def begin_task(self, name, total):
        """Doit etre appele dans le thread UI."""
        self.running = True
        self.cancel.clear()
        self.task_name = name
        self.task_start = time.monotonic()
        self.set_busy(True)
        self.lbl_task.configure(text=name)
        self.lbl_pc.configure(text="-")
        self.lbl_status.configure(text="Initialisation...")
        self.progress.configure(value=0)
        self.lbl_pct.configure(text="0 %")
        self.log("=" * 60)
        self.log(f"Debut de la tache : {name}")
        self.log(f"Nombre de postes cibles : {total}")
        self.log(f"Mode debug : SHOW_CONSOLE={SHOW_CONSOLE} | USE_DETACH={USE_DETACH} "
                 f"| DEBUG_MAX_HOSTS={DEBUG_MAX_HOSTS}")

    def end_task(self, final_status):
        """Doit etre appele dans le thread UI."""
        cancelled = self.cancel.is_set()
        if not cancelled:
            self.progress.configure(value=100)
            self.lbl_pct.configure(text="100 %")
        status = "Annule" if cancelled else final_status
        self.lbl_pc.configure(text="-")
        self.lbl_status.configure(text=status)
        self.log(f"Fin de la tache : {self.task_name}")
        self.log(f"Duree totale : {format_duration(time.monotonic() - self.task_start)}")
        self.log(f"Statut final : {status}")
        self.log("=" * 60)
        self.running = False
        self.set_busy(False)
        if self.close_after_task:
            self.root.after(300, self.root.destroy)

    def begin(self, name):
        """Depuis le thread de travail : demarre la tache et attend que l'UI soit prete."""
        ready = threading.Event()
        count = self.target_count()
        self.ui(lambda: (self.begin_task(name, count), ready.set()))
        ready.wait()
        return count

    def finish(self, status):
        self.ui(self.end_task, status)

    def target_count(self):
        n = len(self.hosts)
        return min(n, DEBUG_MAX_HOSTS) if DEBUG_MAX_HOSTS > 0 else n

    def psexec_creds(self):
        return f'-u "{self.cfg["user"]}" -p "{self.cfg["password"]}"'

    # --------------------------------------------------- execution parallele
    def launch(self, row, cmd, state, detail, message, extra_log=None):
        pc = self.hosts[row][0]
        self.set_label(self.lbl_pc, pc)
        self.set_row(row, state, detail)
        self.log(f"[{pc}] {message}")
        if extra_log:
            self.log(f"[{pc}] {extra_log}")
        self.log(f"[{pc}] Commande : {mask_password(cmd)}")
        job = Job(row, cmd)
        if job.proc:
            self.log(f"[{pc}] PID local = {job.proc.pid}")
            if state == "LANCEMENT":
                self.set_row(row, "EN COURS", "Commande envoyee")
        return job

    def run_parallel(self, jobs, label):
        total = len(jobs)
        pending = list(jobs)
        done = ok = err = cancelled = 0

        while pending:
            if self.cancel.is_set():
                for job in pending:
                    job.kill()
                    self.set_row(job.row, "ANNULE", "Tache interrompue")
                    self.log(f"[{self.hosts[job.row][0]}] ANNULE")
                    done += 1
                    cancelled += 1
                self.update_progress(done, total, "Annulation en cours...")
                break

            for job in [j for j in pending if j.finished.is_set()]:
                pending.remove(job)
                pc = self.hosts[job.row][0]
                done += 1
                if job.launch_error:
                    self.set_row(job.row, "ERREUR", "Lancement impossible")
                    self.log(f"[{pc}] ERREUR : lancement impossible ({job.launch_error}).")
                    err += 1
                else:
                    self.log(f"[{pc}] Fin de commande. ExitCode={job.exit_code} | "
                             f"Duree={format_duration(time.monotonic() - job.start)}")
                    self.log(f"[{pc}] STDOUT : {job.out.strip() or '<vide>'}")
                    self.log(f"[{pc}] STDERR : {job.err.strip() or '<vide>'}")
                    if job.exit_code == 0:
                        self.set_row(job.row, "Réussi", f"ExitCode {job.exit_code}")
                        ok += 1
                    else:
                        self.set_row(job.row, "ERREUR", f"ExitCode {job.exit_code}")
                        err += 1
                self.update_progress(done, total, "Execution en parallele...")

            if pending:
                self.set_label(self.lbl_pc, self.hosts[pending[0].row][0])
                time.sleep(POLL_INTERVAL_S)

        self.log(f"Resume {label} : OK={ok} | ERREURS={err} | ANNULES={cancelled}")

    def wait_ping(self, rows, want_up, wait_detail, ok_detail, ok_log, ko_detail, ko_log, status):
        """Ping en boucle les postes jusqu'a l'etat voulu (allume/eteint) ou timeout."""
        start = time.monotonic()
        pending = list(rows)
        total = len(rows)
        for row in pending:
            self.set_row(row, "PING", wait_detail)

        while pending:
            if self.cancel.is_set():
                for row in pending:
                    self.set_row(row, "ANNULE", "Annulation utilisateur")
                return
            for row in list(pending):
                if self.cancel.is_set():
                    break
                pc = self.hosts[row][0]
                self.set_label(self.lbl_pc, pc)
                if ping(pc) == want_up:
                    self.set_row(row, "OK", ok_detail)
                    self.log(f"[{pc}] {ok_log}")
                    pending.remove(row)
                elif time.monotonic() - start > PING_TIMEOUT_S:
                    self.set_row(row, "ERREUR", ko_detail)
                    self.log(f"[{pc}] {ko_log}")
                    pending.remove(row)
            self.update_progress(total - len(pending), total, status)
            time.sleep(POLL_INTERVAL_S)

    # ------------------------------------------------------------- taches
    def task_wake(self):
        count = self.begin("Demarrage des postes (Wake-on-LAN)")
        ip = self.cfg["ip"]
        rows = []
        for row in range(count):
            if self.cancel.is_set():
                break
            pc, mac = self.hosts[row]
            self.set_label(self.lbl_pc, pc)
            self.set_row(row, "EN COURS", "Envoi WOL")
            self.log(f"[{pc}] Envoi du magic packet sur {ip} / MAC={mac}")
            try:
                sent = send_wol(ip, mac)
                self.log(f"[{pc}] Octets envoyes = {sent}")
                rows.append(row)
            except OSError as e:
                self.set_row(row, "ERREUR", "Envoi WOL impossible")
                self.log(f"[{pc}] ERREUR : envoi WOL impossible : {e}")

        self.wait_ping(rows, True, "Attente reponse",
                       "Repond au ping", "OK : le poste repond au ping.",
                       "Pas de reponse ping", "ERREUR : aucune reponse apres reveil.",
                       "Verification des reponses ping...")
        self.finish("Demarrage termine")

    def _psexec_task(self, title, label, detail, message, build_args, extra_log=None):
        count = self.begin(title)
        detach = "-d " if USE_DETACH else ""
        jobs = []
        for row in range(count):
            if self.cancel.is_set():
                break
            pc = self.hosts[row][0]
            cmd = f'"{PSEXEC}" /accepteula {detach}{build_args(pc)}'
            jobs.append(self.launch(row, cmd, "LANCEMENT", detail, message, extra_log))
        self.run_parallel(jobs, label)
        return jobs

    def task_uninstall(self):
        self._psexec_task(
            "Desinstallation de WAPT", "Desinstallation WAPT", "Desinstallation",
            "Lancement de la desinstallation.",
            lambda pc: (f"-h -n 20000 -realtime \\\\{pc} {self.psexec_creds()} "
                        r"C:\progra~2\wapt\unins000.exe /VERYSILENT /purge_wapt_dir=1"))
        self.finish("Desinstallation terminee")

    def task_deploy(self):
        self._psexec_task(
            "Deploiement de WAPT", "Deploiement WAPT", "Deploiement",
            "Lancement du deploiement.",
            lambda pc: f"-i -c -f -h -n 20000 -realtime \\\\{pc} {self.psexec_creds()} {self.cfg['app']}")
        self.finish("Deploiement termine")

    def task_config(self):
        url = self.cfg["url"]
        self._psexec_task(
            "Configuration de WAPT", "Configuration WAPT", "Configuration",
            "Lancement de la configuration.",
            lambda pc: (f"-i -h -n 20000 -realtime \\\\{pc} {self.psexec_creds()} "
                        rf'C:\progra~2\wapt\wapt-get.exe reset-config-from-url "{url}"'),
            extra_log=f"URL : {url}")
        self.finish("Configuration terminee")

    def task_shutdown(self):
        count = self.begin("Extinction des postes")

        self.log("Phase 1 : verification des sessions avec psloggedon.exe")
        checks = []
        for row in range(count):
            if self.cancel.is_set():
                break
            pc = self.hosts[row][0]
            checks.append(self.launch(row, f'"{PSLOGGEDON}" \\\\{pc} -accepteula',
                                      "VERIF", "Controle session", "Verification session."))
        self.run_parallel(checks, "Verification sessions")
        if self.cancel.is_set():
            self.finish("Extinction annulee")
            return

        self.log("Phase 2 : analyse des sessions detectees")
        to_stop = []
        for job in checks:
            pc = self.hosts[job.row][0]
            if job.launch_error or not is_success(job.exit_code, job.out, job.err):
                self.set_row(job.row, "ERREUR", "Controle session KO")
                self.log(f"[{pc}] ERREUR : verification de session non exploitable, extinction ignoree.")
                continue
            user = get_logged_on_user(job.out + "\n" + job.err)
            if user:
                self.set_row(job.row, "SESSION ACTIVE", user)
                self.log(f"[{pc}] Session active detectee : {user}")
            else:
                to_stop.append(job.row)
                self.set_row(job.row, "ARRET", "Pret a eteindre")
                self.log(f"[{pc}] Aucun utilisateur detecte, extinction autorisee.")

        if not to_stop:
            self.log("Aucun poste eligible a l'extinction.")
            self.finish("Aucun poste a eteindre")
            return

        self.log("Phase 3 : lancement des extinctions en parallele")
        stops = []
        for row in to_stop:
            if self.cancel.is_set():
                break
            pc = self.hosts[row][0]
            cmd = f'"{PSSHUTDOWN}" \\\\{pc} {self.psexec_creds()} -f -s -accepteula'
            stops.append(self.launch(row, cmd, "ARRET", "Commande envoyee", "Envoi commande d'extinction."))
        self.run_parallel(stops, "Commande extinction")
        if self.cancel.is_set():
            self.finish("Extinction annulee")
            return

        self.log("Phase 4 : verification de l'arret des postes")
        self.wait_ping(to_stop, False, "Attente extinction",
                       "Poste eteint", "OK : le poste ne repond plus au ping.",
                       "Toujours joignable", "ERREUR : le poste est toujours joignable.",
                       "Verification des extinctions...")
        self.finish("Extinction terminee")


def main():
    ensure_admin()
    root = tk.Tk()
    App(root)
    root.mainloop()


if __name__ == "__main__":
    main()
