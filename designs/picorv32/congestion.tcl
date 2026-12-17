# Routability of a placed design: a full global route with the settings of signoff.tcl (no wire is written), then the
# per-gcell routing usage map. Changes nothing; the caller reads the map (src/sta_loop/routability.py).
# Inputs from the environment: PNR_DB PNR_SDC PNR_LIB PNR_OUT
set plat /OpenROAD-flow-scripts/flow/platforms/sky130hd
read_lef $plat/lef/sky130_fd_sc_hd.tlef
read_lef $plat/lef/sky130_fd_sc_hd_merged.lef
read_liberty $::env(PNR_LIB)
read_db $::env(PNR_DB)
read_sdc $::env(PNR_SDC)
source $plat/setRC.tcl
set_global_routing_layer_adjustment met1-met5 0.2
set_routing_layers -clock met3-met5 -signal met1-met5
global_route -congestion_iterations 50 -verbose
gui::dump_heatmap Routing $::env(PNR_OUT)/routing_usage.csv
gui::dump_heatmap Placement $::env(PNR_OUT)/placement_density.csv
puts "@@PNR DONE"
