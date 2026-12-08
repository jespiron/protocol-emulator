Add continuous UART and SPI throughput benchmarks, including simultaneous UART/SPI.

CPU firmware waits now account for instruction execution time.

Verified total payload bytes/s at an assumed 50 MHz:

| Workload | Before | After |
| --- | ---: | ---: |
| UART | 1,136,364 | 1,250,000 |
| SPI | 555,556 | 757,576 |
| UART + SPI | 446,429 | 520,833 |

Before and after refer to the baseline and tuned variants included here. Both pass the same data and timing checks. No RTL changed.
Physical timing and area remain unverified.

Shared benchmark dependency: `WilliamZhang20/protocol-emulator-compiler`, branch `benchmark/throughput`, commit `8190e2deaff2a8c590d1e3f264813f30195b33d2`. Reproduction commands are in that checkout's `benchmarks/README.md`.
