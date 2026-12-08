"""
Live Laptop Antenna RF Telemetry (Windows WLAN / Realtek Wi-Fi Adapter) and
Live CSV Telemetry Log Reader + PyQt5 Strip-Chart Visualization Widgets.
"""

from collections import deque
import csv
from datetime import datetime
import os
import re
import subprocess
import sys
import threading
import time
from typing import Deque, Dict, List, Optional, Tuple

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from PyQt5 import QtCore, QtGui, QtWidgets

from config import sim_config as config


_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)


def wifi_channel_to_mhz(channel: int, band_hint: str = "") -> float:
    """Convert an 802.11 channel number + band hint into center frequency in MHz."""
    if channel <= 0:
        return 0.0
    if "2.4" in band_hint or (1 <= channel <= 14 and "5" not in band_hint and "6" not in band_hint):
        return 2484.0 if channel == 14 else 2407.0 + 5.0 * channel
    if "6" in band_hint:
        return 5950.0 + 5.0 * channel
    return 5000.0 + 5.0 * channel


def poll_wifi_interface() -> Dict[str, object]:
    """Query live connected Wi-Fi adapter RF telemetry via Windows `netsh wlan show interfaces`."""
    result: Dict[str, object] = {
        "connected": False,
        "adapter": "Not Detected",
        "ssid": "--",
        "bssid": "--",
        "band": "--",
        "channel": 0,
        "freq_mhz": 0.0,
        "radio_type": "--",
        "rx_mbps": 0.0,
        "tx_mbps": 0.0,
        "signal_pct": 0,
        "rssi_dbm": -100.0,
        "snr_db": 0.0,
        "timestamp": time.strftime("%H:%M:%S"),
    }
    try:
        proc = subprocess.run(
            ["netsh", "wlan", "show", "interfaces"],
            capture_output=True,
            text=True,
            timeout=3,
            creationflags=_NO_WINDOW,
        )
        if proc.returncode != 0:
            return result
        kv: Dict[str, str] = {}
        for raw_line in proc.stdout.splitlines():
            if ":" not in raw_line:
                continue
            k, _, v = raw_line.partition(":")
            k_clean = k.strip().lower()
            v_clean = v.strip()
            if k_clean:
                kv[k_clean] = v_clean

        state = kv.get("state", "").lower()
        result["adapter"] = kv.get("description", kv.get("name", "Wi-Fi"))
        result["connected"] = state == "connected"
        result["ssid"] = kv.get("ssid", "--")
        result["bssid"] = kv.get("ap bssid", kv.get("bssid", "--"))
        result["band"] = kv.get("band", "--")
        result["radio_type"] = kv.get("radio type", "--")

        try:
            ch = int(re.sub(r"[^\d]", "", kv.get("channel", "0")) or "0")
        except ValueError:
            ch = 0
        result["channel"] = ch
        result["freq_mhz"] = wifi_channel_to_mhz(ch, str(result["band"]))

        try:
            sig = int(re.sub(r"[^\d]", "", kv.get("signal", "0")) or "0")
        except ValueError:
            sig = 0
        result["signal_pct"] = sig

        if "rssi" in kv:
            try:
                rssi = float(kv["rssi"].split()[0])
            except Exception:
                rssi = (sig / 2.0) - 100.0
        else:
            rssi = (sig / 2.0) - 100.0 if sig > 0 else -100.0
        result["rssi_dbm"] = rssi
        # Standard 20 MHz 802.11 thermal/background noise floor ~ -95 dBm
        result["snr_db"] = max(0.0, rssi - (-95.0)) if result["connected"] else 0.0

        for key_src, key_dst in (("receive rate (mbps)", "rx_mbps"), ("transmit rate (mbps)", "tx_mbps")):
            if key_src in kv:
                try:
                    result[key_dst] = float(kv[key_src].split()[0])
                except Exception:
                    pass
    except Exception:
        pass
    return result


def poll_wifi_networks() -> List[Dict[str, object]]:
    """Query visible nearby RF BSSIDs/APs via `netsh wlan show networks mode=bssid`."""
    networks: List[Dict[str, object]] = []
    try:
        proc = subprocess.run(
            ["netsh", "wlan", "show", "networks", "mode=bssid"],
            capture_output=True,
            text=True,
            timeout=4,
            creationflags=_NO_WINDOW,
        )
        if proc.returncode != 0:
            return networks

        cur_ssid = ""
        cur_ap: Optional[Dict[str, object]] = None
        for raw_line in proc.stdout.splitlines():
            line = raw_line.strip()
            if not line:
                continue
            m_ssid = re.match(r"^SSID\s+\d+\s*:\s*(.*)$", line, re.IGNORECASE)
            if m_ssid:
                cur_ssid = m_ssid.group(1).strip() or "<Hidden>"
                continue
            m_bssid = re.match(r"^BSSID\s+\d+\s*:\s*(.*)$", line, re.IGNORECASE)
            if m_bssid:
                if cur_ap is not None:
                    networks.append(cur_ap)
                cur_ap = {
                    "ssid": cur_ssid,
                    "bssid": m_bssid.group(1).strip(),
                    "signal_pct": 0,
                    "rssi_dbm": -100.0,
                    "band": "--",
                    "channel": 0,
                    "freq_mhz": 0.0,
                    "radio_type": "--",
                    "utilization_pct": None,
                }
                continue
            if cur_ap is None or ":" not in line:
                continue
            k, _, v = line.partition(":")
            kl = k.strip().lower()
            vc = v.strip()
            if kl == "signal":
                sig = int(re.sub(r"[^\d]", "", vc) or "0")
                cur_ap["signal_pct"] = sig
                cur_ap["rssi_dbm"] = (sig / 2.0) - 100.0
            elif kl == "band":
                cur_ap["band"] = vc
            elif kl == "channel":
                ch = int(re.sub(r"[^\d]", "", vc) or "0")
                cur_ap["channel"] = ch
                cur_ap["freq_mhz"] = wifi_channel_to_mhz(ch, str(cur_ap["band"]))
            elif kl == "radio type":
                cur_ap["radio_type"] = vc
            elif kl == "channel utilization":
                m_u = re.search(r"\((\d+)\s*%\)", vc)
                if m_u:
                    cur_ap["utilization_pct"] = int(m_u.group(1))
        if cur_ap is not None:
            networks.append(cur_ap)
    except Exception:
        pass
    return networks


class LaptopAntennaPoller:
    """Background poller tracking real-time laptop Wi-Fi antenna RF metrics & anomalies."""

    def __init__(self, poll_interval_sec: float = 0.8) -> None:
        self.poll_interval_sec = poll_interval_sec
        self._lock = threading.Lock()
        self._stop_evt = threading.Event()
        self._thread: Optional[threading.Thread] = None

        self._iface: Dict[str, object] = poll_wifi_interface()
        self._networks: List[Dict[str, object]] = poll_wifi_networks()
        self._history: Deque[Tuple[str, float, float, int]] = deque(maxlen=180)

        self._baseline_rssi: Optional[float] = (
            float(self._iface["rssi_dbm"]) if self._iface["connected"] else None
        )
        self._expected_bssid: str = str(self._iface["bssid"])
        self._anomaly_msg: str = "NOMINAL"
        self._spoof_suspect: bool = False
        self._interference_suspect: bool = False
        self._last_net_scan = time.monotonic()

        if self._iface["connected"]:
            self._history.append(
                (
                    str(self._iface["timestamp"]),
                    float(self._iface["rssi_dbm"]),
                    float(self._iface["snr_db"]),
                    int(self._iface["signal_pct"]),
                )
            )

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop_evt.clear()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop_evt.set()
        if self._thread is not None:
            self._thread.join(timeout=1.5)

    def _run(self) -> None:
        while not self._stop_evt.is_set():
            iface = poll_wifi_interface()
            now = time.monotonic()
            nets: Optional[List[Dict[str, object]]] = None
            if (now - self._last_net_scan) >= 3.0:
                nets = poll_wifi_networks()
                self._last_net_scan = now

            with self._lock:
                self._iface = iface
                if nets is not None:
                    self._networks = nets

                if iface["connected"]:
                    rssi = float(iface["rssi_dbm"])
                    snr = float(iface["snr_db"])
                    sig = int(iface["signal_pct"])
                    self._history.append((str(iface["timestamp"]), rssi, snr, sig))

                    if self._baseline_rssi is None:
                        self._baseline_rssi = rssi
                    if self._expected_bssid in ("", "--"):
                        self._expected_bssid = str(iface["bssid"])

                    # Detect sudden power jump / BSSID change (evil-twin) / severe attenuation
                    jump = rssi - self._baseline_rssi
                    bssid_changed = (
                        str(iface["bssid"]) != self._expected_bssid
                        and self._expected_bssid not in ("", "--")
                    )
                    evil_twin_dup = sum(
                        1 for ap in self._networks
                        if ap["ssid"] == iface["ssid"]
                        and ap["bssid"] != iface["bssid"]
                        and int(ap["signal_pct"]) > sig + 10
                    ) > 0

                    util = None
                    for ap in self._networks:
                        if ap["bssid"] == iface["bssid"]:
                            util = ap.get("utilization_pct")
                            break

                    self._spoof_suspect = bssid_changed or evil_twin_dup or (jump >= 9.0)
                    self._interference_suspect = (snr < 15.0) or (util is not None and int(util) >= 65)

                    if self._spoof_suspect:
                        self._anomaly_msg = (
                            "BSSID CHANGE / EVIL-TWIN RISK"
                            if (bssid_changed or evil_twin_dup)
                            else f"RSSI SPIKE ({jump:+.1f} dB)"
                        )
                    elif self._interference_suspect:
                        self._anomaly_msg = (
                            f"HIGH CHANNEL LOAD ({util}%)" if util is not None and int(util) >= 65 else "LOW RF MARGIN"
                        )
                    else:
                        self._anomaly_msg = "NOMINAL"
                        self._baseline_rssi = 0.90 * self._baseline_rssi + 0.10 * rssi
                else:
                    self._anomaly_msg = "DISCONNECTED"
                    self._spoof_suspect = False
                    self._interference_suspect = False

            self._stop_evt.wait(self.poll_interval_sec)

    def snapshot(self) -> Dict[str, object]:
        with self._lock:
            return {
                "iface": dict(self._iface),
                "networks": [dict(ap) for ap in self._networks],
                "history": list(self._history),
                "anomaly_msg": self._anomaly_msg,
                "spoof_suspect": self._spoof_suspect,
                "interference_suspect": self._interference_suspect,
            }


def load_telemetry_csv(csv_path: str, max_rows: int = 300) -> Dict[str, object]:
    """Read and summarize rows from logs/telemetry.csv."""
    rows: List[Dict[str, object]] = []
    if not csv_path or not os.path.isfile(csv_path):
        return {
            "rows": [],
            "count": 0,
            "avg_snr": 0.0,
            "min_snr": 0.0,
            "max_snr": 0.0,
            "jam_count": 0,
            "spoof_count": 0,
            "mit_count": 0,
        }

    try:
        with open(csv_path, mode="r", encoding="utf-8", errors="replace") as fh:
            reader = csv.DictReader(fh)
            all_rows = list(reader)
    except Exception:
        all_rows = []

    jam_cnt = 0
    spoof_cnt = 0
    mit_cnt = 0
    snrs: List[float] = []

    for r in all_rows:
        try:
            snr = float(r.get("snr_db", 0.0))
            jf = int(float(r.get("jamming_flag", 0)))
            sf = int(float(r.get("spoofing_flag", 0)))
            mf = int(float(r.get("mitigation_active", 0)))
        except Exception:
            continue
        snrs.append(snr)
        jam_cnt += 1 if jf else 0
        spoof_cnt += 1 if sf else 0
        mit_cnt += 1 if mf else 0
        rows.append(
            {
                "timestamp": str(r.get("timestamp", "")),
                "snr_db": snr,
                "jamming_flag": jf,
                "spoofing_flag": sf,
                "active_channel": str(r.get("active_channel", "")),
                "mitigation_active": mf,
            }
        )

    tail = rows[-max_rows:]
    return {
        "rows": tail,
        "count": len(rows),
        "avg_snr": (sum(snrs) / len(snrs)) if snrs else 0.0,
        "min_snr": min(snrs) if snrs else 0.0,
        "max_snr": max(snrs) if snrs else 0.0,
        "jam_count": jam_cnt,
        "spoof_count": spoof_cnt,
        "mit_count": mit_cnt,
    }


# =============================================================================
# Lightweight Native PyQt5 Strip-Chart & Log/Antenna Panels
# =============================================================================
class LiveStripChartWidget(QtWidgets.QWidget):
    """Smooth native PyQt5 time-series strip chart with threat background highlights."""

    def __init__(
        self,
        title: str,
        y_label: str,
        y_min: float,
        y_max: float,
        line_color: str = "#22d3ee",
    ) -> None:
        super().__init__()
        self.title = title
        self.y_label = y_label
        self.y_min = y_min
        self.y_max = y_max
        self.line_color = QtGui.QColor(line_color)
        self._values: List[float] = []
        self._flags_a: List[int] = []  # e.g. jamming / interference
        self._flags_b: List[int] = []  # e.g. spoofing
        self._x_labels: Tuple[str, str] = ("", "")
        self.setMinimumHeight(185)

    def set_series(
        self,
        values: List[float],
        flags_a: Optional[List[int]] = None,
        flags_b: Optional[List[int]] = None,
        x_labels: Tuple[str, str] = ("", ""),
    ) -> None:
        self._values = list(values)
        self._flags_a = list(flags_a) if flags_a is not None else [0] * len(values)
        self._flags_b = list(flags_b) if flags_b is not None else [0] * len(values)
        self._x_labels = x_labels
        self.update()

    def paintEvent(self, _event) -> None:
        p = QtGui.QPainter(self)
        p.setRenderHint(QtGui.QPainter.Antialiasing)
        w = self.width()
        h = self.height()

        p.fillRect(0, 0, w, h, QtGui.QColor("#0d1117"))
        p.setPen(QtGui.QPen(QtGui.QColor("#30363d"), 1))
        p.drawRect(0, 0, w - 1, h - 1)

        pad_l, pad_r, pad_t, pad_b = 52, 14, 26, 22
        pw = max(20, w - pad_l - pad_r)
        ph = max(20, h - pad_t - pad_b)

        # Title
        p.setPen(QtGui.QColor("#90cdf4"))
        p.setFont(QtGui.QFont("Segoe UI", 9, QtGui.QFont.Bold))
        p.drawText(pad_l, 18, self.title)

        # Grid lines
        p.setFont(QtGui.QFont("Consolas", 8))
        for step in range(5):
            frac = step / 4.0
            y = int(pad_t + frac * ph)
            val = self.y_max - frac * (self.y_max - self.y_min)
            p.setPen(QtGui.QPen(QtGui.QColor("#1f2937"), 1, QtCore.Qt.DashLine))
            p.drawLine(pad_l, y, pad_l + pw, y)
            p.setPen(QtGui.QColor("#8b949e"))
            p.drawText(4, y + 4, f"{val:5.1f}")

        n = len(self._values)
        if n < 2:
            p.setPen(QtGui.QColor("#8b949e"))
            p.drawText(pad_l + 20, pad_t + ph // 2, "Waiting for live samples...")
            return

        # Threat background shading
        dx = pw / max(1, n - 1)
        for i in range(n):
            x0 = int(pad_l + i * dx)
            bw = max(2, int(dx) + 1)
            if i < len(self._flags_b) and self._flags_b[i]:
                p.fillRect(x0, pad_t, bw, ph, QtGui.QColor(220, 38, 38, 55))
            elif i < len(self._flags_a) and self._flags_a[i]:
                p.fillRect(x0, pad_t, bw, ph, QtGui.QColor(217, 119, 6, 55))

        # Plot line
        span = max(1e-6, self.y_max - self.y_min)
        path = QtGui.QPainterPath()
        for i, v in enumerate(self._values):
            x = pad_l + i * dx
            clamped = max(self.y_min, min(self.y_max, v))
            y = pad_t + (1.0 - (clamped - self.y_min) / span) * ph
            if i == 0:
                path.moveTo(x, y)
            else:
                path.lineTo(x, y)

        p.setPen(QtGui.QPen(self.line_color, 2))
        p.drawPath(path)

        # Latest value badge + X axis start/end timestamps
        last_v = self._values[-1]
        p.setPen(self.line_color)
        p.setFont(QtGui.QFont("Consolas", 9, QtGui.QFont.Bold))
        p.drawText(w - 110, 18, f"{last_v:+.1f} {self.y_label}")

        p.setPen(QtGui.QColor("#8b949e"))
        p.setFont(QtGui.QFont("Consolas", 8))
        p.drawText(pad_l, h - 5, self._x_labels[0])
        p.drawText(w - 90, h - 5, self._x_labels[1])


class LiveLogsAndAntennaTab(QtWidgets.QWidget):
    """Tab 3 combining live logs/telemetry.csv playback and live laptop Wi-Fi antenna telemetry."""

    def __init__(self, default_csv_path: str, poller: LaptopAntennaPoller) -> None:
        super().__init__()
        self.csv_path = default_csv_path
        self.poller = poller
        self._live_tail = True
        self._build_ui()

    def _build_ui(self) -> None:
        layout = QtWidgets.QVBoxLayout(self)
        layout.setContentsMargins(6, 6, 6, 6)
        layout.setSpacing(8)

        # --- Top Section: Live Laptop Wi-Fi Antenna Telemetry ---
        ant_box = QtWidgets.QGroupBox("Laptop Internal Antenna Live RF Feed (Windows WLAN Adapter)")
        ant_layout = QtWidgets.QVBoxLayout(ant_box)

        info_row = QtWidgets.QHBoxLayout()
        self.lbl_ant_adapter = QtWidgets.QLabel("Adapter: scanning...")
        self.lbl_ant_link = QtWidgets.QLabel("Link: --")
        self.lbl_ant_status = QtWidgets.QLabel("RF STATUS: NOMINAL")
        self.lbl_ant_status.setAlignment(QtCore.Qt.AlignCenter)
        self.lbl_ant_status.setFixedWidth(210)
        self.lbl_ant_status.setStyleSheet(
            "background-color: #166534; color: #ffffff; font-weight: bold; border-radius: 4px; padding: 3px;"
        )
        for lbl in (self.lbl_ant_adapter, self.lbl_ant_link):
            lbl.setStyleSheet("font-family: Consolas, monospace; font-size: 11px;")
        info_row.addWidget(self.lbl_ant_adapter, stretch=1)
        info_row.addWidget(self.lbl_ant_link, stretch=1)
        info_row.addWidget(self.lbl_ant_status)
        ant_layout.addLayout(info_row)

        ant_split = QtWidgets.QHBoxLayout()
        self.chart_ant = LiveStripChartWidget(
            "Live Laptop Antenna RSSI (dBm) — Real Physical Signal Variations",
            "dBm",
            -95.0,
            -25.0,
            line_color="#34d399",
        )
        ant_split.addWidget(self.chart_ant, stretch=3)

        self.tbl_nets = QtWidgets.QTableWidget(0, 6)
        self.tbl_nets.setHorizontalHeaderLabels(["SSID", "BSSID", "Band", "Ch (MHz)", "Signal", "Util"])
        self.tbl_nets.horizontalHeader().setStretchLastSection(True)
        self.tbl_nets.setEditTriggers(QtWidgets.QAbstractItemView.NoEditTriggers)
        self.tbl_nets.setMaximumHeight(190)
        self.tbl_nets.setStyleSheet(
            "QTableWidget { background-color: #0d1117; gridline-color: #21262d; font-family: Consolas; font-size: 10px; }"
            "QHeaderView::section { background-color: #1f2937; color: #90cdf4; border: 1px solid #30363d; padding: 3px; }"
        )
        ant_split.addWidget(self.tbl_nets, stretch=2)
        ant_layout.addLayout(ant_split)
        layout.addWidget(ant_box)

        # --- Bottom Section: Live Telemetry CSV Log Plotter ---
        csv_box = QtWidgets.QGroupBox("Live Telemetry Log Monitor & Replay (logs/telemetry.csv)")
        csv_layout = QtWidgets.QVBoxLayout(csv_box)

        ctrl_row = QtWidgets.QHBoxLayout()
        self.lbl_csv_stats = QtWidgets.QLabel("Log: --")
        self.lbl_csv_stats.setStyleSheet("font-family: Consolas, monospace; font-size: 11px;")
        self.chk_tail = QtWidgets.QCheckBox("Live Tail CSV")
        self.chk_tail.setChecked(True)
        self.chk_tail.toggled.connect(self._on_tail_toggled)
        self.btn_load_csv = QtWidgets.QPushButton("Open CSV Log...")
        self.btn_load_csv.clicked.connect(self._on_open_csv)
        ctrl_row.addWidget(self.lbl_csv_stats, stretch=1)
        ctrl_row.addWidget(self.chk_tail)
        ctrl_row.addWidget(self.btn_load_csv)
        csv_layout.addLayout(ctrl_row)

        csv_split = QtWidgets.QHBoxLayout()
        self.chart_csv = LiveStripChartWidget(
            "Logged Mitigated SNR (dB) [Amber = Jamming | Red = Spoofing]",
            "dB",
            -20.0,
            30.0,
            line_color="#22d3ee",
        )
        csv_split.addWidget(self.chart_csv, stretch=3)

        self.tbl_csv = QtWidgets.QTableWidget(0, 5)
        self.tbl_csv.setHorizontalHeaderLabels(["Time", "SNR(dB)", "Jam", "Spoof", "Channel / Band"])
        self.tbl_csv.horizontalHeader().setStretchLastSection(True)
        self.tbl_csv.setEditTriggers(QtWidgets.QAbstractItemView.NoEditTriggers)
        self.tbl_csv.setMaximumHeight(200)
        self.tbl_csv.setStyleSheet(
            "QTableWidget { background-color: #0d1117; gridline-color: #21262d; font-family: Consolas; font-size: 10px; }"
            "QHeaderView::section { background-color: #1f2937; color: #90cdf4; border: 1px solid #30363d; padding: 3px; }"
        )
        csv_split.addWidget(self.tbl_csv, stretch=2)
        csv_layout.addLayout(csv_split)
        layout.addWidget(csv_box, stretch=1)

    def _on_tail_toggled(self, checked: bool) -> None:
        self._live_tail = checked

    def _on_open_csv(self) -> None:
        path, _ = QtWidgets.QFileDialog.getOpenFileName(
            self,
            "Open Telemetry CSV Log",
            os.path.dirname(self.csv_path),
            "CSV Files (*.csv);;All Files (*)",
        )
        if path:
            self.csv_path = path
            self.refresh(force_csv=True)

    def refresh(self, force_csv: bool = False) -> None:
        # 1. Refresh Laptop Antenna Feed
        ant = self.poller.snapshot()
        iface = ant["iface"]
        hist = ant["history"]
        nets = ant["networks"]

        self.lbl_ant_adapter.setText(
            f"Adapter: {iface['adapter']} | SSID: {iface['ssid']} | BSSID: {iface['bssid']}"
        )
        self.lbl_ant_link.setText(
            f"Band: {iface['band']} Ch{iface['channel']} ({iface['freq_mhz']:.0f} MHz) | "
            f"RSSI: {iface['rssi_dbm']:.0f} dBm ({iface['signal_pct']}%) | Est SNR: {iface['snr_db']:.1f} dB"
        )
        if ant["spoof_suspect"]:
            bg = "#c53030"
        elif ant["interference_suspect"]:
            bg = "#d97706"
        elif iface["connected"]:
            bg = "#166534"
        else:
            bg = "#374151"
        self.lbl_ant_status.setText(f"RF: {ant['anomaly_msg']}")
        self.lbl_ant_status.setStyleSheet(
            f"background-color: {bg}; color: #ffffff; font-weight: bold; border-radius: 4px; padding: 3px;"
        )

        if hist:
            vals = [h[1] for h in hist]
            fa = [1 if ant["interference_suspect"] else 0] * len(vals)
            fb = [1 if ant["spoof_suspect"] else 0] * len(vals)
            self.chart_ant.set_series(vals, fa, fb, (hist[0][0], hist[-1][0]))

        self.tbl_nets.setRowCount(len(nets))
        for r_i, ap in enumerate(nets):
            util_s = f"{ap['utilization_pct']}%" if ap.get("utilization_pct") is not None else "--"
            cols = [
                str(ap["ssid"]),
                str(ap["bssid"]),
                str(ap["band"]),
                f"{ap['channel']} ({ap['freq_mhz']:.0f})",
                f"{ap['signal_pct']}% ({ap['rssi_dbm']:.0f})",
                util_s,
            ]
            for c_i, txt in enumerate(cols):
                self.tbl_nets.setItem(r_i, c_i, QtWidgets.QTableWidgetItem(txt))

        # 2. Refresh CSV Log Monitor
        if not self._live_tail and not force_csv:
            return
        parsed = load_telemetry_csv(self.csv_path, max_rows=220)
        rows = parsed["rows"]
        self.lbl_csv_stats.setText(
            f"File: {os.path.basename(self.csv_path)} | Rows: {parsed['count']} | "
            f"Avg SNR: {parsed['avg_snr']:.1f} dB (Min {parsed['min_snr']:.1f} / Max {parsed['max_snr']:.1f}) | "
            f"Jam Rows: {parsed['jam_count']} | Spoof Rows: {parsed['spoof_count']}"
        )
        if rows:
            vals = [float(r["snr_db"]) for r in rows]
            fa = [int(r["jamming_flag"]) for r in rows]
            fb = [int(r["spoofing_flag"]) for r in rows]
            t0 = str(rows[0]["timestamp"]).split("T")[-1][:8]
            t1 = str(rows[-1]["timestamp"]).split("T")[-1][:8]
            self.chart_csv.set_series(vals, fa, fb, (t0, t1))

            recent = list(reversed(rows[-20:]))
            self.tbl_csv.setRowCount(len(recent))
            for r_i, row in enumerate(recent):
                t_short = str(row["timestamp"]).split("T")[-1][:12]
                cols = [
                    t_short,
                    f"{row['snr_db']:.2f}",
                    str(row["jamming_flag"]),
                    str(row["spoofing_flag"]),
                    str(row["active_channel"]),
                ]
                for c_i, txt in enumerate(cols):
                    self.tbl_csv.setItem(r_i, c_i, QtWidgets.QTableWidgetItem(txt))
