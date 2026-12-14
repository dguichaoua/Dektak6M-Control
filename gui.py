import os
import re
import csv
import time
import atexit
import threading
import tkinter as tk
from tkinter import ttk, filedialog, messagebox, simpledialog

import numpy as np
import serial.tools.list_ports

import matplotlib
matplotlib.use("TkAgg")
from matplotlib.figure import Figure
from matplotlib.backends.backend_tkagg import FigureCanvasTkAgg
from matplotlib.patches import Rectangle

try:
    import cv2
    HAS_CV2 = True
except ImportError:
    HAS_CV2 = False

from config import ConfigManager
from controller import DektakController
from assets import load_icons
from processing import (
    z_unit_factor,
    level_profile_between_cursors,
    evaluate_cursors,
    format_delta_z,
    generate_demo_profile,
    normalize_acquisition_record,
    save_project_file,
    load_project_file,
    save_acquisition_csv,
    update_acquisition_csv,
    load_acquisition_csv,
)


class DektakApp(tk.Tk):
    def __init__(self, base_dir: str):
        super().__init__(className="Dektak6M")
        self.title("Dektak 6M - Surface Profiler Control & Acquisition")
        self.geometry("1360x840")
        try:
            self.state("zoomed")          # Windows / macOS
        except tk.TclError:
            self.attributes("-zoomed", True)  # Linux (Ubuntu / Mint / X11)

        # Icône de la fenêtre et de la barre des tâches
        icon_path = os.path.join(base_dir, "dektak_icon.png")
        if os.path.exists(icon_path):
            self._app_icon = tk.PhotoImage(file=icon_path)
            self.iconphoto(True, self._app_icon)

        self.protocol("WM_DELETE_WINDOW", self.on_close)

        self._closing = False
        atexit.register(self._emergency_cleanup_on_exit)

        self.base_dir = base_dir
        self.data_dir = os.path.join(self.base_dir, "Data")
        self.projects_dir = os.path.join(self.base_dir, "Projects")
        os.makedirs(self.data_dir, exist_ok=True)
        os.makedirs(self.projects_dir, exist_ok=True)

        self.cfg = ConfigManager(self.base_dir)
        self.ctrl = DektakController(
            self.cfg,
            log_callback=self.append_log,
            status_callback=self.update_conn_status
        )

        sc = self.cfg.data["scan_defaults"]

        self.led_value = tk.IntVar(value=sc["led_brightness"])
        self.scan_length_um = tk.DoubleVar(value=sc["length_um"])
        self.scan_points = tk.IntVar(value=sc["points"])
        self.scan_duration_s = tk.DoubleVar(value=sc["duration_s"])
        self.stylus_force_mg = tk.DoubleVar(value=sc["force_mg"])
        self.gain_index = tk.IntVar(value=sc["gain_index"])
        self.scan_type = tk.IntVar(value=sc.get("scan_type", 0))
        self.z_unit = tk.StringVar(value=sc.get("z_unit", "nm"))
        self.conn_status_var = tk.StringVar(value="Disconnected")

        self.x_data = np.linspace(0.0, float(sc["length_um"]), 500)
        self.z_raw_angstrom = np.zeros_like(self.x_data)
        self.z_display_angstrom = np.zeros_like(self.x_data)

        self.r_pos_um = tk.DoubleVar(value=round(self.x_data[-1] * 0.1, 1))
        self.m_pos_um = tk.DoubleVar(value=round(self.x_data[-1] * 0.9, 1))
        self.r_span_um = tk.DoubleVar(value=0.0)
        self.m_span_um = tk.DoubleVar(value=0.0)
        self.dragging_cursor = None

        self.cam_active = False
        self.cap = None
        self.bg_image_artist = None
        self.available_cameras = []

        self.view_mode = "profile"
        self.reticle_artists = []

        # Liste structurée des profils du projet courant (vierge au démarrage)
        self.acquisition_records = []
        self.active_acq_index = None
        self.current_project_path = None
        self._suppress_tree_select = False

        self.icons = load_icons()

        self._build_ui()
        self._init_blank_project(ask_confirm=False, log_msg=False)
        self.append_log("[OK] New blank project ready.")

        self.after(150, self._startup_tasks)

    def _startup_tasks(self):
        self.ctrl.autoload_system_files()
        threading.Thread(target=self._refresh_camera_list, daemon=True).start()

    def _scan_data_folder_initial(self):
        """Charge ou rafraîchit la liste des fichiers Profile*.csv présents dans ./Data en préservant les métadonnées existantes."""
        if not os.path.isdir(self.data_dir):
            return
        files = sorted(
            f for f in os.listdir(self.data_dir)
            if f.lower().endswith(".csv") and f.startswith("Profile")
        )
        existing_by_file = {rec["file"]: rec for rec in self.acquisition_records}
        merged = []
        for f in files:
            if f in existing_by_file:
                merged.append(existing_by_file[f])
            else:
                merged.append(normalize_acquisition_record(f))
        active_file = (
            self.acquisition_records[self.active_acq_index]["file"]
            if self.active_acq_index is not None and 0 <= self.active_acq_index < len(self.acquisition_records)
            else None
        )
        self._set_acquisition_records(merged, select_file=active_file)

    def _restore_last_session(self):
        last_sess = self.cfg.data.get("last_session")
        if not isinstance(last_sess, dict):
            return
        try:
            x_arr = np.array(last_sess.get("x_um", []), dtype=float)
            z_raw = np.array(last_sess.get("z_raw_angstrom", []), dtype=float)
            z_disp = np.array(last_sess.get("z_display_angstrom", z_raw), dtype=float)
            if len(x_arr) > 1 and len(x_arr) == len(z_disp):
                self.x_data = x_arr
                self.z_raw_angstrom = z_raw if len(z_raw) == len(x_arr) else z_disp.copy()
                self.z_display_angstrom = z_disp
                saved_at = last_sess.get("saved_at", "")
                if saved_at:
                    self.append_log(f"[OK] Previous session restored ({saved_at}, {len(x_arr)} pts).")
        except Exception:
            pass

    # --------------------------------------------------------------------------
    # UI CONSTRUCTION
    # --------------------------------------------------------------------------
    def _build_ui(self):
        style = ttk.Style(self)
        style.configure(
            "Stop.TButton",
            foreground="#b30000",
            font=("Arial", 9, "bold")
        )

        toolbar = ttk.Frame(self, padding=(4, 4), relief=tk.RAISED)
        toolbar.pack(side=tk.TOP, fill=tk.X)

        self.btn_connect = ttk.Button(toolbar, text="Connect", width=9, command=self.cmd_connect)
        self.btn_connect.pack(side=tk.LEFT, padx=2, fill=tk.Y)

        ttk.Separator(toolbar, orient=tk.VERTICAL).pack(side=tk.LEFT, fill=tk.Y, padx=4)

        # Bloc LED : bouton [-], colonne centrale ("LED:" au-dessus de la valeur), bouton [+]
        led_box = ttk.Frame(toolbar)
        led_box.pack(side=tk.LEFT, padx=2, fill=tk.Y)

        ttk.Button(
            led_box,
            image=self.icons["led_moins"],
            width=3,
            command=lambda: self.cmd_led(-10)
        ).pack(side=tk.LEFT, padx=1, fill=tk.Y)

        led_val_frame = ttk.Frame(led_box)
        led_val_frame.pack(side=tk.LEFT, padx=3)
        ttk.Label(led_val_frame, text="LED:", font=("Arial", 8), anchor="center").pack(side=tk.TOP)
        ttk.Label(
            led_val_frame,
            textvariable=self.led_value,
            width=3,
            anchor="center",
            font=("Arial", 9, "bold")
        ).pack(side=tk.TOP)

        ttk.Button(
            led_box,
            image=self.icons["led_plus"],
            width=3,
            command=lambda: self.cmd_led(+10)
        ).pack(side=tk.LEFT, padx=1, fill=tk.Y)

        ttk.Separator(toolbar, orient=tk.VERTICAL).pack(side=tk.LEFT, fill=tk.Y, padx=4)

        ttk.Button(
            toolbar, text="", image=self.icons["tour_down"], compound=tk.LEFT, width=4,
            command=self.cmd_tower_down
        ).pack(side=tk.LEFT, padx=1, fill=tk.Y)
        ttk.Button(
            toolbar, text="", image=self.icons["tour_up"], compound=tk.LEFT, width=4,
            command=self.cmd_tower_up
        ).pack(side=tk.LEFT, padx=1, fill=tk.Y)

        ttk.Separator(toolbar, orient=tk.VERTICAL).pack(side=tk.LEFT, fill=tk.Y, padx=4)

        ttk.Button(
            toolbar, text="", image=self.icons["stylus_down"], compound=tk.LEFT, width=4,
            command=self.cmd_stylus_engage
        ).pack(side=tk.LEFT, padx=1, fill=tk.Y)
        ttk.Button(
            toolbar, text="", image=self.icons["stylus_release"], compound=tk.LEFT, width=4,
            command=self.cmd_stylus_release
        ).pack(side=tk.LEFT, padx=1, fill=tk.Y)

        ttk.Separator(toolbar, orient=tk.VERTICAL).pack(side=tk.LEFT, fill=tk.Y, padx=4)

        self.btn_scan = ttk.Button(
            toolbar, text="", image=self.icons["start_scan"], compound=tk.LEFT, width=4,
            command=self.cmd_start_scan
        )
        self.btn_scan.pack(side=tk.LEFT, padx=2, fill=tk.Y)

        ttk.Button(
            toolbar,
            text="",
            image=self.icons["stop"],
            compound=tk.LEFT,
            style="Stop.TButton",
            width=7,
            command=self.cmd_emergency_stop
        ).pack(side=tk.LEFT, padx=2, fill=tk.Y)

        ttk.Separator(toolbar, orient=tk.VERTICAL).pack(side=tk.LEFT, fill=tk.Y, padx=4)

        ttk.Button(
            toolbar,
            text="",
            image=self.icons["level_rm"],
            compound=tk.LEFT,
            width=6,
            command=self.cmd_level_trace
        ).pack(side=tk.LEFT, padx=2, fill=tk.Y)

        ttk.Button(
            toolbar,
            text="Reset",
            image=self.icons["reset_level"],
            compound=tk.LEFT,
            width=6,
            command=self.cmd_reset_level
        ).pack(side=tk.LEFT, padx=2, fill=tk.Y)

        ttk.Separator(toolbar, orient=tk.VERTICAL).pack(side=tk.LEFT, fill=tk.Y, padx=4)

        self.btn_cam = ttk.Button(
            toolbar,
            text="OFF",
            image=self.icons["cam_off"],
            compound=tk.LEFT,
            width=6,
            command=self.cmd_toggle_camera
        )
        self.btn_cam.pack(side=tk.LEFT, padx=2, fill=tk.Y)

        self.btn_view_mode = ttk.Button(
            toolbar,
            text="Aim View",
            image=self.icons["mire_on_off"],
            compound=tk.LEFT,
            width=6,
            command=self.cmd_toggle_view_mode
        )
        self.btn_view_mode.pack(side=tk.LEFT, padx=2, fill=tk.Y)

        # Barre de statut tout en bas
        status_bar = ttk.Frame(self, relief=tk.SUNKEN, padding=(6, 2))
        status_bar.pack(side=tk.BOTTOM, fill=tk.X)
        ttk.Label(status_bar, text="Status:").pack(side=tk.LEFT)
        ttk.Label(status_bar, textvariable=self.conn_status_var, font=("Arial", 9, "bold")).pack(side=tk.LEFT, padx=6)

        # Zone principale (panneau gauche + graphique à droite)
        main_pane = ttk.PanedWindow(self, orient=tk.HORIZONTAL)
        main_pane.pack(side=tk.TOP, fill=tk.BOTH, expand=True, padx=5, pady=5)

        left_frame = ttk.Frame(main_pane, width=340)
        main_pane.add(left_frame, weight=0)

        # --- Hardware Devices ---
        hw_box = ttk.LabelFrame(left_frame, text="Hardware Devices", padding=8)
        hw_box.pack(side=tk.TOP, fill=tk.X, pady=(0, 8))

        ttk.Label(hw_box, text="COM Port:").grid(row=0, column=0, sticky="w", pady=3)
        port_row = ttk.Frame(hw_box)
        port_row.grid(row=0, column=1, sticky="e", pady=3)
        self.port_combo = ttk.Combobox(port_row, width=18)
        self.port_combo.pack(side=tk.LEFT)
        ttk.Button(port_row, text="↻", width=2, command=self._refresh_port_list).pack(side=tk.LEFT, padx=(2, 0))
        self._refresh_port_list(initial=True)

        ttk.Label(hw_box, text="USB Camera:").grid(row=1, column=0, sticky="w", pady=3)
        cam_row = ttk.Frame(hw_box)
        cam_row.grid(row=1, column=1, sticky="e", pady=3)
        self.cam_combo = ttk.Combobox(cam_row, state="readonly", width=18)
        self.cam_combo.pack(side=tk.LEFT)
        ttk.Button(cam_row, text="↻", width=2, command=self._refresh_camera_list).pack(side=tk.LEFT, padx=(2, 0))

        # --- Scan Parameters ---
        param_box = ttk.LabelFrame(left_frame, text="Scan Parameters", padding=8)
        param_box.pack(side=tk.TOP, fill=tk.X, pady=(0, 8))

        self._add_param_row(param_box, 0, "Scan Length (µm):", self.scan_length_um)
        self._add_param_row(param_box, 1, "Points (samples):", self.scan_points)
        self._add_param_row(param_box, 2, "Duration (sec):", self.scan_duration_s)
        self._add_param_row(param_box, 3, "Stylus Force (mg):", self.stylus_force_mg)

        ttk.Label(param_box, text="Measurement Range:").grid(row=4, column=0, sticky="w", pady=3)
        self.range_cb = ttk.Combobox(
            param_box,
            values=["0: 6.55 µm (65.5 kÅ)", "1: 65.5 µm (655 kÅ)", "2: 262 µm (2620 kÅ)"],
            state="readonly",
            width=18
        )
        self.range_cb.current(min(2, max(0, self.gain_index.get())))
        self.range_cb.bind("<<ComboboxSelected>>", lambda e: self.gain_index.set(self.range_cb.current()))
        self.range_cb.grid(row=4, column=1, sticky="e", pady=3)

        ttk.Label(param_box, text="Z Display Unit:").grid(row=5, column=0, sticky="w", pady=3)
        self.unit_cb = ttk.Combobox(
            param_box,
            values=["nm", "Å"],
            textvariable=self.z_unit,
            state="readonly",
            width=18
        )
        self.unit_cb.bind("<<ComboboxSelected>>", lambda e: self._on_unit_changed())
        self.unit_cb.grid(row=5, column=1, sticky="e", pady=3)

        # --- Project & Data (4 boutons en grille 2x2) ---
        proj_box = ttk.LabelFrame(left_frame, text="Project & Data", padding=8)
        proj_box.pack(side=tk.TOP, fill=tk.X, pady=(0, 8))
        proj_box.columnconfigure(0, weight=1)
        proj_box.columnconfigure(1, weight=1)

        ttk.Button(proj_box, text="New Project...", command=self.cmd_new_project).grid(
            row=0, column=0, sticky="ew", padx=(0, 2), pady=(0, 3)
        )
        ttk.Button(proj_box, text="Load Project...", command=self.cmd_load_project).grid(
            row=0, column=1, sticky="ew", padx=(2, 0), pady=(0, 3)
        )
        ttk.Button(proj_box, text="Save Project...", command=self.cmd_save_project).grid(
            row=1, column=0, sticky="ew", padx=(0, 2), pady=(2, 0)
        )
        ttk.Button(proj_box, text="Export ΔZ...", command=self.cmd_export_delta_z).grid(
            row=1, column=1, sticky="ew", padx=(2, 0), pady=(2, 0)
        )

        # --- Liste des profils / acquisitions avec colonne |ΔZ| et renommage ---
        acq_box = ttk.LabelFrame(left_frame, text="Profiles / Acquisitions (./Data)", padding=6)
        acq_box.pack(side=tk.TOP, fill=tk.BOTH, expand=True)

        acq_list_frame = ttk.Frame(acq_box)
        acq_list_frame.pack(side=tk.TOP, fill=tk.BOTH, expand=True)

        acq_scroll = ttk.Scrollbar(acq_list_frame, orient=tk.VERTICAL)
        self.acq_tree = ttk.Treeview(
            acq_list_frame,
            columns=("profile", "delta_z"),
            show="headings",
            selectmode="browse",
            yscrollcommand=acq_scroll.set,
            height=8
        )
        self.acq_tree.heading("profile", text="Profile")
        self.acq_tree.heading("delta_z", text="|ΔZ| (Step)")
        self.acq_tree.column("profile", width=185, anchor="w", stretch=True)
        self.acq_tree.column("delta_z", width=95, anchor="e", stretch=False)

        acq_scroll.config(command=self.acq_tree.yview)
        self.acq_tree.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        acq_scroll.pack(side=tk.RIGHT, fill=tk.Y)

        self.acq_tree.bind("<<TreeviewSelect>>", self._on_acquisition_selected)
        self.acq_tree.bind("<Double-1>", self._on_acquisition_double_click)

        acq_btn_row = ttk.Frame(acq_box)
        acq_btn_row.pack(side=tk.BOTTOM, fill=tk.X, pady=(4, 0))
        ttk.Button(acq_btn_row, text="Rename", command=self.cmd_rename_selected_acquisition).pack(
            side=tk.LEFT, fill=tk.X, expand=True, padx=(0, 2)
        )
        ttk.Button(acq_btn_row, text="Refresh", command=self._scan_data_folder_initial).pack(
            side=tk.LEFT, fill=tk.X, expand=True, padx=2
        )
        ttk.Button(acq_btn_row, text="Remove", command=self._remove_selected_acquisition).pack(
            side=tk.LEFT, fill=tk.X, expand=True, padx=(2, 0)
        )

        # --- Panneau de droite : Graphique + Bandeau inférieur (Curseurs + Delta + Logs RS232) ---
        right_frame = ttk.Frame(main_pane)
        main_pane.add(right_frame, weight=1)

        self.fig = Figure(figsize=(8, 5.5), dpi=100, facecolor="#111111")
        self.ax = self.fig.add_subplot(111)
        self._style_profile_axes()

        (self.line_profile,) = self.ax.plot(
            self.x_data, self.z_display_angstrom * z_unit_factor(self.z_unit.get()),
            color="white", linewidth=1.2, zorder=3
        )

        # Zones de sélection moyennées en transparence (rouge à gauche de R, verte à droite de M)
        self.zone_r_patch = self.ax.axvspan(
            self.r_pos_um.get(), self.r_pos_um.get(),
            color="#ff3333", alpha=0.22, zorder=2
        )
        self.zone_m_patch = self.ax.axvspan(
            self.m_pos_um.get(), self.m_pos_um.get(),
            color="#33ff33", alpha=0.22, zorder=2
        )

        self.line_r = self.ax.axvline(self.r_pos_um.get(), color="#ff3333", linewidth=1.6, zorder=4)
        self.line_m = self.ax.axvline(self.m_pos_um.get(), color="#33ff33", linewidth=1.6, zorder=4)

        # Poignées triangulaires en bas des curseurs (pointe vers la gauche pour R, vers la droite pour M)
        (self.handle_r_tri,) = self.ax.plot(
            [self.r_pos_um.get()], [0.045],
            marker="<", markersize=11,
            markerfacecolor="#ff3333", markeredgecolor="white", markeredgewidth=0.9,
            linestyle="None",
            transform=self.ax.get_xaxis_transform(),
            zorder=6
        )
        (self.handle_m_tri,) = self.ax.plot(
            [self.m_pos_um.get()], [0.045],
            marker=">", markersize=11,
            markerfacecolor="#33ff33", markeredgecolor="white", markeredgewidth=0.9,
            linestyle="None",
            transform=self.ax.get_xaxis_transform(),
            zorder=6
        )

        self.text_r_tag = self.ax.text(
            self.r_pos_um.get(), 0.92, " R ", color="#ff3333",
            transform=self.ax.get_xaxis_transform(),
            bbox=dict(boxstyle="square,pad=0.2", fc="black", ec="#ff3333"), zorder=5
        )
        self.text_m_tag = self.ax.text(
            self.m_pos_um.get(), 0.92, " M ", color="#33ff33",
            transform=self.ax.get_xaxis_transform(),
            bbox=dict(boxstyle="square,pad=0.2", fc="black", ec="#33ff33"), zorder=5
        )

        self._build_reticle_overlay()
        self._set_reticle_visible(False)

        self.canvas = FigureCanvasTkAgg(self.fig, master=right_frame)
        self.canvas.get_tk_widget().pack(side=tk.TOP, fill=tk.BOTH, expand=True)

        self.canvas.mpl_connect("button_press_event", self._on_mouse_press)
        self.canvas.mpl_connect("motion_notify_event", self._on_mouse_move)
        self.canvas.mpl_connect("button_release_event", self._on_mouse_release)

        # --- Bandeau du bas : Curseurs R/M + Zones + Delta |M-R| + Logs RS232 ---
        bottom_band = ttk.Frame(right_frame, padding=(6, 6), relief=tk.GROOVE)
        bottom_band.pack(side=tk.BOTTOM, fill=tk.X)
        bottom_band.columnconfigure(2, weight=1)

        cursors_panel = ttk.Frame(bottom_band)
        cursors_panel.grid(row=0, column=0, sticky="nw")

        ttk.Label(cursors_panel, text="R ", foreground="#cc0000", font=("Arial", 10, "bold")).grid(
            row=0, column=0, padx=4, sticky="w"
        )
        ttk.Label(cursors_panel, text="Pos (µm):").grid(row=0, column=1, padx=2)
        ent_r = ttk.Entry(cursors_panel, textvariable=self.r_pos_um, width=8)
        ent_r.grid(row=0, column=2, padx=2)
        ent_r.bind("<Return>", lambda e: self._update_cursors())

        ttk.Label(cursors_panel, text="◄ Zone (µm):").grid(row=0, column=3, padx=(6, 2))
        ent_r_span = ttk.Entry(cursors_panel, textvariable=self.r_span_um, width=7)
        ent_r_span.grid(row=0, column=4, padx=2)
        ent_r_span.bind("<Return>", lambda e: self._update_cursors())

        self.lbl_r_height = ttk.Label(cursors_panel, text="Z̄(R) = 0.00 nm", font=("Arial", 10, "bold"), width=18)
        self.lbl_r_height.grid(row=0, column=5, padx=6)

        ttk.Label(cursors_panel, text="M ", foreground="#008800", font=("Arial", 10, "bold")).grid(
            row=1, column=0, padx=4, sticky="w", pady=(6, 0)
        )
        ttk.Label(cursors_panel, text="Pos (µm):").grid(row=1, column=1, padx=2, pady=(6, 0))
        ent_m = ttk.Entry(cursors_panel, textvariable=self.m_pos_um, width=8)
        ent_m.grid(row=1, column=2, padx=2, pady=(6, 0))
        ent_m.bind("<Return>", lambda e: self._update_cursors())

        ttk.Label(cursors_panel, text="Zone ► (µm):").grid(row=1, column=3, padx=(6, 2), pady=(6, 0))
        ent_m_span = ttk.Entry(cursors_panel, textvariable=self.m_span_um, width=7)
        ent_m_span.grid(row=1, column=4, padx=2, pady=(6, 0))
        ent_m_span.bind("<Return>", lambda e: self._update_cursors())

        self.lbl_m_height = ttk.Label(cursors_panel, text="Z̄(M) = 0.00 nm", font=("Arial", 10, "bold"), width=18)
        self.lbl_m_height.grid(row=1, column=5, padx=6, pady=(6, 0))

        diff_frame = ttk.LabelFrame(bottom_band, text="Delta |M - R| — Step Height", padding=6)
        diff_frame.grid(row=0, column=1, padx=(10, 12), sticky="ns")

        self.lbl_diff_main = ttk.Label(
            diff_frame,
            text="|ΔZ| = 0.00 nm   |   ΔX = 1600.0 µm",
            font=("Arial", 11, "bold"),
            foreground="#004499"
        )
        self.lbl_diff_main.pack(side=tk.TOP, pady=(0, 4))

        self.btn_store_dz = ttk.Button(
            diff_frame,
            text="Store |ΔZ| to Profile",
            command=self.cmd_store_delta_z
        )
        self.btn_store_dz.pack(side=tk.BOTTOM, fill=tk.X)

        # System & RS232 Log à l'extrême droite du bandeau du bas
        baud_disp = self.cfg.data["serial"]["baudrate"]
        log_box = ttk.LabelFrame(bottom_band, text=f"System & RS232 Log ({baud_disp} baud)", padding=3)
        log_box.grid(row=0, column=2, sticky="nsew")

        log_scroll = ttk.Scrollbar(log_box, orient=tk.VERTICAL)
        self.txt_log = tk.Text(
            log_box,
            height=4,
            width=42,
            font=("Consolas", 8),
            bg="#1e1e1e",
            fg="#00ff66",
            yscrollcommand=log_scroll.set
        )
        log_scroll.config(command=self.txt_log.yview)
        self.txt_log.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        log_scroll.pack(side=tk.RIGHT, fill=tk.Y)

    # --------------------------------------------------------------------------
    # GESTION DE LA LISTE DES PROFILS, RENOMMAGE, |ΔZ| & ÉTAT PAR PROFIL
    # --------------------------------------------------------------------------
    def _save_active_profile_state(self):
        """Sauvegarde les positions R/M et les largeurs de zones moyennées dans l'enregistrement du profil actif."""
        if self.active_acq_index is None:
            return
        if 0 <= self.active_acq_index < len(self.acquisition_records):
            rec = self.acquisition_records[self.active_acq_index]
            rec["r_pos_um"] = float(self.r_pos_um.get())
            rec["m_pos_um"] = float(self.m_pos_um.get())
            rec["r_span_um"] = max(0.0, float(self.r_span_um.get()))
            rec["m_span_um"] = max(0.0, float(self.m_span_um.get()))

    def _refresh_tree_display(self, select_idx=None):
        """Reconstruit les lignes du Treeview à partir de self.acquisition_records."""
        self._suppress_tree_select = True
        try:
            for item in self.acq_tree.get_children():
                self.acq_tree.delete(item)
            unit = self.z_unit.get()
            for idx, rec in enumerate(self.acquisition_records):
                dz_str = format_delta_z(rec.get("delta_z_angstrom"), unit)
                iid = str(idx)
                self.acq_tree.insert("", tk.END, iid=iid, values=(rec["name"], dz_str))
            if select_idx is not None and 0 <= select_idx < len(self.acquisition_records):
                iid = str(select_idx)
                self.acq_tree.selection_set(iid)
                self.acq_tree.focus(iid)
                self.acq_tree.see(iid)
        finally:
            self._suppress_tree_select = False

    def _set_acquisition_records(self, records, select_file=None):
        self.acquisition_records = [normalize_acquisition_record(r) for r in records]
        target_idx = None
        if select_file:
            for idx, rec in enumerate(self.acquisition_records):
                if rec["file"] == select_file:
                    target_idx = idx
                    break
        self.active_acq_index = target_idx
        self._refresh_tree_display(select_idx=target_idx)

    def _add_acquisition_to_list(self, filename, r_pos=None, m_pos=None, r_span=None, m_span=None):
        self._save_active_profile_state()
        existing_idx = None
        for idx, rec in enumerate(self.acquisition_records):
            if rec["file"] == filename:
                existing_idx = idx
                break

        if existing_idx is None:
            rec = normalize_acquisition_record(filename)
            rec["r_pos_um"] = float(r_pos) if r_pos is not None else float(self.r_pos_um.get())
            rec["m_pos_um"] = float(m_pos) if m_pos is not None else float(self.m_pos_um.get())
            rec["r_span_um"] = max(0.0, float(r_span)) if r_span is not None else max(0.0, float(self.r_span_um.get()))
            rec["m_span_um"] = max(0.0, float(m_span)) if m_span is not None else max(0.0, float(self.m_span_um.get()))
            self.acquisition_records.append(rec)
            target_idx = len(self.acquisition_records) - 1
        else:
            target_idx = existing_idx
            if r_pos is not None:
                self.acquisition_records[target_idx]["r_pos_um"] = float(r_pos)
            if m_pos is not None:
                self.acquisition_records[target_idx]["m_pos_um"] = float(m_pos)
            if r_span is not None:
                self.acquisition_records[target_idx]["r_span_um"] = max(0.0, float(r_span))
            if m_span is not None:
                self.acquisition_records[target_idx]["m_span_um"] = max(0.0, float(m_span))

        self.active_acq_index = target_idx
        self._refresh_tree_display(select_idx=target_idx)

    def _get_selected_tree_index(self):
        sel = self.acq_tree.selection()
        if not sel:
            return None
        try:
            idx = int(sel[0])
            if 0 <= idx < len(self.acquisition_records):
                return idx
        except ValueError:
            pass
        return None

    def _remove_selected_acquisition(self):
        idx = self._get_selected_tree_index()
        if idx is None:
            return
        removed = self.acquisition_records.pop(idx)
        if self.active_acq_index == idx:
            self.active_acq_index = None
        elif self.active_acq_index is not None and self.active_acq_index > idx:
            self.active_acq_index -= 1
        self._refresh_tree_display(select_idx=self.active_acq_index)
        self.append_log(f"Removed from project list: {removed['name']} ({removed['file']})")

    def cmd_rename_selected_acquisition(self):
        idx = self._get_selected_tree_index()
        if idx is None:
            messagebox.showinfo("Rename Profile", "Please select a profile in the list first.")
            return
        rec = self.acquisition_records[idx]
        new_name = simpledialog.askstring(
            "Rename Profile",
            f"Enter new display name for ({rec['file']}):",
            initialvalue=rec["name"],
            parent=self
        )
        if new_name is None:
            return
        new_name = new_name.strip()
        if not new_name:
            return
        rec["name"] = new_name
        self._refresh_tree_display(select_idx=idx)
        self.append_log(f"Renamed profile '{rec['file']}' -> '{new_name}'")

    def _on_acquisition_double_click(self, event):
        region = self.acq_tree.identify("region", event.x, event.y)
        if region != "cell":
            return
        row_id = self.acq_tree.identify_row(event.y)
        if not row_id:
            return
        self.acq_tree.selection_set(row_id)
        self.cmd_rename_selected_acquisition()

    def cmd_store_delta_z(self):
        """Mémorise |ΔZ| = |Z̄(M) - Z̄(R)| courant dans la seconde colonne du profil sélectionné/actif."""
        idx = self._get_selected_tree_index()
        if idx is None:
            idx = self.active_acq_index
        if idx is None or not (0 <= idx < len(self.acquisition_records)):
            messagebox.showinfo("Store |ΔZ|", "Please select a profile in the list first.")
            return

        unit = self.z_unit.get()
        xr, xm, _, _, zr, zm, dz_unit, dx = evaluate_cursors(
            self.x_data,
            self.z_display_angstrom,
            self.r_pos_um.get(),
            self.m_pos_um.get(),
            unit,
            r_span_um=self.r_span_um.get(),
            m_span_um=self.m_span_um.get()
        )
        dz_angstrom = abs(dz_unit) / z_unit_factor(unit)
        rec = self.acquisition_records[idx]
        rec["delta_z_angstrom"] = float(dz_angstrom)
        rec["r_pos_um"] = float(xr)
        rec["m_pos_um"] = float(xm)
        rec["r_span_um"] = max(0.0, float(self.r_span_um.get()))
        rec["m_span_um"] = max(0.0, float(self.m_span_um.get()))

        self._refresh_tree_display(select_idx=idx)
        self.append_log(f"[OK] Stored |ΔZ| = {format_delta_z(dz_angstrom, unit)} for '{rec['name']}'")

    def _on_acquisition_selected(self, event=None):
        if self._suppress_tree_select:
            return
        idx = self._get_selected_tree_index()
        if idx is None:
            return

        if self.active_acq_index is not None and self.active_acq_index != idx:
            self._save_active_profile_state()

        rec = self.acquisition_records[idx]
        fname = rec["file"]
        fpath = os.path.join(self.data_dir, fname)
        if not os.path.exists(fpath):
            messagebox.showwarning("File Not Found", f"Acquisition file not found in ./Data:\n{fname}")
            return
        try:
            x_um, z_raw_A, z_disp_A = load_acquisition_csv(fpath)
            if len(x_um) > 1:
                self.x_data = x_um
                self.z_raw_angstrom = z_raw_A

                if (
                    rec.get("leveled")
                    and rec.get("level_xr") is not None
                    and rec.get("level_xm") is not None
                    and abs(rec["level_xm"] - rec["level_xr"]) >= 1e-6
                ):
                    self.z_display_angstrom = level_profile_between_cursors(
                        self.x_data,
                        self.z_raw_angstrom,
                        rec["level_xr"],
                        rec["level_xm"],
                        r_span_um=rec.get("level_r_span", 0.0),
                        m_span_um=rec.get("level_m_span", 0.0),
                    )
                else:
                    self.z_display_angstrom = z_disp_A

                default_r = round(self.x_data[-1] * 0.1, 2)
                default_m = round(self.x_data[-1] * 0.9, 2)
                r_saved = rec.get("r_pos_um") if rec.get("r_pos_um") is not None else default_r
                m_saved = rec.get("m_pos_um") if rec.get("m_pos_um") is not None else default_m

                self.r_pos_um.set(round(float(r_saved), 2))
                self.m_pos_um.set(round(float(m_saved), 2))
                self.r_span_um.set(round(max(0.0, float(rec.get("r_span_um", 0.0))), 2))
                self.m_span_um.set(round(max(0.0, float(rec.get("m_span_um", 0.0))), 2))
                self.active_acq_index = idx

                if self.view_mode == "alignment":
                    self.cmd_toggle_view_mode()
                else:
                    self._update_plot()

                lvl_info = " [leveled]" if rec.get("leveled") else ""
                self.append_log(
                    f"[OK] Loaded '{rec['name']}' ({fname}, {len(x_um)} pts{lvl_info}, R={self.r_pos_um.get():.2f}, M={self.m_pos_um.get():.2f})"
                )
        except Exception as e:
            messagebox.showerror("Load Acquisition Error", f"Unable to read {fname}:\n{e}")

    # --------------------------------------------------------------------------
    # PORTS, AXES & RETICLE
    # --------------------------------------------------------------------------
    @staticmethod
    def _is_valid_serial_port(port_info) -> bool:
        """Filtre les consoles série virtuelles Linux (/dev/ttyS0..31) sans matériel associé."""
        dev = getattr(port_info, "device", "") or ""
        if re.match(r"^/dev/ttyS\d+$", dev):
            desc = (getattr(port_info, "description", "") or "").strip().lower()
            hwid = (getattr(port_info, "hwid", "") or "").strip().lower()
            vid = getattr(port_info, "vid", None)
            pid = getattr(port_info, "pid", None)
            # Exclure les ttySXX génériques de noyau Linux (n/a ou description identique au nom)
            if vid is None and pid is None and desc in ("", "n/a", dev.lower(), os.path.basename(dev).lower()):
                return False
            if hwid in ("", "n/a", "pnp0501") and vid is None:
                return False
        return True

    def _refresh_port_list(self, initial=False):
        detected_ports = [
            p.device for p in serial.tools.list_ports.comports()
            if self._is_valid_serial_port(p)
        ]
        ports = ["SIMULATED (Dektak 6M Virtual)"] + detected_ports
        if len(ports) == 1:
            ports.extend(["/dev/ttyUSB0", "COM1"])

        current = self.cfg.data["serial"]["port"] if initial else self.port_combo.get()
        if current and not re.match(r"^/dev/ttyS\d+$", current) and current not in ports:
            ports.insert(1, current)

        self.port_combo["values"] = ports
        if current and current in ports:
            self.port_combo.set(current)
        else:
            self.port_combo.current(0)

    def _style_profile_axes(self):
        self.fig.subplots_adjust(left=0.03, right=0.88, top=0.92, bottom=0.09)
        self.ax.set_facecolor("black")
        self.ax.yaxis.tick_right()
        self.ax.yaxis.set_label_position("right")
        self.ax.tick_params(
            axis="both",
            direction="out",
            pad=4,
            colors="#d8d8d8",
            labelsize=9,
            bottom=True,
            top=False,
            left=False,
            right=True,
            labelbottom=True,
            labeltop=False,
            labelleft=False,
            labelright=True
        )
        self.ax.set_xlabel("µm", color="#d8d8d8", fontsize=9, loc="right", labelpad=2)
        self.ax.set_ylabel("")

        unit_txt = self.z_unit.get() if hasattr(self, "z_unit") else "nm"
        if hasattr(self, "lbl_unit_z"):
            self.lbl_unit_z.set_text(unit_txt)
            self.lbl_unit_z.set_visible(True)
        else:
            self.lbl_unit_z = self.ax.text(
                1.055, 1.02, unit_txt,
                transform=self.ax.transAxes,
                color="#d8d8d8",
                fontsize=9,
                ha="left",
                va="bottom"
            )

        for spine in self.ax.spines.values():
            spine.set_visible(True)
            spine.set_color("#888888")
        self.ax.grid(True, linestyle=":", color="#888888", alpha=0.65)

    def _build_reticle_overlay(self):
        tr = self.ax.transAxes
        red = "#ff0033"
        blue = "#2244ff"
        cx, cy = 0.5, 0.5
        arm = 0.13
        tick_h = 0.022
        tick_w = 0.017
        box_w = 0.044
        box_h = 0.056

        artists = []
        h_line, = self.ax.plot([cx - arm, cx + arm], [cy, cy], color=red, lw=1.2, transform=tr, zorder=10)
        v_line, = self.ax.plot([cx, cx], [cy - arm * 1.25, cy + arm * 1.25], color=red, lw=1.2, transform=tr, zorder=10)
        artists.extend([h_line, v_line])

        for frac in (0.42, 0.68, 0.94):
            dx = arm * frac
            dy = arm * 1.25 * frac
            for s in (-1, 1):
                t_v, = self.ax.plot([cx + s * dx, cx + s * dx], [cy - tick_h, cy + tick_h],
                                    color=red, lw=1.1, transform=tr, zorder=10)
                t_h, = self.ax.plot([cx - tick_w, cx + tick_w], [cy + s * dy, cy + s * dy],
                                    color=red, lw=1.1, transform=tr, zorder=10)
                artists.extend([t_v, t_h])

        rect = Rectangle((cx - box_w / 2, cy - box_h / 2), box_w, box_h,
                         fill=False, edgecolor=red, lw=1.2, transform=tr, zorder=11)
        self.ax.add_patch(rect)
        artists.append(rect)

        b_edge, = self.ax.plot([cx - box_w / 2, cx + box_w / 2], [cy - box_h / 2, cy - box_h / 2],
                               color=blue, lw=1.5, transform=tr, zorder=12)
        artists.append(b_edge)

        self.reticle_artists = artists

    def _set_reticle_visible(self, visible):
        for art in self.reticle_artists:
            art.set_visible(visible)

    def cmd_toggle_view_mode(self):
        if self.view_mode == "profile":
            self.view_mode = "alignment"
            self.btn_view_mode.config(text="Curve View")

            if not self.cam_active and HAS_CV2:
                self.cmd_toggle_camera()

            self.line_profile.set_visible(False)
            self.zone_r_patch.set_visible(False)
            self.zone_m_patch.set_visible(False)
            self.line_r.set_visible(False)
            self.line_m.set_visible(False)
            self.handle_r_tri.set_visible(False)
            self.handle_m_tri.set_visible(False)
            self.text_r_tag.set_visible(False)
            self.text_m_tag.set_visible(False)
            if hasattr(self, "lbl_unit_z"):
                self.lbl_unit_z.set_visible(False)

            self.ax.grid(False)
            self.ax.set_xlabel("")
            self.ax.set_ylabel("")
            self.ax.tick_params(bottom=False, left=False, right=False,
                                labelbottom=False, labelleft=False, labelright=False)
            for spine in self.ax.spines.values():
                spine.set_visible(False)
            self.fig.subplots_adjust(left=0.0, right=1.0, top=1.0, bottom=0.0)

            self._set_reticle_visible(True)
            if self.bg_image_artist is not None:
                self.bg_image_artist.set_alpha(1.0)
                xlim = self.ax.get_xlim()
                ylim = self.ax.get_ylim()
                self.bg_image_artist.set_extent([xlim[0], xlim[1], ylim[0], ylim[1]])

            self.canvas.draw_idle()
            self.append_log("Switched to Optical Aiming Mode (Reticle ON).")
        else:
            self.view_mode = "profile"
            self.btn_view_mode.config(text="Aim View")

            self._set_reticle_visible(False)
            self._style_profile_axes()

            self.line_profile.set_visible(True)
            self.zone_r_patch.set_visible(True)
            self.zone_m_patch.set_visible(True)
            self.line_r.set_visible(True)
            self.line_m.set_visible(True)
            self.handle_r_tri.set_visible(True)
            self.handle_m_tri.set_visible(True)
            self.text_r_tag.set_visible(True)
            self.text_m_tag.set_visible(True)

            if self.bg_image_artist is not None:
                self.bg_image_artist.set_alpha(0.55)

            self._update_plot()
            self.append_log("Switched to Curve Profile Mode.")

    def _add_param_row(self, parent, row, label, var):
        ttk.Label(parent, text=label).grid(row=row, column=0, sticky="w", pady=3)
        ttk.Entry(parent, textvariable=var, width=14).grid(row=row, column=1, sticky="e", pady=3)

    def append_log(self, msg):
        if self._closing:
            return
        try:
            self.after(0, lambda: (self.txt_log.insert(tk.END, msg + "\n"), self.txt_log.see(tk.END)))
        except Exception:
            pass

    def update_conn_status(self, status_text):
        try:
            self.after(0, lambda: self.conn_status_var.set(status_text))
            self.after(0, lambda: self.btn_connect.config(
                text="Disconnect" if status_text.startswith("Connected") else "Connect"
            ))
        except Exception:
            pass

    def _save_current_config(self):
        self.cfg.data["serial"]["port"] = str(self.port_combo.get())
        self.cfg.data["scan_defaults"].update({
            "length_um": float(self.scan_length_um.get()),
            "points": int(self.scan_points.get()),
            "duration_s": float(self.scan_duration_s.get()),
            "force_mg": float(self.stylus_force_mg.get()),
            "gain_index": int(self.gain_index.get()),
            "scan_type": int(self.scan_type.get()),
            "led_brightness": int(self.led_value.get()),
            "camera_index": int(self._get_selected_camera_index()),
            "z_unit": str(self.z_unit.get())
        })
        self.cfg.data["cursors"].update({
            "r_pos_um": float(self.r_pos_um.get()),
            "m_pos_um": float(self.m_pos_um.get()),
            "r_span_um": max(0.0, float(self.r_span_um.get())),
            "m_span_um": max(0.0, float(self.m_span_um.get()))
        })
        self.cfg.data["last_session"] = {
            "saved_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "view_mode": str(self.view_mode),
            "x_um": [float(v) for v in self.x_data],
            "z_raw_angstrom": [float(v) for v in self.z_raw_angstrom],
            "z_display_angstrom": [float(v) for v in self.z_display_angstrom]
        }
        self.cfg.save()

    def _on_unit_changed(self):
        unit = self.z_unit.get()
        if hasattr(self, "lbl_unit_z"):
            self.lbl_unit_z.set_text(unit)
        self._refresh_tree_display(select_idx=self.active_acq_index)
        self._update_plot()
        self.append_log(f"Z display unit switched to {unit}.")

    # --------------------------------------------------------------------------
    # PROJECT NEW / SAVE / LOAD (.dkp JSON dans ./Projects)
    # --------------------------------------------------------------------------
    def _init_blank_project(self, ask_confirm: bool = True, log_msg: bool = True):
        if ask_confirm and self.acquisition_records:
            confirm = messagebox.askyesno(
                "New Project",
                "Start a new project? This will clear the current profile list and reset the trace."
            )
            if not confirm:
                return

        self.current_project_path = None
        self.title("Dektak 6M - Surface Profiler Control & Acquisition")
        self._set_acquisition_records([])
        self.x_data = np.linspace(0.0, float(self.scan_length_um.get()), 500)
        self.z_raw_angstrom = np.zeros_like(self.x_data)
        self.z_display_angstrom = np.zeros_like(self.x_data)
        self.r_pos_um.set(round(self.x_data[-1] * 0.1, 1))
        self.m_pos_um.set(round(self.x_data[-1] * 0.9, 1))
        self.r_span_um.set(0.0)
        self.m_span_um.set(0.0)
        self._update_plot()
        if log_msg:
            self.append_log("[OK] New project initialized.")

    def cmd_new_project(self):
        self._init_blank_project(ask_confirm=True, log_msg=True)

    def cmd_save_project(self):
        os.makedirs(self.projects_dir, exist_ok=True)
        self._save_active_profile_state()

        init_dir = (
            os.path.dirname(self.current_project_path)
            if self.current_project_path
            else self.projects_dir
        )
        init_file = (
            os.path.basename(self.current_project_path)
            if self.current_project_path
            else f"project_{time.strftime('%Y%m%d_%H%M')}.dkp"
        )

        path = filedialog.asksaveasfilename(
            title="Save Dektak Project",
            initialdir=init_dir,
            defaultextension=".dkp",
            initialfile=init_file,
            filetypes=[("Dektak Project (*.dkp)", "*.dkp"), ("JSON (*.json)", "*.json")]
        )
        if not path:
            return
        parameters = {
            "length_um": float(self.scan_length_um.get()),
            "points": int(self.scan_points.get()),
            "duration_s": float(self.scan_duration_s.get()),
            "force_mg": float(self.stylus_force_mg.get()),
            "gain_index": int(self.gain_index.get()),
            "scan_type": int(self.scan_type.get()),
            "led_brightness": int(self.led_value.get()),
            "z_unit": self.z_unit.get()
        }
        cursors = {
            "r_pos_um": float(self.r_pos_um.get()),
            "m_pos_um": float(self.m_pos_um.get()),
            "r_span_um": max(0.0, float(self.r_span_um.get())),
            "m_span_um": max(0.0, float(self.m_span_um.get()))
        }
        active_file = (
            self.acquisition_records[self.active_acq_index]["file"]
            if self.active_acq_index is not None and 0 <= self.active_acq_index < len(self.acquisition_records)
            else None
        )
        try:
            save_project_file(
                path,
                parameters,
                cursors,
                self.x_data,
                self.z_raw_angstrom,
                self.z_display_angstrom,
                acquisitions=self.acquisition_records,
                active_file=active_file
            )
            self.current_project_path = path
            self.title(f"Dektak 6M - {os.path.basename(path)}")
            self.append_log(f"[OK] Project saved: {os.path.basename(path)} ({len(self.acquisition_records)} profiles)")
        except Exception as e:
            messagebox.showerror("Save Project Error", str(e))

    def cmd_load_project(self):
        os.makedirs(self.projects_dir, exist_ok=True)
        path = filedialog.askopenfilename(
            title="Load Dektak Project",
            initialdir=self.projects_dir,
            filetypes=[("Dektak Project (*.dkp)", "*.dkp"), ("JSON (*.json)", "*.json"), ("All files", "*.*")]
        )
        if not path:
            return
        try:
            loaded = load_project_file(path)
            params = loaded["parameters"]
            self.scan_length_um.set(float(params.get("length_um", self.scan_length_um.get())))
            self.scan_points.set(int(params.get("points", self.scan_points.get())))
            self.scan_duration_s.set(float(params.get("duration_s", self.scan_duration_s.get())))
            self.stylus_force_mg.set(float(params.get("force_mg", self.stylus_force_mg.get())))
            g_idx = min(2, max(0, int(params.get("gain_index", self.gain_index.get()))))
            self.gain_index.set(g_idx)
            self.range_cb.current(g_idx)
            self.scan_type.set(int(params.get("scan_type", self.scan_type.get())))
            if "led_brightness" in params:
                self.led_value.set(int(params["led_brightness"]))
            if "z_unit" in params and params["z_unit"] in ("nm", "Å"):
                self.z_unit.set(params["z_unit"])

            x_arr = loaded["x_um"]
            z_raw = loaded["z_raw_angstrom"]
            z_disp = loaded["z_display_angstrom"]

            if len(x_arr) > 1 and len(x_arr) == len(z_disp):
                self.x_data = x_arr
                self.z_raw_angstrom = z_raw if len(z_raw) == len(x_arr) else z_disp.copy()
                self.z_display_angstrom = z_disp

            curs = loaded["cursors"]
            self.r_pos_um.set(float(curs.get("r_pos_um", self.x_data[-1] * 0.1)))
            self.m_pos_um.set(float(curs.get("m_pos_um", self.x_data[-1] * 0.9)))
            self.r_span_um.set(max(0.0, float(curs.get("r_span_um", 0.0))))
            self.m_span_um.set(max(0.0, float(curs.get("m_span_um", 0.0))))

            acq_list = loaded.get("acquisitions", [])
            active_file = loaded.get("active_file", None)
            self._set_acquisition_records(acq_list, select_file=active_file)

            if self.active_acq_index is not None and 0 <= self.active_acq_index < len(self.acquisition_records):
                rec = self.acquisition_records[self.active_acq_index]
                if rec.get("r_pos_um") is not None:
                    self.r_pos_um.set(round(float(rec["r_pos_um"]), 2))
                if rec.get("m_pos_um") is not None:
                    self.m_pos_um.set(round(float(rec["m_pos_um"]), 2))
                self.r_span_um.set(round(max(0.0, float(rec.get("r_span_um", 0.0))), 2))
                self.m_span_um.set(round(max(0.0, float(rec.get("m_span_um", 0.0))), 2))
                if (
                    rec.get("leveled")
                    and rec.get("level_xr") is not None
                    and rec.get("level_xm") is not None
                    and abs(rec["level_xm"] - rec["level_xr"]) >= 1e-6
                ):
                    self.z_display_angstrom = level_profile_between_cursors(
                        self.x_data,
                        self.z_raw_angstrom,
                        rec["level_xr"],
                        rec["level_xm"],
                        r_span_um=rec.get("level_r_span", 0.0),
                        m_span_um=rec.get("level_m_span", 0.0),
                    )

            self.current_project_path = path
            self.title(f"Dektak 6M - {os.path.basename(path)}")

            if hasattr(self, "lbl_unit_z"):
                self.lbl_unit_z.set_text(self.z_unit.get())

            if self.view_mode == "alignment":
                self.cmd_toggle_view_mode()
            else:
                self._update_plot()
            self.append_log(f"[OK] Project loaded: {os.path.basename(path)} ({len(acq_list)} profiles)")
        except Exception as e:
            messagebox.showerror("Load Project Error", f"Invalid project file:\n{e}")

    # --------------------------------------------------------------------------
    # HARDWARE COMMANDS
    # --------------------------------------------------------------------------
    def _ensure_connected(self) -> bool:
        """Vérifie que le Dektak est connecté avant toute commande matérielle."""
        if not self.ctrl.connected:
            messagebox.showwarning("Not Connected", "Please connect and initialize the Dektak first.")
            return False
        return True

    def cmd_connect(self):
        if self.ctrl.connected:
            threading.Thread(target=self.ctrl.disconnect, daemon=True).start()
            return
        port = self.port_combo.get()
        led_now = int(self.led_value.get())
        self._save_current_config()
        threading.Thread(target=self.ctrl.connect, args=(port, led_now), daemon=True).start()

    def cmd_led(self, delta):
        if not self._ensure_connected():
            return
        val = max(0, min(255, self.led_value.get() + delta))
        self.led_value.set(val)
        self.append_log(f"> si 0 {val}")
        threading.Thread(target=self._run_cmd_logged, args=(f"si 0 {val}", 3.0), daemon=True).start()

    def cmd_tower_down(self):
        if not self._ensure_connected():
            return
        self.append_log("> tn (Tower down to null...)")
        threading.Thread(target=self._run_cmd_logged, args=("tn", 15.0), daemon=True).start()

    def cmd_tower_up(self):
        if not self._ensure_connected():
            return
        self.append_log("> tr (Tower up to Home...)")
        threading.Thread(target=self._run_cmd_logged, args=("tr", 15.0), daemon=True).start()

    def cmd_stylus_engage(self):
        if not self._ensure_connected():
            return
        force_mg = self.stylus_force_mg.get()
        dac = self.ctrl.mg_to_dac(force_mg)
        self.append_log(f"> Stylus engage sequence ({force_mg:.2f} mg, DAC={dac})...")
        threading.Thread(target=self._stylus_engage_worker, args=(dac, force_mg), daemon=True).start()

    def _stylus_engage_worker(self, dac, force_mg):
        try:
            z_pos = None
            pos_resp = self.ctrl.send_command("@MG _TPZ", wait_ready=True, timeout=3.0)
            for line in pos_resp.splitlines():
                clean = line.replace("r:", "").replace("ready", "").strip()
                try:
                    z_pos = float(clean)
                    break
                except ValueError:
                    pass

            if z_pos is not None and abs(z_pos) > 100:
                self.ctrl.send_command("sf 0", wait_ready=True, timeout=6.0)
                self.append_log("  TX: tj (slight tower lift before re-engage)")
                res_tj = self.ctrl.send_command("tj", wait_ready=True, timeout=12.0)
                if res_tj:
                    self.append_log(f"  RX: {res_tj}")

            self.append_log(f"  TX: sf {dac} ({force_mg:.2f} mg)")
            res_sf = self.ctrl.send_command(f"sf {dac}", wait_ready=True, timeout=6.0)
            if res_sf:
                self.append_log(f"  RX: {res_sf}")

            self.append_log("  TX: tn (tower down to null)")
            res_tn = self.ctrl.send_command("tn", wait_ready=True, timeout=18.0)
            if res_tn:
                self.append_log(f"  RX: {res_tn}")

            self.append_log("[OK] Stylus engaged at null position.")
        except Exception as e:
            self.append_log(f"[Error] Stylus engage failed: {e}")

    def cmd_stylus_release(self):
        if not self._ensure_connected():
            return
        self.append_log("> sf 0 (Stylus release)")
        threading.Thread(target=self._run_cmd_logged, args=("sf 0", 6.0), daemon=True).start()

    def cmd_emergency_stop(self):
        if not self._ensure_connected():
            return
        self.append_log("!!! EMERGENCY STOP: ESC + off + sf 0 + tr !!!")
        threading.Thread(target=self.ctrl.emergency_stop_and_release, daemon=True).start()

    def _run_cmd_logged(self, cmd, timeout=6.0):
        try:
            res = self.ctrl.send_command(cmd, wait_ready=True, timeout=timeout)
            if res:
                self.append_log(res)
        except Exception as e:
            self.append_log(f"[Error] {e}")

    def cmd_start_scan(self):
        if not self._ensure_connected():
            return
        self._save_current_config()
        if self.view_mode == "alignment":
            self.cmd_toggle_view_mode()
        self.btn_scan.config(state=tk.DISABLED)
        threading.Thread(target=self._scan_worker, daemon=True).start()

    def _scan_worker(self):
        try:
            n_pts = int(self.scan_points.get())
            length_um = int(round(self.scan_length_um.get()))
            force_mg = self.stylus_force_mg.get()
            dac = self.ctrl.mg_to_dac(force_mg)
            gain = self.gain_index.get()
            s_type = int(self.scan_type.get())
            z_scale_A = self.ctrl.get_z_scale_angstrom(gain)

            self.append_log(f"--- Scan Start: {n_pts} pts, {length_um} µm, {force_mg} mg (DAC={dac}, {z_scale_A} Å/cnt) ---")

            pre_sequence = [
                ("sf 0", 6.0),
                (f"st {s_type}", 6.0),
                ("srti 0", 6.0),
                (f"ssf {dac}", 6.0),
                ("ssfi 0", 6.0),
                ("set 0 0", 6.0),
                ("tj", 12.0),
                ("tn", 18.0),
                (f"sg {gain}", 6.0),
                (f"sf {dac}", 6.0),
                ("rf", 6.0)
            ]

            for cmd, tout in pre_sequence:
                if self._closing:
                    return
                self.append_log(f"TX: {cmd}")
                resp = self.ctrl.send_command(cmd, wait_ready=True, timeout=tout)
                if resp:
                    self.append_log(f"RX: {resp}")

            if self._closing:
                return

            self.append_log(f"TX: scn {n_pts} {length_um}")
            raw_z = []
            last_plot_update = 0.0

            self.x_data = np.array([0.0, float(length_um)], dtype=float)
            self.z_raw_angstrom = np.zeros(2, dtype=float)
            self.z_display_angstrom = np.zeros(2, dtype=float)
            if not self._closing:
                self.after(0, lambda: self._init_live_plot(length_um))

            with self.ctrl.lock:
                self.ctrl.ser.reset_input_buffer()
                self.ctrl.ser.write(f"scn {n_pts} {length_um}\r".encode("ascii"))

                t0 = time.time()
                first_point_time = None
                max_wait = self.scan_duration_s.get() + 25.0

                while time.time() - t0 < max_wait:
                    if self._closing:
                        break
                    if first_point_time is None and (time.time() - t0 > 8.0) and len(raw_z) == 0:
                        self.append_log("[!] No points received after 8s (check Galil .DMC program).")
                        break

                    line_bytes = self.ctrl.ser.readline()
                    if not line_bytes:
                        continue
                    line = line_bytes.decode("ascii", errors="ignore").strip()
                    if not line:
                        continue

                    if line.startswith(("s:", "d:", "r:")):
                        self.append_log(line)
                    elif line.startswith("e:"):
                        self.append_log(f"[ERROR] {line}")
                        break
                    elif line.lower().endswith("ready"):
                        break
                    else:
                        try:
                            val = int(line)
                            if first_point_time is None:
                                first_point_time = time.time()
                            raw_z.append(32767 - val)

                            now = time.time()
                            if (now - last_plot_update) >= 0.08 and len(raw_z) >= 2:
                                last_plot_update = now
                                snapshot = list(raw_z)
                                if not self._closing:
                                    self.after(
                                        0,
                                        lambda s=snapshot: self._update_live_scan_plot(s, n_pts, length_um, z_scale_A)
                                    )
                        except ValueError:
                            self.append_log(f"[Info] {line}")

            if not self._closing:
                self.ctrl.send_command("sf 0", wait_ready=True, timeout=6.0)
                self.ctrl.send_command("tj", wait_ready=True, timeout=10.0)

            if len(raw_z) > 1:
                z_arr_A = np.array(raw_z, dtype=float) * z_scale_A
                x_arr = np.linspace(0, length_um, len(z_arr_A))
                self.x_data = x_arr
                self.z_raw_angstrom = z_arr_A
                self.z_display_angstrom = z_arr_A.copy()
                if not self._closing:
                    self.after(0, self._on_scan_finished)
            else:
                self.append_log("Scan ended with no valid profile data.")

        except Exception as e:
            self.append_log(f"Scan error: {e}")
        finally:
            if not self._closing:
                try:
                    self.after(0, lambda: self.btn_scan.config(state=tk.NORMAL))
                except Exception:
                    pass

    def _init_live_plot(self, length_um):
        self.ax.set_xlim(0, length_um)
        self.line_profile.set_data([], [])
        self.canvas.draw_idle()

    def _update_live_scan_plot(self, raw_snapshot, total_pts, length_um, z_scale_A):
        if self._closing or not raw_snapshot:
            return
        z_arr_A = np.array(raw_snapshot, dtype=float) * z_scale_A
        denom = max(total_pts - 1, len(z_arr_A) - 1, 1)
        x_arr = np.arange(len(z_arr_A), dtype=float) * (float(length_um) / denom)

        self.x_data = x_arr
        self.z_raw_angstrom = z_arr_A
        self.z_display_angstrom = z_arr_A.copy()

        factor = z_unit_factor(self.z_unit.get())
        z_scaled = self.z_display_angstrom * factor
        self.line_profile.set_data(self.x_data, z_scaled)
        self.ax.set_xlim(0, length_um)

        ymin, ymax = float(np.min(z_scaled)), float(np.max(z_scaled))
        margin = max((ymax - ymin) * 0.12, 10.0 * factor)
        self.ax.set_ylim(ymin - margin, ymax + margin)

        if self.bg_image_artist is not None:
            self.bg_image_artist.set_extent([0, length_um, ymin - margin, ymax + margin])

        self.canvas.draw_idle()

    def _on_scan_finished(self):
        r_init = round(self.x_data[-1] * 0.1, 2)
        m_init = round(self.x_data[-1] * 0.9, 2)
        self.r_pos_um.set(r_init)
        self.m_pos_um.set(m_init)
        self.r_span_um.set(0.0)
        self.m_span_um.set(0.0)
        self._update_plot()

        try:
            saved_fname = save_acquisition_csv(
                self.data_dir,
                self.x_data,
                self.z_raw_angstrom,
                self.z_display_angstrom
            )
            self._add_acquisition_to_list(
                saved_fname,
                r_pos=r_init,
                m_pos=m_init,
                r_span=0.0,
                m_span=0.0
            )
            self.append_log(f"[OK] Scan complete ({len(self.z_display_angstrom)} pts) -> ./Data/{saved_fname}")
        except Exception as e:
            self.append_log(f"[Error] Auto-save CSV failed: {e}")

    # --------------------------------------------------------------------------
    # SIGNAL PROCESSING & INTERACTIVE CURSORS + AVERAGING ZONES
    # --------------------------------------------------------------------------
    def cmd_level_trace(self):
        if self.view_mode == "alignment":
            return
        xr = float(self.r_pos_um.get())
        xm = float(self.m_pos_um.get())
        r_span = max(0.0, float(self.r_span_um.get()))
        m_span = max(0.0, float(self.m_span_um.get()))
        if abs(xm - xr) < 1e-6:
            return
        self.z_display_angstrom = level_profile_between_cursors(
            self.x_data, self.z_raw_angstrom, xr, xm, r_span_um=r_span, m_span_um=m_span
        )
        self._update_plot()

        if self.active_acq_index is not None and 0 <= self.active_acq_index < len(self.acquisition_records):
            rec = self.acquisition_records[self.active_acq_index]
            rec["leveled"] = True
            rec["level_xr"] = xr
            rec["level_xm"] = xm
            rec["level_r_span"] = r_span
            rec["level_m_span"] = m_span
            rec["r_pos_um"] = xr
            rec["m_pos_um"] = xm
            rec["r_span_um"] = r_span
            rec["m_span_um"] = m_span
            fpath = os.path.join(self.data_dir, rec["file"])
            if os.path.exists(fpath):
                try:
                    update_acquisition_csv(fpath, self.x_data, self.z_raw_angstrom, self.z_display_angstrom)
                except Exception:
                    pass

        self.append_log(
            f"Profile leveled using R={xr:.2f} µm (◄ {r_span:.2f} µm) and M={xm:.2f} µm ({m_span:.2f} µm ►)."
        )

    def cmd_reset_level(self):
        if self.view_mode == "alignment":
            return
        self.z_display_angstrom = self.z_raw_angstrom.copy()
        self._update_plot()

        if self.active_acq_index is not None and 0 <= self.active_acq_index < len(self.acquisition_records):
            rec = self.acquisition_records[self.active_acq_index]
            rec["leveled"] = False
            rec["level_xr"] = None
            rec["level_xm"] = None
            rec["level_r_span"] = 0.0
            rec["level_m_span"] = 0.0
            fpath = os.path.join(self.data_dir, rec["file"])
            if os.path.exists(fpath):
                try:
                    update_acquisition_csv(fpath, self.x_data, self.z_raw_angstrom, self.z_display_angstrom)
                except Exception:
                    pass

        self.append_log("Profile leveling reset to raw trace.")

    def _update_plot(self):
        factor = z_unit_factor(self.z_unit.get())
        z_scaled = self.z_display_angstrom * factor
        self.line_profile.set_data(self.x_data, z_scaled)
        self.ax.set_xlim(self.x_data[0], self.x_data[-1])

        ymin, ymax = np.min(z_scaled), np.max(z_scaled)
        margin = max((ymax - ymin) * 0.12, 10.0 * factor)
        self.ax.set_ylim(ymin - margin, ymax + margin)

        if self.bg_image_artist is not None:
            self.bg_image_artist.set_extent([self.x_data[0], self.x_data[-1], ymin - margin, ymax + margin])

        self._update_cursors()

    def _update_cursors(self):
        unit = self.z_unit.get()
        fmt = ".2f" if unit == "nm" else ".1f"
        xmin, xmax = float(self.x_data[0]), float(self.x_data[-1])

        try:
            r_span_raw = max(0.0, float(self.r_span_um.get()))
        except (tk.TclError, ValueError):
            r_span_raw = 0.0
        try:
            m_span_raw = max(0.0, float(self.m_span_um.get()))
        except (tk.TclError, ValueError):
            m_span_raw = 0.0

        xr, xm, r_left, m_right, zr, zm, dz, dx = evaluate_cursors(
            self.x_data,
            self.z_display_angstrom,
            self.r_pos_um.get(),
            self.m_pos_um.get(),
            unit,
            r_span_um=r_span_raw,
            m_span_um=m_span_raw
        )

        # Limite l'étendue des zones aux bornes réelles du profil [xmin, xmax]
        r_span_eff = max(0.0, xr - r_left)
        m_span_eff = max(0.0, m_right - xm)

        self.r_pos_um.set(round(xr, 2))
        self.m_pos_um.set(round(xm, 2))
        self.r_span_um.set(round(r_span_eff, 2))
        self.m_span_um.set(round(m_span_eff, 2))

        self.line_r.set_xdata([xr, xr])
        self.line_m.set_xdata([xm, xm])
        self.text_r_tag.set_x(xr)
        self.text_m_tag.set_x(xm)

        # Position des poignées triangulaires (extrêmes gauche de la zone R et droite de la zone M)
        self.handle_r_tri.set_xdata([r_left])
        self.handle_m_tri.set_xdata([m_right])

        # Mise à jour des rectangles transparents de moyennage
        self.zone_r_patch.set_x(r_left)
        self.zone_r_patch.set_width(xr - r_left)
        self.zone_m_patch.set_x(xm)
        self.zone_m_patch.set_width(m_right - xm)

        self.lbl_r_height.config(text=f"Z̄(R) = {zr:{fmt}} {unit}")
        self.lbl_m_height.config(text=f"Z̄(M) = {zm:{fmt}} {unit}")
        self.lbl_diff_main.config(text=f"|ΔZ| = {dz:{fmt}} {unit}   |   ΔX = {dx:.1f} µm")

        self._save_active_profile_state()

        self.canvas.draw_idle()

    def _on_mouse_press(self, event):
        if self.view_mode != "profile" or event.inaxes != self.ax or event.xdata is None:
            return

        # 1. Test prioritaire sur les poignées triangulaires en bas du graphique (y relatif < 0.14)
        _, y_axes = self.ax.transAxes.inverted().transform((event.x, event.y))
        if y_axes <= 0.14:
            # Hit-test en pixels pour pouvoir saisir même quand largeur = 0 µm
            x_r_handle = float(self.handle_r_tri.get_xdata()[0])
            x_m_handle = float(self.handle_m_tri.get_xdata()[0])
            px_r_handle, _ = self.ax.transData.transform((x_r_handle, 0.0))
            px_m_handle, _ = self.ax.transData.transform((x_m_handle, 0.0))

            dist_r_h = abs(event.x - px_r_handle)
            dist_m_h = abs(event.x - px_m_handle)
            if dist_r_h <= 14.0 or dist_m_h <= 14.0:
                self.dragging_cursor = "R_ZONE" if dist_r_h <= dist_m_h else "M_ZONE"
                return

        # 2. Test sur les lignes verticales principales R et M
        span = self.x_data[-1] - self.x_data[0]
        tol = span * 0.025
        dist_r = abs(event.xdata - self.r_pos_um.get())
        dist_m = abs(event.xdata - self.m_pos_um.get())
        if dist_r < tol or dist_m < tol:
            self.dragging_cursor = "R" if dist_r <= dist_m else "M"

    def _on_mouse_move(self, event):
        if self.view_mode != "profile" or self.dragging_cursor is None or event.inaxes != self.ax or event.xdata is None:
            return
        xmin, xmax = float(self.x_data[0]), float(self.x_data[-1])
        x_clamped = max(xmin, min(xmax, float(event.xdata)))

        if self.dragging_cursor == "R":
            self.r_pos_um.set(x_clamped)
        elif self.dragging_cursor == "M":
            self.m_pos_um.set(x_clamped)
        elif self.dragging_cursor == "R_ZONE":
            # La poignée R s'étire uniquement vers la gauche du curseur R
            xr = float(self.r_pos_um.get())
            self.r_span_um.set(max(0.0, xr - x_clamped))
        elif self.dragging_cursor == "M_ZONE":
            # La poignée M s'étire uniquement vers la droite du curseur M
            xm = float(self.m_pos_um.get())
            self.m_span_um.set(max(0.0, x_clamped - xm))

        self._update_cursors()

    def _on_mouse_release(self, event):
        self.dragging_cursor = None

    # --------------------------------------------------------------------------
    # USB CAMERA DETECTION & BACKGROUND OVERLAY
    # --------------------------------------------------------------------------
    def _refresh_camera_list(self):
        found = []
        if HAS_CV2:
            for idx in range(8):
                cap = cv2.VideoCapture(idx)
                if cap is not None and cap.isOpened():
                    ret, _ = cap.read()
                    if ret:
                        w = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
                        h = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
                        found.append((idx, f"Camera {idx} ({w}x{h})"))
                    cap.release()
        if not found:
            found = [(0, "Camera 0 (default)")]

        self.available_cameras = found
        labels = [item[1] for item in found]
        saved_idx = int(self.cfg.data["scan_defaults"].get("camera_index", 0))

        def _apply():
            self.cam_combo["values"] = labels
            sel = 0
            for i, (idx, _) in enumerate(found):
                if idx == saved_idx:
                    sel = i
                    break
            self.cam_combo.current(sel)

        self.after(0, _apply)

    def _get_selected_camera_index(self):
        sel = self.cam_combo.current()
        if 0 <= sel < len(self.available_cameras):
            return self.available_cameras[sel][0]
        return int(self.cfg.data["scan_defaults"].get("camera_index", 0))

    def cmd_toggle_camera(self):
        if not HAS_CV2:
            messagebox.showerror("Missing Module", "Please install opencv-python to enable USB camera.")
            return
        if not self.cam_active:
            cam_idx = self._get_selected_camera_index()
            self.cap = cv2.VideoCapture(cam_idx)
            if not self.cap.isOpened():
                messagebox.showerror("USB Camera", f"Unable to open Camera {cam_idx}.")
                return
            self.cam_active = True
            self.btn_cam.config(text="ON", image=self.icons["cam_on"])
            self.cam_combo.config(state="disabled")
            self._update_camera_frame()
        else:
            self.cam_active = False
            self.btn_cam.config(text="Cam: OFF", image=self.icons["cam_off"])
            self.cam_combo.config(state="readonly")
            if self.cap:
                self.cap.release()
            if self.bg_image_artist is not None:
                self.bg_image_artist.remove()
                self.bg_image_artist = None
            self.canvas.draw_idle()

    def _update_camera_frame(self):
        if not self.cam_active or self.cap is None:
            return
        ret, frame = self.cap.read()
        if ret:
            rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
            xlim = self.ax.get_xlim()
            ylim = self.ax.get_ylim()
            extent = [xlim[0], xlim[1], ylim[0], ylim[1]]
            alpha_val = 1.0 if self.view_mode == "alignment" else 0.55
            if self.bg_image_artist is None:
                self.bg_image_artist = self.ax.imshow(rgb, aspect="auto", extent=extent, alpha=alpha_val, zorder=1)
            else:
                self.bg_image_artist.set_data(rgb)
                self.bg_image_artist.set_extent(extent)
                self.bg_image_artist.set_alpha(alpha_val)
            self.canvas.draw_idle()
        self.after(50, self._update_camera_frame)

    # --------------------------------------------------------------------------
    # UTILITIES & SAFE SHUTDOWN
    # --------------------------------------------------------------------------
    def _load_demo_profile(self):
        self.x_data, self.z_raw_angstrom, self.z_display_angstrom = generate_demo_profile(
            self.scan_length_um.get(), n_pts=1000
        )

    def cmd_export_delta_z(self):
        """Exporte la liste des profils (Profile name et DeltaZ (Step)) au format CSV dans ./Results."""
        if not self.acquisition_records:
            messagebox.showinfo("Export DeltaZ", "No profiles in the list to export.")
            return

        results_dir = os.path.join(self.base_dir, "Results")
        os.makedirs(results_dir, exist_ok=True)

        unit = self.z_unit.get()
        factor = z_unit_factor(unit)
        fmt = ".3f" if unit == "nm" else ".2f"

        default_base = (
            os.path.splitext(os.path.basename(self.current_project_path))[0] + "_DeltaZ"
            if self.current_project_path
            else f"DeltaZ_summary_{time.strftime('%Y%m%d_%H%M')}"
        )

        path = filedialog.asksaveasfilename(
            title="Export DeltaZ Summary (CSV)",
            initialdir=results_dir,
            defaultextension=".csv",
            initialfile=f"{default_base}.csv",
            filetypes=[("CSV (*.csv)", "*.csv"), ("All files", "*.*")]
        )
        if not path:
            return

        try:
            with open(path, mode="w", newline="", encoding="utf-8-sig") as f:
                writer = csv.writer(f, delimiter=";")
                writer.writerow(["Profile name", f"DeltaZ (Step) [{unit}]"])
                for rec in self.acquisition_records:
                    dz_A = rec.get("delta_z_angstrom")
                    if dz_A is not None:
                        dz_val = f"{abs(float(dz_A)) * factor:{fmt}}"
                    else:
                        dz_val = ""
                    writer.writerow([rec.get("name", rec.get("file", "")), dz_val])

            self.append_log(
                f"[OK] Exported DeltaZ table ({len(self.acquisition_records)} profiles, {unit}) -> {os.path.basename(path)}"
            )
        except Exception as e:
            messagebox.showerror("Export DeltaZ Error", f"Unable to export CSV:\n{e}")

    def _emergency_cleanup_on_exit(self):
        if not self._closing:
            self._closing = True
            if self.ctrl.connected:
                self.ctrl.safe_retract_and_park()
                self.ctrl.disconnect()
            try:
                self._save_current_config()
            except Exception:
                pass

    def on_close(self):
        if self._closing:
            return
        self._closing = True

        self.cam_active = False
        if self.cap:
            try:
                self.cap.release()
            except Exception:
                pass

        if self.ctrl.connected:
            try:
                self.conn_status_var.set("Retracting tower & turning off LED...")
                self.update_idletasks()
            except Exception:
                pass
            self.ctrl.safe_retract_and_park()
            self.ctrl.disconnect()

        try:
            self._save_current_config()
        except Exception as e:
            print(f"[JSON Save Error] {e}")

        self.destroy()