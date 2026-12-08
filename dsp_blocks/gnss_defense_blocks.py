"""
Custom GNU Radio 3.10+ DSP blocks and multi-band GNSS (L1, L5, S-Band) simulation engines.

Includes:
  - FHSSController: Synchronized intra-band hop sequence & jammed-channel blacklisting.
  - SignalAndThreatSource: Real-time GNSS L1 (BPSK), L5 (QPSK I5+Q5), and S-Band (BOC)
    RF simulator with AWGN, toggleable Jammer, and toggleable Spoofer.
  - TriBandGNSSSource & TriBandHealthAnalyzer: Simultaneous 3-band (L1 + L5 + S) generator
    and live per-band C/N0, SNR, and jamming/spoofing monitor with Auto Band Failover.
  - JammingDetectorAndMitigator: FFT PSD/PAPR peak detector, adaptive complex IIR notch
    filter, and wideband hop/failover trigger (narrowband vs. wideband disambiguation).
  - FHSSDownconverter: Tag-synchronized channel downconversion and LPF channelization.
  - SpoofingDetector: C/N0 power jump, PRN cross-correlation dual-peak distortion, and
    split-preamble Doppler discontinuity detector with authentic-peak tagging.
  - DemodulatorAndMetrics: Band-aware BPSK / QPSK / BOC despreader & BER/constellation block.
"""

from collections import deque
from dataclasses import dataclass, field
import os
import sys
import threading
import time
from typing import Deque, Dict, List, Optional, Tuple

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from gnuradio import gr
import numpy as np
import pmt
from scipy import signal as sp_signal

from config import sim_config as config


# =============================================================================
# SDR Hardware Discovery Helpers (SoapySDR)
# =============================================================================
def probe_sdr_devices() -> List[Dict[str, str]]:
    """Return non-audio SDR devices detected by SoapySDR."""
    try:
        import SoapySDR
        devices = []
        for dev in SoapySDR.Device.enumerate():
            info = dict(dev)
            if info.get("driver", "").lower() == "audio":
                continue
            devices.append({k: str(v) for k, v in info.items()})
        return devices
    except Exception:
        return []


def create_soapy_source(
    driver: str,
    center_freq_hz: float,
    sample_rate: int = config.SAMPLE_RATE,
    gain_db: float = 30.0,
):
    """Instantiate a configured GNU Radio SoapySDR complex float32 source."""
    from gnuradio import soapy

    dev_str = f"driver={driver}" if "=" not in driver else driver
    src = soapy.source(dev_str, "fc32", 1, "", "", [""], [""])
    src.set_sample_rate(0, float(sample_rate))
    src.set_frequency(0, float(center_freq_hz))
    src.set_gain(0, float(gain_db))
    return src


# =============================================================================
# Shared Thread-Safe Telemetry State
# =============================================================================
def _default_band_health() -> Dict[str, Dict[str, object]]:
    out: Dict[str, Dict[str, object]] = {}
    for b_name in config.GNSS_BAND_ORDER:
        meta = config.GNSS_BANDS[b_name]
        out[b_name] = {
            "name": b_name,
            "freq_hz": float(meta["center_freq_hz"]),
            "modulation": str(meta["modulation"]),
            "snr_db": 19.5,
            "cn0_dbhz": 19.5 + float(meta["cn0_offset_db"]),
            "jamming_flag": 0,
            "jammer_kind": "NONE",
            "spoofing_flag": 0,
        }
    return out


@dataclass
class TelemetrySnapshot:
    """Thread-safe container for live single/tri-band DSP telemetry and CSV logging."""
    lock: threading.Lock = field(default_factory=threading.Lock)

    active_band: str = "L1"
    active_band_freq_hz: float = float(config.GNSS_BANDS["L1"]["center_freq_hz"])
    active_modulation: str = str(config.GNSS_BANDS["L1"]["modulation"])
    source_mode: str = config.SOURCE_MODE_SIM
    cn0_dbhz: float = 46.5

    raw_snr_db: float = 19.5
    snr_db: float = 19.5
    ber: float = 0.0
    total_bits: int = 0
    total_bit_errors: int = 0
    frames_processed: int = 0

    jamming_flag: int = 0
    jammer_kind_detected: str = "NONE"
    notch_active: bool = False
    notch_freqs_hz: List[float] = field(default_factory=list)

    spoofing_flag: int = 0
    spoof_confidence: float = 0.0
    spoof_power_jump_db: float = 0.0
    spoof_dual_peak_ratio: float = 0.0
    spoof_doppler_hz: float = 0.0
    spoof_to_auth_power_ratio: float = 0.0
    rejected_spoof_frames: int = 0

    active_channel_idx: int = 0
    active_channel_hz: float = config.FHSS_CHANNELS_HZ[0]
    blacklisted_channels: List[int] = field(default_factory=list)
    hop_count: int = 0
    emergency_hop_count: int = 0
    band_failover_count: int = 0
    mitigation_active: bool = False

    band_health: Dict[str, Dict[str, object]] = field(default_factory=_default_band_health)
    alert_history: Deque[str] = field(default_factory=lambda: deque(maxlen=60))
    _last_jam_state: int = 0
    _last_spoof_state: int = 0
    _ber_window: Deque[Tuple[int, int]] = field(default_factory=lambda: deque(maxlen=60))

    def push_alert(self, message: str) -> None:
        stamp = time.strftime("%H:%M:%S")
        self.alert_history.appendleft(f"[{stamp}] {message}")

    def record_frame_ber(self, errors: int, bits: int) -> None:
        self._ber_window.append((errors, bits))
        self.total_bit_errors += errors
        self.total_bits += bits
        self.frames_processed += 1
        win_err = sum(e for e, _ in self._ber_window)
        win_bits = sum(b for _, b in self._ber_window)
        self.ber = (win_err / win_bits) if win_bits > 0 else 0.0

    def snapshot(self) -> Dict[str, object]:
        with self.lock:
            return {
                "active_band": self.active_band,
                "active_band_freq_hz": self.active_band_freq_hz,
                "active_modulation": self.active_modulation,
                "source_mode": self.source_mode,
                "cn0_dbhz": self.cn0_dbhz,
                "raw_snr_db": self.raw_snr_db,
                "snr_db": self.snr_db,
                "ber": self.ber,
                "total_bits": self.total_bits,
                "total_bit_errors": self.total_bit_errors,
                "frames_processed": self.frames_processed,
                "jamming_flag": self.jamming_flag,
                "jammer_kind_detected": self.jammer_kind_detected,
                "notch_active": self.notch_active,
                "notch_freqs_hz": list(self.notch_freqs_hz),
                "spoofing_flag": self.spoofing_flag,
                "spoof_confidence": self.spoof_confidence,
                "spoof_power_jump_db": self.spoof_power_jump_db,
                "spoof_dual_peak_ratio": self.spoof_dual_peak_ratio,
                "spoof_doppler_hz": self.spoof_doppler_hz,
                "spoof_to_auth_power_ratio": self.spoof_to_auth_power_ratio,
                "rejected_spoof_frames": self.rejected_spoof_frames,
                "active_channel_idx": self.active_channel_idx,
                "active_channel_hz": self.active_channel_hz,
                "blacklisted_channels": list(self.blacklisted_channels),
                "hop_count": self.hop_count,
                "emergency_hop_count": self.emergency_hop_count,
                "band_failover_count": self.band_failover_count,
                "mitigation_active": self.mitigation_active,
                "band_health": {k: dict(v) for k, v in self.band_health.items()},
                "alerts": list(self.alert_history),
            }


# =============================================================================
# Deterministic PRN, Multi-Band GNSS Waveforms (L1 BPSK, L5 QPSK, S-Band BOC)
# =============================================================================
def _generate_m_sequence(degree: int, taps: Tuple[int, ...], length: int) -> np.ndarray:
    """Generate a bipolar {-1, +1} maximal-length PN sequence."""
    state = [1] * degree
    seq = np.empty(length, dtype=np.float32)
    for i in range(length):
        out = state[-1]
        seq[i] = 1.0 if out == 1 else -1.0
        fb = 0
        for t in taps:
            fb ^= state[t - 1]
        state = [fb] + state[:-1]
    return seq


def _rrc_taps(sps: int = config.SAMPLES_PER_CHIP, alpha: float = 0.22, num_taps: int = 33) -> np.ndarray:
    """Generate unit-energy Root-Raised-Cosine FIR taps."""
    n = np.arange(num_taps, dtype=np.float64) - (num_taps - 1) / 2.0
    t = n / float(sps)
    h = np.zeros_like(t)
    for i, ti in enumerate(t):
        if abs(ti) < 1e-12:
            h[i] = 1.0 - alpha + (4.0 * alpha / np.pi)
        elif abs(abs(4.0 * alpha * ti) - 1.0) < 1e-9:
            h[i] = (alpha / np.sqrt(2.0)) * (
                (1.0 + 2.0 / np.pi) * np.sin(np.pi / (4.0 * alpha))
                + (1.0 - 2.0 / np.pi) * np.cos(np.pi / (4.0 * alpha))
            )
        else:
            num = np.sin(np.pi * ti * (1.0 - alpha)) + 4.0 * alpha * ti * np.cos(
                np.pi * ti * (1.0 + alpha)
            )
            den = np.pi * ti * (1.0 - (4.0 * alpha * ti) ** 2)
            h[i] = num / den
    h /= np.sqrt(np.sum(h ** 2))
    return h.astype(np.float32)


def _build_bit_codes(num_bits: int, seed: int, code_len: int = 31) -> List[np.ndarray]:
    rng = np.random.default_rng(seed)
    base_31 = _generate_m_sequence(5, (5, 2), code_len)
    codes: List[np.ndarray] = []
    for idx in range(num_bits):
        mask = rng.choice([-1.0, 1.0], size=code_len).astype(np.float32)
        codes.append((np.roll(base_31, idx * 7) * mask).astype(np.float32))
    return codes


def _build_frame_chips(
    prn127: np.ndarray,
    bit_codes: List[np.ndarray],
    payload_bits: np.ndarray,
) -> np.ndarray:
    chips = np.zeros(config.FRAME_CHIPS, dtype=np.float32)
    chips[: config.FRAME_PREAMBLE_CHIPS] = prn127
    offset = config.FRAME_PREAMBLE_CHIPS + config.FRAME_GUARD_CHIPS
    for bit_idx, bit_val in enumerate(payload_bits):
        bipolar = 1.0 if bit_val > 0 else -1.0
        code = bit_codes[bit_idx]
        start = offset + bit_idx * config.CHIPS_PER_BIT
        chips[start : start + len(code)] = bipolar * code
    return chips


def _shape_chips(chips: np.ndarray, rrc_taps: np.ndarray, scale: float = 1.0) -> np.ndarray:
    sps = config.SAMPLES_PER_CHIP
    delay = (len(rrc_taps) - 1) // 2
    upsampled = np.zeros(len(chips) * sps, dtype=np.complex64)
    upsampled[::sps] = chips * np.sqrt(float(sps))
    padded = np.concatenate([upsampled[-delay:], upsampled, upsampled[:delay]])
    shaped = np.convolve(padded, rrc_taps, mode="valid")[: len(upsampled)]
    rms = np.sqrt(np.mean(np.abs(shaped) ** 2)) + 1e-12
    return (shaped * (scale / rms)).astype(np.complex64)


@dataclass
class BandWaveformSet:
    band: str
    modulation: str
    auth_frame: np.ndarray
    spoof_frame: np.ndarray
    prn_template: np.ndarray
    bit_templates_i: List[np.ndarray]
    bit_templates_q: Optional[List[np.ndarray]]
    auth_bits: np.ndarray


def _build_all_band_waveforms() -> Dict[str, BandWaveformSet]:
    sps = config.SAMPLES_PER_CHIP
    N = config.CHUNK_SIZE
    t_vec = np.arange(N, dtype=np.float64) / float(config.SAMPLE_RATE)

    # Shared PRN and payload codes
    prn_i = _generate_m_sequence(7, (7, 3), 127)
    prn_q = np.roll(_generate_m_sequence(7, (7, 1), 127), 19)
    codes_i = _build_bit_codes(config.FRAME_PAYLOAD_BITS, seed=2026)
    codes_q = _build_bit_codes(config.FRAME_PAYLOAD_BITS, seed=9091)

    auth_bits_i = np.array([1, 0, 1, 0], dtype=np.int8)
    auth_bits_q = np.array([0, 1, 1, 0], dtype=np.int8)
    spoof_bits_i = 1 - auth_bits_i
    spoof_bits_q = 1 - auth_bits_q

    def _make_prn_tpl(prn_seq: np.ndarray, rrc: np.ndarray, sub: Optional[np.ndarray] = None) -> np.ndarray:
        up = np.zeros(config.FRAME_PREAMBLE_CHIPS * sps, dtype=np.complex64)
        up[::sps] = prn_seq * np.sqrt(float(sps))
        sh = np.convolve(up, rrc, mode="same")
        if sub is not None:
            sh = sh * sub[: len(sh)]
        return (sh / (np.linalg.norm(sh) + 1e-12)).astype(np.complex64)

    def _make_bit_tpls(codes: List[np.ndarray], rrc: np.ndarray, sub: Optional[np.ndarray] = None) -> List[np.ndarray]:
        offset_s = (config.FRAME_PREAMBLE_CHIPS + config.FRAME_GUARD_CHIPS) * sps
        tpls = []
        for b_idx, code in enumerate(codes):
            up = np.zeros(len(code) * sps, dtype=np.complex64)
            up[::sps] = code * np.sqrt(float(sps))
            sh = np.convolve(up, rrc, mode="same")
            if sub is not None:
                start = offset_s + b_idx * config.CHIPS_PER_BIT * sps
                sh = sh * sub[start : start + len(sh)]
            sh /= np.linalg.norm(sh) + 1e-12
            tpls.append(sh.astype(np.complex64))
        return tpls

    waveforms: Dict[str, BandWaveformSet] = {}

    # 1. L1 (1575.42 MHz): BPSK(1) DSSS
    rrc_l1 = _rrc_taps(sps, alpha=float(config.GNSS_BANDS["L1"]["rrc_alpha"]), num_taps=33)
    auth_l1 = _shape_chips(_build_frame_chips(prn_i, codes_i, auth_bits_i), rrc_l1, config.SIGNAL_AMPLITUDE)
    spoof_l1 = _shape_chips(_build_frame_chips(prn_i, codes_i, spoof_bits_i), rrc_l1, config.SIGNAL_AMPLITUDE)
    waveforms["L1"] = BandWaveformSet(
        band="L1",
        modulation="BPSK",
        auth_frame=auth_l1,
        spoof_frame=spoof_l1,
        prn_template=_make_prn_tpl(prn_i, rrc_l1),
        bit_templates_i=_make_bit_tpls(codes_i, rrc_l1),
        bit_templates_q=None,
        auth_bits=auth_bits_i,
    )

    # 2. L5 (1176.45 MHz): QPSK (I5 + j*Q5) with wider RRC spectrum
    rrc_l5 = _rrc_taps(sps, alpha=float(config.GNSS_BANDS["L5"]["rrc_alpha"]), num_taps=33)
    i5_auth = _shape_chips(_build_frame_chips(prn_i, codes_i, auth_bits_i), rrc_l5, 1.0)
    q5_auth = _shape_chips(_build_frame_chips(prn_q, codes_q, auth_bits_q), rrc_l5, 1.0)
    auth_l5 = ((i5_auth + 1j * q5_auth) / np.sqrt(2.0) * config.SIGNAL_AMPLITUDE).astype(np.complex64)

    i5_spoof = _shape_chips(_build_frame_chips(prn_i, codes_i, spoof_bits_i), rrc_l5, 1.0)
    q5_spoof = _shape_chips(_build_frame_chips(prn_q, codes_q, spoof_bits_q), rrc_l5, 1.0)
    spoof_l5 = ((i5_spoof + 1j * q5_spoof) / np.sqrt(2.0) * config.SIGNAL_AMPLITUDE).astype(np.complex64)

    prn_l5_i = _make_prn_tpl(prn_i, rrc_l5)
    prn_l5_q = _make_prn_tpl(prn_q, rrc_l5)
    prn_l5 = ((prn_l5_i + 1j * prn_l5_q) / np.sqrt(2.0)).astype(np.complex64)
    prn_l5 /= np.linalg.norm(prn_l5) + 1e-12

    waveforms["L5"] = BandWaveformSet(
        band="L5",
        modulation="QPSK",
        auth_frame=auth_l5,
        spoof_frame=spoof_l5,
        prn_template=prn_l5,
        bit_templates_i=_make_bit_tpls(codes_i, rrc_l5),
        bit_templates_q=_make_bit_tpls(codes_q, rrc_l5),
        auth_bits=np.concatenate([auth_bits_i, auth_bits_q]),
    )

    # 3. S-Band (2492.028 MHz): NavIC BOC split-spectrum subcarrier
    rrc_s = _rrc_taps(sps, alpha=float(config.GNSS_BANDS["S"]["rrc_alpha"]), num_taps=33)
    f_sub = float(config.GNSS_BANDS["S"]["boc_subcarrier_hz"])
    sub = (np.sqrt(2.0) * np.cos(2.0 * np.pi * f_sub * t_vec)).astype(np.complex64)

    auth_s = (_shape_chips(_build_frame_chips(prn_i, codes_i, auth_bits_i), rrc_s, config.SIGNAL_AMPLITUDE) * sub)
    rms_s = np.sqrt(np.mean(np.abs(auth_s) ** 2)) + 1e-12
    auth_s = (auth_s * (config.SIGNAL_AMPLITUDE / rms_s)).astype(np.complex64)

    spoof_s = (_shape_chips(_build_frame_chips(prn_i, codes_i, spoof_bits_i), rrc_s, config.SIGNAL_AMPLITUDE) * sub)
    spoof_s = (spoof_s * (config.SIGNAL_AMPLITUDE / (np.sqrt(np.mean(np.abs(spoof_s) ** 2)) + 1e-12))).astype(np.complex64)

    waveforms["S"] = BandWaveformSet(
        band="S",
        modulation="BOC",
        auth_frame=auth_s,
        spoof_frame=spoof_s,
        prn_template=_make_prn_tpl(prn_i, rrc_s, sub=sub),
        bit_templates_i=_make_bit_tpls(codes_i, rrc_s, sub=sub),
        bit_templates_q=None,
        auth_bits=auth_bits_i,
    )

    return waveforms


BAND_WAVEFORMS: Dict[str, BandWaveformSet] = _build_all_band_waveforms()
PRN_HALF_LEN: int = (config.FRAME_PREAMBLE_CHIPS * config.SAMPLES_PER_CHIP) // 2

# Backward-compatible aliases (default L1)
AUTH_FRAME_WAVEFORM: np.ndarray = BAND_WAVEFORMS["L1"].auth_frame
SPOOF_FRAME_WAVEFORM: np.ndarray = BAND_WAVEFORMS["L1"].spoof_frame
PRN_TEMPLATE: np.ndarray = BAND_WAVEFORMS["L1"].prn_template
AUTH_PAYLOAD_BITS: np.ndarray = BAND_WAVEFORMS["L1"].auth_bits
SPOOF_PAYLOAD_BITS: np.ndarray = 1 - AUTH_PAYLOAD_BITS


# =============================================================================
# 1. FHSSController
# =============================================================================
class FHSSController:
    """Manages synchronized intra-band FHSS hop channels and jammer blacklisting."""

    def __init__(
        self,
        channels_hz: Optional[List[float]] = None,
        dwell_chunks: int = config.FHSS_DWELL_CHUNKS,
        blacklist_ttl_chunks: int = config.FHSS_BLACKLIST_TTL_CHUNKS,
        auto_hop: bool = True,
        telemetry: Optional[TelemetrySnapshot] = None,
    ) -> None:
        self._lock = threading.Lock()
        self.channels_hz: List[float] = list(channels_hz or config.FHSS_CHANNELS_HZ)
        self.dwell_chunks = max(5, int(dwell_chunks))
        self.blacklist_ttl_chunks = max(20, int(blacklist_ttl_chunks))
        self.auto_hop = bool(auto_hop)
        self.telemetry = telemetry

        self._hop_sequence = [0, 3, 1, 4, 2, 5]
        self._seq_pos = 0
        self._current_idx = self._hop_sequence[0] % len(self.channels_hz)
        self._chunk_counter = 0
        self._dwell_counter = 0
        self._blacklist: Dict[int, int] = {}
        self._hop_count = 0
        self._emergency_hops = 0

    def reset(self, start_idx: int = 0) -> None:
        with self._lock:
            self._current_idx = start_idx % len(self.channels_hz)
            self._seq_pos = 0
            self._chunk_counter = 0
            self._dwell_counter = 0
            self._blacklist.clear()
            self._hop_count = 0
            self._emergency_hops = 0
            self._sync_telemetry_locked()

    def _sync_telemetry_locked(self) -> None:
        if self.telemetry is not None:
            with self.telemetry.lock:
                self.telemetry.active_channel_idx = self._current_idx
                self.telemetry.active_channel_hz = self.channels_hz[self._current_idx] if self.auto_hop else 0.0
                self.telemetry.blacklisted_channels = sorted(self._blacklist.keys())
                self.telemetry.hop_count = self._hop_count
                self.telemetry.emergency_hop_count = self._emergency_hops

    def _expire_blacklist_locked(self) -> None:
        expired = [k for k, exp in self._blacklist.items() if self._chunk_counter >= exp]
        for k in expired:
            del self._blacklist[k]

    def _select_next_clean_idx_locked(self) -> int:
        n = len(self.channels_hz)
        for _ in range(n):
            self._seq_pos = (self._seq_pos + 1) % len(self._hop_sequence)
            cand = self._hop_sequence[self._seq_pos] % n
            if cand != self._current_idx and cand not in self._blacklist:
                return cand
        candidates = [i for i in range(n) if i != self._current_idx]
        if not candidates:
            return self._current_idx
        return max(
            candidates,
            key=lambda i: abs(self.channels_hz[i] - self.channels_hz[self._current_idx]),
        )

    def step(self, auto_hop_enabled: Optional[bool] = None) -> Tuple[int, float]:
        """Advance hop timer by one chunk and return (channel_idx, offset_freq_hz)."""
        with self._lock:
            if auto_hop_enabled is not None:
                self.auto_hop = bool(auto_hop_enabled)
            self._chunk_counter += 1
            self._dwell_counter += 1
            self._expire_blacklist_locked()

            if not self.auto_hop:
                # Fixed-carrier GNSS mode centered at band center fc (0 Hz IF offset)
                self._sync_telemetry_locked()
                return self._current_idx, 0.0

            if self._dwell_counter >= self.dwell_chunks:
                next_idx = self._select_next_clean_idx_locked()
                if next_idx != self._current_idx:
                    self._current_idx = next_idx
                    self._hop_count += 1
                self._dwell_counter = 0

            self._sync_telemetry_locked()
            return self._current_idx, self.channels_hz[self._current_idx]

    def get_active_channel(self) -> Tuple[int, float]:
        with self._lock:
            freq = self.channels_hz[self._current_idx] if self.auto_hop else 0.0
            return self._current_idx, freq

    def get_active_freq(self) -> float:
        with self._lock:
            return self.channels_hz[self._current_idx] if self.auto_hop else 0.0

    def force_channel(self, channel_idx: int) -> float:
        with self._lock:
            self._current_idx = channel_idx % len(self.channels_hz)
            self._dwell_counter = 0
            self._sync_telemetry_locked()
            return self.channels_hz[self._current_idx] if self.auto_hop else 0.0

    def report_jammed_channel(self, jammed_freq_hz: float) -> Tuple[bool, float]:
        with self._lock:
            if not self.auto_hop:
                return False, 0.0
            idx = int(np.argmin([abs(ch - jammed_freq_hz) for ch in self.channels_hz]))
            was_blacklisted = idx in self._blacklist
            self._blacklist[idx] = self._chunk_counter + self.blacklist_ttl_chunks

            hopped = False
            if idx == self._current_idx:
                next_idx = self._select_next_clean_idx_locked()
                if next_idx != self._current_idx:
                    self._current_idx = next_idx
                    self._dwell_counter = 0
                    self._hop_count += 1
                    self._emergency_hops += 1
                    hopped = True
                    if self.telemetry is not None:
                        self.telemetry.push_alert(
                            f"FHSS EVASION: Blacklisted Ch{idx} ({self.channels_hz[idx]/1e3:+.0f} kHz) "
                            f"-> Hopped to Ch{next_idx} ({self.channels_hz[next_idx]/1e3:+.0f} kHz)"
                        )
            elif not was_blacklisted and self.telemetry is not None:
                self.telemetry.push_alert(
                    f"FHSS BLACKLIST: Marked Ch{idx} ({self.channels_hz[idx]/1e3:+.0f} kHz) jammed"
                )

            self._sync_telemetry_locked()
            return hopped, self.channels_hz[self._current_idx]


# =============================================================================
# Shared Threat Synthesizer Helper (used by Single-Band & Tri-Band Sources)
# =============================================================================
class _BandSynthesizerState:
    def __init__(self, sample_rate: float, seed: int) -> None:
        self.sample_rate = float(sample_rate)
        self.rng = np.random.default_rng(seed)
        self.tx_phase = 0.0
        self.jam_phase = 0.0
        self.sweep_freq_hz = -110_000.0
        self.sweep_dir = 1.0
        self.spoof_phase = 0.0
        self.spoof_ramp = 0.0
        self.follower_freq_hz = config.DEFAULT_JAMMER_FREQ_HZ
        self.follower_lag_counter = 0

        cutoff_norm = (config.DEFAULT_WIDEBAND_BW_HZ / 2.0) / (self.sample_rate / 2.0)
        self.barrage_taps = sp_signal.firwin(97, min(0.95, cutoff_norm)).astype(np.float32)
        self.barrage_zi = np.zeros(len(self.barrage_taps) - 1, dtype=np.complex64)
        self.n_vec = np.arange(config.CHUNK_SIZE, dtype=np.float64)

    def synthesize(
        self,
        band_name: str,
        f_hop_hz: float,
        jam_on: bool,
        jam_type: int,
        jam_pwr_db: float,
        jam_freq: float,
        jam_follow: bool,
        spoof_on: bool,
        spoof_pwr_db: float,
        spoof_delay: int,
        spoof_doppler: float,
        spoof_phi: float,
        noise_sigma_override: Optional[float] = None,
    ) -> np.ndarray:
        N = config.CHUNK_SIZE
        fs = self.sample_rate
        wf = BAND_WAVEFORMS.get(band_name, BAND_WAVEFORMS["L1"])

        bb = wf.auth_frame.copy()
        if spoof_on:
            self.spoof_ramp = min(1.0, self.spoof_ramp + 0.12)
            spoof_gain = (10.0 ** (spoof_pwr_db / 20.0)) * self.spoof_ramp
            delay = max(1, min(N - 1, spoof_delay))
            spoof_frame = np.roll(wf.spoof_frame, delay)

            w_dop = 2.0 * np.pi * spoof_doppler / fs
            phases = self.spoof_phase + spoof_phi + w_dop * self.n_vec
            self.spoof_phase = float((self.spoof_phase + w_dop * N) % (2.0 * np.pi))
            bb = bb + (spoof_gain * spoof_frame * np.exp(1j * phases)).astype(np.complex64)
        else:
            self.spoof_ramp = 0.0

        w_hop = 2.0 * np.pi * f_hop_hz / fs
        tx_phases = self.tx_phase + w_hop * self.n_vec
        self.tx_phase = float((self.tx_phase + w_hop * N) % (2.0 * np.pi))
        rf = (bb * np.exp(1j * tx_phases)).astype(np.complex64)

        noise_amp = noise_sigma_override if noise_sigma_override is not None else config.NOISE_AMPLITUDE
        sigma = noise_amp / np.sqrt(2.0)
        awgn = (
            self.rng.normal(0.0, sigma, N) + 1j * self.rng.normal(0.0, sigma, N)
        ).astype(np.complex64)
        rf = rf + awgn

        if jam_on and jam_type != config.JAMMER_TYPE_NONE:
            jam_amp = config.SIGNAL_AMPLITUDE * (10.0 ** (jam_pwr_db / 20.0))
            if jam_follow:
                if abs(self.follower_freq_hz - f_hop_hz) > 5000.0:
                    self.follower_lag_counter += 1
                    if self.follower_lag_counter >= 60:
                        self.follower_freq_hz = f_hop_hz
                        self.follower_lag_counter = 0
                else:
                    self.follower_lag_counter = 0
                target_jam_freq = self.follower_freq_hz
            else:
                target_jam_freq = jam_freq
                self.follower_freq_hz = jam_freq
                self.follower_lag_counter = 0

            if jam_type == config.JAMMER_TYPE_TONE:
                w_jam = 2.0 * np.pi * target_jam_freq / fs
                j_phases = self.jam_phase + w_jam * self.n_vec
                self.jam_phase = float((self.jam_phase + w_jam * N) % (2.0 * np.pi))
                rf = rf + (jam_amp * np.exp(1j * j_phases)).astype(np.complex64)

            elif jam_type == config.JAMMER_TYPE_SWEPT:
                sweep_step = config.DEFAULT_JAMMER_SWEEP_RATE_HZ_S * (N / fs)
                f_start = self.sweep_freq_hz
                f_end = f_start + self.sweep_dir * sweep_step
                if f_end > 112_000.0:
                    f_end = 112_000.0
                    self.sweep_dir = -1.0
                elif f_end < -112_000.0:
                    f_end = -112_000.0
                    self.sweep_dir = 1.0
                inst_freqs = np.linspace(f_start, f_end, N, endpoint=False)
                self.sweep_freq_hz = float(f_end)

                dphi = 2.0 * np.pi * inst_freqs / fs
                j_phases = self.jam_phase + np.cumsum(dphi)
                self.jam_phase = float(j_phases[-1] % (2.0 * np.pi))
                rf = rf + (jam_amp * np.exp(1j * j_phases)).astype(np.complex64)

            elif jam_type == config.JAMMER_TYPE_WIDEBAND:
                white = (
                    self.rng.normal(0.0, 1.0 / np.sqrt(2.0), N)
                    + 1j * self.rng.normal(0.0, 1.0 / np.sqrt(2.0), N)
                ).astype(np.complex64)
                bb_barrage, self.barrage_zi = sp_signal.lfilter(
                    self.barrage_taps, [1.0], white, zi=self.barrage_zi
                )
                rms_b = np.sqrt(np.mean(np.abs(bb_barrage) ** 2)) + 1e-12
                bb_barrage = (bb_barrage * (jam_amp / rms_b)).astype(np.complex64)

                w_jam = 2.0 * np.pi * target_jam_freq / fs
                j_phases = self.jam_phase + w_jam * self.n_vec
                self.jam_phase = float((self.jam_phase + w_jam * N) % (2.0 * np.pi))
                rf = rf + (bb_barrage * np.exp(1j * j_phases)).astype(np.complex64)

        return rf


def _threat_hits_band(target_band: str, active_band: str, this_band: str) -> bool:
    if target_band == "ALL":
        return True
    if target_band == "ACTIVE":
        return this_band == active_band
    return this_band == target_band


# =============================================================================
# 2. SignalAndThreatSource (Active Band Pipeline)
# =============================================================================
class SignalAndThreatSource(gr.sync_block):
    """
    Pure-software GNU Radio GNSS RF simulator for the active band (L1 / L5 / S-Band).
    Generates band-accurate modulation (BPSK / QPSK / BOC) + AWGN + Jammer + Spoofer.
    """

    def __init__(
        self,
        threat_config: config.ThreatConfig,
        threat_lock: threading.Lock,
        fhss_controller: FHSSController,
        sample_rate: int = config.SAMPLE_RATE,
        seed: int = 42,
        antenna_poller=None,
    ) -> None:
        super().__init__(
            name="SignalAndThreatSource",
            in_sig=None,
            out_sig=[np.complex64],
        )
        self.set_output_multiple(config.CHUNK_SIZE)

        self.threat_config = threat_config
        self.threat_lock = threat_lock
        self.fhss_controller = fhss_controller
        self.sample_rate = float(sample_rate)
        self.antenna_poller = antenna_poller
        self._synth = _BandSynthesizerState(sample_rate, seed)
        self._key_fhss = pmt.intern("fhss_freq")
        self._key_band = pmt.intern("gnss_band")

    def _generate_chunk(self, out_buf: np.ndarray, abs_offset: int, tag_host=None) -> None:
        host = tag_host if tag_host is not None else self

        with self.threat_lock:
            band = str(self.threat_config.active_band)
            source_mode = str(self.threat_config.source_mode)
            target_band = str(self.threat_config.threat_target_band)
            jam_on = bool(self.threat_config.jammer_enabled) and _threat_hits_band(target_band, band, band)
            jam_type = int(self.threat_config.jammer_type)
            jam_pwr_db = float(self.threat_config.jammer_power_db)
            jam_freq = float(self.threat_config.jammer_freq_hz)
            jam_follow = bool(self.threat_config.jammer_follow_channel)

            spoof_on = bool(self.threat_config.spoofer_enabled) and _threat_hits_band(target_band, band, band)
            spoof_pwr_db = float(self.threat_config.spoofer_power_offset_db)
            spoof_delay = int(self.threat_config.spoofer_delay_samples)
            spoof_doppler = float(self.threat_config.spoofer_doppler_hz)
            spoof_phi = float(self.threat_config.spoofer_phase_rad)
            auto_hop = bool(self.threat_config.fhss_auto_hop)

        noise_override: Optional[float] = None
        if source_mode == config.SOURCE_MODE_LAPTOP_WIFI and self.antenna_poller is not None:
            ant = self.antenna_poller.snapshot()
            iface = ant["iface"]
            if iface.get("connected"):
                live_snr_db = max(2.0, min(32.0, float(iface.get("snr_db", 20.0))))
                # Scale full-band AWGN so in-channel SNR reflects live measured Realtek RSSI/SNR
                ch_ratio = config.CHANNEL_BANDWIDTH_HZ / self.sample_rate
                noise_override = float(
                    config.SIGNAL_AMPLITUDE / np.sqrt(max(1e-6, ch_ratio * (10.0 ** (live_snr_db / 10.0))))
                )
                if ant.get("spoof_suspect") and not spoof_on:
                    spoof_on = True
                if ant.get("interference_suspect") and not jam_on:
                    jam_on = True
                    jam_type = config.JAMMER_TYPE_WIDEBAND
                    jam_pwr_db = 8.0
            else:
                noise_override = config.SIGNAL_AMPLITUDE * 2.5  # Disconnected antenna -> noise only

        _, f_hop = self.fhss_controller.step(auto_hop_enabled=auto_hop)
        host.add_item_tag(0, abs_offset, self._key_fhss, pmt.from_double(float(f_hop)))
        host.add_item_tag(0, abs_offset, self._key_band, pmt.intern(band))

        out_buf[:] = self._synth.synthesize(
            band_name=band,
            f_hop_hz=f_hop,
            jam_on=jam_on,
            jam_type=jam_type,
            jam_pwr_db=jam_pwr_db,
            jam_freq=jam_freq,
            jam_follow=jam_follow,
            spoof_on=spoof_on,
            spoof_pwr_db=spoof_pwr_db,
            spoof_delay=spoof_delay,
            spoof_doppler=spoof_doppler,
            spoof_phi=spoof_phi,
            noise_sigma_override=noise_override,
        )

    def work(self, input_items, output_items) -> int:
        out = output_items[0]
        noutput = len(out)
        n_written = self.nitems_written(0)
        pos = 0
        while pos + config.CHUNK_SIZE <= noutput:
            self._generate_chunk(out[pos : pos + config.CHUNK_SIZE], n_written + pos)
            pos += config.CHUNK_SIZE
        if pos < noutput:
            tmp = np.empty(config.CHUNK_SIZE, dtype=np.complex64)
            self._generate_chunk(tmp, n_written + pos)
            out[pos:] = tmp[: noutput - pos]
        return noutput


# =============================================================================
# 2B. TriBandGNSSSource & TriBandHealthAnalyzer (Simultaneous L1 + L5 + S)
# =============================================================================
class TriBandGNSSSource(gr.sync_block):
    """Simultaneous 3-output GNU Radio source generating L1 (1575.42 MHz),
    L5 (1176.45 MHz), and S-Band (2492.028 MHz) streams in real time."""

    def __init__(
        self,
        threat_config: config.ThreatConfig,
        threat_lock: threading.Lock,
        sample_rate: int = config.SAMPLE_RATE,
    ) -> None:
        super().__init__(
            name="TriBandGNSSSource",
            in_sig=None,
            out_sig=[np.complex64, np.complex64, np.complex64],
        )
        self.set_output_multiple(config.CHUNK_SIZE)
        self.threat_config = threat_config
        self.threat_lock = threat_lock
        self._synths = {
            "L1": _BandSynthesizerState(sample_rate, seed=101),
            "L5": _BandSynthesizerState(sample_rate, seed=202),
            "S": _BandSynthesizerState(sample_rate, seed=303),
        }

    def work(self, input_items, output_items) -> int:
        noutput = len(output_items[0])
        with self.threat_lock:
            active_band = str(self.threat_config.active_band)
            target_band = str(self.threat_config.threat_target_band)
            jam_on = bool(self.threat_config.jammer_enabled)
            jam_type = int(self.threat_config.jammer_type)
            jam_pwr_db = float(self.threat_config.jammer_power_db)
            jam_freq = float(self.threat_config.jammer_freq_hz) if self.threat_config.fhss_auto_hop else 0.0
            spoof_on = bool(self.threat_config.spoofer_enabled)
            spoof_pwr_db = float(self.threat_config.spoofer_power_offset_db)
            spoof_delay = int(self.threat_config.spoofer_delay_samples)
            spoof_doppler = float(self.threat_config.spoofer_doppler_hz)
            spoof_phi = float(self.threat_config.spoofer_phase_rad)

        pos = 0
        while pos + config.CHUNK_SIZE <= noutput:
            for b_idx, b_name in enumerate(config.GNSS_BAND_ORDER):
                hit = _threat_hits_band(target_band, active_band, b_name)
                output_items[b_idx][pos : pos + config.CHUNK_SIZE] = self._synths[b_name].synthesize(
                    band_name=b_name,
                    f_hop_hz=0.0,
                    jam_on=jam_on and hit,
                    jam_type=jam_type,
                    jam_pwr_db=jam_pwr_db,
                    jam_freq=jam_freq if (self.threat_config.fhss_auto_hop and jam_type == config.JAMMER_TYPE_TONE) else 0.0,
                    jam_follow=False,
                    spoof_on=spoof_on and hit,
                    spoof_pwr_db=spoof_pwr_db,
                    spoof_delay=spoof_delay,
                    spoof_doppler=spoof_doppler,
                    spoof_phi=spoof_phi,
                )
            pos += config.CHUNK_SIZE
        if pos < noutput:
            rem = noutput - pos
            for b_idx in range(3):
                output_items[b_idx][pos:] = 0.0
        return noutput


class TriBandHealthAnalyzer(gr.sync_block):
    """Monitors L1, L5, and S-Band streams simultaneously and triggers Auto Band Failover."""

    def __init__(
        self,
        threat_config: config.ThreatConfig,
        threat_lock: threading.Lock,
        telemetry: TelemetrySnapshot,
        sample_rate: int = config.SAMPLE_RATE,
    ) -> None:
        super().__init__(
            name="TriBandHealthAnalyzer",
            in_sig=[np.complex64, np.complex64, np.complex64],
            out_sig=None,
        )
        self.set_output_multiple(config.CHUNK_SIZE)
        self.threat_config = threat_config
        self.threat_lock = threat_lock
        self.telemetry = telemetry
        self.sample_rate = float(sample_rate)

        N = config.CHUNK_SIZE
        self._window = np.hanning(N).astype(np.float64)
        self._psd_norm = float(N * np.sum(self._window ** 2))
        self._freqs = np.fft.fftshift(np.fft.fftfreq(N, d=1.0 / self.sample_rate))
        self._ch_mask = np.abs(self._freqs) <= 28_000.0
        self._clean_ch_power = config.SIGNAL_AMPLITUDE ** 2 + (
            (56_000.0 / self.sample_rate) * (config.NOISE_AMPLITUDE ** 2)
        )
        self._failover_cooldown = 0

    def _analyze_band(self, x: np.ndarray, b_name: str) -> Dict[str, object]:
        N = config.CHUNK_SIZE
        wf = BAND_WAVEFORMS[b_name]
        meta = config.GNSS_BANDS[b_name]

        X = np.fft.fftshift(np.fft.fft(x.astype(np.complex128) * self._window))
        psd_lin = (np.abs(X) ** 2) / self._psd_norm
        psd_db = 10.0 * np.log10(psd_lin + 1e-15)

        noise_bin_est = max(1e-12, float(np.percentile(psd_lin, 20)) / 0.22314)
        noise_bin_db = 10.0 * np.log10(noise_bin_est)
        ch_noise = noise_bin_est * int(np.sum(self._ch_mask))

        # Narrowband spike check
        med_db = float(np.median(psd_db))
        peak_idx = int(np.argmax(psd_db))
        lo = max(0, peak_idx - 26)
        hi = min(N, peak_idx + 27)
        c_lo = max(0, peak_idx - 4)
        c_hi = min(N, peak_idx + 5)
        neigh = np.concatenate([psd_db[lo:c_lo], psd_db[c_hi:hi]])
        nb_jam = len(neigh) >= 6 and (psd_db[peak_idx] - float(np.median(neigh))) >= config.JAM_TONE_PROMINENCE_DB

        # Wideband excess check (median bin floor above thermal noise)
        ch_pwr = float(np.sum(psd_lin[self._ch_mask]))
        ch_med_db = float(np.median(psd_db[self._ch_mask]))
        wb_jam = (ch_med_db - noise_bin_db) >= 5.5 and (
            10.0 * np.log10((ch_pwr + 1e-15) / self._clean_ch_power)
        ) >= config.JAM_WIDEBAND_EXCESS_DB

        # Quick dual-peak check on PRN preamble
        corr = np.abs(sp_signal.fftconvolve(x, np.conj(wf.prn_template[::-1]), mode="valid"))
        max_c = float(np.max(corr)) + 1e-12
        cn = corr / max_c
        i1 = int(np.argmax(cn))
        cn[max(0, i1 - 10) : min(len(cn), i1 + 11)] = 0.0
        r2 = float(np.max(cn)) if len(cn) > 0 else 0.0
        spoof_flag = 1 if r2 >= config.SPOOF_DUAL_PEAK_RATIO else 0

        excess = max(0.0, ch_pwr - self._clean_ch_power) if (nb_jam or wb_jam) else 0.0
        snr_db = float(np.clip(10.0 * np.log10((config.SIGNAL_AMPLITUDE ** 2) / (ch_noise + excess)), -25.0, 35.0))
        cn0_dbhz = snr_db + float(meta["cn0_offset_db"])

        jam_flag = 1 if (nb_jam or wb_jam) else 0
        j_kind = "WIDEBAND" if wb_jam else ("NARROWBAND" if nb_jam else "NONE")
        return {
            "name": b_name,
            "freq_hz": float(meta["center_freq_hz"]),
            "modulation": str(meta["modulation"]),
            "snr_db": snr_db,
            "cn0_dbhz": cn0_dbhz,
            "jamming_flag": jam_flag,
            "jammer_kind": j_kind,
            "spoofing_flag": spoof_flag,
        }

    def work(self, input_items, output_items) -> int:
        n = len(input_items[0])
        pos = 0
        while pos + config.CHUNK_SIZE <= n:
            health = {}
            for b_idx, b_name in enumerate(config.GNSS_BAND_ORDER):
                health[b_name] = self._analyze_band(input_items[b_idx][pos : pos + config.CHUNK_SIZE], b_name)

            with self.threat_lock:
                active_b = str(self.threat_config.active_band)
                failover_on = bool(self.threat_config.auto_band_failover)
                anti_jam_on = bool(self.threat_config.anti_jam_enabled)
                target_b = str(self.threat_config.threat_target_band)

            if self._failover_cooldown > 0:
                self._failover_cooldown -= 1

            # Fail over to cleanest unjammed GNSS band when active band is jammed & target isn't chasing ACTIVE
            cur_h = health[active_b]
            if (
                failover_on
                and anti_jam_on
                and self._failover_cooldown == 0
                and target_b != "ACTIVE"
                and cur_h["jamming_flag"] == 1
                and cur_h["jammer_kind"] == "WIDEBAND"
            ):
                clean_cands = [
                    b for b in config.GNSS_BAND_ORDER
                    if b != active_b and health[b]["jamming_flag"] == 0
                ]
                if clean_cands:
                    best_b = max(clean_cands, key=lambda b: float(health[b]["snr_db"]))
                    with self.threat_lock:
                        self.threat_config.active_band = best_b
                    self._failover_cooldown = 40
                    with self.telemetry.lock:
                        self.telemetry.band_failover_count += 1
                        self.telemetry.push_alert(
                            f"BAND FAILOVER: {active_b} jammed -> switched to {best_b} "
                            f"({config.GNSS_BANDS[best_b]['center_freq_hz']/1e6:.3f} MHz)"
                        )

            with self.telemetry.lock:
                self.telemetry.band_health = health
                cur_band = str(self.threat_config.active_band)
                meta = config.GNSS_BANDS[cur_band]
                self.telemetry.active_band = cur_band
                self.telemetry.active_band_freq_hz = float(meta["center_freq_hz"])
                self.telemetry.active_modulation = str(meta["modulation"])
                self.telemetry.cn0_dbhz = float(self.telemetry.snr_db + float(meta["cn0_offset_db"]))

            pos += config.CHUNK_SIZE
        return n


# =============================================================================
# 3. JammingDetectorAndMitigator
# =============================================================================
class JammingDetectorAndMitigator(gr.sync_block):
    """
    Real-time FFT/PSD jamming detector and dual-mode mitigator:
      - Narrowband CW / Swept tones: sliding local-median prominence peak detector +
        parabolic frequency interpolation + adaptive complex IIR notch excision.
      - Wideband / Barrage noise: broadband floor rise detector (excluding narrowband bins) ->
        commands FHSSController to blacklist jammed channel and hop cleanly.
    """

    def __init__(
        self,
        threat_config: config.ThreatConfig,
        threat_lock: threading.Lock,
        fhss_controller: FHSSController,
        telemetry: TelemetrySnapshot,
        sample_rate: int = config.SAMPLE_RATE,
    ) -> None:
        super().__init__(
            name="JammingDetectorAndMitigator",
            in_sig=[np.complex64],
            out_sig=[np.complex64],
        )
        self.set_output_multiple(config.CHUNK_SIZE)

        self.threat_config = threat_config
        self.threat_lock = threat_lock
        self.fhss_controller = fhss_controller
        self.telemetry = telemetry
        self.sample_rate = float(sample_rate)

        N = config.CHUNK_SIZE
        self._window = np.hanning(N).astype(np.float64)
        self._psd_norm = float(N * np.sum(self._window ** 2))
        self._freqs = np.fft.fftshift(np.fft.fftfreq(N, d=1.0 / self.sample_rate))
        self._key_fhss = pmt.intern("fhss_freq")
        self._key_band = pmt.intern("gnss_band")

        self._ch_half_bw = config.CHANNEL_BANDWIDTH_HZ / 2.0
        self._ch_bin_count = int(np.sum(np.abs(self._freqs) <= self._ch_half_bw))
        self._notch_states: List[Tuple[float, np.ndarray]] = [
            (0.0, np.zeros(1, dtype=np.complex128))
            for _ in range(config.JAM_MAX_NOTCHES)
        ]
        self._clean_ch_power = config.SIGNAL_AMPLITUDE ** 2 + (
            (config.CHANNEL_BANDWIDTH_HZ / self.sample_rate) * (config.NOISE_AMPLITUDE ** 2)
        )
        self._smoothed_mit_snr_db: Optional[float] = None

    def _compute_psd(self, x: np.ndarray) -> Tuple[np.ndarray, np.ndarray]:
        X = np.fft.fftshift(np.fft.fft(x.astype(np.complex128) * self._window))
        psd_lin = (np.abs(X) ** 2) / self._psd_norm
        psd_db = 10.0 * np.log10(psd_lin + 1e-15)
        return psd_lin, psd_db

    def _find_narrowband_peaks(self, psd_lin: np.ndarray, psd_db: np.ndarray) -> List[float]:
        N = len(psd_db)
        noise_bin_est = max(1e-12, float(np.percentile(psd_lin, 25)) / 0.28768)
        noise_bin_db = 10.0 * np.log10(noise_bin_est)

        candidates = np.where(psd_db > noise_bin_db + 14.0)[0]
        if len(candidates) == 0:
            return []

        detected_freqs: List[float] = []
        used_mask = np.zeros(N, dtype=bool)
        order = candidates[np.argsort(psd_db[candidates])[::-1]]
        for idx in order:
            if used_mask[idx]:
                continue
            lo = max(0, idx - 26)
            hi = min(N, idx + 27)
            core_lo = max(0, idx - 4)
            core_hi = min(N, idx + 5)

            neigh = np.concatenate([psd_db[lo:core_lo], psd_db[core_hi:hi]])
            if len(neigh) < 6:
                continue
            local_med_db = float(np.median(neigh))
            prominence_db = float(psd_db[idx] - local_med_db)
            if prominence_db >= config.JAM_TONE_PROMINENCE_DB:
                delta = 0.0
                if 0 < idx < N - 1:
                    y0, y1, y2 = psd_db[idx - 1], psd_db[idx], psd_db[idx + 1]
                    denom = y0 - 2.0 * y1 + y2
                    if abs(denom) > 1e-9:
                        delta = float(np.clip(0.5 * (y0 - y2) / denom, -0.5, 0.5))
                df = self.sample_rate / N
                freq_est = float(self._freqs[idx] + delta * df)
                detected_freqs.append(freq_est)
                used_mask[max(0, idx - 8) : min(N, idx + 9)] = True
                if len(detected_freqs) >= config.JAM_MAX_NOTCHES:
                    break
        return detected_freqs

    def _apply_complex_notch(self, x: np.ndarray, freq_hz: float, slot: int) -> np.ndarray:
        w0 = 2.0 * np.pi * freq_hz / self.sample_rate
        r = config.JAM_NOTCH_R
        ejw = np.exp(1j * w0)
        gain = (1.0 + r) / 2.0
        b = np.array([gain, -gain * ejw], dtype=np.complex128)
        a = np.array([1.0, -r * ejw], dtype=np.complex128)

        prev_f, zi = self._notch_states[slot]
        if abs(prev_f - freq_hz) > 2500.0:
            zi = np.zeros(1, dtype=np.complex128)
        y, new_zi = sp_signal.lfilter(b, a, x.astype(np.complex128), zi=zi)
        self._notch_states[slot] = (freq_hz, new_zi)
        return y.astype(np.complex64)

    def _is_wideband_channel(
        self,
        psd_arr: np.ndarray,
        psd_db_arr: np.ndarray,
        ch_freq: float,
        noise_per_bin: float,
        exclude_tone_freqs: List[float],
        spoof_active: bool,
        band_name: str,
    ) -> Tuple[bool, float]:
        ch_m = np.abs(self._freqs - ch_freq) <= self._ch_half_bw
        p_ch_full = float(np.sum(psd_arr[ch_m]))

        # Mask out narrowband spikes (+/- 3 kHz) so CW tones never masquerade as wideband
        nb_excl = np.zeros(len(self._freqs), dtype=bool)
        for nf in exclude_tone_freqs:
            nb_excl |= np.abs(self._freqs - nf) <= 3000.0

        eval_m = ch_m & (~nb_excl)
        if int(np.sum(eval_m)) < 16:
            return False, p_ch_full

        p_ch_non_tone = float(np.sum(psd_arr[eval_m]))
        ex_db = 10.0 * np.log10((p_ch_non_tone + 1e-15) / self._clean_ch_power)
        ch_p75_db = float(np.percentile(psd_db_arr[eval_m], 75))
        noise_bin_db = 10.0 * np.log10(max(1e-12, noise_per_bin))

        # Check skirt excess outside RRC mainlobe when spoofer could raise in-band floor
        sk_lo = 21_500.0 if band_name == "L1" else (27_500.0 if band_name == "L5" else 31_000.0)
        sk_hi = sk_lo + 4_500.0
        sk_m = (np.abs(self._freqs - ch_freq) >= sk_lo) & (np.abs(self._freqs - ch_freq) <= sk_hi)
        p_sk = float(np.sum(psd_arr[sk_m]))
        sk_noise = max(1e-9, noise_per_bin * max(1, int(np.sum(sk_m))))
        sk_ex_db = 10.0 * np.log10((p_sk + 1e-15) / sk_noise)

        # Wideband barrage noise raises the flat 75th-percentile floor well above thermal noise
        broadband_floor_raised = (ch_p75_db - noise_bin_db) >= 5.5
        is_wb = (
            ex_db >= config.JAM_WIDEBAND_EXCESS_DB
            and broadband_floor_raised
            and (sk_ex_db >= 6.0 or not spoof_active)
        )
        return is_wb, p_ch_full

    def _process_chunk(self, x: np.ndarray, abs_offset: int) -> np.ndarray:
        tags_f = self.get_tags_in_range(0, abs_offset, abs_offset + len(x), self._key_fhss)
        tags_b = self.get_tags_in_range(0, abs_offset, abs_offset + len(x), self._key_band)
        active_freq = (
            pmt.to_double(tags_f[-1].value)
            if tags_f
            else self.fhss_controller.get_active_freq()
        )
        with self.threat_lock:
            anti_jam_on = bool(self.threat_config.anti_jam_enabled)
            anti_spoof_on = bool(self.threat_config.anti_spoof_enabled)
            cur_band = str(pmt.symbol_to_string(tags_b[-1].value)) if tags_b else str(self.threat_config.active_band)
            source_mode = str(self.threat_config.source_mode)

        psd_lin, psd_db = self._compute_psd(x)
        noise_bin_est = max(1e-12, float(np.percentile(psd_lin, 25)) / 0.28768)
        ch_noise_est = max(1e-9, noise_bin_est * self._ch_bin_count)

        active_mask = np.abs(self._freqs - active_freq) <= self._ch_half_bw
        raw_ch_power = float(np.sum(psd_lin[active_mask]))
        raw_excess = max(0.0, raw_ch_power - self._clean_ch_power)
        raw_snr_db = float(
            np.clip(10.0 * np.log10((config.SIGNAL_AMPLITUDE ** 2) / (ch_noise_est + raw_excess)), -25.0, 35.0)
        )

        narrow_freqs = self._find_narrowband_peaks(psd_lin, psd_db)

        y = x
        notch_used = False
        if anti_jam_on and narrow_freqs:
            for slot, nf in enumerate(narrow_freqs):
                y = self._apply_complex_notch(y, nf, slot)
            notch_used = True
        else:
            for slot in range(config.JAM_MAX_NOTCHES):
                self._notch_states[slot] = (0.0, np.zeros(1, dtype=np.complex128))

        if notch_used:
            mit_psd_lin, mit_psd_db = self._compute_psd(y)
            mit_noise_bin = max(1e-12, float(np.percentile(mit_psd_lin, 25)) / 0.28768)
            mit_noise_est = max(1e-9, mit_noise_bin * self._ch_bin_count)
        else:
            mit_psd_lin = psd_lin
            mit_psd_db = psd_db
            mit_noise_bin = noise_bin_est
            mit_noise_est = ch_noise_est

        with self.telemetry.lock:
            spoof_currently_active = self.telemetry.spoofing_flag == 1
            spoof_ratio_pwr = self.telemetry.spoof_to_auth_power_ratio
            spoof_pwr_db = self.telemetry.spoof_power_jump_db

        excl = [] if notch_used else narrow_freqs
        wideband_in_active, mit_ch_power = self._is_wideband_channel(
            mit_psd_lin, mit_psd_db, active_freq, mit_noise_bin, excl, spoof_currently_active, cur_band
        )
        if wideband_in_active and anti_jam_on:
            self.fhss_controller.report_jammed_channel(active_freq)

        wideband_any = False
        scan_freqs = self.fhss_controller.channels_hz if self.fhss_controller.auto_hop else [0.0]
        for ch_freq in scan_freqs:
            wb_ch, _ = self._is_wideband_channel(
                psd_lin, psd_db, ch_freq, noise_bin_est, narrow_freqs, spoof_currently_active, cur_band
            )
            if wb_ch:
                wideband_any = True
                break

        effective_mit_ch_power = mit_ch_power
        if spoof_currently_active and anti_spoof_on and not wideband_in_active:
            ratio_from_jump = max(0.0, 10.0 ** (max(0.0, spoof_pwr_db) / 10.0) - 1.0)
            est_ratio = max(ratio_from_jump, spoof_ratio_pwr)
            if est_ratio > 0.0:
                sp_excess = (config.SIGNAL_AMPLITUDE ** 2) * est_ratio
                effective_mit_ch_power = max(self._clean_ch_power, mit_ch_power - sp_excess)

        mit_excess = max(0.0, effective_mit_ch_power - self._clean_ch_power)
        inst_mit_snr_db = float(
            np.clip(10.0 * np.log10((config.SIGNAL_AMPLITUDE ** 2) / (mit_noise_est + mit_excess)), -25.0, 35.0)
        )
        if self._smoothed_mit_snr_db is None or abs(inst_mit_snr_db - self._smoothed_mit_snr_db) > 12.0:
            self._smoothed_mit_snr_db = inst_mit_snr_db
        else:
            self._smoothed_mit_snr_db = 0.70 * self._smoothed_mit_snr_db + 0.30 * inst_mit_snr_db
        mit_snr_db = float(self._smoothed_mit_snr_db)

        jam_detected = bool(narrow_freqs or wideband_in_active or wideband_any)
        if wideband_in_active or wideband_any:
            jam_kind = "WIDEBAND"
        elif narrow_freqs:
            jam_kind = "NARROWBAND"
        else:
            jam_kind = "NONE"

        band_meta = config.GNSS_BANDS.get(cur_band, config.GNSS_BANDS["L1"])
        snr_out = mit_snr_db if anti_jam_on else raw_snr_db
        cn0_out = snr_out + float(band_meta["cn0_offset_db"])

        with self.telemetry.lock:
            self.telemetry.active_band = cur_band
            self.telemetry.active_band_freq_hz = float(band_meta["center_freq_hz"])
            self.telemetry.active_modulation = str(band_meta["modulation"])
            self.telemetry.source_mode = source_mode
            self.telemetry.raw_snr_db = raw_snr_db
            self.telemetry.snr_db = snr_out
            self.telemetry.cn0_dbhz = cn0_out
            self.telemetry.jamming_flag = 1 if jam_detected else 0
            self.telemetry.jammer_kind_detected = jam_kind
            self.telemetry.notch_active = notch_used
            self.telemetry.notch_freqs_hz = narrow_freqs if notch_used else []
            self.telemetry.mitigation_active = bool(
                (anti_jam_on and (notch_used or len(self.telemetry.blacklisted_channels) > 0))
                or (anti_spoof_on and self.telemetry.spoofing_flag == 1)
            )
            if self.telemetry.jamming_flag == 1 and self.telemetry._last_jam_state == 0:
                desc = (
                    f"{jam_kind} @ {narrow_freqs[0]/1e3:+.1f} kHz"
                    if narrow_freqs
                    else f"{jam_kind} in {cur_band} ({band_meta['center_freq_hz']/1e6:.3f} MHz)"
                )
                self.telemetry.push_alert(f"JAMMING DETECTED: {desc}")
            elif self.telemetry.jamming_flag == 0 and self.telemetry._last_jam_state == 1:
                self.telemetry.push_alert(f"JAMMING CLEARED: {cur_band} spectrum nominal")
            self.telemetry._last_jam_state = self.telemetry.jamming_flag

        return y

    def work(self, input_items, output_items) -> int:
        inp = input_items[0]
        out = output_items[0]
        n = len(out)
        n_read = self.nitems_read(0)
        pos = 0
        while pos + config.CHUNK_SIZE <= n:
            out[pos : pos + config.CHUNK_SIZE] = self._process_chunk(
                inp[pos : pos + config.CHUNK_SIZE],
                n_read + pos,
            )
            pos += config.CHUNK_SIZE
        if pos < n:
            out[pos:] = inp[pos:]
        return n


# =============================================================================
# 4. FHSSDownconverter
# =============================================================================
class FHSSDownconverter(gr.sync_block):
    """
    Tag-synchronized FHSS channel downconverter and wideband-capable LPF (+/- 34 kHz),
    passing L1 BPSK, L5 QPSK, and S-Band BOC split lobes cleanly to baseband.
    """

    def __init__(
        self,
        fhss_controller: FHSSController,
        sample_rate: int = config.SAMPLE_RATE,
    ) -> None:
        super().__init__(
            name="FHSSDownconverter",
            in_sig=[np.complex64],
            out_sig=[np.complex64],
        )
        self.set_output_multiple(config.CHUNK_SIZE)
        self.fhss_controller = fhss_controller
        self.sample_rate = float(sample_rate)
        self._key_fhss = pmt.intern("fhss_freq")
        self._rx_phase = 0.0
        self._n = np.arange(config.CHUNK_SIZE, dtype=np.float64)

        cutoff_norm = 34_000.0 / (self.sample_rate / 2.0)
        self._lpf_taps = sp_signal.firwin(49, min(0.95, cutoff_norm)).astype(np.float32)
        self._lpf_zi = np.zeros(len(self._lpf_taps) - 1, dtype=np.complex64)

    def _downconvert_chunk(self, x: np.ndarray, abs_offset: int) -> np.ndarray:
        tags = self.get_tags_in_range(0, abs_offset, abs_offset + len(x), self._key_fhss)
        f_hop = (
            pmt.to_double(tags[-1].value)
            if tags
            else self.fhss_controller.get_active_freq()
        )
        w = 2.0 * np.pi * f_hop / self.sample_rate
        phases = self._rx_phase - w * self._n
        self._rx_phase = float((self._rx_phase - w * len(x)) % (2.0 * np.pi))
        mixed = (x * np.exp(1j * phases)).astype(np.complex64)
        filtered, self._lpf_zi = sp_signal.lfilter(
            self._lpf_taps, [1.0], mixed, zi=self._lpf_zi
        )
        return filtered.astype(np.complex64)

    def work(self, input_items, output_items) -> int:
        inp = input_items[0]
        out = output_items[0]
        n = len(out)
        n_read = self.nitems_read(0)
        pos = 0
        while pos + config.CHUNK_SIZE <= n:
            out[pos : pos + config.CHUNK_SIZE] = self._downconvert_chunk(
                inp[pos : pos + config.CHUNK_SIZE],
                n_read + pos,
            )
            pos += config.CHUNK_SIZE
        if pos < n:
            out[pos:] = inp[pos:]
        return n


# =============================================================================
# 5. SpoofingDetector
# =============================================================================
class SpoofingDetector(gr.sync_block):
    """
    Band-aware GNSS/DSSS Anti-Spoofing Detector & Authentic-Peak Selector.
    Monitors C/N0 power jumps, PRN cross-correlation dual-peak distortion,
    and split-preamble Doppler/phase discontinuity.
    """

    def __init__(
        self,
        threat_config: config.ThreatConfig,
        threat_lock: threading.Lock,
        telemetry: TelemetrySnapshot,
        sample_rate: int = config.SAMPLE_RATE,
    ) -> None:
        super().__init__(
            name="SpoofingDetector",
            in_sig=[np.complex64],
            out_sig=[np.complex64, np.float32, np.float32],
        )
        self.set_output_multiple(config.CHUNK_SIZE)

        self.threat_config = threat_config
        self.threat_lock = threat_lock
        self.telemetry = telemetry
        self.sample_rate = float(sample_rate)

        self._prev_chunk = np.zeros(config.CHUNK_SIZE, dtype=np.complex64)
        self._prev_band = "L1"
        self._has_prev = False

        self._nominal_power_db = 10.0 * np.log10(config.SIGNAL_AMPLITUDE ** 2)
        self._baseline_power_db = self._nominal_power_db
        self._baseline_initialized = False

        prn_len = len(BAND_WAVEFORMS["L1"].prn_template)
        self._split_dt = (prn_len / 2.0) / self.sample_rate

        self._key_band = pmt.intern("gnss_band")
        self._key_auth_idx = pmt.intern("auth_peak_idx")
        self._key_auth_doppler = pmt.intern("auth_doppler_hz")
        self._key_spoof_flag = pmt.intern("spoof_flag")

    def _estimate_peak_doppler(self, buf: np.ndarray, start_idx: int, prn_tpl: np.ndarray) -> float:
        seg = buf[start_idx : start_idx + len(prn_tpl)]
        if len(seg) < len(prn_tpl):
            return 0.0
        c1 = np.vdot(prn_tpl[:PRN_HALF_LEN], seg[:PRN_HALF_LEN])
        c2 = np.vdot(prn_tpl[PRN_HALF_LEN:], seg[PRN_HALF_LEN:])
        dphi = float(np.angle(c2 * np.conj(c1)))
        return dphi / (2.0 * np.pi * self._split_dt)

    def _process_chunk(
        self,
        curr: np.ndarray,
        abs_offset: int,
        tag_host=None,
    ) -> Tuple[np.ndarray, np.ndarray, np.ndarray]:
        N = config.CHUNK_SIZE
        host = tag_host if tag_host is not None else self

        tags_b = host.get_tags_in_range(0, abs_offset, abs_offset + N, self._key_band)
        with self.threat_lock:
            anti_spoof_on = bool(self.threat_config.anti_spoof_enabled)
            curr_band = str(pmt.symbol_to_string(tags_b[-1].value)) if tags_b else str(self.threat_config.active_band)

        if not self._has_prev:
            self._prev_chunk = curr.copy()
            self._prev_band = curr_band
            self._has_prev = True
            host.add_item_tag(0, abs_offset, self._key_band, pmt.intern(curr_band))
            host.add_item_tag(0, abs_offset, self._key_auth_idx, pmt.from_long(0))
            host.add_item_tag(0, abs_offset, self._key_auth_doppler, pmt.from_double(0.0))
            host.add_item_tag(0, abs_offset, self._key_spoof_flag, pmt.from_long(0))
            return np.zeros(N, dtype=np.complex64), np.zeros(N, dtype=np.float32), np.zeros(N, dtype=np.float32)

        band_eval = self._prev_band
        wf = BAND_WAVEFORMS.get(band_eval, BAND_WAVEFORMS["L1"])
        prn_tpl = wf.prn_template

        buf = np.concatenate([self._prev_chunk, curr])
        corr_full = sp_signal.fftconvolve(buf, np.conj(prn_tpl[::-1]), mode="valid")
        corr_search = corr_full[:N]
        corr_mag = np.abs(corr_search)
        max_mag = float(np.max(corr_mag)) + 1e-12
        corr_norm = (corr_mag / max_mag).astype(np.float32)

        idx1 = int(np.argmax(corr_mag))
        dop1 = self._estimate_peak_doppler(buf, idx1, prn_tpl)

        guard = config.SAMPLES_PER_CHIP + 2
        masked = corr_norm.copy()
        for off in range(-guard, guard + 1):
            masked[(idx1 + off) % N] = 0.0
        idx2 = int(np.argmax(masked))
        r2 = float(masked[idx2])
        dop2 = self._estimate_peak_doppler(buf, idx2, prn_tpl)

        sep = min(abs(idx1 - idx2), N - abs(idx1 - idx2))
        dual_peak_detected = (
            r2 >= config.SPOOF_DUAL_PEAK_RATIO and sep >= config.SPOOF_MIN_PEAK_SEP_SAMPLES
        )

        ch_pwr_db = float(10.0 * np.log10(np.mean(np.abs(self._prev_chunk) ** 2) + 1e-12))
        with self.telemetry.lock:
            jam_active = self.telemetry.jamming_flag == 1

        if not self._baseline_initialized:
            self._baseline_power_db = min(ch_pwr_db, self._nominal_power_db + 0.5)
            self._baseline_initialized = True

        power_jump_db = max(
            ch_pwr_db - self._baseline_power_db,
            ch_pwr_db - self._nominal_power_db,
        )
        power_jump_flag = (power_jump_db >= config.SPOOF_POWER_JUMP_DB) and (not jam_active or dual_peak_detected)

        dop_diff = abs(dop1 - dop2) if dual_peak_detected else abs(dop1)
        doppler_flag = (
            (abs(dop1) >= config.SPOOF_DOPPLER_JUMP_HZ)
            or (dual_peak_detected and dop_diff >= config.SPOOF_DOPPLER_JUMP_HZ)
        )

        s_dual = min(1.0, max(0.0, (r2 - 0.20) / 0.35)) if dual_peak_detected else 0.0
        s_pwr = min(1.0, max(0.0, power_jump_db / 5.0)) if power_jump_flag else 0.0
        s_dop = min(1.0, max(0.0, dop_diff / 35.0)) if doppler_flag else 0.0

        confidence = float(np.clip(0.45 * s_dual + 0.30 * s_pwr + 0.25 * s_dop, 0.0, 1.0))
        spoof_detected = (
            (confidence >= config.SPOOF_CONFIDENCE_THRESHOLD)
            or (dual_peak_detected and (power_jump_flag or doppler_flag))
        )

        if not spoof_detected and not jam_active:
            self._baseline_power_db = 0.95 * self._baseline_power_db + 0.05 * ch_pwr_db

        if spoof_detected and anti_spoof_on and dual_peak_detected:
            if abs(abs(dop1) - abs(dop2)) >= 8.0:
                if abs(dop2) <= abs(dop1):
                    auth_idx, auth_dop, spoof_idx = idx2, dop2, idx1
                else:
                    auth_idx, auth_dop, spoof_idx = idx1, dop1, idx2
            elif power_jump_db > 1.8:
                auth_idx, auth_dop, spoof_idx = idx2, dop2, idx1
            else:
                auth_idx, auth_dop, spoof_idx = idx1, dop1, idx2
            auth_mag = float(corr_mag[auth_idx]) + 1e-12
            spoof_mag = float(corr_mag[spoof_idx])
            spoof_ratio_pwr = (spoof_mag / auth_mag) ** 2
        else:
            auth_idx, auth_dop = idx1, dop1
            spoof_ratio_pwr = 0.0

        host.add_item_tag(0, abs_offset, self._key_band, pmt.intern(band_eval))
        host.add_item_tag(0, abs_offset, self._key_auth_idx, pmt.from_long(int(auth_idx)))
        host.add_item_tag(0, abs_offset, self._key_auth_doppler, pmt.from_double(float(auth_dop)))
        host.add_item_tag(0, abs_offset, self._key_spoof_flag, pmt.from_long(1 if spoof_detected else 0))

        with self.telemetry.lock:
            self.telemetry.spoofing_flag = 1 if spoof_detected else 0
            self.telemetry.spoof_confidence = confidence
            self.telemetry.spoof_power_jump_db = float(power_jump_db)
            self.telemetry.spoof_dual_peak_ratio = float(r2)
            self.telemetry.spoof_doppler_hz = float(dop_diff if dual_peak_detected else dop1)
            self.telemetry.spoof_to_auth_power_ratio = float(spoof_ratio_pwr)
            if spoof_detected and anti_spoof_on:
                self.telemetry.rejected_spoof_frames += 1
            if self.telemetry.spoofing_flag == 1 and self.telemetry._last_spoof_state == 0:
                self.telemetry.push_alert(
                    f"SPOOFING DETECTED ({band_eval}): conf={confidence:.2f}, dual_peak={r2:.2f}, "
                    f"dP={power_jump_db:+.1f} dB, dF={self.telemetry.spoof_doppler_hz:.1f} Hz"
                )
            elif self.telemetry.spoofing_flag == 0 and self.telemetry._last_spoof_state == 1:
                self.telemetry.push_alert(f"SPOOFING CLEARED ({band_eval}): Single correlation peak restored")
            self.telemetry._last_spoof_state = self.telemetry.spoofing_flag

        out_bb = self._prev_chunk.copy()
        self._prev_chunk = curr.copy()
        self._prev_band = curr_band
        conf_stream = np.full(N, confidence, dtype=np.float32)
        return out_bb, corr_norm, conf_stream

    def work(self, input_items, output_items) -> int:
        inp = input_items[0]
        out_bb = output_items[0]
        out_corr = output_items[1]
        out_conf = output_items[2]
        n = len(out_bb)
        n_read = self.nitems_read(0)
        pos = 0
        while pos + config.CHUNK_SIZE <= n:
            bb, corr, conf = self._process_chunk(
                inp[pos : pos + config.CHUNK_SIZE],
                n_read + pos,
            )
            out_bb[pos : pos + config.CHUNK_SIZE] = bb
            out_corr[pos : pos + config.CHUNK_SIZE] = corr
            out_conf[pos : pos + config.CHUNK_SIZE] = conf
            pos += config.CHUNK_SIZE
        if pos < n:
            out_bb[pos:] = inp[pos:]
            out_corr[pos:] = 0.0
            out_conf[pos:] = 0.0
        return n


# =============================================================================
# 6. DemodulatorAndMetrics (Band-Aware BPSK / QPSK / BOC)
# =============================================================================
class DemodulatorAndMetrics(gr.sync_block):
    """
    Band-aware DSSS despreader supporting:
      - L1 BPSK(1)
      - L5 QPSK(10) I5 + Q5
      - S-Band NavIC BOC
    """

    def __init__(
        self,
        telemetry: TelemetrySnapshot,
        sample_rate: int = config.SAMPLE_RATE,
    ) -> None:
        super().__init__(
            name="DemodulatorAndMetrics",
            in_sig=[np.complex64],
            out_sig=[np.complex64],
        )
        self.set_output_multiple(config.CHUNK_SIZE)
        self.telemetry = telemetry
        self.sample_rate = float(sample_rate)

        self._prev_chunk = np.zeros(config.CHUNK_SIZE, dtype=np.complex64)
        self._prev_auth_idx = 0
        self._prev_auth_doppler = 0.0
        self._prev_band = "L1"
        self._has_prev = False

        self._key_band = pmt.intern("gnss_band")
        self._key_auth_idx = pmt.intern("auth_peak_idx")
        self._key_auth_doppler = pmt.intern("auth_doppler_hz")

    def _demod_chunk(self, curr: np.ndarray, abs_offset: int, tag_host=None) -> np.ndarray:
        N = config.CHUNK_SIZE
        host = tag_host if tag_host is not None else self
        tags_b = host.get_tags_in_range(0, abs_offset, abs_offset + N, self._key_band)
        tags_idx = host.get_tags_in_range(0, abs_offset, abs_offset + N, self._key_auth_idx)
        tags_dop = host.get_tags_in_range(0, abs_offset, abs_offset + N, self._key_auth_doppler)

        curr_band = str(pmt.symbol_to_string(tags_b[-1].value)) if tags_b else self._prev_band
        auth_idx = int(pmt.to_long(tags_idx[-1].value)) if tags_idx else 0
        auth_dop = float(pmt.to_double(tags_dop[-1].value)) if tags_dop else 0.0

        if not self._has_prev:
            self._prev_chunk = curr.copy()
            self._prev_band = curr_band
            self._prev_auth_idx = auth_idx
            self._prev_auth_doppler = auth_dop
            self._has_prev = True
            return np.zeros(N, dtype=np.complex64)

        wf = BAND_WAVEFORMS.get(self._prev_band, BAND_WAVEFORMS["L1"])
        buf = np.concatenate([self._prev_chunk, curr])
        idx = max(0, min(N - 1, self._prev_auth_idx))
        frame = buf[idx : idx + N].copy()

        if abs(self._prev_auth_doppler) > 0.5:
            t_vec = np.arange(N, dtype=np.float64) / self.sample_rate
            frame = (frame * np.exp(-1j * 2.0 * np.pi * self._prev_auth_doppler * t_vec)).astype(
                np.complex64
            )

        prn_seg = frame[: len(wf.prn_template)]
        if float(np.sum(np.abs(prn_seg) ** 2)) < 1e-6 or curr_band != self._prev_band:
            self._prev_chunk = curr.copy()
            self._prev_band = curr_band
            self._prev_auth_idx = auth_idx
            self._prev_auth_doppler = auth_dop
            return np.zeros(N, dtype=np.complex64)

        c_prn = np.vdot(wf.prn_template, prn_seg)
        phi_hat = float(np.angle(c_prn))
        frame = (frame * np.exp(-1j * phi_hat)).astype(np.complex64)

        sps = config.SAMPLES_PER_CHIP
        offset_samples = (config.FRAME_PREAMBLE_CHIPS + config.FRAME_GUARD_CHIPS) * sps

        if wf.modulation == "QPSK" and wf.bit_templates_q is not None:
            soft_syms = np.empty(config.FRAME_PAYLOAD_BITS, dtype=np.complex64)
            rx_i = np.empty(config.FRAME_PAYLOAD_BITS, dtype=np.int8)
            rx_q = np.empty(config.FRAME_PAYLOAD_BITS, dtype=np.int8)
            for b_idx in range(config.FRAME_PAYLOAD_BITS):
                start = offset_samples + b_idx * config.CHIPS_PER_BIT * sps
                seg = frame[start : start + 31 * sps]
                si = float(np.real(np.vdot(wf.bit_templates_i[b_idx], seg)))
                sq = float(np.real(np.vdot(wf.bit_templates_q[b_idx], seg) / 1j))
                soft_syms[b_idx] = si + 1j * sq
                rx_i[b_idx] = 1 if si >= 0.0 else 0
                rx_q[b_idx] = 1 if sq >= 0.0 else 0
            rx_bits = np.concatenate([rx_i, rx_q])
            scale = float(np.mean(np.abs(soft_syms))) + 1e-9
            norm_syms = (soft_syms / scale).astype(np.complex64)
        else:
            soft_syms = np.empty(config.FRAME_PAYLOAD_BITS, dtype=np.complex64)
            rx_bits = np.empty(config.FRAME_PAYLOAD_BITS, dtype=np.int8)
            for b_idx in range(config.FRAME_PAYLOAD_BITS):
                start = offset_samples + b_idx * config.CHIPS_PER_BIT * sps
                seg = frame[start : start + 31 * sps]
                sym = np.vdot(wf.bit_templates_i[b_idx], seg)
                soft_syms[b_idx] = sym
                rx_bits[b_idx] = 1 if np.real(sym) >= 0.0 else 0
            scale = float(np.mean(np.abs(np.real(soft_syms)))) + 1e-9
            norm_syms = (soft_syms / scale).astype(np.complex64)

        bit_errors = int(np.sum(rx_bits != wf.auth_bits))
        with self.telemetry.lock:
            self.telemetry.record_frame_ber(bit_errors, len(wf.auth_bits))

        self._prev_chunk = curr.copy()
        self._prev_band = curr_band
        self._prev_auth_idx = auth_idx
        self._prev_auth_doppler = auth_dop

        reps = (N + len(norm_syms) - 1) // len(norm_syms)
        return np.tile(norm_syms, reps)[:N].astype(np.complex64)

    def work(self, input_items, output_items) -> int:
        inp = input_items[0]
        out = output_items[0]
        n = len(out)
        n_read = self.nitems_read(0)
        pos = 0
        while pos + config.CHUNK_SIZE <= n:
            out[pos : pos + config.CHUNK_SIZE] = self._demod_chunk(
                inp[pos : pos + config.CHUNK_SIZE],
                n_read + pos,
            )
            pos += config.CHUNK_SIZE
        if pos < n:
            out[pos:] = 0.0
        return n


# =============================================================================
# Shared Singleton Context for GNU Radio Companion (GRC) Embedded Python Blocks
# =============================================================================
_GRC_CTX_LOCK = threading.Lock()
_GRC_CTX: Optional[Tuple[config.ThreatConfig, threading.Lock, FHSSController, TelemetrySnapshot]] = None


def get_shared_sim_context() -> Tuple[config.ThreatConfig, threading.Lock, FHSSController, TelemetrySnapshot]:
    global _GRC_CTX
    with _GRC_CTX_LOCK:
        if _GRC_CTX is None:
            tc = config.ThreatConfig()
            tl = threading.Lock()
            tel = TelemetrySnapshot()
            fc = FHSSController(telemetry=tel)
            _GRC_CTX = (tc, tl, fc, tel)
        return _GRC_CTX
