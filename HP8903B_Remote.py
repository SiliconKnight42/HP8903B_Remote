#!/usr/bin/env python3
"""Interactive HP 8903B remote front panel backed by a physical VISA connection.

Run with Python 3.8+, PyVISA, and a compatible VISA backend; enter the
instrument's VISA resource name to enable its controls and command console.
"""

import math
import os
import re
import time
import tkinter as tk
from functools import wraps
from tkinter import messagebox, ttk

# Increment the patch component for each subsequent edit to this file.
APP_VERSION = "0.9.20"

# Keep DLL search-directory handles alive so Windows can load VISA dependencies.
_DLL_DIRECTORY_HANDLES = []
# Engineering prefixes are limited to the SI range supported by the formatter.
_ENGINEERING_PREFIXES = {
	-24: "y", -21: "z", -18: "a", -15: "f", -12: "p", -9: "n",
	-6: "u", -3: "m", 0: "", 3: "k", 6: "M", 9: "G", 12: "T",
	15: "P", 18: "E", 21: "Z", 24: "Y",
}
# Reverse the prefix lookup so parsed symbols can be converted back to powers of ten.
_PREFIX_EXPONENTS = {prefix: exponent for exponent, prefix in _ENGINEERING_PREFIXES.items()}
# Allow the instrument source time to settle before reading or changing settings.
SOURCE_SETTLE_SECONDS = 0.3
AUTO_READ_INTERVAL_MS = 250
VISA_TIMEOUT_ERROR_CODE = -1073807339


def _parse_engineering_reading(response, unit):
	"""Parse a finite numeric response with an optional SI prefix and unit."""
	number_pattern = r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[Ee][+-]?\d+)?"
	match = re.fullmatch(rf"\s*({number_pattern})\s*([yzafpnumkMGTPEZY]?)(V|Hz)?\s*", response)
	if match is None:
		raise ValueError(f"Unexpected {unit} reading: {response!r}")
	number, prefix, response_unit = match.groups()
	if response_unit and response_unit != unit:
		raise ValueError(f"Expected {unit} reading, received {response_unit}: {response!r}")
	value = float(number)
	if prefix:
		value *= 10 ** _PREFIX_EXPONENTS[prefix]
	if not math.isfinite(value):
		raise ValueError(f"Instrument returned a non-finite reading: {response!r}")
	return value


def _parse_decibel_reading(response, unit):
	"""Parse a finite decibel response while tolerating an omitted suffix."""
	number_pattern = r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[Ee][+-]?\d+)?"
	match = re.fullmatch(
		rf"\s*({number_pattern})\s*(?:{re.escape(unit)})?\s*", response, re.IGNORECASE)
	if match is None:
		raise ValueError(f"Unexpected {unit} reading: {response!r}")
	value = float(match.group(1))
	if not math.isfinite(value):
		raise ValueError(f"Instrument returned a non-finite reading: {response!r}")
	return value


def _parse_percentage_reading(response):
	"""Parse a finite percentage response without rescaling its already-percent value."""
	number_pattern = r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[Ee][+-]?\d+)?"
	match = re.fullmatch(rf"\s*({number_pattern})\s*%?\s*", response)
	if match is None:
		raise ValueError(f"Unexpected percentage reading: {response!r}")
	value = float(match.group(1))
	if not math.isfinite(value):
		raise ValueError(f"Instrument returned a non-finite reading: {response!r}")
	return value


def _is_visa_timeout(error):
	"""Identify the VISA timeout status by code or PyVISA's standard error text."""
	if getattr(error, "error_code", None) == VISA_TIMEOUT_ERROR_CODE:
		return True
	details = str(error).upper()
	return "VI_ERROR_TMO" in details or str(VISA_TIMEOUT_ERROR_CODE) in details


def _shows_busy_state(function):
	@wraps(function)
	def wrapped(self, *args, **kwargs):
		self._begin_busy_state()
		try:
			return function(self, *args, **kwargs)
		finally:
			self._end_busy_state()
	return wrapped


def _format_engineering_value(value, unit):
	"""Render a finite value using a three-decade SI prefix appropriate to its size."""
	if not math.isfinite(value):
		raise ValueError(f"Instrument returned a non-finite reading: {value!r}")
	if value == 0:
		return f"0{unit}"

	exponent = math.floor(math.log10(abs(value)) / 3) * 3
	if exponent not in _ENGINEERING_PREFIXES:
		raise ValueError(f"Reading is outside engineering-prefix range: {value!r}")
	scaled = float(f"{value / (10 ** exponent):.5g}")
	if abs(scaled) >= 1000 and exponent < 24:
		exponent += 3
		scaled /= 1000
	elif abs(scaled) < 1 and exponent > -24:
		exponent -= 3
		scaled *= 1000
	return f"{scaled:g}{_ENGINEERING_PREFIXES[exponent]}{unit}"


def _format_engineering_reading(response, unit):
	"""Parse an instrument reading and return its engineering-unit representation."""
	return _format_engineering_value(_parse_engineering_reading(response, unit), unit)


def _prepare_pyvisa():
	"""Prepare Windows VISA DLL lookup before importing the PyVISA package."""
	if os.name == "nt":
		keysight_path = r"C:\Program Files\Keysight\IO Libraries Suite\bin"
		system32_path = r"C:\Windows\System32"
		for path in (keysight_path, system32_path):
			if os.path.isdir(path):
				_DLL_DIRECTORY_HANDLES.append(os.add_dll_directory(path))
		gpib_dll = os.path.join(system32_path, "gpib-32.dll")
		if os.path.isfile(gpib_dll):
			try:
				import ctypes
				ctypes.WinDLL(gpib_dll, mode=0x00000008)
			except OSError as exc:
				print(f"Could not preload gpib-32.dll: {exc}")

	import pyvisa
	return pyvisa


class HP8903BRemote:
	"""Build the remote panel and coordinate its UI state with the connected analyzer."""

	# Distinguish hardware connection state through the window's background color.
	DISCONNECTED_BG = "#20272b"  # Window background used when no VISA session is active.
	CONNECTED_BG = "#20352d"  # Window background used while the instrument is connected.
	BG = DISCONNECTED_BG  # Default background used when the root window is first constructed.
	PANEL = "#30393d"  # Background shared by labeled control panels.
	KEY = "#465156"  # Button and selected-control background.
	TEXT = "#e4e8e8"  # Primary foreground color for panel labels and controls.
	GREEN = "#8dff8d"  # Instrument-style color for measurement and command responses.
	AMBER = "#ffc866"  # Status color used for connection and operation messages.
	DISPLAY_BG = "#111a18"
	AUTO_DISPLAY_BG = "#173322"
	PAUSED_DISPLAY_BG = "#332b19"

	def __init__(self, root):
		"""Initialize widget state as disconnected, then build and disable controls."""
		self.root = root  # Tk root whose theme and window lifecycle are managed here.
		root.title(f"HP 8903B Audio Analyzer — Remote Front Panel v{APP_VERSION}")
		root.configure(bg=self.BG)
		root.minsize(890, 600)
		self.instrument = None  # Active PyVISA instrument session, or None when disconnected.
		self.resource_manager = None  # Manager kept open for the lifetime of the VISA session.
		self.connected = False  # Gates all controls that can read or change instrument state.
		self._busy_depth = 0
		self._instrument_controls = []  # Widgets restored to their configured state after connecting.
		self.auto_read_enabled = tk.BooleanVar(value=False)  # Enables periodic readings of the selected mode.
		self.read_mode = tk.StringVar(value="MANUAL")
		self._auto_read_after_id = None  # Tk timer handle used to prevent duplicate polling callbacks.
		self.mode = tk.StringVar(value="AC LEVEL")  # Currently selected measurement function.
		self._last_selected_measurement_mode = self.mode.get()
		self.frequency = tk.StringVar(value="1.000")  # Editable source frequency magnitude.
		self.frequency_unit = tk.StringVar(value="kHz")  # Unit used to interpret the source frequency.
		self.level = tk.StringVar(value="0.000")  # Editable source amplitude magnitude.
		self.level_unit = tk.StringVar(value="V RMS")  # Unit used to interpret source amplitude.
		self._updating_source_fields = False
		self._source_settings_dirty = False
		self.range_name = tk.StringVar(value="AUTO")  # Selected measurement range.
		self.hp_bp_filter = tk.StringVar(value="")  # Exclusive HP/BP choice; empty means all off.
		self.lp_filter = tk.StringVar(value="")  # Exclusive low-pass choice; empty means all off.
		self._applied_hp_bp_filter = ""  # Last successfully applied HP/BP selection.
		self._applied_lp_filter = ""  # Last successfully applied low-pass selection.
		self.log_linear_mode_by_function = {
			"AC LEVEL": "Linear",
			"DC LEVEL": "Linear",
			"SINAD": "Linear",
			"DISTORTION": "Linear",
		}
		self.log_linear_mode = tk.StringVar(value="Linear")
		self._applied_log_linear_mode = "Linear"  # Current function's last applied or assumed setting.
		self.relative_absolute_mode = tk.StringVar(value="Absolute")  # Selects dB-relative or absolute readings.
		self._applied_relative_absolute_mode = "Absolute"  # Last Relative/Absolute mode confirmed by a write.
		self.output_impedance = tk.StringVar(value="600 Ω")  # Source termination used for level conversion.
		self.display_value = tk.StringVar(value="--")  # Main display's formatted measurement value.
		self.display_caption = tk.StringVar(value="NOT CONNECTED")  # Main display's measurement label.
		self.frequency_display_value = tk.StringVar(value="--")
		self.status = tk.StringVar(value="Not connected — press CONNECT")  # Latest connection or operation status.
		self._build()
		self._set_connection_controls()

	def _build(self):
		"""Construct the front panel and register widgets that require a connection."""
		# Separate measurement display, controls, and connection utilities into columns.
		header = tk.Frame(self.root, bg=self.BG, padx=14, pady=6)
		header.pack(fill="x")
		tk.Label(header, text="HEWLETT-PACKARD 8903B", fg=self.TEXT, bg=self.BG,
				 font=("Segoe UI", 18, "bold")).pack(side="left")
		tk.Label(header, text="AUDIO ANALYZER", fg="#aeb9bd", bg=self.BG,
				 font=("Segoe UI", 10, "bold")).pack(side="left", padx=12, pady=(8, 0))
		self.busy_indicator = tk.Label(
			header, text="READY", fg="#9bc99b", bg=self.BG,
			font=("Segoe UI", 9, "bold"), padx=8)
		self.busy_indicator.pack(side="right", pady=(8, 0))

		body = tk.Frame(self.root, bg=self.BG, padx=14, pady=2)
		body.pack(fill="both", expand=True)
		left = tk.Frame(body, bg=self.BG)
		left.pack(side="left", fill="both", expand=True, padx=(0, 10))
		right = tk.Frame(body, bg=self.BG, width=285)
		right.pack(side="right", fill="y")
		right.pack_propagate(False)

		screen = tk.Frame(left, bg=self.DISPLAY_BG, bd=5, relief="sunken", padx=10, pady=6)
		screen.pack(fill="x", pady=(0, 6))
		self.display_area = tk.Frame(screen, bg=self.DISPLAY_BG)
		self.display_area.pack(fill="x")
		self.measurement_display = tk.Frame(
			self.display_area, bg=self.DISPLAY_BG, height=90)
		self.measurement_display.pack(fill="x")
		self.measurement_display.pack_propagate(False)
		frequency_reading = tk.Frame(self.measurement_display, bg=self.DISPLAY_BG)
		frequency_reading.pack(side="left", fill="both", expand=True, padx=8, pady=3)
		tk.Label(frequency_reading, text="FREQUENCY", fg=self.GREEN, bg=self.DISPLAY_BG,
				 font=("Consolas", 11, "bold")).pack(anchor="w")
		tk.Label(frequency_reading, textvariable=self.frequency_display_value,
				 fg=self.GREEN, bg=self.DISPLAY_BG, font=("Consolas", 32, "bold")).pack(
					 anchor="center", pady=3)
		primary_reading = tk.Frame(self.measurement_display, bg=self.DISPLAY_BG)
		primary_reading.pack(side="left", fill="both", expand=True, padx=8, pady=3)
		primary_caption_row = tk.Frame(primary_reading, bg=self.DISPLAY_BG)
		primary_caption_row.pack(fill="x")
		tk.Label(primary_caption_row, textvariable=self.display_caption, fg=self.GREEN,
				 bg=self.DISPLAY_BG, font=("Consolas", 11, "bold")).pack(side="left")
		self.display_mode_indicator = tk.Label(
			primary_caption_row, text="MANUAL | ON DEMAND", fg="#9bc99b",
			bg=self.DISPLAY_BG, font=("Segoe UI", 9, "bold"), padx=8, pady=2)
		self.display_mode_indicator.pack(side="right")
		tk.Label(primary_reading, textvariable=self.display_value, fg=self.GREEN,
				 bg=self.DISPLAY_BG, font=("Consolas", 32, "bold")).pack(
					 anchor="center", pady=3)
		source_data_row = tk.Frame(screen, bg="#111a18")
		source_data_row.pack(fill="x", pady=(2, 0))
		self.readout = tk.Label(source_data_row, text="1.000 kHz   1.000 V RMS",
								fg="#9bc99b", bg="#111a18", font=("Consolas", 10))
		display_mode_controls = tk.Frame(source_data_row, bg="#111a18")
		display_mode_controls.pack(side="right")
		tk.Label(display_mode_controls, text="LOG / LIN", fg="#9bc99b",
				 bg=self.DISPLAY_BG, font=("Segoe UI", 9, "bold")).pack(
					 side="left", padx=(0, 5))
		self.log_linear_button = tk.Button(
			display_mode_controls, textvariable=self.log_linear_mode,
			command=self._toggle_log_linear_mode, width=8, bg=self.KEY,
			fg=self.TEXT, activebackground="#647278", activeforeground="white",
			relief="raised", bd=2, font=("Segoe UI", 9, "bold"), padx=3, pady=1)
		self.log_linear_button.pack(side="left")
		self._register_instrument_control(self.log_linear_button)
		tk.Label(display_mode_controls, text="REFERENCE", fg="#9bc99b",
				 bg="#111a18", font=("Segoe UI", 9, "bold")).pack(
					 side="left", padx=(10, 4))
		self.reference_button = tk.Button(
			display_mode_controls, textvariable=self.relative_absolute_mode,
			command=self._toggle_relative_absolute_mode, width=10, bg=self.KEY,
			fg=self.TEXT, activebackground="#647278", activeforeground="white",
			relief="raised", bd=2, font=("Segoe UI", 9, "bold"), padx=3, pady=1)
		self.reference_button.pack(side="left")
		self._register_instrument_control(self.reference_button)
		# This label keeps secondary source details visible beneath the primary measurement.
		self.readout.pack(side="left", anchor="w", fill="x", expand=True)

		modes = self._section(left, "MEASUREMENT FUNCTION")
		measurement_function_row = tk.Frame(modes, bg=self.PANEL)
		measurement_function_row.pack(fill="x")
		for label in ("AC LEVEL", "SINAD", "DC LEVEL", "DISTORTION"):
			button = tk.Radiobutton(
				measurement_function_row, text=label, variable=self.mode, value=label,
				command=lambda v=label: self._set_mode(v), indicatoron=False,
				width=15, bg=self.KEY, fg=self.TEXT, selectcolor="#60796c",
				activebackground="#647278", activeforeground="white",
				relief="raised", bd=2, font=("Segoe UI", 9, "bold"), padx=4, pady=4)
			button.pack(side="left", padx=3, pady=3)
			self._register_instrument_control(button)

		measurement_actions = tk.Frame(modes, bg=self.PANEL)
		measurement_actions.pack(fill="x", pady=(3, 0))
		read_mode_row = tk.Frame(measurement_actions, bg=self.PANEL)
		read_mode_row.pack(fill="x")
		tk.Label(read_mode_row, text="READ MODE", bg=self.PANEL, fg=self.TEXT,
				 font=("Segoe UI", 9, "bold")).pack(side="left", padx=(0, 8))
		for label, value in (("MANUAL", "MANUAL"), ("AUTO READ", "AUTO")):
			button = tk.Radiobutton(
				read_mode_row, text=label, variable=self.read_mode, value=value,
				command=self._read_mode_changed, indicatoron=True, width=12,
				bg=self.PANEL, fg=self.TEXT, selectcolor="#263b2b",
				activebackground=self.PANEL, activeforeground="white",
				relief="flat", bd=0, font=("Segoe UI", 9), padx=4, pady=2)
			button.pack(side="left", padx=(0, 4))
			self._register_instrument_control(button)

		self.measurement_action_row = read_mode_row
		self.measure_once_button = tk.Button(
			self.measurement_action_row, text="MEASURE ONCE", command=self._measure_once,
			width=17, bg="#287a45", fg="white", activebackground="#34985a",
			activeforeground="white", relief="raised", bd=2,
			font=("Segoe UI", 9, "bold"), padx=5, pady=4)
		self._register_instrument_control(self.measure_once_button)
		self.auto_read_pause_button = self._button(
			self.measurement_action_row, "PAUSE AUTO READ",
			self._toggle_auto_read_pause, width=17)

		controls = tk.Frame(left, bg=self.BG)
		controls.pack(fill="both", expand=True)

		lower_controls = tk.Frame(controls, bg=self.BG)
		lower_controls.pack(fill="both", expand=True)
		# Keep range, filters, and reading controls together.
		lbox = self._section(lower_controls, "INPUT / MEASUREMENT")
		self._option_row(lbox, "Range", self.range_name, ("AUTO", "300 mV", "1 V", "3 V", "10 V", "30 V"))
		filters = self._section(lbox, "FILTERS")
		filter_groups = tk.Frame(filters, bg=self.PANEL)
		filter_groups.pack(fill="x")
		hp_bp_group = tk.LabelFrame(
			filter_groups, text="HP/BP", bg=self.PANEL, fg=self.TEXT,
			padx=6, pady=4, font=("Segoe UI", 9, "bold"))
		hp_bp_group.pack(side="left", fill="both", expand=True, padx=(0, 4))
		lp_group = tk.LabelFrame(
			filter_groups, text="LOW-PASS", bg=self.PANEL, fg=self.TEXT,
			padx=6, pady=4, font=("Segoe UI", 9, "bold"))
		lp_group.pack(side="left", fill="both", expand=True, padx=(4, 0))
		self._filter_toggle_button(
			hp_bp_group, "400 Hz HPF", self.hp_bp_filter, "H1", "HP/BP")
		self._filter_toggle_button(
			hp_bp_group, "CCITT weighting", self.hp_bp_filter, "H2", "HP/BP")
		self._filter_toggle_button(
			lp_group, "30 kHz LP", self.lp_filter, "L1", "LP")
		self._filter_toggle_button(
			lp_group, "80 kHz LP", self.lp_filter, "L2", "LP")
		self._button(
			filters, "CLEAR FILTERS", self._clear_filters, width=16).pack(
				anchor="e", pady=(5, 0))

		# Group frequency and amplitude controls because both configure the source.
		output = self._section(controls, "OUTPUT SOURCE")
		source_header = tk.Frame(output, bg=self.PANEL)
		source_header.pack(fill="x")
		self.set_source_button = self._button(
			source_header, "SET SOURCE", self._set_source, width=15)
		self.set_source_button.pack(side="right", pady=(0, 4))
		self.set_source_off_button = tk.Button(
			source_header, text="SET SOURCE OFF", command=self._set_source_off,
			width=16, bg="#963c3c", fg="white", activebackground="#b94b4b",
			activeforeground="white", relief="raised", bd=2,
			font=("Segoe UI", 9, "bold"), padx=4, pady=4)
		self.set_source_off_button.pack(side="right", padx=(0, 8), pady=(0, 4))
		self._register_instrument_control(self.set_source_off_button)
		for variable in (
			self.frequency, self.frequency_unit, self.level,
			self.level_unit, self.output_impedance,
		):
			variable.trace_add("write", self._source_fields_changed)
		output_columns = tk.Frame(output, bg=self.PANEL)
		output_columns.pack(fill="x")
		frequency_controls = tk.Frame(output_columns, bg=self.PANEL)
		frequency_controls.pack(side="left", fill="x", expand=True, padx=(0, 8))
		source_controls = tk.Frame(output_columns, bg=self.PANEL)
		source_controls.pack(side="left", fill="x", expand=True, padx=(8, 0))
		tk.Label(frequency_controls, text="FREQUENCY", bg=self.PANEL, fg=self.TEXT,
				 font=("Segoe UI", 9, "bold")).pack(anchor="w", pady=(0, 3))
		self._entry_row(frequency_controls, "Frequency", self.frequency, width=9)
		self._option_row(frequency_controls, "Units", self.frequency_unit, ("Hz", "kHz"))
		for label, value, unit in (
			("100 Hz", "100", "Hz"),
			("1.0 kHz", "1.0", "kHz"),
			("10 kHz", "10", "kHz"),
		):
			# Presets only update the UI; SET SOURCE performs the instrument writes.
			self._button(
				frequency_controls, label,
				lambda value=value, unit=unit: self._set_frequency_preset(value, unit),
				width=8,
			).pack(side="left", padx=2, pady=(4, 0))

		tk.Label(source_controls, text="AMPLITUDE", bg=self.PANEL, fg=self.TEXT,
				 font=("Segoe UI", 9, "bold")).pack(anchor="w", pady=(0, 3))
		self._entry_row(source_controls, "Output level", self.level, width=9)
		self._option_row(
			source_controls, "Units", self.level_unit, ("V RMS", "mV RMS", "dBm/dBu"))
		self._option_row(source_controls, "Termination", self.output_impedance, ("600 Ω", "50 Ω"),
						 self._set_output_impedance)
		amplitude_presets = tk.Frame(source_controls, bg=self.PANEL)
		amplitude_presets.pack(anchor="w", pady=(4, 0))
		for label, value in (("-60 dBm", "-60"), ("-15 dBm", "-15"), ("-10 dBm", "-10")):
			self._button(
				amplitude_presets, label,
				lambda value=value: self._set_amplitude_preset(value),
				width=9,
			).pack(side="left", padx=2)
		tk.Label(
			output,
			text=(
				"NOTE: Audio levels in dBu are marked as dBm on the HP8903.\n"
				"  dB Conversion Chart: 0dBV = 2.2 dBu\n"
				"  0dBu = 0dBm assuming the load = 600 ohms\n"
				"  Be aware that dBu is a measure of voltage and dBm is a measure of power. "
				"The HP8903, for example, should be labeled dBu instead of dBm since it is "
				"a voltage measurement. These two terms are often used interchangeably "
				"even though they have different meanings."),
			bg=self.PANEL, fg="#c4ccce", justify="left", anchor="w",
			wraplength=680,
		).pack(fill="x", pady=(0, 2))

		conn = self._section(right, "REMOTE CONNECTION")
		tk.Label(conn, text="VISA resource", bg=self.PANEL, fg=self.TEXT).pack(anchor="w")
		self.resource = tk.StringVar(value="GPIB0::28::INSTR")
		self.resource_entry = tk.Entry(conn, textvariable=self.resource, bg="#f0f0e8", fg="#151515",
									   insertbackground="#151515")
		# The resource name is editable only until a VISA session is established.
		self.resource_entry.pack(fill="x", pady=(3, 5))
		row = tk.Frame(conn, bg=self.PANEL)
		row.pack(fill="x")
		self.connect_button = self._button(
			row, "CONNECT", self.connect, width=11, requires_connection=False)
		self.connect_button.pack(side="left", padx=(0, 4))
		# This button is the only instrument action enabled while disconnected.
		self.disconnect_button = self._button(row, "DISCONNECT", self.disconnect, width=11)
		self.disconnect_button.pack(side="left")
		connection_command_row = tk.Frame(conn, bg=self.PANEL)
		connection_command_row.pack(fill="x", pady=(4, 0))
		self._button(
			connection_command_row, "CLEAR BUS", self._send_clear_bus, width=11,
		).pack(side="left", padx=(0, 4))
		self._button(
			connection_command_row, "RESET", self._send_reset_command, width=11,
		).pack(side="left")
		tk.Label(conn, textvariable=self.status, bg=self.PANEL, fg=self.AMBER,
				 wraplength=245, justify="left").pack(anchor="w", pady=(8, 2))

		cmd = self._section(right, "RAW INSTRUMENT COMMAND")
		tk.Label(cmd, text="Send a command as required by your unit.", bg=self.PANEL,
				 fg="#c4ccce", wraplength=245, justify="left").pack(anchor="w")
		self.command = tk.StringVar()
		entry = tk.Entry(cmd, textvariable=self.command, bg="#f0f0e8", fg="#151515")
		# Raw commands share the same connection gate as the measurement controls.
		entry.pack(fill="x", pady=5)
		self._register_instrument_control(entry)
		entry.bind("<Return>", lambda _event: self.send_command())
		self._button(cmd, "SEND / QUERY", self.send_command, width=15).pack(anchor="w")
		self.response = tk.Text(cmd, height=5, wrap="word", bg="#111a18", fg=self.GREEN,
								insertbackground=self.GREEN, state="disabled")
		# This read-only display is updated after raw commands and selected source syncs.
		self.response.pack(fill="both", expand=True, pady=(6, 0))

		tk.Label(self.root, text="Connect to an HP 8903B to enable controls.",
				 bg=self.BG, fg="#aeb9bd", font=("Segoe UI", 9)).pack(anchor="w", padx=16, pady=(0, 9))

	def _section(self, parent, title):
		"""Create and pack a consistently styled labeled panel section."""
		frame = tk.LabelFrame(parent, text=title, bg=self.PANEL, fg=self.TEXT,
							  padx=8, pady=6, font=("Segoe UI", 9, "bold"),
							  labelanchor="nw", bd=2, relief="groove")
		frame.pack(fill="x", pady=(0, 8))
		return frame

	def _button(self, parent, text, command, width=12, requires_connection=True):
		"""Create a styled button and optionally disable it until hardware is connected."""
		button = tk.Button(parent, text=text, command=command, width=width,
						   bg=self.KEY, fg=self.TEXT, activebackground="#647278",
						   activeforeground="white", relief="raised", bd=2,
						   font=("Segoe UI", 9, "bold"), padx=4, pady=4)
		if requires_connection:
			self._register_instrument_control(button)
		return button

	def _register_instrument_control(self, widget, enabled_state="normal"):
		"""Remember a widget and its enabled state for connection-state toggling."""
		self._instrument_controls.append((widget, enabled_state))

	def _set_connection_controls(self):
		"""Enable instrument controls only while connected, leaving CONNECT available otherwise."""
		for widget, enabled_state in self._instrument_controls:
			widget.configure(state=enabled_state if self.connected else "disabled")
		self.connect_button.configure(state="disabled" if self.connected else "normal")
		self.resource_entry.configure(state="disabled" if self.connected else "normal")
		self._update_measurement_action_ui()

	def _begin_busy_state(self):
		"""Show one busy cue for an outer instrument action and its nested operations."""
		self._busy_depth += 1
		if self._busy_depth != 1:
			return
		self.busy_indicator.configure(text="WORKING...", fg=self.AMBER)
		self.root.configure(cursor="watch")
		self.root.update_idletasks()

	def _end_busy_state(self):
		"""Restore the idle cue when the outermost instrument action completes."""
		self._busy_depth -= 1
		if self._busy_depth:
			return
		self.busy_indicator.configure(text="READY", fg="#9bc99b")
		self.root.configure(cursor="")
		self.root.update_idletasks()

	def _update_measurement_action_ui(self):
		"""Show the action and display theme that match the selected read mode."""
		if self.read_mode.get() == "MANUAL":
			self.auto_read_pause_button.pack_forget()
			self.measure_once_button.pack(side="left", padx=(12, 0))
			self.measure_once_button.configure(
				state="normal" if self.connected else "disabled")
		else:
			self.measure_once_button.pack_forget()
			self.auto_read_pause_button.pack(side="left", padx=(12, 0))
			self.auto_read_pause_button.configure(
				text="PAUSE AUTO READ" if self.auto_read_enabled.get()
				else "RESUME AUTO READ",
				state="normal" if self.connected else "disabled")
		self._update_measurement_display_theme()

	def _update_measurement_display_theme(self):
		"""Use a clear text and color cue for Manual, active Auto, and paused Auto modes."""
		if self.read_mode.get() == "MANUAL":
			background = self.DISPLAY_BG
			badge_background = self.KEY
			badge_foreground = self.TEXT
			label = "MANUAL | ON DEMAND"
		elif self.auto_read_enabled.get():
			background = self.AUTO_DISPLAY_BG
			badge_background = "#287a45"
			badge_foreground = "white"
			label = "AUTO READ | LIVE"
		else:
			background = self.PAUSED_DISPLAY_BG
			badge_background = "#8b6422"
			badge_foreground = "#fff2d6"
			label = "AUTO READ | PAUSED"
		self._set_display_area_background(self.display_area, background)
		self.display_mode_indicator.configure(
			text=label, bg=badge_background, fg=badge_foreground)

	def _set_display_area_background(self, widget, background):
		"""Apply one background color throughout the measurement readout only."""
		widget.configure(bg=background)
		for child in widget.winfo_children():
			self._set_display_area_background(child, background)

	def _entry_row(self, parent, label, variable, width=8):
		"""Add a labeled editable value field and register it as instrument-dependent."""
		row = tk.Frame(parent, bg=self.PANEL)
		row.pack(fill="x", pady=3)
		tk.Label(row, text=label, bg=self.PANEL, fg=self.TEXT, width=12, anchor="w").pack(side="left")
		entry = tk.Entry(row, textvariable=variable, width=width, justify="right",
						 bg="#f0f0e8", fg="#151515")
		entry.pack(side="left")
		self._register_instrument_control(entry)

	def _option_row(self, parent, label, variable, values, command=None):
		"""Add a labeled read-only choice and bind an optional selection callback."""
		row = tk.Frame(parent, bg=self.PANEL)
		row.pack(fill="x", pady=3)
		tk.Label(row, text=label, bg=self.PANEL, fg=self.TEXT, width=12, anchor="w").pack(side="left")
		choice = ttk.Combobox(row, textvariable=variable, values=values, state="readonly",
							  width=13)
		choice.pack(side="left")
		self._register_instrument_control(choice, "readonly")
		if command is not None:
			choice.bind("<<ComboboxSelected>>", command)

	def _filter_toggle_button(self, parent, label, variable, value, group):
		"""Add a two-state filter button that turns off when clicked again."""
		button = tk.Checkbutton(
			parent, text=label, variable=variable, onvalue=value, offvalue="",
			command=lambda selected_group=group: self._filter_group_changed(selected_group),
			bg=self.PANEL, fg=self.TEXT, selectcolor=self.KEY,
			activebackground=self.PANEL, activeforeground=self.TEXT,
			indicatoron=False, relief="raised", bd=2, padx=6, pady=6,
			font=("Segoe UI", 9, "bold"),
		)
		button.pack(side="left", fill="both", expand=True, padx=3, pady=2)
		self._register_instrument_control(button)

	def _filter_group_configuration(self, group):
		"""Return the selection variable, clear command, and exclusive choices for a filter group."""
		if group == "HP/BP":
			return self.hp_bp_filter, "H0", ("H1", "H2")
		if group == "LP":
			return self.lp_filter, "L0", ("L1", "L2")
		raise ValueError(f"Unsupported filter group: {group}")

	def _write_filter_group(self, group):
		"""Clear one hardware filter group, enable its single choice if any, and track it."""
		if self.instrument is None:
			raise RuntimeError("No instrument is connected")
		variable, clear_command, filter_commands = self._filter_group_configuration(group)
		selected = variable.get()
		if selected and selected not in filter_commands:
			raise ValueError(f"Unsupported filter selection in {group}: {selected}")
		self.instrument.write(clear_command)
		if selected:
			self.instrument.write(selected)
		if group == "HP/BP":
			self._applied_hp_bp_filter = selected
		else:
			self._applied_lp_filter = selected

	@_shows_busy_state
	def _filter_group_changed(self, group):
		"""Apply a radio selection and restore its last applied choice if I/O fails."""
		if not self.connected or self.instrument is None:
			return
		variable, _clear_command, _filter_commands = self._filter_group_configuration(group)
		applied = (self._applied_hp_bp_filter if group == "HP/BP"
				   else self._applied_lp_filter)
		try:
			self._write_filter_group(group)
		except Exception as exc:
			if _is_visa_timeout(exc):
				if self._retry_measurement_after_recovery(exc):
					return
				variable.set(applied)
				self.status.set(f"Filter update timed out; retry canceled: {exc}")
				return
			variable.set(applied)
			self.status.set(f"Could not set {group} filters: {exc}")
			messagebox.showerror("Filter setting failed", str(exc))
			return
		self.status.set(f"{group} filters {'off' if not variable.get() else 'updated'}")
		self.measure()

	@_shows_busy_state
	def _clear_filters(self):
		"""Clear the low-pass and high-pass/band-pass filter groups in the instrument."""
		if not self.connected or self.instrument is None:
			return
		self.lp_filter.set("")
		self.hp_bp_filter.set("")
		try:
			self._write_filter_group("LP")
			self._write_filter_group("HP/BP")
		except Exception as exc:
			if _is_visa_timeout(exc):
				if self._retry_measurement_after_recovery(exc):
					return
				self.hp_bp_filter.set(self._applied_hp_bp_filter)
				self.lp_filter.set(self._applied_lp_filter)
				self.status.set(f"Clearing filters timed out; retry canceled: {exc}")
				return
			self.hp_bp_filter.set(self._applied_hp_bp_filter)
			self.lp_filter.set(self._applied_lp_filter)
			self.status.set(f"Could not clear all filters: {exc}")
			messagebox.showerror("Clear filters failed", str(exc))
			return
		self.status.set("All filters cleared (L0, H0)")
		self.measure()

	def _track_filter_command(self, command):
		"""Track recognized filter commands and report whether one changed filter state."""
		if command == "H0":
			self.hp_bp_filter.set("")
		elif command == "H1":
			self.hp_bp_filter.set("H1")
		elif command == "H2":
			self.hp_bp_filter.set("H2")
		elif command == "L0":
			self.lp_filter.set("")
		elif command == "L1":
			self.lp_filter.set("L1")
		elif command == "L2":
			self.lp_filter.set("L2")
		else:
			return False
		self._applied_hp_bp_filter = self.hp_bp_filter.get()
		self._applied_lp_filter = self.lp_filter.get()
		return True

	@_shows_busy_state
	def _set_mode(self, value):
		"""Select a measurement function and track the instrument's mode transitions."""
		# Radiobutton sets its StringVar before invoking the command callback.
		previous_mode = self._last_selected_measurement_mode
		mode_changed = value != previous_mode
		if previous_mode in self.log_linear_mode_by_function:
			self.log_linear_mode_by_function[previous_mode] = self.log_linear_mode.get()
		self.mode.set(value)
		self._last_selected_measurement_mode = value
		selected_mode = self.log_linear_mode_by_function[value]
		self.log_linear_mode.set(selected_mode)
		self._applied_log_linear_mode = selected_mode
		if mode_changed and self.connected and self.instrument is not None:
			self.relative_absolute_mode.set("Absolute")
			self._relative_absolute_mode_changed()
			return
		self.measure()

	def _update_connection_theme(self):
		"""Apply the connected or disconnected color to the root and matching descendants."""
		background = self.CONNECTED_BG if self.connected else self.DISCONNECTED_BG
		self.root.configure(bg=background)
		self._update_background_widgets(self.root, background)

	def _update_background_widgets(self, parent, background):
		"""Recursively recolor only widgets that use one of the connection-state backgrounds."""
		for widget in parent.winfo_children():
			try:
				if widget.cget("bg") in (self.DISCONNECTED_BG, self.CONNECTED_BG):
					widget.configure(bg=background)
			except tk.TclError:
				pass
			self._update_background_widgets(widget, background)

	def _set_frequency_preset(self, value, unit):
		"""Load a source-frequency preset without applying it until SET SOURCE is pressed."""
		self.frequency.set(value)
		self.frequency_unit.set(unit)
		if self.connected:
			self.status.set("Frequency preset selected; click SET SOURCE to apply.")

	def _set_amplitude_preset(self, value):
		"""Load a source-amplitude preset without applying it until SET SOURCE is pressed."""
		self.level.set(value)
		self.level_unit.set("dBm/dBu")
		if self.connected:
			self.status.set("Amplitude preset selected; click SET SOURCE to apply.")

	def _numeric_settings(self):
		"""Normalize source entries to hertz and unit-appropriate amplitude values."""
		freq = float(self.frequency.get()) * (1000 if self.frequency_unit.get() == "kHz" else 1)
		level = float(self.level.get())
		level_unit = self.level_unit.get()
		if level_unit == "mV RMS":
			level /= 1000
		elif level_unit not in ("V RMS", "dBm/dBu"):
			raise ValueError(f"Unsupported output level unit: {level_unit}")
		if not math.isfinite(freq) or not math.isfinite(level):
			raise ValueError("Frequency and output level must be finite numbers")
		if freq <= 0 or (level_unit != "dBm/dBu" and level < 0):
			raise ValueError
		return freq, level

	def _impedance_ohms(self):
		"""Return the selected source termination in ohms or raise for an unsupported choice."""
		impedances = {"600 Ω": 600, "50 Ω": 50}
		try:
			return impedances[self.output_impedance.get()]
		except KeyError:
			raise ValueError(f"Unsupported termination impedance: {self.output_impedance.get()}") from None

	def _format_ac_level(self, response):
		"""Format M1T3RR from the tracked Log/Lin and Relative/Absolute mode combination."""
		if self.relative_absolute_mode.get() == "Relative":
			if self.log_linear_mode.get() == "Linear":
				percent = _parse_percentage_reading(response)
				return f"{percent:.5g}%"
			db = _parse_decibel_reading(response, "dB")
			return f"{db:.5g}dB"

		# Preserve the analyzer's RR value; the UI adds the requested display unit only.
		if self.log_linear_mode.get() == "Log":
			value = _parse_decibel_reading(response, "dB")
			return f"{value:.5g}dBV"

		voltage = _parse_engineering_reading(response, "V")
		return _format_engineering_value(voltage, "V")

	def _write_log_linear_mode(self, mode=None):
		"""Write the selected LN or LG command and update tracked state only after success."""
		selected_mode = self.log_linear_mode.get() if mode is None else mode
		commands = {"Linear": "LN", "Log": "LG"}
		try:
			command = commands[selected_mode]
		except KeyError:
			raise ValueError(f"Unsupported Log/Linear mode: {selected_mode}") from None
		if self.instrument is None:
			raise RuntimeError("No instrument is connected")
		self.instrument.write(command)
		self.log_linear_mode.set(selected_mode)
		self._applied_log_linear_mode = selected_mode
		self.log_linear_mode_by_function[self.mode.get()] = selected_mode

	def _toggle_log_linear_mode(self):
		"""Switch the Log/Linear mode using its current button label."""
		if not self.connected or self.instrument is None:
			return
		next_mode = {"Linear": "Log", "Log": "Linear"}.get(self.log_linear_mode.get())
		if next_mode is None:
			raise ValueError(f"Unsupported Log/Linear mode: {self.log_linear_mode.get()}")
		self.log_linear_mode.set(next_mode)
		self._log_linear_mode_changed()

	@_shows_busy_state
	def _log_linear_mode_changed(self, _event=None):
		"""Apply a Log/Linear selection and refresh any affected measurement."""
		del _event
		if not self.connected or self.instrument is None:
			return
		try:
			self._write_log_linear_mode()
		except Exception as exc:
			if _is_visa_timeout(exc):
				if self._retry_measurement_after_recovery(exc):
					return
				self.log_linear_mode.set(self._applied_log_linear_mode)
				self.log_linear_mode_by_function[self.mode.get()] = self._applied_log_linear_mode
				self.status.set(f"Log/Linear update timed out; retry canceled: {exc}")
				return
			self.log_linear_mode.set(self._applied_log_linear_mode)
			self.log_linear_mode_by_function[self.mode.get()] = self._applied_log_linear_mode
			self.status.set(f"Could not set Log/Linear mode: {exc}")
			messagebox.showerror("Log/Linear mode failed", str(exc))
			return
		self.status.set(f"Log/Linear mode set to {self.log_linear_mode.get()}")
		self.measure()

	def _write_relative_absolute_mode(self, mode=None):
		"""Write R0 or R1 and update the tracked reference mode only after success."""
		selected_mode = self.relative_absolute_mode.get() if mode is None else mode
		commands = {"Absolute": "R0", "Relative": "R1"}
		try:
			command = commands[selected_mode]
		except KeyError:
			raise ValueError(f"Unsupported Relative/Absolute mode: {selected_mode}") from None
		if self.instrument is None:
			raise RuntimeError("No instrument is connected")
		self.instrument.write(command)
		self.relative_absolute_mode.set(selected_mode)
		self._applied_relative_absolute_mode = selected_mode

	def _toggle_relative_absolute_mode(self):
		"""Switch the reference mode using its current button label."""
		if not self.connected or self.instrument is None:
			return
		next_mode = {
			"Absolute": "Relative",
			"Relative": "Absolute",
		}.get(self.relative_absolute_mode.get())
		if next_mode is None:
			raise ValueError(
				f"Unsupported Relative/Absolute mode: {self.relative_absolute_mode.get()}")
		self.relative_absolute_mode.set(next_mode)
		self._relative_absolute_mode_changed()

	def _confirm_timeout_recovery(self, error):
		"""Attempt targeted GPIB local recovery, asking for manual LCL if it fails."""
		resource = str(getattr(
			self.instrument, "resource_name", self.resource.get())).strip()
		is_gpib = re.fullmatch(r"GPIB\d+::\d+::INSTR", resource, re.IGNORECASE) is not None
		recovery_error = None
		if is_gpib and self.instrument is not None:
			try:
				from pyvisa.constants import RENLineOperation

				self.instrument.control_ren(RENLineOperation.address_gtl)
				time.sleep(0.2)
				self.status.set("Sent targeted GPIB Go To Local; retrying the operation")
				return True
			except Exception as exc:
				recovery_error = f"\n\nAutomatic targeted GPIB recovery failed: {exc}"

		message = (
			f"The instrument communication timed out:\n\n{error}"
			f"{recovery_error or ''}\n\n"
			"Press the HP 8903B's front-panel LCL button, then select Yes to retry "
			"the operation. Select No to cancel. The app will not reset the GPIB bus.")
		return messagebox.askyesno("VISA timeout", message, parent=self.root)

	def _reapply_measurement_state(self):
		"""Re-send current display settings and filters after restoring local control."""
		if not self.connected or self.instrument is None:
			raise RuntimeError("The instrument is no longer connected")
		self._write_log_linear_mode()
		self._write_relative_absolute_mode()
		self._write_filter_group("HP/BP")
		self._write_filter_group("LP")

	def _retry_measurement_after_recovery(self, error):
		"""After local control is restored, reapply settings and retry one measurement."""
		if not self._confirm_timeout_recovery(error):
			return False
		try:
			self._reapply_measurement_state()
			if not self.measure(show_errors=False, allow_lcl_retry=False):
				messagebox.showerror("Measurement retry failed", self.status.get())
			else:
				self.status.set("Measurement settings restored after LCL; reading updated")
		except Exception as retry_exc:
			self.status.set(f"Measurement retry failed after LCL: {retry_exc}")
			messagebox.showerror("Measurement retry failed", str(retry_exc))
		return True

	@_shows_busy_state
	def _relative_absolute_mode_changed(self, _event=None):
		"""Apply a Relative/Absolute selection and refresh the selected measurement."""
		del _event
		if not self.connected or self.instrument is None:
			return
		try:
			self._write_relative_absolute_mode()
		except Exception as exc:
			if _is_visa_timeout(exc):
				if self._retry_measurement_after_recovery(exc):
					return
				self.relative_absolute_mode.set(self._applied_relative_absolute_mode)
				self.status.set(f"Reference update timed out; retry canceled: {exc}")
				return
			self.relative_absolute_mode.set(self._applied_relative_absolute_mode)
			self.status.set(f"Could not set Relative/Absolute mode: {exc}")
			messagebox.showerror("Relative/Absolute mode failed", str(exc))
			return
		self.status.set(f"Reference mode set to {self.relative_absolute_mode.get()}")
		self.measure()

	@_shows_busy_state
	def _set_output_impedance(self, _event=None):
		"""Map the selected termination to its instrument command and report write failures."""
		del _event
		commands = {"600 Ω": "47.0SP", "50 Ω": "47.1SP"}
		try:
			command = commands[self.output_impedance.get()]
		except KeyError:
			raise ValueError(f"Unsupported termination impedance: {self.output_impedance.get()}") from None
		if not self.connected or self.instrument is None:
			return True
		try:
			self.instrument.write(command)
			self._refresh()
			self.status.set(f"Output impedance set to {self.output_impedance.get()}")
			return True
		except Exception as exc:
			if _is_visa_timeout(exc):
				if not self._confirm_timeout_recovery(exc):
					self.status.set(f"Output impedance update timed out: {exc}")
					return False
				try:
					self._reapply_measurement_state()
					self.instrument.write(command)
					self._refresh()
					if not self.measure(show_errors=False, allow_lcl_retry=False):
						messagebox.showerror("Measurement retry failed", self.status.get())
						return False
				except Exception as retry_exc:
					self.status.set(f"Output impedance retry failed after LCL: {retry_exc}")
					messagebox.showerror("Output impedance failed", str(retry_exc))
					return False
				self.status.set(f"Output impedance set to {self.output_impedance.get()}")
				return True
			self.status.set(f"Output impedance failed: {exc}")
			messagebox.showerror("Output impedance failed", str(exc))
			return False

	@_shows_busy_state
	def _sync_source_settings(self, allow_lcl_retry=True, measure_after_retry=True):
		"""Query source frequency and amplitude, convert them to current UI units, and report status."""
		# 10.0SP exposes source settings on the instrument displays before RL/RR are queried.
		if not self.connected or self.instrument is None:
			return False
		try:
			self.instrument.write("10.0SP")
			time.sleep(SOURCE_SETTLE_SECONDS)
			try:
				frequency_response = self.instrument.query("RL").strip()
				amplitude_response = self.instrument.query("RR").strip()
			finally:
				self.instrument.write("*AU")
			if not frequency_response or not amplitude_response:
				raise ValueError("Instrument returned an empty source setting")

			frequency_hz = _parse_engineering_reading(frequency_response, "Hz")
			if frequency_hz <= 0:
				raise ValueError(
					f"Instrument returned a nonpositive source frequency from RL: "
					f"{frequency_response!r}")

			# RR omits units; a negative value cannot be a voltage and indicates a log-level response.
			level_unit = self.level_unit.get()
			source_power_log = None
			try:
				amplitude_volts = _parse_engineering_reading(amplitude_response, "V")
			except ValueError:
				source_power_log = _parse_decibel_reading(amplitude_response, "dB")
			else:
				if amplitude_volts < 0:
					source_power_log = _parse_decibel_reading(amplitude_response, "dB")

			if frequency_hz >= 1000:
				frequency_value = f"{frequency_hz / 1000:.6g}"
				frequency_unit = "kHz"
			else:
				frequency_value = f"{frequency_hz:.6g}"
				frequency_unit = "Hz"

			if source_power_log is not None:
				if level_unit == "dBm/dBu":
					level = source_power_log
				else:
					amplitude_volts = math.sqrt(
						0.001 * self._impedance_ohms() * 10 ** (source_power_log / 10))
					level = (amplitude_volts * 1000
							 if level_unit == "mV RMS" else amplitude_volts)
			elif level_unit == "mV RMS":
				level = amplitude_volts * 1000
			elif level_unit == "dBm/dBu":
				if amplitude_volts == 0:
					level_unit = "V RMS"
					level = 0
				else:
					level = 10 * math.log10(
						amplitude_volts ** 2 / self._impedance_ohms() * 1000)
			else:
				level = amplitude_volts
			self._updating_source_fields = True
			try:
				self.frequency.set(frequency_value)
				self.frequency_unit.set(frequency_unit)
				self.level_unit.set(level_unit)
				self.level.set(f"{level:.6g}")
			finally:
				self._updating_source_fields = False
			self._set_source_settings_dirty(False)
			self._refresh()
			self._update_source_output_indicator()
			self.status.set("Source settings synchronized from instrument")
			if hasattr(self, "response"):
				self._show_response(
					f"Source settings: {self.frequency.get()} {self.frequency_unit.get()}, "
					f"{self.level.get()} {self.level_unit.get()}")
			return True
		except Exception as exc:
			if _is_visa_timeout(exc) and allow_lcl_retry:
				if not self._confirm_timeout_recovery(exc):
					self.status.set(f"Source synchronization timed out: {exc}")
					return False
				try:
					self._reapply_measurement_state()
					if not self._sync_source_settings(
							allow_lcl_retry=False, measure_after_retry=measure_after_retry):
						return False
					if measure_after_retry:
						return self.measure(show_errors=False, allow_lcl_retry=False)
					return True
				except Exception as retry_exc:
					self.status.set(f"Source synchronization retry failed after LCL: {retry_exc}")
					messagebox.showerror("Source settings unavailable", str(retry_exc))
					return False
			self.status.set(f"Could not synchronize source settings: {exc}")
			messagebox.showerror("Source settings unavailable", str(exc))
			return False

	@_shows_busy_state
	def measure(self, show_errors=True, wait_for_settle=True, allow_lcl_retry=True):
		"""Validate settings, read the selected measurement, and optionally show modal errors."""
		if not self.connected or self.instrument is None:
			return False
		try:
			self._numeric_settings()
		except (ValueError, OverflowError):
			error = "Frequency and level must be valid positive numbers."
			self.status.set(error)
			if show_errors:
				messagebox.showerror("Invalid setting", error)
			return False
		mode = self.mode.get()
		frequency = "--"
		try:
			if mode in ("AC LEVEL", "SINAD", "DISTORTION"):
				frequency = self._read_instrument_measurement("FREQUENCY", wait_for_settle)
			if mode == "AC LEVEL":
				display_value = self._read_instrument_measurement("AC LEVEL", wait_for_settle)
			else:
				display_value = self._read_instrument_measurement(mode, wait_for_settle)
		except Exception as exc:
			error = f"Measurement failed: {exc}"
			self.status.set(error)
			if _is_visa_timeout(exc) and allow_lcl_retry:
				if not self._confirm_timeout_recovery(exc):
					return False
				try:
					self._reapply_measurement_state()
					return self.measure(
						show_errors=show_errors,
						wait_for_settle=wait_for_settle,
						allow_lcl_retry=False)
				except Exception as retry_exc:
					error = f"Measurement retry failed after LCL: {retry_exc}"
					self.status.set(error)
					if show_errors:
						messagebox.showerror("Measurement retry failed", str(retry_exc))
					return False
			if show_errors:
				messagebox.showerror("Measurement failed", str(exc))
			return False
		self.display_caption.set({
			"AC LEVEL": "AC LEVEL",
			"DISTORTION": "DISTORTION + NOISE",
			"SINAD": "SINAD",
			"DC LEVEL": "DC LEVEL",
		}[mode])
		self.display_value.set(display_value)
		self.frequency_display_value.set(frequency)
		return True

	def _read_mode_changed(self):
		"""Switch between on-demand readings and continuous Auto Read."""
		if not self.connected or self.instrument is None:
			self.read_mode.set("MANUAL")
			self.auto_read_enabled.set(False)
			self._update_measurement_action_ui()
			return
		if self.read_mode.get() == "AUTO":
			self.auto_read_enabled.set(True)
			self._cancel_auto_read()
			self.status.set("Automatic readings enabled")
			self._schedule_auto_read(0)
		else:
			self.auto_read_enabled.set(False)
			self._cancel_auto_read()
			self.status.set("Manual mode selected")
		self._update_measurement_action_ui()

	def _toggle_auto_read_pause(self):
		"""Pause or resume the timer without changing the selected Auto Read mode."""
		if not self.connected or self.instrument is None or self.read_mode.get() != "AUTO":
			return
		if self.auto_read_enabled.get():
			self.auto_read_enabled.set(False)
			self._cancel_auto_read()
			self.status.set("Automatic readings paused")
		else:
			self.auto_read_enabled.set(True)
			self.status.set("Automatic readings enabled")
			self._schedule_auto_read(0)
		self._update_measurement_action_ui()

	def _schedule_auto_read(self, delay_ms=AUTO_READ_INTERVAL_MS):
		"""Schedule one poll only when connected and no poll is already pending."""
		if (not self.connected or self.instrument is None
				or self.read_mode.get() != "AUTO" or not self.auto_read_enabled.get()
				or self._auto_read_after_id is not None):
			return
		self._auto_read_after_id = self.root.after(delay_ms, self._auto_read_tick)

	def _cancel_auto_read(self):
		"""Cancel the pending Auto Read callback, if one exists."""
		if self._auto_read_after_id is not None:
			self.root.after_cancel(self._auto_read_after_id)
			self._auto_read_after_id = None

	def _auto_read_tick(self):
		"""Wait for AC settling asynchronously, then start one Auto Read measurement."""
		self._auto_read_after_id = None
		if (not self.connected or self.instrument is None or self.read_mode.get() != "AUTO"
				or not self.auto_read_enabled.get()):
			return
		settle_ms = (int(SOURCE_SETTLE_SECONDS * 1000)
					 if self.mode.get() in ("AC LEVEL", "SINAD") else 0)
		self.status.set(
			"Auto Read: waiting for settle time..."
			if settle_ms else "Auto Read: updating measurement...")
		self._auto_read_after_id = self.root.after(settle_ms, self._auto_read_measure)

	def _auto_read_measure(self):
		"""Read without blocking on settling, then schedule the next poll after completion."""
		self._auto_read_after_id = None
		if (not self.connected or self.instrument is None or self.read_mode.get() != "AUTO"
				or not self.auto_read_enabled.get()):
			return
		self.status.set("Auto Read: updating measurement...")
		self.root.update_idletasks()
		if not self.measure(show_errors=False, wait_for_settle=False):
			error = self.status.get()
			self.auto_read_enabled.set(False)
			self.status.set(f"Automatic readings stopped: {error}")
			self._update_measurement_action_ui()
			return
		self.status.set("Auto Read: reading updated")
		self._schedule_auto_read(AUTO_READ_INTERVAL_MS)

	def _read_instrument_measurement(self, mode, wait_for_settle=True):
		"""Query the instrument using the command associated with the selected measurement."""
		# RL selects the left display; measurement queries with RR select the right.
		if mode in ("AC LEVEL", "FREQUENCY"):
			if mode == "AC LEVEL":
				if wait_for_settle:
					time.sleep(SOURCE_SETTLE_SECONDS)
				command = "M1T3RR"
			else:
				command = "RL"
			response = self.instrument.query(command).strip()
			if not response:
				reading = "AC level" if command == "M1T3RR" else "left-display"
				raise ValueError(f"Instrument returned an empty {reading} reading")
			if command == "M1T3RR":
				return self._format_ac_level(response)
			return _format_engineering_reading(response, "Hz")
		commands = {
			"DISTORTION": ("M3RR", "%"),
			"DC LEVEL": ("S1", "V"),
		}
		if mode == "SINAD":
			command, unit = "M2", "dB"
		else:
			try:
				command, unit = commands[mode]
			except KeyError:
				raise ValueError(f"Unsupported measurement mode: {mode}") from None
		if mode == "SINAD" and wait_for_settle:
			time.sleep(SOURCE_SETTLE_SECONDS)
		if mode == "SINAD":
			self.instrument.write("M2")
			response = self.instrument.query("RR").strip()
			if not response:
				raise ValueError("Instrument returned an empty SINAD reading")
			if self.log_linear_mode.get() == "Log":
				value = _parse_decibel_reading(response, "dB")
				return f"{value:.5g} dB"
			value = _parse_percentage_reading(response)
			return f"{value:.5g}%"
		response = self.instrument.query(command).strip()
		if mode == "DC LEVEL":
			if not response:
				raise ValueError("Instrument returned an empty DC level reading")
			if self.log_linear_mode.get() == "Log":
				unit = (
					"dB" if self.relative_absolute_mode.get() == "Relative" else "dBV")
				value = _parse_decibel_reading(response, unit)
				return f"{value:.5g} dB"
			if self.relative_absolute_mode.get() == "Relative":
				value = _parse_percentage_reading(response)
				return f"{value:.5g}%"
			return _format_engineering_reading(response, "V")
		if mode == "DISTORTION":
			if self.log_linear_mode.get() == "Log":
				value = _parse_decibel_reading(response, "dB")
				return f"{value:.5g} dB"
			value = _parse_percentage_reading(response)
			return f"{value:.4g} %"
		value = float(response)
		if not math.isfinite(value):
			raise ValueError(f"Instrument returned a non-finite reading: {response!r}")
		return f"{value:.4g} {unit}"

	def _send_source_settings(self):
		"""Send frequency and amplitude using the selected source-level units."""
		freq, level = self._numeric_settings()
		time.sleep(SOURCE_SETTLE_SECONDS)
		self.instrument.write(f"FR{freq:.12g}HZ")
		if self.level_unit.get() == "dBm/dBu":
			time.sleep(SOURCE_SETTLE_SECONDS)
			self.instrument.write(f"AP{level:.12g}DBM")
			return
		# _numeric_settings normalizes both V RMS and mV RMS selections to volts.
		time.sleep(SOURCE_SETTLE_SECONDS)
		self.instrument.write(f"AP{level:.12g}VL")

	@_shows_busy_state
	def _set_source(self):
		"""Apply source settings, recover once after a timeout, and measure in Manual mode."""
		if not self.connected or self.instrument is None:
			return
		try:
			self._send_source_settings()
		except (ValueError, OverflowError) as exc:
			self.status.set(f"Source settings failed: {exc}")
			messagebox.showerror("Source settings failed", str(exc))
			return
		except Exception as exc:
			if not _is_visa_timeout(exc):
				self.status.set(f"Source settings failed: {exc}")
				messagebox.showerror("Source settings failed", str(exc))
				return
			self.status.set(f"Source settings timed out: {exc}")
			if not self._confirm_timeout_recovery(exc):
				return
			try:
				self._reapply_measurement_state()
				self._send_source_settings()
			except Exception as retry_exc:
				self.status.set(f"Source settings retry failed after LCL: {retry_exc}")
				messagebox.showerror("Source settings retry failed", str(retry_exc))
				return
		self._set_source_settings_dirty(False)
		self.status.set("Source settings sent to instrument")
		self._refresh()
		self._update_source_output_indicator()
		if self.read_mode.get() == "MANUAL":
			self._measure_once()

	@_shows_busy_state
	def _set_source_off(self):
		"""Set zero volts RMS and apply the source-off setting with one action."""
		if not self.connected or self.instrument is None:
			return
		self.level.set("0.000")
		self.level_unit.set("V RMS")
		self._set_source()

	def _source_fields_changed(self, *_args):
		"""Mark the SET SOURCE button when a source input changes outside instrument sync."""
		if not self._updating_source_fields:
			self._set_source_settings_dirty(True)

	def _set_source_settings_dirty(self, dirty):
		"""Change the SET SOURCE button color to show whether inputs are unapplied."""
		self._source_settings_dirty = dirty
		button = getattr(self, "set_source_button", None)
		if button is not None:
			button.configure(
				bg="#a85d22" if dirty else self.KEY,
				activebackground="#c7772e" if dirty else "#647278")

	def _update_source_output_indicator(self):
		"""Highlight confirmed nonzero voltage or any dBm/dBu source output."""
		level_unit = self.level_unit.get()
		if level_unit == "dBm/dBu":
			source_is_on = True
		elif level_unit in ("V RMS", "mV RMS"):
			source_is_on = float(self.level.get()) != 0
		else:
			raise ValueError(f"Unsupported output level unit: {level_unit}")
		self.readout.configure(bg="#8f2525" if source_is_on else "#111a18")

	def _refresh(self):
		"""Update the small readout with source settings without initiating hardware I/O."""
		try:
			freq, _ = self._numeric_settings()
			freq_text = f"{freq / 1000:g} kHz" if freq >= 1000 else f"{freq:g} Hz"
		except (ValueError, OverflowError):
			freq_text = "invalid frequency"
		self.readout.config(
			text=f"{freq_text}   {self.level.get()} {self.level_unit.get()}   "
				 f"OUT Z: {self.output_impedance.get()}")

	@_shows_busy_state
	def _measure_once(self):
		"""Request one manual measurement and report its result in the status area."""
		if self.read_mode.get() != "MANUAL" or self.auto_read_enabled.get():
			return
		if self.measure():
			self.status.set("Manual measurement updated")

	@_shows_busy_state
	def connect(self):
		"""Open the selected VISA resource, initialize tracked modes, and take an initial reading."""
		if self.connected:
			messagebox.showinfo("Already connected", "Disconnect the current VISA session before connecting again.")
			return
		resource = self.resource.get().strip()
		if not resource:
			messagebox.showinfo("VISA resource", "Enter a resource such as GPIB0::28::INSTR or TCPIP0::host::inst0::INSTR.")
			return
		rm = None
		instrument = None
		try:
			pyvisa = _prepare_pyvisa()
			rm = pyvisa.ResourceManager()
			instrument = rm.open_resource(resource)
			instrument.read_termination = "\r"
			instrument.write_termination = "\r"
			instrument.timeout = 3000
			self.resource_manager = rm
			self.instrument = instrument
			self.connected = True
			self.status.set(f"Connecting: {resource}")
			self._updating_source_fields = True
			try:
				self.level_unit.set("dBm/dBu")
			finally:
				self._updating_source_fields = False
			# Automatic mode is selected before the application applies its tracked settings.
			instrument.write("*AU")
			time.sleep(SOURCE_SETTLE_SECONDS)
			if not self._set_output_impedance():
				raise RuntimeError("Could not apply the output impedance during connection")
			self._write_log_linear_mode()
			self._write_relative_absolute_mode()
			if not self._sync_source_settings():
				raise RuntimeError("Could not synchronize the instrument's source settings")
			self.hp_bp_filter.set("")
			self.lp_filter.set("")
			self._write_filter_group("HP/BP")
			self._write_filter_group("LP")
			time.sleep(SOURCE_SETTLE_SECONDS)
			if not self.measure():
				raise RuntimeError("The initial measurement failed; connection was not completed")
			self._update_connection_theme()
			self._set_connection_controls()
			self.status.set(f"Connected: {resource}")
		except ImportError:
			# Close partially opened VISA objects and explain the missing dependency to the user.
			cleanup_errors = []
			if instrument is not None:
				try:
					instrument.close()
				except Exception as exc:
					cleanup_errors.append(str(exc))
			if rm is not None:
				try:
					rm.close()
				except Exception as exc:
					cleanup_errors.append(str(exc))
			self._set_connection_controls()
			detail = "Install PyVISA and a compatible VISA backend to connect hardware."
			if cleanup_errors:
				detail += "\n\nCleanup errors: " + "; ".join(cleanup_errors)
			messagebox.showerror("PyVISA required", detail)
		except Exception as exc:
			# Roll back connection state if setup or the initial instrument commands fail.
			if _is_visa_timeout(exc) and instrument is not None:
				if self._confirm_timeout_recovery(exc):
					instrument = self.instrument
					self.resource_manager = rm
					self.connected = True
					try:
						instrument.write("*AU")
						time.sleep(SOURCE_SETTLE_SECONDS)
						impedance_command = (
							"47.0SP" if self.output_impedance.get() == "600 Ω" else "47.1SP")
						instrument.write(impedance_command)
						self.hp_bp_filter.set("")
						self.lp_filter.set("")
						self._reapply_measurement_state()
						if not self._sync_source_settings(allow_lcl_retry=False):
							raise RuntimeError("Could not synchronize source settings after LCL")
						if not self.measure(show_errors=False, allow_lcl_retry=False):
							raise RuntimeError(
								f"Initial measurement failed after LCL: {self.status.get()}")
						self._update_connection_theme()
						self._set_connection_controls()
						self.status.set(f"Connected: {resource} (recovered after LCL)")
						return
					except Exception as retry_exc:
						exc = retry_exc
			cleanup_errors = []
			if instrument is not None:
				try:
					instrument.close()
				except Exception as cleanup_exc:
					cleanup_errors.append(str(cleanup_exc))
			if rm is not None:
				try:
					rm.close()
				except Exception as cleanup_exc:
					cleanup_errors.append(str(cleanup_exc))
			self.instrument = None
			self.resource_manager = None
			self.connected = False
			self._update_connection_theme()
			self._set_connection_controls()
			self.status.set("Connection failed")
			detail = str(exc)
			if cleanup_errors:
				detail += "\n\nCleanup errors: " + "; ".join(cleanup_errors)
			messagebox.showerror("Connection failed", detail)

	@_shows_busy_state
	def disconnect(self):
		"""Close VISA resources, clear the display, and restore the disconnected UI state."""
		errors = []
		self.read_mode.set("MANUAL")
		self.auto_read_enabled.set(False)
		self._cancel_auto_read()
		if self.instrument is not None:
			try:
				self.instrument.close()
			except Exception as exc:
				errors.append(str(exc))
		if self.resource_manager is not None:
			try:
				self.resource_manager.close()
			except Exception as exc:
				errors.append(str(exc))
		self.instrument = None
		self.resource_manager = None
		self.connected = False
		self._update_connection_theme()
		self._set_connection_controls()
		self.display_caption.set("NOT CONNECTED")
		self.display_value.set("--")
		self.frequency_display_value.set("--")
		self.readout.config(text="No instrument connected")
		self.status.set("Disconnected" if not errors else "Disconnected with VISA cleanup error")
		if errors:
			messagebox.showerror("Disconnect failed", "\n".join(errors))

	def _send_clear_bus(self):
		"""Send the HP 8903B CL command through the normal command/error path."""
		self.command.set("CL")
		self.send_command()

	def _send_reset_command(self):
		"""Send the HP 8903B 41.0SP reset through the normal command/error path."""
		self.command.set("41.0SP")
		self.send_command()

	@_shows_busy_state
	def send_command(self, allow_lcl_retry=True):
		"""Send raw instrument commands, routing recognized queries and tracked modes specially."""
		command = self.command.get().strip()
		if not command:
			return
		if not self.connected or self.instrument is None:
			self._show_response("Not connected — command was not sent. Use simulation controls or connect a VISA instrument.")
			return
		try:
			# Known read commands return values even when the instrument command lacks '?'.
			query_codes = (
				"M1", "M1RR", "M1T2", "M1T3RR", "M3", "M3RR",
				"S1", "S2", "S3", "RF", "RL", "RR")
			normalized = command.upper()
			if normalized == "10.0SP":
				self._sync_source_settings()
				return
			if normalized in ("M2", "M2RR"):
				self.instrument.write("M2")
				result = self.instrument.query("RR").strip()
				if not result:
					raise ValueError("Instrument returned an empty SINAD reading")
				self._show_response(result)
				return
			if normalized in ("LG", "LN"):
				mode = "Log" if normalized == "LG" else "Linear"
				self._write_log_linear_mode(mode)
				self._show_response(f"{self.mode.get().title()} measurement set to {mode}.")
				self.measure()
				return
			if normalized in ("R0", "R1"):
				mode = "Relative" if normalized == "R1" else "Absolute"
				self._write_relative_absolute_mode(mode)
				self._show_response(f"Reference mode set to {mode}.")
				self.measure()
				return
			if normalized == "41.0SP":
				# Reset the analyzer and synchronize the app to its power-on defaults.
				self.instrument.write(command)
				for measurement_mode in self.log_linear_mode_by_function:
					self.log_linear_mode_by_function[measurement_mode] = "Linear"
				self.log_linear_mode.set("Linear")
				self._applied_log_linear_mode = "Linear"
				self.mode.set("AC LEVEL")
				self._last_selected_measurement_mode = "AC LEVEL"
				self.relative_absolute_mode.set("Absolute")
				self._applied_relative_absolute_mode = "Absolute"
				self._updating_source_fields = True
				try:
					self.frequency.set("1.000")
					self.frequency_unit.set("kHz")
					self.level.set("0.000")
					self.level_unit.set("V RMS")
					self.output_impedance.set("600 Ω")
				finally:
					self._updating_source_fields = False
				self._set_source_settings_dirty(False)
				self.display_caption.set("AC LEVEL")
				self.display_value.set("--")
				self.frequency_display_value.set("--")
				# Reset also clears filters; keep the checkbox state and instrument state aligned.
				self._track_filter_command("H0")
				self._track_filter_command("L0")
				self._write_log_linear_mode()
				self._write_relative_absolute_mode()
				self._write_filter_group("HP/BP")
				self._write_filter_group("LP")
				if not self._sync_source_settings(measure_after_retry=False):
					raise RuntimeError("Could not synchronize source settings after reset")
				reset_message = (
					"Reset sent; source and measurement displays restored to power-on defaults; "
					"filters cleared.")
				self._show_response(reset_message)
				self.measure()
				return
			is_measurement_query = normalized in query_codes
			if "?" in command or is_measurement_query:
				result = self.instrument.query(command)
				self._show_response(str(result).strip())
			else:
				self.instrument.write(command)
				filter_state_changed = self._track_filter_command(normalized)
				response = ("Command sent; check the instrument displays for source settings."
							if normalized == "10.0SP" else "Command sent.")
				self._show_response(response)
				if filter_state_changed:
					self.measure()
		except Exception as exc:
			if _is_visa_timeout(exc) and allow_lcl_retry:
				if not self._confirm_timeout_recovery(exc):
					self._show_response(f"VISA timeout; retry canceled: {exc}")
					return
				try:
					self._reapply_measurement_state()
					self.send_command(allow_lcl_retry=False)
				except Exception as retry_exc:
					self._show_response(f"I/O retry failed after LCL: {retry_exc}")
				return
			self._show_response(f"I/O error: {exc}")

	def _show_response(self, text):
		"""Replace the command-console output while keeping its text widget read-only."""
		self.response.configure(state="normal")
		self.response.delete("1.0", "end")
		self.response.insert("end", text)
		self.response.configure(state="disabled")


if __name__ == "__main__":
	root = tk.Tk()
	HP8903BRemote(root)
	root.mainloop()
