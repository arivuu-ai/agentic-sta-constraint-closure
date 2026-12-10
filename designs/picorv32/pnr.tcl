# Physical build of soc_top in OpenROAD: floorplan, placement, clock tree, global route.
# Deliberately runs NO repair_design / repair_timing: high-fanout nets stay unbuffered
# and timing stays as synthesized, so the triage loop has real work to find.
# Inputs come from the environment (set by src/sta_loop/phys.py):
#   PNR_NETLIST PNR_SDC PNR_LIB PNR_OUT (directory) PNR_UTIL
set plat /OpenROAD-flow-scripts/flow/platforms/sky130hd
set out $::env(PNR_OUT)

read_lef $plat/lef/sky130_fd_sc_hd.tlef
read_lef $plat/lef/sky130_fd_sc_hd_merged.lef
read_liberty $::env(PNR_LIB)
read_verilog $::env(PNR_NETLIST)
link_design $::env(PNR_TOP)
read_sdc $::env(PNR_SDC)

initialize_floorplan -utilization $::env(PNR_UTIL) -aspect_ratio 1.0 -core_space 5 -site unithd
source $plat/make_tracks.tcl
place_pins -hor_layers met3 -ver_layers met2
tapcell -distance 13 -tapcell_master sky130_fd_sc_hd__tapvpwrvgnd_1
source $plat/setRC.tcl

global_placement -density 0.60
detailed_placement

clock_tree_synthesis -buf_list {sky130_fd_sc_hd__clkbuf_4 sky130_fd_sc_hd__clkbuf_8} \
    -root_buf sky130_fd_sc_hd__clkbuf_16 -sink_clustering_enable
set_propagated_clock [all_clocks]
detailed_placement
check_placement

set_global_routing_layer_adjustment met1-met5 0.2
set_routing_layers -clock met3-met5 -signal met1-met5
global_route -congestion_iterations 50
estimate_parasitics -global_routing -spef_file $out/parasitics.spef

write_verilog $out/netlist.v
write_db $out/design.odb
puts "@@PNR design_area"
report_design_area
puts "@@PNR DONE"
