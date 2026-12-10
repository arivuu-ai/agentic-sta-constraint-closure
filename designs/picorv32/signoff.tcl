# Signoff-style check of a placed, globally routed design: detailed route, then parasitic
# extraction (OpenRCX) from the routed wires. Changes no cell: only wires are added.
# Inputs from the environment: PNR_DB PNR_SDC PNR_LIB PNR_OUT PNR_THREADS
set plat /OpenROAD-flow-scripts/flow/platforms/sky130hd
set out $::env(PNR_OUT)

read_lef $plat/lef/sky130_fd_sc_hd.tlef
read_lef $plat/lef/sky130_fd_sc_hd_merged.lef
read_liberty $::env(PNR_LIB)
read_db $::env(PNR_DB)
read_sdc $::env(PNR_SDC)
source $plat/setRC.tcl
set_propagated_clock [all_clocks]
set_thread_count $::env(PNR_THREADS)

set_global_routing_layer_adjustment met1-met5 0.2
set_routing_layers -clock met3-met5 -signal met1-met5
global_route -congestion_iterations 50
detailed_route -output_drc $out/route_drc.rpt -droute_end_iter 20 -verbose 0
puts "@@PNR route_drc_violations [detailed_route_num_drvs]"

define_process_corner -ext_model_index 0 X
extract_parasitics -ext_model_file $plat/rcx_patterns.rules
write_spef $out/parasitics.spef
write_verilog $out/netlist.v
write_db $out/design.odb
puts "@@PNR area_after"
report_design_area
puts "@@PNR DONE"
