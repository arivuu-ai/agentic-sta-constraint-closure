// chan_top: one receive channel. An 8-tap FIR filter on the sample stream,
// a statistics block on the filter output, a coefficient/config register
// interface and an event interface to a second clock domain.
module chan_rst (input clk, input por_n, output rst_n);
    reg [1:0] q;
    always @(posedge clk or negedge por_n)
        if (!por_n) q <= 2'b00;
        else        q <= {q[0], 1'b1};
    assign rst_n = q[1];
endmodule

module chan_rca #(parameter W = 8) (input [W-1:0] a, input [W-1:0] b, output [W-1:0] s);
    wire [W:0] c;
    assign c[0] = 1'b0;
    genvar k;
    generate
        for (k = 0; k < W; k = k + 1) begin : g_bit
            assign s[k]   = a[k] ^ b[k] ^ c[k];
            assign c[k+1] = (a[k] & b[k]) | (a[k] & c[k]) | (b[k] & c[k]);
        end
    endgenerate
endmodule

// 8-tap FIR: signed 12-bit samples, signed 10-bit coefficients.
module chan_fir (
    input                    clk,
    input                    smp_vld,
    input  signed [11:0]     smp_in,
    input         [79:0]     coef_flat,
    output reg signed [24:0] acc_q
);
    reg signed [11:0] x [0:7];
    integer i;
    always @(posedge clk)
        if (smp_vld) begin
            x[0] <= smp_in;
            for (i = 1; i < 8; i = i + 1) x[i] <= x[i-1];
        end

    wire signed [9:0]  c [0:7];
    wire signed [21:0] p [0:7];
    genvar g;
    generate
        for (g = 0; g < 8; g = g + 1) begin : g_tap
            assign c[g] = coef_flat[10*g +: 10];
            assign p[g] = x[g] * c[g];
        end
    endgenerate
    // Adder tree, ripple-carry.
    wire [24:0] e [0:7];
    wire [24:0] s01, s23, s45, s67, s03, s47, sum;
    generate
        for (g = 0; g < 8; g = g + 1) begin : g_ext
            assign e[g] = {{3{p[g][21]}}, p[g]};
        end
    endgenerate
    chan_rca #(25) u_a01 (.a(e[0]), .b(e[1]), .s(s01));
    chan_rca #(25) u_a23 (.a(e[2]), .b(e[3]), .s(s23));
    chan_rca #(25) u_a45 (.a(e[4]), .b(e[5]), .s(s45));
    chan_rca #(25) u_a67 (.a(e[6]), .b(e[7]), .s(s67));
    chan_rca #(25) u_a03 (.a(s01), .b(s23), .s(s03));
    chan_rca #(25) u_a47 (.a(s45), .b(s67), .s(s47));
    chan_rca #(25) u_all (.a(s03), .b(s47), .s(sum));
    always @(posedge clk) acc_q <= sum;
endmodule

// Statistics on the filter output.
module chan_stat #(parameter ENV_MODE = 0) (
    input                clk,
    input                rst_n,
    input  signed [24:0] acc,
    output reg    [31:0] pwr_q,
    output reg    [31:0] env_q
);
    reg [1:0] ph;
    wire      upd = (ph == 2'd2);
    always @(posedge clk or negedge rst_n)
        if (!rst_n)   ph <= 2'd0;
        else if (upd) ph <= 2'd0;
        else          ph <= ph + 2'd1;

    // block statistic
    reg  [15:0] pwr_a, pwr_b;
    wire [31:0] pwr_m = pwr_a * pwr_b;
    wire [31:0] pwr_n = pwr_q + pwr_m[31:16] % {1'b1, pwr_a[6:0]};
    always @(posedge clk or negedge rst_n)
        if (!rst_n) begin
            pwr_a <= 16'd0; pwr_b <= 16'd0; pwr_q <= 32'd0;
        end else if (upd) begin
            pwr_a <= acc[24:9]; pwr_b <= acc[15:0];
            pwr_q <= pwr_n;
        end

    // envelope
    reg  [15:0] env_a, env_b;
    always @(posedge clk or negedge rst_n)
        if (!rst_n) begin
            env_a <= 16'd0; env_b <= 16'd0;
        end else begin
            env_a <= acc[24:9]; env_b <= acc[15:0];
        end
    wire [31:0] env_m = env_a * env_b;
    wire [31:0] env_n = ENV_MODE ? env_q + env_m[31:16] % {1'b1, env_a[6:0]}
                                 : {15'd0, {1'b0, env_a} + {1'b0, env_b}};
    always @(posedge clk or negedge rst_n)
        if (!rst_n)   env_q <= 32'd0;
        else if (upd) env_q <= env_n;
endmodule

module chan_top #(parameter ENV_MODE = 0) (
    input         clk,
    input         clk_io,
    input         por_n,
    input         smp_vld,
    input  [11:0] smp_in,
    input         cfg_we,
    input  [2:0]  cfg_addr,
    input  [9:0]  cfg_data,
    output [15:0] y_out,
    output [15:0] pwr_out,
    output [15:0] env_out,
    output        io_ready,
    input         io_req,
    output        io_irq
);
    wire rst_n;
    chan_rst u_rst (.clk(clk), .por_n(por_n), .rst_n(rst_n));

    // Coefficient registers.
    reg [79:0] coef;
    always @(posedge clk)
        if (cfg_we) coef[10*cfg_addr +: 10] <= cfg_data;

    wire signed [24:0] acc;
    chan_fir u_fir (.clk(clk), .smp_vld(smp_vld), .smp_in(smp_in), .coef_flat(coef), .acc_q(acc));

    // Output word: filter result rounded and saturated to 16 bits.
    wire signed [16:0] rnd = acc[24:8] + {16'd0, acc[7]};
    wire               ovf = (rnd[16] != rnd[15]);
    assign y_out = ovf ? {rnd[16], {15{~rnd[16]}}} : rnd[15:0];

    wire [31:0] pwr_q, env_q;
    chan_stat #(.ENV_MODE(ENV_MODE)) u_stat (.clk(clk), .rst_n(rst_n), .acc(acc), .pwr_q(pwr_q), .env_q(env_q));
    assign pwr_out = pwr_q[31:16];
    assign env_out = env_q[15:0];

    // Event to the clk_io domain: toggles on every new sample.
    reg ev_t;
    always @(posedge clk or negedge rst_n)
        if (!rst_n)       ev_t <= 1'b0;
        else if (smp_vld) ev_t <= ~ev_t;
    reg [1:0] ev_s;
    reg       ev_d;
    always @(posedge clk_io) begin
        ev_s <= {ev_s[0], ev_t};
        ev_d <= ev_s[1];
    end
    assign io_irq = ev_s[1] ^ ev_d;

    // Request from the clk_io domain.
    reg req_q;
    always @(posedge clk_io) req_q <= io_req;
    reg [1:0] req_s;
    always @(posedge clk) req_s <= {req_s[0], req_q};
    assign io_ready = req_s[1];
endmodule
