#!/usr/bin/env bash
set -e

# Récupération du chemin absolu du répertoire du projet
APP_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
VENV_DIR="$APP_DIR/.venv"
DESKTOP_DIR="$(xdg-user-dir DESKTOP 2>/dev/null || echo "$HOME/Desktop")"
APP_MENU_DIR="$HOME/.local/share/applications"

echo "=== Installation de Dektak 6M Control & Acquisition sous Linux Mint ==="
echo "Répertoire du projet : $APP_DIR"

# 1. Dépendances système indispensables sous Linux Mint / Ubuntu
# (python3-tk et les libs système pour OpenCV/Pillow)
echo "[1/6] Installation des paquets système (Tkinter, venv, libs graphiques)..."
sudo apt-get update
sudo apt-get install -y python3-venv python3-tk libgl1 libglib2.0-0

# 2. Droits utilisateur pour le port série RS232 (/dev/ttyUSB*) et la caméra USB (/dev/video*)
echo "[2/6] Ajout de l'utilisateur aux groupes dialout et video..."
sudo usermod -a -G dialout,video "$USER"

# 3. Création d'un environnement virtuel ISOLÉ (sans --system-site-packages pour éviter les conflits NumPy/Matplotlib/serial)
echo "[3/6] Création de l'environnement virtuel isolé (.venv) et installation des libs Python..."
if [ -d "$VENV_DIR" ]; then
    echo "      Suppression de l'ancien environnement .venv..."
    rm -rf "$VENV_DIR"
fi

python3 -m venv "$VENV_DIR"
"$VENV_DIR/bin/pip" install --upgrade pip setuptools wheel
"$VENV_DIR/bin/pip" install numpy matplotlib pyserial opencv-python pillow

# 4. Vérification que toutes les bibliothèques se chargent depuis .venv sans conflit
echo "[4/6] Vérification des imports Python..."
"$VENV_DIR/bin/python" -c "
import tkinter
import numpy
import matplotlib
import serial
import serial.tools.list_ports
import cv2
from PIL import Image, ImageTk
print('  -> NumPy      :', numpy.__version__, '(', numpy.__file__, ')')
print('  -> Matplotlib :', matplotlib.__version__, '(', matplotlib.__file__, ')')
print('  -> PySerial   :', serial.__file__)
print('  -> OpenCV     :', cv2.__version__)
"

# 5. Détection du point d'entrée et génération de l'icône du lanceur
echo "[5/6] Configuration du script de lancement et génération de l'icône..."
if [ -f "$APP_DIR/main.py" ]; then
    ENTRY_SCRIPT="$APP_DIR/main.py"
elif [ -f "$APP_DIR/gui.py" ]; then
    ENTRY_SCRIPT="$APP_DIR/gui.py"
elif [ -f "$APP_DIR/gui_2.py" ]; then
    ENTRY_SCRIPT="$APP_DIR/gui_2.py"
else
    echo "Erreur : aucun fichier main.py, gui.py ou gui_2.py trouvé dans $APP_DIR"
    exit 1
fi

ICON_PATH="$APP_DIR/dektak_icon.png"
"$VENV_DIR/bin/python" -c "
from PIL import Image, ImageDraw

img = Image.new('RGBA', (64, 64), (24, 30, 42, 255))
draw = ImageDraw.Draw(img)
draw.rounded_rectangle([2, 2, 61, 61], radius=10, outline=(70, 130, 210, 255), width=2)
draw.line([(8, 44), (22, 44), (22, 24), (42, 24), (42, 44), (56, 44)], fill=(255, 255, 255, 255), width=3)
draw.line([(15, 12), (15, 52)], fill=(255, 65, 65, 255), width=2)
draw.line([(32, 12), (32, 52)], fill=(55, 220, 85, 255), width=2)
img.save('$ICON_PATH', 'PNG')
"

LAUNCH_SH="$APP_DIR/run_dektak.sh"
cat <<EOF > "$LAUNCH_SH"
#!/usr/bin/env bash
cd "$APP_DIR"
exec "$VENV_DIR/bin/python" "$ENTRY_SCRIPT" "\$@"
EOF
chmod +x "$LAUNCH_SH"

# 6. Création du raccourci sur le Bureau et dans le menu Applications
echo "[6/6] Création du raccourci sur le Bureau ($DESKTOP_DIR)..."
mkdir -p "$DESKTOP_DIR" "$APP_MENU_DIR"

DESKTOP_FILE="$DESKTOP_DIR/Dektak6M.desktop"
cat <<EOF > "$DESKTOP_FILE"
[Desktop Entry]
Version=1.0
Type=Application
Name=Dektak 6M Profiler
Comment=Surface Profiler Control & Acquisition
Exec=$LAUNCH_SH
Icon=$ICON_PATH
Path=$APP_DIR
Terminal=false
Categories=Science;Engineering;
StartupNotify=true
EOF

chmod +x "$DESKTOP_FILE"
cp "$DESKTOP_FILE" "$APP_MENU_DIR/Dektak6M.desktop"

if command -v gio >/dev/null 2>&1; then
    gio set "$DESKTOP_FILE" metadata::trusted true 2>/dev/null || true
fi

echo ""
echo "=== Installation terminée avec succès ! ==="
echo "-> Icône créée sur le bureau : $DESKTOP_FILE"
echo "-> Lancement manuel possible via : ./run_dektak.sh"
echo "-> NOTE : Si c'est la première fois que tu es ajouté au groupe 'dialout', déconnecte puis reconnecte ta session Linux Mint."
