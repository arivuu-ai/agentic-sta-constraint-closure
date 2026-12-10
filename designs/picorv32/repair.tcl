# Tool baseline: OpenROAD's own repair_design + repair_timing on a placed scenario.
# This is what a push-button flow does with the constraints it is given, right or wrong.
# Inputs from the environment: PNR_DB PNR_SDC PNR_LIB PNR_OUT
# OpenROAD times one corner per session, so the baseline is two passes: PNR_REPAIR=setup at the
# setup corner (repair_design + repair_timing -setup), then PNR_REPAIR=hold at the hold corner
# (repair_timing -hold) on the result. Each pass sees only its own corner.
set plat /OpenROAD-flow-scripts/flow/platforms/sky130hd
set out $::env(PNR_OUT)

read_lef $plat/lef/sky130_fd_sc_hd.tlef
read_lef $plat/lef/sky130_fd_sc_hd_merged.lef
read_liberty $::env(PNR_LIB)
read_db $::env(PNR_DB)
read_sdc $::env(PNR_SDC)
source $plat/setRC.tcl
set_propagated_clock [all_clocks]
set_dont_use {sky130_fd_sc_hd__probe* sky130_fd_sc_hd__lpflow* sky130_fd_sc_hd__clkdly* sky130_fd_sc_hd__dlygate* sky130_fd_sc_hd__dlymetal*}
estimate_parasitics -placement

puts "@@PNR area_before"
report_design_area
if {$::env(PNR_REPAIR) eq "setup"} {
    repair_design
    repair_timing -setup
} else {
    repair_timing -hold
}
detailed_placement
check_placement

set_global_routing_layer_adjustment met1-met5 0.2
set_routing_layers -clock met3-met5 -signal met1-met5
global_route -congestion_iterations 50
estimate_parasitics -global_routing -spef_file $out/parasitics.spef
write_verilog $out/netlist.v
write_db $out/design.odb
puts "@@PNR area_after"
report_design_area
puts "@@PNR DONE"
