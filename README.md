# Dektak 6M — Surface Profiler Control & Acquisition

A cross-platform Python/Tkinter graphical interface for controlling a **Veeco / Sloan Dektak 6M** stylus surface profiler over RS-232 (Galil motion controller) and acquiring, leveling, and analyzing surface step-height profiles.

---

## Features

- **Full Hardware Control over RS-232**
  - Tower positioning (`Tower ↓` to null, `Tower ↑` to Home), stylus force engagement (`mg` to DAC conversion) and release, LED illumination adjustment (`0–255`), and emergency stop (`ESC + off + sf 0 + tr`).
  - Automatic filtering of virtual Linux serial consoles (`/dev/ttyS*`) to display only physical or USB-to-serial interfaces (`/dev/ttyUSB*`, `/dev/ttyACM*`, `COM*`), plus a built-in **Virtual Dektak 6M** simulation mode for offline testing.
- **Real-Time Scan Acquisition**
  - Configurable scan length ($\mu\text{m}$), number of sample points, scan duration ($\text{s}$), stylus force ($\text{mg}$), and vertical measurement range (`6.55 µm`, `65.5 µm`, `262 µm`).
  - Live trace plotting during acquisition with automatic CSV saving into `./Data`.
- **Optical Alignment & Live Camera Overlay**
  - Integrated USB microscope camera feed (`OpenCV`) overlaid on the plot canvas, with a dedicated **Aim View** optical reticle for sample positioning.
- **Interactive Cursor Analysis & Step-Height Measurement**
  - Draggable **R** (Reference, red) and **M** (Measurement, green) cursors with adjustable horizontal averaging zones (`◄ Zone` and `Zone ►`).
  - Two-point/zone baseline leveling (`Level (R-M)`) and instant reset (`Reset Level`), with dynamic switching between **$\text{nm}$** and **$\text{\AA}$**.
- **Project & Batch Data Management**
  - Save and reload complete multi-profile sessions as `.dkp` (JSON) project files in `./Projects`, preserving cursor positions, averaging spans, leveling states, and stored $\vert{}\Delta Z\vert{}$ step heights.
  - Batch export of profile names and measured step heights ($\vert{}\Delta Z\vert{}$) to a semicolon-delimited CSV summary table in `./Results`.

---

## Requirements

- **Python** 3.9 or higher
- **Operating System:** Linux (Ubuntu / Linux Mint), Windows, or macOS
- **Python Packages:**
  - `numpy`
  - `matplotlib`
  - `pyserial`
  - `opencv-python` *(optional, required only for USB camera overlay)*
  - `tkinter` *(included with standard Python on Windows/macOS; on Debian/Ubuntu/Mint, install via `sudo apt install python3-tk`)*

---

## Installation

1. Clone the repository:
   ```bash
   git clone [https://github.com/YOUR_USERNAME/YOUR_REPO_NAME.git](https://github.com/YOUR_USERNAME/YOUR_REPO_NAME.git)
   cd YOUR_REPO_NAME