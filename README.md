# GNSS Multi-Band (L1 / L5 / S-Band) Anti-Jamming & Anti-Spoofing SDR System

A modular **GNU Radio 3.10+**, **PyQt5**, and **SciPy/NumPy** real-time GNSS electronic protection (EP) simulator, live RF dashboard, visual GNU Radio Companion flowgraph, automated verification suite, and narrated 1080p technical masterclass video.

---

## Repository Structure (Organized by Purpose)

| Folder / File | Purpose & What Is Inside |
| :--- | :--- |
| **`config/`** | **Centralized RF & GNSS Parameters** |
| └─ `config/sim_config.py` | Sample rate (`256 kSPS`), GNSS band definitions (`L1 1575.42 MHz`, `L5 1176.45 MHz`, `S 2492.028 MHz`), FHSS hop channels, and jammer/spoofer thresholds |
| **`dsp_blocks/`** | **Core GNU Radio DSP Engines (The Defense Logic)** |
| └─ `dsp_blocks/gnss_defense_blocks.py` | Custom `gr.sync_block` modules: `SignalAndThreatSource`, `TriBandGNSSSource`, `TriBandHealthAnalyzer`, `JammingDetectorAndMitigator` (FFT + Complex IIR Notch + FHSS Trigger), `FHSSController`, `FHSSDownconverter`, `SpoofingDetector` (C/N0 + Dual-Peak PRN + Doppler), and `DemodulatorAndMetrics` |
| **`dashboard/`** | **Live Qt5 Interactive Monitoring Dashboard & Laptop Antenna Feed** |
| └─ `dashboard/anti_jam_spoof_dashboard.py` | Standalone 3-Tab GUI: Tab 1 (Active Band Spectrum, Waterfall, PRN Correlation, Constellation), Tab 2 (Simultaneous `L1 + L5 + S` Tri-Band Monitor), Tab 3 (Live Logs & Laptop Wi-Fi Antenna) |
| └─ `dashboard/laptop_antenna_and_logs.py` | Live Windows Realtek Wi-Fi 6 adapter RSSI/BSSID poller (`netsh wlan`) + real-time `logs/telemetry.csv` plotter |
| **`flowgraphs/`** | **GNU Radio Companion (`.grc`) Visual Block Diagrams** |
| └─ `flowgraphs/anti_jam_spoof.grc` | Visual GNU Radio Companion 3.10+ YAML flowgraph (open & edit blocks visually) |
| └─ `flowgraphs/anti_jam_spoof.py` | Flowgraph compiled directly from `.grc` via `grcc` |
| └─ `flowgraphs/anti_jam_spoof_epy_block_*.py` | Embedded Python Block modules wrapping `dsp_blocks` for GRC |
| **`tests/`** | **Automated Verification & Regression Suite** |
| └─ `tests/run_automated_tests.py` | Headless 5-scenario test runner verifying Clean `L1/L5/S`, CW & Wideband Jamming recovery, Spoofing rejection, Combined attack mitigation, and Tri-Band `L1 -> L5` failover |
| **`media/`** | **Educational Videos & Interactive Simulation Walkthrough** |
| └─ `media/gnss_anti_jam_anti_spoof_masterclass.mp4` | 7-minute `1920x1080` narrated masterclass combining live GNU Radio IQ/FFT/Waterfall/Correlation plots with simultaneous DSP mathematical theory |
| └─ `media/project_video_walkthrough.html` | Interactive browser-playable 6-scene simulation walkthrough |
| └─ `media/build_masterclass_video.py` | Reproducible Python script to regenerate the `1080p` `.mp4` video |
| **`logs/`** | **Telemetry Outputs** |
| └─ `logs/sample_telemetry.csv` | Sample recorded telemetry (`timestamp, snr_db, jamming_flag, spoofing_flag, active_channel, mitigation_active`) |
| **`launch.bat`** | **One-Click Windows Launcher** (activates Radioconda & launches the live Qt5 Dashboard) |

---

## Quick Start (Windows 64-bit + Radioconda)

### 1. Prerequisite: Radioconda (GNU Radio 3.10+)
If Radioconda is not installed yet:
```powershell
winget install -e --id ryanvolz.radioconda --accept-package-agreements --accept-source-agreements
```

### 2. Launch the Live 3-Tab Dashboard
Double-click **`launch.bat`**, or run in CMD:
```bat
call %USERPROFILE%\radioconda\Scripts\activate.bat
cd /d "<repo-root>"
python -m dashboard.anti_jam_spoof_dashboard
```

### 3. Run the Automated 5-Scenario Test Suite
```bat
call %USERPROFILE%\radioconda\Scripts\activate.bat
cd /d "<repo-root>"
python tests\run_automated_tests.py
```

### 4. Open or Compile the Visual GNU Radio Companion Flowgraph
```bat
call %USERPROFILE%\radioconda\Scripts\activate.bat
cd /d "<repo-root>\flowgraphs"
grcc anti_jam_spoof.grc
gnuradio-companion anti_jam_spoof.grc
```

### 5. Watch the Detailed 1080p Simulation & Theory Video
Open `media\gnss_anti_jam_anti_spoof_masterclass.mp4` in any media player, or open `media\project_video_walkthrough.html` in a browser.

---

## Verified Benchmark Summary

| Scenario | Result | Verified Metrics |
| :--- | :--- | :--- |
| 1. Clean `L1 / L5 / S-Band` | PASS | `L1: 17.7 dB` \| `L5: 22.9 dB` \| `S: 22.3 dB` (`BER = 0.000`) |
| 2. Jamming (Off vs. Mitigated) | PASS | CW Notch: `-11.8 -> +23.0 dB` \| WB FHSS: `-11.1 -> +17.3 dB` |
| 3. Active Spoofing Attack | PASS | `Conf = 1.00`, `BER: 0.931 -> 0.0000`, `68 frames rejected` |
| 4. Combined Jamming + Spoofing | PASS | `Jam = 1`, `Spoof = 1`, `SNR = +19.6 dB`, `BER = 0.0000` |
| 5. Tri-Band Failover (`L1 -> L5`) | PASS | `L1: 14.8 dB-Hz (Jam)` -> `Active: L5 (49.8 dB-Hz)` |

---

## Hardware SDR Integration Notes
- **Simulation Mode (Default)**: Uses `blocks.throttle` (`256 kSPS`) so zero RF hardware is needed.
- **Laptop Wi-Fi Antenna Mode (`Tab 3`)**: Reads live Windows WLAN RSSI/BSSID/utilization (`2.4 / 5 GHz`) from the internal Wi-Fi NIC; laptop Wi-Fi hardware cannot capture raw I/Q at GNSS frequencies (`1176 / 1575 / 2492 MHz`).
- **External SDR Hardware**: Plug in an RTL-SDR, HackRF, USRP, or PlutoSDR and select **`Live SDR Hardware (SoapySDR)`** in the dashboard's **RF Source** dropdown (bypasses `Throttle` automatically).

---

## Sharing Access (Private Repository)
To invite your teacher or friends to view this private repository on GitHub:
1. Open your repository page on GitHub → **Settings** → **Collaborators** (or **Collaborators and teams**).
2. Click **Add people**, enter their GitHub username or email address, and send the invite. Only invited users can access the code, flowgraphs, and video.
