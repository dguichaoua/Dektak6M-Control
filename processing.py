import os
import json
import time
import numpy as np


def z_unit_factor(unit: str) -> float:
    return 0.1 if unit == "nm" else 1.0


def compute_zone_mean(x_um: np.ndarray, z_arr: np.ndarray, x_start: float, x_end: float) -> float:
    """Calcule la moyenne de z_arr sur l'intervalle [x_start, x_end] (ou l'interpolation si largeur nulle)."""
    xmin, xmax = float(x_um[0]), float(x_um[-1])
    a = max(xmin, min(xmax, float(min(x_start, x_end))))
    b = max(xmin, min(xmax, float(max(x_start, x_end))))
    if abs(b - a) < 1e-9:
        return float(np.interp(a, x_um, z_arr))
    mask = (x_um >= a) & (x_um <= b)
    if np.any(mask):
        return float(np.mean(z_arr[mask]))
    return float(np.interp(0.5 * (a + b), x_um, z_arr))


def level_profile_between_cursors(
    x_um: np.ndarray,
    z_angstrom: np.ndarray,
    xr: float,
    xm: float,
    r_span_um: float = 0.0,
    m_span_um: float = 0.0
) -> np.ndarray:
    """Nivelle le profil en alignant les hauteurs moyennes des zones R (gauche) et M (droite)."""
    xmin, xmax = float(x_um[0]), float(x_um[-1])
    xr_c = max(xmin, min(xmax, float(xr)))
    xm_c = max(xmin, min(xmax, float(xm)))
    r_left = max(xmin, xr_c - max(0.0, float(r_span_um)))
    m_right = min(xmax, xm_c + max(0.0, float(m_span_um)))

    x_ref_r = 0.5 * (r_left + xr_c)
    x_ref_m = 0.5 * (xm_c + m_right)
    if abs(x_ref_m - x_ref_r) < 1e-6:
        return z_angstrom.copy()

    zr = compute_zone_mean(x_um, z_angstrom, r_left, xr_c)
    zm = compute_zone_mean(x_um, z_angstrom, xm_c, m_right)
    slope = (zm - zr) / (x_ref_m - x_ref_r)
    baseline = zr + slope * (x_um - x_ref_r)
    return z_angstrom - baseline


def evaluate_cursors(
    x_um: np.ndarray,
    z_angstrom: np.ndarray,
    xr: float,
    xm: float,
    unit: str,
    r_span_um: float = 0.0,
    m_span_um: float = 0.0
):
    factor = z_unit_factor(unit)
    z_scaled = z_angstrom * factor
    xmin, xmax = float(x_um[0]), float(x_um[-1])

    xr_clamped = max(xmin, min(xmax, float(xr)))
    xm_clamped = max(xmin, min(xmax, float(xm)))

    r_left = max(xmin, xr_clamped - max(0.0, float(r_span_um)))
    m_right = min(xmax, xm_clamped + max(0.0, float(m_span_um)))

    zr = compute_zone_mean(x_um, z_scaled, r_left, xr_clamped)
    zm = compute_zone_mean(x_um, z_scaled, xm_clamped, m_right)

    return (
        xr_clamped,
        xm_clamped,
        r_left,
        m_right,
        zr,
        zm,
        abs(zm - zr),
        abs(xm_clamped - xr_clamped)
    )


def format_delta_z(delta_z_angstrom: float | None, unit: str) -> str:
    if delta_z_angstrom is None:
        return ""
    val = abs(float(delta_z_angstrom)) * z_unit_factor(unit)
    fmt = ".2f" if unit == "nm" else ".1f"
    return f"{val:{fmt}} {unit}"


def generate_demo_profile(length_um: float, n_pts: int = 1000):
    x = np.linspace(0.0, float(length_um), n_pts)
    step_A = np.where((x > x[-1] * 0.3) & (x < x[-1] * 0.7), 1250.0, 0.0)
    tilt_A = 0.4 * x
    noise_A = np.random.normal(0.0, 12.0, size=x.shape)
    z_raw = step_A + tilt_A + noise_A
    return x, z_raw, z_raw.copy()


def normalize_acquisition_record(item) -> dict:
    """Normalise une entrée de profil (chaîne legacy ou dictionnaire complet) vers le format v3."""
    if isinstance(item, str):
        fname = item
        base_name = os.path.splitext(fname)[0]
        return {
            "file": fname,
            "name": base_name,
            "delta_z_angstrom": None,
            "r_pos_um": None,
            "m_pos_um": None,
            "r_span_um": 0.0,
            "m_span_um": 0.0,
            "leveled": False,
            "level_xr": None,
            "level_xm": None,
            "level_r_span": 0.0,
            "level_m_span": 0.0,
        }
    if isinstance(item, dict):
        fname = str(item.get("file", ""))
        default_name = os.path.splitext(fname)[0] if fname else "Profile"
        dz = item.get("delta_z_angstrom", None)
        if dz is None and item.get("delta_z_nm") is not None:
            dz = float(item["delta_z_nm"]) * 10.0
        return {
            "file": fname,
            "name": str(item.get("name") or default_name),
            "delta_z_angstrom": abs(float(dz)) if dz is not None else None,
            "r_pos_um": float(item["r_pos_um"]) if item.get("r_pos_um") is not None else None,
            "m_pos_um": float(item["m_pos_um"]) if item.get("m_pos_um") is not None else None,
            "r_span_um": max(0.0, float(item.get("r_span_um", 0.0))),
            "m_span_um": max(0.0, float(item.get("m_span_um", 0.0))),
            "leveled": bool(item.get("leveled", False)),
            "level_xr": float(item["level_xr"]) if item.get("level_xr") is not None else None,
            "level_xm": float(item["level_xm"]) if item.get("level_xm") is not None else None,
            "level_r_span": max(0.0, float(item.get("level_r_span", 0.0))),
            "level_m_span": max(0.0, float(item.get("level_m_span", 0.0))),
        }
    return normalize_acquisition_record("Profile.csv")


def save_project_file(
    path: str,
    parameters: dict,
    cursors: dict,
    x_um: np.ndarray,
    z_raw_A: np.ndarray,
    z_disp_A: np.ndarray,
    acquisitions: list = None,
    active_file: str = None
):
    norm_acqs = [normalize_acquisition_record(a) for a in (acquisitions or [])]
    project_data = {
        "format": "Dektak6M_Project_v3",
        "timestamp": time.strftime("%Y-%m-%d %H:%M:%S"),
        "parameters": parameters,
        "cursors": cursors,
        "active_file": active_file,
        "acquisitions": norm_acqs,
        "profile": {
            "x_um": x_um.tolist(),
            "z_raw_angstrom": z_raw_A.tolist(),
            "z_display_angstrom": z_disp_A.tolist()
        }
    }
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(project_data, f, indent=2)


def load_project_file(path: str) -> dict:
    with open(path, "r", encoding="utf-8") as f:
        proj = json.load(f)

    prof = proj.get("profile", {})
    x_arr = np.array(prof.get("x_um", []), dtype=float)
    if "z_display_angstrom" in prof:
        z_raw = np.array(prof.get("z_raw_angstrom", []), dtype=float)
        z_disp = np.array(prof.get("z_display_angstrom", z_raw), dtype=float)
    else:
        z_raw = np.array(prof.get("z_raw_nm", []), dtype=float) * 10.0
        z_disp = np.array(prof.get("z_display_nm", []), dtype=float) * 10.0

    raw_acqs = proj.get("acquisitions", [])
    norm_acqs = [normalize_acquisition_record(a) for a in raw_acqs]

    return {
        "parameters": proj.get("parameters", {}),
        "cursors": proj.get("cursors", {}),
        "active_file": proj.get("active_file", None),
        "acquisitions": norm_acqs,
        "x_um": x_arr,
        "z_raw_angstrom": z_raw,
        "z_display_angstrom": z_disp
    }


def export_profile_tabular(path: str, x_um: np.ndarray, z_angstrom: np.ndarray, unit: str):
    col_z = "Z_nm" if unit == "nm" else "Z_Angstrom"
    z_out = z_angstrom * z_unit_factor(unit)
    data = np.column_stack((x_um, z_out))
    delim = "," if path.lower().endswith(".csv") else "\t"
    np.savetxt(path, data, delimiter=delim, header=f"X_um{delim}{col_z}", comments="")


def save_acquisition_csv(data_dir: str, x_um: np.ndarray, z_raw_A: np.ndarray, z_disp_A: np.ndarray) -> str:
    """Sauvegarde automatique d'une acquisition dans ./Data/ProfileAAAAMMJJHHMM.csv (avec gestion des collisions dans la même minute)."""
    os.makedirs(data_dir, exist_ok=True)
    stamp = time.strftime("%Y%m%d%H%M")
    filename = f"Profile{stamp}.csv"
    full_path = os.path.join(data_dir, filename)
    counter = 1
    while os.path.exists(full_path):
        filename = f"Profile{stamp}_{counter:02d}.csv"
        full_path = os.path.join(data_dir, filename)
        counter += 1

    data = np.column_stack((x_um, z_raw_A, z_disp_A))
    np.savetxt(
        full_path,
        data,
        delimiter=",",
        header="X_um,Z_raw_Angstrom,Z_display_Angstrom",
        comments=""
    )
    return filename


def update_acquisition_csv(filepath: str, x_um: np.ndarray, z_raw_A: np.ndarray, z_disp_A: np.ndarray):
    """Met à jour le fichier CSV d'acquisition avec la trace nivelée courante."""
    data = np.column_stack((x_um, z_raw_A, z_disp_A))
    np.savetxt(
        filepath,
        data,
        delimiter=",",
        header="X_um,Z_raw_Angstrom,Z_display_Angstrom",
        comments=""
    )


def load_acquisition_csv(filepath: str):
    """Charge un fichier CSV d'acquisition (2 ou 3 colonnes) et retourne (x_um, z_raw_A, z_disp_A)."""
    arr = np.loadtxt(filepath, delimiter=",", skiprows=1)
    if arr.ndim == 1:
        arr = arr.reshape(1, -1)
    x_um = arr[:, 0]
    if arr.shape[1] >= 3:
        z_raw_A = arr[:, 1]
        z_disp_A = arr[:, 2]
    else:
        z_raw_A = arr[:, 1]
        z_disp_A = arr[:, 1].copy()
    return x_um, z_raw_A, z_disp_A