import os
import sys
import numpy as np
import pmt
from gnuradio import gr

_proj_dir = os.path.join(os.path.expanduser("~"), "anti_jamming_anti_spoofing_gnu")
for _p in (os.getcwd(), os.path.dirname(os.getcwd()), os.path.join(os.path.expanduser("~"), "OneDrive", "Desktop", "Desktop", "GNSS AJ AS"), _proj_dir):
    if os.path.isdir(_p) and _p not in sys.path:
        sys.path.insert(0, _p)

import config
import dsp_blocks

class blk(gr.sync_block):
    """Anti-Jamming: FFT PSD/PAPR Detector + Adaptive Notch + FHSS Evasion."""

    def __init__(self, anti_jam_on=True):
        gr.sync_block.__init__(
            self,
            name="JammingDetectorAndMitigator",
            in_sig=[np.complex64],
            out_sig=[np.complex64],
        )
        self.set_output_multiple(config.CHUNK_SIZE)
        self.anti_jam_on = anti_jam_on
        tc, tl, fc, tel = dsp_blocks.get_shared_sim_context()
        self._tc = tc
        self._tl = tl
        self._fc = fc
        self._impl = dsp_blocks.JammingDetectorAndMitigator(tc, tl, fc, tel, config.SAMPLE_RATE)

    def work(self, input_items, output_items):
        with self._tl:
            self._tc.anti_jam_enabled = bool(self.anti_jam_on)
        inp = input_items[0]
        out = output_items[0]
        n = len(out)
        pos = 0
        while pos + config.CHUNK_SIZE <= n:
            # Use synchronized FHSS frequency from shared controller
            _, active_f = self._fc.get_active_channel()
            chunk = inp[pos : pos + config.CHUNK_SIZE]
            psd_lin, psd_db = self._impl._compute_psd(chunk)
            noise_bin_est = max(1e-12, float(np.percentile(psd_lin, 25)) / 0.28768)
            narrow_freqs = self._impl._find_narrowband_peaks(psd_lin, psd_db)
            y = chunk
            if bool(self.anti_jam_on) and narrow_freqs:
                for slot, nf in enumerate(narrow_freqs):
                    y = self._impl._apply_complex_notch(y, nf, slot)
                mit_psd, _ = self._impl._compute_psd(y)
                mit_noise = max(1e-9, (float(np.percentile(mit_psd, 25)) / 0.28768) * self._impl._ch_bin_count)
            else:
                mit_psd = psd_lin
                mit_noise = max(1e-9, noise_bin_est * self._impl._ch_bin_count)
            ch_m = np.abs(self._impl._freqs - active_f) <= self._impl._ch_half_bw
            ex_db = 10.0 * np.log10((float(np.sum(mit_psd[ch_m])) + 1e-15) / self._impl._clean_ch_power)
            sk_m = (np.abs(self._impl._freqs - active_f) >= 21500.0) & (np.abs(self._impl._freqs - active_f) <= 26500.0)
            sk_ex_db = 10.0 * np.log10((float(np.sum(mit_psd[sk_m])) + 1e-15) / max(1e-9, (mit_noise / max(1, self._impl._ch_bin_count)) * max(1, int(np.sum(sk_m)))))
            if bool(self.anti_jam_on) and ex_db >= config.JAM_WIDEBAND_EXCESS_DB and sk_ex_db >= 7.0:
                self._fc.report_jammed_channel(active_f)
            out[pos : pos + config.CHUNK_SIZE] = y
            pos += config.CHUNK_SIZE
        return n
