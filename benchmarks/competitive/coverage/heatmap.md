# Stock exclusive CPU heatmap

Each cell gives the percentage of that workload’s profiled process CPU. Shading runs from ░ under 10% to ▒ under 30%, ▓ under 60% and █ at least 60%. A dot indicates zero. The last column gives the profiled cost of one invocation.

Opcode and input columns overlap. They count the whole exclusive cost of functions containing that opcode or observed with that argument shape. A shape records positional arguments and the first element type for sequences. The reason table assigns one category per function. The full [machine-readable census](baseline.json.gz) includes all cells, adaptive opcodes, admission events and secondary evidence.

## Primary attribution

|Workload|unsupported_argument_types|attribute_or_method|builtin_or_extension|control_flow|structural_rejection|unsupported_call_shape|multiple_input_shapes|unsupported_operation|ms|
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
|invoice|█ 99.9|·|░ 0.1|·|·|·|·|·|9.32|
|payroll|·|·|░ 1.5|·|·|·|·|█ 98.5|0.67|
|stocktake|█ 97.8|·|░ 2.2|·|·|·|·|·|0.38|
|shipping|█ 98.4|·|░ 1.6|·|·|·|·|·|0.54|
|transform|·|▓ 49.5|▓ 50.5|·|·|·|·|·|13.62|
|stream|·|·|░ 6.9|█ 92.9|·|·|·|░ 0.1|6.74|
|dispersion|·|·|▒ 17.3|·|·|·|·|█ 82.7|0.57|
|centroid|·|·|░ 2.4|·|·|·|·|·|0.46|
|statistics|░ 1.0|▓ 34.6|▒ 28.7|▓ 35.6|·|░ 0.1|·|·|29.38|
|regex|·|▓ 44.8|▓ 55.2|·|·|·|·|·|16.03|
|csv|▓ 56.9|░ 0.2|▒ 25.5|▒ 17.4|·|·|·|·|107.35|
|packets|·|·|░ 0.6|·|·|·|·|·|1.86|
|babel|▒ 27.0|▒ 24.6|▒ 27.3|▒ 11.2|░ 1.4|░ 7.9|·|·|59.02|
|packaging|▓ 37.4|▒ 17.4|▒ 23.6|▒ 11.0|░ 2.6|░ 4.3|░ 2.7|░ 0.4|152.96|
|networkx|▓ 57.8|▒ 26.7|▒ 11.8|░ 3.5|░ 0.0|·|·|·|58.24|
|sympy|█ 64.6|░ 3.4|▒ 18.6|░ 2.1|·|░ 0.9|·|░ 2.2|17.25|
|serialize|▒ 25.9|▓ 36.6|▒ 17.3|▒ 10.6|░ 9.6|·|·|·|278.40|
|pyperf_richards|█ 78.0|▒ 17.0|░ 5.0|·|·|·|·|·|487.35|
|pyperf_deltablue|█ 93.3|░ 1.5|░ 4.7|·|·|░ 0.5|·|░ 0.0|47.27|
|pyperf_float|▓ 55.4|▒ 20.6|▒ 24.0|·|·|·|·|·|25.04|
|json|░ 0.2|░ 1.7|░ 0.2|·|·|█ 97.8|·|·|11.85|
|msgpack|·|█ 99.4|░ 0.6|·|·|·|·|·|2.07|
|pandas|▓ 33.6|▒ 22.4|▒ 15.1|░ 2.3|░ 1.6|▒ 21.4|░ 1.6|░ 0.9|1.06|
|polars|▒ 12.8|▒ 19.4|█ 63.8|░ 1.9|░ 0.1|·|░ 0.5|·|0.93|
|fft|░ 0.6|░ 8.0|█ 90.3|·|·|░ 1.0|·|░ 0.1|0.93|
|pydantic|·|▓ 57.6|▓ 42.4|·|·|·|·|·|5.83|
|jinja|░ 0.1|▒ 18.5|▓ 38.5|▒ 23.6|·|░ 0.0|·|·|30.68|
|django_template|▓ 33.0|▒ 20.4|▒ 27.4|░ 3.7|·|░ 9.9|·|·|40.87|
|pyperf_spectral_norm|░ 0.5|░ 0.0|░ 0.0|·|·|·|·|░ 0.0|598.19|
|pyperf_fannkuch|·|·|▓ 38.7|·|·|·|·|·|142.52|
|graph_overlap_control|·|·|░ 5.7|·|░ 0.0|·|·|·|53.37|
|ethereum-ape-calldata|░ 1.5|▓ 55.5|▒ 21.4|▒ 11.2|░ 0.3|·|░ 2.7|·|0.48|
|ethereum-web3-codec|▓ 46.7|▒ 17.3|▒ 19.6|░ 6.8|·|░ 1.7|░ 1.3|░ 0.2|0.35|
|ethereum-eth-abi|▓ 46.7|▒ 16.8|▒ 20.2|░ 6.7|·|░ 2.3|░ 0.5|░ 0.2|0.35|
|ethereum-rlp|·|▓ 31.8|▒ 30.0|▒ 14.5|·|·|▒ 14.4|·|0.23|
|ethereum-checksum|▒ 14.7|▒ 17.7|▓ 31.5|▒ 18.7|░ 0.4|░ 2.7|░ 0.8|░ 4.0|0.21|
|ethereum-keccak|▓ 47.8|▒ 22.8|▒ 11.2|░ 1.3|·|░ 6.1|░ 1.7|·|0.06|
|ethereum-sign-recover|▒ 17.2|▒ 15.2|▓ 31.1|░ 5.7|░ 0.5|▒ 11.4|░ 6.8|░ 4.0|1.39|

## Opcode exposure

|Workload|LOAD_ATTR|STORE_ATTR|CALL|FOR_ITER|BINARY_SUBSCR|BINARY_OP|YIELD_VALUE|POP_JUMP_IF_FALSE|ms|
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
|invoice|█ 99.9|·|▓ 54.4|▓ 54.4|·|█ 99.9|·|▓ 54.4|9.32|
|payroll|·|·|·|█ 98.5|█ 98.5|█ 98.5|·|·|0.67|
|stocktake|█ 97.8|·|·|█ 97.8|·|█ 97.8|·|·|0.38|
|shipping|█ 98.4|·|·|█ 98.4|·|█ 98.4|·|█ 98.4|0.54|
|transform|▓ 49.5|·|▓ 49.5|▓ 49.5|▓ 49.5|▓ 49.5|·|▓ 49.5|13.62|
|stream|·|·|░ 0.1|█ 92.9|█ 92.9|·|█ 92.9|·|6.74|
|dispersion|·|·|█ 82.7|█ 82.7|·|█ 82.7|·|·|0.57|
|centroid|·|·|·|█ 97.6|·|█ 97.6|·|·|0.46|
|statistics|█ 70.8|░ 0.4|█ 71.3|▓ 34.7|▓ 34.6|▓ 35.4|░ 0.1|█ 71.0|29.38|
|regex|▓ 44.8|·|▓ 44.8|▓ 44.8|▓ 44.8|▓ 44.8|·|·|16.03|
|csv|▓ 57.1|▓ 56.9|█ 74.5|█ 62.4|▒ 17.4|▒ 17.4|▒ 17.4|▓ 56.9|107.35|
|packets|█ 99.4|·|█ 99.4|█ 99.4|·|█ 99.4|·|█ 99.4|1.86|
|babel|█ 61.4|░ 3.6|█ 64.5|░ 4.6|▓ 48.9|▒ 17.6|░ 4.0|▓ 52.1|59.02|
|packaging|█ 65.1|▒ 28.6|█ 70.5|░ 8.9|▒ 14.5|░ 7.3|░ 4.8|▓ 38.1|152.96|
|networkx|█ 73.2|░ 3.6|█ 68.4|░ 7.4|▓ 49.3|▓ 33.4|░ 3.5|▓ 48.4|58.24|
|sympy|▓ 55.1|░ 1.9|█ 74.1|▓ 36.1|▒ 28.6|▓ 58.9|·|▓ 58.8|17.25|
|serialize|█ 64.4|·|█ 72.1|▓ 49.3|·|·|▒ 10.6|▓ 53.8|278.40|
|pyperf_richards|█ 90.9|█ 60.2|█ 73.3|░ 1.5|▒ 10.4|▓ 39.5|·|█ 76.9|487.35|
|pyperf_deltablue|█ 94.2|▓ 46.0|█ 69.8|▒ 16.2|░ 1.0|░ 3.9|·|▓ 44.0|47.27|
|pyperf_float|▓ 54.7|▓ 46.1|█ 67.3|▒ 29.9|░ 9.3|▓ 58.0|·|░ 8.7|25.04|
|json|█ 99.8|·|█ 99.8|·|·|·|·|█ 98.2|11.85|
|msgpack|█ 99.4|·|█ 99.4|·|·|·|·|·|2.07|
|pandas|█ 74.6|░ 7.7|█ 79.9|░ 7.1|▒ 26.0|░ 8.5|░ 1.3|█ 60.7|1.06|
|polars|▓ 32.4|░ 6.3|▓ 33.9|░ 7.8|░ 5.8|░ 1.0|·|▒ 13.3|0.93|
|fft|░ 9.6|·|░ 9.7|·|░ 1.5|░ 0.6|·|░ 0.6|0.93|
|pydantic|▓ 57.6|·|▓ 57.6|▒ 27.4|·|·|·|▒ 15.4|5.83|
|jinja|█ 61.5|░ 0.0|█ 61.5|▒ 23.7|░ 0.0|░ 0.0|▒ 23.6|█ 61.4|30.68|
|django_template|█ 63.3|░ 2.4|█ 68.4|▒ 27.7|▒ 17.8|▒ 18.4|░ 3.7|▓ 58.5|40.87|
|pyperf_spectral_norm|░ 0.0|·|▓ 49.9|▓ 49.9|·|█ 99.5|·|·|598.19|
|pyperf_fannkuch|█ 61.3|·|█ 61.3|·|█ 61.3|█ 61.3|·|█ 61.3|142.52|
|graph_overlap_control|·|·|█ 94.3|█ 94.3|█ 94.3|█ 94.3|·|·|53.37|
|ethereum-ape-calldata|█ 64.6|░ 4.0|█ 72.0|▒ 26.8|░ 6.8|▒ 18.9|░ 5.4|▓ 35.2|0.48|
|ethereum-web3-codec|█ 65.4|░ 5.1|█ 74.7|▒ 19.4|░ 1.9|▒ 25.3|░ 6.5|▒ 29.5|0.35|
|ethereum-eth-abi|█ 65.4|░ 5.7|█ 74.0|▒ 22.3|░ 2.5|▒ 24.1|░ 6.5|▓ 31.0|0.35|
|ethereum-rlp|▓ 42.9|░ 5.2|█ 70.0|▒ 10.7|▒ 18.3|▒ 24.8|░ 6.7|▓ 44.0|0.23|
|ethereum-checksum|▓ 48.3|░ 6.1|█ 66.4|▒ 16.6|▒ 17.0|▒ 12.1|▒ 16.6|▓ 45.0|0.21|
|ethereum-keccak|█ 73.5|▒ 19.9|█ 83.1|·|·|▓ 53.8|·|▓ 59.8|0.06|
|ethereum-sign-recover|▓ 40.6|▒ 10.4|█ 64.5|░ 6.4|░ 5.1|▒ 12.3|░ 2.8|▓ 37.7|1.39|

## Observed input shapes

|Workload|DeviceTask|HandlerTask|WorkTask|IdleTask|Line,type|float,type|int,type|str,type|ms|
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
|invoice|·|·|·|·|·|·|·|·|9.32|
|payroll|·|·|·|·|·|·|·|·|0.67|
|stocktake|·|·|·|·|·|·|·|·|0.38|
|shipping|·|·|·|·|·|·|·|·|0.54|
|transform|·|·|·|·|·|·|·|·|13.62|
|stream|·|·|·|·|·|·|·|·|6.74|
|dispersion|·|·|·|·|·|·|·|·|0.57|
|centroid|·|·|·|·|·|·|·|·|0.46|
|statistics|·|·|·|·|·|·|·|·|29.38|
|regex|·|·|·|·|·|·|·|·|16.03|
|csv|·|·|·|·|·|·|·|·|107.35|
|packets|·|·|·|·|·|·|·|·|1.86|
|babel|·|·|·|·|·|·|·|·|59.02|
|packaging|·|·|·|·|·|·|·|·|152.96|
|networkx|·|·|·|·|·|·|·|·|58.24|
|sympy|·|·|·|·|·|·|·|·|17.25|
|serialize|·|·|·|·|▓ 36.6|▓ 36.6|▓ 36.6|▓ 36.6|278.40|
|pyperf_richards|▓ 40.7|▓ 40.0|▓ 40.0|▓ 36.6|·|·|·|·|487.35|
|pyperf_deltablue|·|·|·|·|·|·|·|·|47.27|
|pyperf_float|·|·|·|·|·|·|·|·|25.04|
|json|·|·|·|·|·|·|·|·|11.85|
|msgpack|·|·|·|·|·|·|·|·|2.07|
|pandas|·|·|·|·|·|·|·|·|1.06|
|polars|·|·|·|·|·|·|·|·|0.93|
|fft|·|·|·|·|·|·|·|·|0.93|
|pydantic|·|·|·|·|·|·|·|·|5.83|
|jinja|·|·|·|·|·|·|·|·|30.68|
|django_template|·|·|·|·|·|·|·|·|40.87|
|pyperf_spectral_norm|·|·|·|·|·|·|·|·|598.19|
|pyperf_fannkuch|·|·|·|·|·|·|·|·|142.52|
|graph_overlap_control|·|·|·|·|·|·|·|·|53.37|
|ethereum-ape-calldata|·|·|·|·|·|·|·|·|0.48|
|ethereum-web3-codec|·|·|·|·|·|·|·|·|0.35|
|ethereum-eth-abi|·|·|·|·|·|·|·|·|0.35|
|ethereum-rlp|·|·|·|·|·|·|·|·|0.23|
|ethereum-checksum|·|·|·|·|·|·|·|·|0.21|
|ethereum-keccak|·|·|·|·|·|·|·|·|0.06|
|ethereum-sign-recover|·|·|·|·|·|·|·|·|1.39|
