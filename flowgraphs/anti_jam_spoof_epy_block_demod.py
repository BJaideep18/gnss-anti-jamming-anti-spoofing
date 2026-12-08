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
    """DSSS Despreader & BPSK Constellation Recovery."""

    def __init__(self):
        gr.sync_block.__init__(
            self,
            name="DemodulatorAndMetrics",
            in_sig=[np.complex64],
            out_sig=[np.complex64],
        )
        self.set_output_multiple(config.CHUNK_SIZE)
        _, _, _, tel = dsp_blocks.get_shared_sim_context()
        self._impl = dsp_blocks.DemodulatorAndMetrics(tel, config.SAMPLE_RATE)

    def work(self, input_items, output_items):
        inp = input_items[0]
        out = output_items[0]
        n = len(out)
        n_rd = self.nitems_read(0)
        pos = 0
        while pos + config.CHUNK_SIZE <= n:
            out[pos : pos + config.CHUNK_SIZE] = self._impl._demod_chunk(
                inp[pos : pos + config.CHUNK_SIZE], n_rd + pos, tag_host=self
            )
            pos += config.CHUNK_SIZE
        return n
