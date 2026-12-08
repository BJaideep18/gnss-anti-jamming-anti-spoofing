import os
import sys
import numpy as np
from gnuradio import gr

_proj_dir = os.path.join(os.path.expanduser("~"), "anti_jamming_anti_spoofing_gnu")
for _p in (os.getcwd(), os.path.dirname(os.getcwd()), os.path.join(os.path.expanduser("~"), "OneDrive", "Desktop", "Desktop", "GNSS AJ AS"), _proj_dir):
    if os.path.isdir(_p) and _p not in sys.path:
        sys.path.insert(0, _p)

import config
import dsp_blocks

class blk(gr.sync_block):
    """Anti-Spoofing Detector: Power Jump + Dual-Peak PRN Corr + Doppler."""

    def __init__(self, anti_spoof_on=True):
        gr.sync_block.__init__(
            self,
            name="SpoofingDetector",
            in_sig=[np.complex64],
            out_sig=[np.complex64, np.float32, np.float32],
        )
        self.set_output_multiple(config.CHUNK_SIZE)
        self.anti_spoof_on = anti_spoof_on
        tc, tl, _, tel = dsp_blocks.get_shared_sim_context()
        self._tc = tc
        self._tl = tl
        self._impl = dsp_blocks.SpoofingDetector(tc, tl, tel, config.SAMPLE_RATE)

    def work(self, input_items, output_items):
        with self._tl:
            self._tc.anti_spoof_enabled = bool(self.anti_spoof_on)
        inp = input_items[0]
        out_bb = output_items[0]
        out_corr = output_items[1]
        out_conf = output_items[2]
        n = len(out_bb)
        n_rd = self.nitems_read(0)
        pos = 0
        while pos + config.CHUNK_SIZE <= n:
            bb, corr, conf = self._impl._process_chunk(
                inp[pos : pos + config.CHUNK_SIZE], n_rd + pos, tag_host=self
            )
            out_bb[pos : pos + config.CHUNK_SIZE] = bb
            out_corr[pos : pos + config.CHUNK_SIZE] = corr
            out_conf[pos : pos + config.CHUNK_SIZE] = conf
            pos += config.CHUNK_SIZE
        return n
