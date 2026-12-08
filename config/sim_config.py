"""
Centralized configuration for the GNU Radio Anti-Jamming & Anti-Spoofing simulator.
Supports real-time multi-band GNSS profiles (L1, L5, S-Band), intra-band FHSS,
hardware SDR / IQ file playback sources, and threat/mitigation thresholds.
"""

from dataclasses import dataclass, field
from typing import Dict, List


# =============================================================================
# Core RF / Baseband Simulation Parameters
# =============================================================================
SAMPLE_RATE: int = 256_000          # 256 kSPS baseband/IF simulation & SDR rate
SAMPLES_PER_CHIP: int = 8           # 32 kchip/s simulated chipping rate
CHUNK_SIZE: int = 2048              # Frame & FFT block size (8 ms = 256 chips)

FRAME_PREAMBLE_CHIPS: int = 127     # 127-chip m-sequence PRN sync preamble
FRAME_GUARD_CHIPS: int = 1          # 1 guard chip after preamble
FRAME_PAYLOAD_BITS: int = 4         # 4 DSSS-spread symbols per frame
CHIPS_PER_BIT: int = 32             # 31-chip spreading code + 1 guard chip per symbol
FRAME_CHIPS: int = (
    FRAME_PREAMBLE_CHIPS + FRAME_GUARD_CHIPS + FRAME_PAYLOAD_BITS * CHIPS_PER_BIT
)                                   # 127 + 1 + 128 = 256 chips
FRAME_SAMPLES: int = FRAME_CHIPS * SAMPLES_PER_CHIP  # 2048 samples

# Nominal legitimate signal parameters
SIGNAL_AMPLITUDE: float = 0.85      # Baseband DSSS RMS scale
NOISE_AMPLITUDE: float = 0.14       # Thermal AWGN sigma (~19-20 dB channel SNR)

# =============================================================================
# GNSS L1 / L5 / S-Band Profiles (GPS + NavIC/IRNSS Multi-Band)
# =============================================================================
GNSS_BAND_ORDER: List[str] = ["L1", "L5", "S"]

GNSS_BANDS: Dict[str, Dict[str, object]] = {
    "L1": {
        "name": "L1",
        "label": "L1 (1575.42 MHz — GPS/NavIC BPSK)",
        "short_label": "L1 1575.42 MHz",
        "center_freq_hz": 1_575_420_000.0,
        "modulation": "BPSK",
        "rrc_alpha": 0.22,
        "boc_subcarrier_hz": 0.0,
        "ref_chip_rate_mhz": 1.023,
        "cn0_offset_db": 27.0,        # Maps ~20 dB sim SNR -> ~47 dB-Hz C/N0
    },
    "L5": {
        "name": "L5",
        "label": "L5 (1176.45 MHz — GPS/NavIC QPSK)",
        "short_label": "L5 1176.45 MHz",
        "center_freq_hz": 1_176_450_000.0,
        "modulation": "QPSK",
        "rrc_alpha": 0.72,              # Wider L5 I5+Q5 spectral footprint
        "boc_subcarrier_hz": 0.0,
        "ref_chip_rate_mhz": 10.23,
        "cn0_offset_db": 29.0,        # L5 higher nominal power -> ~49 dB-Hz C/N0
    },
    "S": {
        "name": "S",
        "label": "S-Band (2492.028 MHz — NavIC BOC)",
        "short_label": "S 2492.028 MHz",
        "center_freq_hz": 2_492_028_000.0,
        "modulation": "BOC",
        "rrc_alpha": 0.22,
        "boc_subcarrier_hz": 16_000.0,  # Symmetric split-spectrum BOC twin lobes
        "ref_chip_rate_mhz": 1.023,
        "cn0_offset_db": 26.5,
    },
}

# =============================================================================
# FHSS (Intra-Band Frequency-Hopping Spread Spectrum) Parameters
# =============================================================================
FHSS_CHANNELS_HZ: List[float] = [
    -100_000.0,
    -60_000.0,
    -20_000.0,
     20_000.0,
     60_000.0,
    100_000.0,
]
CHANNEL_BANDWIDTH_HZ: float = 36_000.0   # Per-channel evaluation mask (+/- 18 kHz)
FHSS_DWELL_CHUNKS: int = 75              # Normal pseudo-random hop dwell (~0.60 s)
FHSS_BLACKLIST_TTL_CHUNKS: int = 200     # Blacklist TTL before re-evaluating (~1.6 s)

# =============================================================================
# Anti-Jamming Detector & Mitigator Thresholds
# =============================================================================
JAM_FFT_SIZE: int = 2048
JAM_PAPR_THRESHOLD_DB: float = 14.5      # Peak-to-local-median ratio for CW/swept tone
JAM_TONE_PROMINENCE_DB: float = 14.5     # Narrowband spike prominence above channel floor
JAM_WIDEBAND_EXCESS_DB: float = 4.2      # Active-channel floor rise above clean baseline
JAM_SNR_HOP_THRESHOLD_DB: float = 6.5    # Trigger hop/failover if SNR drops below this
JAM_NOTCH_R: float = 0.968               # Complex IIR notch pole radius (~2.6 kHz cut)
JAM_MAX_NOTCHES: int = 2                 # Max simultaneous adaptive notch filters

# =============================================================================
# Anti-Spoofing Detector Thresholds
# =============================================================================
SPOOF_POWER_JUMP_DB: float = 2.4         # Sudden C/N0 / channel power jump threshold
SPOOF_DUAL_PEAK_RATIO: float = 0.34      # Secondary PRN correlation peak / primary peak
SPOOF_MIN_PEAK_SEP_SAMPLES: int = 6      # Minimum lag separation for dual-peak check
SPOOF_DOPPLER_JUMP_HZ: float = 18.0      # Carrier phase/Doppler discontinuity threshold
SPOOF_CONFIDENCE_THRESHOLD: float = 0.45 # Composite alert threshold [0.0, 1.0]

# =============================================================================
# Threat Types, Source Modes & Defaults
# =============================================================================
JAMMER_TYPE_NONE: int = 0
JAMMER_TYPE_TONE: int = 1
JAMMER_TYPE_SWEPT: int = 2
JAMMER_TYPE_WIDEBAND: int = 3

JAMMER_TYPE_LABELS = {
    JAMMER_TYPE_NONE: "OFF",
    JAMMER_TYPE_TONE: "Narrowband CW Tone",
    JAMMER_TYPE_SWEPT: "Swept Chirp Jammer",
    JAMMER_TYPE_WIDEBAND: "Wideband Barrage Noise",
}

SOURCE_MODE_SIM: str = "SIM"
SOURCE_MODE_LAPTOP_WIFI: str = "LAPTOP_WIFI"
SOURCE_MODE_SDR: str = "SDR"
SOURCE_MODE_IQ_FILE: str = "IQ_FILE"

DEFAULT_JAMMER_POWER_DB: float = 10.0
DEFAULT_JAMMER_FREQ_HZ: float = -100_000.0
DEFAULT_JAMMER_SWEEP_RATE_HZ_S: float = 60_000.0
DEFAULT_WIDEBAND_BW_HZ: float = 43_000.0

DEFAULT_SPOOFER_POWER_OFFSET_DB: float = 4.5
DEFAULT_SPOOFER_DELAY_SAMPLES: int = 24
DEFAULT_SPOOFER_DOPPLER_HZ: float = 42.0
DEFAULT_SPOOFER_PHASE_RAD: float = 1.25

# =============================================================================
# Telemetry & Logging
# =============================================================================
LOG_DIR_NAME: str = "logs"
TELEMETRY_CSV_NAME: str = "telemetry.csv"
TELEMETRY_INTERVAL_SEC: float = 0.25


@dataclass
class ThreatConfig:
    """Runtime-mutable simulation state shared between GUI/tests and DSP flowgraph."""
    active_band: str = "L1"                  # "L1", "L5", or "S"
    threat_target_band: str = "ACTIVE"       # "ACTIVE", "L1", "L5", "S", or "ALL"
    auto_band_failover: bool = True

    source_mode: str = SOURCE_MODE_SIM       # "SIM", "SDR", or "IQ_FILE"
    sdr_driver: str = "rtlsdr"
    sdr_gain_db: float = 30.0
    iq_file_path: str = ""

    jammer_enabled: bool = False
    jammer_type: int = JAMMER_TYPE_TONE
    jammer_power_db: float = DEFAULT_JAMMER_POWER_DB
    jammer_freq_hz: float = DEFAULT_JAMMER_FREQ_HZ
    jammer_follow_channel: bool = False

    spoofer_enabled: bool = False
    spoofer_power_offset_db: float = DEFAULT_SPOOFER_POWER_OFFSET_DB
    spoofer_delay_samples: int = DEFAULT_SPOOFER_DELAY_SAMPLES
    spoofer_doppler_hz: float = DEFAULT_SPOOFER_DOPPLER_HZ
    spoofer_phase_rad: float = DEFAULT_SPOOFER_PHASE_RAD

    anti_jam_enabled: bool = True
    anti_spoof_enabled: bool = True
    fhss_auto_hop: bool = True

    channels_hz: List[float] = field(default_factory=lambda: list(FHSS_CHANNELS_HZ))
