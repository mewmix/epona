# Official worker results

Each cell gives median paired warm speedup and a 95% bootstrap interval. See the CSV for first value, worker process wall and RSS. Only task zero of a multi-task definition was run. Missing worker results are listed separately.

## c12

| Definition | pre | jit | pypy |
|---|---:|---:|---:|
| deltablue | 1.001× [0.731, 1.136] | 1.011× [0.983, 1.049] | 0.395× [0.349, 0.418] |
| django_template | 1.528× [1.435, 1.577] | 1.391× [1.064, 1.423] | 2.797× [2.087, 4.793] |
| json_loads | 0.971× [0.657, 1.012] | 1.009× [1.002, 1.024] | 2.233× [1.283, 2.315] |
| meteor_contest | 0.981× [0.823, 1.098] | 0.975× [0.797, 1.041] | 1.750× [1.624, 1.975] |
| richards | 0.963× [0.917, 1.007] | 0.995× [0.934, 1.084] | 26.059× [23.855, 29.690] |
| Count | 5 | 5 | 5 |
| Geometric mean | 1.070 | 1.066 | 2.572 |
| Median | 0.981 | 1.009 | 2.233 |
| Worst | 0.963× richards | 0.975× meteor_contest | 0.395× deltablue |

## c14

| Definition | pre | jit | cinder |
|---|---:|---:|---:|
| deltablue | 1.078× [1.022, 1.107] | 0.974× [0.948, 0.984] | 0.291× [0.196, 0.486] |
| django_template | 1.636× [1.528, 1.767] | 1.470× [1.430, 1.711] | 1.100× [0.819, 1.415] |
| json_loads | 0.996× [0.985, 1.020] | 1.013× [0.984, 1.107] | 0.876× [0.063, 0.898] |
| meteor_contest | 1.013× [0.991, 1.142] | 0.993× [0.788, 1.091] | 1.079× [1.061, 1.159] |
| richards | 0.992× [0.767, 1.192] | 1.054× [0.989, 1.205] | 2.381× [1.957, 2.890] |
| Count | 5 | 5 | 5 |
| Geometric mean | 1.120 | 1.087 | 0.936 |
| Median | 1.013 | 1.013 | 1.079 |
| Worst | 0.992× richards | 0.974× deltablue | 0.291× deltablue |
