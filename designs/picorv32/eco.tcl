# Apply an ECO (cell resizes, buffer trees on high-fanout nets) to a placed design,
# legalize, re-route globally and re-estimate parasitics. No optimisation commands are run:
# only the operations listed in ECO_OPS.
# Inputs from the environment: PNR_DB PNR_SDC PNR_LIB PNR_OUT ECO_OPS ECO_TAG ECO_HOLD (all | none)
set plat /OpenROAD-flow-scripts/flow/platforms/sky130hd
set out $::env(PNR_OUT)
set ::eco_tag $::env(ECO_TAG)
set ::eco_n 0
set ::eco_resized {}
set ::eco_was {}
set ::eco_reroute {}

read_lef $plat/lef/sky130_fd_sc_hd.tlef
read_lef $plat/lef/sky130_fd_sc_hd_merged.lef
read_liberty $::env(PNR_LIB)
read_db $::env(PNR_DB)
read_sdc $::env(PNR_SDC)
source $plat/setRC.tcl
set_propagated_clock [all_clocks]

source [file join [file dirname [info script]] eco_ops.tcl]

puts "@@PNR area_before"
report_design_area
set ::eco_check 1
set ::eco_bad 0
source $::env(ECO_OPS)
if {$::eco_bad} { puts "@@PNR REFUSED $::eco_bad unresolved name(s); nothing was changed"; puts "@@PNR DONE"; exit }
set ::eco_check 0
# Incremental global route: nets the ECO does not touch keep their existing routes,
# so their parasitics (and timing) do not move.
set_global_routing_layer_adjustment met1-met5 0.2
set_routing_layers -clock met3-met5 -signal met1-met5
global_route -start_incremental
# Legalising the patch's cells normally shifts their neighbours by a few sites. A shifted cell has its wires
# re-routed, so timing can move on paths the patch never touched (clock nets included, when a flop or a clock
# cell is shifted). With ECO_HOLD=all every cell the patch does not resize is held where it is, and only the
# patch's own cells are moved into free sites: quieter for the rest of the design, a little worse for the
# patch's own cells, which may land further away. ECO_HOLD=none is the plain legalisation.
set eco_held {}
if {$::env(ECO_HOLD) eq "all"} {
    foreach inst [[ord::get_db_block] getInsts] {
        if {[$inst getPlacementStatus] eq "PLACED"} { $inst setPlacementStatus FIRM; lappend eco_held $inst }
    }
}
source $::env(ECO_OPS)
if {[llength $eco_held]} { foreach inst $::eco_resized { $inst setPlacementStatus PLACED } }
puts "@@PNR hold $::env(ECO_HOLD): [llength $eco_held] cells held, [llength $::eco_resized] resized"
detailed_placement
foreach inst $eco_held { $inst setPlacementStatus PLACED }
check_placement
global_route -end_incremental -congestion_iterations 50

# Design-rule check inside this run (ECO_PRE_DRV: the nets that already violate, per view, from the OpenSTA run of the
# unpatched design). With the patch placed and routed, max slew / max capacitance are measured here in the plain
# estimate and with every wire capacitance scaled by ECO_GUARD (the guard band). If a resize loads or drives a net
# that was clean and violates now, the run names those resizes and stops without writing a design: the caller places
# the patch again without them. This decides no gate; a design that is written goes through every gate in OpenSTA.
proc eco_norm {n} { return [string map {\\ {}} $n] }
proc eco_rc {plat scale} {
    set fh [open $plat/setRC.tcl]
    while {[gets $fh ln] >= 0} {
        if {[regexp {^set_layer_rc .*-capacitance\s+(\S+)} $ln -> c]} { regsub -- {-capacitance\s+\S+} $ln "-capacitance [expr {$c * $scale}]" ln }
        if {[string trim $ln] ne ""} { eval $ln }
    }
    close $fh
}
proc eco_viol {file} {
    report_check_types -max_slew -max_capacitance -violators -digits 4 -no_line_splits > $file
    set res [dict create]
    set fh [open $file]
    while {[gets $fh ln] >= 0} {
        if {![string match "*(VIOLATED)" $ln]} { continue }
        set name [string map {{[} {\[} {]} {\]}} [lindex [split [string trim $ln]] 0]]
        set p [get_pins -quiet $name]
        if {[llength $p] == 1} { set dn [[sta::sta_to_db_pin $p] getNet] } else {
            set pt [get_ports -quiet $name]
            if {[llength $pt] != 1} { continue }
            set dn [[sta::sta_to_db_port $pt] getNet]
        }
        if {$dn ne "NULL"} { dict set res [eco_norm [$dn getName]] 1 }
    }
    close $fh
    return $res
}
if {[info exists ::env(ECO_PRE_DRV)] && [llength $::eco_was]} {
    set pre(plain) [dict create]; set pre(guard) [dict create]
    set fh [open $::env(ECO_PRE_DRV)]
    while {[gets $fh ln] >= 0} { if {[llength $ln] == 2} { dict set pre([lindex $ln 0]) [lindex $ln 1] 1 } }
    close $fh
    set bad [dict create]
    foreach {view scale} [list guard $::env(ECO_GUARD) plain 1.0] {
        eco_rc $plat $scale
        estimate_parasitics -global_routing
        dict for {net _} [eco_viol $out/drv_in_run.txt] { if {![dict exists $pre($view) $net]} { dict set bad $net $view } }
    }
    file delete $out/drv_in_run.txt
    set hits 0
    foreach r $::eco_was {
        lassign $r inst name
        foreach it [$inst getITerms] {
            set dn [$it getNet]
            if {$dn eq "NULL" || !([$it isInputSignal] || [$it isOutputSignal])} { continue }
            set n [eco_norm [$dn getName]]
            if {[dict exists $bad $n]} { puts "@@ECO OVER_LIMIT resize $name: $n | [dict get $bad $n]"; incr hits; break }
        }
    }
    puts "@@PNR in-run design-rule check: [dict size $bad] clean net(s) violate, $hits resize(s) on or loading them"
    if {$hits} { puts "@@PNR STOPPED"; puts "@@PNR DONE"; exit }
}
estimate_parasitics -global_routing -spef_file $out/parasitics.spef
write_verilog $out/netlist.v
write_db $out/design.odb
puts "@@PNR area_after"
report_design_area
puts "@@PNR DONE"
