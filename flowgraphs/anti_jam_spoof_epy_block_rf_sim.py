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
    """Signal + Threat Simulator (FHSS DSSS/BPSK + AWGN + Jammer + Spoofer)."""

    def __init__(
        self,
        jammer_on=False,
        jammer_type=1,
        jammer_power_db=10.0,
        jammer_freq_hz=-100000.0,
        spoofer_on=False,
        spoofer_power_db=4.5,
        spoofer_delay=24,
        fhss_auto_hop=True,
    ):
        gr.sync_block.__init__(
            self,
            name="Signal + Threat Simulator",
            in_sig=None,
            out_sig=[np.complex64],
        )
        self.set_output_multiple(config.CHUNK_SIZE)
        self.jammer_on = jammer_on
        self.jammer_type = jammer_type
        self.jammer_power_db = jammer_power_db
        self.jammer_freq_hz = jammer_freq_hz
        self.spoofer_on = spoofer_on
        self.spoofer_power_db = spoofer_power_db
        self.spoofer_delay = spoofer_delay
        self.fhss_auto_hop = fhss_auto_hop

        tc, tl, fc, _ = dsp_blocks.get_shared_sim_context()
        self._tc = tc
        self._tl = tl
        self._impl = dsp_blocks.SignalAndThreatSource(tc, tl, fc, config.SAMPLE_RATE)

    def work(self, input_items, output_items):
        with self._tl:
            self._tc.jammer_enabled = bool(self.jammer_on)
            self._tc.jammer_type = int(self.jammer_type)
            self._tc.jammer_power_db = float(self.jammer_power_db)
            self._tc.jammer_freq_hz = float(self.jammer_freq_hz)
            self._tc.spoofer_enabled = bool(self.spoofer_on)
            self._tc.spoofer_power_offset_db = float(self.spoofer_power_db)
            self._tc.spoofer_delay_samples = int(self.spoofer_delay)
            self._tc.fhss_auto_hop = bool(self.fhss_auto_hop)
        out = output_items[0]
        n = len(out)
        pos = 0
        n_wr = self.nitems_written(0)
        while pos + config.CHUNK_SIZE <= n:
            self._impl._generate_chunk(
                out[pos : pos + config.CHUNK_SIZE], n_wr + pos, tag_host=self
            )
            pos += config.CHUNK_SIZE
        return n
