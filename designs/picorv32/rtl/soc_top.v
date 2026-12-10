// soc_top: PicoRV32 with a reset synchronizer, a calibration/trim block and a slow-clock handshake.
module reset_sync (
    input  clk,
    input  rst_n_async,
    output rst_n
);
    reg [1:0] ff;
    always @(posedge clk or negedge rst_n_async)
        if (!rst_n_async) ff <= 2'b00;
        else              ff <= {ff[0], 1'b1};
    assign rst_n = ff[1];
endmodule

module cfg_block #(
    parameter TRIM_MODE = 0
) (
    input             clk,
    input             rst_n,
    input      [15:0] cfg_a_in,
    input      [15:0] cfg_b_in,
    output reg [31:0] cal_result,
    output reg [31:0] trim_result
);
    reg [1:0] tick_cnt;
    wire      tick = (tick_cnt == 2'd3);
    always @(posedge clk or negedge rst_n)
        if (!rst_n) tick_cnt <= 2'd0;
        else        tick_cnt <= tick_cnt + 2'd1;

    // calibration checksum: two add-rotate rounds
    reg  [15:0] cal_a, cal_b;
    wire [31:0] cal_r1 = {cal_a, cal_b} + cal_result;
    wire [31:0] cal_r2 = {cal_r1[30:0], cal_r1[31]} + {cal_b, cal_a};
    always @(posedge clk or negedge rst_n)
        if (!rst_n) begin
            cal_a <= 16'd0; cal_b <= 16'd0; cal_result <= 32'd0;
        end else if (tick) begin
            cal_a <= cfg_a_in; cal_b <= cfg_b_in;
            cal_result <= cal_r2;
        end

    // trim value
    reg  [15:0] trim_a, trim_b;
    always @(posedge clk or negedge rst_n)
        if (!rst_n) begin
            trim_a <= 16'd0; trim_b <= 16'd0;
        end else begin
            trim_a <= cfg_a_in; trim_b <= cfg_b_in;
        end
    wire [31:0] trim_r1 = {trim_a, trim_b} + {trim_b, trim_a};
    wire [31:0] trim_r2 = {trim_r1[30:0], trim_r1[31]} + {trim_a, trim_b};
    wire [31:0] trim_fn = TRIM_MODE ? trim_r2 : {15'd0, {1'b0, trim_a} + {1'b0, trim_b}};
    always @(posedge clk or negedge rst_n)
        if (!rst_n)    trim_result <= 32'd0;
        else if (tick) trim_result <= trim_fn;
endmodule

module soc_top #(
    parameter TRIM_MODE = 0
) (
    input         clk,
    input         clk_slow,
    input         rst_n_async,
    output        trap,
    output        mem_valid,
    output        mem_instr,
    input         mem_ready,
    output [31:0] mem_addr,
    output [31:0] mem_wdata,
    output [3:0]  mem_wstrb,
    input  [31:0] mem_rdata,
    input  [15:0] cfg_a_in,
    input  [15:0] cfg_b_in,
    output [31:0] cal_result,
    output [31:0] trim_result,
    input         slow_req,
    output        slow_req_sync,
    output        trap_slow
);
    wire rst_n;
    reset_sync u_rst (.clk(clk), .rst_n_async(rst_n_async), .rst_n(rst_n));

    picorv32 u_cpu (
        .clk(clk), .resetn(rst_n), .trap(trap),
        .mem_valid(mem_valid), .mem_instr(mem_instr), .mem_ready(mem_ready),
        .mem_addr(mem_addr), .mem_wdata(mem_wdata), .mem_wstrb(mem_wstrb), .mem_rdata(mem_rdata),
        .pcpi_wr(1'b0), .pcpi_rd(32'd0), .pcpi_wait(1'b0), .pcpi_ready(1'b0),
        .irq(32'd0)
    );

    cfg_block #(.TRIM_MODE(TRIM_MODE)) u_cfg (
        .clk(clk), .rst_n(rst_n), .cfg_a_in(cfg_a_in), .cfg_b_in(cfg_b_in),
        .cal_result(cal_result), .trim_result(trim_result)
    );

    // clk_slow -> clk
    reg slow_req_q;
    always @(posedge clk_slow) slow_req_q <= slow_req;
    reg [1:0] cdc_s2f;
    always @(posedge clk) cdc_s2f <= {cdc_s2f[0], slow_req_q};
    assign slow_req_sync = cdc_s2f[1];

    // clk -> clk_slow
    reg trap_q;
    always @(posedge clk) trap_q <= trap;
    reg [1:0] cdc_f2s;
    always @(posedge clk_slow) cdc_f2s <= {cdc_f2s[0], trap_q};
    assign trap_slow = cdc_f2s[1];
endmodule
