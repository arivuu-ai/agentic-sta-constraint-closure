# Routed ECO: apply the operations of ECO_OPS to a detail-routed design and keep its route. Only the nets the patch
# touches are routed again; every other net keeps the wires it has. Then parasitics are extracted (OpenRCX) from the
# routed wires (by the caller, reextract.tcl). No optimisation commands are run: only the operations listed in ECO_OPS.
# Inputs from the environment: PNR_DB (detail-routed) PNR_SDC PNR_LIB PNR_OUT ECO_OPS ECO_TAG PNR_THREADS ECO_REROUTE
#
# How the route is kept (OpenROAD detailed router, incremental mode): a net that has wires in the database is read
# as routed, and in the first iterations the router routes only nets that have no wires (rip-up mode INCR in
# drt/FlexDR.cpp); later iterations repair what the design-rule check finds, around each violation. So:
#  1. every cell outside the patch is held in place while the patch is legalized (only the patch's cells move);
#  2. the wires of every net on a cell of the patch (resized, inserted) are removed: those nets are routed again;
#  3. the nets named by a route violation of the routed design are routed again as well;
#  4. nets whose stored wire the router misreads are routed again too (see eco_misread);
#  5. a full global route makes guides for every net;
#  6. detailed route; the result is checked: every signal net with two or more pins must have wires.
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
set_thread_count $::env(PNR_THREADS)

source [file join [file dirname [info script]] eco_ops.tcl]

puts "@@PNR area_before"
report_design_area
set ::eco_check 1
set ::eco_bad 0
source $::env(ECO_OPS)
if {$::eco_bad} { puts "@@PNR REFUSED $::eco_bad unresolved name(s); nothing was changed"; puts "@@PNR DONE"; exit }
set ::eco_check 0
set t0 [clock milliseconds]
set block [ord::get_db_block]

# 1. Patch, with every cell outside it held in place (moving a neighbour would break its wires).
set held {}
foreach inst [$block getInsts] {
    if {[$inst getPlacementStatus] eq "PLACED"} { $inst setPlacementStatus FIRM; lappend held $inst }
}
source $::env(ECO_OPS)
foreach inst $::eco_resized { $inst setPlacementStatus PLACED }
puts "@@PNR hold all: [llength $held] cells held, [llength $::eco_resized] resized"
detailed_placement
foreach inst $held { $inst setPlacementStatus PLACED }
check_placement

# 2. Nets on the patch's cells: the resized ones and every cell this run inserted (named after ECO_TAG).
set rip [dict create]
proc eco_rip_inst {inst why} {
    foreach it [$inst getITerms] {
        set n [$it getNet]
        if {$n ne "NULL" && [$n getSigType] eq "SIGNAL"} { dict set ::rip [$n getName] [list $n $why] }
    }
}
set touched $::eco_resized
foreach inst [$block getInsts] { if {[string first "${::eco_tag}_" [$inst getName]] == 0} { lappend touched $inst } }
foreach inst $touched { eco_rip_inst $inst patch }
foreach n $::eco_reroute { if {[$n getSigType] eq "SIGNAL"} { dict set ::rip [$n getName] [list $n patch] } }

# 3. Nets named by the route violations of the routed design (ECO_REROUTE: one net name per line, taken by the caller
#    from the route report of the run that made this route).
if {[info exists ::env(ECO_REROUTE)] && $::env(ECO_REROUTE) ne ""} {
    set fh [open $::env(ECO_REROUTE)]
    while {[gets $fh name] >= 0} {
        set n [$block findNet $name]
        if {$n ne "NULL" && [$n getSigType] eq "SIGNAL" && ![dict exists $::rip $name]} { dict set ::rip $name [list $n route_violation] }
    }
    close $fh
}

# 4. The router reads a stored wire wrongly when a point with an explicit extension follows a bend without a via in
#    between (drt io.cpp tests the bend only for a plain point, and joins the two segments into one diagonal one,
#    which stops the run with DRT-1010). Such wires appear after OpenRCX has re-ordered the wires of a database
#    (signoff.tcl and this script write the database before extraction for that reason; measured: 0 such nets in a
#    database written before extraction, 89 in the same route written after it). Any found are routed again.
proc eco_misread {net} {
    set w [$net getWire]
    if {$w eq "NULL"} { return 0 }
    set d [odb::dbWireDecoder]
    $d begin $w
    set pts {}
    while {1} {
        set op [$d next]
        if {$op == $odb::dbWireDecoder_END_DECODE} { break }
        if {$op == $odb::dbWireDecoder_POINT} {
            lappend pts [lrange [$d getPoint] 0 1]
        } elseif {$op == $odb::dbWireDecoder_POINT_EXT} {
            set p [lrange [$d getPoint_ext] 0 1]
            if {[llength $pts] >= 2} {
                lassign [lindex $pts end-1] ax ay; lassign [lindex $pts end] bx by; lassign $p cx cy
                if {($ax == $bx) != ($bx == $cx)} { return 1 }
            }
            lappend pts $p
        } elseif {$op == $odb::dbWireDecoder_PATH || $op == $odb::dbWireDecoder_JUNCTION || $op == $odb::dbWireDecoder_SHORT
                  || $op == $odb::dbWireDecoder_VWIRE || $op == $odb::dbWireDecoder_VIA || $op == $odb::dbWireDecoder_TECH_VIA} {
            set pts {}
        }
    }
    return 0
}
set nmis 0
foreach n [$block getNets] {
    if {[$n getSigType] ne "SIGNAL" || [dict exists $::rip [$n getName]]} { continue }
    if {[eco_misread $n]} { dict set ::rip [$n getName] [list $n misread_wire]; incr nmis }
}
set counts [dict create patch 0 route_violation 0 misread_wire 0]
dict for {name v} $::rip {
    lassign $v n why
    dict incr counts $why
    set w [$n getWire]
    if {$w ne "NULL"} { odb::dbWire_destroy $w }
    puts "@@ECO REROUTE $why $name"
}
puts "@@PNR rerouted_nets [dict size $::rip] [dict get $counts patch] [dict get $counts route_violation] [dict get $counts misread_wire]"

# 5. Guides for every net, then 6. detailed route. Nets with wires keep them.
set_global_routing_layer_adjustment met1-met5 0.2
set_routing_layers -clock met3-met5 -signal met1-met5
global_route -congestion_iterations 50
# Guides stay on every net: the first iterations route only the nets without wires (rip-up mode INCR); the later ones
# may rip up and re-route a kept net next to a violation, which needs its guide. Measured on s03 (one resize, one
# repeater): with guides only on the re-routed nets 22 violations were left that the router could not touch; with
# guides on every net 0, and 161 of 7774 nets changed their extracted capacitance by more than 1%.
# The violations the router finds in a route read back from the database (23 on s03 with nothing changed) are all
# spacing between a clock wire and a signal wire; repairing them can move a clock wire (measured on a05: capture clock
# latency of eight endpoints 0.5 ps lower). Taking the guides off the clock nets so that they cannot move left 11 of
# those violations unrepaired after 20 iterations (s03), so clock nets keep their guides; the gates measure the effect.
puts "@@PNR seconds_global_route [expr {([clock milliseconds] - $t0) / 1000.0}]"
detailed_route -output_drc $out/route_drc.rpt -droute_end_iter 20 -verbose 1
puts "@@PNR route_drc_violations [detailed_route_num_drvs]"
puts "@@PNR seconds_detailed_route [expr {([clock milliseconds] - $t0) / 1000.0}]"
set open 0
foreach n [$block getNets] {
    if {[$n getSigType] ne "SIGNAL"} { continue }
    if {[llength [$n getITerms]] + [llength [$n getBTerms]] < 2} { continue }
    if {[$n getWire] eq "NULL"} { incr open; puts "@@ECO UNROUTED [$n getName]" }
}
puts "@@PNR unrouted_nets $open"

# Extraction is not made here: the caller extracts the written database in a fresh process (reextract.tcl), the same
# way every later measurement of this route is made. Measured on s03: an extraction made in this process after the
# detailed route and one made from the written database give the same wire capacitance per net but a differently
# ordered RC network (setup WNS 15 ps apart); two extractions of the written database are identical.
write_db $out/design.odb
write_verilog $out/netlist.v
puts "@@PNR seconds_total [expr {([clock milliseconds] - $t0) / 1000.0}]"
puts "@@PNR area_after"
report_design_area
puts "@@PNR DONE"
