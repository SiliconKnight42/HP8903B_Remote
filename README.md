# HP8903B_Remote
Simple Remote control app for HP8903B Audio Analyzer

v0.9 - Released 15Dec26 - initial basic app.

This is a quick and dirty remote control app for an HP8903B Audio Analyzer.  

Mine is mounted in a fashion where accessing the front panel (either for operating controls or reading the displays) is not very convenient (especially if I'm poking around a circuit with probes), so I created this app to provide a "remote" interface for control and display of the features that I most commonly use.  These features include:

Measurement types/modes:
- Level: Both AC and DC
- Frequency (only in AC Level mode)
- SINAD
- Distortion

Single measurement, or automatic/continuous measurements.

Filters - selection of any of up the 4 input filters (my instrument has the 400Hz HPF and CCITT Weighting installed, so those are the labels in the UI)
Manual command send/receive.

Output Source:
  When the app is started, the current Output Source settings are retrieved and displayed in the Output Source Controls.
  Frequency and amplitude settings, with preset buttons for 100Hz, 1.0kHz, and 10kHz, and -60dBm, -15dBm, and -10dBm. 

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
  
All display units are converted to standard "Engineering Notation" 
  (making it easier to read 25mV rather than +25000E-4)

This is built using PyVISA (requires Python v3.8+) to access the instrument via the GPIB bus.  My setup uses a Keysight 82357B USB to GPIB adpater (and Keysight VISA drivers).  I don't know if this will work for other interfaces.

Features NOT included in this app include:
  Sweep functions, SNR, Distortion Level

Sample UI:
<img width="802" height="816" alt="image" src="https://github.com/user-attachments/assets/b67e4b79-7f49-4926-906e-6eec9691276b" />
