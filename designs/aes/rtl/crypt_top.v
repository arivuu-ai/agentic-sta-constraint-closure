// crypt_top: AES-128 encryption core (OpenCores aes_core, R. Usselmann) with a
// word-wide register interface, a result post-processing stage and an event
// interface to a second clock domain.
module crypt_rst_sync (input clk, input arst, output srst);
    reg [2:0] ff;
    always @(posedge clk or posedge arst)
        if (arst) ff <= 3'b111;
        else      ff <= {ff[1:0], 1'b0};
    assign srst = ff[2];
endmodule

// Post-processing of the cipher result into a short tag.
module crypt_post #(parameter MIX_MODE = 0, parameter W = 32) (
    input              clk,
    input              srst,
    input      [127:0] ct,
    output reg [W-1:0] tag
);
    reg [1:0]   ph;
    reg [W-1:0] opa, opb;
    always @(posedge clk)
        if (srst) ph <= 2'd0;
        else      ph <= ph + 2'd1;

    always @(posedge clk)
        if (ph == 2'd0) begin
            opa <= ct[W-1:0]    ^ ct[64+W-1:64];
            opb <= ct[32+W-1:32] ^ ct[96+W-1:96];
        end

    wire [W-1:0] prod = (opa * opb) * (opa + opb);
    wire [W-1:0] mix;
    generate
        if (MIX_MODE == 0) begin : g_plain
            assign mix = prod;
        end else begin : g_fold
            wire [7:0] rem = prod[W-1:W-16] % {1'b1, opb[6:0]};
            assign mix = prod ^ {{(W-8){1'b0}}, rem};
        end
    endgenerate

    always @(posedge clk)
        if (ph == 2'd2) tag <= mix;
endmodule

module crypt_top #(parameter MIX_MODE = 0, parameter W = 32) (
    input             clk,
    input             clk_aux,
    input             arst,
    input             wr_en,
    input      [3:0]  wr_sel,
    input      [31:0] din,
    input             start,
    input      [1:0]  rd_sel,
    output reg [31:0] dout,
    output            busy,
    input             aux_ack,
    output            aux_irq
);
    wire srst;
    crypt_rst_sync u_rst (.clk(clk), .arst(arst), .srst(srst));

    // Register interface.
    reg [127:0] key_r, text_r;
    reg [11:0]  sum;
    always @(posedge clk)
        if (wr_en) begin
            case (wr_sel)
                4'd0: key_r[31:0]    <= din;
                4'd1: key_r[63:32]   <= din;
                4'd2: key_r[95:64]   <= din;
                4'd3: key_r[127:96]  <= din;
                4'd4: text_r[31:0]   <= din;
                4'd5: text_r[63:32]  <= din;
                4'd6: text_r[95:64]  <= din;
                4'd7: text_r[127:96] <= din;
                default: ;
            endcase
        end
    always @(posedge clk)
        if (srst)                        sum <= 12'd0;
        else if (wr_en && wr_sel == 4'd8) sum <= sum + din[11:0];

    // Cipher core.
    reg          ld, busy_r;
    wire         done;
    wire [127:0] ct_w;
    reg  [127:0] ct;
    always @(posedge clk)
        if (srst) begin
            ld     <= 1'b0;
            busy_r <= 1'b0;
        end else begin
            ld <= start & ~busy_r & ~ld;
            if (ld)        busy_r <= 1'b1;
            else if (done) busy_r <= 1'b0;
        end
    assign busy = busy_r;
    aes_cipher_top u_aes (.clk(clk), .rst(~srst), .ld(ld), .done(done),
                          .key(key_r), .text_in(text_r), .text_out(ct_w));
    always @(posedge clk)
        if (done) ct <= ct_w;

    wire [W-1:0] tag;
    crypt_post #(.MIX_MODE(MIX_MODE), .W(W)) u_post (.clk(clk), .srst(srst), .ct(ct), .tag(tag));

    // Event to the clk_aux domain, acknowledge back.
    reg       ev_q;
    always @(posedge clk)
        if (srst)      ev_q <= 1'b0;
        else if (done) ev_q <= ~ev_q;

    reg [1:0] ev_sync;
    reg       ev_seen;
    always @(posedge clk_aux) begin
        ev_sync <= {ev_sync[0], ev_q};
        ev_seen <= ev_sync[1];
    end
    assign aux_irq = ev_sync[1] ^ ev_seen;

    reg       ack_q;
    always @(posedge clk_aux) ack_q <= aux_ack;
    reg [1:0] ack_sync;
    reg       acked;
    always @(posedge clk) begin
        ack_sync <= {ack_sync[0], ack_q};
        if (srst)             acked <= 1'b0;
        else if (ld)          acked <= 1'b0;
        else if (ack_sync[1]) acked <= 1'b1;
    end

    // Read-back.
    always @(posedge clk)
        case (rd_sel)
            2'd0: dout <= {{(32-W){1'b0}}, tag};
            2'd1: dout <= ct[31:0];
            2'd2: dout <= {30'd0, acked, busy_r};
            2'd3: dout <= {20'd0, sum};
        endcase
endmodule
