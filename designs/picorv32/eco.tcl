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

read_lef $plat/lef/sky130_fd_sc_hd.tlef
read_lef $plat/lef/sky130_fd_sc_hd_merged.lef
read_liberty $::env(PNR_LIB)
read_db $::env(PNR_DB)
read_sdc $::env(PNR_SDC)
source $plat/setRC.tcl
set_propagated_clock [all_clocks]

# Names arrive with [ and ] escaped, which is how a flattened cell or net name such as u_a.b[3] is found.
# A net that is a bit of a top-level port bus (d[3]) is found only with the brackets as written.
proc eco_plain {name} { return [string map {{\[} {[} {\]} {]}} $name] }
proc eco_net {name} {
    foreach n [list $name [eco_plain $name]] {
        set net [get_nets -quiet $n]
        if {[llength $net] == 1 && [get_full_name $net] eq [eco_plain $name]} { return $net }
    }
    return {}
}

# First pass over the operations (::eco_check 1): every name is looked up and nothing is changed. If a name
# does not resolve, the run stops here, before any edit, and the patch is refused instead of judged.
proc eco_unresolved {what} { puts "@@ECO UNRESOLVED $what"; incr ::eco_bad }

proc eco_resize {inst cell} {
    set c [get_cells -quiet $inst]
    if {$::eco_check} { if {[llength $c] != 1} { eco_unresolved "resize $inst: instance not found" }; return }
    if {[llength $c] != 1} { puts "@@ECO FAIL resize $inst: instance not found"; return }
    if {[catch {replace_cell $c $cell} r] || $r != 1} { puts "@@ECO FAIL resize $inst -> $cell: $r"; return }
    lappend ::eco_resized [sta::sta_to_db_inst $c]
    lappend ::eco_was [list [sta::sta_to_db_inst $c] [eco_plain $inst]]
    puts "@@ECO OK resize $inst -> $cell"
}

proc eco_xy {pin} {
    lassign [[sta::sta_to_db_pin $pin] getAvgXY] ok x y
    return [list [expr {$x / 1000.0}] [expr {$y / 1000.0}]]
}

# Split pins into groups of at most maxfan by recursive bisection along the longer side.
proc eco_split {pins maxfan} {
    if {[llength $pins] <= $maxfan} { return [list $pins] }
    set pts {}
    foreach p $pins { lassign [eco_xy $p] x y; lappend pts [list $x $y $p] }
    set xs [lsort -real [lmap q $pts {lindex $q 0}]]
    set ys [lsort -real [lmap q $pts {lindex $q 1}]]
    set axis [expr {([lindex $xs end] - [lindex $xs 0]) >= ([lindex $ys end] - [lindex $ys 0]) ? 0 : 1}]
    set pts [lsort -real -index $axis $pts]
    set half [expr {[llength $pts] / 2}]
    set a [lmap q [lrange $pts 0 [expr {$half - 1}]] {lindex $q 2}]
    set b [lmap q [lrange $pts $half end] {lindex $q 2}]
    return [concat [eco_split $a $maxfan] [eco_split $b $maxfan]]
}

proc eco_buffer_net {netname cell maxfan} {
    set made 0
    if {$::eco_check} { if {[llength [eco_net $netname]] != 1} { eco_unresolved "buffer_net [eco_plain $netname]: net not found" }; return }
    for {set level 0} {$level < 5} {incr level} {
        set net [eco_net $netname]
        if {[llength $net] != 1} { puts "@@ECO FAIL buffer_net $netname: net not found"; return }
        set loads [get_pins -of_objects $net -filter "direction==input"]
        if {[llength $loads] <= $maxfan} { break }
        foreach g [eco_split $loads $maxfan] {
            set sx 0.0; set sy 0.0
            foreach p $g { lassign [eco_xy $p] x y; set sx [expr {$sx + $x}]; set sy [expr {$sy + $y}] }
            set loc [list [expr {$sx / [llength $g]}] [expr {$sy / [llength $g]}]]
            incr ::eco_n
            if {[catch {insert_buffer -buffer_cell [get_lib_cells $cell] -net $net -load_pins $g -location $loc \
                    -buffer_name ${::eco_tag}_buf${::eco_n}_ -net_name ${::eco_tag}_net${::eco_n}_} r]} {
                puts "@@ECO FAIL buffer_net $netname: $r"; return
            }
            incr made
        }
    }
    if {$made == 0} { puts "@@ECO FAIL buffer_net $netname: fanout already <= $maxfan, nothing inserted"; return }
    puts "@@ECO OK buffer_net $netname: $made x $cell, max fanout $maxfan"
}

# Hold fix: a chain of delay cells in front of one flop data pin, placed at the pin.
# One buffer directly after the driver of a net, in front of everything the net feeds (cell inputs and an
# output port alike), for a net whose fanout is too low to split. pos 0..1 places it on the line from the
# driver (0) to the centre of what it feeds (1).
proc eco_repeater {netname cell pos} {
    set net [eco_net $netname]
    if {$::eco_check} { if {[llength $net] != 1} { eco_unresolved "repeater [eco_plain $netname]: net not found" }; return }
    if {[llength $net] != 1} { puts "@@ECO FAIL repeater $netname: net not found"; return }
    set dnet [sta::sta_to_db_net $net]
    set from {}; set to {}
    foreach it [$dnet getITerms] {
        lassign [$it getAvgXY] ok x y
        if {[$it isOutputSignal]} { lappend from [list $x $y] } elseif {[$it isInputSignal]} { lappend to [list $x $y] }
    }
    foreach bt [$dnet getBTerms] {
        lassign [$bt getFirstPinLocation] ok x y
        if {!$ok} { continue }
        if {[$bt getIoType] eq "INPUT"} { lappend from [list $x $y] } else { lappend to [list $x $y] }
    }
    if {[llength $from] != 1 || [llength $to] == 0} { puts "@@ECO FAIL repeater $netname: needs one placed driver and at least one load"; return }
    lassign [lindex $from 0] dx dy
    set sx 0.0; set sy 0.0
    foreach q $to { set sx [expr {$sx + [lindex $q 0]}]; set sy [expr {$sy + [lindex $q 1]}] }
    set cx [expr {$sx / [llength $to]}]; set cy [expr {$sy / [llength $to]}]
    set loc [list [expr {($dx + $pos * ($cx - $dx)) / 1000.0}] [expr {($dy + $pos * ($cy - $dy)) / 1000.0}]]
    incr ::eco_n
    if {[catch {insert_buffer -buffer_cell [get_lib_cells $cell] -net $net -location $loc \
            -buffer_name ${::eco_tag}_rep${::eco_n}_ -net_name ${::eco_tag}_rnet${::eco_n}_} r]} {
        puts "@@ECO FAIL repeater $netname: $r"; return
    }
    puts "@@ECO OK repeater $netname: 1 x $cell after the driver, position $pos"
}

proc eco_hold_delay {pinname cell count} {
    if {$::eco_check} { if {[llength [get_pins -quiet $pinname]] != 1} { eco_unresolved "hold_delay $pinname: pin not found" }; return }
    for {set i 0} {$i < $count} {incr i} {
        set pin [get_pins $pinname]
        if {[llength $pin] != 1} { puts "@@ECO FAIL hold_delay $pinname: pin not found"; return }
        set net [get_nets -of_objects $pin]
        incr ::eco_n
        if {[catch {insert_buffer -buffer_cell [get_lib_cells $cell] -net $net -load_pins $pin -location [eco_xy $pin] \
                -buffer_name ${::eco_tag}_hold${::eco_n}_ -net_name ${::eco_tag}_hnet${::eco_n}_} r]} {
            puts "@@ECO FAIL hold_delay $pinname: $r"; return
        }
    }
    puts "@@ECO OK hold_delay $pinname: $count x $cell"
}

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
