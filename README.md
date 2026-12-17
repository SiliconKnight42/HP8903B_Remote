# HP8903B_Remote
Simple Remote control app for HP8903B Audio Analyzer

v0.9 - Released 15Dec26 - initial basic app.

v0.9.20 - Released 17Dec26 - Many UI updates and bug fixes, including stuck GPIB bus automatic recovery.

This is a quick and dirty remote control app for an HP8903B Audio Analyzer.  

Mine is mounted in a fashion where accessing the front panel (either for operating controls or reading the displays) is not very convenient (especially if I'm poking around a circuit with probes), so I created this app to provide a "remote" interface for control and display of the features that I most commonly use.  These features include:

Measurement types/modes:
- Level: Both AC and DC
- Frequency (Except in DC Level mode)
- SINAD
- Distortion

Single measurement, or automatic/continuous measurements (repeats the selected measurement about 2-3 times per second).

Filters - selection of any of up the 4 input filters (my instrument has the 400Hz HPF and CCITT Weighting installed in the HPF slots, so those are the labels in the UI)
Manual command send/receive.

Output Source:
  When the app is started, the current Output Source settings are retrieved and displayed in the Output Source Controls.
  Frequency and amplitude settings, with preset buttons for 100Hz, 1.0kHz, and 10kHz, and -60dBm, -15dBm, and -10dBm. Also has an "OFF" button for source (sets to 0V RMS).

Note the following information regarding the Output Source units on the HP8903:  NOTE: Audio levels in dBu are marked as dBm on the HP8903. 
  dB Conversion Chart: 0dBV = 2.2 dBu
  0dBu = 0dBm assuming the load = 600 ohms
  Be aware that dBu is a measure of voltage and dBm is a measure of power. The HP8903, for example, should be labeled dBu instead of dBm since it is a voltage measurement. These two terms are often used interchangeably even though they have different meanings.

Log/Linear Option:
  Level, SINAD, and Distortion measurements support both Log and Linear modes:
    For Level measurements, Linear is reported in V and Log is reported in dBV.
    For SINAD/Distortion measurements, Linear is reported in % and Log is reported in dB.

Relative/Absolute Option:
  Level, SINAD, and Distortion measurements also support Relative and Absolute (called Ratio on the original instrument) modes:
    Linear is reported in % and Log is reported in dB, with the initial, unchanged input reading as 100% or 0dB.

Note: Anytime the Measurement mode is changed (e.g. AC Level to SINAD, etc.), the Log/Linear and Relative/Absolute modes will be reset to Linear/Absolute.  This is due to some observed inconsistent behavior from the HP8903 about how it "remembers" these settings between measurement modes, and the lack of any GPIB command to retrieve the current state of these settings.

There is a "Raw Instrument Command" box, allowing the user to manually send GPIB commands to the Instrument - caution should be used to ensure the transmitted command is valid and will not cause harm to the instrument and/or test setup.

All display units are converted to standard "Engineering Notation" 
  (making it easier to read 250mV rather than +25000E-6)

This is built using PyVISA (requires Python v3.8+) to access the instrument via the GPIB bus.  My setup uses a Keysight 82357B USB to GPIB adpater (and Keysight VISA drivers).  I don't know if this will work for other interfaces.

Features NOT included in this app include:
  Sweep functions, SNR, and Distortion Level

Sample UI (updated for 0.9.20:

<img width="999" height="881" alt="UI-v0 9 20" src="https://github.com/user-attachments/assets/959738e9-e0a4-4f94-8cde-31478b0ebf7a" />


Picture of my HP8903B (in case you don't know what this instrument looks like:

<img width="1157" height="351" alt="HP8903B-Front_Panel" src="https://github.com/user-attachments/assets/180fa97b-e622-4896-8a0f-0a838bdfd318" />


