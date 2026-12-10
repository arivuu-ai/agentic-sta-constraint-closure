# Apply an ECO (cell resizes, buffer trees on high-fanout nets) to a placed design,
# legalize, re-route globally and re-estimate parasitics. No optimisation commands are run:
# only the operations listed in ECO_OPS.
# Inputs from the environment: PNR_DB PNR_SDC PNR_LIB PNR_OUT ECO_OPS ECO_TAG ECO_HOLD (all | none)
set plat /OpenROAD-flow-scripts/flow/platforms/sky130hd
set out $::env(PNR_OUT)
set ::eco_tag $::env(ECO_TAG)
set ::eco_n 0
set ::eco_resized {}

read_lef $plat/lef/sky130_fd_sc_hd.tlef
read_lef $plat/lef/sky130_fd_sc_hd_merged.lef
read_liberty $::env(PNR_LIB)
read_db $::env(PNR_DB)
read_sdc $::env(PNR_SDC)
source $plat/setRC.tcl
set_propagated_clock [all_clocks]

proc eco_resize {inst cell} {
    set c [get_cells $inst]
    if {[llength $c] != 1} { puts "@@ECO FAIL resize $inst: instance not found"; return }
    if {[catch {replace_cell $c $cell} r] || $r != 1} { puts "@@ECO FAIL resize $inst -> $cell: $r"; return }
    lappend ::eco_resized [sta::sta_to_db_inst $c]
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
    for {set level 0} {$level < 5} {incr level} {
        set net [get_nets $netname]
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
proc eco_hold_delay {pinname cell count} {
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
estimate_parasitics -global_routing -spef_file $out/parasitics.spef
write_verilog $out/netlist.v
write_db $out/design.odb
puts "@@PNR area_after"
report_design_area
puts "@@PNR DONE"
