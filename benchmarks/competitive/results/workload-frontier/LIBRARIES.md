# Library transactions

Stock is median wall time in µs per warm transaction. Other columns show median paired stock/runtime ratios with 95% bootstrap intervals. Higher is faster. A dash indicates a missing comparison. PyPy uses Python 3.12, CinderX uses 3.14.

Coverage is the median count of Tier 1 / 2 / 3 hits in the precompiled case window including setup and first call. The last column gives the largest stock self CPU entry under profiling, including built-ins. See coverage.json and boundaries.json for separate timed diagnostics.

## Ethereum on CPython 3.12.14

| Application | Stock µs | Epona pre | Epona Zig | CinderX | PyPy | Native hits | Top CPU entry |
|---|---:|---:|---:|---:|---:|---:|---|
| chain-coincurve | 251.47 | 0.987× [0.980, 1.113] | 0.965× [0.626, 1.052] | — | — | 0/0/0 | `apply_to_return_value.<locals>.outer.<locals>.inner` 13.7% |
| chain-evm | 4290.54 | 1.049× [0.965, 1.153] | 0.916× [0.805, 0.984] | — | — | 343/0/4 | `<built-in method builtins.isinstance>` 5.2% |
| chain-malformed | 16.37 | 0.705× [0.478, 0.904] | 0.803× [0.525, 0.907] | — | — | 0/0/0 | `<built-in method builtins.len>` 41.0% |
| chain-nested | 439.93 | 0.933× [0.909, 0.966] | 0.911× [0.887, 0.944] | — | — | 0/0/0 | `NumberEncoder.validate_value` 8.8% |
| chain-openssl | 3.62 | 0.998× [0.988, 1.057] | 0.963× [0.763, 1.060] | — | — | 0/0/0 | `setup.<locals>.sha` 34.7% |
| chain-python | 13271.47 | 0.996× [0.967, 1.009] | 0.971× [0.786, 0.991] | — | — | 0/0/0 | `jacobian_double` 43.2% |
| chain-rlp | 24.19 | 1.216× [1.136, 1.383] | 1.133× [0.836, 1.349] | — | — | 129/0/0 | `<built-in method builtins.isinstance>` 8.1% |
| chain-rpc | 962.80 | 1.127× [1.099, 1.208] | 1.024× [0.708, 1.089] | — | — | 640/0/0 | `Signature._bind` 16.6% |
| chain-signed | 496.15 | 1.209× [1.065, 1.284] | 1.084× [0.910, 1.157] | — | — | 392/0/0 | `<built-in method builtins.isinstance>` 6.1% |
| chain-typed | 331.55 | 1.272× [1.233, 1.346] | 1.337× [1.275, 1.366] | — | — | 539/0/0 | `<built-in method builtins.isinstance>` 5.7% |
| ethereum-ape-calldata | 40.75 | 16.708× [15.323, 17.706] | 16.496× [15.189, 16.692] | — | — | 260/0/0 | `<built-in method builtins.isinstance>` 5.5% |
| ethereum-checksum | 15.25 | 26.913× [25.815, 28.496] | 27.685× [26.621, 29.012] | — | — | 130/0/0 | `to_checksum_address.<locals>.<genexpr>` 17.5% |
| ethereum-eth-abi | 25.68 | 16.423× [14.266, 17.324] | 15.907× [15.762, 16.403] | — | — | 260/0/0 | `SingleDecoder.decode` 6.8% |
| ethereum-keccak | 15.95 | 1.474× [1.439, 1.683] | 1.481× [1.447, 1.497] | — | — | 130/0/0 | `Keccak_Hash.update` 25.9% |
| ethereum-rlp | 13.45 | 18.205× [18.010, 23.267] | 17.763× [15.903, 23.529] | — | — | 261/0/0 | `<built-in method builtins.isinstance>` 11.1% |
| ethereum-sign-recover | 266.24 | 1.206× [1.151, 1.397] | 1.120× [1.052, 1.274] | — | — | 522/0/0 | `<built-in method builtins.isinstance>` 6.1% |
| ethereum-web3-codec | 26.69 | 17.021× [13.902, 18.800] | 10.236× [9.104, 11.210] | — | — | 260/0/0 | `SingleDecoder.decode` 6.5% |

## CPython 3.12.14

| Application | Stock µs | Epona pre | Epona Zig | CinderX | PyPy | Native hits | Top CPU entry |
|---|---:|---:|---:|---:|---:|---:|---|
| app-aiohttp | 671.59 | 0.898× [0.824, 0.923] | 0.922× [0.857, 1.040] | — | 0.087× [0.075, 0.092] | 0/0/0 | `BaseEventLoop._run_once` 5.3% |
| app-boto3 | 52.38 | 0.708× [0.666, 0.738] | 0.652× [0.636, 0.674] | — | 0.082× [0.076, 0.084] | 0/0/0 | `<built-in method builtins.isinstance>` 2.8% |
| app-bs4 | 2895.84 | 1.001× [0.918, 1.177] | 1.014× [0.971, 1.057] | — | 0.182× [0.179, 0.234] | 0/0/0 | `HTMLParser.goahead` 6.4% |
| app-click | 58.29 | 1.024× [0.946, 1.301] | 1.016× [0.989, 1.245] | — | 0.136× [0.131, 0.175] | 0/0/0 | `update_wrapper` 5.2% |
| app-cyaml | 2639.74 | 1.019× [0.988, 1.033] | 1.019× [0.943, 1.046] | — | — | 0/0/0 | `BaseResolver.resolve` 11.0% |
| app-django | 815.30 | 1.150× [0.944, 1.309] | 1.002× [0.916, 1.167] | — | 0.188× [0.147, 0.224] | 1472/0/0 | `Model.__init__` 7.3% |
| app-fastapi | 3540.38 | 0.942× [0.929, 0.993] | 0.928× [0.871, 0.955] | — | 0.161× [0.131, 0.173] | 0/0/0 | `jsonable_encoder` 16.4% |
| app-flask | 200.36 | 0.975× [0.852, 1.023] | 0.850× [0.640, 0.885] | — | 0.288× [0.278, 0.308] | 0/0/0 | `JSONEncoder.iterencode` 4.7% |
| app-httpx | 12331.67 | 1.023× [0.968, 1.053] | 0.986× [0.896, 1.073] | — | 0.486× [0.460, 0.499] | 0/0/0 | `<method 'load_verify_locations' of '_ssl._SSLContext' objects>` 37.3% |
| app-jinja2 | 679.74 | 1.015× [0.963, 1.050] | 0.956× [0.721, 1.035] | — | 0.249× [0.207, 0.254] | 0/0/0 | `Node.iter_child_nodes` 9.2% |
| app-jmespath | 114.74 | 0.986× [0.953, 1.072] | 0.940× [0.919, 0.971] | — | 0.096× [0.091, 0.138] | 0/0/0 | `Visitor.visit` 27.9% |
| app-jsonschema | 1507.75 | 0.953× [0.920, 1.003] | 0.941× [0.921, 0.984] | — | 0.108× [0.100, 0.137] | 0/0/0 | `create.<locals>.Validator.descend` 13.2% |
| app-marshmallow | 742.92 | 0.984× [0.939, 1.075] | 0.956× [0.912, 1.028] | — | 0.363× [0.361, 0.367] | 0/0/0 | `Schema._deserialize` 11.9% |
| app-networkx | 6367.52 | 0.981× [0.939, 1.031] | 0.952× [0.937, 0.976] | — | 0.331× [0.287, 0.352] | 0/0/0 | `Set.__and__.<locals>.<genexpr>` 11.0% |
| app-numpy | 78.36 | 1.002× [0.972, 1.063] | 0.987× [0.933, 1.067] | — | — | 0/0/0 | `<method 'reduce' of 'numpy.ufunc' objects>` 32.7% |
| app-openpyxl | 7960.54 | 0.941× [0.845, 1.193] | 1.005× [0.946, 1.140] | — | 0.127× [0.084, 0.149] | 0/0/0 | `Serialisable.from_tree` 5.6% |
| app-orjson | 16.95 | 1.013× [0.996, 1.232] | 1.020× [1.000, 1.251] | — | — | 0/0/0 | `<orjson.loads>` 62.6% |
| app-packaging | 792.92 | 0.995× [0.950, 1.021] | 0.977× [0.910, 1.010] | — | 0.094× [0.087, 0.109] | 0/0/0 | `<method 'match' of 're.Pattern' objects>` 5.8% |
| app-pandas | 1291.78 | 1.008× [0.957, 1.056] | 0.964× [0.884, 1.001] | — | — | 0/0/0 | `setup.<locals>.process.<locals>.<genexpr>` 8.5% |
| app-polars | 143.25 | 0.986× [0.820, 1.024] | 0.899× [0.851, 0.972] | — | — | 0/0/0 | `<method 'collect' of 'builtins.PyLazyFrame' objects>` 27.8% |
| app-pydantic | 239.52 | 0.936× [0.911, 0.986] | 0.963× [0.928, 1.013] | — | 0.151× [0.145, 0.155] | 0/0/0 | `_DefinitionsRemapping.remap_json_schema` 7.3% |
| app-pygments | 3254.44 | 0.974× [0.771, 1.004] | 0.962× [0.888, 0.982] | — | 0.193× [0.190, 0.204] | 0/0/0 | `<method 'match' of 're.Pattern' objects>` 41.6% |
| app-pytest | 49779.16 | 0.906× [0.715, 1.023] | 0.928× [0.845, 0.993] | — | 0.087× [0.083, 0.097] | 0/0/0 | `<built-in method gc.collect>` 9.8% |
| app-requests | 602.09 | 0.989× [0.955, 1.083] | 0.912× [0.890, 1.142] | — | 0.297× [0.290, 0.341] | 0/0/0 | `<built-in method builtins.isinstance>` 3.1% |
| app-rich | 9271.77 | 0.992× [0.683, 1.990] | 0.940× [0.801, 1.772] | — | 0.169× [0.156, 0.315] | 0/0/0 | `<method 'match' of 're.Pattern' objects>` 11.0% |
| app-scipy | 86.08 | 0.939× [0.797, 1.011] | 0.947× [0.895, 0.991] | — | — | 0/0/0 | `Brent.optimize` 11.5% |
| app-sklearn | 2406.42 | 0.964× [0.871, 1.059] | 0.954× [0.922, 1.008] | — | — | 0/0/0 | `<built-in method builtins.isinstance>` 4.6% |
| app-sqlalchemy | 709.55 | 0.459× [0.416, 0.466] | 0.463× [0.400, 0.477] | — | 0.161× [0.143, 0.170] | 0/0/0 | `_instance_processor.<locals>._instance` 12.1% |
| app-starlette | 1358.97 | 0.970× [0.939, 1.126] | 0.927× [0.867, 1.074] | — | 0.203× [0.180, 0.228] | 0/0/0 | `Client._send_single_request` 2.8% |
| app-sympy | 2590.51 | 0.902× [0.826, 0.927] | 0.754× [0.686, 0.758] | — | 0.103× [0.092, 0.109] | 0/0/0 | `<built-in method builtins.isinstance>` 6.8% |
| app-yaml | 15779.13 | 1.000× [0.912, 1.123] | 1.065× [0.945, 1.167] | — | 0.225× [0.197, 0.297] | 0/0/0 | `Scanner.need_more_tokens` 6.5% |

## CPython 3.14.10

| Application | Stock µs | Epona pre | Epona Zig | CinderX | PyPy | Native hits | Top CPU entry |
|---|---:|---:|---:|---:|---:|---:|---|
| app-aiohttp | 672.74 | 0.955× [0.852, 0.979] | 0.942× [0.804, 1.020] | 0.363× [0.313, 0.404] | — | 0/0/0 | `BaseEventLoop._run_once` 5.3% |
| app-boto3 | 71.99 | 0.791× [0.703, 1.022] | 0.732× [0.622, 0.871] | 0.738× [0.651, 0.959] | — | 0/0/0 | `<built-in method builtins.isinstance>` 2.8% |
| app-bs4 | 2672.38 | 1.065× [1.003, 1.467] | 1.046× [1.003, 1.477] | 0.266× [0.237, 0.332] | — | 0/0/0 | `HTMLParser.goahead` 6.4% |
| app-click | 59.67 | 0.939× [0.885, 0.957] | 0.964× [0.897, 1.008] | 0.355× [0.340, 0.472] | — | 0/0/0 | `update_wrapper` 5.2% |
| app-cyaml | 2193.32 | 0.968× [0.951, 1.012] | 0.995× [0.982, 1.014] | 0.468× [0.333, 0.488] | — | 0/0/0 | `BaseResolver.resolve` 11.0% |
| app-django | 717.30 | 0.950× [0.943, 0.991] | 0.919× [0.878, 0.957] | 0.245× [0.239, 0.262] | — | 1472/0/0 | `Model.__init__` 7.3% |
| app-fastapi | 3683.42 | 0.973× [0.822, 1.025] | 0.960× [0.930, 1.024] | 0.203× [0.167, 0.218] | — | 0/0/0 | `jsonable_encoder` 16.4% |
| app-flask | 231.83 | 0.952× [0.934, 1.336] | 0.913× [0.813, 1.202] | 0.789× [0.740, 0.887] | — | 0/0/0 | `JSONEncoder.iterencode` 4.7% |
| app-httpx | 10477.68 | 0.948× [0.887, 1.016] | 1.036× [0.925, 1.063] | 0.878× [0.859, 0.954] | — | 0/0/0 | `<method 'load_verify_locations' of '_ssl._SSLContext' objects>` 37.3% |
| app-jinja2 | 725.22 | 0.927× [0.864, 0.953] | 0.910× [0.834, 0.978] | 0.250× [0.222, 0.261] | — | 0/0/0 | `Node.iter_child_nodes` 9.2% |
| app-jmespath | 112.29 | 1.022× [0.987, 1.093] | 0.978× [0.959, 1.022] | 0.272× [0.270, 0.422] | — | 0/0/0 | `Visitor.visit` 27.9% |
| app-jsonschema | 1432.66 | 0.971× [0.934, 1.022] | 0.898× [0.583, 0.906] | 0.307× [0.277, 0.374] | — | 0/0/0 | `create.<locals>.Validator.descend` 13.2% |
| app-marshmallow | 689.60 | 0.972× [0.897, 0.983] | 0.926× [0.869, 0.938] | 0.289× [0.272, 0.296] | — | 0/0/0 | `Schema._deserialize` 11.9% |
| app-networkx | 6088.47 | 0.957× [0.925, 0.972] | 0.947× [0.838, 0.992] | 0.561× [0.557, 0.572] | — | 0/0/0 | `Set.__and__.<locals>.<genexpr>` 11.0% |
| app-numpy | 74.49 | 1.004× [0.822, 1.016] | 0.992× [0.851, 1.019] | 0.846× [0.738, 0.865] | — | 0/0/0 | `<method 'reduce' of 'numpy.ufunc' objects>` 32.7% |
| app-openpyxl | 7888.55 | 1.018× [0.949, 1.085] | 0.859× [0.851, 0.914] | 0.209× [0.182, 0.241] | — | 0/0/0 | `Serialisable.from_tree` 5.6% |
| app-orjson | 16.46 | 1.000× [0.980, 1.021] | 0.992× [0.975, 1.014] | 0.959× [0.371, 1.002] | — | 0/0/0 | `<orjson.loads>` 62.6% |
| app-packaging | 722.03 | 1.017× [0.984, 1.118] | 0.996× [0.911, 1.125] | 0.225× [0.205, 0.271] | — | 0/0/0 | `<method 'match' of 're.Pattern' objects>` 5.8% |
| app-pandas | 1304.91 | 0.973× [0.972, 1.167] | 0.915× [0.803, 0.988] | 0.621× [0.562, 0.716] | — | 0/0/0 | `setup.<locals>.process.<locals>.<genexpr>` 8.5% |
| app-polars | 161.51 | 1.076× [1.009, 1.164] | 0.928× [0.862, 0.971] | 0.203× [0.173, 0.241] | — | 0/0/0 | `<method 'collect' of 'builtins.PyLazyFrame' objects>` 27.8% |
| app-pydantic | 339.03 | 1.326× [1.121, 1.458] | 1.351× [1.157, 1.397] | 0.417× [0.314, 0.440] | — | 0/0/0 | `_DefinitionsRemapping.remap_json_schema` 7.3% |
| app-pygments | 3345.52 | 1.021× [1.011, 1.048] | 1.049× [0.966, 1.077] | 0.322× [0.289, 0.330] | — | 0/0/0 | `<method 'match' of 're.Pattern' objects>` 41.6% |
| app-pytest | 68300.30 | 0.899× [0.813, 1.095] | 1.142× [0.906, 1.199] | 0.376× [0.351, 0.410] | — | 0/0/0 | `<built-in method gc.collect>` 9.8% |
| app-requests | 663.93 | 0.888× [0.818, 0.912] | 0.988× [0.883, 1.048] | 0.215× [0.186, 0.275] | — | 0/0/0 | `<built-in method builtins.isinstance>` 3.1% |
| app-rich | 9086.48 | 0.996× [0.983, 1.064] | 1.032× [0.934, 1.048] | 0.355× [0.308, 0.363] | — | 0/0/0 | `<method 'match' of 're.Pattern' objects>` 11.0% |
| app-scipy | 85.98 | 0.988× [0.932, 1.014] | 0.954× [0.933, 0.982] | 0.799× [0.705, 0.832] | — | 0/0/0 | `Brent.optimize` 11.5% |
| app-sklearn | 2890.04 | 0.889× [0.823, 1.062] | 1.078× [0.999, 1.180] | 0.739× [0.662, 0.794] | — | 0/0/0 | `<built-in method builtins.isinstance>` 4.6% |
| app-sqlalchemy | 643.29 | 0.971× [0.955, 0.991] | 0.917× [0.891, 1.022] | 0.451× [0.387, 0.525] | — | 0/0/0 | `_instance_processor.<locals>._instance` 12.1% |
| app-starlette | 1336.08 | 0.983× [0.953, 1.022] | 0.926× [0.875, 0.969] | 0.228× [0.177, 0.255] | — | 0/0/0 | `Client._send_single_request` 2.8% |
| app-sympy | 2664.94 | 0.896× [0.784, 0.967] | 0.669× [0.627, 0.778] | 0.255× [0.207, 0.298] | — | 0/0/0 | `<built-in method builtins.isinstance>` 6.8% |
| app-yaml | 13763.46 | 0.931× [0.868, 1.009] | 0.946× [0.877, 1.035] | 0.318× [0.246, 0.347] | — | 0/0/0 | `Scanner.need_more_tokens` 6.5% |
