# Signoff-style check of a placed, globally routed design: detailed route; the caller then extracts parasitics
# (OpenRCX, reextract.tcl) from the routed wires. Changes no cell: only wires are added.
# Inputs from the environment: PNR_DB PNR_SDC PNR_LIB PNR_OUT PNR_THREADS
set plat /OpenROAD-flow-scripts/flow/platforms/sky130hd
set out $::env(PNR_OUT)

read_lef $plat/lef/sky130_fd_sc_hd.tlef
read_lef $plat/lef/sky130_fd_sc_hd_merged.lef
read_liberty $::env(PNR_LIB)
read_db $::env(PNR_DB)
read_sdc $::env(PNR_SDC)
source $plat/setRC.tcl
set_propagated_clock [all_clocks]
set_thread_count $::env(PNR_THREADS)

set_global_routing_layer_adjustment met1-met5 0.2
set_routing_layers -clock met3-met5 -signal met1-met5
global_route -congestion_iterations 50
detailed_route -output_drc $out/route_drc.rpt -droute_end_iter 20 -verbose 0
puts "@@PNR route_drc_violations [detailed_route_num_drvs]"

# The layout database is written before extraction: OpenRCX re-orders the stored wires, and the detailed router misreads
# re-ordered wires when it reads them back (a routed ECO reads this database). Extraction is made by the caller from the
# written database in a fresh process (reextract.tcl), the same way a routed ECO and a later signoff extract it.
write_db $out/design.odb
write_verilog $out/netlist.v
puts "@@PNR area_after"
report_design_area
puts "@@PNR DONE"
