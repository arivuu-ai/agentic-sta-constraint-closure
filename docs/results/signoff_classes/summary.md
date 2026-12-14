# Setup endpoints failing after extraction: OpenROAD repair vs the loop, by class

Built by `bench/signoff_classes.py`; classes are defined in its docstring. Per-endpoint detail and run ids: `<workspace>.json` beside this file.

| scenario | tool repair | loop | (i) own constraint finding | of which proposals | (ii) open real violation | (iii) unexplained | (iii) passed in estimate | (iii) worst slack ns | loop > tool |
|---|---|---|---|---|---|---|---|---|---|
| s00 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |  |  |
| s01 | 1 | 1 | 1 | 0 | 0 | 0 | 0 |  |  |
| s02 | 21 | 24 | 19 | 19 | 5 | 0 | 0 |  | yes |
| s03 | 8 | 8 | 2 | 2 | 6 | 0 | 0 |  |  |
| s04 | 7 | 5 | 1 | 0 | 4 | 0 | 0 |  |  |
| s05 | 5 | 7 | 0 | 0 | 7 | 0 | 0 |  | yes |
| s06 | 19 | 24 | 24 | 22 | 0 | 0 | 0 |  | yes |
| s07 | 3 | 4 | 4 | 2 | 0 | 0 | 0 |  | yes |
| s08 | 8 | 9 | 4 | 0 | 5 | 0 | 0 |  | yes |
| s09 | 18 | 21 | 21 | 20 | 0 | 0 | 0 |  | yes |
| t00 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |  |  |
| t01 | 19 | 22 | 22 | 22 | 0 | 0 | 0 |  | yes |
| t02 | 20 | 24 | 19 | 19 | 5 | 0 | 0 |  | yes |
| t03 | 2 | 2 | 2 | 0 | 0 | 0 | 0 |  |  |
| t04 | 8 | 10 | 3 | 2 | 7 | 0 | 0 |  | yes |
| t05 | 6 | 5 | 0 | 0 | 5 | 0 | 0 |  |  |
| t06 | 7 | 7 | 2 | 2 | 5 | 0 | 0 |  |  |
| t07 | 2 | 2 | 2 | 2 | 0 | 0 | 0 |  |  |
| t08 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |  |  |
| t09 | 2 | 2 | 2 | 0 | 0 | 0 | 0 |  |  |
| a00 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |  |  |
| a01 | 2 | 2 | 2 | 0 | 0 | 0 | 0 |  |  |
| a02 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |  |  |
| a03 | 3 | 3 | 3 | 3 | 0 | 0 | 0 |  |  |
| a04 | 2 | 2 | 2 | 0 | 0 | 0 | 0 |  |  |
| a05 | 8 | 8 | 0 | 0 | 8 | 0 | 0 |  |  |
| a06 | 19 | 99 | 99 | 11 | 0 | 0 | 0 |  | yes |
| a07 | 3 | 3 | 3 | 3 | 0 | 0 | 0 |  |  |
| a08 | 16 | 17 | 9 | 0 | 8 | 0 | 0 |  | yes |
| **all** | **209** | **311** | **246** | **129** | **65** | **0** | **0** | | **11** |
