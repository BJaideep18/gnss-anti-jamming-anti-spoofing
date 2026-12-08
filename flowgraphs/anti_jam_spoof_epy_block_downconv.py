import os
import sys
import numpy as np
from scipy import signal as sp_signal
from gnuradio import gr

_proj_dir = os.path.join(os.path.expanduser("~"), "anti_jamming_anti_spoofing_gnu")
for _p in (os.getcwd(), os.path.dirname(os.getcwd()), os.path.join(os.path.expanduser("~"), "OneDrive", "Desktop", "Desktop", "GNSS AJ AS"), _proj_dir):
    if os.path.isdir(_p) and _p not in sys.path:
        sys.path.insert(0, _p)

import config
import dsp_blocks

class blk(gr.sync_block):
    """Synchronized FHSS Channel Downconverter + Baseband LPF."""

    def __init__(self):
        gr.sync_block.__init__(
            self,
            name="FHSSDownconverter",
            in_sig=[np.complex64],
            out_sig=[np.complex64],
        )
        self.set_output_multiple(config.CHUNK_SIZE)
        _, _, fc, _ = dsp_blocks.get_shared_sim_context()
        self._fc = fc
        self._rx_phase = 0.0
        self._n = np.arange(config.CHUNK_SIZE, dtype=np.float64)
        cutoff = 24000.0 / (config.SAMPLE_RATE / 2.0)
        self._taps = sp_signal.firwin(49, min(0.95, cutoff)).astype(np.float32)
        self._zi = np.zeros(len(self._taps) - 1, dtype=np.complex64)

    def work(self, input_items, output_items):
        inp = input_items[0]
        out = output_items[0]
        n = len(out)
        pos = 0
        while pos + config.CHUNK_SIZE <= n:
            f_hop = self._fc.get_active_freq()
            w = 2.0 * np.pi * f_hop / float(config.SAMPLE_RATE)
            phases = self._rx_phase - w * self._n
            self._rx_phase = float((self._rx_phase - w * config.CHUNK_SIZE) % (2.0 * np.pi))
            mixed = (inp[pos : pos + config.CHUNK_SIZE] * np.exp(1j * phases)).astype(np.complex64)
            filt, self._zi = sp_signal.lfilter(self._taps, [1.0], mixed, zi=self._zi)
            out[pos : pos + config.CHUNK_SIZE] = filt.astype(np.complex64)
            pos += config.CHUNK_SIZE
        return n
