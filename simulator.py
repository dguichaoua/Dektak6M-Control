import time
import numpy as np


class SimulatedDektakSerial:
    """Drop-in replacement for serial.Serial emulating Z-World / Galil Dektak 6M responses."""

    def __init__(self, z_scales_map=None):
        self.is_open = True
        self._rx_queue = []
        self._z_scales = z_scales_map or {"0": 2.0, "1": 20.0, "2": 80.0}
        self._gain = 1
        self._force_dac = 23000
        self._led = 120
        self._tower_z = 0.0
        self._abort = False

    def reset_input_buffer(self):
        self._rx_queue.clear()

    def flush(self):
        pass

    def close(self):
        self.is_open = False
        self._rx_queue.clear()

    def read_all(self):
        out = b"".join(item[0].encode("ascii") if isinstance(item, tuple) else item for item in self._rx_queue)
        self._rx_queue.clear()
        return out

    def read(self, size=1):
        data = self.read_all()
        return data[:size]

    def write(self, data: bytes):
        if not self.is_open:
            return 0
        if b"\x1b" in data:
            self._abort = True
            self._rx_queue.append(b"ready\r\n")
            return len(data)

        cmd = data.decode("ascii", errors="ignore").strip()
        if not cmd:
            return len(data)

        parts = cmd.split()
        op = parts[0].lower()

        if op == "ver":
            self._enqueue(["r: ZWorld Dektak 6M Simulator v2.3", "ready"])
        elif op == "set":
            self._enqueue([">"])
        elif op == "gc":
            self._enqueue(["s: Configuring scan drive...", "s: Scan drive calibrated", "ready"])
        elif op == "reset":
            self._tower_z = 0.0
            self._enqueue(["s: Homing tower...", "s: Homing XY stage...", "ready"])
        elif op == "tn":
            self._tower_z = -12500.0
            self._enqueue(["s: Engaging...", "s: Ready", "ready"])
        elif op == "tr":
            self._tower_z = 0.0
            self._enqueue(["s: Retracting tower...", "ready"])
        elif op == "tj":
            self._tower_z = max(0.0, self._tower_z + 2500.0)
            self._enqueue(["ready"])
        elif op == "sg" and len(parts) >= 2:
            self._gain = int(parts[1])
            self._enqueue(["ready"])
        elif op == "sf" and len(parts) >= 2:
            self._force_dac = int(parts[1])
            self._enqueue(["ready"])
        elif op == "rf":
            self._enqueue([f"r: {self._force_dac}", "ready"])
        elif op == "si" and len(parts) >= 3:
            self._led = int(parts[2])
            self._enqueue(["ready"])
        elif op == "sv":
            self._enqueue(["ready"])
        elif op == "@mg" and len(parts) >= 2:
            var = parts[1].upper()
            if var == "_BGZ":
                self._enqueue(["r: 0.0000", "ready"])
            elif var == "_TPZ":
                self._enqueue([f"r: {self._tower_z:.1f}", "ready"])
            else:
                self._enqueue(["r: 0", "ready"])
        elif op == "scn" and len(parts) >= 3:
            n_pts = max(10, int(parts[1]))
            length_um = float(parts[2])
            self._generate_random_scan(n_pts, length_um)
        else:
            self._enqueue(["ready"])

        return len(data)

    def _enqueue(self, lines):
        for l in lines:
            self._rx_queue.append((l + "\r\n").encode("ascii"))

    def _generate_random_scan(self, n_pts, length_um):
        """Generates a realistic random surface profile (step/trench/thin-film + tilt + roughness)."""
        self._abort = False
        scale_A = float(self._z_scales.get(str(self._gain), 20.0))
        x = np.linspace(0.0, length_um, n_pts)

        # 1. Pente résiduelle aléatoire (permet de tester Level R-M)
        tilt_A = np.random.uniform(-0.8, 0.8) * x

        # 2. Motif topographique aléatoire (marche montante, descendante, tranchée ou plateau)
        mode = np.random.choice(["step_up", "step_down", "trench", "island"])
        step_h_A = np.random.uniform(350.0, 4500.0)  # 35 nm à 450 nm
        edge1 = length_um * np.random.uniform(0.20, 0.40)
        edge2 = length_um * np.random.uniform(0.60, 0.82)
        slope_w = max(length_um * 0.008, 2.0)

        s1 = 0.5 * (1.0 + np.tanh((x - edge1) / slope_w))
        s2 = 0.5 * (1.0 + np.tanh((x - edge2) / slope_w))

        if mode == "step_up":
            topo_A = step_h_A * s1
        elif mode == "step_down":
            topo_A = step_h_A * (1.0 - s1)
        elif mode == "trench":
            topo_A = -step_h_A * (s1 - s2)
        else:
            topo_A = step_h_A * (s1 - s2)

        # 3. Ondulation basse fréquence + rugosité haute fréquence
        waviness_A = np.random.uniform(15.0, 90.0) * np.sin(2.0 * np.pi * x / max(length_um * 0.7, 1.0))
        noise_A = np.random.normal(0.0, np.random.uniform(8.0, 35.0), size=n_pts)

        z_total_A = topo_A + tilt_A + waviness_A + noise_A

        # Conversion inverse exacte vers les comptes bruts ADC (32767 - z_counts)
        z_counts = np.clip(np.round(32767.0 - (z_total_A / scale_A)), 0, 65535).astype(int)

        # Délai inter-point pour simuler le tracé temps réel (~3 secondes au total)
        dt = min(0.003, 3.0 / max(n_pts, 1))
        for val in z_counts:
            self._rx_queue.append((f"{val}\r\n", dt))
        self._rx_queue.append(("ready\r\n", 0.01))

    def readline(self):
        if not self.is_open:
            return b""
        if not self._rx_queue:
            time.sleep(0.02)
            return b""
        item = self._rx_queue.pop(0)
        if isinstance(item, tuple):
            raw_str, delay = item
            if self._abort:
                self._rx_queue.clear()
                return b"ready\r\n"
            if delay > 0:
                time.sleep(delay)
            return raw_str.encode("ascii")
        time.sleep(0.015)
        return item
