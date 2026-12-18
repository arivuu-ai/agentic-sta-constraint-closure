# Repair trial: what can OpenROAD's own timing repair close on a given list of endpoints?
# Repairs setup on those endpoints only, on a copy of the design in force, then legalizes and
# global-routes it. The result is measured in OpenSTA by the caller and is never the design in force.
# Inputs from the environment: PNR_DB PNR_SDC PNR_LIB PNR_OUT TRIAL_ENDPOINTS (file, one endpoint per line) TRIAL_MARGIN (ns)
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

# A design kept with its detailed route (routed ECO) is tried without its wires: the trial is a global-route estimate.
set n 0
foreach net [[ord::get_db_block] getNets] {
    if {[$net getSigType] in {POWER GROUND}} { continue }
    set w [$net getWire]
    if {$w ne "NULL"} { odb::dbWire_destroy $w; incr n }
}
puts "@@PNR wires_removed $n"
set_global_routing_layer_adjustment met1-met5 0.2
set_routing_layers -clock met3-met5 -signal met1-met5

# repair_timing works on every violating endpoint and has no endpoint list (its -path_group takes built-in groups only).
# So every other setup endpoint is made a false path, in this process only; OpenSTA then measures the result with the
# trial's real constraints, other endpoints included.
set want [dict create]
set f [open $::env(TRIAL_ENDPOINTS)]
foreach e [split [string trim [read $f]] "\n"] { dict set want $e 0 }
close $f
set others {}
foreach o [concat [all_registers -data_pins] [all_registers -async_pins] [all_outputs]] {
    set e [string map {\\ {}} [get_full_name $o]]
    if {[dict exists $want $e]} { dict set want $e 1 } else { lappend others $o }
}
dict for {e found} $want { if {!$found} { puts "@@PNR UNRESOLVED $e" } }
set_false_path -setup -to $others
puts "@@PNR endpoints [dict size $want] others [llength $others]"
puts "@@PNR area_before"
report_design_area
# Two rounds on global-route parasitics, aiming for some extra slack. Measured on known cases: one round on the placement
# estimate leaves up to 1.5 ns more and leaves failing some endpoints this recipe closes.
foreach round {1 2} {
    global_route -congestion_iterations 50
    estimate_parasitics -global_routing
    repair_timing -setup -setup_margin $::env(TRIAL_MARGIN) -repair_tns 100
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
