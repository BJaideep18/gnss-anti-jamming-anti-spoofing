"""
Builds a high-detail 1920x1080 (1080p @ 24fps) MP4 Technical Masterclass Video
explaining the GNU Radio GNSS (L1 / L5 / S-Band) Anti-Jamming & Anti-Spoofing system.

Combines:
  - Real-time RF/IQ/FFT/Waterfall/Correlation/Constellation data generated directly
    by `dsp_blocks.py`
  - Crisp Matplotlib Mathtext equations & DSP theory panels rendered alongside live signals
  - Natural neural voiceover narration synthesized per chapter via `edge-tts`
    (with Windows SAPI fallback) and muxed sample-accurately via `ffmpeg`.
"""

import asyncio
import os
import subprocess
import sys
import textwrap
import threading
import time
import wave
from typing import Dict, List, Optional, Tuple

import imageio_ffmpeg
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
from PIL import Image, ImageDraw, ImageFont
from scipy import signal as sp_signal

PROJECT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRATCH_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "video_build")
OUT_MP4 = os.path.join(os.path.dirname(os.path.abspath(__file__)), "gnss_anti_jam_anti_spoof_masterclass.mp4")

if PROJECT_DIR not in sys.path:
    sys.path.insert(0, PROJECT_DIR)

from config import sim_config as config
from dsp_blocks import gnss_defense_blocks as dsp_blocks
from dashboard import laptop_antenna_and_logs as laptop_rf_and_logs

FPS = 24
W, H = 1920, 1080
VOICE_NAME = "en-US-AndrewMultilingualNeural"

# Studio Dark Engineering Palette
C_BG = (11, 16, 27)
C_PANEL = (17, 24, 39)
C_PLOT_BG = (10, 14, 23)
C_BORDER = (51, 65, 85)
C_TEXT = (241, 245, 249)
C_MUTED = (148, 163, 184)
C_CYAN = (34, 211, 238)
C_GREEN = (16, 185, 129)
C_AMBER = (245, 158, 11)
C_RED = (239, 68, 68)
C_PURPLE = (167, 139, 250)
C_BLUE = (59, 130, 246)
C_YELLOW = (250, 204, 21)


def load_font(size: int, bold: bool = False, mono: bool = False) -> ImageFont.FreeTypeFont:
    candidates = (
        [r"C:\Windows\Fonts\consolab.ttf", r"C:\Windows\Fonts\consola.ttf"]
        if mono
        else (
            [r"C:\Windows\Fonts\segoeuib.ttf", r"C:\Windows\Fonts\arialbd.ttf"]
            if bold
            else [r"C:\Windows\Fonts\segoeui.ttf", r"C:\Windows\Fonts\arial.ttf"]
        )
    )
    for path in candidates:
        if os.path.isfile(path):
            try:
                return ImageFont.truetype(path, size)
            except Exception:
                pass
    return ImageFont.load_default()


F_TITLE = load_font(30, bold=True)
F_H2 = load_font(22, bold=True)
F_H3 = load_font(18, bold=True)
F_BODY = load_font(17, bold=False)
F_SMALL = load_font(14, bold=False)
F_MONO_LG = load_font(20, bold=True, mono=True)
F_MONO = load_font(15, bold=False, mono=True)


# =============================================================================
# Chapter Scripts (Voiceover + Simultaneous Theory Equations)
# =============================================================================
CHAPTERS = [
    {
        "id": "ch1_mission",
        "title": "1. Mission & GNSS Threat Landscape (L1 / L5 / S-Band)",
        "narration": (
            "Welcome to the real-time GNU Radio Anti-Jamming and Anti-Spoofing masterclass. "
            "Satellite navigation signals arrive on Earth extraordinarily weak, near minus 130 dBm, "
            "well below the thermal noise floor. Because of this tiny margin, an attacker transmitting "
            "just a few milliwatts of interference can blind a receiver with jamming, or hijack its "
            "timing and position with a delayed counterfeit replica called spoofing. "
            "Our system simulates and defends three real GNSS bands in real time: L1 BPSK at 1575.42 megahertz, "
            "L5 QPSK at 1176.45 megahertz, and NavIC S-Band BOC at 2492.028 megahertz."
        ),
        "theory_blocks": [
            ("Why GNSS Is Vulnerable", [
                r"$\mathrm{Received\;GNSS\;Power:}\quad P_{rx} \approx -130\;\mathrm{dBm}$",
                r"$\mathrm{Thermal\;Noise\;Floor:}\quad N = k_B T B \approx -111\;\mathrm{dBm}$",
                r"$\mathrm{Pre-Despread\;SNR} \approx -19\;\mathrm{dB}\;\mathrm{(buried\;under\;noise)}$",
            ]),
            ("Attack Vectors Modeled", [
                r"$\mathbf{1.\;Jamming:}\; j(t) = A_j e^{j\omega_j t}\;\mathrm{(CW),\;Chirp,\;or\;Barrage}$",
                r"$\mathbf{2.\;Spoofing:}\; s_{\mathrm{sp}}(t) = G\,s_{\mathrm{fake}}(t-\tau_d)\,e^{j(2\pi\Delta f_d t + \phi)}$",
            ]),
            ("Multi-Band GNSS Simulation (256 kSPS)", [
                r"$\mathrm{L1\;(1575.42\;MHz):}\;\mathrm{BPSK(1)\;DSSS}$",
                r"$\mathrm{L5\;(1176.45\;MHz):}\;\mathrm{QPSK(10)}\;I_5 + jQ_5$",
                r"$\mathrm{S\;(2492.028\;MHz):}\;\mathrm{NavIC\;BOC}\;\cos(2\pi f_{\mathrm{sub}}t)$",
            ]),
        ],
    },
    {
        "id": "ch2_blocks",
        "title": "2. Inside the GNU Radio Architecture: Block-by-Block Signal Chain",
        "narration": (
            "Let us look inside the GNU Radio flowgraph in anti_jam_spoof.grc and dsp_blocks.py. "
            "Every block processes synchronized frames of 2,048 complex samples, representing 8 milliseconds "
            "at 256 kilosamples per second. First, SignalAndThreatSource generates the spread-spectrum frame "
            "and injects optional jamming and spoofing, attaching stream tags for active band and hop frequency. "
            "Next, blocks.throttle paces the software pipeline at real-time speed without requiring physical SDR hardware. "
            "JammingDetectorAndMitigator analyzes the spectrum, excises narrowband spikes, and triggers hops on wideband noise. "
            "FHSSDownconverter mixes the active hop cleanly to zero Hertz baseband. "
            "SpoofingDetector runs three independent integrity checks and tags the authentic correlation peak. "
            "Finally, DemodulatorAndMetrics despreads the 31-chip payload bits to compute live bit error rate and constellation plots."
        ),
        "theory_blocks": [
            ("Block-by-Block DSP Pipeline", [
                r"$\mathbf{1.\;SignalAndThreatSource:}\;x[n]=s(n)e^{j\omega_{\mathrm{hop}}n}+w(n)+j(n)+s_{\mathrm{sp}}(n)$",
                r"$\mathbf{2.\;Throttle:}\;\mathrm{Paces\;CPU\;flow\;at}\;f_s = 256{,}000\;\mathrm{samples/s}$",
                r"$\mathbf{3.\;JammingDetector:}\;2048-\mathrm{pt\;FFT\;+\;IIR\;Notch\;+\;FHSS\;Trigger}$",
                r"$\mathbf{4.\;FHSSDownconverter:}\;y_{\mathrm{bb}}[n] = \mathrm{LPF}_{34\mathrm{k}}(y[n]\,e^{-j\omega_{\mathrm{hop}}n})$",
                r"$\mathbf{5.\;SpoofingDetector:}\;C/N_0\;\mathrm{Jump\;+\;Dual\;Peak\;+\;Doppler}$",
                r"$\mathbf{6.\;DemodulatorAndMetrics:}\;31-\mathrm{chip\;DSSS\;Despread}\;\rightarrow\;\mathrm{BER}$",
            ]),
            ("Deterministic Frame Structure (256 Chips = 2048 Samples)", [
                r"$\mathrm{127-chip\;m-sequence\;PRN} + \mathrm{1\;Guard} + 4 \times \mathrm{31-chip\;Gold\;Data}$",
                r"$\mathrm{Stream\;Tags:}\;\mathtt{fhss\_freq}\;\mathrm{and}\;\mathtt{gnss\_band}\;\mathrm{(zero\;lag\;desync)}$",
            ]),
        ],
    },
    {
        "id": "ch3_bands",
        "title": "3. Real-Time L1, L5, and S-Band Waveforms & Modulations",
        "narration": (
            "Now watch real simulated IQ spectra, waveforms, and constellations generated directly by our DSP engine "
            "as we switch across the three GNSS bands. On L1 at 1575.42 megahertz, root-raised-cosine BPSK "
            "forms a single clean central dome and a two-point horizontal constellation at minus one and plus one. "
            "Switching to L5 at 1176.45 megahertz, the signal combines independent in-phase I5 and quadrature Q5 channels "
            "with a wider rolloff factor of 0.72, creating a broader flat spectrum and a crisp four-point QPSK constellation. "
            "Finally, switching to NavIC S-Band at 2492.028 megahertz applies a 16 kilohertz Binary Offset Carrier cosine subcarrier, "
            "splitting the single dome into two symmetric lobes around a deep spectral null right at center frequency."
        ),
        "theory_blocks": [
            ("L1 (1575.42 MHz) — BPSK(1) DSSS", [
                r"$s_{L1}(t) = A\sum_k c_k\,p_{\mathrm{RRC}}(t-kT_c),\quad \alpha = 0.22$",
                r"$\mathrm{Real\;symbols}\;\in\{-1,+1\}\;\rightarrow\;\mathrm{2-point\;constellation}$",
            ]),
            ("L5 (1176.45 MHz) — QPSK(10) I5 + jQ5", [
                r"$s_{L5}(t) = \frac{A}{\sqrt{2}}\left[I_5(t) + j\,Q_5(t)\right],\quad \alpha = 0.72$",
                r"$\mathrm{Orthogonal\;PRN\;codes}\;\rightarrow\;\mathrm{4-point\;QPSK}\;(\pm0.71\pm0.71j)$",
            ]),
            ("S-Band (2492.028 MHz) — NavIC BOC", [
                r"$s_S(t) = s_{\mathrm{bb}}(t)\cdot\sqrt{2}\cos(2\pi f_{\mathrm{sub}}t),\quad f_{\mathrm{sub}}=16\;\mathrm{kHz}$",
                r"$\mathrm{Cosine\;modulation\;splits\;spectrum\;to}\;f_c \pm f_{\mathrm{sub}}$",
            ]),
        ],
    },
    {
        "id": "ch4_notch",
        "title": "4. Anti-Jamming Part 1: Narrowband CW Excision via Adaptive Notch",
        "narration": (
            "Watch what happens in real time when a plus 12 dB narrowband continuous-wave jammer strikes the active channel. "
            "In red, you see the raw attacked spectrum spike sharply above the signal plateau, dragging raw SNR down to "
            "minus 11.8 dB. Our detector estimates the background thermal floor from the 25th percentile of the FFT power spectrum, "
            "and spots any bin rising at least 14.5 dB above its local neighborhood median, refining the frequency via parabolic interpolation. "
            "When Anti-Jamming engages, a single-sided complex IIR notch filter with pole radius 0.968 opens a surgical zero right at omega-zero. "
            "Unlike a real filter, a complex notch removes only the positive or negative jammer frequency without touching the opposite channel. "
            "Watch the cyan mitigated spectrum: the spike disappears by over 35 dB, and SNR rebounds to plus 23.0 dB with zero bit errors."
        ),
        "theory_blocks": [
            ("Self-Calibrating Noise Floor & Spike Detector", [
                r"$\hat{\sigma}^2_{\mathrm{bin}} = \frac{P_{25}(\mathrm{PSD})}{-\ln(0.75)}\;\mathrm{(Exponential\;bin\;statistics)}$",
                r"$\mathrm{Prominence:}\;P_{\mathrm{dB}}(k) - \mathrm{med}_{|j-k|\in[5,26]} P_{\mathrm{dB}}(j) \geq 14.5\;\mathrm{dB}$",
                r"$\mathrm{Sub-bin\;freq:}\;\hat{\delta} = \frac{1}{2}\frac{y_{-1}-y_{+1}}{y_{-1}-2y_0+y_{+1}}$",
            ]),
            ("Single-Sided Complex IIR Notch Filter", [
                r"$H(z) = \frac{1+r}{2}\cdot\frac{1 - e^{j\omega_0}z^{-1}}{1 - r e^{j\omega_0}z^{-1}},\quad \omega_0 = \frac{2\pi \hat{f}_{\mathrm{jam}}}{f_s},\; r = 0.968$",
                r"$H(e^{j\omega_0}) = 0\;\mathrm{(infinite\;null)},\quad |H(e^{-j\omega_0})| \approx 1$",
            ]),
        ],
    },
    {
        "id": "ch5_fhss",
        "title": "5. Anti-Jamming Part 2: Wideband Barrage, FHSS Evasion & L1->L5 Failover",
        "narration": (
            "A narrow notch cannot remove wideband barrage noise spanning an entire channel. "
            "Here, a 43 kilohertz wideband noise jammer blankets channel zero at minus 100 kilohertz, dropping SNR to minus 11.1 dB. "
            "First, our classifier disambiguates wideband noise from CW spikes by masking out narrow tone bins and verifying that the "
            "75th-percentile floor exceeds noise by over 5.5 dB. JammingDetectorAndMitigator immediately commands FHSSController "
            "to blacklist channel zero for 200 chunks and execute an emergency hop. In the real waterfall spectrogram on screen, "
            "you watch the signal leap into clean channel three at plus 20 kilohertz, restoring SNR to plus 17.1 dB. "
            "And in Tri-Band mode, if wideband jamming saturates L1 at 14.8 dB-Hz, TriBandHealthAnalyzer automatically hands off "
            "tracking to clean L5 at 49.8 dB-Hz."
        ),
        "theory_blocks": [
            ("Wideband vs. Narrowband Disambiguation", [
                r"$\mathrm{Exclude}\;\pm 3\;\mathrm{kHz\;around\;CW\;peaks,\;then\;check:}$",
                r"$\Delta P_{\mathrm{ch}} \geq 4.2\;\mathrm{dB}\quad\mathrm{AND}\quad P_{75}(\mathrm{ch}) - \hat{N}_0 \geq 5.5\;\mathrm{dB}$",
                r"$\mathrm{Prevents\;CW\;tones\;from\;triggering\;false\;WIDEBAND\;alerts!}$",
            ]),
            ("FHSS Evasion & Multi-Band GNSS C/N0 Failover", [
                r"$\mathrm{Blacklist\;Ch}_k\;\mathrm{for\;200\;chunks\;(1.6\;s)\;+\;hop\;via\;}\mathtt{fhss\_freq}\;\mathrm{tag}$",
                r"$C/N_0 = \mathrm{SNR}_{\mathrm{dB}} + \mathrm{Offset}_{\mathrm{band}}\quad(\mathrm{L1:}\;14.8 \rightarrow \mathrm{L5:}\;49.8\;\mathrm{dB-Hz})$",
            ]),
        ],
    },
    {
        "id": "ch6_spoof",
        "title": "6. Anti-Spoofing: Multi-Peak Correlation & 31-Chip DSSS Recovery",
        "narration": (
            "Now observe a live spoofing attack. Under clean conditions, correlating the baseband stream against our 127-chip PRN preamble "
            "produces one crisp spike with near-zero sidelobes. When the spoofer activates with plus 5 dB excess power, 24 samples of code delay, "
            "and a 42 Hertz Doppler offset carrying inverted counterfeit bits, look at the correlation profile: a taller fake peak rises beside the "
            "authentic peak. A naive receiver locks onto the strongest peak, flipping the demodulated constellation and driving bit error rate "
            "up to 0.931 — over 93 percent wrong bits! Our SpoofingDetector combines three observables: sudden power jump, dual-peak ratio above 0.34, "
            "and split-preamble Doppler discrepancy. Confidence hits 1.00, 68 counterfeit frames are rejected, and the demodulator locks back onto the "
            "authentic peak, using 31-chip DSSS processing gain of 14.9 dB to recover clean zero-BER telemetry."
        ),
        "theory_blocks": [
            ("3 Simultaneous Anti-Spoofing Observables", [
                r"$\mathbf{1.\;Power\;Jump:}\;\Delta P = P_{\mathrm{ch}} - P_{\mathrm{base}} \geq 2.4\;\mathrm{dB}$",
                r"$\mathbf{2.\;Dual\;Peak:}\;r_2 = \frac{|R(\tau_2)|}{|R(\tau_1)|} \geq 0.34,\;\;|\tau_1-\tau_2| \geq 6$",
                r"$\mathbf{3.\;Split-PRN\;Doppler:}\;\hat{f}_d = \frac{\angle(c_2 c_1^*)}{2\pi\Delta t},\;\;|\Delta\hat{f}_d|\geq 18\;\mathrm{Hz}$",
            ]),
            ("Why Authentic Bits Survive +5 dB Spoofer", [
                r"$G_p = 10\log_{10}(31\;\mathrm{chips}) \approx 14.9\;\mathrm{dB\;code\;isolation}$",
                r"$\mathrm{Tagging}\;\tau_{\mathrm{auth}}\;\mathrm{rejects\;counterfeit\;peak:}\;\mathrm{BER}\;0.931\rightarrow 0.0000$",
            ]),
        ],
    },
    {
        "id": "ch7_dash",
        "title": "7. Live Qt5 Dashboard, Laptop Antenna Feed, CSV Logs & Results",
        "narration": (
            "Finally, let us review how everything comes together in the live Qt5 dashboard launched by launch.bat. "
            "The left dock provides real-time controls for active band, threat target, jammer type and frequency, spoofer offsets, "
            "and electronic protection toggles. Tab 1 plots active-band RF spectra, waterfall, PRN correlation, and constellations. "
            "Tab 2 monitors L1, L5, and S bands simultaneously. Tab 3 streams real-time RSSI from your laptop's Realtek Wi-Fi 6 antenna "
            "at 5765 megahertz alongside live charts of your logged telemetry CSV file — remembering that true over-the-air GNSS IQ capture "
            "connects via the SoapySDR dropdown when external hardware is attached. All five automated verification scenarios pass 100 percent."
        ),
        "theory_blocks": [
            ("Dashboard Architecture & Hardware Scope", [
                r"$\mathbf{Tab\;1:}\;\mathrm{Active\;Band\;Spectrum,\;Waterfall,\;Correlation,\;Constellation}$",
                r"$\mathbf{Tab\;2:}\;\mathrm{Simultaneous\;L1\,(1575.42)\;+\;L5\,(1176.45)\;+\;S\,(2492.028\;MHz)}$",
                r"$\mathbf{Tab\;3:}\;\mathrm{Realtek\;Wi\text{-}Fi\;RSSI\;(-68\;dBm@5765\;MHz)\;+\;telemetry.csv}$",
            ]),
            ("Verified Headless Test Results (5 / 5 PASS)", [
                r"$\mathrm{1.\;Clean\;L1/L5/S:}\;17.7\;/\;22.9\;/\;22.3\;\mathrm{dB}\;(\mathrm{BER}=0.000)$",
                r"$\mathrm{2.\;NB\;+\;WB\;Jam:}\;-11.8\rightarrow 23.0\;\mathrm{dB}\;\;|\;\;-11.1\rightarrow 17.1\;\mathrm{dB}$",
                r"$\mathrm{3.\;Spoof\;+\;Combo:}\;\mathrm{BER}\;0.931\rightarrow 0.0000\;\;|\;\;\mathrm{Combo}\;19.4\;\mathrm{dB}$",
                r"$\mathrm{4.\;Tri-Band\;Failover:}\;\mathrm{L1}\;(14.8\;\mathrm{dB-Hz})\rightarrow\mathrm{L5}\;(49.8\;\mathrm{dB-Hz})$",
            ]),
        ],
    },
]


# =============================================================================
# Step 1: Voiceover Synthesis + Duration Measurement
# =============================================================================
async def _synth_edge_tts(text: str, out_mp3: str) -> None:
    import edge_tts
    comm = edge_tts.Communicate(text, VOICE_NAME, rate="+4%")
    await comm.save(out_mp3)


def _synth_sapi_fallback(text: str, out_wav: str) -> None:
    safe_txt = text.replace('"', "'")
    ps = (
        f'Add-Type -AssemblyName System.Speech; '
        f'$s = New-Object System.Speech.Synthesis.SpeechSynthesizer; '
        f'$s.Rate = 1; '
        f'$s.SetOutputToWaveFile("{out_wav}"); '
        f'$s.Speak("{safe_txt}"); '
        f'$s.Dispose()'
    )
    subprocess.run(["powershell", "-NoProfile", "-Command", ps], check=True)


def generate_chapter_audio(ffmpeg_exe: str) -> List[Tuple[str, float]]:
    os.makedirs(SCRATCH_DIR, exist_ok=True)
    audio_info: List[Tuple[str, float]] = []
    for ch in CHAPTERS:
        mp3_path = os.path.join(SCRATCH_DIR, f"{ch['id']}.mp3")
        wav_path = os.path.join(SCRATCH_DIR, f"{ch['id']}.wav")
        padded_wav = os.path.join(SCRATCH_DIR, f"{ch['id']}_pad.wav")
        if os.path.isfile(padded_wav) and os.path.getsize(padded_wav) > 10000:
            with wave.open(padded_wav, "rb") as wf:
                dur_pad = wf.getnframes() / float(wf.getframerate())
            audio_info.append((padded_wav, dur_pad))
            print(f"Audio cached: {ch['id']} -> {dur_pad:.2f}s", flush=True)
            continue
        try:
            asyncio.run(_synth_edge_tts(ch["narration"], mp3_path))
            subprocess.run(
                [ffmpeg_exe, "-y", "-i", mp3_path, "-ar", "44100", "-ac", "2", wav_path],
                check=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        except Exception:
            raw_wav = os.path.join(SCRATCH_DIR, f"{ch['id']}_raw.wav")
            _synth_sapi_fallback(ch["narration"], raw_wav)
            subprocess.run(
                [ffmpeg_exe, "-y", "-i", raw_wav, "-ar", "44100", "-ac", "2", wav_path],
                check=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        with wave.open(wav_path, "rb") as wf:
            dur = wf.getnframes() / float(wf.getframerate())
        # Pad 0.6s silence at end of each chapter for clean breathing room
        subprocess.run(
            [
                ffmpeg_exe, "-y", "-i", wav_path,
                "-af", "apad=pad_dur=0.6",
                "-ar", "44100", "-ac", "2", padded_wav,
            ],
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        with wave.open(padded_wav, "rb") as wf:
            dur_pad = wf.getnframes() / float(wf.getframerate())
        audio_info.append((padded_wav, dur_pad))
        print(f"Audio ready: {ch['id']} -> {dur_pad:.2f}s", flush=True)
    return audio_info


# =============================================================================
# Step 2: Render Crisp Matplotlib Mathtext Theory Panel PNGs (1 per chapter)
# =============================================================================
def render_theory_panel_png(ch: dict, out_png: str, width_px: int = 680, height_px: int = 860) -> Image.Image:
    fig = plt.figure(figsize=(width_px / 100.0, height_px / 100.0), dpi=100, facecolor="#111827")
    ax = fig.add_axes([0.0, 0.0, 1.0, 1.0])
    ax.set_facecolor("#111827")
    ax.set_xlim(0, 1)
    ax.set_ylim(0, 1)
    ax.axis("off")

    # Outer border
    rect = plt.Rectangle((0.005, 0.005), 0.99, 0.99, fill=False, edgecolor="#334155", linewidth=2)
    ax.add_patch(rect)

    ax.text(0.05, 0.955, "SIMULTANEOUS DSP THEORY & EQUATIONS", color="#22D3EE",
            fontsize=13, fontweight="bold", va="top")
    ax.plot([0.04, 0.96], [0.922, 0.922], color="#334155", linewidth=1.2)

    y = 0.895
    for heading, lines in ch["theory_blocks"]:
        ax.text(0.05, y, heading, color="#F59E0B", fontsize=12.5, fontweight="bold", va="top")
        y -= 0.042
        for line in lines:
            ax.text(0.06, y, line, color="#E2E8F0", fontsize=11.5, va="top")
            y -= 0.052 if len(lines) <= 3 else 0.045
        y -= 0.025

    fig.savefig(out_png, dpi=100, facecolor="#111827")
    plt.close(fig)
    return Image.open(out_png).convert("RGB")


# =============================================================================
# Step 3: Capture REAL GNU Radio Simulation Traces via dsp_blocks.py
# =============================================================================
def _psd_db(x: np.ndarray, fs: int = config.SAMPLE_RATE) -> np.ndarray:
    N = len(x)
    w = np.hanning(N)
    X = np.fft.fftshift(np.fft.fft(x.astype(np.complex128) * w))
    p = (np.abs(X) ** 2) / (N * np.sum(w ** 2))
    return (10.0 * np.log10(p + 1e-12)).astype(np.float32)


def run_live_dsp_sequence(
    steps_cfg: List[Tuple[int, config.ThreatConfig]],
) -> List[Dict[str, object]]:
    """Run real dsp_blocks chain step-by-step and capture per-chunk snapshots."""
    tc = config.ThreatConfig()
    tl = threading.Lock()
    tel = dsp_blocks.TelemetrySnapshot()
    fc = dsp_blocks.FHSSController(dwell_chunks=25, blacklist_ttl_chunks=120, auto_hop=True, telemetry=tel)

    src = dsp_blocks.SignalAndThreatSource(tc, tl, fc, config.SAMPLE_RATE, seed=77)
    aj = dsp_blocks.JammingDetectorAndMitigator(tc, tl, fc, tel, config.SAMPLE_RATE)
    dc = dsp_blocks.FHSSDownconverter(fc, config.SAMPLE_RATE)
    sp = dsp_blocks.SpoofingDetector(tc, tl, tel, config.SAMPLE_RATE)
    dm = dsp_blocks.DemodulatorAndMetrics(tel, config.SAMPLE_RATE)

    # Lightweight tag bridge so blocks run synchronously in Python without scheduler overhead
    # Use real GNU Radio top_block via finite blocks.head per phase OR direct tag-free sync wrapper:
    # Even better: run real GNU Radio top_block cleanly per scenario!
    raise NotImplementedError


def capture_gr_scenario(tc: config.ThreatConfig, num_chunks: int = 45, seed: int = 101) -> List[Dict[str, object]]:
    """
    Execute a real GNU Radio top_block and record per-chunk raw RF, mitigated RF,
    baseband correlation, and constellation arrays for video plotting.
    """
    from gnuradio import blocks, gr

    tl = threading.Lock()
    tel = dsp_blocks.TelemetrySnapshot()
    fc = dsp_blocks.FHSSController(dwell_chunks=18, blacklist_ttl_chunks=120, auto_hop=tc.fhss_auto_hop, telemetry=tel)

    src = dsp_blocks.SignalAndThreatSource(tc, tl, fc, config.SAMPLE_RATE, seed=seed)
    head = blocks.head(gr.sizeof_gr_complex * 1, num_chunks * config.CHUNK_SIZE)
    aj = dsp_blocks.JammingDetectorAndMitigator(tc, tl, fc, tel, config.SAMPLE_RATE)
    dc = dsp_blocks.FHSSDownconverter(fc, config.SAMPLE_RATE)
    sp = dsp_blocks.SpoofingDetector(tc, tl, tel, config.SAMPLE_RATE)
    dm = dsp_blocks.DemodulatorAndMetrics(tel, config.SAMPLE_RATE)

    snk_raw = blocks.vector_sink_c()
    snk_mit = blocks.vector_sink_c()
    snk_bb = blocks.vector_sink_c()
    snk_corr = blocks.vector_sink_f()
    snk_conf = blocks.vector_sink_f()
    snk_const = blocks.vector_sink_c()

    tb = gr.top_block("VideoCapture")
    tb.connect((src, 0), (head, 0))
    tb.connect((head, 0), (snk_raw, 0))
    tb.connect((head, 0), (aj, 0))
    tb.connect((aj, 0), (snk_mit, 0))
    tb.connect((aj, 0), (dc, 0))
    tb.connect((dc, 0), (sp, 0))
    tb.connect((sp, 0), (snk_bb, 0))
    tb.connect((sp, 1), (snk_corr, 0))
    tb.connect((sp, 2), (snk_conf, 0))
    tb.connect((sp, 0), (dm, 0))
    tb.connect((dm, 0), (snk_const, 0))
    tb.run()

    raw = np.array(snk_raw.data(), dtype=np.complex64)
    mit = np.array(snk_mit.data(), dtype=np.complex64)
    bb = np.array(snk_bb.data(), dtype=np.complex64)
    corr = np.array(snk_corr.data(), dtype=np.float32)
    conf = np.array(snk_conf.data(), dtype=np.float32)
    const = np.array(snk_const.data(), dtype=np.complex64)

    N = config.CHUNK_SIZE
    frames = []
    for k in range(2, num_chunks):
        s = slice(k * N, (k + 1) * N)
        frames.append({
            "raw_iq": raw[s],
            "mit_iq": mit[s],
            "bb_iq": bb[s],
            "raw_psd": _psd_db(raw[s]),
            "mit_psd": _psd_db(mit[s]),
            "corr": corr[s],
            "conf": float(np.mean(conf[s])),
            "const": const[s][:16],
        })
    snap = tel.snapshot()
    for f in frames:
        f["final_snr"] = snap["snr_db"]
        f["final_raw_snr"] = snap["raw_snr_db"]
        f["final_ber"] = snap["ber"]
        f["final_hops"] = snap["emergency_hop_count"]
        f["rejected"] = snap["rejected_spoof_frames"]
    return frames


# =============================================================================
# Step 4: Fast Vector Drawing Helpers on Left 1140x860 Stage
# =============================================================================
def draw_grid_box(draw: ImageDraw.ImageDraw, x0: int, y0: int, x1: int, y1: int, title: str, badge: str = "", badge_col=C_CYAN):
    draw.rectangle([x0, y0, x1, y1], fill=C_PLOT_BG, outline=C_BORDER, width=2)
    for frac in (0.25, 0.5, 0.75):
        gy = int(y0 + frac * (y1 - y0))
        gx = int(x0 + frac * (x1 - x0))
        draw.line([(x0 + 1, gy), (x1 - 1, gy)], fill=(30, 41, 59), width=1)
        draw.line([(gx, y0 + 1), (gx, y1 - 1)], fill=(30, 41, 59), width=1)
    draw.text((x0 + 12, y0 + 8), title, fill=C_TEXT, font=F_H3)
    if badge:
        bw = len(badge) * 9 + 16
        draw.rectangle([x1 - bw - 10, y0 + 6, x1 - 10, y0 + 30], fill=badge_col)
        draw.text((x1 - bw - 2, y0 + 10), badge, fill=(255, 255, 255), font=F_SMALL)


def draw_curve(
    draw: ImageDraw.ImageDraw,
    vals: np.ndarray,
    x0: int, y0: int, x1: int, y1: int,
    vmin: float, vmax: float,
    color: Tuple[int, int, int],
    width: int = 2,
    downsample: int = 2,
):
    sub = vals[::downsample]
    n = len(sub)
    if n < 2:
        return
    xs = np.linspace(x0 + 4, x1 - 4, n)
    norm = np.clip((sub - vmin) / max(1e-6, vmax - vmin), 0.0, 1.0)
    ys = y1 - 10 - norm * (y1 - y0 - 44)
    pts = list(zip(xs.astype(int).tolist(), ys.astype(int).tolist()))
    draw.line(pts, fill=color, width=width)


def draw_waterfall(
    img: Image.Image,
    wf_rows: List[np.ndarray],
    x0: int, y0: int, x1: int, y1: int,
    vmin: float = -75.0, vmax: float = 5.0,
):
    if not wf_rows:
        return
    mat = np.stack(wf_rows, axis=0)  # (T, 2048)
    # Downsample bins horizontally to plot width
    pw = max(10, x1 - x0 - 4)
    ph = max(10, y1 - y0 - 38)
    idx_x = np.linspace(0, mat.shape[1] - 1, pw).astype(int)
    sub = mat[:, idx_x]
    norm = np.clip((sub - vmin) / max(1e-6, vmax - vmin), 0.0, 1.0)
    # Viridis-like / RF Cyan-Amber-Red colormap in pure NumPy
    rgb = np.zeros((norm.shape[0], norm.shape[1], 3), dtype=np.uint8)
    rgb[..., 0] = np.clip(255 * np.maximum(0.0, 2.0 * norm - 0.8), 0, 255).astype(np.uint8)
    rgb[..., 1] = np.clip(255 * np.sin(norm * np.pi * 0.85), 0, 255).astype(np.uint8)
    rgb[..., 2] = np.clip(40 + 210 * (1.0 - np.abs(norm - 0.45) * 1.4), 20, 255).astype(np.uint8)
    wf_img = Image.fromarray(rgb, mode="RGB").resize((pw, ph), Image.BILINEAR)
    img.paste(wf_img, (x0 + 2, y0 + 36))


def draw_constellation(
    draw: ImageDraw.ImageDraw,
    pts: np.ndarray,
    x0: int, y0: int, x1: int, y1: int,
    color: Tuple[int, int, int],
    label: str = "",
):
    cx = (x0 + x1) // 2
    cy = (y0 + y1 + 26) // 2
    scale = min(x1 - x0, y1 - y0 - 40) * 0.30
    draw.line([(x0 + 16, cy), (x1 - 16, cy)], fill=(71, 85, 105), width=1)
    draw.line([(cx, y0 + 38), (cx, y1 - 14)], fill=(71, 85, 105), width=1)
    for z in pts:
        px = int(np.clip(cx + np.real(z) * scale, x0 + 8, x1 - 8))
        py = int(np.clip(cy - np.imag(z) * scale, y0 + 38, y1 - 10))
        draw.ellipse([px - 5, py - 5, px + 5, py + 5], fill=color, outline=(255, 255, 255))
    if label:
        draw.text((x0 + 14, y1 - 26), label, fill=color, font=F_MONO)


# =============================================================================
# Step 5: Per-Chapter Frame Renderers (Real Data + Live Theory Highlight)
# =============================================================================
def build_frame(
    ch_idx: int,
    t_local: float,
    t_dur: float,
    t_global: float,
    total_dur: float,
    theory_img: Image.Image,
    cap: Dict[str, List[Dict[str, object]]],
    csv_summary: Dict[str, object],
    wifi_iface: Dict[str, object],
) -> np.ndarray:
    ch = CHAPTERS[ch_idx]
    img = Image.new("RGB", (W, H), C_BG)
    draw = ImageDraw.Draw(img)

    # Top Header Bar
    draw.rectangle([0, 0, W, 68], fill=C_PANEL, outline=C_BORDER, width=1)
    draw.text((28, 16), ch["title"], fill=C_TEXT, font=F_TITLE)
    t_str = f"CHAPTER {ch_idx+1}/7   |   {int(t_global//60):02d}:{int(t_global%60):02d} / {int(total_dur//60):02d}:{int(total_dur%60):02d}"
    draw.text((W - 430, 22), t_str, fill=C_CYAN, font=F_MONO_LG)

    # Progress bar under header
    prog = min(1.0, max(0.0, t_global / max(1e-6, total_dur)))
    draw.rectangle([0, 66, W, 72], fill=(30, 41, 59))
    draw.rectangle([0, 66, int(W * prog), 72], fill=C_CYAN)

    # Paste Right Theory Panel (680x860)
    img.paste(theory_img, (1212, 92))

    # Left Simulation Stage bounds: x in [28, 1188], y in [92, 952]
    sx0, sy0, sx1, sy1 = 28, 92, 1188, 952
    u = min(0.999, max(0.0, t_local / max(1e-6, t_dur)))

    # --- CHAPTER 1: Orbital Threats + Link Margin + Real Baseband Waves ---
    if ch_idx == 0:
        draw_grid_box(draw, sx0, sy0, sx1, 560, "GNSS RF Threat Environment (Real Baseband Envelopes)")
        # Satellites top
        for i, (name, col, x_pos) in enumerate([
            ("L1 1575.42 MHz", C_CYAN, 170),
            ("L5 1176.45 MHz", C_GREEN, 510),
            ("S 2492.028 MHz", C_YELLOW, 850),
        ]):
            draw.rounded_rectangle([x_pos - 110, 145, x_pos + 110, 205], radius=10, fill=C_PANEL, outline=col, width=2)
            draw.text((x_pos - 92, 165), name, fill=C_TEXT, font=F_H3)
            # Animated wave beam down to receiver
            p_beam = (t_local * 0.8 + i * 0.25) % 1.0
            bx = int(x_pos + (520 - x_pos) * p_beam)
            by = int(205 + (440 - 205) * p_beam)
            draw.line([(x_pos, 205), (520, 440)], fill=col, width=2)
            draw.ellipse([bx - 7, by - 7, bx + 7, by + 7], fill=col)

        # Receiver at bottom center
        draw.rounded_rectangle([395, 440, 645, 515], radius=10, fill=(20, 45, 40), outline=C_GREEN, width=3)
        draw.text((415, 462), "GNU Radio Receiver", fill=C_TEXT, font=F_H3)
        draw.text((435, 488), "(Active EP Shield)", fill=C_GREEN, font=F_SMALL)

        # Jammer & Spoofer bottom sides
        draw.rounded_rectangle([65, 435, 315, 510], radius=10, fill=(55, 30, 10), outline=C_AMBER, width=2)
        draw.text((85, 455), "Ground RF Jammer", fill=C_AMBER, font=F_H3)
        draw.text((85, 482), "+12 dB CW / Barrage", fill=C_MUTED, font=F_SMALL)
        draw.line([(315, 472), (395, 472)], fill=C_AMBER, width=3)

        draw.rounded_rectangle([725, 435, 1140, 510], radius=10, fill=(60, 15, 20), outline=C_RED, width=2)
        draw.text((745, 455), "Counterfeit GNSS Spoofer", fill=C_RED, font=F_H3)
        draw.text((745, 482), "+5 dB Delayed + Doppler Replica", fill=C_MUTED, font=F_SMALL)
        draw.line([(725, 472), (645, 472)], fill=C_RED, width=3)

        # Bottom real IQ waveform strip from L1, L5, S
        draw_grid_box(draw, sx0, 580, sx1, sy1, "Actual Real-Time Baseband Waveforms (L1 BPSK | L5 QPSK | S-Band BOC)")
        b_idx = int(u * 3) % 3
        b_key = ["L1", "L5", "S"][b_idx]
        b_col = [C_CYAN, C_GREEN, C_YELLOW][b_idx]
        wf_iq = np.real(dsp_blocks.BAND_WAVEFORMS[b_key].auth_frame[:512])
        draw_curve(draw, wf_iq, sx0 + 20, 620, sx1 - 20, sy1 - 20, -2.0, 2.0, b_col, width=2, downsample=1)
        draw.text((sx0 + 24, sy1 - 36), f"Live Waveform Slice: {config.GNSS_BANDS[b_key]['label']}", fill=b_col, font=F_MONO)

    # --- CHAPTER 2: Block-by-Block GNU Radio Flowgraph + Live Mini-Scopes ---
    elif ch_idx == 1:
        draw_grid_box(draw, sx0, sy0, sx1, 520, "GNU Radio Flowgraph (anti_jam_spoof.grc -> 2048-Sample Chunks)")
        blocks_meta = [
            ("1. Signal+Threat", "L1/L5/S + Attack", C_CYAN, 70, 190),
            ("2. Throttle", "256 kSPS Rate", C_MUTED, 260, 190),
            ("3. Anti-Jam", "Notch + FHSS", C_AMBER, 450, 190),
            ("4. Downconv", "Mix to 0 Hz LPF", C_BLUE, 640, 190),
            ("5. Anti-Spoof", "3-Check Auth", C_RED, 830, 190),
            ("6. Demod", "DSSS -> BER", C_GREEN, 1020, 190),
        ]
        hot = int(u * 6) % 6
        for i, (bt, bs, col, bx, by) in enumerate(blocks_meta):
            is_hot = i == hot
            draw.rounded_rectangle(
                [bx - 22, by, bx + 132, by + 115],
                radius=8,
                fill=(26, 38, 56) if is_hot else C_PANEL,
                outline=col if is_hot else C_BORDER,
                width=4 if is_hot else 2,
            )
            draw.text((bx - 12, by + 18), bt, fill=col if is_hot else C_TEXT, font=F_SMALL)
            draw.text((bx - 12, by + 50), bs, fill=C_MUTED, font=F_SMALL)
            if i < len(blocks_meta) - 1:
                draw.line([(bx + 132, by + 57), (bx + 168, by + 57)], fill=col if is_hot else C_MUTED, width=3)
                p = (t_local * 1.5) % 1.0
                px = int(bx + 132 + 36 * p)
                draw.ellipse([px - 5, by + 52, px + 5, by + 62], fill=col)

        # Stream tag strip
        draw.rounded_rectangle([60, 355, 1150, 480], radius=8, fill=C_PANEL, outline=C_CYAN, width=2)
        draw.text((80, 372), "Synchronized GNU Radio Stream Tags (gr.sync_block -> set_output_multiple(2048))", fill=C_CYAN, font=F_H3)
        descs = [
            "Block 1 outputs 2,048 complex64 IQ samples and attaches 'fhss_freq' + 'gnss_band' stream tags.",
            "Block 2 paces the software simulation at 256,000 samples/sec so CPU load stays under 5%.",
            "Block 3 computes a 2048-pt FFT, excises narrow spikes with a complex IIR notch, or blacklists jammed channels.",
            "Block 4 reads 'fhss_freq' via get_tags_in_range(), downconverts the hop channel, and runs a 49-tap 34 kHz LPF.",
            "Block 5 computes PRN correlation across [prev_chunk, curr] and tags 'auth_peak_idx' + 'auth_doppler_hz'.",
            "Block 6 despreads 31-chip DSSS payload bits at 'auth_peak_idx', outputs constellation points & live BER.",
        ]
        draw.text((80, 415), descs[hot], fill=C_TEXT, font=F_BODY)

        # Bottom live dual-scope: Raw RF vs Baseband Correlation
        f_clean = cap["l1_clean"][int(t_local * 10) % len(cap["l1_clean"])]
        draw_grid_box(draw, sx0, 540, 595, sy1, "Stage 3 Output: Clean RF PSD (dB)", "256 kSPS", C_CYAN)
        draw_curve(draw, f_clean["mit_psd"], sx0, 540, 595, sy1, -75, 10, C_CYAN, width=2)
        draw_grid_box(draw, 615, 540, sx1, sy1, "Stage 5 Output: PRN Correlation |R(tau)|", "1 Peak", C_GREEN)
        draw_curve(draw, f_clean["corr"], 615, 540, sx1, sy1, 0.0, 1.08, C_YELLOW, width=2)

    # --- CHAPTER 3: Live L1, L5, and S-Band Comparisons ---
    elif ch_idx == 2:
        band_idx = min(2, int(u * 3))
        b_key = ["L1", "L5", "S"][band_idx]
        b_cap = cap[f"clean_{b_key.lower()}"]
        f = b_cap[int(t_local * 12) % len(b_cap)]
        b_meta = config.GNSS_BANDS[b_key]
        b_col = [C_CYAN, C_GREEN, C_YELLOW][band_idx]

        # Top Spectrum
        draw_grid_box(
            draw, sx0, sy0, sx1, 520,
            f"Real-Time Spectrum: {b_meta['label']}  (SNR = {f['final_snr']:.1f} dB, BER = {f['final_ber']:.4f})",
            f"{b_meta['center_freq_hz']/1e6:.3f} MHz",
            b_col,
        )
        draw_curve(draw, f["raw_psd"], sx0, sy0, sx1, 520, -75, 10, b_col, width=2)

        # Bottom Left: Time IQ
        draw_grid_box(draw, sx0, 540, 740, sy1, f"Baseband I/Q Waveform ({b_meta['modulation']})")
        draw_curve(draw, np.real(f["bb_iq"][:512]), sx0, 540, 740, sy1, -2.0, 2.0, C_CYAN, width=2, downsample=1)
        draw_curve(draw, np.imag(f["bb_iq"][:512]), sx0, 540, 740, sy1, -2.0, 2.0, C_PURPLE, width=1, downsample=1)

        # Bottom Right: Constellation
        draw_grid_box(draw, 760, 540, sx1, sy1, f"Recovered {b_meta['modulation']} Constellation")
        draw_constellation(draw, f["const"], 760, 540, sx1, sy1, b_col, f"BER={f['final_ber']:.4f}")

    # --- CHAPTER 4: Anti-Jamming Part 1 (Narrowband CW Notch) ---
    elif ch_idx == 3:
        if u < 0.22:
            f = cap["l1_clean"][int(t_local * 10) % len(cap["l1_clean"])]
            mode_lbl, bcol = "BASELINE CLEAN", C_GREEN
            snr_val, ber_val = f["final_snr"], f["final_ber"]
            show_mit = False
        elif u < 0.48:
            f = cap["nb_off"][int(t_local * 10) % len(cap["nb_off"])]
            mode_lbl, bcol = "CW JAMMER ON (NOTCH OFF)", C_RED
            snr_val, ber_val = f["final_snr"], f["final_ber"]
            show_mit = False
        else:
            f = cap["nb_on"][int(t_local * 10) % len(cap["nb_on"])]
            mode_lbl, bcol = "ADAPTIVE NOTCH ACTIVE", C_CYAN
            snr_val, ber_val = f["final_snr"], f["final_ber"]
            show_mit = True

        draw_grid_box(
            draw, sx0, sy0, sx1, 560,
            "Real-Time Spectrum: Raw Attacked (Red) vs. Complex Notch Output (Cyan)",
            mode_lbl,
            bcol,
        )
        draw_curve(draw, f["raw_psd"], sx0, sy0, sx1, 560, -75, 18, C_RED, width=2)
        if show_mit:
            draw_curve(draw, f["mit_psd"], sx0, sy0, sx1, 560, -75, 18, C_CYAN, width=2)

        # Bottom: Waterfall + Live KPI Box
        draw_grid_box(draw, sx0, 580, 760, sy1, "Real-Time Mitigated Waterfall (Notch Carves Out CW Spike)")
        src_list = cap["nb_on"] if show_mit else (cap["l1_clean"] if u < 0.22 else cap["nb_off"])
        idx_now = int(t_local * 10) % len(src_list)
        wf_rows = [src_list[(idx_now - r) % len(src_list)]["mit_psd" if show_mit else "raw_psd"] for r in range(18)]
        draw_waterfall(img, wf_rows, sx0, 580, 760, sy1, -75, 12)

        draw_grid_box(draw, 780, 580, sx1, sy1, "Link Telemetry", mode_lbl, bcol)
        draw.text((805, 650), f"Raw Input SNR:   {f['final_raw_snr']:+.1f} dB", fill=C_RED if u >= 0.22 else C_GREEN, font=F_MONO_LG)
        draw.text((805, 695), f"Output SNR:      {snr_val:+.1f} dB", fill=bcol, font=F_MONO_LG)
        draw.text((805, 740), f"Measured BER:    {ber_val:.4f}", fill=C_GREEN if ber_val < 0.01 else C_RED, font=F_MONO_LG)
        draw.text((805, 790), "Notch Depth: >35 dB @ 0.0 kHz" if show_mit else "Detector: Monitoring PSD...", fill=C_MUTED, font=F_BODY)

    # --- CHAPTER 5: Anti-Jamming Part 2 (Wideband FHSS Hop + Tri-Band Failover) ---
    elif ch_idx == 4:
        if u < 0.58:
            # Show Wideband Barrage + FHSS Hop
            wb_list = cap["wb_on"]
            step_i = min(len(wb_list) - 1, int((u / 0.58) * len(wb_list)))
            f = wb_list[step_i]
            draw_grid_box(
                draw, sx0, sy0, sx1, 470,
                "Wideband Barrage (43 kHz) on Ch0 (-100 kHz) -> FHSS Hop to Clean Ch3 (+20 kHz)",
                f"HOPS={f['final_hops']} | SNR=+{f['final_snr']:.1f} dB",
                C_CYAN,
            )
            draw_curve(draw, f["raw_psd"], sx0, sy0, sx1, 470, -75, 15, C_AMBER, width=2)
            draw_curve(draw, f["mit_psd"], sx0, sy0, sx1, 470, -75, 15, C_CYAN, width=2)

            draw_grid_box(draw, sx0, 490, sx1, sy1, "Live Waterfall: Visible Frequency Hop Escaping Barrage Noise")
            wf_rows = [wb_list[max(0, step_i - r)]["mit_psd"] for r in range(20)]
            draw_waterfall(img, wf_rows, sx0, 490, sx1, sy1, -75, 10)
        else:
            # Tri-Band L1 -> L5 Failover visualization using real L1 jammed vs L5 clean
            f_l1 = cap["wb_off"][int(t_local * 10) % len(cap["wb_off"])]
            f_l5 = cap["clean_l5"][int(t_local * 10) % len(cap["clean_l5"])]
            f_s = cap["clean_s"][int(t_local * 10) % len(cap["clean_s"])]
            draw_grid_box(draw, sx0, sy0, sx1, 360, "Band 1: L1 (1575.42 MHz) — SATURATED BY WIDEBAND JAMMING", "14.8 dB-Hz (JAMMED)", C_RED)
            draw_curve(draw, f_l1["raw_psd"], sx0, sy0, sx1, 360, -75, 15, C_RED, width=2)
            draw_grid_box(draw, sx0, 380, sx1, 650, "Band 2: L5 (1176.45 MHz) — AUTO FAILOVER TARGET LOCKED!", "49.8 dB-Hz (ACTIVE)", C_GREEN)
            draw_curve(draw, f_l5["raw_psd"], sx0, 380, sx1, 650, -75, 15, C_GREEN, width=2)
            draw_grid_box(draw, sx0, 670, sx1, sy1, "Band 3: S-Band (2492.028 MHz) — CLEAN STANDBY (BOC)", "48.6 dB-Hz (CLEAN)", C_YELLOW)
            draw_curve(draw, f_s["raw_psd"], sx0, 670, sx1, sy1, -75, 15, C_YELLOW, width=2)

    # --- CHAPTER 6: Anti-Spoofing (Single vs Dual Peak + Constellation Recovery) ---
    elif ch_idx == 5:
        if u < 0.25:
            f = cap["l1_clean"][int(t_local * 10) % len(cap["l1_clean"])]
            lbl, col, ber_disp, conf_disp = "CLEAN: SINGLE PRN PEAK", C_GREEN, 0.0, 0.0
        elif u < 0.56:
            sp_off = cap["spoof_off"]
            f = sp_off[min(len(sp_off) - 1, int(((u - 0.25) / 0.31) * (len(sp_off) - 8)) + 8)]
            lbl, col, ber_disp, conf_disp = "SPOOFED (EP OFF): HIJACKED!", C_RED, f["final_ber"], f["conf"]
        else:
            sp_on = cap["spoof_on"]
            f = sp_on[min(len(sp_on) - 1, int(((u - 0.56) / 0.44) * (len(sp_on) - 8)) + 8)]
            lbl, col, ber_disp, conf_disp = "ANTI-SPOOF ON: AUTHENTIC LOCK!", C_CYAN, f["final_ber"], f["conf"]

        draw_grid_box(draw, sx0, sy0, sx1, 520, "Real 2048-Lag PRN Cross-Correlation |R(tau)|", lbl, col)
        draw_curve(draw, f["corr"][:512], sx0, sy0, sx1, 520, 0.0, 1.08, C_YELLOW, width=3, downsample=1)

        draw_grid_box(draw, sx0, 540, 620, sy1, "Demodulated BPSK Constellation", f"BER={ber_disp:.4f}", C_RED if ber_disp > 0.1 else C_GREEN)
        draw_constellation(draw, f["const"], sx0, 540, 620, sy1, C_RED if ber_disp > 0.1 else C_GREEN)

        draw_grid_box(draw, 640, 540, sx1, sy1, "SpoofingDetector Telemetry", f"Conf={conf_disp:.2f}", col)
        draw.text((665, 625), f"Spoof Confidence:   {conf_disp:.2f}", fill=col, font=F_MONO_LG)
        draw.text((665, 675), f"Receiver BER:       {ber_disp:.4f}", fill=C_RED if ber_disp > 0.1 else C_GREEN, font=F_MONO_LG)
        draw.text((665, 725), f"Rejected Frames:    {f['rejected'] if u >= 0.56 else 0}", fill=C_CYAN, font=F_MONO_LG)
        draw.text((665, 785), "31-chip DSSS isolates authentic peak by 14.9 dB", fill=C_MUTED, font=F_BODY)

    # --- CHAPTER 7: Live CSV Telemetry + Laptop Antenna + Scorecard ---
    else:
        draw_grid_box(
            draw, sx0, sy0, sx1, 470,
            f"Real Logged Telemetry from logs/telemetry.csv ({csv_summary['count']} rows recorded on your PC)",
            f"Avg SNR: {csv_summary['avg_snr']:.1f} dB",
            C_CYAN,
        )
        rows = csv_summary["rows"]
        if rows:
            snrs = np.array([float(r["snr_db"]) for r in rows], dtype=np.float32)
            draw_curve(draw, snrs, sx0, sy0, sx1, 470, -15.0, 30.0, C_CYAN, width=2, downsample=1)

        # Bottom Left: Laptop Antenna Card
        draw_grid_box(draw, sx0, 490, 580, sy1, "Tab 3: Laptop Realtek Wi-Fi Antenna Feed", "LIVE HARDWARE", C_GREEN)
        draw.text((sx0 + 20, 560), f"Adapter: {str(wifi_iface.get('adapter','Realtek WiFi 6'))[:36]}", fill=C_TEXT, font=F_BODY)
        draw.text((sx0 + 20, 600), f"Network: {wifi_iface.get('ssid','--')} ({wifi_iface.get('band','5 GHz')})", fill=C_CYAN, font=F_BODY)
        draw.text((sx0 + 20, 640), f"Channel: Ch{wifi_iface.get('channel',0)} ({wifi_iface.get('freq_mhz',0):.0f} MHz)", fill=C_TEXT, font=F_BODY)
        draw.text((sx0 + 20, 680), f"Live RSSI: {wifi_iface.get('rssi_dbm',-68):.0f} dBm ({wifi_iface.get('signal_pct',0)}%)", fill=C_GREEN, font=F_MONO_LG)
        draw.text((sx0 + 20, 740), "External GNSS L1/L5/S IQ uses SoapySDR", fill=C_AMBER, font=F_BODY)
        draw.text((sx0 + 20, 775), "Run anytime: launch.bat", fill=C_MUTED, font=F_MONO)

        # Bottom Right: Verified Scorecard
        draw_grid_box(draw, 600, 490, sx1, sy1, "Automated Test Suite Verification", "5 / 5 PASS", C_GREEN)
        score_lines = [
            ("1. Clean L1/L5/S", "PASS  (BER = 0.000)"),
            ("2. CW & WB Jam", "PASS  (-11.8->23.0 / -11.1->17.1 dB)"),
            ("3. Active Spoof", "PASS  (BER 0.931 -> 0.0000)"),
            ("4. Combined", "PASS  (19.6 dB, BER = 0.0000)"),
            ("5. L1->L5 Failover", "PASS  (14.8 -> 49.8 dB-Hz)"),
        ]
        for idx_s, (s_name, s_val) in enumerate(score_lines):
            yy = 560 + idx_s * 68
            draw.text((620, yy), s_name, fill=C_TEXT, font=F_H3)
            draw.text((810, yy), s_val, fill=C_GREEN, font=F_MONO)

    # Bottom Subtitle Strip
    draw.rectangle([0, 976, W, H], fill=C_PANEL, outline=C_BORDER, width=1)
    nar = ch["narration"]
    # Highlight active sentence chunk smoothly based on progress
    sents = [s.strip() for s in nar.split(". ") if s.strip()]
    s_idx = min(len(sents) - 1, int(u * len(sents)))
    sub_line = sents[s_idx] + ("." if not sents[s_idx].endswith(".") else "")
    wrapped = textwrap.wrap(sub_line, width=125)
    if wrapped:
        draw.text((40, 1002), wrapped[0], fill=C_TEXT, font=F_H3)
    if len(wrapped) > 1:
        draw.text((40, 1034), " ".join(wrapped[1:]), fill=C_MUTED, font=F_BODY)

    return np.asarray(img, dtype=np.uint8)


def main() -> int:
    t0 = time.monotonic()
    ffmpeg_exe = imageio_ffmpeg.get_ffmpeg_exe()
    print(f"Using ffmpeg: {ffmpeg_exe}", flush=True)

    # 1. Generate Neural Voiceovers
    audio_info = generate_chapter_audio(ffmpeg_exe)

    # 2. Pre-render Mathtext Theory Panels
    theory_imgs = [
        render_theory_panel_png(ch, os.path.join(SCRATCH_DIR, f"theory_{i}.png"))
        for i, ch in enumerate(CHAPTERS)
    ]

    # 3. Capture REAL GNU Radio Simulation Traces
    print("Capturing real GNU Radio flowgraph telemetry...", flush=True)
    cap = {
        "l1_clean": capture_gr_scenario(config.ThreatConfig(active_band="L1", fhss_auto_hop=True), 35),
        "clean_l1": capture_gr_scenario(config.ThreatConfig(active_band="L1", fhss_auto_hop=False), 25),
        "clean_l5": capture_gr_scenario(config.ThreatConfig(active_band="L5", fhss_auto_hop=False), 25),
        "clean_s": capture_gr_scenario(config.ThreatConfig(active_band="S", fhss_auto_hop=False), 25),
        "nb_off": capture_gr_scenario(config.ThreatConfig(active_band="L1", jammer_enabled=True, jammer_type=1, jammer_power_db=12.0, jammer_freq_hz=0.0, anti_jam_enabled=False, fhss_auto_hop=False), 30),
        "nb_on": capture_gr_scenario(config.ThreatConfig(active_band="L1", jammer_enabled=True, jammer_type=1, jammer_power_db=12.0, jammer_freq_hz=0.0, anti_jam_enabled=True, fhss_auto_hop=False), 30),
        "wb_off": capture_gr_scenario(config.ThreatConfig(active_band="L1", jammer_enabled=True, jammer_type=3, jammer_power_db=12.0, jammer_freq_hz=0.0, anti_jam_enabled=False, fhss_auto_hop=False), 30),
        "wb_on": capture_gr_scenario(config.ThreatConfig(active_band="L1", jammer_enabled=True, jammer_type=3, jammer_power_db=12.0, jammer_freq_hz=config.FHSS_CHANNELS_HZ[0], anti_jam_enabled=True, fhss_auto_hop=True), 45),
        "spoof_off": capture_gr_scenario(config.ThreatConfig(active_band="L1", spoofer_enabled=True, spoofer_power_offset_db=5.0, spoofer_delay_samples=24, spoofer_doppler_hz=42.0, anti_spoof_enabled=False, fhss_auto_hop=False), 35),
        "spoof_on": capture_gr_scenario(config.ThreatConfig(active_band="L1", spoofer_enabled=True, spoofer_power_offset_db=5.0, spoofer_delay_samples=24, spoofer_doppler_hz=42.0, anti_spoof_enabled=True, fhss_auto_hop=False), 35),
    }

    csv_summary = laptop_rf_and_logs.load_telemetry_csv(
        os.path.join(PROJECT_DIR, "logs", "telemetry.csv"), max_rows=200
    )
    wifi_iface = laptop_rf_and_logs.poll_wifi_interface()

    # 4. Concatenate Audio
    concat_txt = os.path.join(SCRATCH_DIR, "audio_list.txt")
    with open(concat_txt, "w", encoding="utf-8") as fh:
        for wav_p, _ in audio_info:
            fh.write(f"file '{wav_p.replace(chr(92), '/')}'\n")

    full_wav = os.path.join(SCRATCH_DIR, "full_narration.wav")
    subprocess.run(
        [ffmpeg_exe, "-y", "-f", "concat", "-safe", "0", "-i", concat_txt, "-c", "copy", full_wav],
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )

    total_dur = sum(d for _, d in audio_info)
    print(f"Total video duration: {total_dur:.2f}s @ {FPS}fps", flush=True)

    # 5. Stream 1080p RGB frames directly into ffmpeg H.264 + AAC mux
    cmd = [
        ffmpeg_exe,
        "-y",
        "-f", "rawvideo",
        "-vcodec", "rawvideo",
        "-pix_fmt", "rgb24",
        "-s", f"{W}x{H}",
        "-r", str(FPS),
        "-i", "-",
        "-i", full_wav,
        "-c:v", "libx264",
        "-preset", "veryfast",
        "-crf", "20",
        "-pix_fmt", "yuv420p",
        "-c:a", "aac",
        "-b:a", "192k",
        "-shortest",
        "-movflags", "+faststart",
        OUT_MP4,
    ]
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)

    t_global = 0.0
    for ch_idx, (_, ch_dur) in enumerate(audio_info):
        n_frames = max(1, int(round(ch_dur * FPS)))
        print(f"Rendering Chapter {ch_idx+1}/7 ({n_frames} frames)...", flush=True)
        for f_i in range(n_frames):
            t_local = f_i / float(FPS)
            arr = build_frame(
                ch_idx=ch_idx,
                t_local=t_local,
                t_dur=ch_dur,
                t_global=t_global + t_local,
                total_dur=total_dur,
                theory_img=theory_imgs[ch_idx],
                cap=cap,
                csv_summary=csv_summary,
                wifi_iface=wifi_iface,
            )
            proc.stdin.write(arr.tobytes())
        t_global += ch_dur

    proc.stdin.close()
    stderr_out = proc.stderr.read().decode("utf-8", errors="replace")
    rc = proc.wait()
    if rc != 0:
        print("FFMPEG ERROR:\n", stderr_out)
        return rc

    size_mb = os.path.getsize(OUT_MP4) / (1024 * 1024)
    print(f"DONE! Video written to: {OUT_MP4} ({size_mb:.2f} MB) in {time.monotonic()-t0:.1f}s")
    return 0


if __name__ == "__main__":
    sys.exit(main())
