# Constraints for crypt_top (units: ns, pF)
set CLK_PERIOD     22.3
set CLK_AUX_PERIOD 73.0

create_clock -name clk     -period $CLK_PERIOD     [get_ports clk]
create_clock -name clk_aux -period $CLK_AUX_PERIOD [get_ports clk_aux]
set_propagated_clock [all_clocks]
set_clock_uncertainty -setup 0.25 [get_clocks clk]
set_clock_uncertainty -hold  0.10 [get_clocks clk]
set_clock_uncertainty -setup 0.25 [get_clocks clk_aux]
set_clock_uncertainty -hold  0.10 [get_clocks clk_aux]

#@begin clock_groups
set_clock_groups -asynchronous -name clk_vs_aux -group [get_clocks clk] -group [get_clocks clk_aux]
#@end

#@begin input_delay
set_input_delay  [expr {0.30 * $CLK_PERIOD}] -clock clk [get_ports {wr_en wr_sel* din* start rd_sel*}]
#@end
set_output_delay [expr {0.30 * $CLK_PERIOD}] -clock clk [get_ports {dout* busy}]
set_input_delay  [expr {0.30 * $CLK_AUX_PERIOD}] -clock clk_aux [get_ports aux_ack]
set_output_delay [expr {0.30 * $CLK_AUX_PERIOD}] -clock clk_aux [get_ports aux_irq]
set_driving_cell -lib_cell sky130_fd_sc_hd__buf_2 -pin X [get_ports {wr_en wr_sel* din* start rd_sel* aux_ack}]
set_load 0.02 [all_outputs]

# Pad reset: blanket IO budget and pad edge.
set_input_delay [expr {1.10 * $CLK_PERIOD}] -clock clk [get_ports arst]
set_input_transition 3.0 [get_ports arst]
#@begin reset_false_path
set_false_path -from [get_ports arst]
#@end

#@begin post_multicycle
set_multicycle_path 2 -setup -from [get_cells {u_post.opa* u_post.opb*}] -to [get_cells tag*]
set_multicycle_path 1 -hold  -from [get_cells {u_post.opa* u_post.opb*}] -to [get_cells tag*]
#@end
#@slot post_multicycle_wrong
