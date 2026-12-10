# Constraints for soc_top (units: ns, pF)
set CLK_PERIOD      24.2
set CLK_SLOW_PERIOD 91.9

create_clock -name clk      -period $CLK_PERIOD      [get_ports clk]
create_clock -name clk_slow -period $CLK_SLOW_PERIOD [get_ports clk_slow]
set_propagated_clock [all_clocks]
#@begin uncertainty
set_clock_uncertainty -setup 0.25 [get_clocks clk]
#@end
set_clock_uncertainty -hold  0.10 [get_clocks clk]
set_clock_uncertainty -setup 0.25 [get_clocks clk_slow]
set_clock_uncertainty -hold  0.10 [get_clocks clk_slow]

#@begin clock_groups
# clk and clk_slow come from unrelated sources; crossings use two-flop synchronizers.
set_clock_groups -asynchronous -name clk_vs_slow -group [get_clocks clk] -group [get_clocks clk_slow]
#@end

set_input_delay  [expr {0.30 * $CLK_PERIOD}] -clock clk [get_ports {mem_ready mem_rdata* cfg_a_in* cfg_b_in*}]
set_output_delay [expr {0.30 * $CLK_PERIOD}] -clock clk [get_ports {trap mem_valid mem_instr mem_addr* mem_wdata* mem_wstrb* cal_result* trim_result* slow_req_sync}]
set_input_delay  [expr {0.30 * $CLK_SLOW_PERIOD}] -clock clk_slow [get_ports slow_req]
set_output_delay [expr {0.30 * $CLK_SLOW_PERIOD}] -clock clk_slow [get_ports trap_slow]
set_driving_cell -lib_cell sky130_fd_sc_hd__buf_2 -pin X [get_ports {mem_ready mem_rdata* cfg_a_in* cfg_b_in* slow_req}]
set_load 0.02 [all_outputs]

# Pad reset: blanket IO budget (110% of a cycle) and slow pad edge.
set_input_delay [expr {1.10 * $CLK_PERIOD}] -clock clk [get_ports rst_n_async]
set_input_transition 3.0 [get_ports rst_n_async]
#@begin reset_false_path
# rst_n_async is asynchronous to clk; u_rst makes deassertion synchronous.
set_false_path -from [get_ports rst_n_async]
#@end

#@begin cal_multicycle
# u_cfg calibration checksum: launch and capture are both gated by tick (every 4th cycle).
set_multicycle_path 4 -setup -from [get_cells {u_cfg.cal_a* u_cfg.cal_b* u_cfg.cal_result*}] -to [get_cells u_cfg.cal_result*]
set_multicycle_path 3 -hold  -from [get_cells {u_cfg.cal_a* u_cfg.cal_b* u_cfg.cal_result*}] -to [get_cells u_cfg.cal_result*]
#@end
#@slot trim_multicycle
