# BSIDE I84020 Desktop Control & OBS Overlay

A standalone desktop control panel and live telemetry overlay for the **BSIDE I84020** (and compatible eTOMMENS I8-series) programmable bench power supply over USB/RS-485 Modbus RTU.

Built with Python, [NiceGUI](https://nicegui.io/), `pymodbus`, and `pywebview`—packaged as a clean, frameless Windows desktop app with a built-in browser source endpoint for OBS Studio.

---

## Screenshots

### Main Control Panel
![Main Control Panel](screenshots/screenshot-1.png)

### OBS Streaming Overlay
![OBS Streaming Overlay](screenshots/screenshot-2.png)

---

## Features

- **Live Telemetry Readout:** Real-time Voltage (`V`), Current (`A`), Calculated Power (`W`), and `LIVE OUTPUT` / `STANDBY` status indicator.
- **Setpoint & Protection Controls:** Adjust `SET VOLTAGE`, `SET CURRENT`, `OVP LIMIT`, and `OCP LIMIT` directly with live read-back confirmation badges (`✓ LIVE`).
- **One-Click Output Toggle:** Enable or disable PSU output directly from the header bar.
- **Built-In OBS Browser Source (`/obs`):**
  - Toggle the OBS overlay endpoint on/off from the top bar.
  - Supports both a solid black OLED style (`http://localhost:8080/obs`) and a transparent floating overlay (`http://localhost:8080/obs?bg=transparent`).
  - Suggested OBS Browser Source dimensions: **`380 × 270`**.
- **Frameless Native Desktop App:** Borderless dark-mode window with a draggable title bar, custom icon, and a toggleable console log window (`>_`) when running as a windowless `.exe`.

---

## Running from Source

1. **Install dependencies:**
   ```bash
   pip install nicegui pymodbus pyserial pywebview
   ```

2. **Launch the app:**
   ```bash
   python bside_ui.py
   ```
   *(Or use `pythonw bside_ui.py` on Windows to launch without a console window.)*

---

## Building a Standalone Windows `.exe`

Install PyInstaller:
```bash
pip install pyinstaller
```

Build the single-file executable with no startup console and the custom icon:
```powershell
python -m PyInstaller --noconfirm --onefile --noconsole --name "BSide I84020 Control" --icon "BSide I84020 Icon.ico" --add-data "BSide I84020 Icon.ico;." --collect-all nicegui --collect-all pymodbus --collect-all webview --hidden-import serial.tools.list_ports bside_ui.py
```

The compiled executable will be generated inside `dist\BSide I84020 Control.exe`.

---

## Modbus Register Map (BSIDE I8 / eTOMMENS)

| Register | Access | Description | Scale |
| :--- | :--- | :--- | :--- |
| `0x0001` | R/W | Output State (`0` = OFF, `1` = ON) | `1` |
| `0x0010` | R | Actual Output Voltage | `×100` (2 decimals) |
| `0x0011` | R | Actual Output Current | `×100` (`×1000` on 3-decimal models) |
| `0x0020` | R/W | Over-Voltage Protection (OVP) | `×100` |
| `0x0021` | R/W | Over-Current Protection (OCP) | `×100` (`×1000` on 3-decimal models) |
| `0x0030` | R/W | Target Voltage Setpoint | `×100` |
| `0x0031` | R/W | Target Current Setpoint | `×100` (`×1000` on 3-decimal models) |

---

## Author

Created by **[CodingCarson](https://github.com/TheCodingCarson)**