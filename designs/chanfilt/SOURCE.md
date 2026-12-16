# chanfilt: source and license

`rtl/chan_top.v` was written for this repository and is released under the repository's MIT license (`LICENSE`).
No third-party code. Top module `chan_top`, one parameter `ENV_MODE` (0 or 1).

Synthesis: `synth.ys.in` (Yosys, Sky130 HD). Place and route, repair, ECO and signoff use the shared scripts in
`designs/picorv32/` with `PNR_TOP=chan_top`, as the AES design does.
