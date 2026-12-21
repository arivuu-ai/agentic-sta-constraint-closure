# Second tool baseline: OpenROAD's repair run with the care the loop itself gets. Same inputs and constraints (as given,
# right or wrong) as repair.tcl. What differs from repair.tcl:
# - every repair step works on global-route parasitics, not on the placement estimate;
# - design rules are repaired with margins (slew and capacitance, percent), setup in two rounds with extra slack, hold
#   with the loop's hold routing margin: the margins stand in for what detailed route and extraction add;
# - delay cells are allowed for hold repair (the loop's hold ECO uses them).
# Inputs from the environment: PNR_DB PNR_SDC PNR_LIB PNR_OUT PNR_REPAIR (setup | hold)
#   REPAIR_SETUP_MARGIN (ns) REPAIR_HOLD_MARGIN (ns) REPAIR_DRV_MARGIN (percent)
set plat /OpenROAD-flow-scripts/flow/platforms/sky130hd
set out $::env(PNR_OUT)

read_lef $plat/lef/sky130_fd_sc_hd.tlef
read_lef $plat/lef/sky130_fd_sc_hd_merged.lef
read_liberty $::env(PNR_LIB)
read_db $::env(PNR_DB)
read_sdc $::env(PNR_SDC)
source $plat/setRC.tcl
set_propagated_clock [all_clocks]
set_dont_use {sky130_fd_sc_hd__probe* sky130_fd_sc_hd__lpflow* sky130_fd_sc_hd__clkdly* sky130_fd_sc_hd__dlymetal*}
set_global_routing_layer_adjustment met1-met5 0.2
set_routing_layers -clock met3-met5 -signal met1-met5

puts "@@PNR area_before"
report_design_area
global_route -congestion_iterations 50
estimate_parasitics -global_routing
if {$::env(PNR_REPAIR) eq "setup"} {
    repair_design -slew_margin $::env(REPAIR_DRV_MARGIN) -cap_margin $::env(REPAIR_DRV_MARGIN)
    detailed_placement
    foreach round {1 2} {
        global_route -congestion_iterations 50
        estimate_parasitics -global_routing
        repair_timing -setup -setup_margin $::env(REPAIR_SETUP_MARGIN) -repair_tns 100
        detailed_placement
    }
} else {
    repair_timing -hold -hold_margin $::env(REPAIR_HOLD_MARGIN)
    detailed_placement
}
check_placement
global_route -congestion_iterations 50
estimate_parasitics -global_routing -spef_file $out/parasitics.spef
write_verilog $out/netlist.v
write_db $out/design.odb
puts "@@PNR area_after"
report_design_area
puts "@@PNR DONE"
