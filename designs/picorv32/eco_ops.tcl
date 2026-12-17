# The ECO operations (resize, buffer_net, repeater, hold_delay) as Tcl procedures, shared by eco.tcl (global-routed
# design) and eco_routed.tcl (detail-routed design). Sourced after the design is read; uses ::eco_tag, ::eco_n,
# ::eco_check, ::eco_bad, ::eco_resized, ::eco_was set by the caller.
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

# Routed ECO only (eco_routed.tcl): the wires of the net are removed and the net is routed again; no cell is changed.
proc eco_reroute {netname} {
    set net [eco_net $netname]
    if {$::eco_check} { if {[llength $net] != 1} { eco_unresolved "reroute [eco_plain $netname]: net not found" }; return }
    if {[llength $net] != 1} { puts "@@ECO FAIL reroute $netname: net not found"; return }
    lappend ::eco_reroute [sta::sta_to_db_net $net]
    puts "@@ECO OK reroute [eco_plain $netname]"
}
