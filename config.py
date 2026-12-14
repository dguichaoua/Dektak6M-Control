import os
import json

DEFAULT_CONFIG = {
    "files": {
        "firmware": "zworld.dlp",
        "ini": "D6m1000.ini",
        "dmc": "D6_V8_35.DMC"
    },
    "serial": {
        "port": "SIMULATED (Dektak 6M Virtual)",
        "baudrate": 57600,
        "bytesize": 8,
        "parity": "N",
        "stopbits": 1,
        "xonxoff": False,
        "rtscts": False,
        "dsrdtr": False,
        "timeout": 1.0
    },
    "scan_defaults": {
        "length_um": 2000.0,
        "points": 2000,
        "duration_s": 13.0,
        "force_mg": 3.0,
        "gain_index": 1,
        "scan_type": 0,
        "led_brightness": 120,
        "camera_index": 0,
        "auto_flash_dmc": False,
        "z_unit": "nm"
    },
    "calibration": {
        "force_weights_mg": [0.00, 1.08, 6.26, 15.30],
        "force_dacs": [16800, 18250, 25100, 34500],
        "z_scales_angstrom_per_count": {
            "0": 2.0,
            "1": 20.0,
            "2": 80.0
        }
    },
    "cursors": {
        "r_pos_um": 200.0,
        "m_pos_um": 1800.0
    }
}


class ConfigManager:
    def __init__(self, base_dir):
        self.base_dir = base_dir
        self.config_path = os.path.join(base_dir, "dektak_config.json")
        self.data = self.load()

    def load(self):
        if not os.path.exists(self.config_path):
            self.data = json.loads(json.dumps(DEFAULT_CONFIG))
            self.save()
            return self.data
        try:
            with open(self.config_path, "r", encoding="utf-8") as f:
                loaded = json.load(f)
            merged = json.loads(json.dumps(DEFAULT_CONFIG))
            for section, val in loaded.items():
                if isinstance(val, dict) and section in merged:
                    merged[section].update(val)
                else:
                    merged[section] = val
            self.data = merged
            return self.data
        except Exception:
            return json.loads(json.dumps(DEFAULT_CONFIG))

    def save(self):
        with open(self.config_path, "w", encoding="utf-8") as f:
            json.dump(self.data, f, indent=4, ensure_ascii=False)
            f.flush()
            os.fsync(f.fileno())

    def resolve_path(self, key):
        rel_or_abs = self.data["files"].get(key, "")
        if not rel_or_abs:
            return ""
        if os.path.isabs(rel_or_abs):
            return rel_or_abs
        return os.path.join(self.base_dir, rel_or_abs)
