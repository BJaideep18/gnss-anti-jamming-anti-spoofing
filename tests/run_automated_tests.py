"""
Headless automated test suite for the GNU Radio Anti-Jamming & Anti-Spoofing simulator.

Executes pure-software GNU Radio flowgraphs without GUI clicks across 5 checks:
  1. Baseline Clean Signal (L1 BPSK, L5 QPSK, S-Band BOC)
  2. Active Jamming Attack without vs. with Anti-Jamming (NB CW Tone & Wideband Barrage)
  3. Active Spoofing Attack (without vs. with Anti-Spoofing)
  4. Combined Jamming + Spoofing Attack
  5. Multi-Band GNSS L1 -> L5/S Auto Band Failover under Wideband L1 Jamming
"""

import os
import sys
import threading
import time
from typing import Dict, List, Tuple

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from gnuradio import blocks, gr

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
)


def run_headless_flowgraph(
    threat_config: config.ThreatConfig,
    num_chunks: int = 80,
    seed: int = 101,
) -> Dict[str, object]:
    """Build and run a finite-sample headless GNU Radio flowgraph and return telemetry."""
    threat_lock = threading.Lock()
    telemetry = TelemetrySnapshot()
    fhss_controller = FHSSController(
        dwell_chunks=30,
        blacklist_ttl_chunks=120,
        auto_hop=threat_config.fhss_auto_hop,
        telemetry=telemetry,
    )

    tb = gr.top_block("HeadlessVerification")
    src = SignalAndThreatSource(
        threat_config=threat_config,
        threat_lock=threat_lock,
        fhss_controller=fhss_controller,
        sample_rate=config.SAMPLE_RATE,
        seed=seed,
    )
    head = blocks.head(gr.sizeof_gr_complex * 1, num_chunks * config.CHUNK_SIZE)
    anti_jam = JammingDetectorAndMitigator(
        threat_config=threat_config,
        threat_lock=threat_lock,
        fhss_controller=fhss_controller,
        telemetry=telemetry,
        sample_rate=config.SAMPLE_RATE,
    )
    downconv = FHSSDownconverter(
        fhss_controller=fhss_controller,
        sample_rate=config.SAMPLE_RATE,
    )
    anti_spoof = SpoofingDetector(
        threat_config=threat_config,
        threat_lock=threat_lock,
        telemetry=telemetry,
        sample_rate=config.SAMPLE_RATE,
    )
    demod = DemodulatorAndMetrics(
        telemetry=telemetry,
        sample_rate=config.SAMPLE_RATE,
    )
    null_corr = blocks.null_sink(gr.sizeof_float * 1)
    null_conf = blocks.null_sink(gr.sizeof_float * 1)
    null_const = blocks.null_sink(gr.sizeof_gr_complex * 1)

    tb.connect((src, 0), (head, 0))
    tb.connect((head, 0), (anti_jam, 0))
    tb.connect((anti_jam, 0), (downconv, 0))
    tb.connect((downconv, 0), (anti_spoof, 0))
    tb.connect((anti_spoof, 0), (demod, 0))
    tb.connect((anti_spoof, 1), (null_corr, 0))
    tb.connect((anti_spoof, 2), (null_conf, 0))
    tb.connect((demod, 0), (null_const, 0))

    observed = {
        "max_jam_flag": 0,
        "max_spoof_flag": 0,
        "max_spoof_conf": 0.0,
        "min_raw_snr": 99.0,
    }

    tb.start()
    while True:
        snap = telemetry.snapshot()
        observed["max_jam_flag"] = max(observed["max_jam_flag"], int(snap["jamming_flag"]))
        observed["max_spoof_flag"] = max(observed["max_spoof_flag"], int(snap["spoofing_flag"]))
        observed["max_spoof_conf"] = max(observed["max_spoof_conf"], float(snap["spoof_confidence"]))
        if snap["frames_processed"] >= 3:
            observed["min_raw_snr"] = min(observed["min_raw_snr"], float(snap["raw_snr_db"]))
        if snap["frames_processed"] >= num_chunks - 3:
            break
        time.sleep(0.01)

    tb.wait()
    final_snap = telemetry.snapshot()
    final_snap.update(observed)
    return final_snap


def run_triband_failover_check(num_chunks: int = 30) -> Dict[str, object]:
    """Verify simultaneous L1+L5+S health monitoring and automatic L1->L5/S failover."""
    tc = config.ThreatConfig(
        active_band="L1",
        threat_target_band="L1",
        auto_band_failover=True,
        jammer_enabled=True,
        jammer_type=config.JAMMER_TYPE_WIDEBAND,
        jammer_power_db=12.0,
        jammer_freq_hz=0.0,
        anti_jam_enabled=True,
        fhss_auto_hop=False,
    )
    tl = threading.Lock()
    tel = TelemetrySnapshot()

    tb = gr.top_block("TriBandFailoverCheck")
    tri_src = TriBandGNSSSource(tc, tl, config.SAMPLE_RATE)
    heads = [blocks.head(gr.sizeof_gr_complex * 1, num_chunks * config.CHUNK_SIZE) for _ in range(3)]
    tri_mon = TriBandHealthAnalyzer(tc, tl, tel, config.SAMPLE_RATE)
    for i in range(3):
        tb.connect((tri_src, i), (heads[i], 0))
        tb.connect((heads[i], 0), (tri_mon, i))
    tb.run()
    return tel.snapshot()


def main() -> int:
    results: List[Tuple[str, bool, str]] = []

    print("=" * 88)
    print("GNU RADIO GNSS (L1 / L5 / S-BAND) ANTI-JAMMING & ANTI-SPOOFING VERIFICATION")
    print("=" * 88)

    # -------------------------------------------------------------------------
    # Scenario 1: Baseline Clean Signals across L1 (BPSK), L5 (QPSK), S (BOC)
    # -------------------------------------------------------------------------
    res_l1 = run_headless_flowgraph(
        config.ThreatConfig(active_band="L1", fhss_auto_hop=True), num_chunks=60
    )
    res_l5 = run_headless_flowgraph(
        config.ThreatConfig(active_band="L5", fhss_auto_hop=False), num_chunks=40
    )
    res_s = run_headless_flowgraph(
        config.ThreatConfig(active_band="S", fhss_auto_hop=False), num_chunks=40
    )
    p1 = all(
        r["max_jam_flag"] == 0
        and r["max_spoof_flag"] == 0
        and r["snr_db"] >= 14.0
        and r["ber"] <= 0.01
        for r in (res_l1, res_l5, res_s)
    )
    results.append(
        (
            "1. Clean L1 / L5 / S-Band",
            p1,
            f"L1:{res_l1['snr_db']:.1f}dB(BER={res_l1['ber']:.3f}) | "
            f"L5:{res_l5['snr_db']:.1f}dB(BER={res_l5['ber']:.3f}) | "
            f"S:{res_s['snr_db']:.1f}dB(BER={res_s['ber']:.3f})",
        )
    )

    # -------------------------------------------------------------------------
    # Scenario 2: Active Jamming Attack (Without vs. With Anti-Jamming)
    # -------------------------------------------------------------------------
    res_nb_off = run_headless_flowgraph(
        config.ThreatConfig(
            active_band="L1",
            jammer_enabled=True,
            jammer_type=config.JAMMER_TYPE_TONE,
            jammer_power_db=12.0,
            jammer_freq_hz=0.0,
            anti_jam_enabled=False,
            fhss_auto_hop=False,
        ),
        num_chunks=60,
    )
    res_nb_on = run_headless_flowgraph(
        config.ThreatConfig(
            active_band="L1",
            jammer_enabled=True,
            jammer_type=config.JAMMER_TYPE_TONE,
            jammer_power_db=12.0,
            jammer_freq_hz=0.0,
            anti_jam_enabled=True,
            fhss_auto_hop=False,
        ),
        num_chunks=60,
    )
    res_wb_off = run_headless_flowgraph(
        config.ThreatConfig(
            active_band="L1",
            jammer_enabled=True,
            jammer_type=config.JAMMER_TYPE_WIDEBAND,
            jammer_power_db=12.0,
            jammer_freq_hz=0.0,
            anti_jam_enabled=False,
            fhss_auto_hop=False,
        ),
        num_chunks=60,
    )
    res_wb_on = run_headless_flowgraph(
        config.ThreatConfig(
            active_band="L1",
            jammer_enabled=True,
            jammer_type=config.JAMMER_TYPE_WIDEBAND,
            jammer_power_db=12.0,
            jammer_freq_hz=config.FHSS_CHANNELS_HZ[0],
            anti_jam_enabled=True,
            fhss_auto_hop=True,
        ),
        num_chunks=70,
    )

    p2 = (
        res_nb_off["max_jam_flag"] == 1
        and res_nb_on["max_jam_flag"] == 1
        and res_nb_on["jammer_kind_detected"] == "NARROWBAND"
        and (res_nb_on["snr_db"] - res_nb_off["snr_db"]) >= 12.0
        and res_nb_on["ber"] <= 0.02
        and res_wb_off["max_jam_flag"] == 1
        and res_wb_on["max_jam_flag"] == 1
        and (res_wb_on["snr_db"] - res_wb_off["snr_db"]) >= 12.0
        and res_wb_on["emergency_hop_count"] >= 1
        and res_wb_on["ber"] <= 0.02
    )
    results.append(
        (
            "2. Jamming (Off vs. Mitigated)",
            p2,
            f"NB({res_nb_on['jammer_kind_detected']}): {res_nb_off['snr_db']:.1f}->{res_nb_on['snr_db']:.1f} dB | "
            f"WB: {res_wb_off['snr_db']:.1f}->{res_wb_on['snr_db']:.1f} dB (Hops={res_wb_on['emergency_hop_count']})",
        )
    )

    # -------------------------------------------------------------------------
    # Scenario 3: Active Spoofing Attack (Without vs. With Anti-Spoofing)
    # -------------------------------------------------------------------------
    res_spoof_off = run_headless_flowgraph(
        config.ThreatConfig(
            active_band="L1",
            spoofer_enabled=True,
            spoofer_power_offset_db=5.0,
            spoofer_delay_samples=24,
            spoofer_doppler_hz=42.0,
            anti_jam_enabled=True,
            anti_spoof_enabled=False,
            fhss_auto_hop=True,
        ),
        num_chunks=60,
    )
    res_spoof_on = run_headless_flowgraph(
        config.ThreatConfig(
            active_band="L1",
            spoofer_enabled=True,
            spoofer_power_offset_db=5.0,
            spoofer_delay_samples=24,
            spoofer_doppler_hz=42.0,
            anti_jam_enabled=True,
            anti_spoof_enabled=True,
            fhss_auto_hop=True,
        ),
        num_chunks=70,
    )

    p3 = (
        res_spoof_on["max_spoof_flag"] == 1
        and res_spoof_on["max_spoof_conf"] >= 0.60
        and res_spoof_off["ber"] >= 0.40
        and res_spoof_on["ber"] <= 0.02
        and res_spoof_on["rejected_spoof_frames"] >= 10
        and res_spoof_on["max_jam_flag"] == 0
    )
    results.append(
        (
            "3. Active Spoofing Attack",
            p3,
            f"Flag={res_spoof_on['max_spoof_flag']}, Conf={res_spoof_on['max_spoof_conf']:.2f}, "
            f"BER: {res_spoof_off['ber']:.3f}->{res_spoof_on['ber']:.4f}, Rejected={res_spoof_on['rejected_spoof_frames']}",
        )
    )

    # -------------------------------------------------------------------------
    # Scenario 4: Combined Jamming + Spoofing Attack
    # -------------------------------------------------------------------------
    res_combo = run_headless_flowgraph(
        config.ThreatConfig(
            active_band="L1",
            jammer_enabled=True,
            jammer_type=config.JAMMER_TYPE_TONE,
            jammer_power_db=10.0,
            jammer_freq_hz=0.0,
            spoofer_enabled=True,
            spoofer_power_offset_db=4.5,
            spoofer_delay_samples=24,
            spoofer_doppler_hz=42.0,
            anti_jam_enabled=True,
            anti_spoof_enabled=True,
            fhss_auto_hop=False,
        ),
        num_chunks=70,
    )

    p4 = (
        res_combo["max_jam_flag"] == 1
        and res_combo["max_spoof_flag"] == 1
        and res_combo["snr_db"] >= 12.0
        and res_combo["ber"] <= 0.03
    )
    results.append(
        (
            "4. Combined Jamming + Spoofing",
            p4,
            f"Jam={res_combo['max_jam_flag']}, Spoof={res_combo['max_spoof_flag']} "
            f"(Conf={res_combo['max_spoof_conf']:.2f}), SNR={res_combo['snr_db']:.1f} dB, BER={res_combo['ber']:.4f}",
        )
    )

    # -------------------------------------------------------------------------
    # Scenario 5: Tri-Band Monitor + Auto Failover (L1 Jammed -> L5/S)
    # -------------------------------------------------------------------------
    res_tri = run_triband_failover_check(num_chunks=25)
    bh = res_tri["band_health"]
    p5 = (
        res_tri["active_band"] in ("L5", "S")
        and res_tri["band_failover_count"] >= 1
        and bh["L1"]["jamming_flag"] == 1
        and bh[res_tri["active_band"]]["jamming_flag"] == 0
    )
    results.append(
        (
            "5. Tri-Band Failover (L1->L5/S)",
            p5,
            f"L1={bh['L1']['cn0_dbhz']:.1f}dB-Hz(Jam={bh['L1']['jamming_flag']}) -> "
            f"Active={res_tri['active_band']}({bh[res_tri['active_band']]['cn0_dbhz']:.1f}dB-Hz)",
        )
    )

    print("\n{:<32} | {:<6} | {}".format("Scenario", "Result", "Metrics"))
    print("-" * 88)
    all_passed = True
    for name, passed, details in results:
        status_str = "PASS" if passed else "FAIL"
        all_passed = all_passed and passed
        print("{:<32} | {:<6} | {}".format(name, status_str, details))
    print("-" * 88)
    print(f"OVERALL VERIFICATION: {'ALL SCENARIOS PASSED' if all_passed else 'FAILURES DETECTED'}")
    return 0 if all_passed else 1


if __name__ == "__main__":
    sys.exit(main())
