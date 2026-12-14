import os
import time
import threading
import configparser
import numpy as np
import serial

from simulator import SimulatedDektakSerial


class DektakController:
    INIT_SET_SEQUENCE = [
        (1, 1), (2, 5), (3, 20), (4, 100), (0, 0),
        (5, 4), (6, 1), (29, 1500), (7, 1), (16, 2000),
        (21, 30000), (22, 10000), (23, 50), (24, 50), (25, 50),
        (26, 100), (27, 40000), (28, 2000), (30, 0), (31, 33),
        (8, 600), (9, 36800), (10, 4938), (11, 1581), (12, -100),
        (13, 15414), (14, 100), (15, 200), (32, 1), (20, 2000),
        (17, 4000), (18, 200), (19, 100)
    ]

    def __init__(self, config_mgr, log_callback=None, status_callback=None):
        self.cfg = config_mgr
        self.ser = None
        self.connected = False
        self.lock = threading.Lock()
        self.log = log_callback if log_callback else print
        self.set_status = status_callback if status_callback else (lambda s: None)
        self.dmc_params = {}

    def autoload_system_files(self):
        dip_path = self.cfg.resolve_path("firmware")
        ini_path = self.cfg.resolve_path("ini")
        dmc_path = self.cfg.resolve_path("dmc")

        if os.path.exists(dip_path):
            self.log(f"[OK] Firmware found: {os.path.basename(dip_path)} ({os.path.getsize(dip_path)} B)")
        else:
            self.log(f"[!] Firmware missing: {dip_path}")

        if os.path.exists(ini_path):
            self.load_ini(ini_path)
        else:
            self.log(f"[!] INI file missing: {ini_path}")

    def load_ini(self, ini_path):
        parser = configparser.ConfigParser(strict=False)
        parser.read(ini_path, encoding="latin-1")

        weights, dacs = [], []
        for section in parser.sections():
            for i in range(16):
                wk, dk = f"w{i}", f"d{i}"
                if parser.has_option(section, wk) and parser.has_option(section, dk):
                    try:
                        w_val = float(parser.get(section, wk).strip())
                        d_val = int(float(parser.get(section, dk).strip()))
                        weights.append(w_val)
                        dacs.append(d_val)
                    except ValueError:
                        pass

        if len(weights) >= 2:
            pairs = sorted(zip(weights, dacs))
            self.cfg.data["calibration"]["force_weights_mg"] = [p[0] for p in pairs]
            self.cfg.data["calibration"]["force_dacs"] = [p[1] for p in pairs]
            self.log(f"[OK] Force calibration loaded ({len(pairs)} pts) from {os.path.basename(ini_path)}")
        else:
            self.log(f"[Info] No W0..Dn table in {os.path.basename(ini_path)}, using JSON calibration.")


    def mg_to_dac(self, force_mg):
        w = self.cfg.data["calibration"]["force_weights_mg"]
        d = self.cfg.data["calibration"]["force_dacs"]
        dac = np.interp(force_mg, w, d)
        return int(round(dac))

    def get_z_scale_angstrom(self, gain_idx):
        scales = self.cfg.data["calibration"].get(
            "z_scales_angstrom_per_count",
            {"0": 2.0, "1": 20.0, "2": 80.0}
        )
        return float(scales.get(str(gain_idx), 20.0))

    @staticmethod
    def _crc16_xmodem(data: bytes) -> int:
        crc = 0x0000
        for byte in data:
            crc ^= (byte << 8)
            for _ in range(8):
                if crc & 0x8000:
                    crc = ((crc << 1) ^ 0x1021) & 0xFFFF
                else:
                    crc = (crc << 1) & 0xFFFF
        return crc

    def _upload_xmodem(self, filepath):
        """
        Strict XMODEM-CRC implementation (133-byte frames) matching the Z-World bootloader:
        [0x01 SOH] [BLK] [255 - BLK] [128 bytes payload, padded 0x1A] [CRC_HI] [CRC_LO]
        """
        SOH = 0x01
        EOT = 0x04
        ACK = 0x06
        NAK = 0x15
        CAN = 0x18
        CRC_REQ = 0x43  # 'C'
        PAD = 0x1A

        with open(filepath, "rb") as f:
            firmware_data = f.read()

        total_blocks = (len(firmware_data) + 127) // 128
        self.log(f"[XMODEM-CRC] Sending {len(firmware_data)} bytes ({total_blocks} packets)...")

        self.ser.timeout = 1.0
        t0 = time.time()
        got_c = False
        while time.time() - t0 < 10.0:
            b = self.ser.read(1)
            if b and b[0] == CRC_REQ:
                got_c = True
                break
        if not got_c:
            raise TimeoutError("Z-World bootloader ('C') not detected within 10s.")

        block_num = 1
        for offset in range(0, len(firmware_data), 128):
            chunk = firmware_data[offset:offset + 128]
            if len(chunk) < 128:
                chunk += bytes([PAD]) * (128 - len(chunk))

            blk = block_num & 0xFF
            inv_blk = 0xFF - blk
            crc = self._crc16_xmodem(chunk)
            packet = bytes([SOH, blk, inv_blk]) + chunk + bytes([(crc >> 8) & 0xFF, crc & 0xFF])

            sent_ok = False
            for attempt in range(10):
                self.ser.write(packet)
                self.ser.flush()

                ack = self.ser.read(1)
                if ack and ack[0] == ACK:
                    sent_ok = True
                    break
                elif ack and ack[0] == CAN:
                    raise RuntimeError("Transfer aborted by controller (CAN).")
                else:
                    self.log(f"[!] Packet {block_num}/{total_blocks}: waiting ACK (try {attempt + 1}/10)...")
                    time.sleep(0.1)

            if not sent_ok:
                raise RuntimeError(f"Failed to transmit packet {block_num}/{total_blocks}.")

            if block_num % 25 == 0 or block_num == total_blocks:
                self.log(f"[XMODEM-CRC] Progress: {block_num}/{total_blocks} packets ({int(100 * block_num / total_blocks)}%)")

            block_num += 1

        eot_ok = False
        for _ in range(10):
            self.ser.write(bytes([EOT]))
            self.ser.flush()
            ack = self.ser.read(1)
            if ack and ack[0] == ACK:
                eot_ok = True
                break
            time.sleep(0.1)

        if not eot_ok:
            raise RuntimeError("EOT not acknowledged by controller.")

        self.log("[OK] Firmware loaded into RAM (EOT acknowledged).")

    def connect(self, port=None, led_brightness=None):
        firmware_path = self.cfg.resolve_path("firmware")
        s_cfg = self.cfg.data["serial"]
        target_port = port if port else s_cfg.get("port", "/dev/ttyUSB0")
        target_led = int(led_brightness) if led_brightness is not None else int(self.cfg.data["scan_defaults"]["led_brightness"])

        try:
            if self.ser and self.ser.is_open:
                self.ser.close()

            self.set_status("Connecting...")
            is_sim = str(target_port).startswith("SIMULATED")

            if is_sim:
                scales = self.cfg.data["calibration"].get(
                    "z_scales_angstrom_per_count", {"0": 2.0, "1": 20.0, "2": 80.0}
                )
                self.ser = SimulatedDektakSerial(z_scales_map=scales)
                self.log("[SIM] Connected to Virtual Dektak 6M Simulator (57600 baud emulated).")
            else:
                self.ser = serial.Serial(
                    port=target_port,
                    baudrate=int(s_cfg.get("baudrate", 57600)),
                    bytesize=int(s_cfg.get("bytesize", 8)),
                    parity=str(s_cfg.get("parity", "N")),
                    stopbits=float(s_cfg.get("stopbits", 1)),
                    xonxoff=bool(s_cfg.get("xonxoff", False)),
                    rtscts=bool(s_cfg.get("rtscts", False)),
                    dsrdtr=bool(s_cfg.get("dsrdtr", False)),
                    timeout=float(s_cfg.get("timeout", 1.0))
                )
                self.log(f"Opened {target_port} ({s_cfg['baudrate']} baud, {s_cfg['bytesize']}{s_cfg['parity']}{s_cfg['stopbits']}).")

                self.ser.reset_input_buffer()
                time.sleep(1.2)
                boot_bytes = self.ser.read_all()

                need_upload = b"C" in boot_bytes
                if not need_upload:
                    self.ser.write(b"ver\r")
                    time.sleep(0.4)
                    probe = self.ser.read_all().decode("ascii", errors="ignore")
                    if "C" in probe and "ready" not in probe.lower():
                        need_upload = True

                if need_upload:
                    if not os.path.exists(firmware_path):
                        raise FileNotFoundError(f"Firmware not found: {firmware_path}")
                    self.set_status("Uploading Firmware...")
                    self.log(f"Bootloader detected ('C'). XMODEM-CRC upload: {os.path.basename(firmware_path)}...")
                    self._upload_xmodem(firmware_path)

                    self.set_status("Booting Zworld OS...")
                    t_boot = time.time()
                    while time.time() - t_boot < 15.0:
                        raw = self.ser.readline()
                        if not raw:
                            continue
                        line = raw.decode("ascii", errors="ignore").strip()
                        if line and not line.startswith("\x1b"):
                            self.log(f"[BOOT] {line}")
                            if line.lower().endswith("ready"):
                                break

            self.set_status("Configuring Parameters...")
            ver_resp = self.send_command("ver", wait_ready=True, timeout=3.0)
            self.log(f"Firmware ver -> {ver_resp.strip()}")

            for idx, val in self.INIT_SET_SEQUENCE:
                self.send_command(f"set {idx} {val}", wait_ready=True, timeout=2.0)
            self.log("[OK] 33 system parameters ('set') loaded.")

            # NOTE: Galil DMC flash/command block intentionally kept untouched
            # to preserve the restored Galil memory image.

            self.set_status("Homing Tower & Scan Drive...")
            self.log("Configuring Scan Drive (gc 1)...")
            gc_resp = self.send_command("gc 1", wait_ready=True, timeout=180.0)
            time.sleep(0.5 if not is_sim else 0.05)
            for l in gc_resp.splitlines():
                if l.startswith("s:"):
                    self.log(l)

            self.send_command("si 0 0", wait_ready=True, timeout=3.0)

            self.log("Executing full hardware reset & stage homing (reset)...")
            rst_resp = self.send_command("reset", wait_ready=True, timeout=100.0)
            time.sleep(2.0 if not is_sim else 0.05)
            for l in rst_resp.splitlines():
                if l.startswith("s:"):
                    self.log(l)

            self.send_command("sv 0", wait_ready=True, timeout=3.0)
            self.send_command(f"si 0 {target_led}", wait_ready=True, timeout=3.0)
            self.log(f"LED initialized to program brightness (si 0 {target_led}).")

            self.connected = True
            self.set_status("Connected (Sim)" if is_sim else "Connected")
            self.log("[READY] Dektak 6M initialized and ready.")
            return True

        except Exception as e:
            self.log(f"[Error] Connection failed: {e}")
            if self.ser and self.ser.is_open:
                self.ser.close()
            self.connected = False
            self.set_status("Disconnected")
            return False

    def disconnect(self):
        if self.ser and self.ser.is_open:
            try:
                self.safe_retract_and_park()
                self.ser.close()
            except Exception:
                pass
        self.connected = False
        self.set_status("Disconnected")
        self.log("Serial port closed.")

    def send_command(self, cmd, wait_ready=True, timeout=6.0):
        if not self.ser or not self.ser.is_open:
            return ""
        with self.lock:
            self.ser.reset_input_buffer()
            self.ser.write((cmd.strip() + "\r").encode("ascii"))
            if not wait_ready:
                return ""
            t0 = time.time()
            lines = []
            while time.time() - t0 < timeout:
                raw = self.ser.readline()
                if not raw:
                    continue
                line = raw.decode("ascii", errors="ignore").strip()
                if line:
                    lines.append(line)
                    if line.startswith("e:"):
                        raise RuntimeError(f"Controller error on '{cmd}': {line}")
                    if line.lower().endswith("ready") or line == ">":
                        break
            else:
                if lines:
                    self.log(f"[Timeout {timeout}s] '{cmd}' -> {lines}")
            return "\n".join(lines)

    def _send_and_drain(self, cmd, wait_time=1.0):
        if not self.ser or not self.ser.is_open:
            return []
        lines = []
        with self.lock:
            try:
                self.ser.reset_input_buffer()
                self.ser.write((cmd.strip() + "\r").encode("ascii"))
                self.ser.flush()
                t0 = time.time()
                while time.time() - t0 < wait_time:
                    raw = self.ser.readline()
                    if not raw:
                        continue
                    line = raw.decode("ascii", errors="ignore").strip()
                    if line:
                        lines.append(line)
                        if line.lower().endswith("ready") or line == ">" or line.startswith("e:"):
                            break
            except Exception:
                pass
        return lines

    def safe_retract_and_park(self):
        """Stops motion, releases stylus (sf 0), waits for full tower retraction (tr), then turns off LED (sv 0 + si 0 0)."""
        if not self.ser or not self.ser.is_open:
            return

        with self.lock:
            try:
                self.ser.write(b"\x1b\r")
                self.ser.flush()
            except Exception:
                pass
        time.sleep(0.35)
        with self.lock:
            try:
                self.ser.reset_input_buffer()
            except Exception:
                pass

        # 1. Release stylus
        self._send_and_drain("sf 0", wait_time=2.5)
        time.sleep(0.3)

        # 2. Retract tower to top Home limit and wait for completion
        self._send_and_drain("tr", wait_time=12.0)

        t_start = time.time()
        axis_stopped = False
        while time.time() - t_start < 12.0:
            time.sleep(0.4)
            resp = self._send_and_drain("@MG _BGZ", wait_time=0.8)
            for r in resp:
                clean = r.replace("r:", "").replace("ready", "").strip()
                try:
                    if float(clean) == 0.0:
                        axis_stopped = True
                        break
                except ValueError:
                    pass
            if axis_stopped:
                break

        time.sleep(0.4)
        with self.lock:
            try:
                self.ser.reset_input_buffer()
            except Exception:
                pass

        # 3. Turn off illumination LED (sv 0 + si 0 0 with explicit ready confirmation)
        self._send_and_drain("sv 0", wait_time=2.0)
        time.sleep(0.2)
        self._send_and_drain("si 0 0", wait_time=2.5)
        time.sleep(0.2)
        self._send_and_drain("si 0 0", wait_time=2.0)

    def emergency_stop_and_release(self):
        if not self.ser or not self.ser.is_open:
            return
        with self.lock:
            self.ser.write(b"\x1b\r")
            time.sleep(0.15)
            self.ser.write(b"off\r")
            time.sleep(0.2)
            self.ser.write(b"sf 0\r")
            time.sleep(0.2)
            self.ser.write(b"tr\r")
