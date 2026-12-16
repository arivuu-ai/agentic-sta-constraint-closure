# Constraints for chan_top (units: ns, pF)
set CLK_PERIOD    25.4
set CLK_IO_PERIOD 97.3

create_clock -name clk    -period $CLK_PERIOD    [get_ports clk]
create_clock -name clk_io -period $CLK_IO_PERIOD [get_ports clk_io]
set_propagated_clock [all_clocks]
set_clock_uncertainty -setup 0.25 [get_clocks clk]
set_clock_uncertainty -hold  0.10 [get_clocks clk]
set_clock_uncertainty -setup 0.25 [get_clocks clk_io]
set_clock_uncertainty -hold  0.10 [get_clocks clk_io]

#@begin clock_groups
set_clock_groups -asynchronous -name clk_vs_io -group [get_clocks clk] -group [get_clocks clk_io]
#@end

set_input_delay  [expr {0.30 * $CLK_PERIOD}] -clock clk [get_ports {smp_vld smp_in* cfg_we cfg_addr* cfg_data*}]
set_output_delay [expr {0.30 * $CLK_PERIOD}] -clock clk [get_ports {y_out* pwr_out* env_out* io_ready}]
set_input_delay  [expr {0.30 * $CLK_IO_PERIOD}] -clock clk_io [get_ports io_req]
set_output_delay [expr {0.30 * $CLK_IO_PERIOD}] -clock clk_io [get_ports io_irq]
set_driving_cell -lib_cell sky130_fd_sc_hd__buf_2 -pin X [get_ports {smp_vld smp_in* cfg_we cfg_addr* cfg_data* io_req}]
set_load 0.02 [all_outputs]

# Pad reset: blanket IO budget and pad edge.
set_input_delay [expr {1.10 * $CLK_PERIOD}] -clock clk [get_ports por_n]
set_input_transition 3.0 [get_ports por_n]
#@begin reset_false_path
set_false_path -from [get_ports por_n]
#@end

#@begin stat_multicycle
set_multicycle_path 3 -setup -from [get_cells {u_stat.pwr_a* u_stat.pwr_b* pwr_q*}] -to [get_cells pwr_q*]
set_multicycle_path 2 -hold  -from [get_cells {u_stat.pwr_a* u_stat.pwr_b* pwr_q*}] -to [get_cells pwr_q*]
#@end
#@slot stat_multicycle_wrong
