Add continuous UART and SPI throughput benchmarks, including simultaneous UART/SPI.

The tuned host retains SRAM settings and reads the sticky UART overflow flag less often.

Verified total payload bytes/s at an assumed 50 MHz:

| Workload | Before | After |
| --- | ---: | ---: |
| UART | 543,478 | 657,895 |
| SPI | 657,895 | 657,895 |
| UART + SPI | 446,429 | 543,478 |

Before and after refer to the baseline and tuned variants included here. Both pass the same data and timing checks. No RTL changed.
Physical timing and area remain unverified.

Shared benchmark dependency: `WilliamZhang20/protocol-emulator-compiler`, branch `benchmark/throughput`, commit `8190e2deaff2a8c590d1e3f264813f30195b33d2`. Reproduction commands are in that checkout's `benchmarks/README.md`.
