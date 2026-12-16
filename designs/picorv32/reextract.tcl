# Parasitic extraction (OpenRCX) of a detail-routed design as it is: no cell and no wire is changed.
# Inputs from the environment: PNR_DB PNR_OUT
set plat /OpenROAD-flow-scripts/flow/platforms/sky130hd
set out $::env(PNR_OUT)
read_lef $plat/lef/sky130_fd_sc_hd.tlef
read_lef $plat/lef/sky130_fd_sc_hd_merged.lef
read_db $::env(PNR_DB)
source $plat/setRC.tcl
define_process_corner -ext_model_index 0 X
extract_parasitics -ext_model_file $plat/rcx_patterns.rules
write_spef $out/parasitics.spef
write_verilog $out/netlist.v
puts "@@PNR DONE"
