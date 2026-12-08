#!/usr/bin/env python3
# -*- coding: utf-8 -*-

#
# SPDX-License-Identifier: GPL-3.0
#
# GNU Radio Python Flow Graph
# Title: Anti-Jamming & Anti-Spoofing SDR Simulator
# Author: RF/SDR Systems Engineer
# Description: Interactive GNU Radio 3.10+ Anti-Jamming & Anti-Spoofing Simulation Flowgraph
# GNU Radio version: 3.10.12.0

from PyQt5 import Qt
from gnuradio import qtgui
from PyQt5 import QtCore
from PyQt5.QtCore import QObject, pyqtSlot
from gnuradio import blocks
from gnuradio import gr
from gnuradio.filter import firdes
from gnuradio.fft import window
import sys
import signal
from PyQt5 import Qt
from argparse import ArgumentParser
from gnuradio.eng_arg import eng_float, intx
from gnuradio import eng_notation
import anti_jam_spoof_epy_block_anti_jam as epy_block_anti_jam  # embedded python block
import anti_jam_spoof_epy_block_anti_spoof as epy_block_anti_spoof  # embedded python block
import anti_jam_spoof_epy_block_demod as epy_block_demod  # embedded python block
import anti_jam_spoof_epy_block_downconv as epy_block_downconv  # embedded python block
import anti_jam_spoof_epy_block_rf_sim as epy_block_rf_sim  # embedded python block
import sip
import threading



class anti_jam_spoof(gr.top_block, Qt.QWidget):

    def __init__(self):
        gr.top_block.__init__(self, "Anti-Jamming & Anti-Spoofing SDR Simulator", catch_exceptions=True)
        Qt.QWidget.__init__(self)
        self.setWindowTitle("Anti-Jamming & Anti-Spoofing SDR Simulator")
        qtgui.util.check_set_qss()
        try:
            self.setWindowIcon(Qt.QIcon.fromTheme('gnuradio-grc'))
        except BaseException as exc:
            print(f"Qt GUI: Could not set Icon: {str(exc)}", file=sys.stderr)
        self.top_scroll_layout = Qt.QVBoxLayout()
        self.setLayout(self.top_scroll_layout)
        self.top_scroll = Qt.QScrollArea()
        self.top_scroll.setFrameStyle(Qt.QFrame.NoFrame)
        self.top_scroll_layout.addWidget(self.top_scroll)
        self.top_scroll.setWidgetResizable(True)
        self.top_widget = Qt.QWidget()
        self.top_scroll.setWidget(self.top_widget)
        self.top_layout = Qt.QVBoxLayout(self.top_widget)
        self.top_grid_layout = Qt.QGridLayout()
        self.top_layout.addLayout(self.top_grid_layout)

        self.settings = Qt.QSettings("gnuradio/flowgraphs", "anti_jam_spoof")

        try:
            geometry = self.settings.value("geometry")
            if geometry:
                self.restoreGeometry(geometry)
        except BaseException as exc:
            print(f"Qt GUI: Could not restore geometry: {str(exc)}", file=sys.stderr)

        self._lock = threading.RLock()
        self.flowgraph_started = threading.Event()

        ##################################################
        # Variables
        ##################################################
        self.spoofer_power_db = spoofer_power_db = 4.5
        self.spoofer_on = spoofer_on = False
        self.spoofer_delay = spoofer_delay = 24
        self.samp_rate = samp_rate = 256000
        self.jammer_type = jammer_type = 1
        self.jammer_power_db = jammer_power_db = 10
        self.jammer_on = jammer_on = False
        self.jammer_freq_hz = jammer_freq_hz = -100000
        self.fhss_auto_hop = fhss_auto_hop = True
        self.anti_spoof_on = anti_spoof_on = True
        self.anti_jam_on = anti_jam_on = True

        ##################################################
        # Blocks
        ##################################################

        self._spoofer_power_db_range = qtgui.Range(-3, 12, 0.5, 4.5, 150)
        self._spoofer_power_db_win = qtgui.RangeWidget(self._spoofer_power_db_range, self.set_spoofer_power_db, "Spoofer Power Offset (dB)", "counter_slider", float, QtCore.Qt.Horizontal)
        self.top_grid_layout.addWidget(self._spoofer_power_db_win, 1, 1, 1, 1)
        for r in range(1, 2):
            self.top_grid_layout.setRowStretch(r, 1)
        for c in range(1, 2):
            self.top_grid_layout.setColumnStretch(c, 1)
        _spoofer_on_check_box = Qt.QCheckBox("Spoofer ON")
        self._spoofer_on_choices = {True: True, False: False}
        self._spoofer_on_choices_inv = dict((v,k) for k,v in self._spoofer_on_choices.items())
        self._spoofer_on_callback = lambda i: Qt.QMetaObject.invokeMethod(_spoofer_on_check_box, "setChecked", Qt.Q_ARG("bool", self._spoofer_on_choices_inv[i]))
        self._spoofer_on_callback(self.spoofer_on)
        _spoofer_on_check_box.stateChanged.connect(lambda i: self.set_spoofer_on(self._spoofer_on_choices[bool(i)]))
        self.top_grid_layout.addWidget(_spoofer_on_check_box, 1, 0, 1, 1)
        for r in range(1, 2):
            self.top_grid_layout.setRowStretch(r, 1)
        for c in range(0, 1):
            self.top_grid_layout.setColumnStretch(c, 1)
        self._spoofer_delay_range = qtgui.Range(8, 96, 1, 24, 150)
        self._spoofer_delay_win = qtgui.RangeWidget(self._spoofer_delay_range, self.set_spoofer_delay, "Spoofer Delay (samples)", "counter_slider", int, QtCore.Qt.Horizontal)
        self.top_grid_layout.addWidget(self._spoofer_delay_win, 1, 2, 1, 1)
        for r in range(1, 2):
            self.top_grid_layout.setRowStretch(r, 1)
        for c in range(2, 3):
            self.top_grid_layout.setColumnStretch(c, 1)
        # Create the options list
        self._jammer_type_options = [1, 2, 3]
        # Create the labels list
        self._jammer_type_labels = ['CW Tone', 'Swept Chirp', 'Wideband Barrage']
        # Create the combo box
        self._jammer_type_tool_bar = Qt.QToolBar(self)
        self._jammer_type_tool_bar.addWidget(Qt.QLabel("Jammer Type" + ": "))
        self._jammer_type_combo_box = Qt.QComboBox()
        self._jammer_type_tool_bar.addWidget(self._jammer_type_combo_box)
        for _label in self._jammer_type_labels: self._jammer_type_combo_box.addItem(_label)
        self._jammer_type_callback = lambda i: Qt.QMetaObject.invokeMethod(self._jammer_type_combo_box, "setCurrentIndex", Qt.Q_ARG("int", self._jammer_type_options.index(i)))
        self._jammer_type_callback(self.jammer_type)
        self._jammer_type_combo_box.currentIndexChanged.connect(
            lambda i: self.set_jammer_type(self._jammer_type_options[i]))
        # Create the radio buttons
        self.top_grid_layout.addWidget(self._jammer_type_tool_bar, 0, 1, 1, 1)
        for r in range(0, 1):
            self.top_grid_layout.setRowStretch(r, 1)
        for c in range(1, 2):
            self.top_grid_layout.setColumnStretch(c, 1)
        self._jammer_power_db_range = qtgui.Range(-5, 25, 1, 10, 150)
        self._jammer_power_db_win = qtgui.RangeWidget(self._jammer_power_db_range, self.set_jammer_power_db, "Jammer Power (dB)", "counter_slider", float, QtCore.Qt.Horizontal)
        self.top_grid_layout.addWidget(self._jammer_power_db_win, 0, 2, 1, 1)
        for r in range(0, 1):
            self.top_grid_layout.setRowStretch(r, 1)
        for c in range(2, 3):
            self.top_grid_layout.setColumnStretch(c, 1)
        _jammer_on_check_box = Qt.QCheckBox("Jammer ON")
        self._jammer_on_choices = {True: True, False: False}
        self._jammer_on_choices_inv = dict((v,k) for k,v in self._jammer_on_choices.items())
        self._jammer_on_callback = lambda i: Qt.QMetaObject.invokeMethod(_jammer_on_check_box, "setChecked", Qt.Q_ARG("bool", self._jammer_on_choices_inv[i]))
        self._jammer_on_callback(self.jammer_on)
        _jammer_on_check_box.stateChanged.connect(lambda i: self.set_jammer_on(self._jammer_on_choices[bool(i)]))
        self.top_grid_layout.addWidget(_jammer_on_check_box, 0, 0, 1, 1)
        for r in range(0, 1):
            self.top_grid_layout.setRowStretch(r, 1)
        for c in range(0, 1):
            self.top_grid_layout.setColumnStretch(c, 1)
        self._jammer_freq_hz_range = qtgui.Range(-115000, 115000, 1000, -100000, 150)
        self._jammer_freq_hz_win = qtgui.RangeWidget(self._jammer_freq_hz_range, self.set_jammer_freq_hz, "Jammer Freq (Hz)", "counter_slider", float, QtCore.Qt.Horizontal)
        self.top_grid_layout.addWidget(self._jammer_freq_hz_win, 0, 3, 1, 1)
        for r in range(0, 1):
            self.top_grid_layout.setRowStretch(r, 1)
        for c in range(3, 4):
            self.top_grid_layout.setColumnStretch(c, 1)
        _fhss_auto_hop_check_box = Qt.QCheckBox("FHSS Auto-Hop ON")
        self._fhss_auto_hop_choices = {True: True, False: False}
        self._fhss_auto_hop_choices_inv = dict((v,k) for k,v in self._fhss_auto_hop_choices.items())
        self._fhss_auto_hop_callback = lambda i: Qt.QMetaObject.invokeMethod(_fhss_auto_hop_check_box, "setChecked", Qt.Q_ARG("bool", self._fhss_auto_hop_choices_inv[i]))
        self._fhss_auto_hop_callback(self.fhss_auto_hop)
        _fhss_auto_hop_check_box.stateChanged.connect(lambda i: self.set_fhss_auto_hop(self._fhss_auto_hop_choices[bool(i)]))
        self.top_grid_layout.addWidget(_fhss_auto_hop_check_box, 2, 1, 1, 1)
        for r in range(2, 3):
            self.top_grid_layout.setRowStretch(r, 1)
        for c in range(1, 2):
            self.top_grid_layout.setColumnStretch(c, 1)
        _anti_spoof_on_check_box = Qt.QCheckBox("Anti-Spoofing ON")
        self._anti_spoof_on_choices = {True: True, False: False}
        self._anti_spoof_on_choices_inv = dict((v,k) for k,v in self._anti_spoof_on_choices.items())
        self._anti_spoof_on_callback = lambda i: Qt.QMetaObject.invokeMethod(_anti_spoof_on_check_box, "setChecked", Qt.Q_ARG("bool", self._anti_spoof_on_choices_inv[i]))
        self._anti_spoof_on_callback(self.anti_spoof_on)
        _anti_spoof_on_check_box.stateChanged.connect(lambda i: self.set_anti_spoof_on(self._anti_spoof_on_choices[bool(i)]))
        self.top_grid_layout.addWidget(_anti_spoof_on_check_box, 2, 0, 1, 1)
        for r in range(2, 3):
            self.top_grid_layout.setRowStretch(r, 1)
        for c in range(0, 1):
            self.top_grid_layout.setColumnStretch(c, 1)
        _anti_jam_on_check_box = Qt.QCheckBox("Anti-Jamming ON")
        self._anti_jam_on_choices = {True: True, False: False}
        self._anti_jam_on_choices_inv = dict((v,k) for k,v in self._anti_jam_on_choices.items())
        self._anti_jam_on_callback = lambda i: Qt.QMetaObject.invokeMethod(_anti_jam_on_check_box, "setChecked", Qt.Q_ARG("bool", self._anti_jam_on_choices_inv[i]))
        self._anti_jam_on_callback(self.anti_jam_on)
        _anti_jam_on_check_box.stateChanged.connect(lambda i: self.set_anti_jam_on(self._anti_jam_on_choices[bool(i)]))
        self.top_grid_layout.addWidget(_anti_jam_on_check_box, 1, 3, 1, 1)
        for r in range(1, 2):
            self.top_grid_layout.setRowStretch(r, 1)
        for c in range(3, 4):
            self.top_grid_layout.setColumnStretch(c, 1)
        self.qtgui_waterfall_sink_x_0 = qtgui.waterfall_sink_c(
            1024, #size
            window.WIN_HANN, #wintype
            0, #fc
            samp_rate, #bw
            "FHSS Waterfall (Mitigated)", #name
            1, #number of inputs
            None # parent
        )
        self.qtgui_waterfall_sink_x_0.set_update_time(0.10)
        self.qtgui_waterfall_sink_x_0.enable_grid(False)
        self.qtgui_waterfall_sink_x_0.enable_axis_labels(True)



        labels = ['Mitigated FHSS', '', '', '', '',
                  '', '', '', '', '']
        colors = [0, 0, 0, 0, 0,
                  0, 0, 0, 0, 0]
        alphas = [1.0, 1.0, 1.0, 1.0, 1.0,
                  1.0, 1.0, 1.0, 1.0, 1.0]

        for i in range(1):
            if len(labels[i]) == 0:
                self.qtgui_waterfall_sink_x_0.set_line_label(i, "Data {0}".format(i))
            else:
                self.qtgui_waterfall_sink_x_0.set_line_label(i, labels[i])
            self.qtgui_waterfall_sink_x_0.set_color_map(i, colors[i])
            self.qtgui_waterfall_sink_x_0.set_line_alpha(i, alphas[i])

        self.qtgui_waterfall_sink_x_0.set_intensity_range(-75, 10)

        self._qtgui_waterfall_sink_x_0_win = sip.wrapinstance(self.qtgui_waterfall_sink_x_0.qwidget(), Qt.QWidget)

        self.top_grid_layout.addWidget(self._qtgui_waterfall_sink_x_0_win, 3, 2, 1, 2)
        for r in range(3, 4):
            self.top_grid_layout.setRowStretch(r, 1)
        for c in range(2, 4):
            self.top_grid_layout.setColumnStretch(c, 1)
        self.qtgui_time_sink_x_0 = qtgui.time_sink_f(
            2048, #size
            samp_rate, #samp_rate
            "PRN Cross-Correlation & Spoof Confidence", #name
            2, #number of inputs
            None # parent
        )
        self.qtgui_time_sink_x_0.set_update_time(0.10)
        self.qtgui_time_sink_x_0.set_y_axis(-0.05, 1.15)

        self.qtgui_time_sink_x_0.set_y_label('Normalized Magnitude', "")

        self.qtgui_time_sink_x_0.enable_tags(True)
        self.qtgui_time_sink_x_0.set_trigger_mode(qtgui.TRIG_MODE_FREE, qtgui.TRIG_SLOPE_POS, 0.0, 0, 0, "")
        self.qtgui_time_sink_x_0.enable_autoscale(False)
        self.qtgui_time_sink_x_0.enable_grid(True)
        self.qtgui_time_sink_x_0.enable_axis_labels(True)
        self.qtgui_time_sink_x_0.enable_control_panel(False)
        self.qtgui_time_sink_x_0.enable_stem_plot(False)


        labels = ['PRN Correlation', 'Spoof Confidence', 'Signal 3', 'Signal 4', 'Signal 5',
            'Signal 6', 'Signal 7', 'Signal 8', 'Signal 9', 'Signal 10']
        widths = [2, 2, 1, 1, 1,
            1, 1, 1, 1, 1]
        colors = ['blue', 'red', 'green', 'black', 'cyan',
            'magenta', 'yellow', 'dark red', 'dark green', 'dark blue']
        alphas = [1.0, 1.0, 1.0, 1.0, 1.0,
            1.0, 1.0, 1.0, 1.0, 1.0]
        styles = [1, 1, 1, 1, 1,
            1, 1, 1, 1, 1]
        markers = [-1, -1, -1, -1, -1,
            -1, -1, -1, -1, -1]


        for i in range(2):
            if len(labels[i]) == 0:
                self.qtgui_time_sink_x_0.set_line_label(i, "Data {0}".format(i))
            else:
                self.qtgui_time_sink_x_0.set_line_label(i, labels[i])
            self.qtgui_time_sink_x_0.set_line_width(i, widths[i])
            self.qtgui_time_sink_x_0.set_line_color(i, colors[i])
            self.qtgui_time_sink_x_0.set_line_style(i, styles[i])
            self.qtgui_time_sink_x_0.set_line_marker(i, markers[i])
            self.qtgui_time_sink_x_0.set_line_alpha(i, alphas[i])

        self._qtgui_time_sink_x_0_win = sip.wrapinstance(self.qtgui_time_sink_x_0.qwidget(), Qt.QWidget)
        self.top_grid_layout.addWidget(self._qtgui_time_sink_x_0_win, 4, 0, 1, 2)
        for r in range(4, 5):
            self.top_grid_layout.setRowStretch(r, 1)
        for c in range(0, 2):
            self.top_grid_layout.setColumnStretch(c, 1)
        self.qtgui_freq_sink_x_0 = qtgui.freq_sink_c(
            1024, #size
            window.WIN_HANN, #wintype
            0, #fc
            samp_rate, #bw
            "RF Spectrum (Raw Attacked vs. Mitigated)", #name
            2,
            None # parent
        )
        self.qtgui_freq_sink_x_0.set_update_time(0.10)
        self.qtgui_freq_sink_x_0.set_y_axis((-80), 20)
        self.qtgui_freq_sink_x_0.set_y_label('Relative Gain', 'dB')
        self.qtgui_freq_sink_x_0.set_trigger_mode(qtgui.TRIG_MODE_FREE, 0.0, 0, "")
        self.qtgui_freq_sink_x_0.enable_autoscale(False)
        self.qtgui_freq_sink_x_0.enable_grid(True)
        self.qtgui_freq_sink_x_0.set_fft_average(0.2)
        self.qtgui_freq_sink_x_0.enable_axis_labels(True)
        self.qtgui_freq_sink_x_0.enable_control_panel(False)
        self.qtgui_freq_sink_x_0.set_fft_window_normalized(False)



        labels = ['Raw Attacked Spectrum', 'Mitigated Clean Spectrum', '', '', '',
            '', '', '', '', '']
        widths = [1, 2, 1, 1, 1,
            1, 1, 1, 1, 1]
        colors = ["red", "cyan", "green", "black", "cyan",
            "magenta", "yellow", "dark red", "dark green", "dark blue"]
        alphas = [1.0, 1.0, 1.0, 1.0, 1.0,
            1.0, 1.0, 1.0, 1.0, 1.0]

        for i in range(2):
            if len(labels[i]) == 0:
                self.qtgui_freq_sink_x_0.set_line_label(i, "Data {0}".format(i))
            else:
                self.qtgui_freq_sink_x_0.set_line_label(i, labels[i])
            self.qtgui_freq_sink_x_0.set_line_width(i, widths[i])
            self.qtgui_freq_sink_x_0.set_line_color(i, colors[i])
            self.qtgui_freq_sink_x_0.set_line_alpha(i, alphas[i])

        self._qtgui_freq_sink_x_0_win = sip.wrapinstance(self.qtgui_freq_sink_x_0.qwidget(), Qt.QWidget)
        self.top_grid_layout.addWidget(self._qtgui_freq_sink_x_0_win, 3, 0, 1, 2)
        for r in range(3, 4):
            self.top_grid_layout.setRowStretch(r, 1)
        for c in range(0, 2):
            self.top_grid_layout.setColumnStretch(c, 1)
        self.qtgui_const_sink_x_0 = qtgui.const_sink_c(
            512, #size
            "Recovered DSSS/BPSK Constellation", #name
            1, #number of inputs
            None # parent
        )
        self.qtgui_const_sink_x_0.set_update_time(0.10)
        self.qtgui_const_sink_x_0.set_y_axis((-2), 2)
        self.qtgui_const_sink_x_0.set_x_axis((-2), 2)
        self.qtgui_const_sink_x_0.set_trigger_mode(qtgui.TRIG_MODE_FREE, qtgui.TRIG_SLOPE_POS, 0.0, 0, "")
        self.qtgui_const_sink_x_0.enable_autoscale(False)
        self.qtgui_const_sink_x_0.enable_grid(True)
        self.qtgui_const_sink_x_0.enable_axis_labels(True)


        labels = ['Recovered BPSK', '', '', '', '',
            '', '', '', '', '']
        widths = [1, 1, 1, 1, 1,
            1, 1, 1, 1, 1]
        colors = ["green", "red", "green", "black", "cyan",
            "magenta", "yellow", "dark red", "dark green", "dark blue"]
        styles = [0, 0, 0, 0, 0,
            0, 0, 0, 0, 0]
        markers = [0, 0, 0, 0, 0,
            0, 0, 0, 0, 0]
        alphas = [1.0, 1.0, 1.0, 1.0, 1.0,
            1.0, 1.0, 1.0, 1.0, 1.0]

        for i in range(1):
            if len(labels[i]) == 0:
                self.qtgui_const_sink_x_0.set_line_label(i, "Data {0}".format(i))
            else:
                self.qtgui_const_sink_x_0.set_line_label(i, labels[i])
            self.qtgui_const_sink_x_0.set_line_width(i, widths[i])
            self.qtgui_const_sink_x_0.set_line_color(i, colors[i])
            self.qtgui_const_sink_x_0.set_line_style(i, styles[i])
            self.qtgui_const_sink_x_0.set_line_marker(i, markers[i])
            self.qtgui_const_sink_x_0.set_line_alpha(i, alphas[i])

        self._qtgui_const_sink_x_0_win = sip.wrapinstance(self.qtgui_const_sink_x_0.qwidget(), Qt.QWidget)
        self.top_grid_layout.addWidget(self._qtgui_const_sink_x_0_win, 4, 2, 1, 2)
        for r in range(4, 5):
            self.top_grid_layout.setRowStretch(r, 1)
        for c in range(2, 4):
            self.top_grid_layout.setColumnStretch(c, 1)
        self.epy_block_rf_sim = epy_block_rf_sim.blk(jammer_on=jammer_on, jammer_type=jammer_type, jammer_power_db=jammer_power_db, jammer_freq_hz=jammer_freq_hz, spoofer_on=spoofer_on, spoofer_power_db=spoofer_power_db, spoofer_delay=spoofer_delay, fhss_auto_hop=fhss_auto_hop)
        self.epy_block_downconv = epy_block_downconv.blk()
        self.epy_block_demod = epy_block_demod.blk()
        self.epy_block_anti_spoof = epy_block_anti_spoof.blk(anti_spoof_on=anti_spoof_on)
        self.epy_block_anti_jam = epy_block_anti_jam.blk(anti_jam_on=anti_jam_on)
        self.blocks_throttle2_0 = blocks.throttle( gr.sizeof_gr_complex*1, samp_rate, True, 0 if "auto" == "auto" else max( int(float(0.1) * samp_rate) if "auto" == "time" else int(0.1), 1) )


        ##################################################
        # Connections
        ##################################################
        self.connect((self.blocks_throttle2_0, 0), (self.epy_block_anti_jam, 0))
        self.connect((self.blocks_throttle2_0, 0), (self.qtgui_freq_sink_x_0, 0))
        self.connect((self.epy_block_anti_jam, 0), (self.epy_block_downconv, 0))
        self.connect((self.epy_block_anti_jam, 0), (self.qtgui_freq_sink_x_0, 1))
        self.connect((self.epy_block_anti_jam, 0), (self.qtgui_waterfall_sink_x_0, 0))
        self.connect((self.epy_block_anti_spoof, 0), (self.epy_block_demod, 0))
        self.connect((self.epy_block_anti_spoof, 1), (self.qtgui_time_sink_x_0, 0))
        self.connect((self.epy_block_anti_spoof, 2), (self.qtgui_time_sink_x_0, 1))
        self.connect((self.epy_block_demod, 0), (self.qtgui_const_sink_x_0, 0))
        self.connect((self.epy_block_downconv, 0), (self.epy_block_anti_spoof, 0))
        self.connect((self.epy_block_rf_sim, 0), (self.blocks_throttle2_0, 0))


    def closeEvent(self, event):
        self.settings = Qt.QSettings("gnuradio/flowgraphs", "anti_jam_spoof")
        self.settings.setValue("geometry", self.saveGeometry())
        self.stop()
        self.wait()

        event.accept()

    def get_spoofer_power_db(self):
        return self.spoofer_power_db

    def set_spoofer_power_db(self, spoofer_power_db):
        with self._lock:
            self.spoofer_power_db = spoofer_power_db
            self.epy_block_rf_sim.spoofer_power_db = self.spoofer_power_db

    def get_spoofer_on(self):
        return self.spoofer_on

    def set_spoofer_on(self, spoofer_on):
        with self._lock:
            self.spoofer_on = spoofer_on
            self._spoofer_on_callback(self.spoofer_on)
            self.epy_block_rf_sim.spoofer_on = self.spoofer_on

    def get_spoofer_delay(self):
        return self.spoofer_delay

    def set_spoofer_delay(self, spoofer_delay):
        with self._lock:
            self.spoofer_delay = spoofer_delay
            self.epy_block_rf_sim.spoofer_delay = self.spoofer_delay

    def get_samp_rate(self):
        return self.samp_rate

    def set_samp_rate(self, samp_rate):
        with self._lock:
            self.samp_rate = samp_rate
            self.blocks_throttle2_0.set_sample_rate(self.samp_rate)
            self.qtgui_freq_sink_x_0.set_frequency_range(0, self.samp_rate)
            self.qtgui_time_sink_x_0.set_samp_rate(self.samp_rate)
            self.qtgui_waterfall_sink_x_0.set_frequency_range(0, self.samp_rate)

    def get_jammer_type(self):
        return self.jammer_type

    def set_jammer_type(self, jammer_type):
        with self._lock:
            self.jammer_type = jammer_type
            self._jammer_type_callback(self.jammer_type)
            self.epy_block_rf_sim.jammer_type = self.jammer_type

    def get_jammer_power_db(self):
        return self.jammer_power_db

    def set_jammer_power_db(self, jammer_power_db):
        with self._lock:
            self.jammer_power_db = jammer_power_db
            self.epy_block_rf_sim.jammer_power_db = self.jammer_power_db

    def get_jammer_on(self):
        return self.jammer_on

    def set_jammer_on(self, jammer_on):
        with self._lock:
            self.jammer_on = jammer_on
            self._jammer_on_callback(self.jammer_on)
            self.epy_block_rf_sim.jammer_on = self.jammer_on

    def get_jammer_freq_hz(self):
        return self.jammer_freq_hz

    def set_jammer_freq_hz(self, jammer_freq_hz):
        with self._lock:
            self.jammer_freq_hz = jammer_freq_hz
            self.epy_block_rf_sim.jammer_freq_hz = self.jammer_freq_hz

    def get_fhss_auto_hop(self):
        return self.fhss_auto_hop

    def set_fhss_auto_hop(self, fhss_auto_hop):
        with self._lock:
            self.fhss_auto_hop = fhss_auto_hop
            self._fhss_auto_hop_callback(self.fhss_auto_hop)
            self.epy_block_rf_sim.fhss_auto_hop = self.fhss_auto_hop

    def get_anti_spoof_on(self):
        return self.anti_spoof_on

    def set_anti_spoof_on(self, anti_spoof_on):
        with self._lock:
            self.anti_spoof_on = anti_spoof_on
            self._anti_spoof_on_callback(self.anti_spoof_on)
            self.epy_block_anti_spoof.anti_spoof_on = self.anti_spoof_on

    def get_anti_jam_on(self):
        return self.anti_jam_on

    def set_anti_jam_on(self, anti_jam_on):
        with self._lock:
            self.anti_jam_on = anti_jam_on
            self._anti_jam_on_callback(self.anti_jam_on)
            self.epy_block_anti_jam.anti_jam_on = self.anti_jam_on




def main(top_block_cls=anti_jam_spoof, options=None):

    qapp = Qt.QApplication(sys.argv)

    tb = top_block_cls()

    tb.start()
    tb.flowgraph_started.set()

    tb.show()

    def sig_handler(sig=None, frame=None):
        tb.stop()
        tb.wait()

        Qt.QApplication.quit()

    signal.signal(signal.SIGINT, sig_handler)
    signal.signal(signal.SIGTERM, sig_handler)

    timer = Qt.QTimer()
    timer.start(500)
    timer.timeout.connect(lambda: None)

    qapp.exec_()

if __name__ == '__main__':
    main()
