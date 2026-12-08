"""
Live GNU Radio 3.10+ Qt5 GUI Simulation & Real-Time GNSS (L1 / L5 / S-Band) Dashboard.

Features:
  - Switchable GNSS Bands: L1 (1575.42 MHz BPSK), L5 (1176.45 MHz QPSK),
    S-Band (2492.028 MHz NavIC BOC) with live RF MHz axis updates & Auto Band Failover.
  - Simultaneous Tri-Band Monitor Tab: Live L1 + L5 + S Frequency & Waterfall Sinks
    alongside per-band C/N0 (dB-Hz) health cards.
  - Real-Time Source Selector: Simulated GNSS RF (with Throttle), Live SDR Hardware
    via SoapySDR (RTL-SDR / HackRF / USRP / PlutoSDR), or Recorded IQ File (.cf32/.raw).
  - Live Jammer & Spoofer Simulator + Adaptive Notch / FHSS Evasion / Anti-Spoofing.
  - Real-time CSV telemetry logging to logs/telemetry.csv.
"""

import csv
from datetime import datetime
import os
import signal
import sys
import threading
from typing import Dict, Optional, Tuple

from PyQt5 import QtCore, QtWidgets
try:
    from PyQt5 import sip
except ImportError:
    import sip

from gnuradio import blocks, fft, gr, qtgui

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from config import sim_config as config
from dsp_blocks.gnss_defense_blocks import (
    DemodulatorAndMetrics,
    FHSSController,
    FHSSDownconverter,
    JammingDetectorAndMitigator,
    SignalAndThreatSource,
    SpoofingDetector,
    TelemetrySnapshot,
    TriBandGNSSSource,
    TriBandHealthAnalyzer,
    create_soapy_source,
    probe_sdr_devices,
)
from dashboard.laptop_antenna_and_logs import LaptopAntennaPoller, LiveLogsAndAntennaTab


def _wrap_qwidget(gr_qt_sink) -> QtWidgets.QWidget:
    """Safely wrap a GNU Radio qtgui sink QWidget across PyQt5/sip versions."""
    ptr = gr_qt_sink.qwidget()
    if isinstance(ptr, QtWidgets.QWidget):
        return ptr
    return sip.wrapinstance(int(ptr), QtWidgets.QWidget)


class AntiJamSpoofFlowgraph(gr.top_block):
    """
    Dual-pipeline GNU Radio top_block:
      1. Active-Band RF & Electronic Protection Pipeline (Sim / Live SDR / IQ File)
      2. Simultaneous Tri-Band (L1 + L5 + S) Monitor Pipeline
    """

    def __init__(
        self,
        threat_config: config.ThreatConfig,
        threat_lock: threading.Lock,
        fhss_controller: FHSSController,
        telemetry: TelemetrySnapshot,
        antenna_poller: Optional[LaptopAntennaPoller] = None,
    ) -> None:
        super().__init__("GNSS L1/L5/S Anti-Jamming & Anti-Spoofing Dashboard")

        self.threat_config = threat_config
        self.threat_lock = threat_lock
        self.fhss_controller = fhss_controller
        self.telemetry = telemetry
        self.fs = config.SAMPLE_RATE

        fc_l1 = float(config.GNSS_BANDS["L1"]["center_freq_hz"])

        # --- Active Pipeline Source & Defense Chain ---
        self.sim_src = SignalAndThreatSource(
            threat_config=threat_config,
            threat_lock=threat_lock,
            fhss_controller=fhss_controller,
            sample_rate=self.fs,
            antenna_poller=antenna_poller,
        )
        self.throttle = blocks.throttle(gr.sizeof_gr_complex * 1, self.fs, True)
        self.hw_or_file_src = None
        self._active_uses_throttle = True

        self.anti_jam = JammingDetectorAndMitigator(
            threat_config=threat_config,
            threat_lock=threat_lock,
            fhss_controller=fhss_controller,
            telemetry=telemetry,
            sample_rate=self.fs,
        )
        self.downconv = FHSSDownconverter(
            fhss_controller=fhss_controller,
            sample_rate=self.fs,
        )
        self.anti_spoof = SpoofingDetector(
            threat_config=threat_config,
            threat_lock=threat_lock,
            telemetry=telemetry,
            sample_rate=self.fs,
        )
        self.demod = DemodulatorAndMetrics(
            telemetry=telemetry,
            sample_rate=self.fs,
        )
        self.null_conf = blocks.null_sink(gr.sizeof_float * 1)

        # Active Band Qt Sinks (RF center frequency updates dynamically per band!)
        self.freq_sink = qtgui.freq_sink_c(
            1024, fft.window.WIN_HANN, fc_l1, self.fs,
            "Active Band RF Spectrum: Raw Attacked vs. Mitigated", 2, None,
        )
        self.freq_sink.set_update_time(0.08)
        self.freq_sink.set_y_axis(-80, 20)
        self.freq_sink.enable_autoscale(False)
        self.freq_sink.enable_grid(True)
        self.freq_sink.set_line_label(0, "Raw Attacked Spectrum")
        self.freq_sink.set_line_label(1, "Mitigated Clean Spectrum")
        self.freq_sink.set_line_color(0, "red")
        self.freq_sink.set_line_color(1, "cyan")
        self.freq_sink.set_line_width(0, 1)
        self.freq_sink.set_line_width(1, 2)

        self.waterfall_sink = qtgui.waterfall_sink_c(
            1024, fft.window.WIN_HANN, fc_l1, self.fs,
            "Active Band Waterfall (FHSS Hopping & Jammer Excision)", 1, None,
        )
        self.waterfall_sink.set_update_time(0.08)
        self.waterfall_sink.enable_grid(False)
        self.waterfall_sink.set_intensity_range(-75, 10)

        self.corr_sink = qtgui.time_sink_f(
            config.CHUNK_SIZE, self.fs,
            "PRN Cross-Correlation (Single Peak = Clean | Dual Peak = Spoof)", 1, None,
        )
        self.corr_sink.set_update_time(0.10)
        self.corr_sink.set_y_axis(-0.05, 1.15)
        self.corr_sink.enable_autoscale(False)
        self.corr_sink.enable_grid(True)
        self.corr_sink.set_line_label(0, "Normalized PRN |R(tau)|")
        self.corr_sink.set_line_color(0, "yellow")
        self.corr_sink.set_line_width(0, 2)

        self.const_sink = qtgui.const_sink_c(
            512, "Recovered GNSS Constellation (BPSK / QPSK)", 1, None,
        )
        self.const_sink.set_update_time(0.10)
        self.const_sink.set_y_axis(-2.0, 2.0)
        self.const_sink.set_x_axis(-2.0, 2.0)
        self.const_sink.enable_grid(True)
        self.const_sink.set_line_label(0, "Demodulated Symbols")
        self.const_sink.set_line_color(0, "green")

        # --- Simultaneous Tri-Band Monitor Pipeline (L1 + L5 + S) ---
        self.tri_src = TriBandGNSSSource(threat_config, threat_lock, self.fs)
        self.tri_throttle = blocks.throttle(gr.sizeof_gr_complex * 1, self.fs, True)
        self.tri_analyzer = TriBandHealthAnalyzer(threat_config, threat_lock, telemetry, self.fs)

        self.tri_freq_sinks: Dict[str, object] = {}
        self.tri_wf_sinks: Dict[str, object] = {}
        for b_name in config.GNSS_BAND_ORDER:
            meta = config.GNSS_BANDS[b_name]
            b_fc = float(meta["center_freq_hz"])
            b_mod = str(meta["modulation"])

            fsink = qtgui.freq_sink_c(
                1024, fft.window.WIN_HANN, b_fc, self.fs,
                f"{b_name} ({b_fc/1e6:.3f} MHz — {b_mod})", 1, None,
            )
            fsink.set_update_time(0.12)
            fsink.set_y_axis(-80, 20)
            fsink.enable_autoscale(False)
            fsink.enable_grid(True)
            fsink.set_line_label(0, f"{b_name} RF")
            fsink.set_line_color(0, "cyan" if b_name == "L1" else ("green" if b_name == "L5" else "yellow"))
            self.tri_freq_sinks[b_name] = fsink

            wsink = qtgui.waterfall_sink_c(
                1024, fft.window.WIN_HANN, b_fc, self.fs,
                f"{b_name} Waterfall ({b_fc/1e6:.3f} MHz)", 1, None,
            )
            wsink.set_update_time(0.12)
            wsink.set_intensity_range(-75, 10)
            self.tri_wf_sinks[b_name] = wsink

        self._wire_all_connections(source_block=self.sim_src, use_throttle=True)

    def _wire_all_connections(self, source_block, use_throttle: bool) -> None:
        self.disconnect_all()
        self._active_uses_throttle = use_throttle

        if use_throttle:
            self.connect((source_block, 0), (self.throttle, 0))
            head_out = self.throttle
        else:
            head_out = source_block

        self.connect((head_out, 0), (self.freq_sink, 0))
        self.connect((head_out, 0), (self.anti_jam, 0))
        self.connect((self.anti_jam, 0), (self.freq_sink, 1))
        self.connect((self.anti_jam, 0), (self.waterfall_sink, 0))
        self.connect((self.anti_jam, 0), (self.downconv, 0))
        self.connect((self.downconv, 0), (self.anti_spoof, 0))
        self.connect((self.anti_spoof, 0), (self.demod, 0))
        self.connect((self.anti_spoof, 1), (self.corr_sink, 0))
        self.connect((self.anti_spoof, 2), (self.null_conf, 0))
        self.connect((self.demod, 0), (self.const_sink, 0))

        # Tri-band simultaneous monitor (stream 0 throttled -> throttles shared source synchronously)
        self.connect((self.tri_src, 0), (self.tri_throttle, 0))
        self.connect((self.tri_throttle, 0), (self.tri_analyzer, 0))
        self.connect((self.tri_throttle, 0), (self.tri_freq_sinks["L1"], 0))
        self.connect((self.tri_throttle, 0), (self.tri_wf_sinks["L1"], 0))

        for idx, b_name in ((1, "L5"), (2, "S")):
            self.connect((self.tri_src, idx), (self.tri_analyzer, idx))
            self.connect((self.tri_src, idx), (self.tri_freq_sinks[b_name], 0))
            self.connect((self.tri_src, idx), (self.tri_wf_sinks[b_name], 0))

    def set_display_center_freq(self, band_name: str, override_fc_hz: Optional[float] = None) -> None:
        fc = override_fc_hz if override_fc_hz is not None else float(config.GNSS_BANDS[band_name]["center_freq_hz"])
        self.freq_sink.set_frequency_range(fc, self.fs)
        self.waterfall_sink.set_frequency_range(fc, self.fs)
        if self.hw_or_file_src is not None and not self._active_uses_throttle:
            try:
                self.hw_or_file_src.set_frequency(0, fc)
            except Exception:
                pass

    def switch_source(
        self,
        mode: str,
        sdr_driver: str = "",
        iq_path: str = "",
        sdr_gain: float = 30.0,
        wifi_fc_hz: Optional[float] = None,
    ) -> Tuple[bool, str]:
        """Safely switch active RF source between SIM, Laptop Wi-Fi RSSI, SoapySDR hardware, and IQ file."""
        self.stop()
        self.wait()

        with self.threat_lock:
            band = str(self.threat_config.active_band)
        fc = float(config.GNSS_BANDS[band]["center_freq_hz"])

        try:
            if mode == config.SOURCE_MODE_SDR:
                hw = create_soapy_source(sdr_driver or "rtlsdr", fc, self.fs, sdr_gain)
                self.hw_or_file_src = hw
                self._wire_all_connections(hw, use_throttle=False)
                self.start()
                return True, f"Live SDR connected ({sdr_driver}) @ {fc/1e6:.3f} MHz"

            if mode == config.SOURCE_MODE_IQ_FILE:
                if not iq_path or not os.path.isfile(iq_path):
                    raise FileNotFoundError("Select a valid .cf32 / .raw complex float32 IQ file.")
                fsrc = blocks.file_source(gr.sizeof_gr_complex * 1, iq_path, True)
                self.hw_or_file_src = fsrc
                self._wire_all_connections(fsrc, use_throttle=True)
                self.start()
                return True, f"Streaming IQ file: {os.path.basename(iq_path)}"

            self.hw_or_file_src = None
            self._wire_all_connections(self.sim_src, use_throttle=True)
            if mode == config.SOURCE_MODE_LAPTOP_WIFI and wifi_fc_hz and wifi_fc_hz > 0:
                self.set_display_center_freq(band, override_fc_hz=wifi_fc_hz)
                self.start()
                return True, f"Laptop Wi-Fi Antenna RSSI Feed active @ {wifi_fc_hz/1e6:.1f} MHz"

            self.set_display_center_freq(band)
            self.start()
            return True, f"Simulated Real-Time GNSS RF active ({band} @ {fc/1e6:.3f} MHz)"

        except Exception as exc:
            self.hw_or_file_src = None
            self._wire_all_connections(self.sim_src, use_throttle=True)
            self.start()
            return False, f"{exc}"


class MainWindow(QtWidgets.QMainWindow):
    """Main PyQt5 Multi-Band GNSS Anti-Jamming & Anti-Spoofing Dashboard."""

    def __init__(self, log_dir: Optional[str] = None) -> None:
        super().__init__()
        self.setWindowTitle("GNU Radio 3.10 — Real-Time GNSS (L1 / L5 / S-Band) Anti-Jamming & Anti-Spoofing")
        self.resize(1500, 930)
        self._apply_dark_theme()

        self.threat_config = config.ThreatConfig()
        self.threat_lock = threading.Lock()
        self.telemetry = TelemetrySnapshot()
        self.fhss_controller = FHSSController(telemetry=self.telemetry)

        # CSV Telemetry Logger (graceful fallback if another instance holds telemetry.csv)
        base_dir = log_dir or os.path.join(_REPO_ROOT, config.LOG_DIR_NAME)
        os.makedirs(base_dir, exist_ok=True)
        self.csv_path = os.path.join(base_dir, config.TELEMETRY_CSV_NAME)
        try:
            self._csv_file = open(self.csv_path, mode="w", newline="", encoding="utf-8")
        except PermissionError:
            self.csv_path = os.path.join(base_dir, f"telemetry_{os.getpid()}.csv")
            self._csv_file = open(self.csv_path, mode="w", newline="", encoding="utf-8")
        self._csv_writer = csv.writer(self._csv_file)
        self._csv_writer.writerow(
            ["timestamp", "snr_db", "jamming_flag", "spoofing_flag", "active_channel", "mitigation_active"]
        )
        self._csv_file.flush()

        self.antenna_poller = LaptopAntennaPoller(poll_interval_sec=0.8)
        self.antenna_poller.start()

        self.tb = AntiJamSpoofFlowgraph(
            threat_config=self.threat_config,
            threat_lock=self.threat_lock,
            fhss_controller=self.fhss_controller,
            telemetry=self.telemetry,
            antenna_poller=self.antenna_poller,
        )

        self._last_ui_band = "L1"
        self._build_ui()
        self.telemetry.push_alert("SYSTEM READY: Multi-band GNSS L1/L5/S + Live Antenna/Log monitor started")

        self.tb.start()
        self._timer = QtCore.QTimer(self)
        self._timer.timeout.connect(self._update_telemetry_and_csv)
        self._timer.start(int(config.TELEMETRY_INTERVAL_SEC * 1000))

    def _apply_dark_theme(self) -> None:
        self.setStyleSheet(
            """
            QMainWindow, QWidget {
                background-color: #12161f;
                color: #e6edf3;
                font-family: "Segoe UI", Arial, sans-serif;
                font-size: 12px;
            }
            QGroupBox {
                border: 1px solid #2d3748;
                border-radius: 6px;
                margin-top: 8px;
                padding-top: 8px;
                font-weight: bold;
                color: #90cdf4;
            }
            QGroupBox::title {
                subcontrol-origin: margin;
                left: 10px;
                padding: 0 4px;
            }
            QPushButton {
                background-color: #1f2937;
                border: 1px solid #374151;
                border-radius: 4px;
                padding: 5px 9px;
                font-weight: bold;
            }
            QPushButton:hover { background-color: #2d3748; }
            QPushButton:checked {
                background-color: #c53030;
                border-color: #f56565;
                color: #ffffff;
            }
            QComboBox, QPlainTextEdit {
                background-color: #0d1117;
                border: 1px solid #30363d;
                border-radius: 4px;
                padding: 4px;
            }
            QTabWidget::pane { border: 1px solid #2d3748; border-radius: 4px; }
            QTabBar::tab {
                background: #1f2937; color: #cbd5e1; padding: 6px 14px;
                border-top-left-radius: 4px; border-top-right-radius: 4px; margin-right: 2px;
            }
            QTabBar::tab:selected { background: #2563eb; color: #ffffff; font-weight: bold; }
            QSlider::groove:horizontal { height: 6px; background: #2d3748; border-radius: 3px; }
            QSlider::handle:horizontal { background: #63b3ed; width: 14px; margin: -4px 0; border-radius: 7px; }
            """
        )

    def _build_ui(self) -> None:
        central = QtWidgets.QWidget()
        self.setCentralWidget(central)
        root_layout = QtWidgets.QHBoxLayout(central)
        root_layout.setContentsMargins(8, 8, 8, 8)
        root_layout.setSpacing(8)

        # Left Panel inside QScrollArea so all controls remain accessible
        scroll = QtWidgets.QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFixedWidth(405)
        scroll.setFrameShape(QtWidgets.QFrame.NoFrame)

        left_panel = QtWidgets.QWidget()
        left_layout = QtWidgets.QVBoxLayout(left_panel)
        left_layout.setContentsMargins(0, 0, 4, 0)
        left_layout.setSpacing(5)

        # 1) Live Status Banner & KPIs
        status_group = QtWidgets.QGroupBox("Live Defense Status & Link Telemetry")
        sg_layout = QtWidgets.QVBoxLayout(status_group)

        self.status_banner = QtWidgets.QLabel("STATUS: CLEAN")
        self.status_banner.setAlignment(QtCore.Qt.AlignCenter)
        self.status_banner.setFixedHeight(34)
        self.status_banner.setStyleSheet(
            "background-color: #166534; color: #ffffff; font-size: 14px; font-weight: bold; border-radius: 5px;"
        )
        sg_layout.addWidget(self.status_banner)

        kpi_grid = QtWidgets.QGridLayout()
        self.lbl_band_info = QtWidgets.QLabel("Band: L1 (1575.42 MHz | BPSK)")
        self.lbl_cn0 = QtWidgets.QLabel("C/N0: 46.5 dB-Hz")
        self.lbl_snr = QtWidgets.QLabel("Mitigated SNR: -- dB")
        self.lbl_raw_snr = QtWidgets.QLabel("Raw SNR: -- dB")
        self.lbl_ber = QtWidgets.QLabel("BER: 0.0000")
        self.lbl_channel = QtWidgets.QLabel("IF Offset: Ch0 (-100 kHz)")
        self.lbl_blacklist = QtWidgets.QLabel("Blacklisted: None")
        self.lbl_spoof_stats = QtWidgets.QLabel("Spoof Conf: 0.00 | Peak2: 0.00")
        for lbl in (
            self.lbl_band_info, self.lbl_cn0, self.lbl_snr, self.lbl_raw_snr,
            self.lbl_ber, self.lbl_channel, self.lbl_blacklist, self.lbl_spoof_stats,
        ):
            lbl.setStyleSheet("font-family: Consolas, monospace; font-size: 11px;")
        kpi_grid.addWidget(self.lbl_band_info, 0, 0)
        kpi_grid.addWidget(self.lbl_cn0, 0, 1)
        kpi_grid.addWidget(self.lbl_snr, 1, 0)
        kpi_grid.addWidget(self.lbl_raw_snr, 1, 1)
        kpi_grid.addWidget(self.lbl_ber, 2, 0)
        kpi_grid.addWidget(self.lbl_channel, 2, 1)
        kpi_grid.addWidget(self.lbl_blacklist, 3, 0, 1, 2)
        kpi_grid.addWidget(self.lbl_spoof_stats, 4, 0, 1, 2)
        sg_layout.addLayout(kpi_grid)
        left_layout.addWidget(status_group)

        # 2) GNSS Band & RF Signal Source Selector
        band_group = QtWidgets.QGroupBox("GNSS Band & Real-Time Signal Source")
        bg_layout = QtWidgets.QGridLayout(band_group)

        bg_layout.addWidget(QtWidgets.QLabel("Active Band:"), 0, 0)
        self.cmb_band = QtWidgets.QComboBox()
        for b_key in config.GNSS_BAND_ORDER:
            self.cmb_band.addItem(str(config.GNSS_BANDS[b_key]["label"]), b_key)
        self.cmb_band.currentIndexChanged.connect(self._on_band_changed)
        bg_layout.addWidget(self.cmb_band, 0, 1)

        self.chk_band_failover = QtWidgets.QCheckBox("Auto Band Failover (L1 <-> L5 <-> S on Jam)")
        self.chk_band_failover.setChecked(True)
        self.chk_band_failover.toggled.connect(self._on_band_failover_toggled)
        bg_layout.addWidget(self.chk_band_failover, 1, 0, 1, 2)

        bg_layout.addWidget(QtWidgets.QLabel("RF Source:"), 2, 0)
        self.cmb_source = QtWidgets.QComboBox()
        self.cmb_source.addItem("Simulated GNSS RF (Real-Time)", config.SOURCE_MODE_SIM)
        self.cmb_source.addItem("Laptop Wi-Fi Antenna Live RF (2.4/5 GHz)", config.SOURCE_MODE_LAPTOP_WIFI)
        self.cmb_source.addItem("Live SDR Hardware (SoapySDR)", config.SOURCE_MODE_SDR)
        self.cmb_source.addItem("Recorded IQ File (.cf32 / .raw)", config.SOURCE_MODE_IQ_FILE)
        self.cmb_source.currentIndexChanged.connect(self._on_source_changed)
        bg_layout.addWidget(self.cmb_source, 2, 1)

        self.btn_probe_sdr = QtWidgets.QPushButton("Scan Connected SDR Hardware")
        self.btn_probe_sdr.clicked.connect(self._on_probe_sdr)
        bg_layout.addWidget(self.btn_probe_sdr, 3, 0, 1, 2)
        left_layout.addWidget(band_group)

        # 3) Jammer Controls
        jam_group = QtWidgets.QGroupBox("RF Jammer Threat Simulator")
        jg_layout = QtWidgets.QGridLayout(jam_group)

        self.btn_jammer = QtWidgets.QPushButton("Jammer: OFF")
        self.btn_jammer.setCheckable(True)
        self.btn_jammer.toggled.connect(self._on_jammer_toggled)
        jg_layout.addWidget(self.btn_jammer, 0, 0)

        self.btn_snap_jam = QtWidgets.QPushButton("Snap to Active Ch")
        self.btn_snap_jam.clicked.connect(self._on_snap_jammer_to_channel)
        jg_layout.addWidget(self.btn_snap_jam, 0, 1)

        jg_layout.addWidget(QtWidgets.QLabel("Jammer Type:"), 1, 0)
        self.cmb_jam_type = QtWidgets.QComboBox()
        self.cmb_jam_type.addItem("Narrowband CW Tone", config.JAMMER_TYPE_TONE)
        self.cmb_jam_type.addItem("Swept Chirp Jammer", config.JAMMER_TYPE_SWEPT)
        self.cmb_jam_type.addItem("Wideband Barrage Noise", config.JAMMER_TYPE_WIDEBAND)
        self.cmb_jam_type.currentIndexChanged.connect(self._on_jam_type_changed)
        jg_layout.addWidget(self.cmb_jam_type, 1, 1)

        jg_layout.addWidget(QtWidgets.QLabel("Target Band:"), 2, 0)
        self.cmb_threat_band = QtWidgets.QComboBox()
        self.cmb_threat_band.addItem("Active Band", "ACTIVE")
        self.cmb_threat_band.addItem("L1 Only (1575.42 MHz)", "L1")
        self.cmb_threat_band.addItem("L5 Only (1176.45 MHz)", "L5")
        self.cmb_threat_band.addItem("S-Band Only (2492.028 MHz)", "S")
        self.cmb_threat_band.addItem("All Bands (L1 + L5 + S)", "ALL")
        self.cmb_threat_band.currentIndexChanged.connect(self._on_threat_band_changed)
        jg_layout.addWidget(self.cmb_threat_band, 2, 1)

        self.lbl_jam_pwr = QtWidgets.QLabel(f"Power Offset: {config.DEFAULT_JAMMER_POWER_DB:+.1f} dB")
        jg_layout.addWidget(self.lbl_jam_pwr, 3, 0, 1, 2)
        self.sld_jam_pwr = QtWidgets.QSlider(QtCore.Qt.Horizontal)
        self.sld_jam_pwr.setRange(-5, 25)
        self.sld_jam_pwr.setValue(int(config.DEFAULT_JAMMER_POWER_DB))
        self.sld_jam_pwr.valueChanged.connect(self._on_jam_pwr_changed)
        jg_layout.addWidget(self.sld_jam_pwr, 4, 0, 1, 2)

        self.lbl_jam_freq = QtWidgets.QLabel(f"Offset Freq: {config.DEFAULT_JAMMER_FREQ_HZ/1e3:+.0f} kHz")
        jg_layout.addWidget(self.lbl_jam_freq, 5, 0, 1, 2)
        self.sld_jam_freq = QtWidgets.QSlider(QtCore.Qt.Horizontal)
        self.sld_jam_freq.setRange(-115, 115)
        self.sld_jam_freq.setValue(int(config.DEFAULT_JAMMER_FREQ_HZ / 1000))
        self.sld_jam_freq.valueChanged.connect(self._on_jam_freq_changed)
        jg_layout.addWidget(self.sld_jam_freq, 6, 0, 1, 2)

        self.chk_jam_follow = QtWidgets.QCheckBox("Smart Follower (Track Hop w/ EW Lag)")
        self.chk_jam_follow.setChecked(False)
        self.chk_jam_follow.toggled.connect(self._on_jam_follow_toggled)
        jg_layout.addWidget(self.chk_jam_follow, 7, 0, 1, 2)
        left_layout.addWidget(jam_group)

        # 4) Spoofer Controls
        spoof_group = QtWidgets.QGroupBox("GNSS / DSSS Spoofer Simulator")
        sp_layout = QtWidgets.QGridLayout(spoof_group)

        self.btn_spoofer = QtWidgets.QPushButton("Spoofer: OFF")
        self.btn_spoofer.setCheckable(True)
        self.btn_spoofer.toggled.connect(self._on_spoofer_toggled)
        sp_layout.addWidget(self.btn_spoofer, 0, 0, 1, 2)

        self.lbl_spoof_pwr = QtWidgets.QLabel(f"Power Offset: {config.DEFAULT_SPOOFER_POWER_OFFSET_DB:+.1f} dB")
        sp_layout.addWidget(self.lbl_spoof_pwr, 1, 0, 1, 2)
        self.sld_spoof_pwr = QtWidgets.QSlider(QtCore.Qt.Horizontal)
        self.sld_spoof_pwr.setRange(-30, 120)
        self.sld_spoof_pwr.setValue(int(config.DEFAULT_SPOOFER_POWER_OFFSET_DB * 10))
        self.sld_spoof_pwr.valueChanged.connect(self._on_spoof_pwr_changed)
        sp_layout.addWidget(self.sld_spoof_pwr, 2, 0, 1, 2)

        self.lbl_spoof_delay = QtWidgets.QLabel(f"Code Delay: {config.DEFAULT_SPOOFER_DELAY_SAMPLES} samples")
        sp_layout.addWidget(self.lbl_spoof_delay, 3, 0, 1, 2)
        self.sld_spoof_delay = QtWidgets.QSlider(QtCore.Qt.Horizontal)
        self.sld_spoof_delay.setRange(8, 96)
        self.sld_spoof_delay.setValue(config.DEFAULT_SPOOFER_DELAY_SAMPLES)
        self.sld_spoof_delay.valueChanged.connect(self._on_spoof_delay_changed)
        sp_layout.addWidget(self.sld_spoof_delay, 4, 0, 1, 2)

        self.lbl_spoof_dop = QtWidgets.QLabel(
            f"Doppler / Phase: {config.DEFAULT_SPOOFER_DOPPLER_HZ:.0f} Hz / {config.DEFAULT_SPOOFER_PHASE_RAD:.2f} rad"
        )
        sp_layout.addWidget(self.lbl_spoof_dop, 5, 0, 1, 2)
        self.sld_spoof_dop = QtWidgets.QSlider(QtCore.Qt.Horizontal)
        self.sld_spoof_dop.setRange(0, 120)
        self.sld_spoof_dop.setValue(int(config.DEFAULT_SPOOFER_DOPPLER_HZ))
        self.sld_spoof_dop.valueChanged.connect(self._on_spoof_dop_changed)
        sp_layout.addWidget(self.sld_spoof_dop, 6, 0, 1, 2)
        left_layout.addWidget(spoof_group)

        # 5) Defense Toggles
        def_group = QtWidgets.QGroupBox("Electronic Protection (EP) Controls")
        dg_layout = QtWidgets.QVBoxLayout(def_group)

        self.chk_anti_jam = QtWidgets.QCheckBox("Anti-Jamming Mitigation ON (Notch + FHSS Evasion)")
        self.chk_anti_jam.setChecked(True)
        self.chk_anti_jam.toggled.connect(self._on_anti_jam_toggled)
        dg_layout.addWidget(self.chk_anti_jam)

        self.chk_anti_spoof = QtWidgets.QCheckBox("Anti-Spoofing Protection ON (Multi-Peak Reject)")
        self.chk_anti_spoof.setChecked(True)
        self.chk_anti_spoof.toggled.connect(self._on_anti_spoof_toggled)
        dg_layout.addWidget(self.chk_anti_spoof)

        self.chk_fhss_hop = QtWidgets.QCheckBox("Intra-Band FHSS Auto-Hop ON (Uncheck = Fixed GNSS Carrier)")
        self.chk_fhss_hop.setChecked(True)
        self.chk_fhss_hop.toggled.connect(self._on_fhss_hop_toggled)
        dg_layout.addWidget(self.chk_fhss_hop)
        left_layout.addWidget(def_group)

        # 6) Alert Log
        log_group = QtWidgets.QGroupBox("Real-Time Alert & Event Log")
        lg_layout = QtWidgets.QVBoxLayout(log_group)
        self.txt_alerts = QtWidgets.QPlainTextEdit()
        self.txt_alerts.setReadOnly(True)
        self.txt_alerts.setMinimumHeight(110)
        self.txt_alerts.setMaximumBlockCount(100)
        self.txt_alerts.setStyleSheet("font-family: Consolas, monospace; font-size: 10px;")
        lg_layout.addWidget(self.txt_alerts)
        left_layout.addWidget(log_group, stretch=1)

        scroll.setWidget(left_panel)
        root_layout.addWidget(scroll)

        # Right Panel: Live Tri-Band Health Bar + Tabbed Plots
        right_panel = QtWidgets.QWidget()
        right_layout = QtWidgets.QVBoxLayout(right_panel)
        right_layout.setContentsMargins(0, 0, 0, 0)
        right_layout.setSpacing(6)

        # Tri-Band Health Strip (Clickable Cards!)
        tri_strip = QtWidgets.QHBoxLayout()
        self.band_cards: Dict[str, QtWidgets.QPushButton] = {}
        for b_name in config.GNSS_BAND_ORDER:
            meta = config.GNSS_BANDS[b_name]
            btn = QtWidgets.QPushButton(
                f"{meta['short_label']} ({meta['modulation']}) | C/N0: -- dB-Hz | CLEAN"
            )
            btn.setCheckable(False)
            btn.setFixedHeight(32)
            btn.clicked.connect(lambda _chk=False, bn=b_name: self._select_band_by_name(bn))
            self.band_cards[b_name] = btn
            tri_strip.addWidget(btn)
        right_layout.addLayout(tri_strip)

        # Tabbed Plots: Active Band 2x2 + Simultaneous L1/L5/S Tri-Band Monitor
        self.tabs = QtWidgets.QTabWidget()

        tab_active = QtWidgets.QWidget()
        grid_active = QtWidgets.QGridLayout(tab_active)
        grid_active.setContentsMargins(4, 4, 4, 4)
        grid_active.setSpacing(6)
        grid_active.addWidget(_wrap_qwidget(self.tb.freq_sink), 0, 0)
        grid_active.addWidget(_wrap_qwidget(self.tb.waterfall_sink), 0, 1)
        grid_active.addWidget(_wrap_qwidget(self.tb.corr_sink), 1, 0)
        grid_active.addWidget(_wrap_qwidget(self.tb.const_sink), 1, 1)
        self.tabs.addTab(tab_active, "Active Band RF & Defense View")

        tab_tri = QtWidgets.QWidget()
        grid_tri = QtWidgets.QGridLayout(tab_tri)
        grid_tri.setContentsMargins(4, 4, 4, 4)
        grid_tri.setSpacing(6)
        for row_idx, b_name in enumerate(config.GNSS_BAND_ORDER):
            grid_tri.addWidget(_wrap_qwidget(self.tb.tri_freq_sinks[b_name]), row_idx, 0)
            grid_tri.addWidget(_wrap_qwidget(self.tb.tri_wf_sinks[b_name]), row_idx, 1)
        self.tabs.addTab(tab_tri, "Tri-Band Simultaneous Monitor (L1 + L5 + S)")

        self.tab_logs_ant = LiveLogsAndAntennaTab(self.csv_path, self.antenna_poller)
        self.tabs.addTab(self.tab_logs_ant, "Live Logs & Laptop Antenna RF")

        right_layout.addWidget(self.tabs, stretch=1)
        root_layout.addWidget(right_panel, stretch=1)

    # -------------------------------------------------------------------------
    # Band & Source Callbacks
    # -------------------------------------------------------------------------
    def _select_band_by_name(self, band_name: str) -> None:
        idx = self.cmb_band.findData(band_name)
        if idx >= 0:
            self.cmb_band.setCurrentIndex(idx)

    def _on_band_changed(self, _idx: int) -> None:
        band = str(self.cmb_band.currentData())
        with self.threat_lock:
            self.threat_config.active_band = band
        self.tb.set_display_center_freq(band)
        self._last_ui_band = band
        fc = float(config.GNSS_BANDS[band]["center_freq_hz"])
        mod = str(config.GNSS_BANDS[band]["modulation"])
        self.telemetry.push_alert(f"BAND SWITCH: Active receiver locked to {band} ({fc/1e6:.3f} MHz, {mod})")

    def _on_band_failover_toggled(self, checked: bool) -> None:
        with self.threat_lock:
            self.threat_config.auto_band_failover = checked

    def _on_threat_band_changed(self, _idx: int) -> None:
        tb_val = str(self.cmb_threat_band.currentData())
        with self.threat_lock:
            self.threat_config.threat_target_band = tb_val

    def _on_probe_sdr(self) -> None:
        devs = probe_sdr_devices()
        if devs:
            summary = "; ".join(f"{d.get('driver','sdr')} ({d.get('label', d.get('serial',''))})" for d in devs)
            self.telemetry.push_alert(f"SDR SCAN: Found {len(devs)} device(s): {summary}")
        else:
            self.telemetry.push_alert(
                "SDR SCAN: No external RF SDR (RTL-SDR/HackRF/USRP/Pluto) detected over USB. Running Sim mode."
            )

    def _on_source_changed(self, _idx: int) -> None:
        mode = str(self.cmb_source.currentData())
        sdr_drv = "rtlsdr"
        iq_path = ""

        if mode == config.SOURCE_MODE_SDR:
            devs = probe_sdr_devices()
            if not devs:
                self.telemetry.push_alert("SDR ERROR: No hardware SDR detected. Reverting to Simulated GNSS RF.")
                self.cmb_source.blockSignals(True)
                self.cmb_source.setCurrentIndex(0)
                self.cmb_source.blockSignals(False)
                return
            sdr_drv = devs[0].get("driver", "rtlsdr")

        elif mode == config.SOURCE_MODE_IQ_FILE:
            iq_path, _ = QtWidgets.QFileDialog.getOpenFileName(
                self,
                "Select Complex Float32 GNSS IQ Capture (.cf32 / .raw / .bin)",
                os.path.dirname(os.path.abspath(__file__)),
                "IQ Files (*.cf32 *.raw *.bin *.iq);;All Files (*)",
            )
            if not iq_path:
                self.cmb_source.blockSignals(True)
                self.cmb_source.setCurrentIndex(0)
                self.cmb_source.blockSignals(False)
                return

        wifi_fc_hz: Optional[float] = None
        if mode == config.SOURCE_MODE_LAPTOP_WIFI:
            ant = self.antenna_poller.snapshot()
            freq_mhz = float(ant["iface"].get("freq_mhz", 0.0))
            if freq_mhz > 0:
                wifi_fc_hz = freq_mhz * 1e6

        with self.threat_lock:
            self.threat_config.source_mode = mode
            self.threat_config.sdr_driver = sdr_drv
            self.threat_config.iq_file_path = iq_path

        ok, msg = self.tb.switch_source(mode, sdr_driver=sdr_drv, iq_path=iq_path, wifi_fc_hz=wifi_fc_hz)
        self.telemetry.push_alert(f"SOURCE: {msg}" if ok else f"SOURCE FALLBACK: {msg}")
        if not ok:
            with self.threat_lock:
                self.threat_config.source_mode = config.SOURCE_MODE_SIM
            self.cmb_source.blockSignals(True)
            self.cmb_source.setCurrentIndex(0)
            self.cmb_source.blockSignals(False)

    # -------------------------------------------------------------------------
    # Threat & Defense Callbacks
    # -------------------------------------------------------------------------
    def _on_jammer_toggled(self, checked: bool) -> None:
        self.btn_jammer.setText("Jammer: ON" if checked else "Jammer: OFF")
        with self.threat_lock:
            self.threat_config.jammer_enabled = checked
            if checked:
                _, active_f = self.fhss_controller.get_active_channel()
                self.threat_config.jammer_freq_hz = active_f
                self.sld_jam_freq.blockSignals(True)
                self.sld_jam_freq.setValue(int(active_f / 1000))
                self.sld_jam_freq.blockSignals(False)
                self.lbl_jam_freq.setText(f"Offset Freq: {active_f/1e3:+.0f} kHz")

    def _on_snap_jammer_to_channel(self) -> None:
        _, active_f = self.fhss_controller.get_active_channel()
        self.sld_jam_freq.setValue(int(active_f / 1000))

    def _on_jam_type_changed(self, _idx: int) -> None:
        jtype = int(self.cmb_jam_type.currentData())
        with self.threat_lock:
            self.threat_config.jammer_type = jtype

    def _on_jam_pwr_changed(self, val: int) -> None:
        self.lbl_jam_pwr.setText(f"Power Offset: {val:+.1f} dB")
        with self.threat_lock:
            self.threat_config.jammer_power_db = float(val)

    def _on_jam_freq_changed(self, val_khz: int) -> None:
        self.lbl_jam_freq.setText(f"Offset Freq: {val_khz:+d} kHz")
        with self.threat_lock:
            self.threat_config.jammer_freq_hz = float(val_khz * 1000.0)
            if self.chk_jam_follow.isChecked():
                self.chk_jam_follow.setChecked(False)
                self.threat_config.jammer_follow_channel = False

    def _on_jam_follow_toggled(self, checked: bool) -> None:
        with self.threat_lock:
            self.threat_config.jammer_follow_channel = checked

    def _on_spoofer_toggled(self, checked: bool) -> None:
        self.btn_spoofer.setText("Spoofer: ON" if checked else "Spoofer: OFF")
        with self.threat_lock:
            self.threat_config.spoofer_enabled = checked

    def _on_spoof_pwr_changed(self, val_tenths: int) -> None:
        pwr_db = val_tenths / 10.0
        self.lbl_spoof_pwr.setText(f"Power Offset: {pwr_db:+.1f} dB")
        with self.threat_lock:
            self.threat_config.spoofer_power_offset_db = pwr_db

    def _on_spoof_delay_changed(self, val: int) -> None:
        self.lbl_spoof_delay.setText(f"Code Delay: {val} samples")
        with self.threat_lock:
            self.threat_config.spoofer_delay_samples = int(val)

    def _on_spoof_dop_changed(self, val_hz: int) -> None:
        phase_rad = config.DEFAULT_SPOOFER_PHASE_RAD
        self.lbl_spoof_dop.setText(f"Doppler / Phase: {val_hz} Hz / {phase_rad:.2f} rad")
        with self.threat_lock:
            self.threat_config.spoofer_doppler_hz = float(val_hz)

    def _on_anti_jam_toggled(self, checked: bool) -> None:
        with self.threat_lock:
            self.threat_config.anti_jam_enabled = checked

    def _on_anti_spoof_toggled(self, checked: bool) -> None:
        with self.threat_lock:
            self.threat_config.anti_spoof_enabled = checked

    def _on_fhss_hop_toggled(self, checked: bool) -> None:
        with self.threat_lock:
            self.threat_config.fhss_auto_hop = checked

    # -------------------------------------------------------------------------
    # Periodic UI, Tri-Band Health & CSV Update
    # -------------------------------------------------------------------------
    def _update_telemetry_and_csv(self) -> None:
        snap = self.telemetry.snapshot()
        band = str(snap["active_band"])
        band_fc = float(snap["active_band_freq_hz"])
        band_mod = str(snap["active_modulation"])
        cn0 = float(snap["cn0_dbhz"])

        # Sync dropdown & RF MHz display if Auto Band Failover switched bands
        if band != self._last_ui_band:
            self._last_ui_band = band
            idx = self.cmb_band.findData(band)
            if idx >= 0:
                self.cmb_band.blockSignals(True)
                self.cmb_band.setCurrentIndex(idx)
                self.cmb_band.blockSignals(False)
            self.tb.set_display_center_freq(band)

        jam_flag = int(snap["jamming_flag"])
        spoof_flag = int(snap["spoofing_flag"])
        snr_db = float(snap["snr_db"])
        raw_snr_db = float(snap["raw_snr_db"])
        ber = float(snap["ber"])
        ch_idx = int(snap["active_channel_idx"])
        ch_hz = float(snap["active_channel_hz"])
        mit_active = bool(snap["mitigation_active"])

        if jam_flag and spoof_flag:
            self.status_banner.setText("STATUS: JAMMING + SPOOFING DETECTED")
            self.status_banner.setStyleSheet(
                "background-color: #9b1c1c; color: #ffffff; font-size: 13px; font-weight: bold; border-radius: 5px;"
            )
        elif spoof_flag:
            self.status_banner.setText(f"STATUS: SPOOFING DETECTED ({band})")
            self.status_banner.setStyleSheet(
                "background-color: #c53030; color: #ffffff; font-size: 14px; font-weight: bold; border-radius: 5px;"
            )
        elif jam_flag:
            kind = snap["jammer_kind_detected"]
            self.status_banner.setText(f"STATUS: JAMMING DETECTED ({kind})")
            self.status_banner.setStyleSheet(
                "background-color: #d97706; color: #ffffff; font-size: 13px; font-weight: bold; border-radius: 5px;"
            )
        else:
            self.status_banner.setText(f"STATUS: CLEAN ({band} @ {band_fc/1e6:.3f} MHz)")
            self.status_banner.setStyleSheet(
                "background-color: #166534; color: #ffffff; font-size: 14px; font-weight: bold; border-radius: 5px;"
            )

        if snap.get("source_mode") == config.SOURCE_MODE_LAPTOP_WIFI:
            ant_iface = self.antenna_poller.snapshot()["iface"]
            wifi_mhz = float(ant_iface.get("freq_mhz", 0.0))
            wifi_rssi = float(ant_iface.get("rssi_dbm", -100.0))
            self.lbl_band_info.setText(f"Source: Wi-Fi Ant ({wifi_mhz:.0f} MHz | {wifi_rssi:.0f} dBm)")
            if not jam_flag and not spoof_flag:
                self.status_banner.setText(f"STATUS: LIVE ANTENNA ({wifi_mhz:.0f} MHz | {wifi_rssi:.0f} dBm)")
        else:
            self.lbl_band_info.setText(f"Band: {band} ({band_fc/1e6:.3f} MHz | {band_mod})")
        self.lbl_cn0.setText(f"C/N0: {cn0:.1f} dB-Hz")
        self.lbl_snr.setText(f"Mitigated SNR: {snr_db:+.1f} dB")
        self.lbl_raw_snr.setText(f"Raw SNR: {raw_snr_db:+.1f} dB")
        self.lbl_ber.setText(f"BER: {ber:.4f}")
        self.lbl_channel.setText(
            f"IF: Ch{ch_idx} ({ch_hz/1e3:+.0f} kHz)" if self.chk_fhss_hop.isChecked() else "IF: Fixed Center (0 kHz)"
        )

        bl = snap["blacklisted_channels"]
        bl_text = ", ".join(f"Ch{i}" for i in bl) if bl else "None"
        notch_text = (
            " | Notch: " + ", ".join(f"{f/1e3:+.1f}k" for f in snap["notch_freqs_hz"])
            if snap["notch_active"]
            else ""
        )
        self.lbl_blacklist.setText(f"Blacklisted: {bl_text}{notch_text}")
        self.lbl_spoof_stats.setText(
            f"Spoof Conf: {snap['spoof_confidence']:.2f} | "
            f"Peak2: {snap['spoof_dual_peak_ratio']:.2f} | "
            f"dP: {snap['spoof_power_jump_db']:+.1f}dB | "
            f"dF: {snap['spoof_doppler_hz']:.0f}Hz"
        )

        # Update clickable Tri-Band Health Strip
        bh = snap["band_health"]
        for b_name, btn in self.band_cards.items():
            b_info = bh[b_name]
            meta = config.GNSS_BANDS[b_name]
            is_active = b_name == band
            if b_info["spoofing_flag"]:
                state_txt, bg = "SPOOFED", "#9b1c1c"
            elif b_info["jamming_flag"]:
                state_txt, bg = f"JAM ({b_info['jammer_kind']})", "#b45309"
            elif is_active:
                state_txt, bg = "LOCKED (ACTIVE)", "#1d4ed8"
            else:
                state_txt, bg = "CLEAN", "#166534"
            border = "2px solid #93c5fd" if is_active else "1px solid #374151"
            btn.setText(
                f"{meta['short_label']} [{meta['modulation']}] | {b_info['cn0_dbhz']:.1f} dB-Hz | {state_txt}"
            )
            btn.setStyleSheet(
                f"background-color: {bg}; color: #ffffff; border: {border}; border-radius: 5px; font-weight: bold;"
            )

        alerts = snap["alerts"]
        self.txt_alerts.setPlainText("\n".join(alerts[:25]))

        ts = datetime.now().isoformat(timespec="milliseconds")
        ch_desc = (
            f"{band}:Ch{ch_idx}({ch_hz/1e3:+.0f}kHz)"
            if self.chk_fhss_hop.isChecked()
            else f"{band}({band_fc/1e6:.3f}MHz)"
        )
        self._csv_writer.writerow(
            [ts, f"{snr_db:.2f}", jam_flag, spoof_flag, ch_desc, int(mit_active)]
        )
        self._csv_file.flush()
        self.tab_logs_ant.refresh()

    def closeEvent(self, event) -> None:
        self._timer.stop()
        try:
            self.antenna_poller.stop()
        except Exception:
            pass
        try:
            self.tb.stop()
            self.tb.wait()
        except Exception:
            pass
        try:
            self._csv_file.close()
        except Exception:
            pass
        super().closeEvent(event)


def main() -> int:
    app = QtWidgets.QApplication(sys.argv)
    signal.signal(signal.SIGINT, signal.SIG_DFL)
    win = MainWindow()
    win.show()
    return app.exec_()


if __name__ == "__main__":
    sys.exit(main())
